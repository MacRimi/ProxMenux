// Exercise the actual TSX handlers offline with fake HTTP and a minimal render
// loop. Run with NODE_PATH=AppImage/node_modules node tests/test_storage_cleanup.cjs
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')
const source = fs.readFileSync(path.join(__dirname, '../AppImage/components/storage-cleanup.tsx'), 'utf8')
const js = ts.transpileModule(source, { compilerOptions: {
  jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS,
} }).outputText

async function exercise(failure) {
  const calls = [], running = [], slots = []
  let index, buttons, inputs, cancelled = false
  function state(initial) {
    const i = index++
    if (i === slots.length) slots.push(initial)
    return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value }]
  }
  const React = {
    useState: state, useRef: current => state({ current })[0],
    createElement(tag, props, ...children) {
      const text = children.flat(Infinity).filter(x => x !== false).join('')
      if (tag === 'button') buttons[text.split('.').pop()] = props
      if (tag === 'input') inputs.push(props)
      return text
    },
  }
  const dependencies = {
    react: React, 'lucide-react': { Loader2: 'i' }, './ui/button': { Button: 'button' },
    '../lib/utils': { formatBytes: n => n + ' B' }, '../lib/i18n/provider': { useT: () => key => key },
    '../lib/api-config': { async fetchApi(url, options) {
      assert.equal(url, '/api/storage/cleanup/lxc/120')
      assert.equal(options.method, 'POST')
      const data = JSON.parse(options.body)
      calls.push(data)
      if (!data.confirm) return { before: 12, estimates: { apt: 3, images: null }, token: 'preview' }
      if (failure) throw failure
      return { before: 12, after: 15, results: { apt: 'ok', images: 'skipped' } }
    } },
  }
  const component = {}
  new Function('exports', 'require', 'React', js)(component, id => dependencies[id], React)
  function render() {
    index = 0
    inputs = []
    buttons = {}
    return component.StorageCleanup({ kind: 'lxc', vmid: 120, onRunning: flag => running.push(flag),
      cancel: () => { cancelled = true } })
  }
  const check = i => inputs[i].onChange({ target: { checked: true } })
  render()
  assert.equal(buttons.preview.disabled, true)
  check(0)
  check(2)
  render()
  buttons.preview.onClick()
  await Promise.resolve()
  assert.match(render(), /3 B.*—/)
  assert.equal(buttons.confirm.disabled, true)
  assert.deepEqual(calls, [{ actions: ['apt', 'images'] }])
  if (failure === 'cancel') {
    buttons.cancel.onClick()
    assert.ok(cancelled)
    assert.equal(calls.length, 1)
    return
  }
  check(0)
  render()
  assert.equal(buttons.confirm.disabled, false)
  buttons.confirm.onClick()
  buttons.confirm.onClick()
  await Promise.resolve()
  const result = render()
  assert.deepEqual(calls.slice(1), [{ actions: ['apt', 'images'], confirm: 'preview' }])
  assert.deepEqual(running, [true, false])
  assert.deepEqual(Object.keys(buttons), ['rescan'])
  assert.match(result, !failure ? /cleanup.ok.*cleanup.skipped.*\+3 B/ :
    failure.body ? /cleanup.changed/ : /cleanup.unknown/)
}

Promise.all([exercise('cancel'), exercise(), exercise({ body: { error: 'changed' } }), exercise(new Error())])
  .then(() => console.log('PASS storage cleanup preview, confirmation, cancellation and uncertain outcomes'))
