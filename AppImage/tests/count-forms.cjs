// From AppImage: node tests/count-forms.cjs
// Run the actual Monitor expressions and provider with local catalogs only.
const assert = require("node:assert/strict")
const { read, compile, catalogs, translator } = require("../../tests/backup_i18n_seam.cjs")

const system = read("components/system-overview.tsx")
const storage = read("components/storage-overview.tsx")
const guests = read("components/virtual-machines.tsx")
const diskLabel = storage.match(/const diskCountLabel = (.*)/)[1]
const disk = system.match(/\{storageData.disk_count\} \{(.*)\}/)[1]
const running = source => source.match(/\{(t\(getCountFormKey\(.*\))\}/)[1]
const render = new Function("provider", "language", "t", compile(`
  const { getCountFormKey, getDiskCountKey } = provider
  const diskCountLabel = ${diskLabel}
  function counts(count: number) {
    const storageData = { disk_count: count }, vmStats = { running: count }, running = count
    return [${disk}, diskCountLabel(count), ${running(system)}, ${running(guests)}]
  }
`) + "\nreturn counts")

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

// Missing optional forms keep the local plural and the unsuffixed running message.
// An entirely missing translation uses English, with English plural rules.
const partial = { diskPlural: "local plural", runningCount: "{count} local" }
const local = labels("sk", { ...catalogs, sk: { overview: partial, storage: partial } })
check(local, 1, "disk", "1 local")
check(local, 3, "local plural", "3 local")
check(local, 21, "local plural", "21 local")
for (const locale of ["sk", "ru"]) {
  const missing = labels(locale, { ...catalogs, [locale]: {} })
  for (const n of [0, 1, 3, 21, 22]) assert.deepEqual(missing(n), en(n))
}
console.log("PASS Monitor disk labels, running counts and missing-form fallbacks")
