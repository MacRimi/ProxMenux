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

async function exercise(scenario) {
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
      if (!data.confirm) {
        if (scenario === 'journal') return { token: 'journal', before: 12, estimates: { journal: 5 } }
        if (scenario === 'incomplete') return { token: 'incomplete', before: 12, estimates: { apt: 3 } }
        if (scenario === 'locked-preview') throw { body: { error: 'locked' } }
        if (scenario === 'none') return { before: 12, estimates: {}, unavailable: { apt: 'shared', images: 'unsupported' } }
        if (scenario === 'partial' || (scenario === 'edit' && calls.length === 1)) {
          return { before: 12, token: 'apt-only', estimates: { apt: 3 }, unavailable: { images: 'unsupported' } }
        }
        return { before: 12, estimates: { apt: 3, images: null }, token: 'preview' }
      }
      if (scenario === 'partial') return { before: 12, after: 15, results: { apt: 'ok' } }
      if (scenario === 'locked-confirm') throw { body: { error: 'locked' } }
      if (scenario === 'stale') throw { body: { error: 'changed' } }
      if (scenario === 'lost') throw new Error()
      return { before: 12, after: 15, results: { apt: 'ok', images: 'skipped' }, reasons: { images: 'previous' } }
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
  if (scenario === 'journal') {
    check(1)
    render()
    buttons.preview.onClick()
    await Promise.resolve()
    assert.match(render(), /cleanup.journalWarning/)
    assert.equal(buttons.confirm.disabled, true)
    return
  }
  check(0)
  check(2)
  render()
  buttons.preview.onClick()
  await Promise.resolve()
  const screen = render()
  assert.deepEqual(calls, [{ actions: ['apt', 'images'] }])
  if (scenario === 'locked-preview' || scenario === 'incomplete') {
    assert.match(screen, scenario === 'locked-preview' ? /cleanup.locked/ : /storageAnalysis.unavailable/)
    assert.equal(buttons.confirm, undefined)
    return
  }
  if (scenario === 'none') {
    assert.match(screen, /cleanup.shared.*cleanup.unsupported/)
    assert.equal(buttons.confirm, undefined)
    assert.equal(inputs.length, 0)
    buttons.edit.onClick()
    render()
    assert.equal(buttons.preview.disabled, true)
    assert.ok(inputs.every(i => !i.checked))
    return
  }
  const partial = scenario === 'partial' || scenario === 'edit'
  assert.match(screen, partial ? /3 B.*cleanup.unsupported/ : /3 B.*—/)
  assert.equal(buttons.confirm.disabled, true)
  if (scenario === 'cancel') {
    buttons.cancel.onClick()
    assert.ok(cancelled)
    assert.equal(calls.length, 1)
    return
  }
  check(0)
  render()
  assert.equal(buttons.confirm.disabled, false)
  if (scenario === 'edit') {
    buttons.edit.onClick()
    render()
    assert.ok(inputs[0].checked)
    assert.equal(inputs[2].checked, false)
    buttons.preview.onClick()
    await Promise.resolve()
    render()
    assert.equal(buttons.confirm.disabled, true)
    assert.deepEqual(calls[1], { actions: ['apt'] })
    return
  }
  buttons.confirm.onClick()
  buttons.confirm.onClick()
  await Promise.resolve()
  const result = render()
  assert.deepEqual(calls.slice(1), [partial
    ? { actions: ['apt'], confirm: 'apt-only' }
    : { actions: ['apt', 'images'], confirm: 'preview' }])
  assert.deepEqual(running, [true, false])
  assert.deepEqual(Object.keys(buttons), ['rescan'])
  const expected = {
    'locked-confirm': /cleanup.locked/,
    stale: /cleanup.changed/,
    lost: /cleanup.unknown/,
    partial: /cleanup.ok.*cleanup.unsupported.*\+3 B/,
    success: /cleanup.ok.*cleanup.skipped.*cleanup.previous.*\+3 B/,
  }
  assert.match(result, expected[scenario])
}

