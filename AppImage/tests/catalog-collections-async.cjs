// Run from AppImage with Node 22+: node --test tests/catalog-collections-async.cjs
// If TypeScript is installed globally, include it in NODE_PATH.
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')

const root = path.resolve(__dirname, '..')
const filename = path.join(root, 'components/catalog-tab.tsx')
const source = fs.readFileSync(filename, 'utf8')
const tree = ts.createSourceFile(filename, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const functionNames = [
  'sortCollections', 'addCollection', 'updateCollection', 'sameCollectionName', 'removeCollection',
  'collectionMessage', 'isAmbiguousCollectionFailure', 'reloadCollections', 'collectionFailed',
  'toggleCollection', 'createCollectionFromPicker', 'submitCollectionName', 'confirmRemoveCollection',
  'CollectionPicker',
]
const declarations = new Map()
function collect(node) {
  if (ts.isFunctionDeclaration(node) && node.name && functionNames.includes(node.name.text)) {
    declarations.set(node.name.text, node.getText(tree))
  }
  ts.forEachChild(node, collect)
}
collect(tree)
for (const name of functionNames) assert.ok(declarations.has(name), `missing real function ${name}`)

function transpile(program, options = {}) {
  const result = ts.transpileModule(program, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None, ...options },
    reportDiagnostics: true,
    fileName: filename,
  })
  const errors = (result.diagnostics || []).filter(diagnostic => diagnostic.category === ts.DiagnosticCategory.Error)
  assert.deepEqual(errors.map(error => ts.flattenDiagnosticMessageText(error.messageText, '\n')), [])
  return result.outputText
}

const ITEM_KEY = 'oci.example'
const saved = () => ({ id: 1, name: 'Saved', is_default: true, item_keys: [], created_at: '2026-01-01', updated_at: '2026-01-01' })
const custom = () => ({ id: 2, name: 'Custom', is_default: false, item_keys: [], created_at: '2026-01-02', updated_at: '2026-01-02' })
const created = () => ({ id: 3, name: 'New', is_default: false, item_keys: [ITEM_KEY], created_at: '2026-01-03', updated_at: '2026-01-03' })
const ids = collections => Array.from(collections || [], collection => collection.id)
const flush = async () => {
  for (let turn = 0; turn < 5; turn += 1) await new Promise(resolve => setImmediate(resolve))
}

function fixture(options = {}) {
  const state = {
    collections: Object.hasOwn(options, 'collections') ? options.collections : [saved()],
    collectionsLoaded: Object.hasOwn(options, 'collectionsLoaded') ? options.collectionsLoaded : true,
    picker: Object.hasOwn(options, 'picker') ? options.picker : { key: ITEM_KEY, name: 'Example' },
    nameDialog: options.nameDialog || null,
    removeTarget: options.removeTarget || null,
    view: options.view || null,
    collectionBusy: false,
    removeBusy: false,
    collectionError: '',
    removeError: '',
    collectionsLoadError: false,
  }
  const scope = {
    console,
    canSaveCollections: true,
    t: key => key,
    collectionsRevision: { current: 0 },
    collectionsLoad: { current: 0 },
    collectionsActive: { current: true },
    fetchApi: () => { throw new Error('fetchApi not configured in the test') },
  }
  for (const key of ['collections', 'collectionsLoaded', 'picker', 'nameDialog', 'removeTarget', 'view', 'collectionBusy', 'removeBusy']) {
    Object.defineProperty(scope, key, { get: () => state[key] })
  }
  const apply = (current, value) => typeof value === 'function' ? value(current) : value
  Object.assign(scope, {
    setCollections: value => { state.collections = apply(state.collections, value) },
    setCollectionsLoaded: value => { state.collectionsLoaded = value },
    setCollectionsLoadError: value => { state.collectionsLoadError = value },
    setPicker: value => { state.picker = apply(state.picker, value) },
    setNameDialog: value => { state.nameDialog = apply(state.nameDialog, value) },
    setRemoveTarget: value => { state.removeTarget = apply(state.removeTarget, value) },
    setView: value => { state.view = apply(state.view, value) },
    setCollectionBusy: value => { state.collectionBusy = value },
    setRemoveBusy: value => { state.removeBusy = value },
    setCollectionError: value => { state.collectionError = value },
    setRemoveError: value => { state.removeError = value },
  })
  const logicNames = functionNames.filter(name => name !== 'CollectionPicker')
  const program = logicNames.map(name => declarations.get(name)).join('\n')
    + `\nglobalThis.api = { ${logicNames.join(', ')} };`
  vm.runInContext(transpile(program), vm.createContext(scope), { filename: 'catalog-collections-logic.js' })
  return { state, scope, api: scope.api }
}

