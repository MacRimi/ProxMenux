// The qualified offline lane runs the same helpers as the read-only Files panel.
const assert = require('node:assert/strict')
const { loadTypeScript } = require('./ts-fixture.cjs')
const { folderPath, journalExport, searchPreview, keepTabs } = loadTypeScript('lib/lxc-file-search.ts')

for (const [root, depth] of [['/etc', 12], ['/var/log', 11]]) {
  assert.equal(folderPath(root, root + '/'), root)
  const nested = root + '/app.d/v2+test'
  assert.equal(folderPath(root, nested + '/'), nested)
  const deepest = root + '/a'.repeat(depth)
  assert.equal(folderPath(root, deepest), deepest)
  for (const invalid of ['', '/tmp', root + '2', root + '/../x', root + '/.hidden', root + '//',
    root + '/a b', root + '/a%2fb', root + '/' + 'x'.repeat(129), deepest + '/extra']) {
    assert.equal(folderPath(root, invalid), undefined)
  }
}
assert.equal(folderPath('/etc', '/var/log'), undefined)
assert.equal(folderPath('/var/log', '/etc'), undefined)

const filtered = searchPreview('private\n<b>literal</b>\nsecret', 'literal', i => i === 1)
const report = JSON.parse(journalExport('vm', 42, filtered.rows, [
  { service: 'private' }, { service: 'example', priority: '0', token: 'secret', ioError: true },
]))
assert.equal(report.guest, 'vm')
assert.equal(report.vmid, 42)
assert.equal(report.scope, 'visible-preview')
assert.deepEqual(report.entries, [{ number: 2, line: '<b>literal</b>', service: 'example', priority: '0' }])
assert.doesNotMatch(JSON.stringify(report), /private|secret/)

// Keep preview numbering, including blank lines, when matches span several rows.
const text = 'first\n\nSecond SECOND\nİ second'
const { rows, count } = searchPreview(text, 'SECOND')
assert.equal(count, 3)
assert.equal(rows.length, 4)
assert.equal(rows[2].number, 3)
assert.deepEqual([...rows[2].offsets], [0, 7])
assert.equal(rows[3].first, 2)
assert.equal(rows[3].line.slice(rows[3].offsets[0]), 'second')
assert.equal(searchPreview(text, '').count, 0)
assert.equal(searchPreview('', 'x').rows.length, 0)
assert.equal(searchPreview('a'.repeat(65536), 'a').count, 65536)
for (const literal of ['.*', '[', 'a+b', '\\', '<b>', '(1)', '$', '^', '😀']) {
  const result = searchPreview('first\n' + literal + literal, literal)
  assert.equal(result.count, 2, literal)
  assert.equal(result.rows[1].offsets[1], literal.length)
}

// Retain the active tab when possible. A missing file never reopens itself.
const tabs = { opened: ['hostname', 'hosts', 'syslog'], active: 'hosts' }
const kept = keepTabs(tabs, key => key !== 'hosts')
assert.deepEqual([...kept.opened], ['hostname', 'syslog'])
assert.equal(kept.active, 'syslog')
assert.equal(keepTabs(tabs, key => key !== 'hostname').active, 'hosts')
assert.equal(keepTabs(kept, () => true).active, 'syslog')
assert.equal(keepTabs(kept, () => false).active, '')

const { previewPrefix } = loadTypeScript('lib/lxc-file-search.ts')
function fieldText(key, line, service) {
  const field = previewPrefix(key, line, service)
  return field && line.slice(field.start, field.end)
}
assert.equal(fieldText('syslog', 'app[13]: {"<b>key</b>":"value","other":1}'), '"<b>key</b>"')
assert.equal(fieldText('messages', '😀 { "a\\"b": true }'), '"a\\"b"')
assert.equal(fieldText('daemon', '  - max-retries: 5'), 'max-retries')
assert.equal(fieldText('journal', '2026-03-01T10:11:12Z app.service: port: 80', 'app.service'), 'port')
assert.equal(fieldText('journal', 'app: db.host=localhost', 'app'), 'db.host')
assert.equal(fieldText('journal', 'app: plain text', 'app'), undefined)
assert.equal(fieldText('syslog', 'https://example.test/'), undefined)
assert.equal(fieldText('syslog', 'ERROR: failed'), undefined)
assert.equal(fieldText('syslog', '{"' + 'x'.repeat(65534)), undefined)
assert.equal(fieldText('syslog', '{"x":0,'.repeat(9000)), '"x"')
assert.equal(fieldText('hostname', '{"name":true}'), undefined)
assert.equal(fieldText('os', 'ID="example"'), 'ID')

const { previewTone } = loadTypeScript('lib/lxc-file-search.ts')
for (const [line, tone] of [['app: [WARN] backlog', 'warning'], ['DEBUG: no error', 'muted'],
  ['critical: stopped', 'error'], ['[info] ready', 'info'], ['uncritical', 'plain']]) {
  assert.equal(previewTone(line, true), tone)
  assert.equal(previewTone(line, false), 'plain')
}
assert.equal(previewTone(' # error', false), 'muted')
assert.equal(fieldText('os', 'ID_LIKE="example"'), 'ID_LIKE')
assert.equal(fieldText('os', '<b>example</b>'), undefined)
assert.equal(fieldText('os', 'a'.repeat(65536)), undefined)
assert.equal(fieldText('hosts', '::1 localhost'), '::1')
assert.equal(fieldText('resolvers', 'nameserver 192.0.2.1'), 'nameserver')
assert.equal(fieldText('apt', 'Start-Date: today'), 'Start-Date:')