// The sizes of a backup server are logical: its own usage is shown beside them.
async function usage(type, delay) {
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../AppImage/components/storage-usage.tsx'), 'utf8'), {
    compilerOptions: { jsx: ts.JsxEmit.React, target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS },
  }).outputText
  const slots = []
  let index, buttons, dialog
  const calls = [], held = []
  const defer = delay === 'list' ? '/api/proxmox-storage' : '/api/storage/contents/copies'
  const state = initial => {
    const i = index++
    if (i === slots.length) slots.push(initial)
    return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value }]
  }
  const React = {
    useState: state, useRef: current => state({ current })[0], useEffect() {},
    createElement(tag, props, ...children) {
      const text = children.flat(Infinity).filter(x => x !== false && x != null).join(' ')
      if (tag === 'button') buttons[text.split('.').pop().trim()] = props
      if (props?.onOpenChange) dialog = props
      return text
    },
  }
  const ui = new Proxy({}, { get: (_, name) => name === 'Button' ? 'button' : 'i' })
  const dependencies = {
    react: React, 'lucide-react': ui, './ui/button': ui, './ui/dialog': ui, './ui/progress': ui, './storage-cleanup': ui,
    '../lib/utils': { formatBytes: n => n / 1024 ** 3 + 'G' }, '../lib/i18n/provider': { useT: () => key => key },
    '../lib/access': { useAccess: () => ({ capabilities: { admin: true } }) },
    '../lib/api-config': { async fetchApi(url, { signal } = {}) {
      calls.push(url)
      if (delay && url === defer && held.length < (delay === 'retry' ? 2 : 1)) {
        return new Promise((resolve, reject) => held.push({ resolve, reject, signal }))
      }
      if (url === '/api/proxmox-storage') return { storage: [{ name: 'copies', type, status: 'active', total: 2000, used: 1200, available: 800 }] }
      if (url === '/api/storage/contents/local') return { content: {}, guests: [] }
      if (url === '/api/storage/contents/copies') return { content: {}, available: type === 'pbs' ? 700 * 1024 ** 3 : undefined, guests: [{ vmid: 101, name: 'demo', type: 'lxc', disks: 0,
        allocated: 0, used: null, snapshots: null, backups: 9, backup_bytes: 2730 * 1024 ** 3 }] }
      return {}
    } },
  }
  const component = {}
  new Function('exports', 'require', 'React', code)(component, id => dependencies[id], React)
  const render = () => { index = 0; buttons = {}; return component.StorageUsage({}) }
  async function click(key) {
    render()
    buttons[key].onClick()
    await new Promise(setImmediate)
  }
  await click('open')
  if (delay) {
    if (delay !== 'list') await click('copies')
    render()
    dialog.onOpenChange(false)
    await click('open')
  }
  await click('copies')
  if (delay === 'retry') {
    held[0].reject(new Error('old request'))
    await new Promise(setImmediate)
    assert.match(render(), /contentsLoading/)
    await click('copies')
    assert.equal(calls.filter(url => url === defer).length, 2, 'still loading the second request')
    held[1].reject(new Error('current request'))
    await new Promise(setImmediate)
    assert.match(render(), /unavailable/)
    await click('copies')
  }
  const screen = render().replaceAll('storageAnalysis.', '')
  assert.match(screen, /1200G +\/ +2000G/)
  assert.match(screen, /2730G/)
  if (delay) {
    const count = calls.length
    if (delay === 'list') held[0].resolve({ storage: [{ name: 'local', type: 'dir', status: 'active' }] })
    if (delay === 'contents') held[0].resolve({ content: {}, available: 0, guests: [] })
    if (delay === 'error') held[0].reject(new Error('old request'))
    await new Promise(setImmediate)
    assert.equal(render().replaceAll('storageAnalysis.', ''), screen, 'ignore late data and errors after reopening')
    assert.equal(calls.length, count, 'never follow up on an obsolete storage list')
    assert.equal(held[0].signal.aborted, true)
  }
  if (type === 'pbs') {
    assert.match(screen, /datastoreUsed.*datastoreAvailable +700G.*pbsNote.*logicalSize/)
  } else {
    assert.match(screen, /used.*backups/)
    assert.doesNotMatch(screen, /datastore|logicalSize|pbsNote/)
  }
}

Promise.all([usage('pbs'), usage('nfs'), ...['list', 'contents', 'error', 'retry'].map(delay => usage('pbs', delay))])
  .catch(error => { console.error(error); process.exitCode = 1 })
Promise.all(['success', 'partial', 'none', 'edit', 'cancel', 'journal', 'incomplete', 'locked-preview', 'locked-confirm', 'stale', 'lost'].map(exercise))
  .then(() => console.log('PASS storage cleanup availability, single-use confirmation, locks, skipped actions and lost replies'))