function findElement(node, type) {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findElement(child, type)
      if (found) return found
    }
    return null
  }
  if (!node || typeof node !== 'object') return null
  if (node.type === type) return node
  return findElement(node.props && node.props.children, type)
}

test('the full TSX keeps valid syntax', () => {
  transpile(source, { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext })
})

test('a GET that already includes the POST does not duplicate the id when the POST arrives', async () => {
  const f = fixture({ collections: [], collectionsLoaded: false })
  const get = Promise.withResolvers()
  const post = Promise.withResolvers()
  const calls = []
  f.scope.fetchApi = (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET' })
    return options.method === 'POST' ? post.promise : get.promise
  }

  const loading = f.api.reloadCollections()
  const creating = f.api.createCollectionFromPicker('New')
  assert.deepEqual(calls.map(call => call.method), ['GET', 'POST'])

  get.resolve({ collections: [saved(), created()] })
  await loading
  assert.deepEqual(ids(f.state.collections), [1, 3])
  assert.ok(f.state.picker, 'the picker stays open while the POST has not finished')

  post.resolve({ collection: created() })
  await creating
  assert.deepEqual(ids(f.state.collections), [1, 3])
  assert.equal(new Set(ids(f.state.collections)).size, 2)
  assert.equal(f.state.picker, null)
  assert.equal(calls.filter(call => call.method === 'POST').length, 1)
})

test('a POST confirmed before the first read does not present the partial list as loaded', async () => {
  const f = fixture({ collections: [], collectionsLoaded: false })
  const post = Promise.withResolvers()
  const reads = []
  f.scope.fetchApi = (url, options = {}) => {
    if (options.method === 'POST') return post.promise
    const read = Promise.withResolvers()
    reads.push(read)
    return read.promise
  }

  const loading = f.api.reloadCollections()
  const creating = f.api.createCollectionFromPicker('New')
  post.resolve({ collection: created() })
  await creating
  assert.deepEqual(ids(f.state.collections), [3])
  assert.equal(f.state.collectionsLoaded, false)

  reads[0].resolve({ collections: [saved(), created()] })
  await flush()
  assert.equal(reads.length, 2, 'the first read became stale because of the POST')
  reads[1].resolve({ collections: [saved(), created()] })
  await loading
  assert.equal(f.state.collectionsLoaded, true)
  assert.deepEqual(ids(f.state.collections), [1, 3])
})

test('a second failed GET does not erase a mutation confirmed by a stale read', async () => {
  const f = fixture()
  const reads = []
  f.scope.fetchApi = (url, options = {}) => {
    if (options.method === 'POST') return Promise.resolve({ collection: created() })
    const read = Promise.withResolvers()
    reads.push(read)
    return read.promise
  }

  const oldLoad = f.api.reloadCollections()
  await f.api.createCollectionFromPicker('New')
  assert.deepEqual(ids(f.state.collections), [1, 3])

  reads[0].resolve({ collections: [saved()] })
  await flush()
  assert.equal(reads.length, 2, 'the stale read is repeated with the current revision')
  reads[1].reject(new Error('second GET failed'))
  assert.equal(await oldLoad, null)

  assert.deepEqual(ids(f.state.collections), [1, 3], 'the last confirmed state is kept')
  assert.equal(f.state.collectionsLoadError, true)
})

test('an ambiguous failure followed by a reload that confirms the change clears the error and closes the picker', async () => {
  const f = fixture()
  const post = Promise.withResolvers()
  const get = Promise.withResolvers()
  const calls = []
  f.scope.fetchApi = (url, options = {}) => {
    const method = options.method || 'GET'
    calls.push(method)
    return method === 'POST' ? post.promise : get.promise
  }

  const creating = f.api.createCollectionFromPicker('New')
  post.reject(new Error('lost response'))
  await flush()
  assert.deepEqual(calls, ['POST', 'GET'])
  get.resolve({ collections: [saved(), created()] })
  await creating

  assert.equal(f.state.collectionError, '')
  assert.equal(f.state.collectionsLoadError, false)
  assert.equal(f.state.picker, null)
  assert.equal(f.state.collectionBusy, false)
  assert.deepEqual(ids(f.state.collections), [1, 3])
  assert.equal(calls.filter(method => method === 'POST').length, 1, 'the user is not invited to repeat the POST')
})

