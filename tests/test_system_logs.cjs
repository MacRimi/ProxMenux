// Run the actual System Logs cards and their effects with controlled API responses.
const assert = require('node:assert/strict')
const { read, compile, translator } = require('./backup_i18n_seam.cjs')
const t = translator('en')
const page = {}, slots = [], effects = []
let cursor, nodes, resolveCount, mode = 'error'
const delayed = new Promise(resolve => { resolveCount = resolve })
async function fetchApi(endpoint) {
  const { pathname, searchParams } = new URL(endpoint, 'https://monitor.test')
  const days = Number(searchParams.get('since_days'))
  if (pathname === '/api/logs') {
    return { logs: [{ timestamp: '2026-01-02T03:04:05Z', level: 'info', service: 'fixture', message: 'row-' + days }] }
  }
  if (pathname !== '/api/logs/counts') return {}
  if (mode === 'delay') return delayed
  if (mode === 'offline') throw new Error('offline')
  const counts = { since_days: days, total: 0, errors: 0, warnings: 0, info: 0 }
  return mode === 'error' ? { ...counts, error: 'failed' } : { ...counts, total: days, info: days }
}

const react = {
  useMemo: fn => fn(),
  useState(initial) {
    const i = cursor++
    if (!(i in slots)) slots[i] = initial
    return [slots[i], next => { slots[i] = typeof next === 'function' ? next(slots[i]) : next }]
  },
  useEffect(run, deps) {
    const i = cursor++, old = slots[i]
    if (old && deps.every((value, j) => value === old.deps[j])) return
    effects.push(() => { old?.cleanup?.(); slots[i] = { deps, cleanup: run() } })
  },
  createElement: (type, props, ...children) => ({ type, ...props, children }),
}
const ui = new Proxy({}, { get: (_, name) => name })
const modules = { react, '@/lib/api-config': { fetchApi }, '@/lib/i18n/provider': { useI18n: () => ({ language: 'en', t }) } }
new Function('React', 'exports', 'require', 'window', compile(read('components/system-logs.tsx')))(
  react, page, name => modules[name] || ui, { localStorage: { getItem: () => null } })

const flatten = node => Array.isArray(node) ? node.flatMap(flatten)
  : node?.children ? [node, ...flatten(node.children)] : [node]
const find = (type, label) => nodes.find(item => item?.type === type && flatten(item).includes(t(label)))
function render() {
  cursor = 0
  nodes = flatten(page.SystemLogs())
  effects.splice(0).forEach(effect => effect())
}
async function check(days, total, errors) {
  render()
  await new Promise(resolve => setImmediate(resolve))
  render()
  assert.ok(nodes.includes('row-' + days))
  assert.ok(!find('Button', 'systemLogs.export.button').disabled)
  for (const [label, expected] of [['totalEntries', total], ['errors', errors], ['warnings', errors]]) {
    assert.ok(flatten(find('Card', 'systemLogs.cards.' + label)).includes(expected), label + ' should show ' + expected)
  }
}
async function main() {
  await check(1, '—', '—')
  mode = 'delay'
  find('Select', 'systemLogs.filters.threeDays').onValueChange('3')
  await check(3, '—', '—')
  mode = 'offline'
  find('Select', 'systemLogs.filters.threeDays').onValueChange('7')
  await check(7, '—', '—')
  mode = 'ok'
  find('Button', 'actions.refresh').onClick()
  await check(7, '7', '0')
  resolveCount({ since_days: 3, total: 9, errors: 1, warnings: 1, info: 7 })
  await check(7, '7', '0')
  assert.ok(!nodes.includes('row-3'))
}
main().catch(error => { console.error(error); process.exitCode = 1 })
