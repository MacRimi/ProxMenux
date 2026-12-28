// Render the Secure Gateway page and its OCI card with stub hooks and check the
// element tree: the OCI install terminal keeps its React identity whichever
// branch the page shows, the post-deploy links name this host, Connect uses
// the saved settings or the container's own hostname, the card terminals
// follow the variant and a stopped or drifted Tailscale offers its admin-only
// actions.
const assert = require('node:assert/strict')
const vm = require('node:vm')
const { read, compile, translator } = require('./backup_i18n_seam.cjs')

const t = translator('en')
const Fragment = Symbol.for('react.fragment')
const React = {
  Fragment,
  createElement: (type, props, ...children) => ({ type, key: props?.key ?? null, props: { ...props, children } }),
}

function ScriptTerminalModal() {}
function SecureGatewayOciCard() {}
const stubs = new Map()
const stub = name => {
  if (!stubs.has(name)) stubs.set(name, { [name]: function () {} }[name])
  return stubs.get(name)
}

function load(file, exportName, capabilities = { admin: true, guests: true, update: true }) {
  const source = read(file)
  const names = [...source.matchAll(/const \[(\w+), \w+\] = useState/g)].map(m => m[1])
  const hooks = { states: [], refs: [], next: 0, refNext: 0, names }
  const react = {
    Fragment,
    useState(init) {
      const i = hooks.next++
      if (!(i in hooks.states)) hooks.states[i] = typeof init === 'function' ? init() : init
      return [hooks.states[i], value => {
        hooks.states[i] = typeof value === 'function' ? value(hooks.states[i]) : value
      }]
    },
    useRef(init) {
      const i = hooks.refNext++
      if (!(i in hooks.refs)) hooks.refs[i] = { current: init }
      return hooks.refs[i]
    },
    useEffect() {},
  }
  const modules = {
    react,
    '../lib/i18n/provider': { useT: () => t },
    '../lib/access': { useAccess: () => ({ capabilities }) },
    '../lib/api-config': { fetchApi: () => new Promise(() => {}) },
    './script-terminal-modal': { ScriptTerminalModal },
    './secure-gateway-oci-card': { SecureGatewayOciCard, isTailscaleApiToken: () => false, ociErrorKey: () => null },
    '../lib/script-completion': { OCI_CANCELLED_EXIT_CODE: 130, shouldRefreshOciAfterCompletion: () => true },
  }
  const scope = {
    exports: {}, React, console, setTimeout, clearTimeout, window: { addEventListener() {}, removeEventListener() {} },
    require: name => modules[name] || new Proxy({}, { get: (_, key) => stub(String(key)) }),
  }
  vm.runInNewContext(compile(source), scope)
  const component = scope.exports[exportName]
  return {
    set(name, value) {
      const i = names.indexOf(name)
      assert.ok(i >= 0, `state ${name}`)
      hooks.states[i] = value
    },
    get: name => hooks.states[names.indexOf(name)],
    render(props) {
      hooks.next = 0
      hooks.refNext = 0
      const tree = component(props)
      assert.equal(hooks.next, names.length, 'every useState of the component is known')
      return tree
    },
  }
}

const typeName = type => type === Fragment ? 'Fragment' : typeof type === 'function' ? type.name : String(type)

// The React identity of the first element that matches, as reconciliation sees
// it: a key or a slot index, and a type, at every level from the component root.
function identity(tree, match) {
  const walk = (list, path) => {
    for (let i = 0; i < list.length; i++) {
      const node = list[i]
      if (Array.isArray(node)) {
        const found = walk(node, [...path, `${i}:array`])
        if (found) return found
        continue
      }
      if (!node || typeof node !== 'object') continue
      const step = `${node.key !== null ? `key=${node.key}` : i}:${typeName(node.type)}`
      if (match(node)) return [...path, step]
      const found = walk(node.props.children || [], [...path, step])
      if (found) return found
    }
    return null
  }
  // A component returning an unkeyed fragment is reconciled by its children.
  const root = tree && tree.type === Fragment && tree.key === null ? tree.props.children : [tree]
  return walk(root, [])
}

