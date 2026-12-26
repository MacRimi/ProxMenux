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
    const collections = catalog.collections
    assert.equal(typeof collections.loading, 'string', locale)
    assert.equal(typeof collections.loadError, 'string', locale)
    assert.equal(typeof collections.errors.deleteFailed, 'string', locale)
    assert.notEqual(collections.errors.deleteFailed, collections.errors.generic, locale)
    assert.ok(collections.deleteConfirm.includes('{name}'), `${locale}: the confirmation placeholder is kept`)
  }
})
