// Exercise the shared web terminal controls without a browser or a live socket.
const assert = require('node:assert/strict')
const vm = require('node:vm')
const { read, compile, translator } = require('./backup_i18n_seam.cjs')

const { fixture } = require('./optimization-settings-fixture.cjs')
const settings = fixture('en')
const lastCard = settings.render().props.children.flat().filter(child => child?.type).at(-1)
assert.equal(lastCard.type, 'DisplayPreferenceCard')
assert.equal(lastCard.props.title, settings.t('settings.miscellaneous.title'))
assert.equal(lastCard.props.description, settings.t('settings.miscellaneous.description'))
assert.equal(lastCard.props.label, settings.t('settings.miscellaneous.showTerminalKeys'))
assert.equal(lastCard.props.enabled, false)
assert.equal(typeof lastCard.props.onSave, 'function')

const window = new EventTarget()
const navigator = { maxTouchPoints: 0 }
const storage = new Map()
window.innerWidth = 1600
window.isSecureContext = true
window.localStorage = {
  getItem: key => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, String(value)),
}

const React = {
  createElement: (type, props, ...children) => ({ ...props, type, children }),
  useRef: current => ({ current }),
}
const modules = { react: React }
class HTMLElement {}
const document = new EventTarget()
function load(file, globals = {}) {
  const scope = {
    exports: {}, React, window, navigator, document, HTMLElement, localStorage: window.localStorage,
    Event, CustomEvent, WebSocket: { OPEN: 1 }, Date: { now: () => 12345 },
    ...globals,
    require(name) {
      if (name.endsWith('/i18n/provider')) return { useT: () => translator('en') }
      return modules[name] || new Proxy({}, { get: (_, key) => key })
    },
  }
  vm.runInNewContext(compile(read(file)), scope, { filename: file })
  return scope.exports
}

// Mount the hooks once, then read the updated state after each browser event.
const { useTerminalDevice, useAlwaysShowTerminalKeys } = load('hooks/use-terminal-device.ts')
const state = [], cleanups = []
let index, mounted = false
React.useState = initial => {
  const i = index++
  if (!mounted) state[i] = typeof initial === 'function' ? initial() : initial
  return [state[i], value => { state[i] = typeof value === 'function' ? value(state[i]) : value }]
}
React.useEffect = effect => { if (!mounted) cleanups.push(effect()) }
function render() {
  index = 0
  const device = useTerminalDevice()
  const [enabled, save] = useAlwaysShowTerminalKeys()
  mounted = true
  return { ...device, enabled, save }
}
render()
assert.equal(render().enabled, false)
for (const [width, touch, visible] of [
  [320, false, true], [767, false, true], [768, false, false], [768, true, true],
  [1024, true, true], [1366, true, true], [1367, true, false], [1600, false, false],
]) {
  window.innerWidth = width
  navigator.maxTouchPoints = Number(touch)
  window.dispatchEvent(new Event('resize'))
  assert.equal(render().showKeyBar, visible, JSON.stringify({ width, touch }))
}
const key = 'proxmenux-always-show-terminal-keys'
storage.set('proxmenux-group-disks-by-controller', 'false')
assert.equal(render().save(true), true)
assert.equal(storage.get('proxmenux-group-disks-by-controller'), 'false')
assert.equal(storage.get(key), 'true')
assert.equal(render().showKeyBar, true)
for (const cleanup of cleanups.splice(0)) cleanup?.()
mounted = false
render()
assert.equal(render().showKeyBar, true, 'preference survives remount')
storage.set(key, 'false')
window.dispatchEvent(Object.assign(new Event('storage'), { key, newValue: 'false' }))
assert.equal(render().showKeyBar, false)
window.localStorage.setItem = () => { throw new Error('Storage disabled') }
assert.equal(render().save(true), false)
assert.equal(render().showKeyBar, false)
for (const cleanup of cleanups) cleanup?.()

modules['./terminal-clipboard'] = load('lib/terminal-clipboard.ts')
const keys = modules['../lib/terminal-keys'] = load('lib/terminal-keys.ts')
const { TerminalKeyBar } = load('components/terminal-key-bar.tsx')
const sent = []
let socket = { readyState: 1, send: text => sent.push(text) }
const terminal = { getSelection: () => 'selection' }
const actions = keys.terminalKeyActions(() => socket, () => terminal)
const bar = TerminalKeyBar(actions)
function elements(node, type) {
  if (!node?.children) return []
  return [...(node.type === type ? [node] : []), ...node.children.flat().flatMap(child => elements(child, type))]
}

