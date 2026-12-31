// Run the actual System Logs cards and their effects with controlled API responses.
const assert = require('node:assert/strict')
const { read, compile, translator, catalogs } = require('./backup_i18n_seam.cjs')
const t = translator('en')
const page = {}, slots = [], effects = []
let cursor, nodes, resolveCount, mode = 'error'
const delayed = new Promise(resolve => { resolveCount = resolve })
const backupReads = []
let backupReply = () => ({ backups: [], total: 0 })
const sources = {}
async function fetchApi(endpoint, options) {
  const { pathname, searchParams } = new URL(endpoint, 'https://monitor.test')
  const days = Number(searchParams.get('since_days'))
  if (sources[pathname]) return sources[pathname](options?.signal, days)
  if (pathname === '/api/events') return { events: [] }
  if (pathname === '/api/notifications') return { notifications: [] }
  if (pathname === '/api/logs') {
    return { logs: [{ timestamp: '2026-01-02T03:04:05Z', level: 'info', service: 'fixture', message: 'row-' + days }] }
  }
  if (pathname === '/api/backups') {
    backupReads.push(endpoint)
    return backupReply()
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
const timers = new Set()
new Function('React', 'exports', 'require', 'window', 'setTimeout', 'clearTimeout', compile(read('components/system-logs.tsx')))(
  react, page, name => modules[name] || ui, { localStorage: { getItem: () => null } },
  fn => { timers.add(fn); return fn }, fn => timers.delete(fn))

const flatten = node => Array.isArray(node) ? node.flatMap(flatten)
  : node?.children ? [node, ...flatten(node.children)] : [node]
const find = (type, label) => nodes.find(item => item?.type === type && flatten(item).includes(t(label)))
function render() {
  cursor = 0
  nodes = flatten(page.SystemLogs())
  effects.splice(0).forEach(effect => effect())
}
async function check(days, total, errors, canExport = true) {
  render()
  await new Promise(resolve => setImmediate(resolve))
  render()
  assert.ok(nodes.includes('row-' + days))
  assert.equal(!!find('Button', 'systemLogs.export.button').disabled, !canExport)
  for (const [label, expected] of [['totalEntries', total], ['errors', errors], ['warnings', errors]]) {
    assert.ok(flatten(find('Card', 'systemLogs.cards.' + label)).includes(expected), label + ' should show ' + expected)
  }
}
async function checkSources() {
  // HTTP failures of the two independent feeds must not hide a successful journal.
  const unavailable = () => { throw new Error('private upstream detail') }
  sources['/api/events'] = sources['/api/notifications'] = unavailable
  backupReply = () => ({ backups: [] })
  find('Button', 'actions.refresh').onClick()
  await check(7, '7', '0')
  const alerts = () => nodes.filter(n => n?.role === 'alert').flatMap(flatten)
  assert.ok(alerts().includes(t('systemLogs.errors.eventsFailed')))
  assert.ok(alerts().includes(t('systemLogs.errors.notificationsFailed')))
  assert.ok(!nodes.includes(t('systemLogs.empty.notifications')) && !nodes.includes('private upstream detail'))

  let releaseEvents, releaseNotifications, eventSignal, noticeSignal
  sources['/api/events'] = signal => new Promise(resolve => { releaseEvents = resolve; eventSignal = signal })
  sources['/api/notifications'] = signal => new Promise(resolve => { releaseNotifications = resolve; noticeSignal = signal })
  find('Button', 'actions.refresh').onClick()
  await check(7, '7', '0', false)
  assert.ok(!nodes.includes(t('systemLogs.empty.notifications')))
  // Changing the range cancels events but does not touch the Notifications tab.
  sources['/api/events'] = () => ({ error: 'private upstream detail', events: [] })
  find('Select', 'systemLogs.filters.threeDays').onValueChange('3')
  await check(3, '3', '0')
  assert.equal(eventSignal.aborted, true)
  assert.equal(noticeSignal.aborted, false)
  assert.ok(alerts().includes(t('systemLogs.errors.eventsFailed')))
  assert.ok(!nodes.includes('row-7'))

  // Only notifications are still pending. On timeout, report the failure
  // even when a transport ignores cancellation and resolves later.
  assert.equal(timers.size, 1)
  for (const expire of timers) expire()
  await check(3, '3', '0')
  assert.equal(noticeSignal.aborted, true)
  assert.ok(alerts().includes(t('systemLogs.errors.notificationsFailed')))

  delete sources['/api/events']
  delete sources['/api/notifications']
  find('Button', 'actions.refresh').onClick()
  await check(3, '3', '0')
  assert.equal(timers.size, 0)
  releaseEvents({ events: [{ upid: 'old', type: 'old-event', status: 'ok', level: 'info', starttime: 'old' }] })
  releaseNotifications({ notifications: [{ timestamp: 'old', type: 'info', service: 'test', source: 'journal', message: 'obsolete' }] })
  await check(3, '3', '0')
  assert.ok(nodes.includes(t('systemLogs.empty.notifications')))
  assert.ok(!nodes.includes('obsolete') && !nodes.includes('old-event - ok') && !alerts().length)

  // A malformed list must not crash the entire page or look like an empty feed.
  sources['/api/events'] = () => ({ events: [{}] })
  sources['/api/notifications'] = () => ({ notifications: [null] })
  backupReply = () => ({ scope: 'guests', backups: [null] })
  find('Button', 'actions.refresh').onClick()
  await check(3, '3', '0')
  assert.ok(alerts().includes(t('systemLogs.errors.eventsFailed')))
  assert.ok(alerts().includes(t('systemLogs.errors.notificationsFailed')))
  assert.ok(nodes.includes(t('systemLogs.backups.unavailable')))
  delete sources['/api/events']
  delete sources['/api/notifications']
  backupReply = () => ({ backups: [] })

  // A journal error still prevents export, and must not read like an empty filter.
  for (const reply of [unavailable, () => ({ logs: [null] }), () => ({ logs: [{}] })]) {
    sources['/api/logs'] = reply
    find('Button', 'actions.refresh').onClick()
    render()
    await new Promise(resolve => setImmediate(resolve))
    render()
    assert.ok(alerts().includes(t('systemLogs.errors.loadFailed')))
    assert.ok(find('Button', 'systemLogs.export.button').disabled)
    assert.ok(!nodes.includes(t('systemLogs.empty.logs')) && !nodes.includes('row-3'))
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

  const card = () => flatten(find('Card', 'systemLogs.cards.backups'))
  const tab = () => flatten(nodes.find(n => n?.type === 'TabsContent' && n.value === 'backups'))
  const refresh = async reply => {
    backupReply = reply
    find('Button', 'actions.refresh').onClick()
    await check(7, '7', '0')
  }
  const notice = key => {
    assert.ok(card().includes(t(key)) && tab().includes(t(key)), key)
    assert.ok(!tab().includes(t('systemLogs.empty.backups')))
  }
  const checkSize = (key, pbs) => {
    assert.ok(card().includes(t(key)), 'summary: ' + key)
    assert.equal(tab().filter(text => text === t(key)).length, 2, 'mobile and desktop: ' + key)
    assert.equal(tab().includes(t('storageAnalysis.pbsNote')), pbs)
  }
  const vm = { storage: 'local', type: 'qemu', vmid: '101', volid: 'local:backup/vzdump-qemu-101-2026_01_01-00_00_00.vma.zst',
    timestamp: 100, created: 'vm date', size: 1024, size_human: '1 KB' }
  const ct = { ...vm, storage: 'pbs', type: 'lxc', vmid: '102', volid: 'pbs:backup/ct/102/2026-01-02T00:00:00Z', created: 'ct date' }
  assert.deepEqual(backupReads, ['/api/backups?scope=guests', '/api/backups?scope=guests']) // not on journal filter changes
  await refresh(() => ({ scope: 'guests', backups: [vm, ct], total: 2, incomplete: true }))
  notice('systemLogs.backups.partial')
  checkSize('systemLogs.backups.mixedSize', true)
  assert.ok(card().includes('2') && card().includes('2.00 KB') && tab().includes('2.00 KB'))
  assert.ok(tab().includes('LXC') && tab().includes('VM') && tab().includes('PBS') && tab().includes('PVE'))
  const ctRow = tab().find(n => n?.role === 'button' && flatten(n).includes('ct date'))
  assert.equal(ctRow.tabIndex, 0)
  let prevented = false
  ctRow.onKeyDown({ key: ' ', preventDefault: () => { prevented = true } })
  assert.equal(prevented, true)
  render()
  const details = flatten(find('Dialog', 'systemLogs.modals.backupTitle'))
  for (const value of ['LXC', 'PBS', ct.vmid, ct.volid]) assert.ok(details.includes(value))
  assert.ok(details.includes(t('storageAnalysis.logicalSize')))

  let release
  await refresh(() => new Promise(resolve => { release = resolve }))
  notice('vmLxc.backups.loading')
  assert.ok(!nodes.includes(t('storageAnalysis.pbsNote')) && !nodes.includes(t('systemLogs.backups.mixedSize')))
  assert.ok(!nodes.includes(ct.volid) && !tab().includes('ct date') && card().includes('—'))
  await refresh(() => { throw new Error('private storage detail') })
  notice('systemLogs.backups.unavailable')
  release({ scope: 'guests', backups: [vm], total: 1 })
  await check(7, '7', '0')
  notice('systemLogs.backups.unavailable')
  assert.ok(!nodes.includes('vm date') && !nodes.includes('private storage detail'))
  await refresh(() => ({ error: 'failed', backups: [], total: 0 }))
  notice('systemLogs.backups.unavailable')
  await refresh(() => ({ scope: 'guests', incomplete: true, backups: [], total: 0 }))
  notice('systemLogs.backups.partial')
  assert.ok(card().includes('—') && !tab().includes('0 B'))
  await refresh(() => ({ scope: 'guests', backups: [], total: 0 }))
  assert.ok(card().includes('0') && tab().includes(t('systemLogs.empty.backups')))
  assert.ok(!tab().includes(t('storageAnalysis.pbsNote')))

  // Classify snapshots by their volume, not by the storage's name.
  const snapshot = { ...vm, storage: 'remote', volid: 'remote:backup/vm/101/2026-01-03T00:00:00Z' }
  await refresh(() => ({ scope: 'guests', backups: [snapshot, ct], total: 2 }))
  checkSize('storageAnalysis.logicalSize', true)
  assert.ok(card().includes('2.00 KB') && !tab().includes(t('systemLogs.backups.totalSize')))
  const archive = { ...vm, storage: 'pbs', volid: vm.volid.replace('local:', 'pbs:') }
  await refresh(() => ({ scope: 'guests', backups: [archive], total: 1 }))
  assert.ok(tab().includes(t('systemLogs.backups.totalSize')) && !nodes.includes(t('storageAnalysis.pbsNote')))
  assert.ok(!nodes.includes(t('storageAnalysis.logicalSize')) && !nodes.includes(t('systemLogs.backups.mixedSize')))
  tab().find(n => n?.role === 'button').onClick()
  render()
  assert.ok(flatten(find('Dialog', 'systemLogs.modals.backupTitle')).includes(t('systemLogs.fields.size')))

  // Older servers ignore scope and omit PBS metadata. A host archive is never a guest.
  await refresh(() => ({ backups: [{ ...ct, type: null, vmid: null, storage: 'other' }], total: 1 }))
  notice('systemLogs.backups.partial')
  await refresh(() => ({ backups: [{ ...ct, timestamp: 0 }], total: 1 }))
  notice('systemLogs.backups.partial')
  await refresh(() => ({ backups: [vm, { ...ct, type: null, vmid: null },
    { ...ct, volid: 'pbs:backup/host/demo/2026-01-02T00:00:00Z', created: 'host date' },
    { ...vm, vmid: '102', created: 'different owner' },
    { ...vm, volid: 'local:backup/other-vzdump-qemu-101-x.tgz', created: 'malformed' },
    { ...ct, volid: 'pbs:backup/ct/102/..' }, { ...ct, volid: 'pbs:backup/ct/102/bad\0stamp' },
    { ...vm, volid: 'local:backup/vzdump-qemu-101-bad\tstamp.vma' }], total: 8 }))
  assert.ok(card().includes('2') && tab().includes('2.00 KB'))
  checkSize('systemLogs.backups.mixedSize', true)
  for (const value of ['host date', 'different owner', 'malformed']) assert.ok(!nodes.includes(value))
  assert.ok(tab().includes('vm date') && tab().includes('ct date'))
  nodes.find(n => n?.onClick && flatten(n).includes('ct date')).onClick()
  render()
  assert.ok(flatten(find('Dialog', 'systemLogs.modals.backupTitle')).includes('102'))
  for (const [locale, catalog] of Object.entries(catalogs)) {
    assert.match(catalog.systemLogs.backups.mixedSize, /PBS/, locale)
  }
}
main().then(checkSources).catch(error => { console.error(error); process.exitCode = 1 })
