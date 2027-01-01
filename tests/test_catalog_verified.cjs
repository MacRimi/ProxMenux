// Exercise the real Catalog verified mark, card and sheet with a tiny JSX/hook
// harness: no browser, network or host services.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')

const root = path.resolve(__dirname, '..', 'AppImage')
const filename = path.join(root, 'components/catalog-tab.tsx')
const source = fs.readFileSync(filename, 'utf8')
const compile = text => ts.transpileModule(text,
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX } },
).outputText
const compiled = compile(source + '\nexport { ItemCard, Sheet };\n')
const verifiedCompiled = compile(fs.readFileSync(path.join(root, 'components/oci-verification-mark.tsx'), 'utf8'))

const flatten = node => {
  if (node === null || node === undefined || typeof node === 'boolean') return []
  if (Array.isArray(node)) return node.flatMap(flatten)
  if (typeof node === 'object') return [node, ...flatten(node.props?.children)]
  return [node]
}
const text = node => flatten(node).filter(value => typeof value === 'string' || typeof value === 'number').join('')
const byType = (node, type) => flatten(node).find(value => value && value.type === type)
const byProp = (node, prop, wanted) => flatten(node).find(value => value && value.props && value.props[prop] === wanted)

function fixture(locale = 'es', fetchApi = async () => { throw new Error('no network in fixture') }) {
  const messages = JSON.parse(fs.readFileSync(path.join(root, `messages/${locale}/common.json`), 'utf8'))
  const t = (key, params = {}) => {
    const value = key.split('.').reduce((tree, part) => tree?.[part], messages)
    assert.equal(typeof value, 'string', `${locale}: missing ${key}`)
    return value.replace(/\{(\w+)\}/g, (match, name) => params[name] ?? match)
  }
  let cursor = 0
  const slots = []
  const effects = []
  const react = {
    useState(initial) {
      const slot = cursor++
      if (!(slot in slots)) slots[slot] = typeof initial === 'function' ? initial() : initial
      return [slots[slot], value => { slots[slot] = typeof value === 'function' ? value(slots[slot]) : value }]
    },
    useEffect(fn, deps) {
      const slot = cursor++
      const previous = slots[slot]
      if (!previous || deps.some((dep, index) => dep !== previous[index])) effects.push(fn)
      slots[slot] = deps
    },
    useMemo(fn) { return fn() },
    useRef(value) { return { current: value } },
    useCallback(fn) { return fn },
    createContext(value) { return { Provider: ({ children }) => children, value } },
    useContext() { return new Map() },
  }
  const jsx = (type, props) => typeof type === 'function' ? type(props) : { type, props }
  const marker = name => props => ({ type: name, props })
  const requireModule = name => {
    if (name === 'react') return react
    if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'Fragment' }
    if (name === '@radix-ui/react-tooltip') {
      return {
        Provider: ({ children }) => children,
        Root: ({ children }) => children,
        Trigger: ({ children }) => children,
        Portal: ({ children }) => children,
        Content: marker('TooltipContent'),
      }
    }
    if (name === 'lucide-react') return new Proxy({}, { get: () => marker('Icon') })
    if (name === '../lib/api-config') return { fetchApi }
    if (name === '../lib/i18n/provider') return { useI18n: () => ({ language: locale }), useT: () => t }
    if (name === '../lib/access') return { useAccess: () => ({ capabilities: { admin: false, execute: false, self: false, areas: { guests: true } } }) }
    if (name === '../lib/category-color') {
      return { categoryChipStyle: () => ({}), hueForCategory: () => 0, useIsLightTheme: () => false }
    }
    if (name === '../lib/category-label') return { getCategoryLabel: (_t, value) => value }
    if (name === './lxc-app-panel') return { ThemeAwareLogo: marker('Logo'), followIconThemes: () => {} }
    if (name === './category-icons') {
      return { CategoryIcon: marker('CategoryIcon'), CategoryTile: marker('CategoryTile'),
        SymbolIcon: marker('SymbolIcon'), hasSymbol: () => false }
    }
    if (name === './ui/dialog') {
      return { Dialog: marker('Dialog'), DialogContent: marker('DialogContent'),
        DialogDescription: marker('DialogDescription'), DialogFooter: marker('DialogFooter'),
        DialogHeader: marker('DialogHeader'), DialogTitle: marker('DialogTitle') }
    }
    if (name === './ui/button') return { Button: marker('Button') }
    if (name === './ui/input') return { Input: marker('Input') }
    if (name === './ui/label') return { Label: marker('Label') }
    if (name === './ui/switch') return { Switch: marker('Switch') }
    if (name === '../lib/utils') return { cancelButtonClass: '' }
    if (name === './script-terminal-modal') return { ScriptTerminalModal: marker('ScriptTerminalModal') }
    if (name === './plain-lxc-wizard') return { PlainLxcCreate: marker('PlainLxcCreate') }
    if (name === './cloud-vm-wizard') return { CloudVmCreate: marker('CloudVmCreate') }
    if (name === './catalog-plugins') return { CatalogPlugins: marker('CatalogPlugins') }
    if (name === './catalog-gallery') return { Gallery: marker('Gallery') }
    if (name === './plugin-repositories') return { PluginRepositoriesDialog: marker('PluginRepositoriesDialog') }
    return new Proxy({}, { get: () => marker('Unknown') })
  }
  const verifiedExports = {}
  const verifiedRequire = name => {
    if (name === './ui/button') return requireModule(name)
    if (name === './ui/dialog') return requireModule(name)
    return requireModule(name)
  }
  vm.runInNewContext(verifiedCompiled, { exports: verifiedExports, require: verifiedRequire, console }, { filename })
  const catalogRequire = name => name === './oci-verification-mark' ? verifiedExports : requireModule(name)
  const exports = {}
  vm.runInNewContext(compiled, { exports, require: catalogRequire, console, window: {}, document: {}, URL }, { filename })
  return {
    api: exports, verified: verifiedExports, t, effects,
    render(component, props) {
      cursor = 0
      effects.length = 0
      const tree = (component === 'VerifiedMark' ? verifiedExports.OciVerifiedMark : exports[component])(props)
      effects.splice(0).forEach(effect => effect())
      return tree
    },
  }
}

