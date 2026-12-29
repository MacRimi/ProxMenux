// Render the host report row from Security, without contacting Monitor or running an audit.
const assert = require("node:assert/strict")
const React = require("react")
const { renderToStaticMarkup } = require("react-dom/server")
const { read, compile } = require("./backup_i18n_seam.cjs")

const source = read("components/security.tsx")
const row = source.match(/\{\/\* Report row .*?\*\/\}\s*([\s\S]*?)\n +<\/div>\n +\)\}\n\n +\{\/\* Run audit button/)[1]
const render = new Function("React", compile(`
  const Button = "button", FileText = "svg", Printer = "svg", ChevronDown = "svg", Trash2 = "svg"
  const BarChart3 = "svg", Search = "svg", TriangleAlert = "svg", Info = "svg"
  const lynisReportId = "audit-details", lynisActiveTab = "checks"
  const lynisReport = { datetime_start: "2026-01-02T03:04", sections: [], warnings: [], suggestions: [] }
  const st = key => key, lynisCountText = () => "", getActionableCount = () => 0
  function report(lynisShowReport, reportComplete, capabilities) {
    const getLynisScoreState = () => ({ reportComplete })
    return (${row})
  }
`) + "\nreturn report")(React)

for (const expanded of [false, true]) {
  for (const complete of [false, true]) {
    for (const execute of [false, true]) {
      const html = renderToStaticMarkup(render(expanded, complete, { execute }))
      const buttons = html.match(/<button\b[^>]*>.*?<\/button>/gs)
      assert.ok(buttons.every(button => !button.slice(1).includes("<button")), "buttons cannot contain other buttons")
      const [toggle, pdf] = buttons
      assert.match(toggle, /lynis.auditReportTitle/)
      assert.match(toggle, new RegExp(`aria-expanded="${expanded}"`))
      assert.match(toggle, /aria-controls="audit-details"/)
      const panel = html.match(/<div\b[^>]*id="audit-details"[^>]*>/)[0]
      assert.equal(panel.includes("hidden="), !expanded)
      assert.equal(html.includes("lynis.tabs.checksWithCount"), expanded)
      assert.match(pdf, /PDF/)
      assert.equal(pdf.includes("disabled="), !complete)
      assert.equal(html.includes("lynis.deleteReport"), execute)
    }
  }
}
console.log("PASS Lynis report disclosure, separate print and delete controls, incomplete and read-only reports")