test('reconciliation of an ambiguous creation requires the exact requested name', async () => {
  async function reconcile(requested, storedName) {
    const f = fixture()
    const post = Promise.withResolvers()
    const get = Promise.withResolvers()
    const calls = []
    f.scope.fetchApi = (url, options = {}) => {
      const method = options.method || 'GET'
      calls.push(method)
      return method === 'POST' ? post.promise : get.promise
    }

    const creating = f.api.createCollectionFromPicker(requested)
    post.reject(new Error('lost response'))
    await flush()
    const stored = { ...created(), id: 99, name: storedName }
    get.resolve({ collections: [saved(), stored] })
    await creating
    return { f, calls }
  }

  for (const [requested, storedName] of [['Ä', 'ä'], ['Café', 'Cafe\u0301']]) {
    const { f, calls } = await reconcile(requested, storedName)
    assert.ok(f.state.picker, `${storedName} must not confirm the operation for ${requested}`)
    assert.equal(f.state.collectionError, 'catalog.collections.errors.generic')
    assert.equal(f.state.collectionBusy, false)
    assert.equal(calls.filter(method => method === 'POST').length, 1, 'the user is not invited to repeat the POST')
  }

  const { f } = await reconcile('Café', 'Café')
  assert.equal(f.state.collectionError, '')
  assert.equal(f.state.picker, null, 'the identical name does confirm the operation')
  assert.equal(f.state.collectionBusy, false)
})

test('an initial failure keeps the unknown state and a successful empty read establishes a real empty list', async () => {
  const f = fixture({ collections: [], collectionsLoaded: false })
  const first = Promise.withResolvers()
  const second = Promise.withResolvers()
  const reads = [first, second]
  f.scope.fetchApi = () => reads.shift().promise

  const initial = f.api.reloadCollections()
  first.reject(new Error('offline'))
  assert.equal(await initial, null)
  assert.deepEqual(ids(f.state.collections), [])
  assert.equal(f.state.collectionsLoaded, false, 'the initial empty state is still unknown')
  assert.equal(f.state.collectionsLoadError, true)

  const retry = f.api.reloadCollections()
  second.resolve({ collections: [] })
  assert.deepEqual(ids(await retry), [])
  assert.deepEqual(ids(f.state.collections), [])
  assert.equal(f.state.collectionsLoaded, true, 'now the empty list is confirmed')
  assert.equal(f.state.collectionsLoadError, false)
})

test('a rejected DELETE uses the specific error and keeps the dialog and the collection', async () => {
  const target = custom()
  const f = fixture({ collections: [saved(), target], removeTarget: target, view: { type: 'collection', id: target.id } })
  f.scope.fetchApi = () => Promise.reject({ status: 400, body: { error: 'unexpected' } })

  await f.api.confirmRemoveCollection()
  assert.equal(f.state.removeError, 'catalog.collections.errors.deleteFailed')
  assert.notEqual(f.state.removeError, 'catalog.collections.errors.generic')
  assert.equal(f.state.removeTarget, target)
  assert.deepEqual(ids(f.state.collections), [1, 2])
  assert.equal(f.state.removeBusy, false)
})

test('an ambiguous DELETE reconciled as absent clears the error and closes the view and dialog', async () => {
  const target = custom()
  const f = fixture({ collections: [saved(), target], removeTarget: target, view: { type: 'collection', id: target.id } })
  const deletion = Promise.withResolvers()
  const get = Promise.withResolvers()
  f.scope.fetchApi = (url, options = {}) => options.method === 'DELETE' ? deletion.promise : get.promise

  const removing = f.api.confirmRemoveCollection()
  deletion.reject(new Error('lost response'))
  await flush()
  get.resolve({ collections: [saved()] })
  await removing

  assert.equal(f.state.removeError, '')
  assert.equal(f.state.removeTarget, null)
  assert.equal(f.state.view, null)
  assert.deepEqual(ids(f.state.collections), [1])
})

