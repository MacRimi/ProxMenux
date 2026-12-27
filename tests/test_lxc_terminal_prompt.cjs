// Container prompt detection after `pct enter` and the LXC terminal wiring.
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const {loadTypeScript} = require('./ts-fixture.cjs')
const root = path.resolve(__dirname, '../AppImage')
const ts = require(path.join(root, 'node_modules/typescript'))
const prompt = loadTypeScript('lib/lxc-terminal-prompt.ts')

const HOST = 'root@pve:~# '
const echo = (id = 101) => `${HOST}pct enter ${id}\r\n`
const kind = buffer => prompt.classifyLxcEnter(buffer).kind

// Before the echo nothing is decided; after it, an unfinished line waits.
assert.equal(kind(HOST), 'pending')
assert.equal(kind(echo()), 'entering')
assert.equal(kind(echo() + 'Welcome'), 'entering')
// Only visible text after the echo counts as output from the container.
assert.equal(prompt.classifyLxcEnter(echo()).hasOutput, false)
assert.equal(prompt.classifyLxcEnter(echo() + '\x1b[?2004l\r').hasOutput, false)
assert.equal(prompt.classifyLxcEnter(echo() + 'Welcome').hasOutput, true)

// Any container prompt ending in # or $ counts, with or without user@host.
for (const line of ['~ # ', 'hostname:~# ', 'sh-5.2# ', 'bash-5.2$ ', '[root@alpine ~]# ', 'root@ct:~# ', 'user@ct:~$']) {
  assert.equal(kind(echo() + line), 'inside', line)
}
assert.equal(prompt.classifyLxcEnter(echo() + '[root@alpine ~]# ').bracketPrompt, true)
assert.equal(prompt.classifyLxcEnter(echo() + '~ # ').bracketPrompt, false)
assert.equal(prompt.classifyLxcEnter(echo() + 'root@ct:~# ').bracketPrompt, false)

// busybox ash queries the cursor position right after its prompt.
assert.equal(kind(echo() + '~ # \x1b[6n'), 'inside')
assert.equal(kind(echo() + '/tmp # \x1b[6n'), 'inside')
assert.equal(prompt.classifyLxcEnter(echo() + '[root@a ~]# \x1b[6n').bracketPrompt, true)

// Escape codes around the prompts do not change the result.
const colored = '\x1b]0;root@pve: ~\x07\x1b[?2004h\x1b[01;32mroot@pve\x1b[00m:\x1b[01;34m~\x1b[00m# pct enter 101\r\n\x1b[?2004l\r'
assert.equal(kind(colored), 'entering')
assert.equal(kind(colored + '~ # '), 'inside')
assert.equal(kind(colored + '\x1b[?2004h\x1b[01;32mroot@ct\x1b[00m:~# '), 'inside')

// The host prompt coming back is a failure, with the lines before it as reason.
const failed = prompt.classifyLxcEnter(echo() + "CT 101 not running\r\n" + HOST)
assert.deepEqual({...failed}, {kind: 'host', reason: 'CT 101 not running'})
assert.equal(kind(colored + 'Failed to exec "/bin/bash"\r\n\x1b[01;32mroot@pve\x1b[00m:~# '), 'host')
assert.equal(kind('pve:~# pct enter 101\r\nerror\r\npve:~# '), 'host')
assert.equal(kind('root@pve:/tmp# pct enter 101\r\nerror\r\nroot@pve:~# '), 'host')
// Same host prefix is not the same host name.
assert.equal(kind(echo() + 'root@pve-ct:~# '), 'inside')

// Raw output after the echo keeps its colors; the prompt is its last line.
assert.equal(prompt.outputAfterPctEnter(echo() + '\x1b[1m~ # '), '\x1b[1m~ # ')
assert.equal(prompt.outputAfterPctEnter(HOST), '')
assert.equal(prompt.lastOutputLine('motd\r\n~ # '), '~ # ')
assert.equal(prompt.lastOutputLine('motd\r\n~ # \x1b[6n'), '~ # \x1b[6n')
assert.equal(prompt.lastOutputLine('~ # '), '~ # ')