// Replay initial mount effects before a render, as in React Strict Mode.
// Freeze Date.now and add more terminals to catch ID collisions independently.
modules['../hooks/use-terminal-device'] = { useTerminalDevice: () => ({ isMobile: true, showKeyBar: true }) }
const timers = [], sockets = []
let releaseTicket
const ticket = new Promise(resolve => { releaseTicket = resolve })
modules['@/lib/terminal-ws'] = { getTicketedWsUrl: () => ticket }
const { TerminalPanel } = load('components/terminal-panel.tsx', {
  setTimeout: fn => timers.push(fn),
  WebSocket: class { constructor() { sockets.push(this) } },
})
const mounts = []
React.useEffect = (effect, deps) => { if (!deps?.length) mounts.push(effect) }
React.useLayoutEffect = () => {}
React.useRef = current => React.useState(() => ({ current }))[0]
function panel() {
  index = 0
  const tree = TerminalPanel({ websocketUrl: 'ws://fixture.invalid' })
  mounted = true
  return tree
}
mounted = false
panel()
for (const effect of mounts) {
  effect()?.()
  effect()?.()
}
let tree = panel()
assert.equal(elements(tree, 'TabsContent').length, 1)
for (let i = 1; i < 4; i++) {
  elements(tree, 'Button').find(button => elements(button, 'Plus').length).onClick()
  tree = panel()
}
const ids = elements(tree, 'TabsContent').map(tab => tab.value)
assert.equal(new Set(ids).size, 4)
assert.equal(elements(tree, 'Tabs')[0].value, ids[3])

// Replay panel initialization while ticket issuance is still pending. Closing
// a tab before its ticket arrives must dispose its xterm without opening a PTY.
async function checkPendingTickets() {
  let opened = 0, disposed = 0
  modules.xterm = { Terminal: class {
    loadAddon() {}
    open() { opened++ }
    dispose() { disposed++ }
    onData() {}
  } }
  modules['xterm-addon-fit'] = { FitAddon: class { fit() {} } }
  for (const tab of elements(tree, 'TabsContent')) elements(tab, 'div')[0].ref({})
  React.useEffect = (effect, deps) => { if (deps?.length) effect() }
  for (let i = 0; i < 2; i++) {
    panel()
    for (const run of timers.splice(0)) run()
    await new Promise(resolve => setImmediate(resolve))
  }
  assert.equal(opened, 4)
  elements(elements(tree, 'TabsTrigger')[0], 'button')[0].onClick(new Event('click'))
  releaseTicket('ws://fixture.invalid')
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(disposed, 1)
  assert.equal(sockets.length, 3)
}

const buttons = elements(bar, 'Button')
const t = translator('en')
assert.equal(buttons[2].children[0], 'SPACE')
const disabledButtons = elements(TerminalKeyBar({ ...actions, disabled: true }), 'Button')
assert.ok(disabledButtons[2].disabled)
assert.deepEqual(buttons.map(b => b['aria-label']), ['ESC', 'TAB', 'Space',
  ...['Up', 'Down', 'Left', 'Right'].map(dir => t('scriptTerminal.arrow' + dir)),
  'Enter', 'Ctrl · ' + t('scriptTerminal.controlSequences')])
for (const button of buttons.slice(0, -1)) {
  const event = new Event('pointerdown', { cancelable: true })
  button.onPointerDown(Object.assign(event, { button: 0 }))
  assert.ok(event.defaultPrevented && event.cancelBubble)
  button.onClick({ detail: 1 }) // A pointer press must not send the key twice.
}
assert.deepEqual(sent.splice(0), ['\x1b', '\t', ' ', '\x1bOA', '\x1bOB', '\x1bOD', '\x1bOC', '\r'])
// The running program can change cursor mode without a React render. An
// interactive Linux console may expect CSI while an xterm menu expects SS3.
const items = elements(bar, 'DropdownMenuItem')
for (const applicationCursorKeysMode of [false, true, false]) {
  terminal.modes = { applicationCursorKeysMode }
  for (const button of buttons.slice(0, -1)) button.onClick({ detail: 0 })
  for (const item of items.slice(0, 4)) item.onSelect()
  const prefix = applicationCursorKeysMode ? '\x1bO' : '\x1b['
  assert.deepEqual(sent.splice(0), ['\x1b', '\t', ' ', ...['A', 'B', 'D', 'C'].map(key => prefix + key),
    '\r', '\x03', '\x04', '\x18', '\x12'])
}

// The menu normally returns focus to its trigger, but only xterm should
// receive the next typed character if it was focused before opening Ctrl.
let focused = 0
document.activeElement = Object.assign(new HTMLElement(), {
  isConnected: true, closest: selector => selector === '.xterm', focus() { focused++ },
})
buttons.at(-1).onPointerDown()
const close = new Event('closeAutoFocus', { cancelable: true })
elements(bar, 'DropdownMenuContent')[0].onCloseAutoFocus(close)
assert.ok(close.defaultPrevented)
assert.equal(focused, 1)

let copied
navigator.clipboard = { writeText: text => { copied = text }, readText: async () => 'one\ntwo' }
items[4].onSelect()
assert.equal(copied, 'selection')
items[5].onSelect()
async function checkPaste() {
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(sent.splice(0), ['one\ntwo'])
  const pending = actions.onPaste()
  socket = { ...socket } // A pending paste belongs to the original connection.
  await pending
  socket.readyState = 3
  for (const button of buttons.slice(0, -1)) button.onClick({ detail: 0 })
  await actions.onPaste()
  assert.deepEqual(sent, [])
  await checkPendingTickets()
  console.log('PASS terminal keyboard: device boundaries, persistence, shortcuts, clipboard and reconnect')
}
checkPaste().catch(error => { console.error(error); process.exitCode = 1 })