const labItem = {
  key: 'oci:nextcloud', kind: 'oci', id: 'nextcloud', name: 'Nextcloud', summary: 'Cloud storage',
  icon: '', category: 'Productivity & Workflows', architectures: ['amd64', 'arm64'], group: 'app',
  tested: true, verification: { laboratory: true },
  publisher: { kind: 'linuxserver', name: 'LinuxServer.io' },
}
const communityItem = {
  ...labItem, key: 'oci:acestream-http-proxy', id: 'acestream-http-proxy', name: 'AceStream HTTP Proxy',
  publisher: { kind: 'other', name: 'Other' },
  tested: true,
  verification: { laboratory: false, community: {
    by: 'WRCAs', date: '2026-12-06', digest: 'df18b2cd',
    scenario: 'Advanced configuration · No GPU',
    report: 'https://github.com/MacRimi/ProxMenux/issues/777',
  } },
}

for (const locale of fs.readdirSync(path.join(root, 'messages')).filter(name =>
  fs.existsSync(path.join(root, 'messages', name, 'common.json')))) {
  const catalog = JSON.parse(fs.readFileSync(path.join(root, `messages/${locale}/common.json`), 'utf8')).catalog
  for (const key of ['hover', 'open', 'title', 'intro', 'laboratoryTitle', 'laboratoryBody', 'communityTitle',
    'testedBy', 'date', 'image', 'scenario', 'report', 'reportLink', 'scopeTitle', 'scopeBody']) {
    assert.equal(typeof catalog.verification[key], 'string', `${locale}: catalog.verification.${key}`)
  }
  for (const key of ['open', 'title']) {
    assert.ok(catalog.verification[key].includes('{name}'), `${locale}: catalog.verification.${key}`)
  }
}

