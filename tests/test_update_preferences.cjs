// Exercise the real Settings component with in-memory hooks and no host state.
const assert = require('node:assert/strict')
const vm = require('node:vm')
const { read, compile, translator, catalogs } = require('./backup_i18n_seam.cjs')
const { fixture } = require('./optimization-settings-fixture.cjs')
const { FULL_ACCESS } = require('./access-fixture.cjs')

for (const locale of Object.keys(catalogs)) {
  for (const key of ['updates', 'updatesHint', 'betaHint', 'updatesConflict', 'allChannels', 'notifyBeta', 'loadUpdatesFailed']) {
    assert.ok(catalogs[locale].settings.miscellaneous[key], locale + ': ' + key)
  }
}

for (const allowed of [false, true]) {
  const prior = FULL_ACCESS.update
  try {
    FULL_ACCESS.update = allowed
    const card = fixture('en').render().props.children.flat().find(el => el?.type === 'DisplayPreferenceCard')
    assert.equal(card.props.children?.type === 'UpdatePreferences', allowed)
  } finally {
    FULL_ACCESS.update = prior
  }
}

async function exercise(channel) {
  const enabled = channel === 'beta'
  const state = { channel, show_all_channels: enabled, notify_beta: enabled }
  const slots = [], calls = [], events = []
  let index, tree, response = { ...state, show_all_channels: 'false' }
  const react = {
    createElement: (type, props, ...children) => ({ type, ...props, children }),
    useState(value) {
      const i = index++
      if (!(i in slots)) slots[i] = value
      return [slots[i], next => { slots[i] = typeof next === 'function' ? next(slots[i]) : next }]
    },
    useEffect(effect, [key]) {
      const i = index++
      if (slots[i] !== key) { slots[i] = key; effect() }
    },
  }
  const api = { fetchApi: async (url, options) => {
    assert.equal(url, '/api/proxmenux/self-update/preferences')
    calls.push(options.method === 'POST' ? JSON.parse(options.body) : 'GET')
    if (response instanceof Error) throw response
    return response
  } }
  const context = {
    exports: {}, React: react, AbortController, Event,
    window: { dispatchEvent: event => events.push(event.type) },
    require: name => ({
      react, '../lib/api-config': api, '../lib/i18n/provider': { useT: () => translator('en') },
      './ui/switch': { Switch: 'Switch' }, './ui/card': { CardContent: 'CardContent' },
    })[name] ?? {},
  }
  vm.runInNewContext(compile(read('components/update-preferences.tsx')), context)
  const render = () => { index = 0; tree = context.exports.UpdatePreferences() }
  const settle = async () => { render(); await new Promise(resolve => setImmediate(resolve)); render() }
  const flatten = node => typeof node === 'object' && node ? [node, ...node.children.flat().flatMap(flatten)] : []
  const button = name => flatten(tree).find(el => el.type === 'button' && el.children.includes(name))
  const toggle = id => flatten(tree).find(el => el.id === id)
  const click = name => { button(name).onClick(); render() }
  await settle()
  assert.ok(!button('Edit'), 'invalid API response cannot be saved')
  response = { ...state, show_all_channels: false }
  click('Retry')
  await settle()
  const all = () => toggle('show_all_channels')
  const notify = () => toggle('notify_beta')
  assert.ok(all().disabled && notify().disabled)
  click('Edit')
  assert.ok(button('Save').disabled)
  assert.equal(all().disabled, enabled)
  assert.equal(notify().disabled, false)
  if (!enabled) all().onCheckedChange(true)
  else notify().onCheckedChange(false)
  render()
  click('Cancel')
  assert.equal(all().checked, enabled)
  click('Edit')
  notify().onCheckedChange(!enabled)
  render()
  tree.onKeyDown({ key: 'Escape' })
  render()
  assert.equal(notify().checked, enabled)
  assert.deepEqual(calls, ['GET', 'GET'])
  click('Edit')
  notify().onCheckedChange(!enabled)
  render()
  response = new Error('untrusted backend detail')
  click('Save')
  assert.ok(all().disabled && button('Cancel').disabled)
  await settle()
  assert.ok(flatten(tree).some(el => el.role === 'alert' && el.children.includes('Save failed')))
  assert.equal(notify().checked, !enabled)
  assert.deepEqual(events, [])
  response = { ...state, notify_beta: !enabled }
  click('Save')
  await settle()
  const sent = { ...response, expected: { show_all_channels: enabled, notify_beta: enabled } }
  assert.deepEqual(calls.slice(2), [sent, sent])
  assert.deepEqual(events, ['proxmenux-update-settings'])
  assert.ok(button('Edit') && all().disabled && notify().disabled)
  assert.equal(notify().checked, !enabled)
  assert.equal(all().checked, enabled)

  click('Edit')
  notify().onCheckedChange(enabled)
  render()
  response = Object.assign(new Error('stale'), { status: 409 })
  click('Save')
  await new Promise(resolve => setImmediate(resolve))
  response = state
  await settle()
  assert.equal(calls.at(-1), 'GET')
  assert.deepEqual(calls.at(-2), { ...state, expected: { show_all_channels: enabled, notify_beta: !enabled } })
  assert.ok(button('Edit') && notify().disabled)
  assert.equal(notify().checked, enabled)
  assert.ok(flatten(tree).some(el => el.role === 'alert' && el.children.includes(catalogs.en.settings.miscellaneous.updatesConflict)))
  assert.deepEqual(events, ['proxmenux-update-settings'])
}
Promise.all(['stable', 'beta'].map(exercise)).then(() => console.log('PASS host update preferences'))
