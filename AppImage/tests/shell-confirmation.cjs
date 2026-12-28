// Exercise the shared ticket helper without opening a WebSocket.
const assert = require("node:assert/strict")
const { read, compile } = require("../../tests/backup_i18n_seam.cjs")
const api = {}
let calls = []
let response = { ticket: "base" }
const fetchApi = async (url, options) => {
  assert.equal(url, "/api/terminal/ticket")
  calls.push(options)
  if (response instanceof Error) throw response
  return response
}
new Function("exports", "require", compile(read("lib/terminal-ws.ts")))(api, () => ({ fetchApi }))

async function run() {
  const ws = "wss://example.test/ws/terminal"
  assert.equal(await api.getTicketedWsUrl(ws, true), ws + "?ticket=base")
  assert.deepEqual(JSON.parse(calls.pop().body), { shell: true })
  assert.equal(await api.fetchTerminalTicket(), "base")
  assert.equal(calls.pop().body, undefined)
  response = { confirm_terminal: true, username: "fixture", requires_totp: true }
  assert.equal(await api.getTicketedWsUrl(ws, true), "")
  let finish
  const stop = api.registerShellPrompt(async challenge => {
    assert.deepEqual(challenge, { username: "fixture", requires_totp: true })
    return finish
  })
  finish = null
  assert.equal(await api.getTicketedWsUrl(ws, true), "")
  finish = "once"
  assert.equal(await api.getTicketedWsUrl(ws, true), ws + "?ticket=once")
  stop()
  assert.equal(await api.getTicketedWsUrl(ws, true), "")
  response = Error("network")
  let failed = false
  const stopError = api.registerShellPrompt(async challenge => {
    failed = challenge === null
    return null
  })
  assert.equal(await api.getTicketedWsUrl(ws, true), "")
  assert.equal(failed, true)
  stopError()
  const panel = read("components/terminal-panel.tsx")
  assert.equal(panel.match(/getTicketedWsUrl\(wsUrl, true\)/g).length, 2)
  assert.match(read("components/lxc-terminal-modal.tsx"), /getTicketedWsUrl\(wsUrl, true\)/)
  assert.match(read("app/page.tsx"), /<ShellConfirmation \/>/)
}
run().catch(error => { console.error(error); process.exitCode = 1 })
