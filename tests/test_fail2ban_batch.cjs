// Exercise the real dialog and its request bodies without a browser or host state.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const app = path.resolve(__dirname, "../AppImage")
const appRequire = require("node:module").createRequire(path.join(app, "package.json"))
const ts = appRequire("typescript")
function compile(name) {
  const source = fs.readFileSync(path.join(app, "components", name), "utf8")
  return ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020,
  } }).outputText
}
const js = compile("fail2ban-batch.tsx")
const toolsJs = compile("audit-lxc.tsx")

function fixture(inventory, limit, respond, single = false, vm = false) {
  const slots = [], calls = [], results = []
  let index, cleanup, closed = false, token = "admin"
  const mocks = {
    react: {
      useState(value) {
        const key = index++
        if (!(key in slots)) slots[key] = typeof value === "function" ? value() : value
        return [slots[key], v => { slots[key] = typeof v === "function" ? v(slots[key]) : v }]
      },
      useRef(value) { return slots[index++] ??= { current: value } },
      useEffect(effect) { cleanup ??= effect() },
    },
    "./ui/button": { Button: "button" },
    "./ui/checkbox": { Checkbox: "input" },
    "./ui/dialog": { Dialog: "dialog", DialogContent: "main", DialogTitle: "h1",
      DialogDescription: "p", DialogHeader: "header", DialogFooter: "footer" },
    "../lib/i18n/provider": { useT: () => key => key },
    "../lib/api-config": {
      getAuthToken: () => token,
      fetchApi: async (url, opts) => {
        if (single && url === (vm ? "/api/audit/vm-targets" : "/api/audit/lxc-targets")) return { targets: inventory, limit }
        assert.equal(url, vm ? "/api/audit/vm-tools" : "/api/audit/lxc-tools")
        assert.equal(opts.method, "POST")
        const body = JSON.parse(opts.body)
        calls.push(body)
        return respond(body)
      },
    },
  }
  const component = {}
  new Function("require", "exports", js)(name => mocks[name] || appRequire(name), component)
  const singleView = {}
  if (single) {
    mocks["./fail2ban-batch"] = component
    new Function("require", "exports", toolsJs)(name => mocks[name] || appRequire(name), singleView)
  }
  const render = () => {
    index = 0
    if (single) return singleView.LxcTools({ vm, onClose: () => { closed = true } })
    return component.Fail2banBatch({ vm, inventory, limit, onResult: (id, row) => results.push([id, row]),
      onClose: () => { closed = true } })
  }
  const walk = n => Array.isArray(n) ? n.flatMap(walk) : n?.props ? [n, ...walk(n.props.children)] : []
  const all = type => walk(render()).filter(n => n.type === type).map(n => n.props)
  const button = key => all("button").find(b => [b.children].flat().includes(key))
  const check = i => all("input")[i]
  return { calls, results, button, check, all, select: i => check(i).onCheckedChange(!check(i).checked),
    summary: () => {
      const props = all(component.BanSummary)[0]
      return props ? appRequire("react-dom/server").renderToStaticMarkup(component.BanSummary(props)) : ""
    },
    escape: () => render().props.onOpenChange(false), closed: () => closed,
    unmount: () => cleanup(), logout: () => { token = null },
    setToken: value => { token = value } }
}

const inspect = "audit.tools.inspect", install = "audit.tools.install", cancel = "actions.cancel"
const missing = { writable: true, job: "missing", fail2ban: "missing" }
const inventory = Array.from({ length: 9 }, (_, i) => ({
  vmid: 101 + i, identity: String(i).repeat(64), name: "test-" + i, os: "debian",
}))