// Card: category, publisher, then the plain Verified mark, then architectures.
{
  const f = fixture('es')
  const t = f.t
  const item = { ...labItem, architectures: ['amd64', 'arm64'] }
  let tree = f.render('ItemCard', {
    item, saved: false, canSaveCollections: true, onOpen() {}, onBookmark() {},
  })
  const footer = flatten(tree).find(node => node.type === 'div'
    && typeof node.props.className === 'string' && node.props.className.includes('border-t border-dashed'))
  assert.ok(footer, 'card footer exists')
  const nodes = flatten(footer)
  const category = nodes.find(node => text(node) === 'Productivity & Workflows')
  const publisher = nodes.find(node => node.type === 'span' && node.props.title === 'LinuxServer.io')
  const verified = byProp(footer, 'data-catalog-verified', true)
  const architectures = nodes.find(node => text(node) === 'amd64 · arm64')
  assert.ok(category && publisher && verified && architectures, 'card shows category, publisher, verified and architectures')
  assert.ok(nodes.indexOf(category) < nodes.indexOf(publisher), 'publisher follows category')
  assert.ok(nodes.indexOf(publisher) < nodes.indexOf(verified), 'verified follows the image publisher')
  assert.ok(nodes.indexOf(verified) < nodes.indexOf(architectures), 'verified comes before architectures')
  assert.equal(text(verified), t('catalog.tested'))
  assert.match(verified.props.className, /pointer-events-auto/)
  assert.doesNotMatch(verified.props.className, /\bborder\b|\bbg-|\btext-xs\b/)
  assert.match(flatten(verified).find(node => node.type === 'Icon').props.className, /\bh-3\b/)
  assert.equal(byType(tree, 'TooltipContent').props.children, t('catalog.verification.hover'))

  verified.props.onClick({ stopPropagation() {} })
  tree = f.render('ItemCard', {
    item, saved: false, canSaveCollections: true, onOpen() {}, onBookmark() {},
  })
  const dialog = byType(tree, 'Dialog')
  assert.ok(dialog && dialog.props.open === true, 'clicking Verified opens the verification dialog')
  const content = text(dialog)
  for (const key of ['intro', 'laboratoryTitle', 'laboratoryBody', 'scopeTitle', 'scopeBody']) {
    assert.ok(content.includes(t(`catalog.verification.${key}`)), key)
  }
  assert.ok(content.includes(t('catalog.verification.title', { name: item.name })))
  assert.ok(!content.includes(t('catalog.verification.communityTitle')), 'lab app has no community section')
}

// Community details, invalid link guard and dialog close.
{
  const f = fixture('es')
  const t = f.t
  const item = { ...communityItem }
  let tree = f.render('VerifiedMark', { name: item.name, tested: item.tested, verification: item.verification })
  byProp(tree, 'data-catalog-verified', true).props.onClick({ stopPropagation() {} })
  tree = f.render('VerifiedMark', { name: item.name, tested: item.tested, verification: item.verification })
  const dialog = byType(tree, 'Dialog')
  const content = text(dialog)
  for (const expected of ['communityTitle', 'testedBy', 'date', 'image', 'scenario', 'report', 'reportLink']) {
    assert.ok(content.includes(t(`catalog.verification.${expected}`)), expected)
  }
  assert.ok(content.includes('@WRCAs'))
  assert.ok(content.includes('2026-12-06'))
  assert.ok(content.includes('df18b2cd'))
  assert.ok(content.includes('Advanced configuration · No GPU'))
  const link = flatten(dialog).find(node => node.type === 'a')
  assert.equal(link.props.href, 'https://github.com/MacRimi/ProxMenux/issues/777')
  assert.equal(link.props.rel, 'noopener noreferrer')
  const close = flatten(dialog).find(node => node.type === 'Button' && text(node) === t('actions.close'))
  close.props.onClick()
  tree = f.render('VerifiedMark', { name: item.name, tested: item.tested, verification: item.verification })
  assert.ok(!byType(tree, 'Dialog'), 'close dismisses the verification dialog')
  assert.equal(f.verified.verificationReport('javascript:alert(1)'), '')
  assert.equal(f.verified.verificationReport('https://github.com/other/repo/issues/1'), '')
  const unsafe = { ...communityItem, verification: { community: { ...communityItem.verification.community,
    report: 'javascript:alert(1)' } } }
  tree = f.render('VerifiedMark', { name: unsafe.name, tested: unsafe.tested, verification: unsafe.verification })
  assert.ok(!flatten(tree).some(node => node.type === 'a' && node.props.href.includes('javascript')))
}

// Sheet header: Verified is the last feature and reuses the card mark.
{
  const f = fixture('es')
  const t = f.t
  const item = { ...labItem }
  let tree = f.render('Sheet', {
    item, saved: false, canSaveCollections: true, onBookmark() {}, onClose() {}, onRun() {}, related: [], onOpenOther() {},
  })
  const header = flatten(tree).find(node => node.type === 'div'
    && typeof node.props.className === 'string' && node.props.className.includes('hidden sm:flex flex-wrap gap-1.5'))
  assert.ok(header, 'sheet header badges exist')
  const nodes = flatten(header)
  const architectures = nodes.find(node => text(node) === 'amd64 · arm64')
  const verified = byProp(header, 'data-catalog-verified', true)
  assert.ok(architectures && verified, 'sheet header shows architectures and verified')
  assert.ok(nodes.indexOf(architectures) < nodes.indexOf(verified), 'Verified is the last header feature')
  assert.equal(text(verified), t('catalog.tested'))
  assert.match(verified.props.className, /\btext-xs\b/)
  assert.match(flatten(verified).find(node => node.type === 'Icon').props.className, /\bh-4\b/)
  assert.equal(byType(header, 'TooltipContent').props.children, t('catalog.verification.hover'))
}