function find(tree, match) {
  const out = []
  const walk = node => {
    if (Array.isArray(node)) return node.forEach(walk)
    if (!node || typeof node !== 'object') return
    if (match(node)) out.push(node)
    ;(node.props.children || []).forEach(walk)
  }
  walk(tree)
  return out
}

const text = node => {
  if (Array.isArray(node)) return node.map(text).join('')
  if (node === null || node === undefined || node === false || node === true) return ''
  if (typeof node !== 'object') return String(node)
  return text(node.props.children || [])
}

const official = { kind: 'oci', vmid: 120, variant: 'official', hostname: 'tailscale-gw', state: 'running', tailscale: null, update: null }
const catalog = { ...official, vmid: 121, variant: 'catalog', hostname: 'tailscale' }

// 1. The install terminal and the OCI cards survive every branch switch.
{
  const page = load('components/secure-gateway-setup.tsx', 'SecureGatewaySetup')
  page.set('loading', false)
  page.set('ociInstallOpen', true)
  const states = {
    notInstalled: [{ state: 'not_installed' }, []],
    ociOnly: [{ state: 'not_installed' }, [official]],
    lxcOnly: [{ state: 'running', uptime_seconds: 0 }, []],
    both: [{ state: 'running', uptime_seconds: 0 }, [official]],
    catalogOnly: [{ state: 'not_installed' }, [catalog]],
  }
  const terminal = {}, cards = {}
  for (const [name, [status, gateways]] of Object.entries(states)) {
    page.set('appStatus', status)
    page.set('ociGateways', gateways)
    const tree = page.render()
    terminal[name] = identity(tree, node => node.type === ScriptTerminalModal)
    assert.ok(terminal[name], `install terminal rendered in ${name}`)
    if (gateways.length) cards[name] = identity(tree, node => node.type === SecureGatewayOciCard)
  }
  for (const name of Object.keys(states)) {
    assert.deepEqual(terminal[name], terminal.notInstalled, `install terminal keeps its identity in ${name}`)
  }
  assert.deepEqual(cards.both, cards.ociOnly, 'OCI cards keep their identity next to the LXC card')
}

// 2. The post-deploy links use the host address the routes reach.
{
  const page = load('components/secure-gateway-setup.tsx', 'SecureGatewaySetup')
  page.set('loading', false)
  page.set('showPostDeployInfo', true)
  page.set('hostIp', '192.168.0.46')
  page.set('networks', [{ interface: 'vmbr0', subnet: '192.168.0.0/24', ip: '192.168.0.46' },
    { interface: 'vmbr1', subnet: '10.10.0.0/24', ip: '10.10.0.2' }])
  const links = routes => {
    page.set('deployedConfig', { advertise_routes: routes, hostname: 'proxmox-gateway' })
    return find(page.render(), node => node.type === 'span' && /:800[68]$/.test(text(node))).map(text)
  }
  assert.deepEqual(links(['192.168.0.0/24']), ['192.168.0.46:8006', '192.168.0.46:8008'])
  assert.deepEqual(links(['192.168.0.46/32']), ['192.168.0.46:8006', '192.168.0.46:8008'])
  assert.deepEqual(links(['10.10.0.0/24']), ['10.10.0.2:8006', '10.10.0.2:8008'])
  assert.deepEqual(links(['172.16.0.0/24']), [], 'no links when no host address is routed')
  assert.deepEqual(links([]), [], 'no links without routes')
}

