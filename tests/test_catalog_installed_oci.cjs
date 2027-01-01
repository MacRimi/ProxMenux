// Exercise the live inventory hook, badges and both launch buttons with delayed
// replies. The catalog contents stay unchanged while the installation changes.
const assert = require('node:assert/strict')
const { ts, read, compile, translator, catalogs } = require('./backup_i18n_seam.cjs')
const tree = ts.createSourceFile('catalog.tsx', read('components/catalog-tab.tsx'),
  ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const names = ['useInstalledOci', 'InstalledBadge', 'OciInstallActions']
const components = tree.statements.filter(node => ts.isFunctionDeclaration(node) && names.includes(node.name.text))
const tab = tree.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'CatalogTab')
const hook = tab.body.statements.filter(ts.isVariableStatement)
  .flatMap(statement => statement.declarationList.declarations)
  .find(d => d.name.getText(tree) === 'installedOci')
const code = compile(components.map(n => n.getText(tree)).join('\n') + `
  exports.begin = ({items, run, open, capabilities, language}) => {
    const ${hook.getText(tree)}
    return installedOci
  }
  exports.badge = InstalledBadge
  exports.actions = OciInstallActions
`)

const item = { kind: 'oci', id: 'demo', name: 'Example' }
const page = { items: [item], capabilities: {execute: false}, language: 'en' }
const t = translator('en')
const requests = [], launches = [], opened = [], timers = new Set(), events = new Map()
const browser = {
  visibilityState: 'visible',
  addEventListener: (key, fn) => events.set(key, fn),
  removeEventListener: key => events.delete(key),
  setTimeout(fn) { timers.add(fn); return fn },
  clearTimeout(fn) { timers.delete(fn) },
}
const pending = {current: null}
let status = 'checking', deps, cleanup, context, buttons
const scope = {
  exports: {}, AbortController, document: browser, window: browser,
  useState: () => [status, value => { status = value }],
  useRef: () => pending,
  useEffect(effect, next) {
    if (deps && next.every((value, i) => value === deps[i])) return
    cleanup?.()
    deps = next
    cleanup = effect()
  },
  useT: () => t, useContext: () => context, InstalledOciContext: {},
  fetchApi(url, {signal}) {
    assert.equal(url, '/api/catalog/installed-oci')
    return new Promise((resolve, reject) => requests.push({ signal, resolve, reject }))
  },
  Check: 'icon', ChevronRight: 'icon', Button: 'button',
  openLxcModalOnAppTab: vmid => opened.push(vmid),
  React: { Fragment: 'fragment', createElement(type, props, ...children) {
    const text = children.flat().filter(c => typeof c === 'string').join('')
    if (type === 'button') buttons[text] = props
    return text
  } },
}
require('node:vm').runInNewContext(code, scope)

function show(entry = item) {
  context = scope.exports.begin(page)
  buttons = {}
  const text = scope.exports.actions({item: entry, onRun: advanced => launches.push(advanced)})
  return { text, install: buttons[t('catalog.sheet.install')], advanced: buttons[t('catalog.sheet.installAdvanced')],
    badge: scope.exports.badge({item: entry}), retry: buttons[t('actions.retry')] }
}
function checkDisabled(disabled) {
  const view = show()
  assert.equal(view.install.disabled, disabled)
  assert.equal(view.advanced.disabled, disabled)
}
async function reply(data, request = requests.at(-1)) {
  if (data instanceof Error) request.reject(data)
  else request.resolve(data)
  await new Promise(resolve => setImmediate(resolve))
}

