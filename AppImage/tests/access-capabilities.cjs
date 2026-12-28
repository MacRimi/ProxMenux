// Run with the repository's Node dependencies available in NODE_PATH.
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
  useContext: () => { throw new Error('The test must not consume the context') },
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
assert.equal(partial.self, false, 'a response without self must deny the permission')
assert.equal(partial.view, true)
assert.equal(partial.execute, false)
assert.equal(partial.admin, false)
assert.equal(partial.areas.general, true)
assert.equal(partial.areas.apps, false)
assert.equal(partial.areas.datastores, true, 'only missing areas are filled in')
assert.equal(partial.areas.tasks, true)
console.log('PASS: partial read-only response without self and compatible areas')

const withDefaults = withAreas({ view: true })
assert.equal(withDefaults.admin, true, 'a missing admin must keep its previous default')
assert.equal(withDefaults.execute, true, 'a missing execute must keep its previous default')
assert.equal(withDefaults.self, false)
console.log('PASS: other missing capabilities keep their previous defaults')

const explicitlyDenied = withAreas({ ...readOnly, self: false })
assert.equal(explicitlyDenied.self, false, 'self:false must be preserved')
assert.equal(explicitlyDenied.execute, false)
console.log('PASS: explicit self:false')

const explicitlyAllowed = withAreas({ ...readOnly, self: true })
assert.equal(explicitlyAllowed.self, true, 'self:true must be preserved')
assert.equal(explicitlyAllowed.execute, false)
console.log('PASS: explicit self:true without changing other permissions')

for (const missing of [undefined, null]) {
  const fallback = withAreas(missing)
  assert.strictEqual(fallback, FULL_ACCESS, 'without capabilities the fallback must be preserved')
  assert.equal(fallback.self, true)
}
console.log('PASS: total absence of capabilities with the expected fallback')