test('a confirmed ambiguous rename closes the dialog without keeping the error', async () => {
  const target = custom()
  const renamed = { ...target, name: 'Renamed' }
  const f = fixture({
    collections: [saved(), target],
    nameDialog: { mode: 'rename', collection: target },
    view: { type: 'collection', id: target.id },
  })
  const patch = Promise.withResolvers()
  const get = Promise.withResolvers()
  f.scope.fetchApi = (url, options = {}) => options.method === 'PATCH' ? patch.promise : get.promise

  const submitting = f.api.submitCollectionName('Renamed')
  patch.reject(new Error('lost response'))
  await flush()
  get.resolve({ collections: [saved(), renamed] })
  await submitting

  assert.equal(f.state.collectionError, '')
  assert.equal(f.state.nameDialog, null)
  assert.equal(f.state.collections[1].name, 'Renamed')
})

test('an ambiguous rename is not confirmed if the reload no longer finds the collection', async () => {
  const target = custom()
  const dialog = { mode: 'rename', collection: target }
  const f = fixture({
    collections: [saved(), target],
    nameDialog: dialog,
    view: { type: 'collection', id: target.id },
  })
  const patch = Promise.withResolvers()
  const get = Promise.withResolvers()
  f.scope.fetchApi = (url, options = {}) => options.method === 'PATCH' ? patch.promise : get.promise

  const submitting = f.api.submitCollectionName('Renamed')
  patch.reject(new Error('lost response'))
  await flush()
  get.resolve({ collections: [saved()] })
  await submitting

  assert.equal(f.state.collectionError, 'catalog.collections.errors.notFound')
  assert.equal(f.state.nameDialog, dialog, 'the dialog is not closed as if the rename had succeeded')
  assert.equal(f.state.view, null, 'the reload may close the stale view')
  assert.deepEqual(ids(f.state.collections), [1])
  assert.equal(f.state.collectionBusy, false)
})

test('the picker keeps the name on submit so it is not cleared before knowing the result', () => {
  const setNameCalls = []
  const createdNames = []
  const React = {
    createElement: (type, props, ...children) => ({ type, props: { ...(props || {}), children } }),
  }
  const scope = {
    React,
    useT: () => key => key,
    useState: () => ['  New  ', value => setNameCalls.push(value)],
    Dialog: 'Dialog', DialogContent: 'DialogContent', DialogFooter: 'DialogFooter',
    DialogHeader: 'DialogHeader', DialogTitle: 'DialogTitle', Button: 'Button', Input: 'Input', Label: 'Label',
    Check: 'Check', Loader2: 'Loader2', cancelButtonClass: '',
  }
  const program = declarations.get('CollectionPicker') + '\nglobalThis.CollectionPicker = CollectionPicker;'
  vm.runInContext(transpile(program, { jsx: ts.JsxEmit.React }), vm.createContext(scope))
  const element = scope.CollectionPicker({
    item: { key: ITEM_KEY, name: 'Example' }, collections: [saved()], loaded: true, canEdit: true, busy: false,
    error: '', loadError: false, onRetryLoad: () => {}, onToggle: () => {},
    onCreate: name => createdNames.push(name), onClose: () => {},
  })
  const form = findElement(element, 'form')
  assert.ok(form)
  form.props.onSubmit({ preventDefault: () => {} })
  assert.deepEqual(createdNames, ['New'])
  assert.deepEqual(setNameCalls, [], 'the field is not cleared before knowing the result')
})

