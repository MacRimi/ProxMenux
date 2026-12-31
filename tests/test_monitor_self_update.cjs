// Exercise the shipped Monitor controls with hooks and installer transports isolated.
const assert = require("node:assert/strict")
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm")
const app = path.resolve(__dirname, "../AppImage")
const ts = require(path.join(app, "node_modules/typescript"))
const code = ts.transpileModule(fs.readFileSync(path.join(app, "components/self-update.tsx"), "utf8"), {
  compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX }
}).outputText

const offer = (channel = "stable") => {
  const available = { state: "available", checked_at: "2026-10-28T08:00:00Z" }
  const channels = { stable: { ...available, available: "1.3.2" }, beta: { ...available, available: "1.3.3.1" } }
  return { ...channels[channel], channel, installed: "1.3.1", show_all_channels: true, channels }
}

function harness({ mode = "password", update = true, admin = true, busy = false, channel = "stable" } = {}) {
  const calls = [], effects = [], hooks = [], timeouts = [], storage = new Map(), events = []
  const locks = []
  const props = { value: offer(channel), busy, getApiUrl: p => p, onBusyChange: value => locks.push(value) }
  const jsx = (type, props) => ({ type, ...props })
  const exports = {}
  let index, tree, previous = { state: "success", started_at: "old" }
  const replies = [previous]
  const modules = {
    react: {
      useState: initial => {
        const i = index++
        if (!(i in hooks)) hooks[i] = typeof initial === "function" ? initial() : initial
        return [hooks[i], next => { hooks[i] = next }]
      },
      useRef: current => hooks[index++] ??= { current },
      useEffect: (run, deps) => {
        const i = index++
        if (hooks[i] && deps.every((item, k) => hooks[i].deps[k] === item)) return
        effects.push(() => {
          hooks[i]?.cleanup?.()
          hooks[i] = { deps, cleanup:run() }
        })
      }
    },
    "react/jsx-runtime": { jsx, jsxs: jsx, Fragment: "Fragment" },
    "@radix-ui/react-alert-dialog": { Root: "Dialog" },
    "./ui/button": { Button: "Button" },
    "@/lib/access": { useAccess: () => ({ mode, capabilities: { update, admin } }) },
    "@/lib/api-config": { getAuthToken: () => "fixture" },
    "@/lib/i18n/provider": { useT: () => key => key },
  }
  vm.runInNewContext(code, {
    exports, require: name => modules[name], AbortController, Event,
    window: { dispatchEvent: event => events.push(event.type) },
    sessionStorage: { setItem: (k,v) => storage.set(k,v), getItem: k => storage.get(k), removeItem: k => storage.delete(k) },
    setTimeout: (callback, ms) => { if (ms === 3000) timeouts.push(callback) }, clearTimeout() {},
    fetch: async (url, opts) => {
      assert.equal(opts.headers.Authorization, "Bearer fixture")
      if (url === "/api/health/proxmenux-version") return { ok:true, json:async () => props.value }
      calls.push([opts.method, url, opts.body && JSON.parse(opts.body)])
      const next = replies.shift()
      if (!next) throw Error("offline")
      return { status: next.status || (opts.method === "GET" ? 200 : 202), json: async () => next }
    },
  })
  function render() {
    index = 0
    tree = exports.SelfUpdate(props)
    effects.splice(0).forEach(fn => fn())
  }
  function find(match) {
    const visit = x => {
      if (!x || typeof x !== "object") return null
      if (Array.isArray(x)) return x.map(visit).find(Boolean)
      return match(x) ? x : visit(x.children)
    }
    return visit(tree)
  }
  function button(key) { return find(x => x.type === "Button" && x.children === "healthStatus.selfUpdate." + key) }
  const flush = async () => { await new Promise(resolve => setImmediate(resolve)); render() }
  render()
  return { props, calls, replies, events, locks, button, find, render, flush,
    open() { button("open").onClick(); render() },
    switch() { find(x => x.type === "radio" && !x.checked).onChange(); render() },
    accept() { find(x => x.type === "checkbox").onChange({ target: { checked: true } }); render() },
    async tick() { await timeouts.shift()(); await flush() },
  }
}