async function run() {
  show()
  page.capabilities.execute = true
  page.items = [{kind: 'cs'}] // PBS has no OCI applications.
  show()
  assert.equal(requests.length, 0)
  page.items = [item]
  checkDisabled(true)
  await reply({installed: ['demo']})
  checkDisabled(true)
  assert.equal(show().badge, t('catalog.sheet.installed'))
  assert.ok(show().text.includes(t('catalog.sheet.alreadyInstalled')))
  for (const other of [{kind:'pmx'}, {kind:'cs'}, {id:'demo-other'}]) {
    assert.equal(show({...item, ...other}).badge, null)
  }
  show().install.onClick()
  show().advanced.onClick()
  assert.equal(requests.length, 1)
  page.open = item
  checkDisabled(true)
  await reply({installed: []})
  assert.equal(show().badge, null)
  assert.equal(show({...item, installable:false}).advanced.disabled, true)
  checkDisabled(false)
  // An unchanged quiet load retains the same array. A newer catalog can
  // rename a recipe or change its identity while a launch check is pending.
  const before = requests.length
  show()
  assert.equal(requests.length, before)
  show().install.onClick()
  const obsolete = requests.at(-1)
  page.items = [{...item}, {...item, id: 'new'}]
  checkDisabled(true)
  assert.ok(obsolete.signal.aborted)
  assert.equal(requests.length, before + 2)
  await reply({installed: ['new']})
  await reply({installed: []}, obsolete)
  assert.ok(show(page.items[1]).badge)
  assert.deepEqual(launches, [])
  checkDisabled(false)
  show().install.onClick()
  checkDisabled(true)
  await reply({installed: ['demo']}) // Installed elsewhere before launch.
  checkDisabled(true)
  assert.deepEqual(launches, [])

  events.get('focus')()
  await reply({installed: []})
  show().advanced.onClick()
  const old = requests.at(-1)
  page.language = 'es'
  show()
  assert.ok(old.signal.aborted)
  await reply({installed: ['demo']})
  await reply({installed: []}, old)
  checkDisabled(true)
  assert.deepEqual(launches, [])
  browser.visibilityState = 'hidden'
  events.get('visibilitychange')()
  assert.equal(show().badge, null)
  browser.visibilityState = 'visible'
  events.get('visibilitychange')()
  for (const failure of [new Error('offline'), {installed: [null]}, {}]) {
    await reply(failure)
    checkDisabled(true)
    assert.ok(show().text.includes(t('catalog.sheet.checkInstalledError')))
    show().retry.onClick()
  }
  assert.equal(timers.size, 1)
  const [expire] = timers
  expire()
  checkDisabled(true)
  assert.ok(show().retry)
  await reply({installed: []})
  checkDisabled(true) // Timed-out reply cannot enable either action.
  show().retry.onClick()
  await reply({supported:false})
  checkDisabled(false)
  show().advanced.onClick()
  await reply({supported:false})
  assert.deepEqual(launches, [true])
  page.run = {item}
  page.open = null
  show()
  page.run = null
  checkDisabled(true)
  await reply({installed:['demo']})
  assert.ok(show().badge)
  page.open = item
  show()
  await reply({installed:[]})
  show().install.onClick()
  const stale = requests.at(-1)
  page.capabilities.execute = false
  assert.equal(show().badge, null)
  assert.ok(stale.signal.aborted)
  await reply({installed:[]}, stale)
  assert.deepEqual(launches, [true])
  assert.equal(events.size, 0)
  assert.equal(timers.size, 0)

  // The sheet links to every container, only when the Monitor sends them.
  page.capabilities.execute = true
  show()
  await reply({installed: ['demo'], guests: {demo: [120, 125]}})
  assert.equal(show().badge, t('catalog.sheet.installed'))
  let left = 0
  const sheet = () => { show(); buttons = {}; return scope.exports.badge({item, onLeave: () => { left += 1 }}) }
  const label = vmid => `${t('catalog.sheet.installed')} · CT ${vmid}`
  assert.equal(sheet(), label(120) + label(125))
  buttons[label(125)].onClick()
  assert.deepEqual([left, opened], [1, [125]])
  events.get('focus')()
  await reply({installed: ['demo']}) // An engine that does not list them.
  assert.equal(sheet(), t('catalog.sheet.installed'))
  page.capabilities.execute = false
  show()

  for (const {catalog} of Object.values(catalogs)) {
    for (const key of ['installed','alreadyInstalled','checkingInstalled','checkInstalledError']) assert.ok(catalog.sheet[key])
  }
  console.log('PASS MenuX OCI state, permissions, fresh launches, stale tabs, retries and old engines')
}
run().catch(error => { console.error(error); process.exitCode = 1 })