// The installed OCI container header in Services renders the same shared mark.
const vmSource = fs.readFileSync(path.join(root, 'components/virtual-machines.tsx'), 'utf8')
assert.ok(vmSource.includes('import { OciVerifiedMark, type Verification } from "./oci-verification-mark"'))
assert.match(vmSource, /const renderOciVerified = \(vm: VMData\) => \{[\s\S]*?installed_via === "oci_image" && a\.verification[\s\S]*?<OciVerifiedMark name=\{app\.name \|\| vm\.name\} verification=\{app\.verification\} size="header" \/>/)
assert.equal((vmSource.match(/\{renderOciVerified\(selectedVM\)\}/g) || []).length, 2,
  'desktop and mobile headers both show the verified mark')

// A catalog may change between rendering a cached card and opening its sheet.
const test = require('node:test')
const unverified = { ...labItem, tested: false, verification: null }
const flush = () => new Promise(resolve => setImmediate(resolve))

test('the sheet takes verification from the loaded recipe, including a withdrawal', async () => {
  for (const [card, current] of [[labItem, unverified], [unverified, labItem]]) {
    let recipe = current
    const f = fixture('es', async () => ({ ...recipe, links: {}, screenshots: [], ports: [], notes: [] }))
    const sheet = item => f.render('Sheet', { item, related: [] })
    const marked = item => !!byProp(sheet(item), 'data-catalog-verified', true)
    sheet(card)
    await flush()
    assert.equal(marked(card), current.tested)
    // Keep the sheet open when the same ID changes again.
    recipe = { ...card }
    sheet(recipe)
    await flush()
    assert.equal(marked(recipe), card.tested)
  }
})

function catalogFixture(replies, itemsCache = new Map(), current = null, waitingManual = { current: false }) {
  const tree = ts.createSourceFile(filename, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const tab = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'CatalogTab')
  const effect = tab.body.statements.find(node => ts.isExpressionStatement(node)
    && node.getText(tree).includes('itemsCache.get(language)'))
  const timers = new Map(), calls = []
  const state = { current }
  let cleanup, visible
  const context = {
    attempt: 0, itemsCache,
    useEffect(fn) { cleanup = fn() },
    fetchApi: async url => { calls.push(url); return replies.shift() },
    setItems: value => { state.items = value },
    setOpen: update => { state.current = update(state.current) },
    setFailed: value => { state.failed = value },
    setUpdatedAt: value => { state.updatedAt = value },
    setRefreshing: value => { state.refreshing = value },
    setRefreshFailed: value => { state.refreshedFailed = value },
    setManualFailed: value => { state.manualFailed = value },
    setRefreshable: value => { state.refreshable = value },
    waitingManual,
    setSections() {}, setNewDays() {}, followIconThemes() {},
    document: { visibilityState: 'visible', addEventListener(_, fn) { visible = fn }, removeEventListener() {} },
    setTimeout(fn, delay) {
      const fire = () => { timers.delete(fire); return fn() }
      timers.set(fire, delay)
      return fire
    },
    clearTimeout(fn) { timers.delete(fn) },
  }
  function load(language) {
    cleanup?.()
    vm.runInNewContext(compile(effect.getText(tree)), { ...context, language })
  }
  load('es')
  return { state, timers, calls, load, visible: () => visible(), cleanup: () => cleanup() }
}

test('a background refresh that fails neither holds the button nor reports an error', async () => {
  const { state, cleanup } = catalogFixture([
    { catalog: 'old', items: [labItem], refreshing: true, refresh_failed: true, refreshable: true },
  ])
  await flush()
  assert.equal(state.refreshing, undefined)
  assert.equal(state.manualFailed, undefined)
  assert.equal(state.refreshable, true)
  cleanup()
})

test('a manual refresh is followed through a lost answer until it ends', async () => {
  const itemsCache = new Map([['es', { items: [labItem], sections: [], catalog: 'old' }]])
  const waiting = { current: true }
  const { state, timers, cleanup } = catalogFixture([
    { unchanged: true, refreshing: true, catalog: 'old' },
    { then: (_, lost) => lost(new Error('offline')) },
    { unchanged: true, refreshing: false, refresh_failed: true, catalog: 'old' },
  ], itemsCache, null, waiting)
  const next = async () => {
    await flush()
    assert.deepEqual([...timers.values()], [3000])
    await [...timers.keys()][0]()
  }
  await next()
  await next()
  await flush()
  assert.equal(timers.size, 0)
  assert.equal(waiting.current, false)
  assert.equal(state.refreshing, false)
  assert.equal(state.manualFailed, true)
  cleanup()
})

test('warm catalog schedules bounded checks even if the worker has only just started', async () => {
  const itemsCache = new Map([['es', { items: [labItem], sections: [], catalog: 'old' }]])
  let resolveStale
  const { state, timers, calls, visible, cleanup } = catalogFixture([
    { unchanged: true, refreshing: true, catalog: 'old' },
    { unchanged: true, refreshing: true, catalog: 'old' },
    new Promise(resolve => { resolveStale = resolve }),
    { catalog: 'new', items: [unverified], refreshing: true },
    { catalog: 'latest', items: [], refreshing: true },
    { catalog: 'latest', unchanged: true, refreshing: true },
  ], itemsCache, labItem)
  await flush()
  assert.deepEqual([...timers.values()], [45000, 120000])
  const [first, second] = timers.keys()
  visible()
  await flush()
  assert.deepEqual([...timers.keys()], [first, second], 'visibility changes must not postpone the checks')
  visible()
  await first()
  assert.equal(state.items[0], unverified)
  assert.equal(state.current, unverified)
  assert.deepEqual([...timers.keys()], [second], 'the first follow-up cannot start an endless loop')
  resolveStale({ catalog: 'intermediate', items: [labItem] })
  await flush()
  assert.equal(state.current, unverified, 'a late reply cannot reinstate old verification')
  await second()
  assert.equal(state.current, null, 'a removed recipe can no longer be launched from the open sheet')
  assert.deepEqual(calls.map(url => url.split('known=')[1]), ['old', 'old', 'old', 'old', 'new'])
  assert.equal(timers.size, 0, 'the second follow-up also stops')
  visible()
  await flush()
  assert.equal(timers.size, 2, 'a later refresh still gets its own pair')
  cleanup()
  assert.equal(timers.size, 0)
})

test('a visibility check can finish the first PBS load without a catalog revision', async () => {
  // PBS only returns scripts and sections. Neither request has a known revision.
  const script = { key: 'cs:tool', kind: 'cs', id: 'tool' }
  let resolveFirst
  const { state, visible, cleanup } = catalogFixture([
    new Promise(resolve => { resolveFirst = resolve }), { items: [script], sections: [] },
  ])
  visible()
  await flush()
  assert.equal(state.items?.[0], script)
  resolveFirst({ items: [], sections: [] })
  await flush()
  assert.equal(state.items[0], script)
  cleanup()
})

test('a successful visibility check clears a failed initial request', async () => {
  const { state, visible, cleanup } = catalogFixture([
    { then: (_, lost) => lost(new Error('offline')) }, { items: [labItem], catalog: 'new' },
  ])
  await flush()
  assert.equal(state.failed, true)
  visible()
  await flush()
  assert.equal(state.items[0], labItem)
  assert.equal(state.failed, false)
  cleanup()
})

test('a later unchanged response confirms the current revision over a late replacement', async () => {
  const cache = new Map([['es', { items: [unverified], sections: [], catalog: 'current' }]])
  let resolveFirst
  const { state, visible, cleanup } = catalogFixture([
    new Promise(resolve => { resolveFirst = resolve }), { unchanged: true, catalog: 'current' },
  ], cache, unverified)
  visible()
  await flush()
  resolveFirst({ items: [labItem], catalog: 'old' })
  await flush()
  assert.equal(state.items[0], unverified)
  assert.equal(state.current, unverified)
  cleanup()
})

test('switching languages reconciles the open sheet with each cached list', async () => {
  let resolveFirst
  const cache = new Map([
    ['es', { items: [labItem], sections: [], catalog: 'old' }],
    ['en', { items: [unverified], sections: [], catalog: 'new' }],
    ['de', { items: [], sections: [], catalog: 'removed' }],
  ])
  const { state, load, cleanup } = catalogFixture([
    new Promise(resolve => { resolveFirst = resolve }),
    { unchanged: true, catalog: 'new' }, { unchanged: true, catalog: 'removed' },
  ], cache, labItem)
  load('en')
  resolveFirst({ items: [labItem], catalog: 'late' })
  await flush()
  assert.equal(state.items[0], unverified)
  assert.equal(state.current, unverified)
  load('de')
  await flush()
  assert.equal(state.current, null)
  cleanup()
})
