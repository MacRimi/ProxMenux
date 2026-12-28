const assert = require("node:assert/strict")
const { read, compile, catalogs } = require("./backup_i18n_seam.cjs")

function session(saved, unavailable = false) {
  const values = [], effects = []
  let i = 0, onStorage
  const react = {
    createContext: () => ({}), useCallback: f => f, useMemo: f => f(),
    useState(initial) {
      const index = i++
      if (!(index in values)) values[index] = initial
      return [values[index], value => values[index] = value]
    },
    useEffect(f) { effects.push(f) },
    default: {createElement: (_, props) => props.value}
  }
  const browser = {
    addEventListener: (_, f) => onStorage = f,
    get localStorage() {
      if (unavailable) throw Error("blocked")
      return {getItem: () => saved, setItem: (_, v) => saved = v, removeItem: () => saved = null}
    }
  }
  const langs = {}, api = {}
  new Function("exports", "navigator", compile(read("lib/i18n/languages.ts")))(langs, {language:"de-DE"})
  new Function("exports", "require", "window", "document", compile(read("lib/i18n/provider.tsx")))(
    api, id => id === "react" ? react : id === "./languages" ? langs : {MESSAGE_CATALOG: catalogs},
    browser, {documentElement: {}})
  function render() { i = 0; return api.I18nProvider({}) }
  render()
  effects.forEach(run => run())
  assert.equal(render().language, !unavailable && saved || "de")
  render().setDefaultLanguage("es")
  assert.equal(render().language, !unavailable && saved || "es")
  render().setLanguage("it")
  render().setDefaultLanguage("fr")
  assert.equal(render().language, "it")
  render().setLanguage(null)
  assert.equal(render().language, "fr")
  assert.equal(saved, null)
  onStorage({key:langs.LANGUAGE_STORAGE_KEY, newValue:"sk"})
  assert.equal(render().language, "sk")
  onStorage({key:langs.LANGUAGE_STORAGE_KEY, newValue:null})
  assert.equal(render().language, "fr")
  render().setDefaultLanguage("bad")
  assert.equal(render().language, "de")
}
session(null)
session("sv")
session(null, true)
assert.match(read("app/page.tsx"), /setDefaultLanguage\(data.default_language\)/)
assert.match(read("components/settings.tsx"), /value === "auto" \? null/)
for (const messages of Object.values(catalogs)) assert.ok(messages.settings.interfaceLanguage.automatic)
assert.match(read("components/settings.tsx"), /!preference && .*language/)