test('all nine languages have loading, read error and specific delete error', () => {
  const expected = ['de', 'en', 'es', 'fr', 'it', 'pt', 'ru', 'sk', 'sv']
  const locales = fs.readdirSync(path.join(root, 'messages')).filter(locale =>
    fs.existsSync(path.join(root, 'messages', locale, 'common.json')))
  assert.deepEqual(locales.sort(), expected)
  for (const locale of locales) {
    const catalog = JSON.parse(fs.readFileSync(path.join(root, 'messages', locale, 'common.json'), 'utf8')).catalog
    for (const key of ['title', 'check', 'remove', 'help', 'empty', 'unavailable', 'failed', 'full',
      'selectApps', 'selectAll', 'noneEligible', 'custom', 'unattended', 'addCustom', 'addUnattended', 'customHelp', 'unattendedHelp', 'installSection', 'installAll', 'changed']) {
      assert.ok(catalog.later[key]?.trim(), locale + ' lacks catalog.later.' + key)
    }
    const collections = catalog.collections
    assert.equal(typeof collections.loading, 'string', locale)
    assert.equal(typeof collections.loadError, 'string', locale)
    assert.equal(typeof collections.errors.deleteFailed, 'string', locale)
    assert.notEqual(collections.errors.deleteFailed, collections.errors.generic, locale)
    assert.ok(collections.deleteConfirm.includes('{name}'), `${locale}: the confirmation placeholder is kept`)
  }
})

// Render the actual hook and queue handlers without creating a DOM or touching
// the host. A terminal closing is only a reason to check, never proof of success.
function queueFixture(fetchApi) {
  const values = [], refs = [], effects = []
  const installed = new Set()
  const window = Object.assign(new EventTarget(), { setTimeout, clearTimeout })
  let stateIndex, refIndex, effectIndex
  const scope = {
    React: { createElement: (type, props, ...children) => ({ type, props: { ...props, children } }) },
    ArrowUp: 'ArrowUp', ArrowDown: 'ArrowDown', Button: 'Button', QueueError: 'QueueError', ItemIcon: 'ItemIcon', Check: 'Check',
    InstalledOciContext: {}, useContext: () => ({ status: installed }),
    Dialog: 'Dialog', DialogTrigger: 'DialogTrigger', DialogContent: 'DialogContent', DialogHeader: 'DialogHeader', DialogTitle: 'DialogTitle',
    DialogFooter: 'DialogFooter', Checkbox: 'Checkbox', Switch: 'Switch', Label: 'Label', cancelButtonClass: '',
    useMemo(fn, deps) {
      const memo = scope.useRef(null)
      if (!memo.current || deps.some((d, i) => memo.current.deps[i] !== d)) memo.current = {deps, value: fn()}
      return memo.current.value
    },
    useT: () => key => key, fetchApi, window, document: new EventTarget(), AbortController, URLSearchParams,
    useState(initial) {
      const index = stateIndex++
      if (!(index in values)) values[index] = initial
      return [values[index], value => { values[index] = typeof value === 'function' ? value(values[index]) : value }]
    },
    QueueStartup: 'QueueStartup',
    useRef(initial) { return refs[refIndex++] ??= { current: initial } },
    useEffect(callback, deps) {
      const index = effectIndex++, previous = effects[index]
      if (previous && deps.every((value, i) => value === previous.deps[i])) return
      previous?.cleanup?.()
      effects[index] = { deps, cleanup: callback() }
    },
  }
  const names = ['queueModes', 'useInstallLater', 'InstallerQueue', 'QueueToggle', 'QueueCollection']
  const program = names.map(name => tree.statements.find(
    node => ts.isFunctionDeclaration(node) && node.name?.text === name).getText(tree)).join('\n')
  vm.runInContext(transpile(program, { jsx: ts.JsxEmit.React }), vm.createContext(scope))
  return {
    render(reviewing, terminal = false, enabled = true) {
      stateIndex = refIndex = effectIndex = 0
      return scope.useInstallLater(enabled, reviewing, terminal)
    },
    queue(queue, onRun, blocked = false, attempts = []) {
      stateIndex = refIndex = effectIndex = 0
      const items = ['a','b','c','d'].map(id => ({key: 'oci:' + id, id, kind: 'oci'}))
      return scope.InstallerQueue({ queue, items, onRun, blocked, attempts })
    },
    toggle(queue, sheet = false) {
      stateIndex = refIndex = effectIndex = 0
      return scope.QueueToggle({queue, sheet, item: {key:'oci:a', id:'a', kind:'oci'}})
    },
    collection(queue, items, onAdded) {
      stateIndex = refIndex = effectIndex = 0
      return scope.QueueCollection({queue, items, onAdded})
    },
    modes: scope.queueModes,
    focus: () => window.dispatchEvent(new Event('focus')),
    close: () => effects.forEach(effect => effect.cleanup?.()),
  }
}

