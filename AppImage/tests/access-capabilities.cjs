// Ejecutar con las dependencias Node del repositorio disponibles en NODE_PATH.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')

const source = fs.readFileSync(path.join(__dirname, '../lib/access.tsx'), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React },
}).outputText
const moduleUnderTest = { exports: {} }
const react = {
  createContext: () => ({ Provider: null }),
  useContext: () => { throw new Error('La prueba no debe consumir el contexto') },
}
vm.runInNewContext(compiled, {
  module: moduleUnderTest,
  exports: moduleUnderTest.exports,
  require: name => {
    assert.equal(name, 'react')
    return react
  },
})

const { FULL_ACCESS, withAreas } = moduleUnderTest.exports
const readOnly = {
  view: true,
  execute: false,
  guests: true,
  backup: false,
  update: false,
  terminal: false,
  admin: false,
  areas: { general: true, apps: false },
}

const partial = withAreas(readOnly)
assert.equal(partial.self, false, 'una respuesta sin self debe denegar el permiso')
assert.equal(partial.view, true)
assert.equal(partial.execute, false)
assert.equal(partial.admin, false)
assert.equal(partial.areas.general, true)
assert.equal(partial.areas.apps, false)
assert.equal(partial.areas.datastores, true, 'solo se completan las áreas ausentes')
assert.equal(partial.areas.tasks, true)
console.log('PASS: respuesta parcial de solo lectura sin self y áreas compatibles')

const withDefaults = withAreas({ view: true })
assert.equal(withDefaults.admin, true, 'admin ausente debe conservar su default anterior')
assert.equal(withDefaults.execute, true, 'execute ausente debe conservar su default anterior')
assert.equal(withDefaults.self, false)
console.log('PASS: otras capacidades ausentes conservan sus defaults anteriores')

const explicitlyDenied = withAreas({ ...readOnly, self: false })
assert.equal(explicitlyDenied.self, false, 'self:false debe conservarse')
assert.equal(explicitlyDenied.execute, false)
console.log('PASS: self:false explícito')

const explicitlyAllowed = withAreas({ ...readOnly, self: true })
assert.equal(explicitlyAllowed.self, true, 'self:true debe conservarse')
assert.equal(explicitlyAllowed.execute, false)
console.log('PASS: self:true explícito sin alterar otros permisos')

for (const missing of [undefined, null]) {
  const fallback = withAreas(missing)
  assert.strictEqual(fallback, FULL_ACCESS, 'sin capacidades debe conservarse el fallback')
  assert.equal(fallback.self, true)
}
console.log('PASS: ausencia total de capacidades con el fallback previsto')
