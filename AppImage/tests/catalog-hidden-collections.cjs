// Ejecutar desde AppImage con NODE_PATH apuntando a la instalación global de TypeScript.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const test = require('node:test')
const ts = require('typescript')

const root = path.resolve(__dirname, '..')
const source = fs.readFileSync(path.join(root, 'components/catalog-tab.tsx'), 'utf8')
const ast = ts.createSourceFile('catalog-tab.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
const en = JSON.parse(fs.readFileSync(path.join(root, 'messages/en/common.json'), 'utf8'))
const React = {
  createElement: (tag, props, ...children) => ({ tag, props: { ...props, children } }),
}

function compile(code) {
  const result = ts.transpileModule(code, {
    compilerOptions: {
      jsx: ts.JsxEmit.React,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
    reportDiagnostics: true,
  })
  const errors = (result.diagnostics || []).filter(diagnostic => diagnostic.category === ts.DiagnosticCategory.Error)
  assert.deepEqual(errors.map(error => ts.flattenDiagnosticMessageText(error.messageText, '\n')), [])
  return result.outputText
}

function only(found, description) {
  assert.equal(found.length, 1, `Se esperaba una única coincidencia para ${description}: ${found.length}`)
  return found[0]
}

function functionSource(name) {
  const found = []
  function visit(node) {
    if (ts.isFunctionDeclaration(node) && node.name?.getText(ast) === name) found.push(node.getText(ast))
    ts.forEachChild(node, visit)
  }
  visit(ast)
  return only(found, `la función ${name}`)
}

function variableSource(name, marker) {
  const found = []
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(ast) === name && node.getText(ast).includes(marker)) {
      found.push(node.getText(ast))
    }
    ts.forEachChild(node, visit)
  }
  visit(ast)
  return only(found, `la variable ${name}`)
}

function jsxSource(tag, marker) {
  const found = []
  function visit(node) {
    if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
      const opening = ts.isJsxElement(node) ? node.openingElement : node
      if (opening.tagName.getText(ast) === tag && node.getText(ast).includes(marker)) found.push(node.getText(ast))
    }
    ts.forEachChild(node, visit)
  }
  visit(ast)
  return only(found, `el JSX ${tag} con ${marker}`)
}

function collectionContentSource() {
  const found = []
  function visit(node) {
    if (ts.isConditionalExpression(node) && node.condition.getText(ast) === 'listed.length'
      && node.getText(ast).includes('catalog.collections.empty')) found.push(node.getText(ast))
    ts.forEachChild(node, visit)
  }
  visit(ast)
  return only(found, 'el contenido de una colección')
}

function evaluate(expression, context) {
  return vm.runInNewContext(compile(`const result = (${expression}); result`), { React, ...context })
}

function evaluateVariable(name, marker, context) {
  const declaration = variableSource(name, marker)
  return vm.runInNewContext(compile(`const ${declaration}; const result = ${name}; result`), { React, ...context })
}

const helperContext = vm.createContext({})
vm.runInContext(compile(`${functionSource('visibleCollectionItems')}; globalThis.helper = visibleCollectionItems`), helperContext)
const visibleCollectionItems = helperContext.helper
const tileJsx = jsxSource('Tile', 'collectionName(collection)')
const headerJsx = jsxSource('span', 'viewCount')
const collectionContentJsx = collectionContentSource()

function translator(locale) {
  return (key, params = {}) => {
    const template = key.split('.').reduce((value, part) => value?.[part], locale)
    assert.equal(typeof template, 'string', `Falta la traducción ${key}`)
    return template.replace(/\{([^}]+)\}/g, (placeholder, name) => (
      Object.hasOwn(params, name) ? String(params[name]) : placeholder
    ))
  }
}

function text(node) {
  if (Array.isArray(node)) return node.map(text).join('')
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'object') {
    if (Object.hasOwn(node, 'grid')) return node.grid.join(',')
    return text(node.props?.children || [])
  }
  return String(node)
}

function item(key, kind = 'oci') {
  return {
    key, kind, id: key, name: key, summary: '', icon: '', category: 'Pruebas',
    architectures: [], group: 'app',
  }
}

