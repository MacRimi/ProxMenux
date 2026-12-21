// Render the actual VM/LXC snapshot list against each shipped message catalog.
// Run from the repository root with AppImage's dependencies installed.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const vm = require("node:vm")
const { createRequire } = require("node:module")
const app = createRequire(require.resolve("../AppImage/package.json"))
const ts = app("typescript")
const { renderToStaticMarkup } = app("react-dom/server")
const React = app("react")

const source = fs.readFileSync("AppImage/components/guest-snapshot-list.tsx", "utf8")
const js = ts.transpileModule(source, {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText
// Render the real modal rows with role and dismiss state supplied by the fixture.
const modal = fs.readFileSync("AppImage/components/health-status-modal.tsx", "utf8")
const tree = ts.createSourceFile("modal.tsx", modal, ts.ScriptTarget.Latest, true)
const declarations = []
function collect(node) {
  if (ts.isVariableDeclaration(node) && ["translateHealthText", "formatCheckLabel", "renderChecks"].includes(node.name.getText(tree))) {
    declarations.push("const " + node.getText(tree))
  }
  ts.forEachChild(node, collect)
}
collect(tree)
assert.equal(declarations.length, 3)
const rowJS = ts.transpileModule(declarations.join("\n") + "\nexport {renderChecks, translateHealthText}", {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText
const now = Date.UTC(2026, 0, 10, 12)
const stamp = now / 1000 - 8 * 86400
for (const language of ["en", "es", "de", "fr", "it", "pt", "ru", "sk", "sv"]) {
  const messages = app("./messages/" + language + "/common.json")
  const t = (path, params = {}) => path.split(".").reduce((o, key) => o[key], messages)
    .replace(/\{(\w+)\}/g, (_, key) => params[key])
  const context = {
    exports: {},
    Date: class extends Date { static now() { return now } },
    require: name => name === "@/lib/i18n/provider" ? { useI18n: () => ({ language, t }) } : app(name),
  }
  vm.runInNewContext(js, context)
  const render = snapshots => renderToStaticMarkup(React.createElement(context.exports.GuestSnapshotList, { snapshots }))
  assert.equal(render([]), "")
  const html = render([{ name: "before-update", snaptime: stamp }, { name: "missing", snaptime: null },
                       { name: "future", snaptime: now / 1000 + 1 }])
  assert.match(html, /before-update/)
  assert.match(html, /2026-01-02T12:00:00.000Z/)
  assert.ok(html.includes(new Intl.RelativeTimeFormat(language, { numeric: "auto" }).format(-8, "day")))
  for (const key of ["title", "unknown", "future"]) assert.ok(html.includes(t("vmLxc.snapshots." + key)))
  assert.ok(t("settings.healthThresholds.sections.guest_snapshots.days"))
  assert.ok(t("settings.notifications.eventTypes.guest_snapshot_old"))

  const view = {
    exports: {}, require: app, t, getStatusIcon: () => null, dismissingKey: null,
    DismissDropdown: () => "DISMISS", Badge: "span", capabilities: { admin: true },
  }
  vm.runInNewContext(rowJS, view)
  const row = { detail: "Snapshot created 2026-01-02 12:00 UTC (limit: 7 d)", status: "WARNING",
                error_key: "guest_snapshot_VM_102_abc_123", dismissable: true }
  const label = "VM 102 / pre_Update"
  const renderRow = () => renderToStaticMarkup(view.exports.renderChecks({ [label]: row }, "storage"))
  const detail = t("healthStatus.details.guestSnapshotAge", { created: "2026-01-02 12:00 UTC", days: "7" })
  assert.ok(renderRow().includes(label))
  assert.ok(renderRow().includes(detail))
  assert.match(renderRow(), /DISMISS/)
  view.capabilities.admin = false
  assert.doesNotMatch(renderRow(), /DISMISS/)
  view.capabilities.admin = true
  row.dismissed = true
  assert.doesNotMatch(renderRow(), /DISMISS/)
  assert.equal(view.exports.translateHealthText(label + ": " + row.detail), label + ": " + detail)
  const summary = t("runtime.notifications.guestSnapshotSummary", { days: "7", count: "4" })
  assert.equal(view.exports.translateHealthText("Snapshots older than 7 days: 4"), summary)
  assert.equal(view.exports.translateHealthText("CPU; Storage: Snapshots older than 7 days: 4; NFS"),
               "CPU; " + t("healthStatus.categories.storage") + ": " + summary + "; NFS")
}
console.log("Guest snapshot dates and labels passed for all nine locales.")