// Run the real ws handlers of the modal against fake sockets and timers.
const source = fs.readFileSync(path.join(root, 'components/lxc-terminal-modal.tsx'), 'utf8')
const tree = ts.createSourceFile('modal.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const handlers = {}
let fallbackMs, keySocket
function walk(node) {
  if (ts.isBinaryExpression(node) && /^ws\.(onmessage|onclose)$/.test(node.left.getText(tree)))
    handlers[node.left.name.text] = node.right.getText(tree)
  if (ts.isVariableDeclaration(node) && node.name.getText(tree) === 'LXC_ENTER_FALLBACK_MS')
    fallbackMs = Number(node.initializer.getText(tree))
  if (ts.isCallExpression(node) && node.expression.getText(tree) === 'terminalKeyActions')
    keySocket = node.arguments[0].getText(tree)
  ts.forEachChild(node, walk)
}
walk(tree)
assert.ok(handlers.onmessage && handlers.onclose)
assert.ok(fallbackMs >= 1000 && fallbackMs <= 5000)

function session() {
  const timers = new Map(), output = [], sent = []
  let nextTimer = 1
  const ws = {readyState: 1, send: data => sent.push(data), close() { this.readyState = 3; context.onclose() }}
  const context = {
    ...prompt, ws, WebSocket: {OPEN: 1}, cancelled: false, LXC_ENTER_FALLBACK_MS: fallbackMs,
    term: {write: s => output.push(s), writeln: s => output.push(s + '\n')},
    isInsideLxcRef: {current: false}, outputBufferRef: {current: ''}, enterFallbackRef: {current: null},
    pingIntervalRef: {current: null}, t: key => key, setConnectionStatus() {}, clearInterval() {},
    setTimeout: (fn, ms) => { const id = nextTimer++; timers.set(id, {fn, ms}); return id },
    clearTimeout: id => timers.delete(id),
  }
  context.clearEnterFallback = () => {
    if (context.enterFallbackRef.current) {
      context.clearTimeout(context.enterFallbackRef.current)
      context.enterFallbackRef.current = null
    }
  }
  vm.createContext(context)
  for (const name of ['onmessage', 'onclose'])
    context[name] = vm.runInContext('(' + ts.transpile(handlers[name], {target: ts.ScriptTarget.ES2020}).trim().replace(/;$/, '') + ')', context)
  const runTimers = ms => { for (const [id, timer] of [...timers]) if (timer.ms === ms) { timers.delete(id); timer.fn() } }
  return {context, ws, timers, output, sent, runTimers, message: data => context.onmessage({data})}
}

// Alpine `~ # ` prompt: written at once, no fallback left pending.
let s = session()
// The key bar must not send input to the host while pct enter is pending.
assert.ok(keySocket)
const getSocket = vm.runInContext('(' + keySocket + ')', s.context)
s.context.wsRef = { current: s.ws }
assert.equal(getSocket(), null)
s.message(echo())
assert.equal(s.timers.size, 0)
assert.equal(s.output.join(''), '')
s.message('~ # ')
assert.equal(s.output.join(''), '~ # ')
assert.equal(s.context.isInsideLxcRef.current, true)
assert.equal(getSocket(), s.ws)
assert.equal(s.context.enterFallbackRef.current, null)
assert.equal(s.timers.size, 0)
s.message('ls\r\n')
assert.equal(s.output.join(''), '~ # ls\r\n')
assert.equal(s.ws.readyState, 1)

// Prompt plus the ash cursor query in one read: the raw line is written,
// query included, so xterm answers it.
s = session()
s.message(echo() + 'motd\r\n~ # \x1b[6n')
assert.equal(s.output.join(''), '~ # \x1b[6n')
assert.equal(s.context.isInsideLxcRef.current, true)
assert.equal(s.timers.size, 0)
s.message('ls\r\n')
assert.equal(s.output.join(''), '~ # \x1b[6nls\r\n')

// The same split across chunks, also inside the escape sequence.
for (const chunks of [['~ # ', '\x1b[6n'], ['~ # \x1b[', '6n'], ['~ ', '# \x1b[6n']]) {
  s = session()
  s.message(echo())
  for (const chunk of chunks) s.message(chunk)
  assert.equal(s.output.join(''), '~ # \x1b[6n', JSON.stringify(chunks))
  assert.equal(s.context.isInsideLxcRef.current, true)
  assert.equal(s.timers.size, 0)
  assert.equal(s.ws.readyState, 1)
}

// Bracketed ash prompt keeps its extra Enter; other prompts do not get one.
s = session()
s.message(echo() + '[root@alpine ~]# ')
s.runTimers(100)
assert.deepEqual(s.sent, ['\r'])
s = session()
s.message(echo() + '[root@a ~]# \x1b[6n')
assert.equal(s.output.join(''), '[root@a ~]# \x1b[6n')
s.runTimers(100)
assert.deepEqual(s.sent, ['\r'])
s = session()
s.message(echo() + 'root@ct:~# ')
s.runTimers(100)
assert.deepEqual(s.sent, [])

// Host prompt back: reason, failure text, socket closed, timer cleared.
s = session()
s.message(echo())
s.message('Failed to exec "/bin/bash"\r\n' + HOST)
assert.match(s.output.join(''), /Failed to exec[\s\S]*lxcTerminal\.errors\.noShell/)
assert.equal(s.ws.readyState, 3)
assert.equal(s.timers.size, 0)
s = session()
s.message(echo() + 'CT 101 not running\r\n' + HOST)
assert.match(s.output.join(''), /lxcTerminal\.errors\.enterFailed/)
assert.equal(s.ws.readyState, 3)

// No recognisable prompt: after the wait the buffered output is shown and
// later data passes straight through, without the failure branch.
s = session()
s.message(echo() + '\x1b[1mct% ')
s.message('x')
assert.equal(s.timers.size, 1)
assert.equal(s.output.join(''), '')
s.runTimers(fallbackMs)
assert.equal(s.output.join(''), '\x1b[1mct% x')
assert.equal(s.context.isInsideLxcRef.current, true)
assert.equal(s.ws.readyState, 1)
s.message('more')
assert.equal(s.output.join(''), '\x1b[1mct% xmore')

// A slow pct with no output yet starts no fallback, so a late failure
// still closes the session instead of showing the host shell.
s = session()
s.message(echo())
assert.equal(s.timers.size, 0)
s.runTimers(fallbackMs)
assert.equal(s.context.isInsideLxcRef.current, false)
s.message("container '101' not running!\r\n" + HOST)
assert.match(s.output.join(''), /container '101' not running![\s\S]*lxcTerminal\.errors\.enterFailed/)
assert.ok(!s.output.join('').includes(HOST))
assert.equal(s.ws.readyState, 3)
assert.equal(s.timers.size, 0)

// The wait restarts with each output, so it counts from the last one.
s = session()
s.message(echo() + 'motd\r\n')
const firstTimer = [...s.timers.keys()]
assert.equal(firstTimer.length, 1)
s.message('more motd\r\n')
assert.equal(s.timers.size, 1)
assert.notDeepEqual([...s.timers.keys()], firstTimer)
s.message("container '101' not running!\r\n" + HOST)
assert.equal(s.ws.readyState, 3)
assert.equal(s.timers.size, 0)

// An unrecognised prompt is shown after the wait, then data passes through.
s = session()
s.message(echo())
s.message('myshell> ')
assert.equal(s.timers.size, 1)
assert.equal(s.output.join(''), '')
s.runTimers(fallbackMs)
assert.equal(s.output.join(''), 'myshell> ')
s.message('ls\r\n')
assert.equal(s.output.join(''), 'myshell> ls\r\n')
assert.equal(s.ws.readyState, 1)

// The fallback never fires after the socket closes or the modal unmounts.
s = session()
s.message(echo() + 'motd')
assert.equal(s.timers.size, 1)
s.ws.close()
assert.equal(s.timers.size, 0)
s = session()
s.message(echo() + 'motd')
s.context.cancelled = true
s.runTimers(fallbackMs)
assert.equal(s.output.join(''), '')

// Cleanup paths of the modal clear the fallback timer too.
assert.equal((source.match(/clearEnterFallback\(\)/g) || []).length >= 5, true)
assert.match(source, /cancelled = true\s+clearTimeout\(initTimeout\)\s+clearEnterFallback\(\)/)

console.log('lxc terminal prompt: ok')