// 3. Connect pre-fills the container's own hostname and gives the old one back.
{
  const page = load('components/secure-gateway-setup.tsx', 'SecureGatewaySetup')
  page.set('loading', false)
  page.set('appStatus', { state: 'not_installed' })
  page.set('ociGateways', [official, { ...catalog, hostname: 'bad.name' }])
  page.set('config', { hostname: 'my-lxc-gateway' })
  page.set('configSchema', { hostname: { type: 'text', label: 'Hostname', description: '', default: 'proxmox-gateway' } })
  const connect = vmid => {
    const card = find(page.render(), node => node.type === SecureGatewayOciCard)[0]
    card.props.onConnect(vmid)
  }
  const closeWizard = () => {
    const wizard = find(page.render(), node => typeName(node.type) === 'Dialog')[0]
    wizard.props.onOpenChange(false)
  }
  connect(120)
  assert.equal(page.get('connectVmid'), 120)
  assert.equal(page.get('config').hostname, 'tailscale-gw')
  closeWizard()
  assert.equal(page.get('config').hostname, 'my-lxc-gateway')
  connect(121)
  assert.equal(page.get('config').hostname, 'proxmox-gateway', 'an invalid container hostname falls back to the default')
  closeWizard()
  assert.equal(page.get('config').hostname, 'my-lxc-gateway')
}

// 3b. Connect pre-fills the settings of the last successful connect, maps the
// saved routes back to their access scope and gives the old settings back.
{
  const page = load('components/secure-gateway-setup.tsx', 'SecureGatewaySetup')
  page.set('loading', false)
  page.set('appStatus', { state: 'not_installed' })
  page.set('hostIp', '192.168.0.46')
  page.set('networks', [{ interface: 'vmbr1', subnet: '10.10.0.0/24', ip: '10.10.0.2' },
    { interface: 'vmbr0', subnet: '192.168.0.0/24', ip: '192.168.0.46', recommended: true }])
  page.set('configSchema', { hostname: { type: 'text', label: 'Hostname', description: '', default: 'proxmox-gateway' } })
  const before = { hostname: 'my-lxc-gateway', access_mode: 'host_only', advertise_routes: [], exit_node: false, accept_routes: false }
  const saved = (routes, extra = {}) => ({ hostname: 'saved-gw', advertise_routes: routes, exit_node: true, accept_routes: true, ...extra })
  const connect = (gateway) => {
    page.set('ociGateways', [gateway])
    page.set('config', { ...before })
    const card = find(page.render(), node => node.type === SecureGatewayOciCard)[0]
    card.props.onConnect(gateway.vmid)
    const config = { ...page.get('config') }
    const wizard = find(page.render(), node => typeName(node.type) === 'Dialog')[0]
    wizard.props.onOpenChange(false)
    assert.deepEqual({ ...page.get('config') }, { ...before, auth_key: '' }, 'closing gives the old settings back')
    return config
  }
  const pick = c => ({ hostname: c.hostname, access_mode: c.access_mode, advertise_routes: [...c.advertise_routes],
    exit_node: c.exit_node, accept_routes: c.accept_routes })
  assert.deepEqual(pick(connect({ ...official, saved_settings: saved(['192.168.0.46/32']) })),
    { hostname: 'saved-gw', access_mode: 'host_only', advertise_routes: [], exit_node: true, accept_routes: true })
  assert.deepEqual(pick(connect({ ...official, saved_settings: saved(['192.168.0.0/24'], { exit_node: false }) })),
    { hostname: 'saved-gw', access_mode: 'proxmox_network', advertise_routes: ['192.168.0.0/24'], exit_node: false, accept_routes: true })
  assert.deepEqual(pick(connect({ ...official, saved_settings: saved(['10.10.0.0/24', '192.168.0.0/24']) })),
    { hostname: 'saved-gw', access_mode: 'custom', advertise_routes: ['10.10.0.0/24', '192.168.0.0/24'], exit_node: true, accept_routes: true })
  assert.deepEqual(pick(connect({ ...official, saved_settings: saved(['10.10.0.0/24']) })).access_mode, 'custom',
    'a single route that is not the recommended network is custom')
  assert.deepEqual(pick(connect({ ...official, saved_settings: saved([], { hostname: '' }) })),
    { hostname: 'tailscale-gw', access_mode: 'custom', advertise_routes: [], exit_node: true, accept_routes: true },
    'an empty saved hostname keeps the container one')
  assert.deepEqual(pick(connect({ ...official, saved_settings: null })),
    { ...before, hostname: 'tailscale-gw' }, 'without saved settings only the hostname changes')
}

