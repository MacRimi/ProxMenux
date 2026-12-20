// Run the Monitor's actual OCI card and protection editor with fake HTTP.
const assert = require('node:assert/strict')
const vmContext = require('node:vm')
const { ts, read, compile, translator, catalogs } = require('./backup_i18n_seam.cjs')
const installation = '00000000-0000-0000-0000-000000008100'

const tree = ts.createSourceFile('vm.tsx', read('components/virtual-machines.tsx'),
  ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
let body, card
function visit(node) {
  if (ts.isVariableDeclaration(node) && node.name.getText(tree) === 'stackMember') {
    body = node.parent.parent.parent
  }
  if (ts.isJsxSelfClosingElement(node) && node.tagName.getText(tree) === 'OciUpdateProtection') {
    card = node.parent
    while (card && !(ts.isJsxElement(card) && card.openingElement.tagName.getText(tree) === 'Card')) {
      card = card.parent
    }
  }
  ts.forEachChild(node, visit)
}
visit(tree)
assert(body && card)
const declarations = body.statements.filter(ts.isVariableStatement).map(n => n.getText(tree)).join('\n')
const renderCard = compile(`exports.render = (ociInstance, selectedVM) => { ${declarations} return (${card.getText(tree)}) }`)
const editor = compile(read('components/oci-update-protection.tsx'))

function fixture(instance = {}, permission = true, outcome = 'ok') {
  const calls = [], slots = [], t = translator('en')
  let index, buttons, toggle, alert
  function state(initial) {
    const i = index++
    if (i === slots.length) slots.push(initial)
    return [slots[i], value => { slots[i] = value }]
  }
  const React = {
    useState: state, useId: () => 'control', useRef: current => state({ current })[0],
    createElement(tag, props, ...children) {
      if (typeof tag === 'function') return tag(props)
      const text = children.filter(x => typeof x === 'string').join('')
      if (tag === 'button') buttons[text] = props
      if (tag === 'switch') toggle = props
      if (props?.role === 'alert') alert = text
      return text
    },
  }
  const dependencies = {
    react: React, 'lucide-react': {}, './ui/button': { Button: 'button' },
    './ui/switch': { Switch: 'switch' }, './ui/label': { Label: 'label' },
    '../lib/i18n/provider': { useT: () => t },
    '../lib/api-config': { async fetchApi(url, options) {
      const data = JSON.parse(options.body)
      calls.push({url, method: options.method, ...data})
      if (outcome === 'lost') throw new Error('unreachable')
      if (['busy', 'changed'].includes(outcome)) throw { body: { error: outcome } }
      return { ok: true, vmid: 8100, installation_id: outcome === 'reused' ? 'other' : installation,
        updates_blocked: data.blocked }
    } },
  }
  const component = {}
  new Function('exports', 'require', 'React', editor)(component, id => dependencies[id], React)
  const vm = { vmid: 8100, app_watches: [{ installed_via: 'oci_image', update_available: true, latest_digest: 'new' }] }
  const scope = {
    React, t, ...component, exports: {}, selectedVM: vm, vmData: [{vmid: 8101}], ociImageLabel: (_, digest) => digest,
    capabilities: { update: permission, guests: true }, applyBackupStorage: '', selectedBackupStorage: '',
    ociInstance: { vmid: vm.vmid, installation_id: installation, primary_vmid: vm.vmid, members: [8100, 8101],
      pending: false, updates_blocked: false, ...instance },
    savingOciProtection: false, setSavingOciProtection: value => { scope.savingOciProtection = value },
    setOciInstance: update => { scope.ociInstance = update(scope.ociInstance) },
    Button: 'button', Card: 'section', CardContent: 'div', Package: 'i', ArrowUpCircle: 'i',
    Settings2: 'i', Info: 'i', ChevronRight: 'i', RefreshCw: 'i',
  }
  vmContext.runInNewContext(renderCard, scope)
  function render() {
    index = 0
    buttons = {}
    toggle = alert = null
    const text = scope.exports.render(scope.ociInstance, scope.selectedVM)
    assert.ok(text.includes(t('vmLxc.ociUpdates.newImage', {image: 'new'})), 'the update notice stays visible')
    return { buttons, toggle, alert }
  }
  return { render, calls, scope, t }
}

async function run() {
  for (const blocked of [true, false]) for (const stack of [true, false]) {
    const { render, calls } = fixture({updates_blocked: blocked, stack})
    assert.equal(render().buttons.Update.disabled, blocked)
    assert.equal(render().toggle.disabled, true)
    assert.ok(render().buttons.Modify)
    render().buttons.Edit.onClick()
    assert.equal(render().buttons.Save.disabled, true)
    render().toggle.onCheckedChange(!blocked)
    render().buttons.Cancel.onClick()
    assert.equal(render().toggle.checked, blocked)
    assert.equal(calls.length, 0)
    render().buttons.Edit.onClick()
    render().toggle.onCheckedChange(!blocked)
    const save = render().buttons.Save.onClick
    const saved = save()
    assert.equal(render().buttons.Update.disabled, true)
    assert.equal(render().toggle.disabled, true)
    await Promise.all([saved, save()])
    assert.deepEqual(calls, [{url: '/api/lxc/8100/oci-update-protection', method: 'PUT',
      installation_id: installation, expected_blocked: blocked, blocked: !blocked}])
    assert.equal(render().toggle.checked, !blocked)
    assert.equal(render().buttons.Update.disabled, !blocked)
  }
  for (const outcome of ['busy', 'changed', 'reused', 'lost']) {
    const { render, t } = fixture({ updates_blocked: true }, true, outcome)
    render().buttons.Edit.onClick()
    render().toggle.onCheckedChange(false)
    await render().buttons.Save.onClick()
    assert.equal(render().buttons.Update.disabled, true)
    assert.equal(render().toggle.checked, true)
    assert.equal(render().alert, t('vmLxc.ociUpdates.' +
      (outcome === 'busy' ? 'busyNote' : outcome === 'lost' ? 'protectionFailed' : 'protectionChanged')))
  }
  const stale = fixture()
  stale.render().buttons.Edit.onClick()
  stale.render().toggle.onCheckedChange(true)
  const pending = stale.render().buttons.Save.onClick()
  stale.scope.ociInstance = { vmid: 8100, installation_id: 'other', updates_blocked: false }
  await pending
  assert.equal(stale.scope.ociInstance.updates_blocked, false)
  const member = fixture({stack: true, primary_vmid: 8101, updates_blocked: true}).render()
  assert.ok(member.toggle.checked && member.toggle.disabled && member.buttons['Open the main container'])
  assert.ok(!member.buttons.Edit && !member.buttons.Update)
  const readonly = fixture({}, false).render()
  assert.ok(!readonly.buttons.Edit && !readonly.buttons.Update && readonly.toggle.disabled)
  const missingIdentity = fixture({installation_id: undefined, updates_blocked: true}).render()
  assert.ok(!missingIdentity.buttons.Edit && missingIdentity.toggle.disabled && missingIdentity.buttons.Update.disabled)
  const recovery = fixture({pending: true, updates_blocked: true}).render()
  assert.ok(!recovery.buttons.Edit && !recovery.buttons.Recover.disabled)
  const legacy = fixture({updates_blocked: null}).render()
  assert.ok(!legacy.toggle && !legacy.buttons.Edit && !legacy.buttons.Update.disabled)
  for (const {vmLxc} of Object.values(catalogs)) {
    assert.ok(vmLxc.scheduled.reasonOciUpdatesBlocked)
    for (const key of ['blockUpdates','updatesBlocked','protectionHelp','protectionChanged','protectionFailed']) {
      assert.ok(vmLxc.ociUpdates[key])
    }
  }
  console.log('PASS OCI protection: standalone, stack, roles, notices, recovery, conflicts and legacy engine')
}
run().catch(error => { console.error(error); process.exitCode = 1 })
