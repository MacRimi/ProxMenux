// Execute actual transport initializers, reconnect handlers and routing.
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const app = path.resolve(__dirname, '../AppImage')
const ts = require(path.join(app, 'node_modules/typescript'))
const text = fs.readFileSync(path.join(app, 'components/script-terminal-modal.tsx'), 'utf8')
const tree = ts.createSourceFile('modal.tsx', text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const opens = [], messages = [], closes = []
let route, cleanup
function walk(n) {
  if (ts.isBinaryExpression(n) && n.left.getText(tree) === 'ws.onopen') opens.push(n.right.getText(tree))
  if (ts.isBinaryExpression(n) && n.left.getText(tree) === 'ws.onmessage') messages.push(n.right.getText(tree))
  if (ts.isBinaryExpression(n) && n.left.getText(tree) === 'ws.onclose') closes.push(n.right.getText(tree))
  if (ts.isVariableDeclaration(n) && n.name.getText(tree) === 'getScriptWebSocketUrl') route = n.initializer.getText(tree)
  if (ts.isCallExpression(n) && n.expression.getText(tree) === 'useEffect'
    && n.arguments[0]?.getText(tree).includes('Transport mode is fixed')) cleanup = n.arguments[0].getText(tree)
  ts.forEachChild(n, walk)
}
walk(tree)
const compile = (code, scope) => vm.runInNewContext(ts.transpileModule('('+code+')', {
  compilerOptions:{target:ts.ScriptTarget.ES2020,module:ts.ModuleKind.CommonJS},
}).outputText, scope)
assert.equal(opens.length, 2)
for (const [index, open] of opens.entries()) {
  for (const resume of [false, true]) {
    const sent = [], scope = {backgroundUpdate:{runId:'same-id',kind:'host',resume},
      scriptPath:'/forbidden-client-path', paramsRef:{current:{FORBIDDEN:'client-env'}},
      outputOffsetRef:{current:42}, setConnectionStatus(){}, reconnectAttemptsRef:{current:0},
      keepAliveIntervalRef:{current:null}, clearInterval(){}, setInterval(){return 1}, setTimeout(){},
      WebSocket:{OPEN:1}, ws:{readyState:1,send:s=>sent.push(JSON.parse(s))}}
    compile(open, scope)()
    assert.equal(sent.length,1)
    assert.deepEqual(sent[0],{resume:index===0 ? true : resume, offset:42},
      'reconnect must attach; explicit initial start is the sole resume=false message')
  }
}
for (const backgroundUpdate of [{runId:'same-id',kind:'host'}, {runId:'lxc-id',vmid:101}, undefined]) {
  const actual = compile(route,{backgroundUpdate,API_PORT:'8008'})('legacy-id')
  assert.equal(actual,'ws://localhost:8008/ws/'+(backgroundUpdate?.kind==='host'?'host-update/same-id':backgroundUpdate?'lxc-update/lxc-id':'script/legacy-id'))
}
for (const close of closes) {
  const sent=[], results=[], scope={backgroundUpdate:{runId:'same-id',kind:'host'},
    ws:{send:s=>sent.push(s)}, isOpenRef:{current:true}, isComplete:false,
    completionReceivedRef:{current:false}, keepAliveIntervalRef:{current:null},
    reconnectAttemptsRef:{current:0},reconnectTimeoutRef:{current:null},setTimeout(fn){fn();return 1},clearTimeout(){},
    setConnectionStatus(){}, clearInterval(){}, termRef:{current:{writeln(){}}},term:{writeln(){}},
    attemptReconnect(){results.push('attach')}, onCompleteRef:{current:()=>results.push('complete')},t:s=>s}
  compile(close,scope)({})
  assert.deepEqual(results,['attach'])
  assert.deepEqual(sent,[])
}
const sent=[], scope={backgroundUpdate:{runId:'same-id',kind:'host'},
  openGenerationRef:{current:0}, isOpenRef:{current:true}, wsRef:{current:{close(){},send:x=>sent.push(x)}},
  termRef:{current:{dispose(){}}}, clearTimeout(){},clearInterval(){},
  waitingTimeoutRef:{current:null}, reconnectTimeoutRef:{current:null}, keepAliveIntervalRef:{current:null},checkConnectionInterval:{current:null}}
compile(cleanup,scope)()()
assert.deepEqual(sent,[],'unmount cannot send cancellation or restart')
const health=fs.readFileSync(path.join(app,'components/health-status-modal.tsx'),'utf8')
const en=JSON.parse(fs.readFileSync(path.join(app,'messages/en/common.json'),'utf8'))
const sk=JSON.parse(fs.readFileSync(path.join(app,'messages/sk/common.json'),'utf8'))
assert.deepEqual(Object.keys(en.healthStatus.hostUpdate).sort(),Object.keys(sk.healthStatus.hostUpdate).sort())
assert.ok(health.includes('Number(categoryData?.count ?? 0) > 0'),'reboot-only state has no Update Now action')
const savedTree=ts.createSourceFile('result.tsx',fs.readFileSync(path.join(app,'components/host-update-result.tsx'),'utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX)
let readResult
function resultWalk(n){
 if(ts.isArrowFunction(n)&&n.modifiers?.some(m=>m.kind===ts.SyntaxKind.AsyncKeyword)&&n.getText(savedTree).includes('value.state'))readResult=n.getText(savedTree)
 ts.forEachChild(n,resultWalk)
}
resultWalk(savedTree);assert.ok(readResult)
async function results(){
 const response={state:'complete',exit_code:0,text:'inert saved result',truncated:false}
 for(const code of [0,1,130,-15]){
  const calls=[],writes=[],codes=[],errors=[]
  const scope={getAuthToken:()=>null,getApiUrl:p=>p,jobId:'saved-id',controller:new AbortController(),container:{current:{}},disposed:false,
   fetch:async(p,options)=>{calls.push({p,options});return {ok:true,json:async()=>({...response,exit_code:code})}},
   require:n=>n==='xterm'?{Terminal:class{loadAddon(){}open(){}write(v){writes.push(v)}writeln(v){writes.push(v)}}}:{FitAddon:class{fit(){}}},
   ResizeObserver:class{observe(){}},setExitCode:v=>codes.push(v),setFailed:v=>errors.push(v),clearTimeout(){},timeout:1,t:s=>s}
  await compile(readResult,scope)()
  assert.deepEqual(codes,[code]);assert.deepEqual(errors,[]);assert.deepEqual(writes,['inert saved result'])
  assert.equal(calls.length,1);assert.equal(calls[0].p,'/api/host-update-jobs/saved-id/result');assert.ok(!calls[0].options.method||calls[0].options.method==='GET')
  for(const value of [null,{...response,state:'running'},{...response,exit_code:false},{...response,text:null},{...response,truncated:null}]){
   codes.length=errors.length=writes.length=0
   scope.fetch=async()=>({ok:true,json:async()=>value});await compile(readResult,scope)()
   assert.deepEqual(codes,[]);assert.deepEqual(writes,[]);assert.deepEqual(errors,[true])
  }
  codes.length=errors.length=writes.length=0
  scope.fetch=async()=>({ok:false});await compile(readResult,scope)()
  assert.deepEqual(errors,[true]);assert.deepEqual(codes,[]);assert.deepEqual(writes,[])
  codes.length=errors.length=writes.length=0;scope.disposed=true;scope.controller.abort()
  scope.fetch=async()=>({ok:true,json:async()=>response});await compile(readResult,scope)()
  assert.deepEqual(codes,[]);assert.deepEqual(errors,[]);assert.deepEqual(writes,[],'closed result cannot receive a late response')
 }
 console.log('PASS host/legacy/LXC transports and actual readonly result GET: success/error/cancel/invalid/late-response; zero WS/start callbacks')
}

// Exercise the real list effects, settling the opening request after Check now.
async function updatesList() {
  const source = fs.readFileSync(path.join(app, 'components/available-updates-modal.tsx'), 'utf8')
  const modal = ts.createSourceFile('updates.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const effects = new Map()
  function visit(node) {
    if (ts.isCallExpression(node) && node.expression.getText(modal) === 'useEffect')
      effects.set(node.arguments[1].getText(modal), node.arguments[0].getText(modal))
    ts.forEachChild(node, visit)
  }
  visit(modal)
  const state = {}
  let resolve, reject
  const scope = {
    open: true, checked: { current: null }, updatesCheck: { result: null }, t: key => key,
    fetchApi: () => new Promise((ok, fail) => { resolve = ok; reject = fail }),
    setData: data => { state.data = data },
    setError: error => { state.error = error },
    setLoading: loading => { state.loading = loading },
  }
  const load = compile(effects.get('[open]'), scope)
  const checked = compile(effects.get('[updatesCheck.result]'), scope)
  const settle = () => new Promise(done => setImmediate(done))
  for (const fail of [true, false]) {
    const close = load()
    const fresh = { count: 1, packages: [{ name: 'fresh' }] }
    scope.updatesCheck.result = fresh
    checked()
    if (fail) reject(new Error('late failure'))
    else resolve({ count: 0, packages: [] })
    await settle()
    assert.equal(state.error, null, 'opening request must not hide a successful Check now')
    assert.equal(state.data, fresh)
    close()
  }
  const close = load()
  scope.updatesCheck.result = { count: 0, packages: [] }
  checked()
  assert.equal(state.loading, false, 'show the empty result without waiting for the opening request')
  close()
  reject(new Error('closed'))
  await settle()
  assert.equal(state.error, null)
  load()
  reject(new Error('current failure'))
  await settle()
  assert.equal(state.error, 'overview.updates.loadFailed', 'a new opening still reports its own error')
  assert.equal(state.loading, false)
  console.log('PASS host updates list: stale success/error, empty manual result, close and reopen')
}

results().then(updatesList).catch(error=>{console.error(error);process.exitCode=1})