// 4. The update and remove terminals of a card name what they act on.
{
  const card = load('components/secure-gateway-oci-card.tsx', 'SecureGatewayOciCard')
  const terminalFor = (gateway, action) => {
    card.set('manage', action)
    const props = { gateway, onReload: async () => {}, onConnect() {}, formatLastChecked: () => '' }
    return find(card.render(props), node => node.type === ScriptTerminalModal)[0].props
  }
  const sg = (key, params) => t(`securityPage.secureGateway.${key}`, params)
  let term = terminalFor(official, 'remove')
  assert.equal(term.title, sg('oci.removeTerminalTitle'))
  assert.equal(term.description, sg('oci.manageTerminalDescription'))
  term = terminalFor(catalog, 'remove')
  assert.equal(term.title, sg('oci.removeAppTerminalTitle'))
  assert.equal(term.description, sg('oci.manageAppTerminalDescription', { vmid: 121 }))
  assert.ok(!/Secure Gateway/.test(term.title + term.description))
  term = terminalFor(catalog, 'update')
  assert.equal(term.title, sg('oci.updateAppTerminalTitle'))
  assert.ok(term.description.includes('121'))
}

// 5. A stopped Tailscale offers Bring up and drifted settings Re-apply
// settings, to admins only; a session lost to NeedsLogin keeps Connect.
{
  const sg = (key, params) => t(`securityPage.secureGateway.${key}`, params)
  const loggedIn = { backend_state: 'Running', logged_in: true, needs_approval: false, online: true }
  const props = gateway => ({ gateway, onReload: async () => {}, onConnect() {}, formatLastChecked: () => '' })
  const buttons = (tree) => find(tree, node => typeName(node.type) === 'Button').map(text)
  const view = (gateway, capabilities) => {
    const tree = load('components/secure-gateway-oci-card.tsx', 'SecureGatewayOciCard', capabilities).render(props(gateway))
    return { tree, buttons: buttons(tree), all: text(tree) }
  }
  const admin = { admin: true, guests: true, update: true }
  const viewer = { admin: false, guests: true, update: false }

  const stopped = { ...official, stopped: true, tailscale: { ...loggedIn, backend_state: 'Stopped', online: false } }
  let v = view(stopped, admin)
  assert.ok(v.buttons.some(b => b.includes(sg('oci.bringUp'))), 'Bring up for a stopped Tailscale')
  assert.ok(!v.buttons.some(b => b.includes(sg('oci.connect'))), 'no Connect while the node key is valid')
  assert.ok(v.all.includes(sg('oci.state.stopped')))
  assert.ok(v.all.includes(sg('oci.stoppedNote')))
  v = view(stopped, viewer)
  assert.ok(!v.buttons.some(b => b.includes(sg('oci.bringUp'))), 'Bring up is admin-only')
  assert.ok(v.all.includes(sg('oci.state.stopped')))
  v = view({ ...stopped, state: 'stopped' }, admin)
  assert.ok(!v.buttons.some(b => b.includes(sg('oci.bringUp'))), 'no Bring up while the container is stopped')

  const drift = { ...catalog, settings_drift: { fields: ['hostname', 'routes'] }, tailscale: loggedIn }
  v = view(drift, admin)
  assert.ok(v.buttons.some(b => b.includes(sg('oci.reapplySettings'))), 'Re-apply settings for drifted settings')
  assert.ok(v.all.includes(sg('oci.settingsDrift', {
    fields: `${sg('oci.driftFields.hostname')}, ${sg('oci.driftFields.advertiseRoutes')}`,
  })), 'the warning names the drifted settings')
  v = view(drift, viewer)
  assert.ok(!v.buttons.some(b => b.includes(sg('oci.reapplySettings'))), 'Re-apply settings is admin-only')
  assert.ok(v.all.includes(sg('oci.driftFields.hostname')), 'the warning is shown to every user')
  v = view({ ...drift, settings_drift: null }, admin)
  assert.ok(!v.buttons.some(b => b.includes(sg('oci.reapplySettings'))))
  v = view({ ...drift, stopped: true }, admin)
  assert.deepEqual(v.buttons.filter(b => b.includes(sg('oci.reapplySettings')) || b.includes(sg('oci.bringUp'))),
    [sg('oci.bringUp')], 'a stopped Tailscale is brought up, not re-applied')

  const needsLogin = { ...official, tailscale: { ...loggedIn, backend_state: 'NeedsLogin', logged_in: false, online: false } }
  v = view(needsLogin, admin)
  assert.ok(v.buttons.some(b => b.includes(sg('oci.connect'))), 'Connect for NeedsLogin')
  assert.ok(!v.buttons.some(b => b.includes(sg('oci.bringUp')) || b.includes(sg('oci.reapplySettings'))))
}

