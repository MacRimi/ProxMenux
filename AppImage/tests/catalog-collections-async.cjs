// Ejecutar desde AppImage con Node 22+: node --test tests/catalog-collections-async.cjs
// Si TypeScript está instalado globalmente, hay que incluirlo en NODE_PATH.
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
for (const name of functionNames) assert.ok(declarations.has(name), `falta la función real ${name}`)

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
const created = () => ({ id: 3, name: 'Nueva', is_default: false, item_keys: [ITEM_KEY], created_at: '2026-01-03', updated_at: '2026-01-03' })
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
    fetchApi: () => { throw new Error('fetchApi no configurado en la prueba') },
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

test('el TSX completo conserva una sintaxis válida', () => {
  transpile(source, { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext })
})

test('un GET que ya incluye el POST no duplica el id cuando llega el POST', async () => {
  const f = fixture({ collections: [], collectionsLoaded: false })
  const get = Promise.withResolvers()
  const post = Promise.withResolvers()
  const calls = []
  f.scope.fetchApi = (url, options = {}) => {
    calls.push({ url, method: options.method || 'GET' })
    return options.method === 'POST' ? post.promise : get.promise
  }

  const loading = f.api.reloadCollections()
  const creating = f.api.createCollectionFromPicker('Nueva')
  assert.deepEqual(calls.map(call => call.method), ['GET', 'POST'])

  get.resolve({ collections: [saved(), created()] })
  await loading
  assert.deepEqual(ids(f.state.collections), [1, 3])
  assert.ok(f.state.picker, 'el selector sigue abierto mientras el POST no termina')

  post.resolve({ collection: created() })
  await creating
  assert.deepEqual(ids(f.state.collections), [1, 3])
  assert.equal(new Set(ids(f.state.collections)).size, 2)
  assert.equal(f.state.picker, null)
  assert.equal(calls.filter(call => call.method === 'POST').length, 1)
})

test('un POST confirmado antes de la primera lectura no presenta la lista parcial como cargada', async () => {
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
  const creating = f.api.createCollectionFromPicker('Nueva')
  post.resolve({ collection: created() })
  await creating
  assert.deepEqual(ids(f.state.collections), [3])
  assert.equal(f.state.collectionsLoaded, false)

  reads[0].resolve({ collections: [saved(), created()] })
  await flush()
  assert.equal(reads.length, 2, 'la primera lectura quedó obsoleta por el POST')
  reads[1].resolve({ collections: [saved(), created()] })
  await loading
  assert.equal(f.state.collectionsLoaded, true)
  assert.deepEqual(ids(f.state.collections), [1, 3])
})

test('un segundo GET fallido no borra una mutación confirmada por una lectura obsoleta', async () => {
  const f = fixture()
  const reads = []
  f.scope.fetchApi = (url, options = {}) => {
    if (options.method === 'POST') return Promise.resolve({ collection: created() })
    const read = Promise.withResolvers()
    reads.push(read)
    return read.promise
  }

  const oldLoad = f.api.reloadCollections()
  await f.api.createCollectionFromPicker('Nueva')
  assert.deepEqual(ids(f.state.collections), [1, 3])

  reads[0].resolve({ collections: [saved()] })
  await flush()
  assert.equal(reads.length, 2, 'la lectura obsoleta se repite con la revisión actual')
  reads[1].reject(new Error('segundo GET fallido'))
  assert.equal(await oldLoad, null)

  assert.deepEqual(ids(f.state.collections), [1, 3], 'se conserva el último estado confirmado')
  assert.equal(f.state.collectionsLoadError, true)
})

test('un fallo ambiguo seguido de una recarga que confirma el cambio limpia el error y cierra el selector', async () => {
  const f = fixture()
  const post = Promise.withResolvers()
  const get = Promise.withResolvers()
  const calls = []
  f.scope.fetchApi = (url, options = {}) => {
    const method = options.method || 'GET'
    calls.push(method)
    return method === 'POST' ? post.promise : get.promise
  }

  const creating = f.api.createCollectionFromPicker('Nueva')
  post.reject(new Error('respuesta perdida'))
  await flush()
  assert.deepEqual(calls, ['POST', 'GET'])
  get.resolve({ collections: [saved(), created()] })
  await creating

  assert.equal(f.state.collectionError, '')
  assert.equal(f.state.collectionsLoadError, false)
  assert.equal(f.state.picker, null)
  assert.equal(f.state.collectionBusy, false)
  assert.deepEqual(ids(f.state.collections), [1, 3])
  assert.equal(calls.filter(method => method === 'POST').length, 1, 'no se invita a repetir el POST')
})

