// From AppImage: npm run build && node tests/pve-renewal.cjs
// Requires Playwright with Chromium. All network traffic is intercepted.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const root = path.resolve(process.argv[2] || 'out')
const key = 'proxmenux-auth-token'

async function check(browser, name, authenticated, status, expected, count, replacement, initial = 'PVE:old') {
  const page = await browser.newPage({ serviceWorkers: 'block' })
  try {
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    await page.route('**/*', route => {
      const url = new URL(route.request().url())
      const file = path.resolve(root, '.' + (url.pathname === '/' ? '/index.html' : url.pathname))
      if (url.host === 'monitor.test' && file.startsWith(root + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) {
        return route.fulfill({ path: file })
      }
      return route.fulfill({ status: 404, json: {} })
    })
    await page.addInitScript(({key, initial, authenticated, status, replacement, requireOIDC}) => {
      localStorage.setItem(key, initial)
      window.calls = 0
      const timers = new Map()
      const interval = window.setInterval.bind(window)
      const clear = window.clearInterval.bind(window)
      window.setInterval = (fn, ms, ...args) => {
        if (ms !== 600000) return interval(fn, ms, ...args)
        const id = -1 - (window.serial = (window.serial || 0) + 1)
        timers.set(id, fn)
        return id
      }
      window.clearInterval = id => { if (!timers.delete(id)) clear(id) }
      window.tick = async () => { for (const fn of [...timers.values()]) await fn() }
      const original = window.fetch.bind(window)
      window.fetch = async (input, options) => {
        const url = new URL(input.url || input, location.href)
        if (url.pathname === '/api/auth/status') {
          window.ready = true
          const only = requireOIDC && window.calls > 0
          return Response.json({ auth_enabled: true, auth_configured: true, access_mode: 'proxmox',
            authenticated: authenticated && !only, pve_auth: !only, local_account: true, oidc_only: only })
        }
        if (url.pathname === '/api/auth/oidc/status' && requireOIDC)
          return Response.json({enabled: true, provider_name: 'Test IdP', login_url: '/api/auth/oidc/start'})
        if (url.pathname === '/api/auth/pve/renew') {
          window.calls++
          if (replacement !== undefined) {
            if (replacement === null) localStorage.removeItem(key)
            else localStorage.setItem(key, replacement)
          }
          if (!status) throw new TypeError('offline')
          return Response.json(status === 200 ? {ticket: 'PVE:new'} : {success: false}, {status})
        }
        if (url.pathname === '/api/auth/pve/session') return Response.json({}, {status: 404})
        if (url.pathname.startsWith('/api/')) return new Promise(() => {})
        return original(input, options)
      }
    }, {key, initial, authenticated, status, replacement, requireOIDC: name === 'OIDC required'})
    await page.goto('https://monitor.test/')
    await page.waitForFunction(() => window.ready, null, {timeout: 5000})
    if (authenticated) await page.waitForFunction(() => window.serial > 0, null, {timeout: 5000})
    else await page.locator('input[type=password]').first().waitFor({timeout: 5000})
    const result = await page.evaluate(async key => {
      for (let i = 0; i < 57; i++) await window.tick()
      return [window.calls, localStorage.getItem(key)]
    }, key)
    console.log(name, result)
    assert.deepEqual(result, [count, expected])
    if (name === 'refused') await page.locator('input[type=password]').first().waitFor({timeout: 5000})
    if (name === 'OIDC required') {
      await page.locator('a[href="/api/auth/oidc/start"]').waitFor({timeout: 5000})
      await page.locator('input[type=password]').waitFor({state: 'detached', timeout: 5000})
    }
    assert.deepEqual(errors, [])
  } finally { await page.close() }
}

async function main() {
  const browser = await chromium.launch()
  try {
    for (const args of [
      ['login screen', false, 401, 'PVE:old', 0],
      ['refused', true, 401, null, 1],
      ['OIDC required', true, 401, null, 1],
      ['renewed', true, 200, 'PVE:new', 57],
      ['service unavailable', true, 503, 'PVE:old', 57],
      ['offline', true, 0, 'PVE:old', 57],
      ['late refusal', true, 401, 'local', 1, 'local'],
      ['late success', true, 200, 'local', 1, 'local'],
      ['logout', true, 200, null, 1, null],
      ['local', true, 200, 'local', 0, undefined, 'local'],
    ]) {
      try { await check(browser, ...args) } catch (e) { console.error(e.message); process.exitCode = 1 }
    }
  } finally { await browser.close() }
}
main().catch(e => { console.error(e); process.exitCode = 1 })