test('paused and interrupted queues require manual review before any section starts', () => {
  const f = queueFixture()
  const entries = [{ mode: 'custom', id: 1, item_key: 'oci:a', status: 'needs_input' }]
  const view = f.queue({ entries, request: assert.fail, busy: false, error: '' }, assert.fail, true)
  for (const label of ['catalog.later.installAll', 'catalog.later.installSection']) {
    const button = queueButtons(view, label)[0]
    assert.equal(button.props.disabled, true)
    button.props.onClick()
  }
  f.close()
})

test('queue history and results are translated in all catalog languages', () => {
  for (const locale of ['de', 'en', 'es', 'fr', 'it', 'pt', 'ru', 'sk', 'sv']) {
    const { catalog } = JSON.parse(fs.readFileSync(path.join(root, 'messages', locale, 'common.json'), 'utf8'))
    assert.match(catalog.later.installerExit, /\{code\}/)
    for (const key of ['profile', 'inherit', 'profileHelp', 'startup', 'recipeDefault', 'startupHelp', 'startupReload',
      'history', 'pause', 'paused', 'resume', 'running', 'completed', 'failure', 'cancelled', 'interrupted']) {
      assert.ok(catalog.later[key]?.trim(), locale + ' lacks catalog.later.' + key)
    }
  }
})

test('install later rechecks the queue on terminal close and retries only after user input', async () => {
  const row = { id: 8, item_key: 'oci:a', mode: 'custom', status: 'needs_input' }
  const calls = []
  let entries = [row], fail = false
  const f = queueFixture(async (endpoint, options) => {
    assert.equal(endpoint, '/api/catalog/collections/install-later')
    calls.push(options.body ? JSON.parse(options.body) : 'read')
    if (fail) throw Error('private data')
    return { entries }
  })
  assert.equal(f.render(false, false, false), null)
  assert.equal(calls.length, 0)
  f.render(false)
  await flush()
  f.render(true)
  await flush()
  assert.deepEqual(ids(f.render(true).entries), [8])
  f.render(true, true)
  f.render(true)
  await flush()
  assert.deepEqual(ids(f.render(true).entries), [8], 'cancellation keeps the app')
  assert.deepEqual(calls, ['read', { check: true }, { check: true }])
  fail = true
  assert.equal(await f.render(true).request({ check: true }), null)
  assert.equal(f.render(true).error, 'failed')
  assert.deepEqual(ids(f.render(true).entries), [8])
  fail = false
  entries = []
  f.focus()  // a different window completed the installation
  await flush()
  assert.deepEqual(ids(f.render(true).entries), [])
  assert.equal(f.render(true).error, '')
  f.close()
})

test('a late read never overwrites a new review, even if the request ignores abort', async () => {
  let finish
  const f = queueFixture((_, options) => options.body
    ? Promise.resolve({ entries: [{ id: 3, item_key: 'oci:a', mode: 'custom', status: 'needs_input' }] })
    : new Promise(resolve => { finish = resolve }))
  f.render(false)
  f.render(true)
  await flush()
  finish({ entries: [] })
  await flush()
  assert.deepEqual(ids(f.render(true).entries), [3])
  assert.equal(f.render(true).busy, false)
  f.close()
})