test('la reconciliación de una creación ambigua exige el nombre exacto solicitado', async () => {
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
    post.reject(new Error('respuesta perdida'))
    await flush()
    const stored = { ...created(), id: 99, name: storedName }
    get.resolve({ collections: [saved(), stored] })
    await creating
    return { f, calls }
  }

  for (const [requested, storedName] of [['Ä', 'ä'], ['Café', 'Cafe\u0301']]) {
    const { f, calls } = await reconcile(requested, storedName)
    assert.ok(f.state.picker, `${storedName} no debe confirmar la operación de ${requested}`)
    assert.equal(f.state.collectionError, 'catalog.collections.errors.generic')
    assert.equal(f.state.collectionBusy, false)
    assert.equal(calls.filter(method => method === 'POST').length, 1, 'no se invita a repetir el POST')
  }

  const { f } = await reconcile('Café', 'Café')
  assert.equal(f.state.collectionError, '')
  assert.equal(f.state.picker, null, 'el nombre idéntico sí confirma la operación')
  assert.equal(f.state.collectionBusy, false)
})

test('un fallo inicial mantiene lo desconocido y una lectura vacía exitosa fija un vacío real', async () => {
  const f = fixture({ collections: [], collectionsLoaded: false })
  const first = Promise.withResolvers()
  const second = Promise.withResolvers()
  const reads = [first, second]
  f.scope.fetchApi = () => reads.shift().promise

  const initial = f.api.reloadCollections()
  first.reject(new Error('sin conexión'))
  assert.equal(await initial, null)
  assert.deepEqual(ids(f.state.collections), [])
  assert.equal(f.state.collectionsLoaded, false, 'el vacío inicial sigue siendo desconocido')
  assert.equal(f.state.collectionsLoadError, true)

  const retry = f.api.reloadCollections()
  second.resolve({ collections: [] })
  assert.deepEqual(ids(await retry), [])
  assert.deepEqual(ids(f.state.collections), [])
  assert.equal(f.state.collectionsLoaded, true, 'ahora el vacío sí está confirmado')
  assert.equal(f.state.collectionsLoadError, false)
})

test('un DELETE rechazado usa el error específico y conserva el diálogo y la colección', async () => {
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

test('un DELETE ambiguo reconciliado como ausente limpia el error y cierra la vista y el diálogo', async () => {
  const target = custom()
  const f = fixture({ collections: [saved(), target], removeTarget: target, view: { type: 'collection', id: target.id } })
  const deletion = Promise.withResolvers()
  const get = Promise.withResolvers()
  f.scope.fetchApi = (url, options = {}) => options.method === 'DELETE' ? deletion.promise : get.promise

  const removing = f.api.confirmRemoveCollection()
  deletion.reject(new Error('respuesta perdida'))
  await flush()
  get.resolve({ collections: [saved()] })
  await removing

  assert.equal(f.state.removeError, '')
  assert.equal(f.state.removeTarget, null)
  assert.equal(f.state.view, null)
  assert.deepEqual(ids(f.state.collections), [1])
})

test('un renombrado ambiguo confirmado cierra el diálogo sin conservar el error', async () => {
  const target = custom()
  const renamed = { ...target, name: 'Renombrada' }
  const f = fixture({
    collections: [saved(), target],
    nameDialog: { mode: 'rename', collection: target },
    view: { type: 'collection', id: target.id },
  })
  const patch = Promise.withResolvers()
  const get = Promise.withResolvers()
  f.scope.fetchApi = (url, options = {}) => options.method === 'PATCH' ? patch.promise : get.promise

  const submitting = f.api.submitCollectionName('Renombrada')
  patch.reject(new Error('respuesta perdida'))
  await flush()
  get.resolve({ collections: [saved(), renamed] })
  await submitting

  assert.equal(f.state.collectionError, '')
  assert.equal(f.state.nameDialog, null)
  assert.equal(f.state.collections[1].name, 'Renombrada')
})

test('un renombrado ambiguo no se confirma si la recarga ya no encuentra la colección', async () => {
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

  const submitting = f.api.submitCollectionName('Renombrada')
  patch.reject(new Error('respuesta perdida'))
  await flush()
  get.resolve({ collections: [saved()] })
  await submitting

  assert.equal(f.state.collectionError, 'catalog.collections.errors.notFound')
  assert.equal(f.state.nameDialog, dialog, 'el diálogo no se cierra como si el renombrado hubiera tenido éxito')
  assert.equal(f.state.view, null, 'la recarga sí puede cerrar la vista obsoleta')
  assert.deepEqual(ids(f.state.collections), [1])
  assert.equal(f.state.collectionBusy, false)
})

test('el selector conserva el nombre al enviar para no borrarlo antes del resultado', () => {
  const setNameCalls = []
  const createdNames = []
  const React = {
    createElement: (type, props, ...children) => ({ type, props: { ...(props || {}), children } }),
  }
  const scope = {
    React,
    useT: () => key => key,
    useState: () => ['  Nueva  ', value => setNameCalls.push(value)],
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
  assert.deepEqual(createdNames, ['Nueva'])
  assert.deepEqual(setNameCalls, [], 'no se limpia el campo antes de conocer el resultado')
})

test('los nueve idiomas tienen carga, error de lectura y error específico de borrado', () => {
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
    assert.ok(collections.deleteConfirm.includes('{name}'), `${locale}: se conserva el placeholder de confirmación`)
  }
})
