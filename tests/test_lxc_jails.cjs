// Render the live tools view separately from the persisted audit report.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const app = path.resolve(__dirname, "../AppImage")
const appRequire = require("node:module").createRequire(path.join(app, "package.json"))
const React = appRequire("react")
const { renderToStaticMarkup } = appRequire("react-dom/server")
const ts = appRequire("typescript")
const source = fs.readFileSync(path.join(app, "components/audit-lxc.tsx"), "utf8")
const js = ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020,
} }).outputText

for (const locale of fs.readdirSync(path.join(app, "messages")).filter(n => n.length === 2)) {
  const messages = JSON.parse(fs.readFileSync(path.join(app, "messages", locale, "common.json")))
  const t = key => key.split(".").reduce((o, k) => o[k], messages)
  const component = {}
  new Function("require", "exports", js)(name =>
    name === "../lib/i18n/provider" ? { useT: () => t } : name.startsWith(".") ? {} : appRequire(name), component)
  const render = (bans, jails) =>
    renderToStaticMarkup(React.createElement(component.Fail2banStatus, { fail2ban: "active", bans, jails }))
  assert(t("audit.tools.bansUnavailable").trim())
  const blocked = t("audit.tools.bans")
  const protections = t("securityPage.fail2ban.jails")
  const ip = "192.0.2.1"
  const html = render([ip], [{ name: "ssh", bans: [ip] }, { name: "web", bans: [ip] }, { name: "empty", bans: [] }])
  assert(html.includes(protections + " (3)"))
  assert.equal(html.split(ip).length - 1, 2)
  assert(html.includes("empty</strong> · " + blocked + " 0"))
  assert(html.includes(blocked + " 1</p>"))
  assert(render([], []).includes(protections + " 0"))
  assert(!render([ip]).includes("<details>"))
  assert(!render(null, null).includes(protections + " 0"))
  assert(render(null, null).includes(blocked + " —"))
}