function renderCollection(items, keys, includeCs = true, locale = en) {
  const collection = {
    id: 7, name: 'Colección de prueba', is_default: false, item_keys: [...keys],
    created_at: '', updated_at: '',
  }
  const settings = { includeCs, broadSearch: false }
  const view = { type: 'collection', id: collection.id }
  const useMemo = callback => callback()
  const visible = evaluateVariable('visible', 'settings.includeCs', { items, settings, useMemo })
  const listed = evaluateVariable('listed', 'if (!view', {
    view, apps: visible.filter(candidate => candidate.group === 'app'), newApps: [], visible,
    collections: [collection], useMemo, visibleCollectionItems,
  })
  const viewCount = evaluateVariable('viewCount', 'pluginCount', {
    view, pluginCount: 0, sectionView: null, listed,
  })
  const t = translator(locale)
  const tile = evaluate(tileJsx, {
    collection, visible, visibleCollectionItems, collectionName: current => current.name,
    t, Tile: 'Tile', setView: () => {},
  })
  const header = evaluate(headerJsx, { t, viewCount })
  const content = evaluate(collectionContentJsx, {
    listed, grid: current => ({ grid: Array.from(current, candidate => candidate.key) }),
    activeCollection: collection, canSaveCollections: true, t,
  })
  return { collection, visible, listed, viewCount, tile, header, content }
}

function keys(list) {
  return Array.from(list, candidate => candidate.key)
}

function assertHiddenCollection(view, locale = en) {
  assert.deepEqual(keys(view.listed), [])
  assert.equal(view.viewCount, 0)
  const count = locale.catalog.itemsCount.replace('{count}', '0')
  assert.equal(view.tile.props.hint, count, 'la tile cuenta solo elementos visibles')
  assert.equal(text(view.header), count, 'la cabecera usa el mismo recuento visible')
  assert.equal(text(view.content), locale.catalog.collections.noVisible)
  assert.ok(!text(view.content).includes(locale.catalog.collections.empty), 'no sugiere que la colección esté vacía')
  assert.ok(!text(view.content).includes(locale.catalog.collections.emptyHint), 'no pide añadir elementos que ya están guardados')
}

test('una aplicación retirada no se cuenta ni se presenta como una colección vacía', () => {
  const view = renderCollection([item('otra')], ['retirada'])
  assertHiddenCollection(view)
  assert.deepEqual(view.collection.item_keys, ['retirada'], 'la entrada almacenada no se elimina')
})

test('Community Scripts ocultada por el ajuste mantiene tile, cabecera, lista y mensaje coherentes', () => {
  const hidden = renderCollection([item('script-guardado', 'cs')], ['script-guardado'], false)
  assertHiddenCollection(hidden)
  assert.deepEqual(hidden.collection.item_keys, ['script-guardado'])

  const shown = renderCollection([item('script-guardado', 'cs')], ['script-guardado'], true)
  assert.deepEqual(keys(shown.listed), ['script-guardado'])
  assert.equal(shown.viewCount, 1)
  assert.equal(shown.tile.props.hint, '1 items')
  assert.equal(text(shown.header), '1 items')
  assert.deepEqual(shown.content.grid, ['script-guardado'])
})

test('las entradas ocultas conservan su posición y no alteran el orden de las visibles', () => {
  const view = renderCollection([item('a'), item('b')], ['retirada', 'b', 'a'])
  assert.deepEqual(keys(view.listed), ['b', 'a'])
  assert.equal(view.viewCount, 2)
  assert.equal(view.tile.props.hint, '2 items')
  assert.equal(text(view.header), '2 items')
  assert.deepEqual(view.content.grid, ['b', 'a'])
  assert.deepEqual(view.collection.item_keys, ['retirada', 'b', 'a'])
})

test('una colección realmente vacía conserva su mensaje y su sugerencia', () => {
  const view = renderCollection([], [])
  assert.equal(view.tile.props.hint, '0 items')
  assert.equal(text(view.header), '0 items')
  assert.ok(text(view.content).includes(en.catalog.collections.empty))
  assert.ok(text(view.content).includes(en.catalog.collections.emptyHint))
  assert.ok(!text(view.content).includes(en.catalog.collections.noVisible))
})

test('los nueve idiomas distinguen entradas ocultas de una colección vacía', () => {
  const expected = ['de', 'en', 'es', 'fr', 'it', 'pt', 'ru', 'sk', 'sv']
  const locales = fs.readdirSync(path.join(root, 'messages')).filter(name => (
    fs.statSync(path.join(root, 'messages', name)).isDirectory()
  )).sort()
  assert.deepEqual(locales, expected)
  for (const language of locales) {
    const locale = JSON.parse(fs.readFileSync(path.join(root, 'messages', language, 'common.json'), 'utf8'))
    assert.equal(typeof locale.catalog.collections.noVisible, 'string', language)
    assert.ok(locale.catalog.collections.noVisible.length > 0, language)
    const view = renderCollection([], ['oculta'], true, locale)
    assertHiddenCollection(view, locale)
  }
})