test('retry checks just the chosen app and never launches a neighbor or replacement', async () => {
  const prior = { id: 1, item_key: 'oci:a', mode: 'custom', status: 'unavailable' }
  const target = { id: 2, item_key: 'oci:b', mode: 'custom', status: 'needs_input' }
  const next = { id: 3, item_key: 'oci:c', mode: 'custom', status: 'needs_input' }
  const attempt = { app: 'b', mode: 'custom', result: 'failed' }
  for (const [result, dismiss, expected] of [
    [[prior, next], false, []], // inventory confirmed the target is already installed
    [[prior, { ...target, id: 4 }, next], false, []],
    [[{ ...target, item_key: 'oci:d' }], false, []],
    [[{ ...target, mode: 'unattended' }], false, []],
    [[{ ...target, status: 'unavailable' }], false, []],
    [null, false, []], [[target], true, []],
    [[prior, target, next], false, [['custom:b', [target.id]]]],
  ]) {
    const f = queueFixture()
    const starts = []
    let checks = 0
    const queue = { entries: [prior, target, next], busy: false, error: '', request(action) {
      assert.equal(action.check, true)
      checks++
      return Promise.resolve(result)
    } }
    const render = (blocked, attempts) => f.queue(queue, (_, batch, ids) => starts.push([batch, ids && Array.from(ids)]), blocked, attempts)
    const buttons = (blocked, attempts) => queueButtons(render(blocked, attempts), 'actions.retry')
    assert.equal(buttons(false, [attempt]).length, 1, 'a failed app needs an individual retry action')
    assert.equal(buttons(false, [{ ...attempt, app: 'a' }])[0].props.disabled, true)
    assert.equal(buttons(false, [{ ...attempt, result: 'completed' }, attempt]).length, 0)
    assert.equal(buttons(false, [{ ...attempt, mode: 'unattended' }]).length, 0)
    assert.equal(buttons(true, [{ ...attempt, result: 'interrupted' }])[0].props.disabled, true)
    assert.equal(buttons(false, [{ ...attempt, result: 'cancelled' }])[0].props.disabled, false)
    const view = render(false, [attempt])
    assert.equal(queueButtons(view, 'catalog.later.installSection')[0].props.disabled, true)
    const retries = queueButtons(view, 'actions.retry')
    assert.equal(retries.length, 1)
    retries[0].props.onClick()
    if (dismiss) f.close()
    await flush()
    assert.equal(checks, 1)
    assert.deepEqual(starts, expected)
    f.close()
  }
})

test('starting requires the same checked entry and cannot reopen a dismissed queue', async () => {
  const row = { id: 9, item_key: 'oci:a', mode: 'custom', status: 'needs_input' }
  const starts = []
  for (const [result, dismiss, expected] of [
    [[], false, 0], [[{ ...row, id: 10 }], false, 0],
    [[{ ...row, mode: 'unattended' }], false, 0], [[{ ...row, status: 'unavailable' }], false, 0], [null, false, 0],
    [[row], true, 0], [[row], false, 1],
  ]) {
    const f = queueFixture()
    let checks = 0
    const queue = { entries: [row], busy: false, error: '', request(action) {
      assert.equal(action.check, true)
      checks++
      return Promise.resolve(result)
    } }
    const view = f.queue(queue, (item, batch) => starts.push([item.id, batch]))
    queueButtons(view,'catalog.later.installAll')[0].props.onClick()
    if (dismiss) f.close()
    await flush()
    assert.equal(checks, 1)
    assert.equal(starts.length, expected)
    f.close()
  }
  assert.deepEqual(starts, [['a', 'custom:a']])
})

function queueButtons(view, label) {
  const buttons = []
  function visit(element) {
    if (Array.isArray(element)) return element.forEach(visit)
    if (['button', 'Button'].includes(element?.type) && (!label || element.props.children.includes(label))) buttons.push(element)
    if (element?.props) visit(element.props.children)
  }
  visit(view)
  return buttons
}

test('moving an app sends only the ordered neighbors of its own mode', () => {
  const entries = ['a', 'b', 'c'].map((slug, id) => ({
    id: id + 1, item_key: 'oci:' + slug, mode: id % 2 ? 'custom' : 'unattended', status: 'needs_input',
  }))
  const f = queueFixture()
  const calls = []
  const view = f.queue({ entries, request: action => calls.push(JSON.stringify(action)) }, assert.fail)
  const controls = queueButtons(view).filter(x => x.props['aria-label']?.startsWith('pveAccounts.move'))
  assert.deepEqual(controls.map(x => x.props.disabled), [true, false, false, true])
  controls[1].props.onClick()
  controls[2].props.onClick()
  assert.deepEqual(calls, ['{"swap":[1,3]}', '{"swap":[1,3]}'])
  f.close()
})

