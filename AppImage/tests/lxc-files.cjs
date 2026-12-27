// From AppImage: npm run build && node tests/lxc-files.cjs
// Requires Playwright and Chromium. The Monitor and all guest data are fixtures.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const root = path.resolve(process.argv[2] || 'out')
const guest = { vmid: 301, node: 'lab', type: 'lxc', name: 'sample-ct', status: 'running',
  maxcpu: 1, cpu: 0, mem: 0, maxmem: 335544320, disk: 0, maxdisk: 2147483648, uptime: 200 }
const files = [{ key: 'hostname', path: '/etc/hostname' }, { key: 'hosts', path: '/etc/hosts' }]

async function check(browser, mode) {
  const page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, locale: 'en-US' })
  const vm = { ...guest, ...({ stopped: { status: 'stopped' }, vm: { type: 'qemu' } }[mode] || {}) }
  const reads = []
  let instance = 'original'
  let listed = files
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  try {
    await page.route('**/*', route => {
      const url = new URL(route.request().url())
      if (url.host !== 'monitor.test') return route.abort()
      const file = path.resolve(root, '.' + (url.pathname === '/' ? '/index.html' : url.pathname))
      if (file.startsWith(root + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) {
        return route.fulfill({ path: file })
      }
      const json = data => route.fulfill({ json: data })
      switch (url.pathname) {
        case '/api/auth/status':
          return json({ auth_enabled: mode !== 'open', auth_configured: true, authenticated: true,
            access_mode: mode === 'open' ? 'open' : 'password', capabilities: {
              admin: mode !== 'operator', guests: true, view: true, execute: true, terminal: true,
            } })
        case '/api/vms': return json([vm])
        case '/api/vms/301': return json({ ...vm, config: { hostname: vm.name, cores: 1 } })
        case '/api/lxc/301/files': {
          const key = url.searchParams.get('key')
          reads.push(key)
          if (!key) return json({ files: listed, instance })
          if (instance !== url.searchParams.get('instance')) return route.fulfill({ status: 409, json: {} })
          return json({ text: key === 'hostname' ? '<b>sample</b>' : 'first\nsecond\nthird\nSecond SECOND' })
        }
        default: return route.fulfill({ status: 404, json: {} })
      }
    })
    await page.addInitScript(version => {
      localStorage.setItem('proxmenux-auth-token', 'fixture')
      localStorage.setItem('proxmenux-onboarding-seen', 'true')
      localStorage.setItem('proxmenux-last-seen-version', version)
    }, require('../package.json').version)
    await page.goto('https://monitor.test/')
    await page.getByRole('tab', { name: 'VMs & LXCs' }).click()
    await page.getByText(vm.name, { exact: true }).first().click()
    const modal = page.getByRole('dialog')
    await modal.waitFor()
    const button = name => modal.getByRole('button', { name, exact: true })
    assert.deepEqual(reads, [])
    if (mode === 'admin') {
      await button('Files').click()
      await button('/etc/hostname').click()
      const text = modal.getByText('<b>sample</b>', { exact: true })
      await text.waitFor()
      await button('/etc/hosts').click()
      const input = modal.getByRole('searchbox')
      await input.fill('SECOND')
      const mark = modal.locator('mark')
      await mark.waitFor()
      assert.equal(await mark.textContent(), 'second')
      assert.equal(await mark.locator('xpath=../..').locator('span[aria-hidden]').textContent(), '2')
      assert.equal(await modal.getByText('first', { exact: true }).count(), 0)
      await input.press('Enter')
      assert.equal(await mark.textContent(), 'Second')
      await button('Show context').click()
      await modal.getByText('first', { exact: true }).waitFor()
      await button('Next match').click()
      assert.equal(await mark.textContent(), 'SECOND')
      await button('Next match').click()
      assert.equal(await mark.textContent(), 'second')
      await button('Previous match').click()
      assert.equal(await mark.textContent(), 'SECOND')
      await input.press('Shift+Enter')
      assert.equal(await mark.textContent(), 'Second')
      await input.fill('.*')
      await modal.getByText('No matches', { exact: true }).waitFor()
      assert.ok(await button('Next match').isDisabled())
      assert.equal(await mark.count(), 0)
      assert.deepEqual(reads, [null, 'hostname', 'hosts'])
      await button('Close /etc/hosts').click()
      await text.waitFor()
      assert.equal(await input.inputValue(), '')
      await button('/etc/hosts').click()
      await input.waitFor()
      listed = [files[0]]
      await button('Refresh').click()
      await text.waitFor()
      assert.equal(await button('Close /etc/hosts').count(), 0)
      await input.fill('<b>')
      await mark.waitFor()
      assert.equal(await mark.textContent(), '<b>')
      assert.equal(await modal.getByRole('region', { name: '/etc/hostname' }).locator('b').count(), 0)
      instance = 'replacement'
      await button('Refresh').click()
      await modal.getByText('Select a file to preview it. You can collapse folders.').waitFor()
      assert.equal(await text.count(), 0)
      assert.deepEqual(reads, [null, 'hostname', 'hosts', 'hostname', 'hosts', null, 'hostname', null])

      // On a narrow display the current tab should stay visible without
      // manually scrolling the row of tabs.
      await page.setViewportSize({ width: 390, height: 844 })
      listed = Array.from({ length: 5 }, (_, i) => ({ key: 'file' + i, path: '/var/log/example-' + i + '.log' }))
      await button('Refresh').click()
      for (const entry of listed) {
        await button(entry.path).click()
        await modal.getByRole('region', { name: entry.path }).waitFor()
      }
      const lastTab = await button('example-4.log').boundingBox()
      assert.ok(lastTab.x >= 0 && lastTab.x + lastTab.width <= 390)
    } else {
      assert.equal(await button('Files').count(), 0)
      assert.deepEqual(reads, [])
    }
    assert.deepEqual(errors, [])
    console.log('PASS', mode)
  } finally { await page.close() }
}

async function main() {
  const browser = await chromium.launch(process.env.CHROME_CHANNEL ? { channel: process.env.CHROME_CHANNEL } : {})
  try {
    for (const mode of ['admin', 'open', 'operator', 'stopped', 'vm']) await check(browser, mode)
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