// 6. Both actions call apply-settings, map refusals and read the gateway again.
{
  const sg = (key, params) => t(`securityPage.secureGateway.${key}`, params)
  const calls = []
  let reloads = 0
  let answer = async () => ({ success: true, message: '', state: 'Running' })
  const source = read('components/secure-gateway-oci-card.tsx')
  const scope = {
    exports: {}, React, console,
    require: name => ({
      react: { Fragment, useState: init => [init, () => {}], useRef: init => ({ current: init }), useEffect() {} },
      '../lib/i18n/provider': { useT: () => t },
      '../lib/access': { useAccess: () => ({ capabilities: { admin: true, guests: true, update: true } }) },
      '../lib/api-config': { fetchApi: (url, init) => { calls.push([url, init?.method]); return answer() } },
      './script-terminal-modal': { ScriptTerminalModal },
      '../lib/script-completion': { OCI_CANCELLED_EXIT_CODE: 130, shouldRefreshOciAfterCompletion: () => true },
    }[name] || new Proxy({}, { get: (_, key) => stub(String(key)) })),
  }
  vm.runInNewContext(compile(source), scope)
  const { SecureGatewayOciCard: Card, ociErrorKey } = scope.exports
  const gateway = { ...official, stopped: true, tailscale: { backend_state: 'Stopped', logged_in: true, needs_approval: false, online: false } }
  const bringUp = () => find(Card({ gateway, onReload: async () => { reloads++ }, onConnect() {}, formatLastChecked: () => '' }),
    node => typeName(node.type) === 'Button' && text(node).includes(sg('oci.bringUp')))[0]
  ;(async () => {
    await bringUp().props.onClick()
    assert.deepEqual(calls, [['/api/oci/oci-gateway/120/apply-settings', 'POST']])
    assert.equal(reloads, 1, 'the card reads the gateway again')
    answer = async () => { const e = new Error('x'); e.body = { code: 'not_logged_in' }; throw e }
    await bringUp().props.onClick()
    assert.equal(reloads, 2, 'a refusal also reads the gateway again')
    for (const [code, key] of [['not_logged_in', 'oci.errors.notLoggedIn'], ['busy', 'oci.errors.busy'],
      ['not_running', 'oci.errors.notRunning'], ['not_a_gateway', 'oci.errors.notAGateway'], ['no_settings', 'oci.errors.noSettings']]) {
      assert.equal(ociErrorKey(code), key, code)
      assert.notEqual(sg(key, { vmid: 120 }), `securityPage.secureGateway.${key}`, `${key} is translated`)
    }
    console.log('secure gateway setup ui: ok')
  })().catch(err => { console.error(err); process.exit(1) })
}