test('install all and each section preserve order and reject stale batches', async () => {
  const entries = ['a', 'b', 'c', 'd'].map((slug, id) => ({
    id: id + 1, item_key: 'oci:' + slug, mode: id % 2 ? 'custom' : 'unattended', status: 'needs_input',
  }))
  const f = queueFixture()
  const launches = []
  let current = entries
  const queue = { entries, request: async () => current, busy: false, error: '' }
  const render = () => f.queue(queue, (_, batch, ids) => launches.push([batch, ids && Array.from(ids)]))
  const all = () => queueButtons(render(), 'catalog.later.installAll')[0]
  await all().props.onClick()
  await flush()
  for (const section of queueButtons(render(), 'catalog.later.installSection')) {
    section.props.onClick()
    await flush()
  }
  for (current of [entries.slice(1), [...entries].reverse(), [...entries, { ...entries[0], id: 8 }]]) {
    all().props.onClick()
    await flush()
  }
  entries[0].status = 'unavailable'
  assert.equal(all().props.disabled, true)
  assert.deepEqual(queueButtons(render(), 'catalog.later.installSection').map(x => x.props.disabled), [false, true])
  assert.deepEqual(launches, [
    ['custom:b,custom:d,unattended:a,unattended:c', [2, 4, 1, 3]],
    ['custom:b,custom:d', [2, 4]],
    ['unattended:a,unattended:c', [1, 3]],
  ])
  f.close()
})

test('OCI picker prefers custom, details respect mode support and existing rows can always be removed', async () => {
  for (const modes of [[], ['custom'], ['custom', 'unattended']]) {
    const f = queueFixture(async url => {
      assert.equal(url, '/api/catalog/oci-install-plan?item=oci%3Aa')
      return {items: [{key:'oci:a',status:'needs_input',queue_modes:modes}]}
    })
    const actions = []
    const queue = {entries:[], busy:false, request: payload => actions.push(JSON.parse(JSON.stringify(payload)))}
    f.toggle(queue)
    await flush()
    const buttons = queueButtons(f.toggle(queue,true))
    assert.equal(buttons.length, modes.length)
    for (const button of buttons) button.props.onClick()
    assert.deepEqual(actions, modes.map(mode => ({add:'oci:a', mode})))
    const quick = queueButtons(f.toggle(queue))
    if (modes.length) {
      quick[0].props.onClick()
      assert.deepEqual(actions.at(-1), {add:'oci:a', mode:'custom'})
    } else assert.equal(quick.length, 0)
    queue.entries.push({id: 44, item_key:'oci:a', mode:'custom'})
    queueButtons(f.toggle(queue))[0].props.onClick()
    assert.deepEqual(actions.at(-1), {remove:44})
    f.close()
  }
})

test('switching collection mode clears the selection and sends only eligible apps in saved order', async () => {
  const items = ['c','a','b'].map(id => ({key: 'oci:' + id, id, kind: 'oci'}))
  const f = queueFixture(async () => ({items: items.map(({key}) => ({
    key, status: 'needs_input', queue_modes: key === 'oci:a' ? ['custom'] : ['custom', 'unattended'],
  }))}))
  const calls = []
  const queue = {entries: [], request: action => { calls.push(JSON.parse(JSON.stringify(action))); return [] }}
  let added = 0
  const render = () => f.collection(queue, items, () => { added++ })
  const button = label => queueButtons(render(), 'catalog.later.' + label)[0].props
  const control = type => findElement(render(), type).props
  control('Dialog').onOpenChange(true)
  render()
  await flush()
  control('Checkbox').onCheckedChange(true)
  assert.equal(button('addCustom').disabled, false)
  control('Switch').onCheckedChange(true)
  assert.equal(button('addUnattended').disabled, true)
  control('Checkbox').onCheckedChange(true)
  button('addUnattended').onClick()
  await flush()
  assert.deepEqual(calls, [{add_many:['oci:c','oci:b'], mode:'unattended'}])
  assert.equal(added, 1)
  f.close()
})

test('collection preview preserves saved order, limits lookups and fails closed on mixed results', async () => {
  const keys = Array.from({length: 103}, (_, i) => 'oci:app' + i)
  const batches = []
  let reverse = false
  const f = queueFixture(async url => {
    const batch = new URL(url, 'https://example.test').searchParams.getAll('item')
    batches.push(batch.length)
    if (reverse) batch.reverse()
    return {items: batch.map(key => ({ key, status: key === keys[0] ? 'installed' : 'needs_input',
      queue_modes: key === keys[55] ? ['unattended'] : ['custom'] }))}
  })
  const modes = await f.modes(keys)
  assert.deepEqual(batches, [50, 50, 3])
  assert.deepEqual([...modes.keys()], keys)
  assert.deepEqual(keys.filter(key => modes.get(key).includes('custom')), keys.filter((_, i) => i !== 0 && i !== 55))
  reverse = true
  await assert.rejects(f.modes(keys))
})