async function main() {
  for (const opts of [{mode:"read_only"}, {mode:"undecided"}, {update:false}, {busy:true}]) {
    const h = harness(opts)
    assert.ok(!h.button("open"))
    assert.equal(h.calls.length, 0)
  }
  for (const change of [{channels:undefined}, {state:"unknown"}, {state:"current",show_all_channels:false}]) {
    const h = harness()
    Object.assign(h.props.value, change)
    h.render()
    assert.ok(!h.button("open"))
  }
  for (const channel of ["stable", "beta"]) {
    const h = harness({channel, admin:false})
    h.open()
    assert.ok(!h.find(x => x.type === "radio" && !x.checked), "only an administrator is offered the other channel")
    assert.equal(h.button("confirm").disabled, false)
    h.props.value.state = h.props.value.channels[channel].state = "current"
    h.render()
    assert.ok(!h.button("open"), "nothing to update in the installed channel")
  }
  const stale = harness()
  stale.open()
  stale.props.value = { ...offer(), installed: "1.3.1.1" }
  stale.render()
  assert.ok(stale.button("confirm").disabled)
  stale.button("confirm").onClick()
  assert.equal(stale.calls.length, 0)
  const older = harness()
  older.open()
  const send = older.button("confirm").onClick
  older.props.value = { ...offer(), channels:undefined }
  send()
  await older.flush()
  assert.equal(older.calls.length, 0, "a rolled back server would ignore the requested channel")
  for (const channel of ["stable", "beta"]) {
    const h = harness({channel})
    h.open()
    assert.equal(h.button("confirm").disabled, false)
    h.switch()
    assert.equal(h.button("confirm").disabled, true)
    h.button("confirm").onClick()
    assert.equal(h.calls.length, 0)
    h.accept(); h.switch(); h.switch()
    assert.equal(h.button("confirm").disabled, true, "acknowledgement never carries over")
    h.accept()
    const submit = h.button("confirm").onClick
    h.replies.push(null, { state:"success", started_at:"old" }, null,
      { state:"running", started_at:"new" }, { state:"success", started_at:"new" })
    submit(); submit()
    await h.flush(); await h.flush()
    const target = channel === "stable" ? "beta" : "stable"
    assert.deepEqual(h.calls[1], ["POST","/api/proxmenux/self-update/run", {
      channel:target, expected_channel:channel, installed:"1.3.1", expected_version:h.props.value.channels[target].available,
      confirm:true, confirm_channel_change:true,
    }])
    assert.equal(h.find(x=>x.role==="status").children, "healthStatus.selfUpdate.connecting")
    assert.deepEqual(h.locks, [true], "host actions remain blocked through the restart")
    await h.tick(); await h.tick()
    assert.equal(h.find(x=>x.role==="status").children, "healthStatus.selfUpdate.running")
    await h.tick()
    assert.equal(h.find(x=>x.role==="status").children, "healthStatus.selfUpdate.completed")
    assert.equal(h.calls.filter(c=>c[0]==="POST").length, 1)
    assert.deepEqual(h.events, ["proxmenux-updated"])
    assert.deepEqual(h.locks, [true, false])
  }
  for (const [result, started, expected] of [["failed","new","failed"],["success","other","uncertain"]]) {
    const h = harness()
    h.open()
    h.replies.push({ state:"running", started_at:"new" }, { state:result, started_at:started })
    h.button("confirm").onClick()
    await h.flush(); await h.flush()
    assert.deepEqual(h.locks, [true, false], "a failed or replaced run releases the host controls")
    assert.equal(h.calls[1][2].confirm_channel_change, false)
    assert.equal(h.find(x=>x.role==="status").children, "healthStatus.selfUpdate."+expected)
  }
  console.log("PASS Monitor self-update permissions, stale offers, acknowledgements, duplicate confirm, restart, failure and job identity")
}
main().catch(error => { console.error(error); process.exitCode = 1 })