async function test() {
  const vm = fixture(inventory, 2, () => ({ ...missing, bans: ["192.0.2.3"] }), false, true)
  vm.select(0)
  await vm.button(inspect).onClick()
  assert(vm.summary().includes("VM 101"))
  assert(!vm.summary().includes("LXC"))
  await vm.button(install).onClick()
  vm.escape()
  assert.equal(vm.calls.length, 1)
  await vm.button(install).onClick()
  await vm.button(install).onClick()
  assert.deepEqual(vm.calls[1], { target: { vmid: 101, identity: inventory[0].identity }, action: "install", confirm: true })
  const ip = "192.0.2.1"
  const reports = [
    { ...missing, fail2ban: "active", bans: [ip], jails: [
      { name: "ssh", bans: [ip] }, { name: "<web>", bans: [ip] },
    ] },
    { ...missing, fail2ban: "active", bans: [ip, "2001:db8::1"] }, // older Monitor
    { result: "unknown" },
  ]
  const batch = fixture(inventory, 8, ({ target }) => reports[target.vmid - 101])
  reports.forEach((_, i) => batch.select(i))
  assert.equal(batch.summary(), "")
  await batch.button(inspect).onClick()
  const summary = batch.summary()
  assert.equal(summary.split(ip).length - 1, 1)
  assert(summary.includes("LXC 101 (ssh, &lt;web&gt;) · LXC 102"))
  assert(summary.includes("audit.tools.bans · 2"))
  assert(summary.includes("audit.tools.bansUnavailable · 103"))
  batch.select(1)
  assert(!batch.summary().includes("102"))
  assert(!batch.summary().includes("2001:db8"))
  reports[0] = { ...reports[0], bans: [], jails: [] }
  await batch.button(inspect).onClick()
  assert(!batch.summary().includes(ip))
  assert(batch.summary().includes("audit.tools.bans · 0"))
  batch.select(0)
  assert(batch.summary().includes("audit.tools.bans · —"))
  assert(batch.calls.every(body => !body.confirm && body.action === "inspect"))

  // A single LXC uses the same installation policy as a batch. If the
  // installer state is unknown, the API refuses *all* changes until refresh.
  let row = { ...missing, job: "unknown", timer: "inactive", lynis: "idle" }
  const single = fixture(inventory.slice(0, 1), 1, () => row, true)
  single.all("button")
  await Promise.resolve()
  await single.button(inspect).onClick()
  const actions = [install, "audit.tools.enable", "audit.tools.disable", "audit.tools.scan"]
  const visible = () => actions.filter(key => single.button(key))
  const warning = () => single.all("p").some(p => p.children === "audit.tools.unknown")
  assert.deepEqual(visible(), [])
  assert(warning())
  row = { ...row, job: "missing", fail2ban: "unknown" }
  await single.button("actions.refresh").onClick()
  assert(!warning())
  assert.deepEqual(visible(), ["audit.tools.enable", "audit.tools.scan"])
  row = { ...row, fail2ban: "missing", timer: "active" }
  await single.button("actions.refresh").onClick()
  assert.deepEqual(visible(), [install, "audit.tools.disable", "audit.tools.scan"])
  assert(single.summary().includes("audit.tools.bansUnavailable · 101"))
  single.button(install).onClick()
  assert.equal(single.summary(), "")
  single.escape()
  row = { ...row, writable: false }
  await single.button("actions.refresh").onClick()
  assert.deepEqual(visible(), [])
  assert.equal(single.calls.length, 4)
  assert(single.calls.every(body => !body.confirm && body.action === "inspect"))

  const rows = [missing, { ...missing, fail2ban: "inactive" }, { ...missing, writable: false },
    { ...missing, fail2ban: "active" }, { ...missing, job: "pending" }, { ...missing, job: "unknown" },
    { ...missing, fail2ban: "unknown" }, { result: "unknown" }]
  const ui = fixture(inventory, 8, ({ target, action }) => action === "inspect" ? rows[target.vmid - 101] :
    { result: target.vmid === 101 ? "submitted" : "busy" })
  assert(ui.button(inspect).disabled)
  rows.forEach((_, i) => ui.select(i))
  assert(ui.check(8).disabled)
  assert(!ui.button(install))
  await ui.button(inspect).onClick()
  assert.equal(ui.calls.length, 8)
  assert(ui.calls.every(body => !body.confirm && body.action === "inspect"))
  ui.button(install).onClick()
  assert.deepEqual(ui.all("li").map(li => li.children.join("")), ["LXC 101 · test-0", "LXC 102 · test-1"])
  ui.escape()
  ui.button(install).onClick()
  ui.button(cancel).onClick()
  assert(!ui.closed())
  assert.equal(ui.calls.length, 8)
  ui.button(install).onClick()
  const submit = ui.button(install).onClick
  const pending = submit()
  submit()
  ui.escape()
  assert(!ui.closed())
  assert.equal(ui.calls.length, 9)
  await pending
  assert.deepEqual(ui.calls.slice(8), inventory.slice(0, 2).map(({ vmid, identity }) =>
    ({ target: { vmid, identity }, action: "install", confirm: true })))
  assert.deepEqual(ui.results.slice(-2), [[101, { result: "submitted" }], [102, { result: "busy" }]])
  assert(!ui.button(install))
  rows[0] = { ...missing, fail2ban: "active" }
  await ui.button(inspect).onClick()
  ui.select(1)
  ui.select(1)
  assert(!ui.button(install))
  ui.escape()
  assert(ui.closed())

  const retry = fixture(inventory, 2, ({ target }) =>
    target.vmid === 101 ? { ...missing, fail2ban: "partial" } : { ...missing, job: "failed" })
  retry.select(0)
  retry.select(1)
  await retry.button(inspect).onClick()
  retry.button(install).onClick()
  assert.equal(retry.all("li").length, 2)
  retry.button(cancel).onClick()
  retry.button(cancel).onClick()
  assert(retry.closed())
  assert.equal(retry.calls.length, 2)

  for (const stop of ["logout", "unmount", "timeout"]) {
    const test = fixture(inventory, 2, ({ action }) => {
      if (action === "inspect") return missing
      if (stop === "unmount") test.unmount()
      if (stop === "timeout") throw new Error("transport failure")
      return { result: "submitted" }
    })
    test.select(0)
    if (stop !== "timeout") test.select(1)
    await test.button(inspect).onClick()
    test.button(install).onClick()
    if (stop === "logout") test.logout()
    await test.button(install).onClick()
    assert.equal(test.calls.filter(item => item.confirm).length, stop === "logout" ? 0 : 1)
    if (stop === "timeout") {
      assert(!test.button(install))
      assert.equal(test.results.at(-1)[1].result, "unknown")
    }
  }

  // A renewed ticket is the same session; another account is not.
  const renewed = fixture(inventory, 2, ({ action }) => action === "inspect" ? missing : { result: "submitted" })
  renewed.setToken("PVE:root@pam:OLD::x")
  renewed.select(0)
  renewed.select(1)
  await renewed.button(inspect).onClick()
  assert.equal(renewed.calls.length, 2)
  renewed.setToken("PVE:root@pam:NEW::x")
  renewed.button(install).onClick()
  await renewed.button(install).onClick()
  assert.equal(renewed.calls.length, 4)
  await renewed.button(inspect).onClick()
  assert.equal(renewed.calls.length, 6)
  renewed.setToken("PVE:other@pam:NEW::x")
  await renewed.button(inspect).onClick()
  assert.equal(renewed.calls.length, 6)
  assert.equal(renewed.results.at(-1)[1].result, "unknown")
}

test().catch(error => { console.error(error); process.exitCode = 1 })
