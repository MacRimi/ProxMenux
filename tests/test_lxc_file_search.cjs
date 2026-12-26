// The qualified offline lane runs the same helpers as the read-only Files panel.
const assert = require('node:assert/strict')
const { loadTypeScript } = require('./ts-fixture.cjs')
const { searchPreview, keepTabs } = loadTypeScript('lib/lxc-file-search.ts')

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
