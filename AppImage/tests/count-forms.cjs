// From AppImage: node tests/count-forms.cjs
// Run the actual Monitor expressions and provider with local catalogs only.
const assert = require("node:assert/strict")
const { read, compile, catalogs, translator } = require("../../tests/backup_i18n_seam.cjs")

const system = read("components/system-overview.tsx")
const storage = read("components/storage-overview.tsx")
const guests = read("components/virtual-machines.tsx")
const security = read("components/security.tsx")
const uptime = system.match(/const formatSystemUptime = [\s\S]*?\n  }/)[0]
const guestCounts = guests.match(/const formatCoreCount = [\s\S]*?(?=\n\s+if \(isLoading\))/)[0]
const updateLabels = [...guests.matchAll(/\{((?:t|formatUpdateCount)\(.*?"vmLxc\.updates\.(?:otherPackagePending|packagePendingLabel|securityUpdateLabel)".*?\))\}/g)]
assert.equal(updateLabels.length, 3)
const securityText = security.match(/const st = \(key: .*/)[0]
const lynis = security.match(/const getActionableCount = [\s\S]*?(?=const generatePrintableReport)/)[0]
const diskLabel = storage.match(/const diskCountLabel = (.*)/)[1]
const disk = system.match(/\{storageData.disk_count\} \{(.*)\}/)[1]
const running = source => source.match(/\{(t\(getCountFormKey\(.*\))\}/)[1]
const render = new Function("provider", "language", "t", compile(`
  const { getCountFormKey, getDiskCountKey, getNestedCountKey, selectCountKey } = provider
  ${uptime}
  ${guestCounts}
  ${securityText}
  ${lynis}
  const diskCountLabel = ${diskLabel}
  function updates(count: number) {
    const others = count, total = count, sec = count
    return [${updateLabels.map(match => match[1]).join(",")}]
  }
  function counts(count: number) {
    const storageData = { disk_count: count }, vmStats = { running: count }, running = count
    return [${disk}, diskCountLabel(count), ${running(system)}, ${running(guests)}]
  }
`) + "\nreturn Object.assign(counts, { formatSystemUptime, formatCoreCount, lynisCountText, updates })")

const provider = compile(read("lib/i18n/provider.tsx"))
function labels(language, messages = catalogs) {
  const keys = {}
  new Function("exports", "require", provider)(keys, id => {
    if (id === "./catalogs") return { MESSAGE_CATALOG: messages }
    if (id === "./languages") return {}
    return require(id)
  })
  return render(keys, language, translator(language, messages))
}

function check(counts, n, noun, running) {
  assert.deepEqual(counts(n), [noun, noun, running, running], `disk and guest labels at ${n}`)
}

const sk = labels("sk")
check(sk, 1, "disk", "1 spustený")
for (const n of [2, 3, 4]) check(sk, n, "disky", `${n} spustené`)
for (const n of [0, 5, 11, 12, 14, 21, 22, 24, 101]) check(sk, n, "diskov", `${n} spustených`)

const en = labels("en")
for (const n of [0, 1, 2, 3, 4, 5, 21, 22]) check(en, n, n === 1 ? "disk" : "disks", `${n} running`)
const ru = labels("ru")
check(ru, 21, "диск", "Запущено: 21")
check(ru, 22, "диска", "Запущено: 22")
check(ru, 12, "дисков", "Запущено: 12")
check(labels("de"), 2, "Laufwerke", "2 laufen")
assert.deepEqual(sk.updates(3), ["+3 ďalšie čakajúce balíky v kontajneri", "čakajúce balíky", "bezpečnostné aktualizácie"])
assert.deepEqual(ru.updates(22), ["+22 других пакета ожидают обновления в контейнере", "пакета ожидают обновления", "обновления безопасности"])
assert.equal(ru.updates(111)[2], "обновлений безопасности")

// Check every shipped translation directly so a fallback cannot hide a missing form.
const groups = ["tests", "warnings", "suggestions", "testsExecuted", "actionableWarnings", "actionableSuggestions"]
for (const [locale, messages] of Object.entries(catalogs)) {
  const rules = new Intl.PluralRules(locale)
  const { formatSystemUptime, formatCoreCount, lynisCountText, updates } = labels(locale)
  const updateForms = [
    ["otherPackagePending", "otherPackagesPending"],
    ["packagePendingLabel", "packagesPendingLabel"],
    ["securityUpdateLabel", "securityUpdatesLabel"],
  ].map(([one, many]) => {
    const values = messages.vmLxc.updates
    assert.ok(values[one + "Few"], `${locale} ${one}Few`)
    return { one: values[one], few: values[one + "Few"], many: values[many] }
  })
  const days = messages.overview.uptimeDuration
  const cores = messages.vmLxc.coreCount
  const counts = messages.securityPage.lynis.counts
  const dayKeys = { one: "dayOne", few: "dayFew", many: "dayMany" }
  for (const [form, day] of Object.entries(dayKeys)) {
    assert.match(days[day], /\{count\}/, `${locale} uptime ${day}`)
    assert.match(cores[form], /\{count\}/, `${locale} cores ${form}`)
    for (const key of groups) assert.match(counts[key][form], /\{count\}/, `${locale} Lynis ${key} ${form}`)
  }
  assert.equal(formatSystemUptime(" 03:05:00 "), "03:05:00")
  assert.equal(formatSystemUptime(""), messages.app.unknown)
  for (const n of [0, 1, 2, 3, 4, 5, 11, 12, 13, 14, 21, 22, 24, 25, 101, 111, 112, 113, 114, 121, 122]) {
    const category = rules.select(n)
    const form = category === "other" ? "many" : category
    const text = value => value.replace("{count}", String(n))
    const duration = `${n} ${n === 1 ? "day" : "days"}, 03:05:00`
    assert.equal(formatSystemUptime(duration), `${text(days[dayKeys[form]])}, 03:05:00`, `${locale} uptime ${n}`)
    assert.equal(formatCoreCount(n), text(cores[form]), `${locale} cores ${n}`)
    assert.deepEqual(updates(n), updateForms.map(value => text(value[form])), `${locale} updates ${n}`)
    for (const key of groups) assert.equal(lynisCountText(key, n), text(counts[key][form]), `${locale} Lynis ${key} ${n}`)
  }
}
assert.equal(ru.formatSystemUptime("21 days, 03:05"), "21 день, 03:05")
assert.equal(ru.formatCoreCount(22), "22 ядра")
assert.equal(ru.lynisCountText("tests", 2), "2 проверки")
assert.equal(ru.lynisCountText("suggestions", 5), "5 рекомендаций")
assert.match(ru.lynisCountText("actionableWarnings", 12), /^12 предупреждений,/)
assert.match(ru.lynisCountText("actionableSuggestions", 25), /^25 рекомендаций,/)

// Missing optional forms keep the local plural and the unsuffixed running message.
// An entirely missing translation uses English, with English plural rules.
const partial = { diskPlural: "local plural", runningCount: "{count} local" }
const local = labels("sk", { ...catalogs, sk: { overview: partial, storage: partial } })
check(local, 1, "disk", "1 local")
check(local, 3, "local plural", "3 local")
check(local, 21, "local plural", "21 local")
const legacy = { otherPackagesPending: "+{count} local", packagesPendingLabel: "packages", securityUpdatesLabel: "security" }
assert.deepEqual(labels("sk", { ...catalogs, sk: { vmLxc: { updates: legacy } } }).updates(3),
  ["+3 local", "packages", "security"])
for (const locale of ["sk", "ru"]) {
  const missing = labels(locale, { ...catalogs, [locale]: {} })
  for (const n of [0, 1, 3, 21, 22]) assert.deepEqual(missing(n), en(n))
  assert.equal(missing.formatSystemUptime("21 days, 03:05"), "21 days, 03:05")
  assert.equal(missing.formatCoreCount(22), "22 cores")
  for (const n of [1, 3, 21, 22]) assert.deepEqual(missing.updates(n), en.updates(n))
  assert.equal(missing.lynisCountText("tests", 21), en.lynisCountText("tests", 21))
}
console.log("PASS Monitor disks, running counts, uptime, cores, updates, Lynis and missing-form fallbacks")