const { copyMatches, replaceInCopy, stepMatch } = loadTypeScript('lib/lxc-file-search.ts')
assert.equal(replaceInCopy('a.a\nA.a', '.', '$&'), 'a$&a\nA$&a')
assert.equal(replaceInCopy('aaa', 'aa', ''), 'a')
assert.equal(replaceInCopy('x', '', 'other'), 'x')
assert.equal(replaceInCopy('x'.repeat(65536), 'x', 'y'), 'y'.repeat(65536))
assert.equal(replaceInCopy('x'.repeat(65536), 'x', 'y'.repeat(256)), null)

// Draft search must select exactly the occurrences Replace all would change.
for (const [draft, find, offsets] of [
  ['😀aaAAaa\naa', 'aa', [2, 6, 9]],
  ['aaaaa', 'aa', [0, 2]],
  ['a.b.$&', '.', [1, 3]],
  ['a', '', []],
  ['', 'a', []],
]) assert.deepEqual([...copyMatches(draft, find)], offsets)
assert.equal(replaceInCopy('aa AA aa', 'aa', '$&', 6), 'aa AA $&')
assert.equal(replaceInCopy('aa AA aa', 'aa', '', 0), ' AA aa')
assert.equal(replaceInCopy('aa AA aa', 'aa', 'x', 3), 'aa AA aa')
assert.equal(replaceInCopy('aa AA aa', 'aa', 'x', -2), 'aa AA aa')
assert.equal(replaceInCopy('x'.repeat(65536), 'x', 'yy', 0), null)
assert.equal(replaceInCopy('x'.repeat(65535), 'x', 'yy', 1).length, 65536)

// Moving after a single replacement continues past the replaced text.
assert.equal(stepMatch([], -1, 1), -1)
assert.equal(stepMatch([0, 4, 8], -1, 1), 0)
assert.equal(stepMatch([0, 4, 8], -1, -1), 2)
assert.equal(stepMatch([0, 4, 8], 2, 1), 0)
assert.equal(stepMatch([0, 4, 8], 0, -1), 2)
assert.equal(stepMatch([0, 5, 9], -1, 1, [0, 3]), 1)
assert.equal(stepMatch([0, 5, 9], -1, -1, [5, 8]), 0)
assert.equal(stepMatch([0, 5, 9], -1, 1, [9, 12]), 0)
assert.equal(stepMatch([0, 5, 9], -1, -1, [0, 3]), 2)

// Keep line numbers on each side of the edit, including insertions before
// repeated lines, empty lines, literal markup and deletions at either end.
const { copyChanges } = loadTypeScript('lib/lxc-file-search.ts')
const changes = (before, after) => Array.from(copyChanges(before, after), row =>
  (row.added ? '+' : '-') + row.number + ' ' + row.line)
assert.deepEqual(changes('a\nb', 'a\nb'), [])
assert.deepEqual(changes('', 'foo'), ['+1 foo'])
assert.deepEqual(changes('foo', ''), ['-1 foo'])
assert.deepEqual(changes('a\nb\nb\nc\nd', 'a\nx\nb\nb\nc'), ['+2 x', '-5 d'])
assert.deepEqual(changes('a\nb', 'b\n'), ['-1 a', '+2 '])
assert.deepEqual(changes('  \nβ', '\t\nβ'), ['-1   ', '+1 \t'])
assert.deepEqual(changes('β\n\nx', 'β\n<b>😀</b>\nx'), ['-2 ', '+2 <b>😀</b>'])
assert.equal(copyChanges('\n'.repeat(999), '\n'.repeat(999)).length, 0)
assert.equal(copyChanges('\n'.repeat(1000), 'a'), null)
assert.equal(copyChanges('a', '\n'.repeat(65536)), null)

const { configLines } = loadTypeScript('lib/lxc-file-search.ts')
const draft = '[demo]\n  port = 42\n; test\n"emoji": "🍎"\n  # <b>\nplain\n'
const colored = configLines(draft)
assert.equal(colored.map(row => row.prefix + row.rest).join('\n'), draft)
assert.equal(colored[0].tone, 'section')
assert.equal(colored[1].prefix, '  port')
assert.equal(colored[2].tone, 'comment')
assert.equal(colored[3].prefix, '"emoji"')
assert.equal(colored[5].prefix, '')
assert.equal(configLines('\n'.repeat(1500)), undefined)

// Folder history stays in the current browser and never remembers a file or
// a listing. Returning to a folder restores only the local name filter.
const { closedFolder, visitFolder } = loadTypeScript('lib/lxc-file-search.ts')
for (const root of ['/etc', '/var/log']) {
  const parent = { ...visitFolder(closedFolder, root), filter: 'service' }
  const child = visitFolder(parent, root + '/service')
  assert.equal(child.filter, '')
  assert.equal(visitFolder(child, child.path), child)
  const back = visitFolder({ ...child, filter: 'sub' }, -1)
  assert.equal(back.path, root)
  assert.equal(back.filter, 'service')
  assert.equal(visitFolder(back, -1), back)
  assert.equal(visitFolder(back, root), back)
  const forward = visitFolder(back, 1)
  assert.equal(forward.path, child.path)
  assert.equal(forward.filter, 'sub')
  assert.equal(visitFolder(forward, 1), forward)
  assert.equal(visitFolder(back, root + '/other').forward.length, 0)
  assert.equal(visitFolder(back, ''), closedFolder)
  let current = parent
  for (let i = 0; i < 30; i++) current = visitFolder(current, root + '/' + i)
  assert.equal(current.back.length, 20)
  for (let i = 0; i < 30; i++) current = visitFolder(current, -1)
  assert.equal(current.path, root + '/9')
  assert.equal(current.forward.length, 20)
}
