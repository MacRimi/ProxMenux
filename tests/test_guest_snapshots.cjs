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
const now = Date.UTC(2026, 0, 10, 12)
const stamp = now / 1000 - 8 * 86400
for (const language of ["en", "es", "de", "fr", "it", "pt", "ru", "sk", "sv"]) {
  const messages = app("./messages/" + language + "/common.json")
  const t = path => path.split(".").reduce((o, key) => o[key], messages)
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
}
console.log("Guest snapshot dates and labels passed for all nine locales.")
