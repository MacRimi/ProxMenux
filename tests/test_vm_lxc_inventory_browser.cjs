// Run after npm run build in AppImage: node tests/test_vm_lxc_inventory_browser.cjs
// Set CHROMIUM_BIN if Chromium is not on PATH. Requests are intercepted before navigation.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const os = require("node:os")
const path = require("node:path")
const { spawn } = require("node:child_process")

const app = path.resolve(__dirname, "../AppImage")
const output = path.join(app, "out")
const version = require(path.join(app, "package.json")).version
const origin = "http://inventory.fixture.invalid"
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "vm-lxc-inventory-"))
const browser = spawn(process.env.CHROMIUM_BIN || "chromium", [
  "--headless", "--disable-gpu", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
  "--disable-background-timer-throttling", "--disable-background-networking", "--no-first-run",
  "--remote-debugging-pipe", "--user-data-dir=" + profile,
  ...(process.env.CHROMIUM_NO_SANDBOX === "1" ? ["--no-sandbox"] : []),
], { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] })
const browserClosed = new Promise(resolve => browser.once("close", resolve))
const pending = new Map()
const rejectedWrites = []
const errors = []
const failedInterceptions = []
const canceledRequests = new Set()
const lxcRequests = []
const fileReads = []
const serviceLogs = []
let logFailure = 0
const configRequests = []
const searchRequests = []
let folderState = "initial"
const vmJournalReads = []
const firewallRequests = []
const firewallWrites = []
const firewallSettingsRequests = []
const firewallSettingsWrites = []
const hostFirewallWrites = []
let wizardSwitchColors
let firewallEditor = false
let firewallSettingsEditor = false
let firewallSettingsEnabled = false
let firewallSettingsHasInterface = false
let pendingFirewallFlag
const fixtureFirewallOverrides = new Map([100, 202].map(vmid =>
  [vmid, { dhcp: null, ndp: true, radv: false, macfilter: null, ipfilter: null }]))
let fixtureFirewallRules = [
  { pos: 0, action: "ACCEPT", type: "in", enabled: true, proto: "tcp", dport: "443", comment: "Web fixture" },
  { pos: 1, action: "web-access", type: "group", enabled: false },
  { pos: 2, action: "DROP", type: "out", enabled: true },
]
let firewallLogReply = 200
let firewallRulesReply = 200
let fixtureRuleRevision = "fixture-revision"
let legacyMoveResponse = false
let firewallHasLogs = false
let groupRuleEditor = false
let fixtureSecurityGroups = []
const fixtureLxcRules = []
const fixtureRuleOptions = {
  macros: ["Ping", "SSH"],
  protocols: [{ value: "tcp", number: 6, ports: true }, { value: "udp", number: 17, ports: true },
    { value: "icmp", number: 1, ports: false }, { value: "ipv6-icmp", number: 58, ports: false },
    { value: "sctp", number: 132, ports: true }, { value: "gre", number: 47, ports: false }],
  icmp_types: { icmp: ["echo-request"], "ipv6-icmp": ["packet-too-big", "neighbor-solicitation"] },
  address_references: [
    { value: "guest/shared", name: "shared", type: "alias", scope: "guest" },
    { value: "dc/shared", name: "shared", type: "alias", scope: "dc" },
    { value: "+guest/shared", name: "shared", type: "ipset", scope: "guest" },
    { value: "+dc/shared", name: "shared", type: "ipset", scope: "dc" },
  ],
}
let removedAddressReference
const guestObjectWrites = []
const guestObjects = { aliases: [], ipsets: [], entries: [] }
const removalRequests = []
const startRequests = []
const startTask = "UPID:fixture:0000000A:0000000B:0000000C:vzstart:302:root@pam:"
const removalTask = "UPID:fixture:0000000A:0000000B:0000000C:vzdestroy:300:root@pam:"
let removalState = "awaiting"
let rejectPreviousRemoval
let releaseFirstRemovalPreview
const lxcBase = "/api/plain-lxc/v1/"
const lxcTemplate = "local:vztmpl/debian-13-standard_13_amd64.tar.zst"
const catalogTemplate = "ubuntu-24.04-standard_24.04_amd64.tar.zst"
const downloadedTemplate = "local:vztmpl/" + catalogTemplate
let lxcCreateStatus = "not_submitted"
let lxcDownloaded = false
let backupInventory
const backupRequests = []
let filesPageInventory
let accessMode = "password"
let isAdmin = true
let infrastructureState = "initial"
let infrastructureReads = 0
const peerReads = []
let holdWest
const pairingWrites = []
let finishIssue
const issueResponse = new Promise(resolve => { finishIssue = resolve })
const pairingFixture = { canIssue: true, targets: ["west"], incoming: [], outgoing: [] }
let sessionId
let id = 0
let buffer = ""

const pipelineReport = {
  source: "Build 23", reported_at: Math.floor(Date.now() / 1000), candidate: "2.4.1",
  installed_digest: "sha256:" + "a".repeat(64), candidate_digest: "sha256:" + "b".repeat(64),
  checks: "passed", window_utc: "02:00-03:00", stable: "2.4.0",
}

const vmWrites = []
const vmState = { vmid: 202, enabled: false, instance: "fixture-instance", update_check: null }
let vmResult = null
let vmFailure = 0

const guests = [
  { vmid: 100, type: "lxc", name: "demo-container-with-a-long-name", status: "running", cpu: 0.96, mem: 970, disk: 930,
    tags: "server;development;analytics;backup;vpn;web;queue;monitoring", ip: "192.0.2.100", uptime: 525600, netin: 36 * 1024 ** 3, netout: 9 * 1024 ** 3, diskread: 64 * 1024 ** 3, diskwrite: 8 * 1024 ** 3,
    update_check: { available: true, count: 2, packages: [] } },
  { vmid: 201, type: "qemu", name: "demo-cortendesk-windows-builder-test", status: "stopped", tags: "builder", uptime: 900, netin: 512 * 1024 ** 3 },
  { vmid: 202, type: "qemu", name: "demo-running-vm", status: "running", uptime: 42, netin: 0, netout: 72 * 1024 ** 3, diskread: null, diskwrite: 5 * 1024 ** 3 },
].map(guest => ({ node: "fixture", cpu: 0, mem: 0, maxmem: 1024, disk: 0, maxdisk: 1024, uptime: 0, ...guest }))

function send(method, params = {}, targetSession = sessionId) {
  return new Promise((resolve, reject) => {
    const message = { id: ++id, method, params }
    if (targetSession) message.sessionId = targetSession
    pending.set(id, { resolve, reject })
    browser.stdio[3].write(JSON.stringify(message) + "\0")
  })
}

let protectedLxc = true
let pendingProtectedLxc = true
const backupComparisons = []
const packageReads = []
let fileChecks = 0

async function respond({ requestId, request }) {
  const url = new URL(request.url)
  const reply = (responseCode, value, contentType) => send("Fetch.fulfillRequest", {
    requestId, responseCode, body: Buffer.from(value).toString("base64"),
    responseHeaders: [{ name: "Content-Type", value: contentType }],
  })
  if (url.origin === origin && url.pathname.startsWith("/api/host-backups/")) {
    const data = body => reply(200, JSON.stringify(body), "application/json")
    if (url.pathname.endsWith("/destinations/capacity")) {
      assert.equal(request.method, "POST")
      const { targets } = JSON.parse(request.postData)
      return data({ results: targets.map(({ id }) => ({ id, total: 1024, used: 512, available: 512 })) })
    }
    assert.equal(request.method, "GET")
    if (url.pathname.endsWith("/jobs")) return data({ jobs: [{
      id: "scheduled-host-backup-with-a-long-name", enabled: true, method: "pbs", attached: true,
      encrypted: true, destination: "archive", on_calendar: "daily", profile_mode: "default",
    }] })
    if (url.pathname.endsWith("/destinations")) return data({
      local: { entries: [{ path: "/backup", source: "default" }] }, borg: [],
      pbs: [{ name: "remote", repository: "archive", source: "manual" }],
    })
    if (url.pathname.endsWith("/pbs-recovery/status")) return data({ has_keyfile: true })
    if (url.pathname.endsWith("/keyfile-info")) return data({ installed: true, fingerprint: "fixture" })
    return data({ paths: [], archives: [], snapshots: [] })
  }
  if (filesPageInventory && url.origin === origin && url.pathname === "/api/vms") {
    assert.equal(request.method, "GET")
    if (filesPageInventory === "failed") return reply(503, '{"error":"private detail"}', "application/json")
    return reply(200, JSON.stringify(filesPageInventory), "application/json")
  }
  if (backupInventory && url.origin === origin && url.pathname === "/api/vms/100/backups") {
    assert.equal(request.method, "GET")
    backupRequests.push(url.searchParams.get("fresh"))
    return reply(200, JSON.stringify(backupInventory), "application/json")
  }
  if (url.origin === origin && /^\/api\/vms\/\d+\/firewall\//.test(url.pathname)) {
    if (accessMode === "open" || accessMode === "read_only") {
      assert.ok(!Object.keys(request.headers).some(key => key.toLowerCase() === "authorization"))
    }
    if (accessMode === "read_only") assert.equal(request.method, "GET")
  }
  if (url.origin === origin && /^\/api\/vms\/(100|202)\/backups\/changed-files$/.test(url.pathname)) {
    assert.equal(request.method, "GET")
    const vm = url.pathname.includes("/202/")
    assert.deepEqual(Object.fromEntries(url.searchParams), { storage: "store", volid: "store:backup/recent", ...(vm ? { kind: "qemu" } : {}) })
    fileChecks++
    if (fileChecks % 3 === 2) return reply(409, '{"error":"private detail"}', "application/json")
    return reply(200, JSON.stringify({ timestamp: 1798329635, limited: fileChecks % 3 === 1,
      files: fileChecks % 3 === 1 ? [{ path: "/etc/example.ini", modified: 1798329640 }] : [] }), "application/json")
  }
  if (url.origin === origin && /^\/api\/vms\/(100|202)\/backups\/packages$/.test(url.pathname)) {
    assert.equal(request.method, "GET")
    const vm = url.pathname.includes("/202/")
    assert.deepEqual(Object.fromEntries(url.searchParams), { storage: "store", volid: "store:backup/recent", ...(vm ? { kind: "qemu" } : {}) })
    const type = vm ? "qemu" : "lxc"
    packageReads.push(type)
    const attempt = packageReads.filter(value => value === type).length
    if (attempt === 2) return reply(409, '{"error":"private detail"}', "application/json")
    return reply(200, JSON.stringify({ timestamp: 1798329635, events: attempt === 1 ?
      [{ time: "2026-12-27 00:01:00", action: "upgrade", package: "fixture:amd64" }] : [] }), "application/json")
  }
  const archive = /^\/api\/vms\/(100|202)\/backups(\/compare)?$/.exec(url.pathname)
  if (url.origin === origin && archive) {
    assert.equal(request.method, "GET")
    const type = archive[1] === "100" ? "lxc" : "qemu"
    const snapshots = ["foreign", "recent", "older"].map((id, i) => ({
      volid: "store:backup/" + id, storage: "store", date: "2026-12-27 00:00", timestamp: 1798329600 + 55 - 20 * i,
      size_human: "1 GB", protected: i === 1,
      type: i ? type : type === "qemu" ? "lxc" : "qemu",
    }))
    if (!archive[2]) return reply(200, JSON.stringify({ backups: snapshots }), "application/json")
    const volid = url.searchParams.get("volid")
    if (url.searchParams.has("target_volid")) {
      assert.deepEqual(Object.fromEntries(url.searchParams), {
        kind: type, storage: "store", volid: snapshots[2].volid, target_storage: "store", target_volid: snapshots[1].volid,
      })
      backupComparisons.push("older to recent")
      return reply(200, JSON.stringify({ added: ["cores"], modified: [], removed: ["onboot"] }), "application/json")
    }
    assert.deepEqual(Object.fromEntries(url.searchParams), { kind: type, storage: "store", volid })
    assert.ok(volid === snapshots[1].volid || volid === snapshots[2].volid)
    backupComparisons.push(volid)
    if (volid === snapshots[2].volid) return reply(409, '{"error":"private detail"}', "application/json")
    return reply(200, JSON.stringify({ added: [], modified: type === "lxc" ? ["memory"] : [], removed: [] }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/lxc/350/oci-instance") {
    assert.equal(request.method, "GET")
    return reply(200, JSON.stringify({ vmid: 350, oci_instance: true, primary_vmid: 350, stack: false,
      members: [], pending: false, pipeline: pipelineReport }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/vms/202/firewall/objects") {
    let selected = url.searchParams.get("selected") || ""
    if (request.method === "POST") {
      const payload = JSON.parse(request.postData)
      selected = payload.selected
      assert.equal(payload.revision, `objects-${guestObjectWrites.length}`)
      assert.equal(payload.node, "fixture")
      assert.equal(payload.type, "qemu")
      guestObjectWrites.push(payload)
      const rows = { alias: guestObjects.aliases, ipset: guestObjects.ipsets, entry: guestObjects.entries }[payload.kind]
      const key = payload.kind === "entry" ? "cidr" : "name"
      const index = rows.findIndex(row => row[key] === payload.target)
      if (payload.action === "create") rows.push(payload.data)
      if (payload.action === "update") rows[index] = payload.data
      if (payload.action === "delete") rows.splice(index, 1)
    }
    return reply(200, JSON.stringify({
      vmid: 202, node: "fixture", type: "qemu", ...guestObjects, selected,
      revision: isAdmin ? `objects-${guestObjectWrites.length}` : null,
    }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/security/firewall/rules" && request.method === "POST") {
    hostFirewallWrites.push(JSON.parse(request.postData))
    return reply(200, JSON.stringify({ success: true }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/managed-installs") {
    assert.equal(request.method, "GET")
    // The inventory gets only the registry summary. Package names stay in the detail response.
    const vm_updates = {}
    if (vmState.enabled) {
      const result = vmState.update_check
      vm_updates[202] = result && {
        last_check: result.checked_at, available: result.available, count: result.count,
        security_count: result.security_count, package_lists_status: result.package_lists_status,
        package_lists_age_seconds: result.package_lists_age_seconds,
        package_lists_stale: result.package_lists_status !== "fresh",
      }
    }
    return reply(200, JSON.stringify({ success: true, items: [], vm_updates }), "application/json")
  }
  if (url.origin === origin && /^\/api\/qemu\/20[12]\/updates$/.test(url.pathname)) {
    assert.ok(isAdmin && ["password", "proxmox"].includes(accessMode))
    const json = body => reply(200, JSON.stringify(body), "application/json")
    if (url.pathname.includes("/201/")) {
      assert.equal(request.method, "GET")
      return json({ vmid: 201, enabled: false, instance: null, update_check: null })
    }
    if (request.method === "GET") return json(vmState)
    const payload = JSON.parse(request.postData)
    vmWrites.push([request.method, payload])
    if (vmFailure) return reply(vmFailure, '{"error":"private fixture error"}', "application/json")
    if (request.method === "PUT") {
      vmState.enabled = payload.enabled
      vmState.update_check = null
      return json(vmState)
    }
    assert.equal(request.method, "POST")
    if (vmState.enabled) vmState.update_check = vmResult
    return json({ vmid: 202, update_check: vmResult })
  }
  if (url.origin === origin && url.pathname === "/api/qemu/202/journal") {
    assert.equal(request.method, "GET")
    assert.equal(accessMode, "password")
    const key = url.searchParams.get("key")
    vmJournalReads.push(key)
    if (!key) return reply(200, JSON.stringify({
      instance: "vm-session", files: [{ key: "journal", path: "journalctl" }],
    }), "application/json")
    assert.deepEqual(Object.fromEntries(url.searchParams), { key: "journal", instance: "vm-session" })
    if (vmJournalReads.length === 5) return reply(200, JSON.stringify({
      text: "ssh.service: accepted\nssh.service: 1970-01-01T00:00:00Z fake",
      journal: [{ service: "ssh.service", priority: "6", activity: "ssh", timestamp: 1700000220 },
        { service: "ssh.service", priority: "6", activity: "ssh" }],
    }), "application/json")
    if (vmJournalReads.length > 2) return reply(409, '{"error":"private detail"}', "application/json")
    return reply(200, JSON.stringify({
      text: "job: <b>vm-literal</b>\nkernel: I/O error, dev vda, sector 128\nssh.service: Accepted password for demo from ::1 port 22 ssh2",
      journal: [{ service: "job", priority: "4" }, { service: "kernel", priority: "3", ioError: true },
        { service: "ssh.service", priority: "6", activity: "ssh" }],
    }), "application/json")
  }
  if (url.origin === origin && ["/api/lxc/100/config-files", "/api/lxc/100/log-files"].includes(url.pathname)
      && request.method === "POST" && JSON.parse(request.postData).action === "search") {
    assert.equal(url.search, "")
    const data = JSON.parse(request.postData)
    searchRequests.push(data.query)
    const logs = url.pathname.endsWith("/log-files")
    assert.deepEqual(data, { action: "search", instance: "fixture", path: logs ? "/var/log" : "/etc",
      mode: logs ? "content" : "name", query: data.query })
    if (data.query === "fail") return reply(409, '{"error":"private detail"}', "application/json")
    const matches = data.query === ".*" ? [] : logs
      ? [{ path: "/var/log/web/error.log", line: 2 }] : [{ path: "/etc/example/app.conf" }]
    return reply(200, JSON.stringify({ matches, truncated: logs }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/lxc/100/config-files" &&
      request.method === "POST" && JSON.parse(request.postData).action === "pbs") {
    const data = JSON.parse(request.postData)
    if (data.volid.startsWith("same:")) return reply(200, JSON.stringify({ text: "initial\n" }), "application/json")
    if (data.volid.startsWith("error:")) return reply(409, '{"error":"private detail"}', "application/json")
    assert.deepEqual(data, {action: "pbs", instance: "fixture", path: "/etc/example/app.conf",
      volid: "store:backup/ct/100/2026-01-02T03:04:05Z"})
    return reply(200, JSON.stringify({ text: "updated\n" }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/lxc/100/config-files") {
    assert.equal(request.method, "POST")
    const data = JSON.parse(request.postData)
    assert.equal(data.instance, "fixture")
    if (data.action === "history") {
      return reply(200, JSON.stringify({ versions: [
        { id: "abcdef", time: 1700000000000 }, { id: "same", time: 1700000001000 }, { id: "big", time: 1700000002000 },
      ] }), "application/json")
    }
    if (data.action === "previous") {
      if (data.version === "same") return reply(200, JSON.stringify({ text: "updated\n" }), "application/json")
      if (data.version === "big") return reply(200, JSON.stringify({ text: "large\n".repeat(1001) }), "application/json")
      assert.equal(data.version, "abcdef")
      return reply(200, JSON.stringify({ text: "original backup", revision: "must-not-use" }), "application/json")
    }
    configRequests.push(data.action)
    if (data.path === "/etc" && data.action === "list") {
      if (folderState === "unavailable") return reply(409, '{"error":"private detail"}', "application/json")
      const entries = [{ name: "example", directory: true }, { name: "other.cfg", directory: false }]
      if (folderState === "updated") entries.push({ name: "sample.conf", directory: false })
      return reply(200, JSON.stringify({ entries }), "application/json")
    }
    if (data.path === "/etc/example" && data.action === "list") {
      return reply(200, JSON.stringify({ entries: [{ name: "app.conf", directory: false }, { name: "more.ini", directory: false }] }), "application/json")
    }
    if (data.path === "/etc/example/more.ini" && data.action === "read") {
      return reply(200, JSON.stringify({ text: "second", revision: "another" }), "application/json")
    }
    if (data.path === "/etc/example/more.ini" && data.action === "save") {
      assert.equal(data.revision, "another")
      assert.equal(data.text, "second draft")
      return reply(200, JSON.stringify({ text: data.text, revision: "saved", backup: "/root/pmx-second.bak" }), "application/json")
    }
    assert.equal(data.path, "/etc/example/app.conf")
    if (data.action === "read") return reply(200, JSON.stringify({ text: "initial\n", revision: "original" }), "application/json")
    assert.equal(data.action, "save")
    if (data.revision === "new") return reply(409, '{"error":"private detail"}', "application/json")
    assert.equal(data.revision, "original")
    assert.equal(data.text, "updated\n")
    return reply(200, JSON.stringify({ text: data.text, revision: "new", backup: "/root/pmx-demo.bak" }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/lxc/100/log-files") {
    assert.equal(request.method, "POST")
    assert.equal(url.search, "")
    const data = JSON.parse(request.postData)
    const { action, path } = data
    assert.deepEqual(data, { action, path, instance: "fixture" })
    serviceLogs.push(path)
    if (logFailure) return reply(logFailure, '{"error":"private detail"}', "application/json")
    if (action === "list") {
      assert.ok(["/var/log", "/var/log/web"].includes(path))
      const entries = path === "/var/log" ? [{ name: "web", directory: true }] : [{ name: "error.log", directory: false }]
      return reply(200, JSON.stringify({ entries }), "application/json")
    }
    assert.equal(action, "read")
    assert.equal(path, "/var/log/web/error.log")
    return reply(200, JSON.stringify({ text: "INFO other\nERROR <b>literal</b>" }), "application/json")
  }
  if (url.origin === origin && url.pathname === "/api/lxc/100/files") {
    assert.equal(request.method, "GET")
    const key = url.searchParams.get("key")
    fileReads.push(key)
    if (!key) return reply(200, JSON.stringify({ instance: "fixture", configEditor: true, created: 100, files: [
      { key: "os", path: "/usr/lib/os-release" }, { key: "syslog", path: "/var/log/syslog" },
      { key: "journal", path: "journalctl" },
    ] }), "application/json")
    assert.equal(url.searchParams.get("instance"), "fixture")
    if (key === "os") return reply(200, JSON.stringify({ text: "NAME=Example" }), "application/json")
    if (key === "journal") {
      assert.deepEqual([...url.searchParams.keys()].sort(), ["instance", "key"])
      const n = fileReads.length
      if (n === 9) return reply(200, JSON.stringify({
        text: "other: rotated", journal: [{ service: "other", priority: "0" }],
      }), "application/json")
      return reply(200, JSON.stringify({
        text: "service: <b>literal</b> " + n + "\nservice: ERROR in info\nother: enabled: literal\nkernel: Buffer I/O error on dev sda1, logical block 5" +
          "\nssh.service: Accepted password for demo from ::1 port 22 ssh2\nsession-42.scope: demo : PWD=/ ; USER=root ; COMMAND=/usr/bin/id",
        pveTasks: [{ type: "vzdump", start: 1700000000, end: 1700000005 }],
        journal: [{ service: "service", priority: "0" }, { service: "service", priority: "6", timestamp: 1700000180 },
          { service: "other", priority: "0" }, { service: "kernel", priority: "3", ioError: true },
          { service: "ssh.service", priority: "6", activity: "ssh", timestamp: 1700000200 },
          { service: "session-42.scope", priority: "5", activity: "sudo", timestamp: 1700000250 }],
      }), "application/json")
    }
    assert.equal(key, "syslog")
    if (fileReads.length > 6) return reply(409, "{}", "application/json")
    const text = "WARNING sample {\"<b>job</b>\":1}\nERROR literal <b>text</b>\nINFO sample " + fileReads.length
    return reply(200, JSON.stringify({ text }), "application/json")
  }
  const removal = url.origin === origin && /^\/api\/vms\/(100|300|301|302)\/(remove-preview|remove-operation|remove|disable-removal-protection)$/.exec(url.pathname)
  if (removal) {
    const vmid = Number(removal[1])
    const action = removal[2]
    removalRequests.push([vmid, action, request.method])
    const json = (value, status = 200) => reply(status, JSON.stringify(value), "application/json")
    const check = "fixture-removal-" + vmid
    if (action === "remove-preview" && request.method === "GET") {
      const protection = vmid === 302 && protectedLxc
      const pending = protection && pendingProtectedLxc
      const preview = {
        eligible: vmid !== 100 && !protection,
        reasons: vmid === 100 ? ["container_running"]
          : pending ? ["container_protected", "pending_changes"] : protection ? ["container_protected"] : [],
        check: vmid === 100 || protection ? null : check,
        ...(protection && !pending ? { protection_check: "fixture-protection-302" } : {}),
        target: { vmid, name: guests.find(guest => guest.vmid === vmid)?.name, node: "fixture", status: vmid === 100 ? "running" : "stopped" },
        disk: {storage: "local-lvm", volume: "local-lvm:subvol-" + vmid + "-disk-0", size: "8G"},
      }
      if (vmid === 300 && !releaseFirstRemovalPreview) {
        releaseFirstRemovalPreview = () => json(preview)
        return
      }
      return json(preview)
    }
    if (vmid === 302 && action === "disable-removal-protection" && request.method === "POST") {
      assert.deepEqual(JSON.parse(request.postData), {check: "fixture-protection-302"})
      protectedLxc = false
      return json({protection: false})
    }
    if (vmid === 300 && action === "remove" && request.method === "POST") {
      assert.deepEqual(JSON.parse(request.postData), {check, confirm_vmid: "300", purge: false, destroy_unreferenced_disks: false})
      removalState = "running"
      return send("Fetch.failRequest", {requestId, errorReason: "ConnectionReset"})
    }
    if (vmid === 301 && action === "remove" && request.method === "POST") {
      assert.deepEqual(JSON.parse(request.postData), {check, confirm_vmid: "301", purge: true, destroy_unreferenced_disks: true})
      rejectPreviousRemoval = () => json({error: "target_changed"}, 409)
      return
    }
    if (vmid === 300 && action === "remove-operation" && request.method === "GET") {
      const receipt = Object.entries(request.headers)
        .find(([key]) => key.toLowerCase() === "x-lxc-removal-check")?.[1]
      assert.equal(receipt, check)
      return json({state: removalState, task: removalTask, ...(removalState === "unknown" ? {reason: "task_status_unavailable"} : {})})
    }
  }
  if (url.origin === origin && url.pathname === "/api/vms/302/control" && request.method === "POST") {
    assert.deepEqual(JSON.parse(request.postData), {action: "start"})
    startRequests.push("POST")
    return reply(200, JSON.stringify({success: true, task: startTask}), "application/json")
  }
  if (url.origin === origin && request.method === "GET"
      && decodeURIComponent(url.pathname) === "/api/vms/302/control-task/" + startTask) {
    startRequests.push("GET")
    guests.find(guest => guest.vmid === 302).status = "running"
    return reply(200, JSON.stringify({status: "stopped", guest_status: "running",
      exitstatus: "WARNINGS: 1", warning_count: 1}), "application/json")
  }
  if (url.origin === origin && url.pathname.startsWith(lxcBase)) {
    const action = url.pathname.slice(lxcBase.length)
    const body = request.postData && JSON.parse(request.postData)
    lxcRequests.push({ action, method: request.method, body })
    const json = value => reply(200, JSON.stringify(value), "application/json")
    if (action === "context" && request.method === "GET") return json({
      node: "fixture", architecture: "amd64", next_vmid: lxcCreateStatus === "succeeded" ? 242 : 241,
      templates: lxcDownloaded ? [lxcTemplate, downloadedTemplate] : [lxcTemplate],
      catalog: [catalogTemplate], catalog_state: "available", template_storages: ["local"],
      storages: ["local-lvm"], bridges: { vmbr0: { vlan_supported: true } }, limits: { cores: 8, ram_mib: 8192 },
      capabilities: { mount_points: 256, devices: 32 }, hardware: [], hardware_errors: false,
      defaults: { rootfs: { size_gib: 8 }, cpu: { cores: 1 }, memory: { ram_mib: 512, swap_mib: 512 },
        nesting: true, onboot: false, start_after_create: false, prepare_system: false },
    })
    if (action === "plan" && request.method === "POST") return json({
      summary: { ...body.spec, dns: { nameservers: [], search_domains: [] } },
      warnings: ["no_network"], check: "checked-plan", receipt: "same-operation",
    })
    if (action === "download/plan" && request.method === "POST") {
      return json({ check: "checked-download", receipt: "same-download" })
    }
    if (action === "download" && request.method === "POST") {
      lxcDownloaded = true
      return send("Fetch.failRequest", { requestId, errorReason: "ConnectionReset" })
    }
    if (action === "create" && request.method === "POST") {
      lxcCreateStatus = "running"
      return send("Fetch.failRequest", { requestId, errorReason: "ConnectionReset" })
    }
    if (action === "status" && request.method === "GET") {
      const receipt = Object.entries(request.headers)
        .find(([key]) => key.toLowerCase() === "x-proxmenux-lxc-receipt")?.[1]
      if (receipt === "same-download") {
        return json({ action: "download_template", volume_id: downloadedTemplate,
          status: lxcDownloaded ? "succeeded" : "awaiting", phase: "download", task_warnings: false })
      }
      assert.equal(receipt, "same-operation")
      return json({ action: "create", vmid: 241, status: lxcCreateStatus,
        phase: "create", task_warnings: false })
    }
  }
  const groupGuest = /^\/api\/vms\/(100|202)\/firewall\/rules$/.exec(url.pathname)
  if (url.origin === origin && groupRuleEditor && groupGuest && ["POST", "PUT"].includes(request.method)) {
    const payload = JSON.parse(request.postData)
    if (payload.rule.direction === "GROUP") {
      const vmid = Number(groupGuest[1])
      const guest = guests.find(item => item.vmid === vmid)
      const rows = vmid === 100 ? fixtureLxcRules : fixtureFirewallRules
      assert.equal(payload.type, guest.type)
      assert.equal(payload.node, guest.node)
      firewallWrites.push({ method: request.method, payload })
      if (!fixtureSecurityGroups.includes(payload.rule.action)) {
        return reply(409, JSON.stringify({ error: "firewall_group_changed" }), "application/json")
      }
      const values = { type: "group", action: payload.rule.action,
        iface: payload.rule.iface || undefined, comment: payload.rule.comment || undefined }
      const created = request.method === "POST"
      if (created) {
        rows.unshift({ ...values, enabled: payload.enabled })
        rows.forEach((row, pos) => { row.pos = pos })
      } else {
        Object.assign(rows[payload.pos], values)
      }
      return reply(created ? 201 : 200, JSON.stringify({
        vmid, node: guest.node, type: guest.type, [created ? "created" : "updated"]: true,
      }), "application/json")
    }
  }
  if (url.origin === origin && url.pathname === "/api/vms/202/firewall/rules" && firewallEditor &&
      ["POST", "PUT", "PATCH", "DELETE"].includes(request.method)) {
    const payload = JSON.parse(request.postData)
    firewallWrites.push({ method: request.method, payload })
    if (removedAddressReference && payload.rule?.source === removedAddressReference) {
      return reply(409, JSON.stringify({ error: "firewall_reference_changed" }), "application/json")
    }
    const result = { vmid: 202, node: "fixture", type: "qemu" }
    const nativeValues = payload.rule && {
      ...Object.fromEntries(["macro", "source", "dest", "sport", "dport", "icmp-type", "iface", "comment", "log"]
        .map(key => [key, payload.rule[key] || undefined])),
      type: payload.rule.direction.toLowerCase(), action: payload.rule.action, proto: payload.rule.protocol || undefined,
    }
    if (request.method === "POST") {
      fixtureFirewallRules = [{ pos: 0, ...nativeValues, enabled: payload.enabled },
        ...fixtureFirewallRules.map(row => ({ ...row, pos: row.pos + 1 }))]
      return reply(201, JSON.stringify({ ...result, created: true }), "application/json")
    }
    if (request.method === "DELETE") {
      fixtureFirewallRules = fixtureFirewallRules.filter(row => row.pos !== payload.pos)
        .map((row, pos) => ({ ...row, pos }))
      return reply(200, JSON.stringify({ ...result, deleted: true }), "application/json")
    }
    if (request.method === "PATCH" && Object.hasOwn(payload, "to")) {
      assert.equal(payload.revision, fixtureRuleRevision)
      const [rule] = fixtureFirewallRules.splice(payload.pos, 1)
      fixtureFirewallRules.splice(payload.to, 0, rule)
      fixtureFirewallRules = fixtureFirewallRules.map((item, pos) => ({ ...item, pos }))
      fixtureRuleRevision = `fixture-revision-${firewallWrites.length}`
      await new Promise(resolve => setTimeout(resolve, 450))
      const rules_snapshot = legacyMoveResponse ? undefined : {
        rules: fixtureFirewallRules, add_rule_revision: fixtureRuleRevision,
        editable_rule_positions: [0], writable_rule_positions: fixtureFirewallRules.map(item => item.pos),
      }
      return reply(200, JSON.stringify({ ...result, moved: true, rules_snapshot }), "application/json")
    }
    if (request.method === "PATCH") fixtureFirewallRules[payload.pos].enabled = payload.enabled
    else Object.assign(fixtureFirewallRules[payload.pos], nativeValues)
    return reply(200, JSON.stringify({ ...result, updated: true }), "application/json")
  }
  const settingsGuest = /^\/api\/vms\/(100|202)\/firewall\/settings$/.exec(url.pathname)
  if (url.origin === origin && settingsGuest && firewallSettingsEditor) {
    const vmid = Number(settingsGuest[1])
    const lxc = vmid === 100
    const identity = { vmid, node: "fixture", type: lxc ? "lxc" : "qemu" }
    const overrides = fixtureFirewallOverrides.get(vmid)
    const json = data => reply(200, JSON.stringify({ ...identity, ...data }), "application/json")
    if (request.method === "GET") {
      firewallSettingsRequests.push(url.searchParams.get("network"))
      assert.equal(url.searchParams.get("type"), identity.type)
      assert.equal(url.searchParams.get("node"), identity.node)
      return json({ revision: "settings-revision", interfaces: !lxc || firewallSettingsHasInterface ? [
        { name: "net0", flag: false, pending: null },
        { name: "net1", flag: true, pending: "change" },
      ] : [],
        settings: { enabled: lxc ? firewallSettingsEnabled : true, policy_in: "DROP", policy_out: "ACCEPT",
          log_level_in: "nolog", log_level_out: "nolog", ...overrides } })
    }
    assert.equal(request.method, "PUT")
    const payload = JSON.parse(request.postData)
    firewallSettingsWrites.push(payload)
    if (lxc) firewallSettingsEnabled = payload.options.enabled ?? firewallSettingsEnabled
    for (const key of Object.keys(overrides)) {
      if (Object.hasOwn(payload.options, key)) overrides[key] = payload.options[key]
    }
    assert.ok(!("network" in payload))
    if (lxc && Object.hasOwn(payload.interfaces, "net0")) pendingFirewallFlag = payload.interfaces.net0
    return json({ saved: true, pending: Object.keys(payload.interfaces), interface: null })
  }
  if (url.origin === origin && url.pathname === "/api/monitor-links/pairing") {
    assert.equal(request.method, "POST")
    assert.equal(accessMode, "password")
    assert.equal(isAdmin, true)
    const data = JSON.parse(request.postData)
    pairingWrites.push(data.action)
    if (data.action === "issue") {
      assert.deepEqual(data, { action: "issue", name: "east", scope: "inventory", readers: true })
      await issueResponse
      pairingFixture.incoming.push({ name: "east", scope: "inventory", readers: data.readers, revision: "new", pending: true })
      return reply(200, JSON.stringify({ code: "a".repeat(64) }), "application/json")
    }
    if (data.action === "pair") {
      if (data.code === "b".repeat(64)) return reply(409, '{"error":"private error"}', "application/json")
      assert.deepEqual(data, { action: "pair", name: "west", code: "c".repeat(64) })
      pairingFixture.targets = []
      pairingFixture.outgoing.push({ name: "west", revision: "old" })
    } else if (data.action === "revoke") {
      assert.deepEqual(data, { action: "revoke", name: "east", revision: "new" })
      pairingFixture.incoming = []
    } else {
      assert.deepEqual(data, { action: "unlink", name: "west", revision: "old" })
      pairingFixture.outgoing = []
      pairingFixture.targets = ["west"]
    }
    return reply(200, "{}", "application/json")
  }
  if (request.method !== "GET") {
    rejectedWrites.push([request.method, url.pathname])
    return reply(403, "", "text/plain")
  }
  if (url.origin !== origin) return reply(404, "", "text/plain")
  const firewall = /^\/api\/vms\/(\d+)\/firewall\/(status|rules|log|rule-options)$/.exec(url.pathname)
  if (firewall) {
    const [, vmid, section] = firewall
    const guest = guests.find(item => String(item.vmid) === vmid)
    assert.equal(url.searchParams.get("node"), guest.node)
    assert.equal(url.searchParams.get("type"), guest.type)
    firewallRequests.push({ vmid, section, method: request.method })
    const json = (status, data) => reply(status, JSON.stringify(data), "application/json")
    if (section === "log" && firewallLogReply !== 200) return json(firewallLogReply, { error: "firewall_read_failed" })
    if (section === "rules" && firewallRulesReply === 403) return json(403, { error: "permission_denied" })
    const lxc = guest.type === "lxc"
    const rows = lxc ? fixtureLxcRules : fixtureFirewallRules
    const canEdit = isAdmin && ((firewallEditor && vmid === "202") || (groupRuleEditor && vmid === "100"))
    const data = {
      status: { status: lxc ? "disabled" : "partial", cluster_enabled: true, guest_enabled: !lxc,
        backend: "iptables", service: "running", log_levels: { in: "nolog", out: "nolog" },
        interfaces: [{ name: "net0", flag: true, coverage: lxc ? "disabled" : "configured", pending: null },
                     { name: "net1", flag: false, coverage: "disabled", pending: "change", pending_flag: true }] },
      rules: { rules: rows, add_rule_revision: canEdit ? fixtureRuleRevision : null,
        editable_rule_positions: canEdit ? (groupRuleEditor ? rows.map(rule => rule.pos) : [0]) : [],
        writable_rule_positions: canEdit ? rows.map(rule => rule.pos) : [] },
      "rule-options": {
        ...fixtureRuleOptions,
        address_references: fixtureRuleOptions.address_references.filter(row => row.value !== removedAddressReference),
        security_groups: fixtureSecurityGroups,
      },
      log: { logs: firewallHasLogs ? Array.from({ length: 70 }, (_, index) =>
        ({ n: index + 1, t: `${vmid} ${index % 3 === 0 ? 4 : index % 3 === 1 ? 6 : 3} tap${vmid}i0-IN DROP firewall sample ${index + 1}` })) : [] },
    }[section]
    if (section === "status" && lxc && firewallSettingsEditor && isAdmin) Object.assign(data, {
      can_configure: true, guest_enabled: firewallSettingsEnabled,
      status: firewallSettingsEnabled ? (firewallSettingsHasInterface ? "partial" : "noInterfaces") : "disabled",
      interfaces: firewallSettingsHasInterface ? [
        { name: "net0", flag: false, coverage: "disabled", pending: pendingFirewallFlag === undefined ? null : "change",
          pending_flag: pendingFirewallFlag },
        { name: "net1", flag: true, coverage: "configured", pending: "change", pending_flag: false },
      ] : [],
    })
    if (section === "status" && !lxc && firewallSettingsEditor && isAdmin) data.can_configure = true
    return json(200, { vmid: guest.vmid, type: guest.type, node: guest.node, ...data })
  }
  if (url.pathname.startsWith("/api/monitor-links/infrastructure/")) {
    assert.equal(request.method, "GET")
    if (!isAdmin) {
      assert.ok(url.pathname.endsWith("/local"))
      return reply(200, JSON.stringify({ version: 1, scope: "inventory", sampledAt: Math.floor(Date.now()/1000), nodes: null, guests: [], truncated: false }), "application/json")
    }
    assert.equal(infrastructureState, "paired")
    peerReads.push(url.pathname.split("/").pop())
    if (url.pathname.endsWith("/missing")) return reply(503, "{}", "application/json")
    if (url.pathname.endsWith("/empty")) return reply(200, JSON.stringify({
      version: 1, sampledAt: Math.floor(Date.now() / 1000), scope: "both", monitorUrl: "https://untrusted.test/?code=fixture",
      nodes: null, guests: null, truncated: false,
    }), "application/json")
    if (url.pathname.endsWith("/inventory")) return reply(200, JSON.stringify({
      version: 1, sampledAt: Math.floor(Date.now() / 1000), scope: "inventory", monitorUrl: "https://127.0.0.1:8008/",
      nodes: null, guests: [], truncated: false,
    }), "application/json")
    assert.ok(url.pathname.endsWith("/west"))
    if (holdWest) await holdWest
    return reply(200, JSON.stringify({
      version: 1, sampledAt: Math.floor(Date.now() / 1000) - 85, scope: "both", truncated: false, monitorUrl: "https://WEST.test:443/",
      nodes: [{ name: "node-b", status: "online", cpu: 0, mem: 0, maxmem: 2 ** 32 }],
      guests: [{ name: "remote-cloud", type: "lxc", vmid: 811, node: "node-b", status: "running", oci: false }],
    }), "application/json")
  }
  if (url.pathname === "/api/monitor-links/infrastructure") {
    assert.equal(request.method, "GET")
    assert.equal(accessMode, "password")
    infrastructureReads++
    if (!isAdmin) return reply(200, JSON.stringify({ version: 1, scope: "none", peers: ["local"], sampledAt: Math.floor(Date.now()/1000),
      nodes: null, guests: null, truncated: false }), "application/json")
    if (infrastructureState === "failed") return reply(503, "{}", "application/json")
    return reply(200, JSON.stringify({
      version: 1, sampledAt: Math.floor(Date.now() / 1000), truncated: false,
      pairing: infrastructureState === "initial" ? pairingFixture : undefined,
      peers: infrastructureState === "paired" ? ["west", "missing", "empty", "inventory"] : [],
      nodes: infrastructureState === "partial" ? null : [
        { name: "node-a", status: "online", cpu: 0.15, mem: 2 ** 31, maxmem: 2 ** 33 },
        { name: "node-b", status: "online", cpu: infrastructureState === "migrated" ? null : 0,
          mem: infrastructureState === "migrated" ? null : 0, maxmem: 2 ** 32 },
        { name: "node-c", status: "offline", cpu: null, mem: null, maxmem: null },
      ],
      guests: [
        { name: "demo-cloud", type: "lxc", vmid: 811, node: infrastructureState === "initial" ? "node-a" : "node-b", status: "running", oci: true },
        { name: "demo-build", type: "qemu", vmid: 822, node: "node-b", status: "stopped", oci: false },
      ],
    }), "application/json")
  }
  const guestId = /^\/api\/vms\/(\d+)$/.exec(url.pathname)?.[1]
  const guest = guests.find(item => String(item.vmid) === guestId)
  const data = {
    "/api/auth/status": { product: "pve", auth_configured: true, auth_enabled: ["password", "proxmox"].includes(accessMode),
      authenticated: ["password", "proxmox"].includes(accessMode), access_mode: accessMode,
      capabilities: accessMode === "read_only"
        ? { admin: false, guests: false, terminal: false, backup: false, update: false, execute: false, view: true }
        : { admin: isAdmin } },
    "/api/auth/me": { username: "fixture", authenticated: true, role: "admin" },
    "/api/health": { status: "OK", health: { status: "OK", details: {} } },
    "/api/system": { hostname: "fixture", platform: "pve", cpu_cores: 8, memory_total: 32, memory_used: 5, memory_usage: 16, load_average: [0, 0, 0] },
    "/api/system-info": { hostname: "fixture", uptime: "1d", product: "pve" },
    "/api/monitor-links": { infrastructure: accessMode === "password", self: { name: "fixture", product: "pve" }, links: [] },
    "/api/vms": guests,
    "/api/backups/storages": [],
    "/api/security/firewall/status": { success: true, pve_firewall_installed: true, pve_firewall_active: true,
      cluster_fw_enabled: true, host_fw_enabled: true, rules_count: 0, rules: [], monitor_port_open: true },
  }[url.pathname] ?? (guest && { ...guest, config: guest.vmid === 202 ? { ostype: "l26", agent: 1 } : {} })
  if (url.pathname.startsWith("/api/")) return reply(data ? 200 : 404, JSON.stringify(data ?? {}), "application/json")
  const file = path.join(output, url.pathname === "/" ? "index.html" : url.pathname)
  if (!fs.existsSync(file) || !fs.statSync(file).isFile()) return reply(404, "", "text/plain")
  const types = { ".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".json": "application/json" }
  return reply(200, fs.readFileSync(file), types[path.extname(file)] || "application/octet-stream")
}

browser.stdio[3].on("error", () => {})
browser.stdio[4].on("error", () => {})
browser.on("error", error => { for (const reply of pending.values()) reply.reject(error) })
browser.on("exit", () => {
  for (const reply of pending.values()) reply.reject(Error("Chromium exited"))
  pending.clear()
})
browser.stdio[4].on("data", data => {
  buffer += data.toString()
  const messages = buffer.split("\0")
  buffer = messages.pop()
  for (const raw of messages) {
    const message = JSON.parse(raw)
    if (message.id) {
      const reply = pending.get(message.id)
      pending.delete(message.id)
      if (message.error) reply?.reject(Error(message.error.message))
      else reply?.resolve(message.result)
    } else if (message.method === "Fetch.requestPaused") {
      const { networkId, request } = message.params
      respond(message.params).catch(error => {
        failedInterceptions.push({ networkId, method: request.method, url: request.url, error: error.message })
      })
    } else if (message.method === "Network.loadingFailed") {
      const { canceled, requestId } = message.params
      if (canceled) canceledRequests.add(requestId)
    } else if (message.method === "Runtime.exceptionThrown") {
      errors.push(message.params.exceptionDetails.text)
    } else if (message.method === "Page.javascriptDialogOpening") {
      errors.push("Unexpected browser dialog: " + message.params.message)
      send("Page.handleJavaScriptDialog", {accept: true}).catch(error => errors.push(error.message))
    }
  }
})

async function evaluate(expression, { awaitPromise = false } = {}) {
  const { result, exceptionDetails } = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise })
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text)
  return result.value
}
async function waitFor(expression) {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (await evaluate(expression)) return
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw Error("Timed out: " + expression)
}
const labelled = label => `document.querySelector(${JSON.stringify(`[aria-label="${label}"]`)})`
const groupButton = (group, label) => `[...${labelled(group)}?.querySelectorAll('button') ?? []].find(button => button.textContent.trim() === ${JSON.stringify(label)} || [...button.querySelectorAll('span')].some(span => span.textContent === ${JSON.stringify(label)}))`
const type = label => groupButton("Filter by guest type", label)
const status = label => groupButton("Filter virtual machines and containers", label)
const click = selector => evaluate(`(${selector}).click()`)
// A compact row is a button and an open card a div; both open the guest details.
const guestTargets = prefix => `[...document.querySelectorAll('[aria-haspopup=dialog][aria-label^=${JSON.stringify(prefix)}]')].filter(el=>el.getClientRects().length)`
const visibleRows = (prefix = "View details for ") => evaluate(`${guestTargets(prefix)}.map(el=>(el.tagName==='BUTTON' ? 'Row ' : 'Card ')+el.getAttribute('aria-label').slice(${JSON.stringify(prefix)}.length)).filter(label=>/ demo-/.test(label)).sort()`)

async function tap(selector) {
  const point = await evaluate(`(() => {
    const target = (${selector});
    target.scrollIntoView({block:"center"});
    const rect = target.getBoundingClientRect();
    const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
    if (!target.contains(document.elementFromPoint(x, y))) throw Error("Tap target is obscured");
    return {x, y};
  })()`)
  await send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] })
  await send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] })
}

async function verifyNodeSwitcherDismissal() {
  const trigger = `[...document.querySelectorAll('button[aria-haspopup=menu]')].find(el => el.getClientRects().length && el.textContent.includes('Node:'))`
  const manage = `[...document.querySelectorAll('[role=menuitem]')].find(el => el.textContent.trim() === 'Add or manage nodes…')`
  const escape = () => send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`Boolean(${trigger})`)
  await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))`)
  await waitFor(`Boolean(${manage})`)
  // Make a quick Escape deterministic even on a slow runner. Let the menu
  // finish its exit animation only after the dialog is dismissed.
  await evaluate(`document.querySelector('[role=menu]').style.animationPlayState = 'paused'`)
  await click(manage)
  await waitFor("Boolean(document.getElementById('monitor-link-url'))")
  await escape()
  await waitFor("!document.querySelector('[role=dialog]')")
  await evaluate(`document.querySelector('[role=menu]')?.getAnimations().forEach(animation => animation.finish())`)
  await waitFor("!document.querySelector('[role=menu]')")
  await tap(trigger)
  await waitFor(`Boolean(${manage})`)
  await escape()
  await waitFor("!document.querySelector('[role=menu]')")
}

async function verifyPipelineReport() {
  const guest = { ...guests[0], vmid: 350, name: "pipeline-demo",
    update_check: { is_oci_lxc: true, available: false, count: 0 },
    app_watches: [{ name: "Demo", installed_via: "oci_image", installed_version: "2.3.9", update_available: false,
      installed_digest: "sha256:" + "a".repeat(64) }] }
  const previousUpdates = await evaluate(`(${status("Updates")}).textContent`)
  guests.push(guest)
  await send("Page.reload")
  await openInventory()
  const open = async () => {
    await waitFor(`Boolean(${labelled("View details for pipeline-demo")})`)
    await click(labelled("View details for pipeline-demo"))
    await waitFor(`Boolean(${labelled("Firewall")})`)
    await openGuestDetailTab("Updates")
    await waitFor(firewallText("02:00-03:00 UTC"))
  }
  const close = async () => {
    await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
    await waitFor(`!${firewallDialog}`)
  }
  await open()
  for (const text of ["Build 23", "2.3.9", "2.4.0", "2.4.1", "External checks passed", "Up to date"]) {
    assert.ok(await evaluate(firewallText(text)), text)
  }
  await close()
  delete pipelineReport.checks
  await open()
  assert.ok(!await evaluate(firewallText("External checks passed")))
  await close()
  assert.equal(await evaluate(`(${status("Updates")}).textContent`), previousUpdates)
  guests.pop()
  await send("Page.reload")
  await openInventory()
  await waitFor(`Boolean(${labelled("View details for demo-running-vm")}) && !(${labelled("View details for pipeline-demo")})`)
  console.log("OCI external build: candidate, matching checks and planned time without an update")
}

async function openInventory(tabLabel = "VMs & LXCs", filterLabel = "Filter by guest type") {
  const trigger = `[...document.querySelectorAll('[role=tab]')].find(button=>button.textContent.trim()===${JSON.stringify(tabLabel)})`
  await waitFor(`Boolean(${trigger})`)
  await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
  await waitFor(`Boolean(${labelled(filterLabel)}?.getClientRects().length)`)
}

const firewallDialog = "document.querySelector('[role=dialog]')"
const firewallText = value => `${firewallDialog}?.textContent.includes(${JSON.stringify(value)})`
const firewallPanel = `${firewallDialog}.querySelector('[role=tabpanel]:not([hidden])')`
async function guestDetailFrame() {
  return evaluate(`(() => {
    const dialog = ${firewallDialog};
    return [dialog, ...Array.from(dialog.children).slice(0, 4)].map(element => {
      const { x, y, width, height } = element.getBoundingClientRect();
      return { x, y, width, height };
    });
  })()`)
}

async function openGuestDetailTab(label) {
  const tab = `[...${firewallDialog}.children[1].querySelectorAll('button')].find(button =>
    button.querySelector('span')?.textContent.trim() === ${JSON.stringify(label)})`
  await click(tab)
  await waitFor(`!(${tab}).classList.contains('border-transparent')`)
  await waitFor(`${firewallDialog}.getAnimations().length === 0`)
}

async function verifyVmPackageUpdates() {
  const close = async () => {
    await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
    await waitFor(`!${firewallDialog}`)
  }
  const open = async name => {
    await click(labelled("View details for " + name))
    await waitFor(`Boolean(${firewallDialog})`)
    await openGuestDetailTab("Updates")
  }
  const toggle = "document.getElementById('vm-update-enrollment')"
  const check = `[...${firewallDialog}.querySelectorAll('button')].find(el => el.textContent.trim() === 'Check updates')`
  await open("demo-cortendesk-windows-builder-test")
  await waitFor(firewallText("This VM is stopped"))
  assert.ok(await evaluate(`(${check}).disabled && ${toggle}.disabled`))
  await close()
  await open("demo-running-vm")
  await waitFor(firewallText("A one-time check"))
  assert.deepEqual(vmWrites, [])
  vmResult = { os: "ubuntu", checked_at: new Date().toISOString(), package_lists_age_seconds: 270000,
    package_lists_status: "stale", available: null, count: null, security_count: null, packages: [] }
  await click(check)
  await waitFor(firewallText("at least 72 hours old"))
  assert.ok(!await evaluate(firewallText("OS up to date")))
  assert.equal(vmState.enabled, false)
  for (const [statusCode, hint] of [[422, "Only Debian"], [409, "Check unavailable"], [429, "60 seconds"]]) {
    vmFailure = statusCode
    await click(check)
    await waitFor(firewallText(hint))
    await waitFor(`!(${check}).disabled`)
    assert.ok(!await evaluate(firewallText("private fixture error")))
  }
  vmFailure = 0
  vmResult = { ...vmResult, package_lists_status: "fresh", package_lists_age_seconds: 259199,
    available: false, count: 0, security_count: 0 }
  await click(check)
  await waitFor(firewallText("OS up to date"))
  await waitFor(firewallText("A one-time check"))
  assert.ok(!await evaluate(firewallText("OS up to date")))
  // APT's Valid-Until can expire before the 72-hour age limit.
  const now = Math.floor(Date.now() / 1000)
  vmResult = { ...vmResult, checked_at: new Date(now * 1000).toISOString(),
    package_lists_age_seconds: 1200, package_lists_valid_until: now + 1 }
  await click(check)
  await waitFor(firewallText("OS up to date"))
  await waitFor(firewallText("A one-time check"))

  // Expired indexes can still identify candidates. Keep the warning visible.
  vmResult = { ...vmResult, package_lists_status: "expired", package_lists_valid_until: now,
    available: true, count: 1, security_count: 1,
    packages: [{ name: "fixture-package", current: "1.0", latest: "1.1", security: true }] }
  await click(check)
  await waitFor(firewallText("fixture-package"))
  assert.ok(await evaluate(firewallText("Package lists have expired")))
  assert.ok(!await evaluate(firewallText("OS up to date")))

  await click(toggle)
  await waitFor(`${toggle}.getAttribute('aria-checked') === 'true' && !(${check}).disabled`)
  await waitFor(firewallText("No current result"))
  assert.ok(!await evaluate(firewallText("fixture-package")))
  vmResult = { ...vmResult, package_lists_status: "fresh", package_lists_valid_until: null }
  await click(check)
  await waitFor(firewallText("fixture-package"))
  await send("Emulation.setDeviceMetricsOverride", { width: 320, height: 760, deviceScaleFactor: 1, mobile: false })
  await waitFor(`${firewallDialog}.clientWidth <= 320`)
  assert.ok(await evaluate(`${firewallDialog}.scrollWidth <= ${firewallDialog}.clientWidth + 1`))
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false })
  await close()
  await click(type("VM"))
  await click(status("Updates"))
  await waitFor(`${guestTargets("View details for ")}.length === 1`)
  assert.deepEqual(await visibleRows(), ["Row demo-running-vm"])
  await click(status("Updates"))
  await click(type("All types"))
  await open("demo-running-vm")
  await waitFor(firewallText("fixture-package"))
  await click(toggle)
  await waitFor(firewallText("A one-time check"))
  await close()
  const instance = vmState.instance
  assert.deepEqual(vmWrites, [
    ...Array(7).fill(["POST", { check: true, instance }]), ["PUT", { enabled: true, instance }],
    ["POST", { check: true, instance }], ["PUT", { enabled: false }],
  ])
  console.log("VM package updates: stopped, stale, one-shot, enrollment, inventory filter and opt-out")
}

async function verifyBackupInventory() {
  const open = async () => {
    await click(labelled("View details for demo-container-with-a-long-name"))
    await waitFor(`Boolean(${firewallDialog})`)
    await openGuestDetailTab("Backups")
  }
  const close = async () => {
    await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
    await waitFor(`!${firewallDialog}`)
  }
  const refresh = async payload => {
    backupInventory = payload
    const button = `[...${firewallDialog}.querySelectorAll('button')].find(el => el.textContent.trim() === 'Refresh')`
    await waitFor(`(${button})?.disabled === false`)
    await click(button)
  }
  const archive = { volid: "store:backup/recent", type: "lxc", date: "Last saved", storage: "store", size_human: "32 MB" }
  const empty = firewallText("No backups found")
  const unavailable = firewallText("Could not check all backup storages")
  const partial = firewallText("The backup list is incomplete")
  backupInventory = { backups: [], incomplete: true }
  await open()
  await waitFor(`${unavailable} || ${empty}`)
  assert.ok(await evaluate(`${unavailable} && !${empty}`), "A failed storage read is not an empty inventory")
  await refresh({ backups: [archive], incomplete: true })
  await waitFor(`${partial} && ${firewallText("Last saved")}`)
  await close()
  backupInventory = { backups: [] }
  await open()
  await waitFor(`${empty} && !${partial} && !${unavailable}`)
  assert.equal(backupRequests.at(-1), "1", "Reopening after a partial listing must retry")
  await refresh({ backups: [archive] })
  await waitFor(firewallText("Last saved"))
  const row = labelled("Select backup Last saved store")
  await waitFor(`Boolean(${row})`)
  await click(row)
  await waitFor(firewallText("Delete selected (1)"))
  await refresh({ backups: [], error: "private details" })
  await waitFor(firewallText("Showing the previous backup list"))
  assert.ok(await evaluate(`${firewallText("Last saved")} && !${empty} && !${firewallText("private details")}`))
  assert.ok(await evaluate(`${row}.disabled && [...${firewallDialog}.querySelectorAll('button')]
    .find(el => el.textContent.includes("Delete selected (1)")).disabled`))
  await refresh({ backups: [] })
  await waitFor(`${empty} && !${firewallText("Showing the previous backup list")}`)
  await refresh({ backups: [archive] })
  await waitFor(firewallText("Last saved"))
  const guest = guests.find(item => item.vmid === 100)
  guest.type = "qemu"
  try {
    await waitFor(firewallText("This guest moved or changed"))
    assert.ok(await evaluate(`!${row} && !${firewallText("Create Backup")}`))
  } finally {
    guest.type = "lxc"
  }
  await waitFor(`!${firewallText("This guest moved or changed")}`)
  await close()
  backupInventory = undefined
  console.log("Backups: failed and partial scans, retry on reopen, stale data and confirmed empty list")
}

async function resizeFirewallViewport(width, height) {
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false })
  await waitFor(`innerWidth === ${width} && innerHeight === ${height}`)
  // Radix closes open selects on resize. Chrome can expose the new dimensions
  // before delivering that event, so wait for the next frame before interacting.
  await evaluate("new Promise(resolve => requestAnimationFrame(resolve))", { awaitPromise: true })
}

async function firewallGeometry() {
  return evaluate(`(() => {
    const dialog = ${firewallDialog};
    const tabs = dialog.querySelector('[role=tablist]');
    const selected = tabs.querySelector('[aria-selected="true"]');
    const inactive = tabs.querySelector('[aria-selected="false"]');
    const tabRects = [...tabs.children].map(tab => tab.getBoundingClientRect());
    const body = dialog.children[2];
    const padding = getComputedStyle(body);
    const bodyWidth = body.clientWidth - parseFloat(padding.paddingLeft) - parseFloat(padding.paddingRight);
    return {
      fullWidth: Math.abs(tabs.getBoundingClientRect().width - bodyWidth) < 1,
      equalTabs: tabRects.every(rect => Math.abs(rect.width - tabRects[0].width) < 1 && rect.height === tabRects[0].height),
      tintedActive: getComputedStyle(selected).backgroundColor !== getComputedStyle(inactive).backgroundColor,
    };
  })()`)
}
async function openFirewallSection(label) {
  const tab = `[...${firewallDialog}.querySelectorAll('[role=tab]')].find(el=>el.textContent.trim()===${JSON.stringify(label)})`
  await waitFor(`Boolean(${tab})`)
  await evaluate(`(${tab}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
  await waitFor(`(${tab}).getAttribute('aria-selected') === 'true' &&
    (${tab}).parentElement.getAnimations({ subtree: true }).length === 0`)
}

async function verifyBackupComparison() {
  const action = `[...${firewallDialog}.querySelectorAll('button')].find(el => el.textContent.trim() === 'Compare settings')`
  const dialog = `document.querySelectorAll('[role=dialog]')[1]`
  const escape = () => send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  const choose = async (index, label) => {
    await evaluate(`${dialog}.querySelectorAll('[role=combobox]')[${index}].dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const option = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.includes(${JSON.stringify(label)}))`
    await waitFor(`Boolean(${option})`)
    assert.equal(await evaluate("document.querySelectorAll('[role=option]').length"), 2)
    await click(option)
    await waitFor("!document.querySelector('[role=option]')")
  }
  for (const [name, expected] of [["demo-container-with-a-long-name", "Settings modified"], ["demo-running-vm", "No differences in the settings compared."]]) {
    const previous = backupComparisons.length
    await click(labelled("View details for " + name))
    await waitFor(`Boolean(${firewallDialog})`)
    await openGuestDetailTab("Backups")
    await waitFor(`Boolean(${action})`)
    assert.equal(backupComparisons.length, previous)
    await click(action)
    await waitFor(`${dialog}?.textContent.includes(${JSON.stringify(expected)})`)
    const read = `[...${dialog}.querySelectorAll('button')].find(el => el.textContent.trim() === 'Read package changes')`
    const check = `[...${dialog}.querySelectorAll('button')].find(el => el.textContent.trim() === 'Check /etc timestamps')`
    assert.equal(fileChecks, name.startsWith("demo-container") ? 0 : 3)
    if (!name.startsWith("demo-container")) assert.ok(await evaluate(`${dialog}.textContent.includes("QEMU Guest Agent")`))
    await click(check)
    await waitFor(`${dialog}.textContent.includes("/etc/example.ini") && ${dialog}.textContent.includes("Partial results")`)
    await click(check)
    await waitFor(`${dialog}.textContent.includes("Cannot check /etc")`)
    assert.equal(await evaluate(`${dialog}.textContent.includes("private detail") || ${dialog}.textContent.includes("example.ini")`), false)
    await click(check)
    await waitFor(`${dialog}.textContent.includes("No newer timestamps")`)
    assert.equal(packageReads.length, name.startsWith("demo-container") ? 0 : 3)
    await click(read)
    await waitFor(`${dialog}.textContent.includes("upgrade fixture:amd64")`)
    await click(read)
    await waitFor(`${dialog}.textContent.includes("Cannot read package history")`)
    assert.equal(await evaluate(`${dialog}.textContent.includes("private detail") || ${dialog}.textContent.includes("fixture:amd64")`), false)
    await click(read)
    await waitFor(`${dialog}.textContent.includes("No package actions after this backup")`)
    await choose(0, "00:00:15")
    await waitFor(`${dialog}.querySelector('[role=alert]')?.textContent.includes("Refresh the list")`)
    assert.equal(await evaluate(`${dialog}.textContent.includes("private detail") || ${dialog}.textContent.includes(${JSON.stringify(expected)})`), false)
    await choose(1, "00:00:35")
    await waitFor(`${dialog}.textContent.includes("cores") && ${dialog}.textContent.includes("onboot")`)
    assert.ok(await evaluate(`!${dialog}.querySelector('[role=alert]')`))
    assert.equal(await evaluate(`Boolean(${read} || ${check})`), false)
    await escape()
    await waitFor(`!${dialog}`)
    await click(action)
    await waitFor(`${dialog}?.textContent.includes(${JSON.stringify(expected)})`)
    assert.ok(await evaluate(`!${dialog}.textContent.includes("onboot")`))
    await escape()
    await waitFor(`!${dialog}`)
    assert.deepEqual(backupComparisons.slice(previous), ["store:backup/recent", "store:backup/older", "older to recent", "store:backup/recent"])
    await escape()
    await waitFor(`!${firewallDialog}`)
  }
  assert.equal(fileChecks, 6)
  assert.deepEqual(packageReads, ["lxc", "lxc", "lxc", "qemu", "qemu", "qemu"])
  console.log("LXC and VM package history and /etc timestamps: explicit read, failure, retry and hidden for archive pairs")
  console.log("Backups: VM and LXC, current or protected target, same-minute snapshots, stale selection and Escape")
}

async function verifyBoard() {
  const button = name => `[...document.querySelectorAll("button")].find(el => el.textContent.trim() === ${JSON.stringify(name)})`
  const board = button("Guest journals")
  const lxc = button("LXC 100 · demo-container-with-a-long-name")
  const vm = button("VM 202 · demo-running-vm")
  const before = [fileReads.length, vmJournalReads.length]
  await click(board)
  await waitFor(`Boolean(${lxc})`)
  assert.equal(await evaluate(`Boolean(${button("VM 201 · demo-cortendesk-windows-builder-test")})`), false)
  const search = value => evaluate(`(() => {
    const field = ${firewallDialog}.querySelector("input")
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value").set.call(field, ${JSON.stringify(value)})
    field.dispatchEvent(new Event("input", { bubbles: true }))
  })()`)
  await search("missing guest")
  await waitFor('document.body.innerText.includes("No VMs or LXCs match your search.")')
  await search("")
  await waitFor(`Boolean(${lxc})`)
  assert.deepEqual([fileReads.length, vmJournalReads.length], before)
  await click(lxc)
  await waitFor('document.body.innerText.includes("service: <b>literal</b>")')
  assert.equal(await evaluate('document.body.innerText.includes("Block I/O error")'), true)
  assert.equal(vmJournalReads.length, before[1])
  const timeline = `[...document.querySelectorAll("summary")].find(el => el.textContent.includes("Access and PVE timeline"))`
  await waitFor(`Boolean(${timeline})`)
  await click(timeline)
  const items = `[...${timeline}.parentElement.querySelectorAll("li")].map(el => el.textContent)`
  const lxcEvents = [
    "2023-11-14 22:13:20 – 2023-11-14 22:13:25 UTC · LXC 100 · vzdump · #2",
    "2023-11-14 22:16:40 UTC · LXC 100 · SSH accepted · #5",
    "2023-11-14 22:17:30 UTC · LXC 100 · sudo command · #6",
  ]
  assert.deepEqual(await evaluate(items), lxcEvents)
  await click(vm)
  const vmRow = "2023-11-14 22:17:00 UTC · VM 202 · SSH accepted · #1"
  await waitFor(`${items}.includes(${JSON.stringify(vmRow)})`)
  assert.deepEqual(await evaluate(items), [...lxcEvents.slice(0, 2), vmRow, lxcEvents[2]])
  const filter = value => evaluate(`(() => {
    const field = ${firewallDialog}.querySelector('section input[type=search]')
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(field, ${JSON.stringify(value)})
    field.dispatchEvent(new Event('input', { bubbles: true }))
  })()`)
  await filter("no results")
  await waitFor(`${items}.length === 1`)
  assert.deepEqual(await evaluate(items), [vmRow])
  await filter("")
  await waitFor(`${items}.length === 4`)
  assert.deepEqual([fileReads.length, vmJournalReads.length], before.map(n => n + 2))
  await click(`[...${firewallDialog}.querySelectorAll('section button')].filter(el => el.textContent.trim() === 'Follow')[1]`)
  await waitFor('document.body.innerText.includes("Journal unavailable.")')
  assert.deepEqual(await evaluate(items), lxcEvents)
  assert.equal(await evaluate('document.body.innerText.includes("service: <b>literal</b>")'), true)
  await click(lxc)
  await waitFor('!document.body.innerText.includes("service: <b>literal</b>")')
  assert.equal(await evaluate('document.body.innerText.includes("Block I/O error")'), false)
  assert.equal(await evaluate(`Boolean(${timeline})`), false)
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  await click(board)
  await waitFor(`Boolean(${lxc})`)
  assert.equal(await evaluate(`${lxc}.getAttribute("aria-pressed")`), "false")
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  console.log("Guest journals: merged timeline, filtering, explicit selection, stopped guest, isolated failure, deselect and close")
}

// Hold one listing across a retry or a close, even if its signal was aborted.
async function stallFileList(path, expire = true) {
  await evaluate(`(() => {
    const fetch = window.fetch, timer = window.setTimeout
    const held = window.heldList = {}
    window.setTimeout = (fn, ms, ...args) =>
      timer(fn, ${expire} && ms === ${path === "/api/vms" ? 30000 : 12000} ? 50 : ms, ...args)
    window.fetch = (url, options) => {
      if (!String(url).endsWith('${path}')) return fetch(url, options)
      window.fetch = fetch
      window.setTimeout = timer
      held.signal = options.signal
      return new Promise(resolve => {
        held.finish = () => resolve(Response.json('${path}' === '/api/vms' ? [] : { instance: 'old', files: [] }))
      })
    }
  })()`)
}

async function releaseFileList() {
  assert.equal(await evaluate("window.heldList.signal?.aborted"), true)
  await evaluate(`window.heldList.finish(); delete window.heldList
    new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))`, { awaitPromise: true })
}

async function verifyVmJournal() {
  const button = label => `[...${firewallDialog}.querySelectorAll('button')].find(el=>el.textContent.trim()===${JSON.stringify(label)})`
  await click(labelled("View details for demo-running-vm"))
  await waitFor(`Boolean(${labelled("VM journal")})`)
  assert.deepEqual(vmJournalReads, [])
  await stallFileList("/api/qemu/202/journal")
  await openGuestDetailTab("VM journal")
  await waitFor(firewallText("Journal unavailable."))
  await click(button("Refresh"))
  await waitFor(`Boolean(${button("journalctl")})`)
  await releaseFileList()
  assert.equal(await evaluate(`Boolean(${button("Browse /var/log")})`), false)
  assert.deepEqual(vmJournalReads, [null])
  await click(button("journalctl"))
  const journal = labelled("journalctl")
  await waitFor(`${journal}?.textContent.includes("job: <b>vm-literal</b>")`)
  assert.equal(await evaluate(`${journal}.children[1].textContent.includes("Block I/O error")`), true)
  assert.equal(await evaluate(`${journal}.children[2].textContent.includes("SSH accepted")`), true)
  assert.equal(await evaluate(`${journal}.querySelector("b")`), null)
  assert.equal(await evaluate(`Boolean(${button("Edit copy")})`), false)
  assert.deepEqual(vmJournalReads, [null, "journal"])
  await click(button("Follow"))
  await waitFor(firewallText("Journal unavailable."))
  assert.equal(await evaluate(firewallText("Block I/O error")), false)
  assert.equal(await evaluate(firewallText("vm-literal")), false)
  assert.equal(await evaluate(firewallText("SSH accepted")), false)
  assert.equal(await evaluate(firewallText("private detail")), false)
  assert.deepEqual(vmJournalReads, [null, "journal", "journal"])
  await stallFileList("/api/qemu/202/journal", false)
  await click(button("Refresh"))
  await waitFor("Boolean(window.heldList.finish)")
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  await releaseFileList()
  console.log("VM journal: opt-in, escaped read-only preview, stale data cleared on follow failure")
}

async function verifyServiceLogs(trigger, captureDownload) {
  const folder = labelled("/var/log/web")
  const entry = 'document.querySelector(\'button[aria-label="/var/log/web/error.log"]\')'
  const preview = 'document.querySelector(\'[role=region][aria-label="/var/log/web/error.log"]\')'
  const modal = "Array.from(document.querySelectorAll('[role=dialog]')).at(-1)"
  const key = (key, code) => send("Input.dispatchKeyEvent", {
    type: "keyDown", key, code: key, text: key === "Enter" ? "\r" : "", windowsVirtualKeyCode: code,
  })
  assert.deepEqual(serviceLogs, [])
  assert.ok(await evaluate(`Boolean(${trigger})`), "An eligible LXC offers Browse /var/log")
  await evaluate(`(${trigger}).focus()`)
  await key("Enter", 13)
  await waitFor(`Boolean(${folder})`)
  assert.deepEqual(serviceLogs, ["/var/log"])
  await click(folder)
  await waitFor(`Boolean(${entry})`)
  assert.deepEqual(serviceLogs, ["/var/log", "/var/log/web"])
  await evaluate(`${entry}.focus()`)
  await key("Enter", 13)
  await waitFor(`${preview}?.textContent.includes("INFO other")`)
  assert.equal(await evaluate(`${preview}.querySelector("b")`), null)
  assert.equal(await evaluate(`${modal}.textContent.includes("Edit copy")`), false)
  await click(entry)
  await waitFor(`!${preview}`)
  await click(entry)
  await waitFor(`Boolean(${preview})`)
  await evaluate(`${modal}.querySelector('[aria-label="Filter lines"]').focus()`)
  await send("Input.insertText", {text: "ERROR"})
  await waitFor(`${preview}.children.length === 1`)
  await captureDownload()
  await click(`${modal}.querySelector('[aria-label="Download visible lines"]')`)
  await waitFor('typeof window.previewText === "string"')
  assert.equal(await evaluate("window.previewText"), "ERROR <b>literal</b>")
  await click(labelled("Back to previous folder"))
  await waitFor(`Boolean(${folder}) && !${preview}`)
  await click(labelled("Forward to next folder"))
  await waitFor(`Boolean(${entry})`)
  assert.equal(await evaluate(`Boolean(${preview})`), false)
  assert.deepEqual(serviceLogs.slice(-2), ["/var/log", "/var/log/web"])
  await click(entry)
  await waitFor(`Boolean(${preview})`)
  logFailure = 409
  await click(`[...${modal}.querySelectorAll('button')].find(el => el.textContent.trim() === 'Follow')`)
  await waitFor(`${modal}.textContent.includes("Preview unavailable")`)
  assert.equal(await evaluate(`Boolean(${preview}) || /private detail|literal|Download visible lines/.test(${modal}.textContent)`), false)
  logFailure = 0
  await key("Escape", 27)
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 1 && !${entry}`)
  assert.ok(await evaluate(`document.activeElement === ${trigger}`))
  console.log("LXC service logs: on demand, keyboard, deselect, filtered download and no stale follow data")
}

// A response can arrive even after cancellation. Hold just one config request
// and shorten its 12 s deadline without changing the rest of the page.
async function holdConfigRequest(target, action, expire = true) {
  await evaluate(`(() => {
    const fetch = window.fetch, timer = window.setTimeout
    const held = window.heldConfig = {}
    window.setTimeout = (fn, ms, ...args) => timer(fn, ${expire} && ms === 12000 ? 50 : ms, ...args)
    window.fetch = (url, options) => {
      if (!String(url).endsWith('/api/lxc/100/config-files') ||
          JSON.parse(options.body).action !== '${action}') return fetch(url, options)
      window.fetch = fetch
      window.setTimeout = timer
      held.signal = options.signal
      return new Promise(resolve => {
        held.finish = () => resolve(Response.json({ entries: [], text: 'late result', revision: 'stale' }))
      })
    }
  })()`)
  await click(target)
  await waitFor("Boolean(window.heldConfig.finish)")
  if (!expire) return
  const message = action === "save" ? "Save not confirmed"
    : action === "history" || action === "previous" ? "Cannot open this path" : "No response within 12 seconds"
  await waitFor(`document.body.innerText.includes(${JSON.stringify(message)})`)
}

async function releaseConfigRequest() {
  assert.equal(await evaluate("window.heldConfig.signal?.aborted"), true)
  await evaluate(`window.heldConfig.finish(); delete window.heldConfig
    new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))`, { awaitPromise: true })
}

async function verifyFilePreview() {
  const button = label => `[...${firewallDialog}.querySelectorAll('button')].find(el=>el.textContent.trim()===${JSON.stringify(label)})`
  await click(labelled("View details for demo-container-with-a-long-name"))
  await waitFor(`Boolean(${labelled("Files")})`)
  assert.deepEqual(fileReads, [])
  await openGuestDetailTab("Files")
  await waitFor(`Boolean(${button("/usr/lib/os-release")})`)
  const folder = path => `[...${firewallDialog}.querySelectorAll('summary')].find(el=>el.title===${JSON.stringify(path)})`
  const reads = fileReads.slice()
  await click(folder("/usr"))
  await waitFor(`!${folder("/usr")}.parentElement.open`)
  assert.ok(await evaluate(`${button("/var/log/syslog")}.getClientRects().length > 0`))
  assert.equal(await evaluate(`${button("journalctl")}.closest("details")`), null)
  await click(folder("/usr"))
  await click(folder("/usr/lib"))
  await waitFor(`!${folder("/usr/lib")}.parentElement.open`)
  await click(folder("/usr/lib"))
  assert.deepEqual(fileReads, reads)
  console.log("LXC folders: nested disclosure, independent branches, journal outside folders and no extra reads")
  await click(folder("/var"))
  await click(button("/usr/lib/os-release"))
  await waitFor(`Boolean(${labelled("Download visible lines")})`)
  assert.equal(await evaluate(`Boolean(${button("Follow")})`), false)
  assert.equal(await evaluate(`${labelled("/usr/lib/os-release")}.querySelector("span span").textContent`), "NAME")
  // Editing stays local. Replacing literal text must not change the preview.
  await click(button("Edit copy"))
  const draft = labelled("Edit copy")
  await waitFor(`${draft}?.value === "NAME=Example"`)
  const copyButton = name => `[...${draft}.closest('[role=dialog]').querySelectorAll('button')].find(el => el.textContent === ${JSON.stringify(name)})`
  const comparison = labelled("Compare changes")
  assert.equal(await evaluate(`${copyButton("Compare changes")}.disabled`), true)
  const setDraftField = (label, value) => evaluate(`(() => {
    const field = ${labelled(label)}
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value").set.call(field, ${JSON.stringify(value)})
    field.dispatchEvent(new Event("input", { bubbles: true }))
  })()`)
  const replaceOne = `[...document.querySelectorAll("button")].find(b => b.textContent === "Replace selection")`
  const selectDraftMatch = shiftKey => evaluate(`${labelled("Find exact text")}.dispatchEvent(
    new KeyboardEvent("keydown", { key: "Enter", shiftKey: ${shiftKey}, bubbles: true }))`)
  await setDraftField("Edit copy", "aa AA aa")
  await setDraftField("Find exact text", "aa")
  await setDraftField("Replace with", "$&")
  assert.equal(await evaluate(`${replaceOne}.disabled`), true)
  await selectDraftMatch(true)
  await waitFor(`${draft}.selectionStart === 6 && ${draft}.selectionEnd === 8 && !${replaceOne}.disabled`)
  await click(labelled("Next match"))
  await waitFor(`${draft}.selectionStart === 0 && ${draft}.selectionEnd === 2`)
  await click(labelled("Previous match"))
  await waitFor(`${draft}.selectionStart === 6 && ${draft}.selectionEnd === 8`)
  await click(replaceOne)
  await waitFor(`${draft}.value === "aa AA $&" && ${replaceOne}.disabled`)
  await selectDraftMatch(false)
  await waitFor(`!${replaceOne}.disabled`)
  await setDraftField("Edit copy", "aa aa")
  await setDraftField("Replace with", "aab")
  await selectDraftMatch(false)
  await waitFor(`${draft}.selectionStart === 0 && !${replaceOne}.disabled`)
  await click(replaceOne)
  await waitFor(`${draft}.value === "aab aa" && ${replaceOne}.disabled`)
  await click(labelled("Next match"))
  await waitFor(`${draft}.selectionStart === 4 && ${draft}.selectionEnd === 6`)
  await setDraftField("Replace with", "$&")
  await setDraftField("Find exact text", "none")
  await waitFor(`${replaceOne}.disabled && ${labelled("Next match")}.disabled`)
  await setDraftField("Edit copy", "aa\n" + "foo\n".repeat(150) + "b".repeat(300) + "aa")
  await setDraftField("Find exact text", "aa")
  await evaluate(`${labelled("Find exact text")}.focus()`)
  await selectDraftMatch(true)
  await waitFor(`${draft}.selectionStart === 903 && ${draft}.scrollTop > 0 && ${draft}.scrollLeft > 0`)
  await click(labelled("Next match"))
  await waitFor(`${draft}.selectionStart === 0 && ${draft}.scrollTop === 0 && ${draft}.scrollLeft === 0`)
  const jump = copyButton("Go to line")
  const line = labelled("Go to line")
  const sampleLines = "é🌍\n" + "foo\n".repeat(150) + "\n"
  await setDraftField("Edit copy", sampleLines)
  for (const invalid of ["0", "-1", "1.5", "154", "123456"]) {
    await setDraftField("Go to line", invalid)
    assert.equal(await evaluate(`${jump}.disabled`), true)
  }
  await setDraftField("Go to line", "153")
  await evaluate(`${line}.focus()`)
  await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r" })
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 })
  await waitFor(`document.activeElement === ${draft} && ${draft}.selectionStart === ${sampleLines.length} && ${draft}.scrollTop > 0`)
  assert.equal(await evaluate(`${draft}.value`), sampleLines)
  await setDraftField("Go to line", "2")
  await click(jump)
  await waitFor(`${draft}.selectionStart === 4 && ${draft}.selectionEnd === 4 && ${draft}.scrollTop === 0`)
  // Real key presses: repeated Enter keeps stepping and never types into the copy.
  await setDraftField("Edit copy", "aa AA aa")
  await evaluate(`${labelled("Find exact text")}.focus()`)
  for (const offset of [0, 6, 0]) {
    await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r" })
    await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 })
    await waitFor(`${draft}.selectionStart === ${offset} && ${draft}.selectionEnd === ${offset + 2}`)
  }
  assert.equal(await evaluate(`${draft}.value`), "aa AA aa")
  assert.equal(await evaluate(`document.activeElement === ${labelled("Find exact text")}`), true)
  await setDraftField("Edit copy", "NAME=Example")
  await setDraftField("Find exact text", "Example")
  await setDraftField("Replace with", "$&<b>copy</b>")
  await click(`[...document.querySelectorAll("button")].find(b => b.textContent === "Replace all")`)
  await waitFor(`${draft}.value === "NAME=$&<b>copy</b>"`)
  // The comparison is local, renders markup literally and never replaces
  // the editor contents, the download or the underlying guest preview.
  await click(copyButton("Compare changes"))
  await waitFor(`Boolean(${comparison})`)
  assert.equal(await evaluate(`${comparison}.textContent`), "-1 NAME=Example\n+1 NAME=$&<b>copy</b>\n")
  assert.equal(await evaluate(`${comparison}.querySelector("b")`), null)
  await click(copyButton("Edit copy"))
  await waitFor(`!${comparison} && ${draft}.value === "NAME=$&<b>copy</b>"`)
  await setDraftField("Edit copy", "\n".repeat(1000))
  await click(copyButton("Compare changes"))
  await waitFor(`${draft}.closest('[role=dialog]').textContent.includes("1,000 lines") && !${comparison}`)
  await click(copyButton("Edit copy"))
  await setDraftField("Edit copy", "NAME=$&<b>copy</b>")
  await click(copyButton("Compare changes"))
  await waitFor(`Boolean(${comparison})`)
  console.log("LXC copy comparison: unchanged, escaped changes, line limit, return to editing and download")
  const captureDownload = () => evaluate(`(() => {
    delete window.previewText
    const click = HTMLAnchorElement.prototype.click
    HTMLAnchorElement.prototype.click = function() {
      HTMLAnchorElement.prototype.click = click
      window.previewFile = this.download
      fetch(this.href).then(r => r.text()).then(text => window.previewText = text)
    }
  })()`)
  await captureDownload()
  await click(`[...document.querySelectorAll("button")].find(b => b.textContent === "Download copy")`)
  await waitFor('typeof window.previewText === "string"')
  assert.equal(await evaluate("window.previewFile"), "ct-100-os-copy.txt")
  assert.equal(await evaluate("window.previewText"), "NAME=$&<b>copy</b>")
  const escapeCopy = () => send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await evaluate("window.confirm = () => { window.discardAsked = true; return false }")
  await escapeCopy()
  await waitFor("window.discardAsked === true")
  assert.equal(await evaluate(`${draft}.value`), "NAME=$&<b>copy</b>")
  await evaluate("window.confirm = () => true")
  await escapeCopy()
  await waitFor(`!${draft}`)
  await evaluate("delete window.confirm")
  assert.equal(await evaluate(`${labelled("/usr/lib/os-release")}.textContent.includes("NAME=Example")`), true)
  const folderFilter = "Filter names in this folder"
  await click(button("Browse /etc"))
  await waitFor(`Boolean(${button("example/")})`)
  const folderPath = "Folder path under /etc"
  await setDraftField(folderPath, "/etc/../var/log")
  assert.equal(await evaluate(`${button("Go to folder")}.disabled`), true)
  assert.deepEqual(configRequests, ["list"])
  await setDraftField(folderPath, "/etc/example/")
  await click(button("Go to folder"))
  await waitFor(`Boolean(${button("app.conf")})`)
  assert.equal(await evaluate(`${labelled(folderPath)}.value`), "/etc/example")
  assert.deepEqual(configRequests.splice(0), ["list", "list"])
  await click(button("/etc"))
  await waitFor(`Boolean(${button("example/")})`)
  await setDraftField(folderFilter, ".*")
  await waitFor("document.body.innerText.includes('No matches')")
  assert.equal(await evaluate(`Boolean(${button("example/")})`), false)
  await setDraftField(folderFilter, "MP")
  await waitFor(`Boolean(${button("example/")})`)
  assert.equal(await evaluate(`Boolean(${button("other.cfg")})`), false)
  assert.deepEqual(configRequests, ["list"])
  folderState = "unavailable"
  await click(labelled("Refresh /etc"))
  await waitFor("document.body.innerText.includes('Cannot open this path')")
  assert.equal(await evaluate("document.body.innerText.includes('private detail')"), false)
  assert.equal(await evaluate(`${labelled(folderFilter)}.value`), "MP")
  folderState = "updated"
  await holdConfigRequest(labelled("Refresh /etc"), "list")
  await waitFor(`!${labelled("Refresh /etc")}.disabled`)
  assert.equal(await evaluate(`${labelled(folderFilter)}.value`), "MP")
  await click(labelled("Refresh /etc"))
  await waitFor(`Boolean(${button("sample.conf")})`)
  await releaseConfigRequest()
  assert.equal(await evaluate(`Boolean(${button("sample.conf")})`), true)
  assert.equal(await evaluate(`Boolean(${button("other.cfg")})`), false)
  await click(button("example/"))
  await waitFor(`Boolean(${button("app.conf")})`)
  assert.equal(await evaluate(`${labelled(folderFilter)}.value`), "")
  const backFolder = labelled("Back to previous folder")
  const forwardFolder = labelled("Forward to next folder")
  folderState = "unavailable"
  await click(backFolder)
  await waitFor("document.body.innerText.includes('Cannot open this path')")
  assert.equal(await evaluate(`Boolean(${button("app.conf")}) && ${forwardFolder}.disabled`), true)
  folderState = "initial"
  await click(backFolder)
  await waitFor(`Boolean(${button("example/")})`)
  assert.equal(await evaluate(`${labelled(folderFilter)}.value`), "MP")
  assert.equal(await evaluate(`Boolean(${button("sample.conf")})`), false)
  await click(forwardFolder)
  await waitFor(`Boolean(${button("app.conf")})`)
  assert.equal(await evaluate(`${labelled(folderFilter)}.value`), "")
  await click(button("/etc"))
  await waitFor(`Boolean(${button("other.cfg")})`)
  await click(button("Browse /etc"))
  folderState = "initial"
  assert.deepEqual(configRequests.splice(0), Array(8).fill("list"))
  console.log("LXC config: local name filter, refresh failure and retry, ancestor navigation")
  assert.deepEqual(configRequests, [])
  await click(button("Browse /etc"))
  await waitFor(`Boolean(${button("example/")})`)
  assert.equal(await evaluate(`${backFolder}.disabled && ${forwardFolder}.disabled`), true)
  await click(button("example/"))
  await waitFor(`Boolean(${button("app.conf")})`)
  await click(button("app.conf"))
  await waitFor(`${draft}?.value === "initial\\n"`)
  backupInventory = { vmid: 100, incomplete: true, backups: [
    ...["store", "same", "error", "old"].map(storage => ({ storage, type: "lxc",
      timestamp: storage === "old" ? 99 : 200, volid: storage + ":backup/ct/100/2026-01-02T03:04:05Z" })),
    { storage: "other", type: "lxc", timestamp: 200, volid: "other:backup/ct/101/2026-01-02T03:04:05Z" },
    { storage: "failed", type: "lxc", timestamp: 200, volid: "failed:backup/ct/100/2026-01-02T03:04:05Z", verification: "failed" },
  ] }
  await click(copyButton("Compare with PBS"))
  const snapshot = copyButton("store · 2026-01-02T03:04:05Z")
  await waitFor(`Boolean(${snapshot})`)
  for (const storage of ["other", "failed", "old"]) {
    assert.equal(await evaluate(`Boolean(${copyButton(storage + " · 2026-01-02T03:04:05Z")})`), false)
  }
  assert.equal(await evaluate(`${draft}.closest('[role=dialog]').innerText.includes('The backup list is incomplete')`), true)
  assert.equal(backupRequests.at(-1), "1")
  await click(copyButton("error · 2026-01-02T03:04:05Z"))
  await waitFor("document.body.innerText.includes('Could not read the backup')")
  assert.equal(await evaluate("document.body.innerText.includes('private detail')"), false)
  await click(copyButton("same · 2026-01-02T03:04:05Z"))
  await waitFor("document.body.innerText.includes('The file matches the open version')")
  assert.equal(await evaluate(`${copyButton("Save")}.disabled`), true)
  const selectFrom = async choice => {
    const field = `${draft}.closest('[role=dialog]').querySelector('[role=combobox]')`
    await evaluate(`(${field}).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))`)
    const item = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.trim() === ${JSON.stringify(choice)})`
    await waitFor(`Boolean(${item})`)
    await click(item)
    await waitFor(`${field}.getAttribute('data-state') === 'closed'`)
  }
  await selectFrom("same:backup/ct/100/2026-01-02T03:04:05Z")
  await waitFor(`${copyButton("same · 2026-01-02T03:04:05Z")}.disabled`)
  await click(snapshot)
  await waitFor(`${comparison}?.textContent.includes("-1 initial") && ${comparison}?.textContent.includes("+1 updated")`)
  assert.equal(await evaluate(`${draft}.value`), "initial\n")
  assert.equal(await evaluate(`${copyButton("Save")}.disabled`), true)
  await selectFrom("Open file")
  await waitFor(`!${comparison}`)
  await click(snapshot)
  await waitFor(`${comparison}?.textContent.includes("updated")`)
  assert.deepEqual(configRequests, ["list", "list", "read"])
  await click(copyButton("Edit copy"))
  assert.equal(await evaluate(`${draft}.value`), "updated\n")
  assert.equal(await evaluate(`Boolean(${copyButton("Compare with PBS")})`), false)
  backupInventory = undefined
  await evaluate("window.confirm = () => false")
  await click(copyButton("Save"))
  assert.deepEqual(configRequests, ["list", "list", "read"])
  await setDraftField("Edit copy", "initial\n")
  assert.equal(await evaluate(`${copyButton("Save")}.disabled`), true)
  const paint = `${draft}.previousElementSibling`
  const sample = "[demo]\n# <b>literal</b>\nport = 1234\n" + "line\n".repeat(60) + "x".repeat(300)
  await setDraftField("Edit copy", sample)
  await waitFor(`${paint}?.textContent === ${JSON.stringify(sample)}`)
  assert.equal(await evaluate(`${paint}.querySelector("b")`), null)
  assert.equal(await evaluate(`${paint}.children[2].firstChild.textContent`), "port")
  await evaluate(`${draft}.scrollTo(100, 120)`)
  await waitFor(`${paint}.style.transform === "translate(-100px, -120px)"`)
  for (const prop of ["fontFamily", "fontSize", "lineHeight", "paddingLeft", "tabSize"]) {
    assert.equal(await evaluate(`getComputedStyle(${paint}).${prop} === getComputedStyle(${draft}).${prop}`), true, prop)
  }
  await setDraftField("Edit copy", sample + "\n".repeat(1500))
  await waitFor(`${paint}.textContent === ""`)
  await setDraftField("Edit copy", sample)
  await waitFor(`${paint}.textContent === ${JSON.stringify(sample)} && ${paint}.style.transform === "translate(" + (-${draft}.scrollLeft) + "px, " + (-${draft}.scrollTop) + "px)"`)
  await setDraftField("Edit copy", "updated\n")
  await evaluate("window.confirm = msg => { window.promptText = msg; return false }")
  await click(copyButton("Save"))
  assert.equal(await evaluate("window.promptText"), "Replace /etc/example/app.conf as root in CT 100?")
  assert.deepEqual(configRequests, ["list", "list", "read"])
  await evaluate("window.confirm = () => true")
  await click(copyButton("Save"))
  await waitFor("document.body.innerText.includes('/root/pmx-demo.bak')")
  assert.equal(await evaluate(`${copyButton("Save")}.disabled`), true)
  await holdConfigRequest(copyButton("Previous versions"), "history")
  await releaseConfigRequest()
  await click(copyButton("Previous versions"))
  const prior = `[...document.querySelectorAll('button')].find(el => el.textContent.endsWith('· abcdef'))`
  await waitFor(`Boolean(${prior})`)
  await click(`[...document.querySelectorAll('button')].find(el => el.textContent.endsWith('· same'))`)
  await waitFor(`!${copyButton("Previous versions")}.disabled`)
  assert.equal(await evaluate(`${draft}.value === "updated\\n" && !${comparison}`), true)
  await click(`[...document.querySelectorAll('button')].find(el => el.textContent.endsWith('· big'))`)
  await waitFor(`${draft}.value === "large\\n".repeat(1001)`)
  assert.equal(await evaluate(`Boolean(${draft}.offsetWidth)`), true, "Show the draft when the previous version exceeds the comparison limit")
  await setDraftField("Edit copy", "updated\n")
  await click(copyButton("Previous versions"))
  await waitFor(`Boolean(${prior})`)
  await holdConfigRequest(prior, "previous")
  await releaseConfigRequest()
  assert.equal(await evaluate(`${draft}.value`), "updated\n")
  await click(prior)
  await waitFor(`${comparison}?.textContent.includes("original backup")`)
  assert.deepEqual(configRequests, ["list", "list", "read", "save"])
  await click(copyButton("Edit copy"))
  assert.equal(await evaluate(`${draft}.value`), "original backup")
  await setDraftField("Edit copy", "conflict")
  await click(copyButton("Save"))
  await waitFor("document.body.innerText.includes('Save not confirmed')")
  assert.equal(await evaluate(`${draft}.value`), "conflict")
  assert.equal(await evaluate(`${copyButton("Save")}.disabled`), true)
  assert.equal(await evaluate("document.body.innerText.includes('private detail')"), false)
  await escapeCopy()
  await waitFor(`!${draft}`)
  await evaluate("delete window.confirm")
  await click(button("app.conf"))
  await waitFor(`Boolean(${draft})`)
  await setDraftField("Go to line", "2")
  await click(jump)
  await waitFor(`${draft}.selectionStart === 8`)
  assert.equal(await evaluate(`${copyButton("Save")}.disabled`), true)
  await setDraftField("Edit copy", "first draft")
  const beforeDownload = [...configRequests]
  await captureDownload()
  await evaluate("window.confirm = text => { window.promptText = text; return false }")
  await click(copyButton("Download copy"))
  assert.match(await evaluate("window.promptText"), /app\.conf.*unsaved changes/)
  assert.equal(await evaluate("typeof window.previewText"), "undefined")
  await evaluate("window.confirm = () => true")
  await click(copyButton("Download copy"))
  await waitFor('typeof window.previewText === "string"')
  assert.equal(await evaluate("window.previewFile"), "ct-100-app.conf-copy.txt")
  assert.equal(await evaluate("window.previewText"), "first draft")
  assert.deepEqual(configRequests, beforeDownload)
  await evaluate("delete window.confirm")
  assert.equal(await evaluate(`${jump}.disabled`), true)
  const pane = `${draft}.closest('[role=dialog]').querySelector('details')`
  await waitFor(`${pane}.open && ${pane}.getBoundingClientRect().right <= ${draft}.getBoundingClientRect().left`)
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 812, deviceScaleFactor: 1, mobile: false })
  await waitFor(`!${pane}.open`)
  assert.equal(await evaluate(`${draft}.value`), "first draft")
  await click(`${pane}.querySelector('summary')`)
  await click(copyButton("more.ini"))
  await waitFor(`${draft}?.value === "second"`)
  assert.equal(await evaluate(`${line}.value`), "")
  await setDraftField("Edit copy", "second draft")
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false })
  await waitFor(`${pane}.open`)
  await click(copyButton("app.conf"))
  await waitFor(`${draft}?.value === "first draft"`)
  await evaluate("window.confirm = () => false")
  await escapeCopy()
  assert.equal(await evaluate(`${draft}.value`), "first draft")
  await evaluate("window.confirm = () => true")
  await escapeCopy()
  await waitFor(`${draft}?.value === "second draft"`)
  await click(copyButton("Save"))
  await waitFor("document.body.innerText.includes('/root/pmx-second.bak')")
  await escapeCopy()
  await waitFor(`!${draft}`)
  await evaluate("delete window.confirm")
  await click(button(".."))
  await waitFor(`Boolean(${button("example/")})`)
  await click(button("Browse /etc"))
  assert.deepEqual(configRequests, ["list", "list", "read", "save", "save", "read", "read", "save", "list"])
  await verifyServiceLogs(button("Browse /var/log"), captureDownload)
  console.log("LXC config: browse and back, unchanged, cancel, save, backup, conflict and discard")
  assert.deepEqual(fileReads, [null, "os"])
  assert.equal(await evaluate(`${folder("/var")}.parentElement.open`), false)
  await click(folder("/var"))
  await click(button("/var/log/syslog"))
  const region = labelled("/var/log/syslog")
  await waitFor(`${region}?.textContent.includes("INFO sample 3")`)
  assert.equal(await evaluate(`Boolean(${button("Edit copy")})`), false)
  assert.equal(await evaluate(`${region}.querySelector("b")`), null)
  assert.equal(await evaluate(`new Set([...${region}.querySelectorAll(".whitespace-pre")].map(el => getComputedStyle(el).color)).size`), 3)
  const firstLine = region + '.querySelector(".whitespace-pre")'
  assert.equal(await evaluate(firstLine + ".textContent"), 'WARNING sample {"<b>job</b>":1}')
  assert.equal(await evaluate(firstLine + '.querySelector("span")?.textContent'), '"<b>job</b>"')
  // Download only the filtered text. Neither markup nor hidden rows are added.
  const filter = value => evaluate(`(() => {
    const field = ${labelled("Filter lines")}
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value").set.call(field, ${JSON.stringify(value)})
    field.dispatchEvent(new Event("input", { bubbles: true }))
  })()`)
  await filter("job")
  await waitFor(`${region}.querySelector("mark")?.textContent === "job"`)
  assert.equal(await evaluate(firstLine + ".textContent"), 'WARNING sample {"<b>job</b>":1}')
  await filter("literal")
  await waitFor(`${region}.children.length === 1`)
  await captureDownload()
  await click(labelled("Download visible lines"))
  await waitFor('typeof window.previewText === "string"')
  assert.equal(await evaluate("window.previewFile"), "ct-100-syslog-preview.txt")
  assert.equal(await evaluate("window.previewText"), "ERROR literal <b>text</b>")
  await filter("")
  // Follow replaces the bounded snapshot immediately, then again after the poll delay.
  await click(button("Follow"))
  await waitFor(`${region}?.textContent.includes("INFO sample 5")`)
  assert.equal(await evaluate(`${region}.children.length`), 3)
  await click(button("Pause"))
  await waitFor(`Boolean(${button("Follow")})`)
  await click(button("Follow"))
  await waitFor(`${region}?.textContent.includes("INFO sample 6")`)
  await evaluate(`Object.defineProperty(document, 'hidden', { value: true, configurable: true })
    document.dispatchEvent(new Event("visibilitychange"))`)
  await waitFor(`Boolean(${button("Follow")})`)
  await evaluate(`delete document.hidden
    document.dispatchEvent(new Event("visibilitychange"))`)
  await click(button("Follow"))
  await waitFor(`!document.querySelector('[aria-label="Download visible lines"]') && ${firewallDialog}.textContent.includes("Preview unavailable")`)
  assert.deepEqual(fileReads, [null, "os", "syslog", "syslog", "syslog", "syslog", "syslog"])
  await click(button("journalctl"))
  const journal = labelled("journalctl")
  await waitFor(`${journal}?.textContent.includes("service: <b>literal</b> 8")`)
  assert.equal(await evaluate(`${journal}.children[3].textContent.includes("Block I/O error")`), true)
  assert.equal(await evaluate(firewallText("The marked lines report I/O errors")), true)
  assert.equal(await evaluate(`${journal}.querySelector("b")`), null)
  assert.equal(await evaluate(`Boolean(${button("Edit copy")})`), false)
  assert.equal(await evaluate(journal + '.querySelector(".whitespace-pre span")?.textContent'), "enabled")
  const nearby = `[...document.querySelectorAll("summary")].find(el => el.textContent.includes("Nearby PVE tasks"))`
  await waitFor(`Boolean(${nearby})`)
  await click(nearby)
  assert.match(await evaluate(`${nearby}.parentElement.textContent`), /#2 · vzdump · 2023-11-14 22:13:20 – 2023-11-14 22:13:25 UTC/)
  console.log("LXC files: literal JSON and YAML keys, search and safe rendering")
  const chooseJournalFilter = async (label, choice) => {
    await evaluate(`(${labelled(label)}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const item = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.trim() === ${JSON.stringify(choice)})`
    await waitFor(`Boolean(${item})`)
    await click(item)
    await waitFor(`!${labelled(label)}.getAttribute('data-state').includes('open')`)
  }
  await chooseJournalFilter("Filter by activity", "SSH and sudo")
  await waitFor(`${journal}.children.length === 2 && ${nearby}.parentElement.textContent.includes("#5 · vzdump")`)
  assert.equal(await evaluate(`${journal}.children[1].textContent.includes("sudo command")`), true)
  await chooseJournalFilter("Filter by activity", "SSH accepted")
  await waitFor(`${journal}.children.length === 1 && ${journal}.textContent.includes("Accepted password")`)
  await chooseJournalFilter("Filter by activity", "sudo command")
  await waitFor(`${journal}.children.length === 1 && ${nearby}.parentElement.textContent.includes("#6 · vzdump")`)
  await filter("password")
  await waitFor(`${labelled("Download visible lines")}.disabled && !(${nearby})`)
  await filter("")
  await captureDownload()
  await evaluate("window.confirm = () => true")
  await click(button("JSON"))
  await evaluate("delete window.confirm")
  await waitFor('typeof window.previewText === "string"')
  assert.deepEqual(JSON.parse(await evaluate("window.previewText")).entries, [
    { number: 6, line: "session-42.scope: demo : PWD=/ ; USER=root ; COMMAND=/usr/bin/id", service: "session-42.scope", priority: "5" },
  ])
  await chooseJournalFilter("Filter by level", "Emergency")
  await waitFor(`${journal}.textContent.includes("No lines to show.")`)
  await chooseJournalFilter("Filter by activity", "All activity")
  await waitFor(`!(${nearby})`)
  await waitFor(`${journal}.children.length === 2 && !${journal}.textContent.includes("ERROR")`)
  assert.equal(await evaluate(firewallText("Block I/O error")), false)
  assert.equal(await evaluate(firewallText("The marked lines report I/O errors")), false)
  await chooseJournalFilter("Filter by service", "service")
  await waitFor(`${journal}.children.length === 1`)
  await filter("literal")
  await click(button("Show context"))
  await waitFor(`${journal}.querySelector("mark")?.textContent === "literal" && ${journal}.children.length === 1`)
  await captureDownload()
  await click(labelled("Download visible lines"))
  await waitFor('typeof window.previewText === "string"')
  assert.equal(await evaluate("window.previewText"), "service: <b>literal</b> 8")
  await captureDownload()
  await evaluate("window.confirm = msg => { window.promptText = msg; return false }")
  await click(button("JSON"))
  assert.match(await evaluate("window.promptText"), /sensitive data/)
  assert.equal(await evaluate("typeof window.previewText"), "undefined")
  await evaluate("window.confirm = () => true")
  await click(button("JSON"))
  await evaluate("delete window.confirm")
  await waitFor('typeof window.previewText === "string"')
  assert.equal(await evaluate("window.previewFile"), "ct-100-journal-preview.json")
  const report = JSON.parse(await evaluate("window.previewText"))
  assert.equal(report.entries.length, 1)
  assert.equal(report.entries[0].line, "service: <b>literal</b> 8")
  assert.equal(report.entries[0].priority, "0")
  assert.equal(report.entries[0].service, "service")
  assert.equal(fileReads.length, 8)
  await click(button("Follow"))
  await waitFor(`${journal}?.textContent.includes("No lines to show.")`)
  await waitFor(`${journal}?.textContent.includes("service: <b>literal</b> 10") && ${journal}.children.length === 1`)
  await click(button("Pause"))
  assert.deepEqual(fileReads.slice(7), ["journal", "journal", "journal"])
  await chooseJournalFilter("Filter by level", "All levels")
  await chooseJournalFilter("Filter by service", "All services")
  await waitFor(`${journal}.children.length === 6`)
  assert.equal(await evaluate(`${journal}.textContent.includes("Block I/O error")`), true)
  assert.equal(await evaluate(firewallText("The marked lines report I/O errors")), true)
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  console.log("LXC files: read-only syntax, severity, optional bounded follow, pause and identity change")
}

async function verifyFilesPage() {
  const link = `document.querySelector('a[href="/?view=lxc-files"]')`
  const picker = labelled("Choose a running LXC")
  const button = name => `[...document.querySelectorAll("button")].find(el => el.textContent.trim() === ${JSON.stringify(name)})`
  const draft = labelled("Edit copy")
  const guarded = "(!window.dispatchEvent(new Event('beforeunload', { cancelable: true })))"
  const escape = () => send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  const before = fileReads.length
  const actions = configRequests.length
  filesPageInventory = [...guests, { ...guests[0], vmid: 350, status: "stopped" }]
  assert.equal(await evaluate(`${link}.textContent.trim()`), "LXC file explorer")
  await click(link)
  await waitFor(`Boolean(${picker}) && !${picker}.disabled`)
  await stallFileList("/api/vms")
  await click(button("Refresh containers"))
  await waitFor("document.body.innerText.includes('Could not load the container list.')")
  await click(button("Refresh containers"))
  await waitFor(`!${picker}.disabled`)
  await releaseFileList()
  assert.equal(fileReads.length, before)
  await evaluate(`(${picker}).dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true}))`)
  const options = `[...document.querySelectorAll('[role=option]')]`
  await waitFor(`${options}.length === 2`)
  assert.deepEqual(await evaluate(`${options}.map(el => el.textContent.trim())`),
    ["Choose a running LXC", "100 · demo-container-with-a-long-name"])
  await stallFileList("/api/lxc/100/files")
  await click(`${options}[1]`)
  await waitFor("document.body.innerText.includes('Preview unavailable.')")
  await click(button("Refresh"))
  await waitFor(`Boolean(${button("Browse /etc")})`)
  await releaseFileList()
  assert.deepEqual(fileReads.slice(before), [null])
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true })
  logFailure = 403
  await tap(button("Browse /var/log"))
  await waitFor('document.body.innerText.includes("Preview unavailable")')
  assert.equal(await evaluate('document.body.innerText.includes("private detail")'), false)
  logFailure = 0
  await click(labelled("Refresh /var/log"))
  await waitFor(`Boolean(${labelled("/var/log/web")})`)
  const query = labelled("Search this folder and subfolders")
  const searchPanel = `${query}.closest("details")`
  const expand = `${searchPanel}.querySelector("summary")`
  const control = label => `[...${searchPanel}.querySelectorAll('button')].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const enterQuery = async text => {
    await evaluate(`${query}.focus(); ${query}.select()`)
    await send("Input.insertText", {text})
  }
  await tap(expand)
  await waitFor(`${searchPanel}.open`)
  await tap(control("File contents"))
  await enterQuery("ERROR")
  assert.deepEqual(searchRequests, [])
  await tap(control("Search"))
  await waitFor(`${searchPanel}.innerText.includes("Incomplete search")`)
  await tap(control("/var/log/web/error.log · #2"))
  await waitFor('document.body.innerText.includes("INFO other")')
  assert.deepEqual(searchRequests, ["ERROR"])
  assert.ok(await evaluate("document.querySelector('[role=dialog]').scrollWidth <= 390"))
  await tap(labelled("/var/log/web"))
  await waitFor(`Boolean(${labelled("/var/log/web/error.log")})`)
  await tap(labelled("/var/log/web/error.log"))
  await waitFor('document.body.innerText.includes("INFO other")')
  assert.ok(await evaluate("document.querySelector('[role=dialog]').scrollWidth <= 390"))
  await escape()
  await waitFor("!document.querySelector('[role=dialog]') && !document.body.innerText.includes('INFO other')")
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false })
  await click(button("Browse /etc"))
  await waitFor(`Boolean(${query})`)
  await click(expand)
  assert.equal(await evaluate(`${control("Search")}.disabled`), true)
  await enterQuery("fail")
  await click(control("Search"))
  await waitFor(`${searchPanel}.innerText.includes("Search failed")`)
  assert.equal(await evaluate("document.body.innerText.includes('private detail')"), false)
  await enterQuery(".*")
  await click(control("Search"))
  await waitFor(`${searchPanel}.innerText.includes("No matches")`)
  await enterQuery("app")
  await holdConfigRequest(control("Search"), "search", false)
  await click(control("Cancel"))
  await releaseConfigRequest()
  await evaluate(`${query}.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))`)
  await waitFor(`Boolean(${control("/etc/example/app.conf")})`)
  await click(control("/etc/example/app.conf"))
  await waitFor(`${draft}?.value === "initial\\n"`)
  assert.deepEqual(searchRequests, ["ERROR", "fail", ".*", "app"])
  await escape()
  await waitFor(`!${draft}`)
  console.log("Recursive search: explicit name and content requests, partial results, cancel, error, nested preview and editor")
  for (const item of ["example/", "app.conf"]) {
    await waitFor(`Boolean(${button(item)})`)
    assert.equal(await evaluate(`document.querySelectorAll('[aria-label="Search this folder and subfolders"]').length`), 1)
    await click(button(item))
  }
  await waitFor(`${draft}?.value === "initial\\n"`)
  assert.equal(await evaluate(guarded), false)
  await evaluate(`${draft}.focus()`)
  await send("Input.insertText", { text: "private draft\n".repeat(80) + "x".repeat(300) })
  const position = `[${draft}.selectionStart, ${draft}.selectionEnd, ${draft}.selectionDirection, ${draft}.scrollTop, ${draft}.scrollLeft]`
  await evaluate(`${draft}.setSelectionRange(1140, 1150, "backward"); ${draft}.scrollTop = 1420; ${draft}.scrollLeft = 120`)
  const remembered = await evaluate(position)
  assert.deepEqual(remembered, [1140, 1150, "backward", 1420, 120])
  await waitFor(guarded)
  await holdConfigRequest(button("more.ini"), "read")
  assert.equal(await evaluate(guarded), true)
  assert.deepEqual(await evaluate(position), remembered)
  assert.equal(await evaluate(`${button("Save")}.disabled`), false)
  await click(button("more.ini"))
  await waitFor(`${draft}?.value === "second"`)
  await releaseConfigRequest()
  assert.equal(await evaluate(`${draft}.value`), "second")
  assert.equal(await evaluate(`[...document.querySelectorAll('button[aria-pressed]')].filter(el => el.textContent === '/etc/example/more.ini').length`), 1)
  assert.equal(await evaluate(guarded), true)
  assert.deepEqual(await evaluate(position + ".slice(3)"), [0, 0])
  await escape()
  await waitFor(`${draft}?.value.includes("private draft")`)
  assert.deepEqual(await evaluate(position), remembered)
  const gutter = `${draft}.closest('[role=dialog]').querySelector('pre[aria-hidden=true]')`
  await waitFor(`${gutter}.scrollTop === ${remembered[3]}`)
  await click(button("Compare changes"))
  await waitFor(`!${draft}.offsetWidth`)
  await click(button("Edit copy"))
  await waitFor(`Boolean(${draft}.offsetWidth)`)
  assert.deepEqual(await evaluate(position), remembered)
  await evaluate("window.confirm = () => true")
  await holdConfigRequest(button("Save"), "save")
  await evaluate("window.confirm = () => false")
  await escape()
  assert.equal(await evaluate(guarded), true)
  await releaseConfigRequest()
  assert.equal(await evaluate(`${draft}.disabled || !${draft}.value.includes("private draft")`), false)
  assert.equal(await evaluate(`${button("Save")}.disabled`), true)
  assert.equal(await evaluate("document.body.innerText.includes('Save not confirmed')"), true)
  await evaluate("window.confirm = () => true")
  await escape()
  await waitFor(`!${draft} && !${guarded}`)
  assert.deepEqual(configRequests.slice(actions), ["list", "read", "list", "read", "read"])
  await holdConfigRequest(labelled("Refresh /etc/example"), "list", false)
  filesPageInventory = "failed"
  await click(button("Refresh containers"))
  await waitFor("document.body.innerText.includes('Could not load the container list.')")
  await releaseConfigRequest()
  assert.equal(await evaluate("document.body.innerText.includes('private detail')"), false)
  filesPageInventory = []
  await click(button("Refresh containers"))
  await waitFor("document.body.innerText.includes('No running LXCs.')")
  assert.equal(await evaluate(`Boolean(${button("Browse /etc")})`), false)
  filesPageInventory = undefined
  isAdmin = false
  await send("Page.reload")
  await openInventory()
  assert.equal(await evaluate(`Boolean(${link}) || Boolean(${picker})`), false)
  assert.deepEqual(fileReads.slice(before), [null])
  isAdmin = true
  await send("Page.navigate", { url: origin + "/" })
  await openInventory()
  console.log("LXC file explorer: explicit running container, tab selection and scroll, inactive draft guard, discard, refresh and denied deep link")
}

// Hold one GET even after it is aborted. Expire only its own deadline,
// then deliver a stale guest identity that must not replace the retry.
async function expireFirewallRead(section, seconds, trigger) {
  await evaluate(`(() => {
    const fetch = window.fetch, timer = window.setTimeout
    const held = window.heldFirewall = {}
    window.setTimeout = (fn, ms, ...args) => timer(fn, ms === ${seconds}000 ? 50 : ms, ...args)
    window.fetch = (url, options) => {
      if (!String(url).includes('/firewall/${section}?') || (options.method ?? 'GET') !== 'GET') return fetch(url, options)
      window.fetch = fetch
      window.setTimeout = timer
      held.signal = options.signal
      return new Promise(resolve => { held.finish = () => resolve(Response.json({ vmid: 901 })) })
    }
  })()`)
  await trigger()
  await waitFor("document.body.innerText.includes('Firewall data did not arrive in time.')")
  assert.equal(await evaluate("window.heldFirewall.signal.aborted"), true)
  return async () => {
    await evaluate(`window.heldFirewall.finish(); delete window.heldFirewall
      new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))`, { awaitPromise: true })
    assert.equal(await evaluate("/This guest moved or changed|The target guest changed/.test(document.body.innerText)"), false)
  }
}

async function verifyGuestFirewall() {
  const button = label => `[...${firewallDialog}.querySelectorAll('button')].find(el=>el.textContent.trim()===${JSON.stringify(label)})`
  await click(labelled("View details for demo-running-vm"))
  await waitFor(`Boolean(${labelled("Firewall")})`)
  assert.equal(await evaluate(`Boolean(${labelled("VM journal")})`), false)
  assert.deepEqual(firewallRequests, [], "Firewall must be lazy")
  await waitFor(`${firewallDialog}.getAnimations().length === 0`)
  const vmFrame = await guestDetailFrame()
  const lateStatus = await expireFirewallRead("status", 45, () => click(labelled("Firewall")))
  await click(button("Refresh"))
  await waitFor(firewallText("Firewall on some interfaces"))
  await lateStatus()
  await waitFor(firewallText("Pending change · firewall On"))
  await waitFor(`${firewallDialog}.getAnimations().length === 0`)
  assert.deepEqual(await guestDetailFrame(), vmFrame, "Opening Firewall must keep the entire VM detail frame")
  assert.ok(await evaluate(firewallText("Overview")))
  const geometry = await firewallGeometry()
  assert.ok(geometry.equalTabs && geometry.fullWidth && geometry.tintedActive)
  assert.ok(await evaluate(`(() => {
    const rects = [...(${firewallPanel}).querySelector('dl').children].map(card => card.getBoundingClientRect());
    return rects.every(rect => Math.abs(rect.width - rects[0].width) < 1 && rect.height === rects[0].height);
  })()`))
  assert.equal(await evaluate(firewallText("Firewall on the interface · Off")), false)
  assert.deepEqual(firewallRequests.map(call => call.section), ["status"])
  await openFirewallSection("Rules")
  await waitFor(firewallText("web-access"))
  assert.deepEqual(await firewallGeometry(), geometry)
  const rules = await evaluate(`[...${firewallDialog}.querySelectorAll('[role=tabpanel]:not([hidden]) ol li')].map(el=>el.textContent)`)
  assert.match(rules[0], /Incoming.*Allow.*443/)
  assert.match(rules[1], /Group.*web-access.*Disabled/)
  assert.match(rules[2], /Outgoing.*Drop/)
  assert.equal(await evaluate(`Boolean(${button("Add rule")})`), false)
  assert.deepEqual(firewallWrites, [])
  firewallEditor = true
  const lateRules = await expireFirewallRead("rules", 35, () => click(button("Refresh")))
  assert.ok(await evaluate(firewallText("Showing the last successful reading.")))
  assert.ok(await evaluate(firewallText("web-access")))
  await click(button("Refresh"))
  await waitFor(`Boolean(${button("Add rule")})`)
  await lateRules()
  const lateOptions = await expireFirewallRead("rule-options", 55, () => click(button("Add rule")))
  await click(`[...(${firewallPanel}).querySelectorAll('button')].find(el => el.textContent.trim() === 'Refresh')`)
  await waitFor(firewallText("Proxmox adds an enabled rule"))
  await lateOptions()
  assert.equal(await evaluate(`${button("Add rule")}.disabled`), true)
  await click(button("HTTPS"))
  const chooseRuleLogLevel = async level => {
    const trigger = labelled("Rule log level")
    await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const option = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.trim() === ${JSON.stringify(level)})`
    await waitFor(`Boolean(${option})`)
    await click(option)
  }
  await chooseRuleLogLevel("info")
  await click(button("Add rule"))
  await waitFor(firewallText("The rule was added and enabled."))
  assert.equal(firewallWrites.length, 1)
  const { payload } = firewallWrites[0]
  assert.deepEqual({ ...payload, rule: { ...payload.rule, comment: "" } }, {
    node: "fixture", type: "qemu", revision: "fixture-revision", enabled: true,
    rule: { direction: "IN", action: "ACCEPT", protocol: "tcp", dport: "443", source: "", iface: "", comment: "",
      log: "info", macro: "", dest: "", sport: "", "icmp-type": "" },
  })
  const firstRule = `(${firewallPanel}).querySelector('ol li button[aria-expanded]')`
  await waitFor(`Boolean(${button("Add rule")})`)
  await click(firstRule)
  await waitFor(`Boolean(${button("Edit")})`)
  await click(button("Edit"))
  await waitFor(firewallText("The rule stays enabled."))
  const saveRule = button("Save changes")
  const comment = `[...(${firstRule}).closest('li').querySelectorAll('input')].at(-1)`
  const initialComment = await evaluate(`${comment}.value`)
  const changeComment = value => evaluate(`(() => {
    const input = [...(${firstRule}).closest('li').querySelectorAll('input')].at(-1);
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value').set.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  assert.equal(await evaluate(`${saveRule}.disabled`), true)
  await changeComment("Updated HTTPS")
  await waitFor(`!${saveRule}.disabled`)
  await changeComment(` ${initialComment} `)
  await waitFor(`${saveRule}.disabled`)
  await click(saveRule)
  assert.equal(firewallWrites.length, 1, "Saving an unchanged rule must not send a write")
  await changeComment("Updated HTTPS")
  await waitFor(`!${saveRule}.disabled`)
  await chooseRuleLogLevel("warning")
  await click(saveRule)
  await waitFor(firewallText("Rule changes were saved."))
  await waitFor(firewallText("Updated HTTPS"))
  assert.equal(firewallWrites.length, 2)
  assert.equal(firewallWrites[1].method, "PUT")
  assert.equal(firewallWrites[1].payload.pos, 0)
  assert.equal(firewallWrites[1].payload.rule.dport, "443")
  assert.equal(firewallWrites[1].payload.rule.comment, "Updated HTTPS")
  assert.equal(firewallWrites[1].payload.rule.log, "warning")
  assert.equal("enabled" in firewallWrites[1].payload, false)
  const confirm = label => `[...Array.from(document.querySelectorAll('[role=dialog]')).at(-1).querySelectorAll('button')].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const expectTemporaryNotice = async message => {
    const notice = firewallText(message)
    await waitFor(notice)
    const shownAt = Date.now()
    await waitFor(`!(${notice})`)
    const elapsed = Date.now() - shownAt
    assert.ok(elapsed >= 2000 && elapsed < 4000, `Expected a 2.5 second confirmation, got ${elapsed} ms: ${message}`)
  }
  await waitFor(`Boolean(${button("Disable")})`)
  await click(button("Disable"))
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 2`)
  await click(confirm("Cancel"))
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 1`)
  assert.equal(firewallWrites.length, 2)
  await click(button("Disable"))
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 2`)
  await click(confirm("Disable"))
  await expectTemporaryNotice("The rule was disabled.")
  await waitFor(`Boolean(${button("Enable")})`)
  await click(button("Enable"))
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 2`)
  await click(confirm("Enable"))
  await expectTemporaryNotice("The rule was enabled.")
  await waitFor(`Boolean(${button("Delete")})`)
  await click(button("Delete"))
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 2`)
  await click(confirm("Delete"))
  await expectTemporaryNotice("The rule was deleted.")
  await waitFor(`!(${firewallText("Updated HTTPS")})`)
  assert.deepEqual(firewallWrites.slice(2).map(({ method, payload }) => [method, payload.pos, payload.enabled]),
    [["PATCH", 0, false], ["PATCH", 0, true], ["DELETE", 0, undefined]])
  fixtureFirewallRules = [
    { pos: 0, type: "in", action: "DROP", proto: "tcp", source: "0.0.0.0/0", enabled: true },
    { pos: 1, type: "in", action: "ACCEPT", proto: "tcp", dport: "22", enabled: true },
    { pos: 2, type: "in", action: "ACCEPT", proto: "icmp", enabled: true },
    { pos: 3, type: "in", action: "ACCEPT", proto: "tcp", dport: "443", enabled: true },
  ]
  await click(button("Refresh"))
  await waitFor(firewallText("0.0.0.0/0"))
  await resizeFirewallViewport(320, 740)
  await click(firstRule)
  const moveMenu = labelled("Move")
  const option = label => `[...document.querySelectorAll('[role=menuitem]')].find(item => item.textContent.trim() === ${JSON.stringify(label)})`
  const openMoveMenu = async () => {
    await evaluate(`(${moveMenu}).focus()`)
    await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 })
    await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 })
  }
  const chooseMoveOption = async label => {
    const item = option(label)
    await waitFor(`Boolean(${item})`)
    await evaluate(`(${item}).focus()`)
    await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 })
    await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 })
  }
  assert.ok(await evaluate(`(() => {
    const bar = (${moveMenu}).parentElement;
    const items = [...bar.querySelectorAll('button')];
    return items.length === 4 && items.every(item => item.offsetTop === items[0].offsetTop &&
      getComputedStyle(item).whiteSpace === 'nowrap' && item.getBoundingClientRect().left >= bar.getBoundingClientRect().left &&
      item.getBoundingClientRect().right <= bar.getBoundingClientRect().right);
  })()`))
  await openMoveMenu()
  await waitFor(`Boolean(${option("Move to end")})`)
  assert.ok(await evaluate(`${option("Move to start")}.hasAttribute('data-disabled') &&
    ${option("Move up")}.hasAttribute('data-disabled') && !${option("Move down")}.hasAttribute('data-disabled')`))
  await chooseMoveOption("Move to end")
  await waitFor(`[...document.querySelectorAll('[role=dialog]')].some(dialog => dialog.textContent.includes('Move from position 1 to 4.'))`)
  assert.equal(firewallWrites.length, 5, "A pending move must not change rules")
  await click(confirm("Cancel"))
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 1`)
  assert.equal(firewallWrites.length, 5)
  await openMoveMenu()
  await chooseMoveOption("Move to end")
  await waitFor(`Boolean(${confirm("Move rule")})`)
  const ruleReads = () => firewallRequests.filter(request => request.vmid === "202" && request.section === "rules").length
  const readsBeforeMove = ruleReads()
  await click(confirm("Move rule"))
  await waitFor(`${confirm("Moving rule…")}?.disabled === true`)
  await waitFor(firewallText("Firewall rule was moved."))
  assert.equal(ruleReads(), readsBeforeMove, "Verified move must render from PATCH without another GET")
  assert.deepEqual(firewallWrites[5], { method: "PATCH", payload: {
    node: "fixture", type: "qemu", revision: "fixture-revision", pos: 0, to: 3,
  } })
  await resizeFirewallViewport(1440, 960)
  const lastGrip = labelled("Drag rule 4 or open move actions")
  await waitFor(`Boolean(${lastGrip})`)
  await click(lastGrip)
  await openMoveMenu()
  await waitFor(`Boolean(${option("Move to start")})`)
  assert.ok(await evaluate(`!${option("Move to start")}.hasAttribute('data-disabled') &&
    ${option("Move to end")}.hasAttribute('data-disabled')`))
  await chooseMoveOption("Move to start")
  await waitFor(`[...document.querySelectorAll('[role=dialog]')].some(dialog => dialog.textContent.includes('Move from position 4 to 1.'))`)
  await click(confirm("Cancel"))
  await waitFor(`document.querySelectorAll('[role=dialog]').length === 1`)
  await evaluate(`(() => {
    const grip = ${lastGrip};
    const target = (${firstRule}).parentElement;
    const dataTransfer = new DataTransfer();
    const clientY = target.getBoundingClientRect().top + 1;
    grip.dispatchEvent(new DragEvent("dragstart", { bubbles: true, dataTransfer }));
    target.dispatchEvent(new DragEvent("dragover", { bubbles: true, dataTransfer, clientY }));
    target.dispatchEvent(new DragEvent("drop", { bubbles: true, dataTransfer, clientY }));
    grip.dispatchEvent(new DragEvent("dragend", { bubbles: true, dataTransfer }));
  })()`)
  await waitFor(`Boolean(${confirm("Move rule")})`)
  assert.equal(firewallWrites.length, 6, "Dragging must open confirmation before writing")
  legacyMoveResponse = true
  await click(confirm("Move rule"))
  await waitFor(firewallText("Firewall rule was moved."))
  assert.deepEqual(firewallWrites[6], { method: "PATCH", payload: {
    node: "fixture", type: "qemu", revision: "fixture-revision-6", pos: 3, to: 0,
  } })
  await waitFor(`Boolean(${lastGrip}) && (${firstRule}).textContent.includes('0.0.0.0/0')`)
  assert.equal(ruleReads(), readsBeforeMove + 1, "Legacy move response must refresh once")
  console.log("Guest firewall rules: move with verified response and no extra GET, cancel, drag and legacy refresh")

  const choose = async (label, text) => {
    const trigger = labelled(label)
    await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const option = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.trim() === ${JSON.stringify(text)})`
    await waitFor(`Boolean(${option})`)
    await click(option)
  }
  const changeField = (label, value) => evaluate(`(() => {
    const input = ${labelled(label)};
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value').set.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await resizeFirewallViewport(320, 740)
  await click(button("Add rule"))
  await waitFor(`Boolean(${labelled("Proxmox macro")})`)
  assert.ok(await evaluate(`(${firewallPanel}).scrollWidth <= (${firewallPanel}).clientWidth + 1`))
  await choose("Protocol", "sctp (132)")
  await changeField("Source port", "1024:2048")
  await changeField("Destination address", "2001:db8::/64")
  await choose("Proxmox macro", "SSH")
  assert.equal(await evaluate(`Boolean(${labelled("Source port")})`), false)
  assert.equal(await evaluate(`${labelled("Protocol")}.disabled`), true)
  await choose("Proxmox macro", "No macro")
  await choose("Protocol", "ipv6-icmp (58)")
  await choose("ICMPv6 type", "packet-too-big")
  await click(button("Add rule"))
  await waitFor(firewallText("The rule was added and enabled."))
  assert.deepEqual(firewallWrites.at(-1).payload.rule, {
    direction: "IN", action: "ACCEPT", protocol: "ipv6-icmp", dport: "", source: "", iface: "", comment: "",
    log: "nolog", macro: "", dest: "2001:db8::/64", sport: "", "icmp-type": "packet-too-big",
  })
  await waitFor(`Boolean(${button("Add rule")})`)
  await click(firstRule)
  await click(button("Edit"))
  await waitFor(`Boolean(${labelled("ICMPv6 type")})`)
  assert.equal(await evaluate(`${labelled("ICMPv6 type")}.textContent`), "packet-too-big")
  await choose("Protocol", "Any protocol")
  assert.equal(await evaluate(`Boolean(${labelled("ICMPv6 type")})`), false)
  assert.equal(await evaluate(`${labelled("Destination address")}.value`), "2001:db8::/64")
  await click(saveRule)
  await waitFor(firewallText("Rule changes were saved."))
  assert.equal(firewallWrites.at(-1).payload.rule.protocol, "")
  assert.equal(firewallWrites.at(-1).payload.rule["icmp-type"], "")
  assert.equal(firewallWrites.at(-1).payload.rule.dest, "2001:db8::/64")

  const chooseReference = async (field, label) => {
    const trigger = labelled(`Choose an alias or IP set for ${field}`)
    await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const menu = `document.getElementById((${trigger}).getAttribute('aria-controls'))`
    await waitFor(`(${menu})?.getAttribute('data-state') === 'open'`)
    const item = `[...(${menu}).querySelectorAll('[role=menuitem]')].find(el =>
      el.textContent.includes('shared') && el.textContent.includes(${JSON.stringify(label)}))`
    await waitFor(`Boolean(${item})`)
    await click(item)
    await waitFor(`(${trigger}).getAttribute('aria-expanded') === 'false'`)
  }
  await waitFor(`Boolean(${button("Edit")})`)
  await click(button("Edit"))
  await waitFor(`Boolean(${labelled("Source address")})`)
  await chooseReference("Source address", "Alias · This guest")
  assert.equal(await evaluate(`${labelled("Source address")}.value`), "guest/shared")
  await chooseReference("Destination address", "IP set · Datacenter")
  assert.equal(await evaluate(`${labelled("Source address")}.value`), "guest/shared")
  assert.equal(await evaluate(`${labelled("Destination address")}.value`), "+dc/shared")
  await click(saveRule)
  await waitFor(firewallText("Rule changes were saved."))
  assert.equal(firewallWrites.at(-1).payload.rule.source, "guest/shared")
  assert.equal(firewallWrites.at(-1).payload.rule.dest, "+dc/shared")
  await waitFor(`Boolean(${button("Edit")})`)
  await click(button("Edit"))
  await waitFor(`Boolean(${labelled("Source address")})`)
  assert.equal(await evaluate(`${labelled("Source address")}.value`), "guest/shared")
  await chooseReference("Source address", "Alias · Datacenter")
  removedAddressReference = "dc/shared"
  await click(saveRule)
  await waitFor(firewallText("The selected alias or IP set is no longer available."))
  assert.equal(await evaluate(`${labelled("Destination address")}.value`), "+dc/shared")
  await changeField("Source address", "192.0.2.0/24")
  await waitFor(`!${saveRule}.disabled`)
  await click(saveRule)
  await waitFor(firewallText("Rule changes were saved."))
  assert.equal(firewallWrites.at(-1).payload.rule.source, "192.0.2.0/24")
  assert.equal(firewallWrites.at(-1).payload.rule.dest, "+dc/shared")
  await resizeFirewallViewport(1440, 960)
  console.log("Guest firewall editor: native protocol and macro selection, ports, ICMPv6, any protocol and 320 px layout")
  console.log("Guest firewall address picker: duplicate scopes, stored references and manual recovery")
  await verifyGuestFirewallObjects()
  await verifyGuestSecurityGroup("qemu")

  firewallEditor = false
  firewallRulesReply = 403
  await click(button("Refresh"))
  await waitFor(firewallText("You do not have permission"))
  assert.equal(await evaluate(firewallText("0.0.0.0/0")), false)
  firewallRulesReply = 200
  await openFirewallSection("Logs")
  await waitFor(firewallText("No firewall events recorded yet."))
  await waitFor(firewallText("Default policies do not log."))
  assert.deepEqual(await firewallGeometry(), geometry)
  assert.equal(await evaluate(firewallText("Proxmox matches records by VMID.")), false)
  const lateLog = await expireFirewallRead("log", 35, () => click(button("Refresh")))
  assert.ok(await evaluate(firewallText("Showing the last successful reading.")))
  firewallLogReply = 502
  await click(button("Refresh"))
  await waitFor(firewallText("Could not read firewall data from Proxmox."))
  await waitFor(firewallText("Showing the last successful reading."))
  firewallLogReply = 200
  firewallHasLogs = true
  await click(button("Refresh"))
  await waitFor(firewallText("DROP firewall sample 70"))
  await lateLog()
  assert.ok(await evaluate(firewallText("Proxmox matches records by VMID.")))
  const levelFilter = `[...document.querySelectorAll('button[aria-haspopup=menu]')].find(item => item.textContent.startsWith('Filter by log level'))`
  const logLevelOption = label => `[...document.querySelectorAll('[role=menuitemcheckbox]')].find(item => item.textContent.trim() === ${JSON.stringify(label)})`
  const logRow = number => `[...(${firewallPanel}).querySelectorAll('pre span')].some(item => item.textContent.trim().endsWith('sample ' + ${number}))`
  await evaluate(`(${levelFilter}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
  await waitFor(`Boolean(${logLevelOption("warning")})`)
  await click(logLevelOption("warning"))
  await waitFor(`${logRow(1)} && !${logRow(2)} && !${logRow(3)}`)
  await click(logLevelOption("info"))
  await waitFor(`${logRow(1)} && ${logRow(2)} && !${logRow(3)}`)
  await click(logLevelOption("warning"))
  await click(logLevelOption("info"))
  await click(logLevelOption("debug"))
  await waitFor(firewallText("No records match the selected levels."))
  const allLevels = `[...document.querySelectorAll('[role=menuitem]')].find(item => item.textContent.trim() === 'All levels')`
  await click(allLevels)
  await waitFor(`${logRow(1)} && ${logRow(2)} && ${logRow(3)}`)
  assert.ok(await evaluate(`(() => {
    const panel = ${firewallPanel};
    const list = panel.querySelector('pre');
    const scroll = panel.parentElement;
    const tabTop = ${firewallDialog}.querySelector('[role=tablist]').getBoundingClientRect().top;
    scroll.scrollTop = scroll.scrollHeight;
    return scroll.scrollTop > 0 && list.scrollHeight === list.clientHeight
      && ${firewallDialog}.querySelector('[role=tablist]').getBoundingClientRect().top === tabTop;
  })()`))
  await openFirewallSection("Overview")
  await waitFor(firewallText("Firewall on some interfaces"))
  assert.equal(await evaluate(`(${firewallPanel}).parentElement.scrollTop`), 0)
  firewallHasLogs = false
  await openGuestDetailTab("Backups")
  assert.deepEqual(await guestDetailFrame(), vmFrame)
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)

  await resizeFirewallViewport(1692, 1420)
  await click(labelled("View details for demo-container-with-a-long-name"))
  await waitFor(`Boolean(${labelled("Firewall")})`)
  await waitFor(`${firewallDialog}.getAnimations().length === 0`)
  const lxcFrame = await guestDetailFrame()
  for (const tab of ["App", "Updates", "Backups", "Firewall", "Status"]) {
    await openGuestDetailTab(tab)
    assert.deepEqual(await guestDetailFrame(), lxcFrame, `LXC detail frame changed on ${tab}`)
  }
  await openGuestDetailTab("Firewall")
  groupRuleEditor = true
  await openFirewallSection("Rules")
  await verifyGuestSecurityGroup("lxc")
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  fixtureLxcRules.length = 0
  await resizeFirewallViewport(1440, 960)
  console.log("Guest detail: stable dialog, header, main tabs, content and footer across VM and LXC sections")
}

async function verifyInfrastructure(allowed) {
  const trigger = `[...document.querySelectorAll('button[aria-haspopup="menu"]')].find(el => el.getClientRects().length && el.textContent.includes("Node:"))`
  const item = `[...document.querySelectorAll('[role=menuitem]')].find(el => el.textContent.trim() === 'Infrastructure')`
  const escape = () => send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  const before = infrastructureReads
  await waitFor(`Boolean(${trigger})`)
  await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))`)
  await waitFor(`document.querySelector('[role=menu]')?.textContent.includes('No other nodes yet')`)
  assert.equal(await evaluate(`Boolean(${item})`), allowed)
  assert.equal(infrastructureReads, before)
  if (!allowed) {
    await escape()
    await waitFor("!document.querySelector('[role=menu]')")
    return
  }

  const dialog = "document.querySelector('[role=dialog]')"
  const row = name => `[...${dialog}?.querySelectorAll('li') ?? []].find(el => el.querySelector('strong')?.textContent === ${JSON.stringify(name)})?.textContent`
  const refresh = `[...${dialog}.querySelectorAll('button')].find(el => el.textContent.trim() === 'Refresh')`
  const source = labelled("Infrastructure source")
  const search = labelled("Search by node, name, type or ID")
  // Hold just the first (local) read. Deliver its obsolete permission to
  // read west even if the request times out or the dialog closes.
  const stallOverview = async (target, expire = true) => {
    await evaluate(`(() => {
      const read = window.fetch, timer = window.setTimeout
      const old = window.oldOverview = {}
      window.setTimeout = (fn, ms, ...args) => timer(fn, ${expire} && ms === 12000 ? 50 : ms, ...args)
      window.fetch = (url, options) => {
        if (!String(url).endsWith('/api/monitor-links/infrastructure')) return read(url, options)
        window.fetch = read
        window.setTimeout = timer
        old.signal = options.signal
        return new Promise(resolve => {
          old.finish = () => resolve(Response.json({version: 1, sampledAt: 1, peers: ['west'], nodes: [], guests: []}))
        })
      }
    })()`)
    await click(target)
    await waitFor("Boolean(window.oldOverview.finish)")
    if (expire) {
      await waitFor(`${dialog}?.textContent.includes("Could not load the node list.")`)
      assert.equal(await evaluate(`${refresh}.disabled`), false)
      assert.equal(await evaluate(`Boolean(${search})`), false)
    }
  }
  const deliverLate = async () => {
    assert.equal(await evaluate("window.oldOverview.signal.aborted"), true)
    await evaluate(`window.oldOverview.finish(); delete window.oldOverview
      new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))`, { awaitPromise: true })
  }
  if (isAdmin) {
    await stallOverview(item)
    await deliverLate()
    assert.equal(await evaluate(`Boolean(${search})`), false)
    assert.deepEqual(peerReads, [])
    await click(refresh)
  } else await click(item)
  await waitFor(`Boolean(${search})`)
  if (!isAdmin) {
    await waitFor(`${dialog}.textContent.includes("No matches")`)
    // This viewer can only read a remote Monitor whose alias is literally "local".
    await evaluate(`${source}.dispatchEvent(new KeyboardEvent("keydown", {key:"Enter",bubbles:true}))`)
    await waitFor("document.querySelectorAll('[role=option]').length === 2")
    assert.deepEqual(await evaluate("[...document.querySelectorAll('[role=option]')].map(el => el.textContent)"), ["All sources", "local"])
    await escape()
    await waitFor("!document.querySelector('[role=option]')")
    assert.equal(await evaluate(`Boolean(${dialog}.querySelector("details,[role=checkbox],[type=password],[role=alert]"))`), false)
    await stallOverview(refresh, false)
    await escape()
    await waitFor(`!${dialog}`)
    await deliverLate()
    return
  }
  assert.equal(await evaluate(`Boolean(${source})`), false)
  const summary = `${dialog}.querySelector('div[role=status]')?.textContent`
  assert.match(await evaluate(summary), /Local PVE · Online 2\/3.*Highest node CPU 15% · RAM 2 \/ 12 GiB.*Offline or unknown · node-c/)
  assert.match(await evaluate(row("node-a")), /CPU 15%.*RAM 2 \/ 8 GiB/)
  assert.match(await evaluate(row("node-c")), /offline.*CPU —.*RAM — \/ — GiB/i)
  assert.match(await evaluate(row("demo-cloud")), /node-a.*OCI 811/)
  assert.match(await evaluate(row("demo-build")), /VM 822/)
  for (const term of ["OCI", "811", "ClOuD", "node-a"]) {
    await evaluate(`(() => {
      const field = ${search}
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(field, ${JSON.stringify(term)})
      field.dispatchEvent(new Event('input', { bubbles: true }))
    })()`)
    await waitFor(`${row("demo-cloud")} && !${row("demo-build")}`)
  }
  infrastructureState = "migrated"
  await click(refresh)
  await waitFor(`${dialog}?.textContent.includes("No matches")`)
  assert.match(await evaluate(summary), /Highest node CPU — · RAM —/)
  assert.equal(await evaluate(`(${search}).value`), "node-a")
  await evaluate(`(${search}).focus(); (${search}).select()`)
  await send("Input.insertText", { text: "811" })
  await waitFor(`${row("demo-cloud")}?.includes("node-b")`)
  infrastructureState = "paired"
  await click(refresh)
  await waitFor(`${row("remote-cloud")}?.includes("west / node-b") && ${row("demo-cloud")}?.includes("node-b")`)
  await waitFor(`${dialog}?.textContent.includes("missing · No response")`)
  await waitFor(`${dialog}?.textContent.includes("Remote Monitors reporting · 2/4")`)
  assert.match(await evaluate(summary), /RAM 2 \/ 12 GiB.*west · Online 1\/1.*Highest node CPU 0% · RAM 0 \/ 4 GiB/)
  assert.doesNotMatch(await evaluate(summary), /inventory|missing|empty/)
  const sourceLine = alias => `[...${dialog}.querySelectorAll('p')].find(el => el.textContent.startsWith(${JSON.stringify(alias + " · ")}))?.textContent`
  await waitFor(`${sourceLine("empty")}?.includes("Incomplete inventory")`)
  assert.deepEqual(await evaluate(`[...${dialog}.querySelectorAll('a')].map(a => [a.href, a.target, a.rel])`),
    [["https://west.test/", "_blank", "noopener noreferrer"]])
  assert.match(await evaluate(sourceLine("west")), /1 minute ago/)
  assert.match(await evaluate(sourceLine("empty")), /Incomplete inventory/)
  assert.match(await evaluate(sourceLine("inventory")), /VM and LXC inventory/)
  assert.doesNotMatch(await evaluate(sourceLine("inventory")), /Incomplete inventory/)
  // Same VMID on two hosts. A scope switch must not reuse a remote
  // snapshot, contact unrelated peers, or lose the current inventory search.
  const choose = async name => {
    await waitFor(`Boolean(${source})`)
    await evaluate(`${source}.dispatchEvent(new KeyboardEvent("keydown", {key:"Enter",bubbles:true}))`)
    const option = `[...document.querySelectorAll('[role=option]')].find(el => el.textContent === ${JSON.stringify(name)})`
    await waitFor(`Boolean(${option})`)
    await click(option)
    await waitFor("!document.querySelector('[role=option]')")
  }
  peerReads.length = 0
  await choose("Local PVE")
  await waitFor(`${row("demo-cloud")} && !${row("remote-cloud")}`)
  assert.equal(await evaluate(`(${search}).value`), "811")
  assert.deepEqual(peerReads, [])
  await choose("west")
  await waitFor(`${row("remote-cloud")} && !${row("demo-cloud")}`)
  assert.doesNotMatch(await evaluate(summary), /Local PVE|node-c/)
  assert.deepEqual(peerReads, ["west"])
  assert.ok(!await evaluate(row("node-b")))
  assert.ok(await evaluate(row("west / node-b")))
  let resume
  holdWest = new Promise(resolve => { resume = resolve })
  await click(refresh)
  await waitFor(`${sourceLine("west")}?.includes("Checking")`)
  for (let i = 0; i < 100 && peerReads.length < 2; i++) await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(peerReads.length, 2)
  await choose("Local PVE")
  await waitFor(`Boolean(${row("demo-cloud")})`)
  resume()
  holdWest = undefined
  assert.ok(!await evaluate(row("remote-cloud")))
  await choose("west")
  await waitFor(`Boolean(${row("remote-cloud")})`)
  await stallOverview(refresh)
  assert.ok(!await evaluate(row("remote-cloud")))
  infrastructureState = "partial"
  await click(refresh)
  await waitFor(`${dialog}.textContent.includes("Source unavailable")`)
  await deliverLate()
  assert.ok(await evaluate(`${dialog}.textContent.includes("Source unavailable")`))
  assert.ok(!await evaluate(row("demo-cloud")))
  assert.ok(!await evaluate(row("remote-cloud")))
  assert.deepEqual(peerReads, ["west", "west", "west"])
  await choose("All sources")
  await waitFor(`${dialog}?.textContent.includes("Incomplete inventory") && ${row("demo-cloud")}`)
  assert.ok(!await evaluate(row("node-a")))
  assert.ok(!await evaluate(row("remote-cloud")))
  infrastructureState = "failed"
  await click(refresh)
  await waitFor(`${dialog}?.textContent.includes("Could not load the node list.")`)
  assert.ok(!await evaluate(row("demo-cloud")))
  infrastructureState = "initial"
  await click(refresh)
  await waitFor(`${row("demo-cloud")}?.includes("node-a")`)
  const details = `${dialog}?.querySelector("details")`
  const expand = async () => {
    await waitFor(`Boolean(${details}?.querySelector("summary"))`)
    await click(`${details}.querySelector("summary")`)
    await waitFor(`${details}.open`)
  }
  const action = label => `[...${details}?.querySelectorAll('button') ?? []].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const change = (label, value) => evaluate(`(() => {
    const field = ${details}.querySelector('[aria-label="' + ${JSON.stringify(label)} + '"]')
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value").set.call(field, ${JSON.stringify(value)})
    field.dispatchEvent(new Event("input", { bubbles: true }))
  })()`)
  const choosePairOption = async (label, choice) => {
    await evaluate(`(${labelled(label)}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const item = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.trim() === ${JSON.stringify(choice)})`
    await waitFor(`Boolean(${item})`)
    await click(item)
    await waitFor(`!${labelled(label)}.getAttribute('data-state').includes('open')`)
  }
  await expand()
  await change("Name", "bad/name")
  assert.equal(await evaluate(`${action("Create code")}.disabled`), true)
  const readers = `${details}.querySelector('[role=checkbox]')`
  assert.equal(await evaluate(`${readers}.getAttribute('aria-checked')`), "false")
  await click(readers)
  await change("Name", "east")
  await choosePairOption("Shared data", "VM and LXC inventory")
  const reads = infrastructureReads
  await click(action("Create code"))
  await waitFor(`${refresh}.disabled`)
  await escape()
  assert.equal(await evaluate(`Boolean(${dialog})`), true)
  finishIssue()
  await waitFor(`${dialog}.querySelector("code")?.textContent === "a".repeat(64)`)
  assert.equal(infrastructureReads, reads)
  assert.equal(await evaluate(`${refresh}.disabled`), true)
  await click(`${dialog}.querySelector("code").parentElement.querySelector("button")`)
  await expand()
  assert.equal(await evaluate(`${dialog}.textContent.includes("a".repeat(64))`), false)
  assert.equal(await evaluate(`${details}.textContent.includes("east · VM and LXC inventory · Also allow signed-in viewers within their permitted areas · Pending")`), true)
  await choosePairOption("Select Monitor", "west")
  await change("Pairing code", "b".repeat(64))
  await click(action("Pair"))
  await waitFor(`${details}.textContent.includes("Could not confirm the change")`)
  assert.ok(!await evaluate(`${dialog}.textContent.includes("private error")`))
  assert.equal(await evaluate(`${details}.querySelector("input[type=password]").value`), "")
  await change("Pairing code", "c".repeat(64))
  await click(action("Pair"))
  await waitFor(`Boolean(${action("Unlink")})`)
  await expand()
  await evaluate("window.confirm = () => false")
  await click(action("Unlink"))
  await click(action("Revoke"))
  assert.deepEqual(pairingWrites, ["issue", "pair", "pair"])
  await evaluate("window.confirm = () => true")
  await click(action("Unlink"))
  await waitFor(`Boolean(${action("Pair")})`)
  await expand()
  pairingFixture.canIssue = false
  await click(action("Revoke"))
  await waitFor(`Boolean(${action("Pair")}) && !${action("Revoke")}`)
  assert.deepEqual(pairingWrites, ["issue", "pair", "pair", "unlink", "revoke"])
  assert.equal(await evaluate(`Boolean(${action("Create code")})`), false)
  assert.equal(await evaluate(`["a","b","c"].some(c => JSON.stringify([localStorage,sessionStorage]).includes(c.repeat(64)))`), false)
  await evaluate("delete window.confirm")
  await escape()
  await waitFor(`!${dialog}`)
  console.log("Infrastructure: node metrics, per-source requests, late responses, migration, partial snapshot, failure and retry")
}

async function setFirewallAccessMode(mode) {
  accessMode = mode
  isAdmin = mode !== "read_only"
  await evaluate(mode === "password"
    ? 'sessionStorage.removeItem("fixture-firewall-no-token"); localStorage.setItem("proxmenux-auth-token", "fixture")'
    : 'sessionStorage.setItem("fixture-firewall-no-token", "true"); localStorage.removeItem("proxmenux-auth-token")')
  await send("Page.reload")
  await openInventory()
  assert.equal(await evaluate('localStorage.getItem("proxmenux-auth-token")'), mode === "password" ? "fixture" : null)
}

async function verifyReadOnlyGuestFirewall() {
  const writes = [firewallWrites.length, guestObjectWrites.length, firewallSettingsWrites.length]
  firewallEditor = firewallSettingsEditor = groupRuleEditor = true
  for (const [guest, vmid] of [["demo-running-vm", "202"], ["demo-container-with-a-long-name", "100"]]) {
    await click(labelled(`View details for ${guest}`))
    await waitFor(`Boolean(${labelled("Firewall")})`)
    if (vmid === "202") assert.equal(await evaluate(`Boolean(${firewallDialog}.querySelector('[aria-label="Updates"]'))`), false)
    await click(labelled("Firewall"))
    await waitFor(firewallText("net0"))
    assert.equal(await evaluate(firewallText("Configure firewall")), false)
    await openFirewallSection("Rules")
    await waitFor(vmid === "202" ? `Boolean((${firewallPanel}).querySelector("ol li"))`
      : firewallText("This guest has no firewall rules of its own."))
    for (const text of ["Add rule", "Add group rule", "Aliases and IP sets"]) {
      assert.equal(await evaluate(firewallText(text)), false)
    }
    if (vmid === "202") {
      await click(`(${firewallPanel}).querySelector('ol li button[aria-expanded]')`)
      assert.equal(await evaluate(`Boolean((${firewallPanel}).querySelector('[aria-label="Edit"]'))`), false)
    }
    await openFirewallSection("Logs")
    await waitFor(firewallText("No firewall events recorded yet."))
    await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
    await waitFor(`!${firewallDialog}`)
  }
  firewallEditor = firewallSettingsEditor = groupRuleEditor = false
  assert.deepEqual([firewallWrites.length, guestObjectWrites.length, firewallSettingsWrites.length], writes)
  console.log("Guest firewall: read-only views with no management controls for VM and LXC")
}

async function verifyGuestSecurityGroup(type) {
  const button = label => `[...${firewallDialog}.querySelectorAll('button')].find(el=>el.textContent.trim()===${JSON.stringify(label)})`
  const trigger = labelled("Security group")
  const chooseGroup = async name => {
    await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const option = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.trim() === ${JSON.stringify(name)})`
    await waitFor(`Boolean(${option})`)
    await click(option)
  }
  groupRuleEditor = true
  await waitFor(`Boolean(${button("Refresh")}) && !${button("Refresh")}.disabled`)
  await click(button("Refresh"))
  await waitFor(`Boolean(${button("Add group rule")})`)
  await resizeFirewallViewport(320, 740)
  fixtureSecurityGroups = []
  await click(button("Add group rule"))
  await waitFor(firewallText("No security groups are defined in the datacenter."))
  assert.equal(await evaluate(`${button("Add rule")}.disabled`), true)
  await click(button("Cancel"))
  fixtureSecurityGroups = ["web-access", "admin-net"]
  await click(button("Add group rule"))
  await waitFor(`Boolean(${trigger}) && !${trigger}.disabled`)
  assert.ok(await evaluate(`(${firewallPanel}).scrollWidth <= (${firewallPanel}).clientWidth + 1`))
  assert.equal(await evaluate(`Boolean(${labelled("Protocol")})`), false)
  await chooseGroup("web-access")
  const enable = `(${firewallPanel}).querySelector('input[type=checkbox]')`
  assert.equal(await evaluate(`${enable}.checked`), false)
  if (type === "lxc") await click(enable)
  await click(button("Add rule"))
  await waitFor(firewallText(type === "lxc" ? "The rule was added and enabled." : "Disabled group rule added."))
  assert.deepEqual(firewallWrites.at(-1), { method: "POST", payload: {
    node: "fixture", type, revision: fixtureRuleRevision, enabled: type === "lxc",
    rule: { direction: "GROUP", action: "web-access", iface: "", comment: "" },
  } })
  await waitFor(`Boolean(${button("Add group rule")})`)
  const first = `(${firewallPanel}).querySelector('ol li button[aria-expanded]')`
  await click(first)
  await click(button("Edit"))
  await waitFor(`Boolean(${trigger}) && ${trigger}.textContent === 'web-access'`)
  assert.equal(await evaluate(`${button("Save changes")}.disabled`), true)
  await chooseGroup("admin-net")
  if (type === "qemu") {
    fixtureSecurityGroups = ["web-access"]
    await click(button("Save changes"))
    await waitFor(firewallText("The selected security group is no longer available."))
    await waitFor(firewallText("The group admin-net is no longer available."))
    assert.equal(await evaluate(`${button("Save changes")}.disabled`), true)
    fixtureSecurityGroups = ["web-access", "admin-net"]
    await click(button("Cancel"))
    await click(button("Edit"))
    await waitFor(`Boolean(${trigger}) && ${trigger}.textContent === 'web-access'`)
    await chooseGroup("admin-net")
  }
  await click(button("Save changes"))
  await waitFor(firewallText("Rule changes were saved."))
  assert.deepEqual(firewallWrites.at(-1), { method: "PUT", payload: {
    node: "fixture", type, revision: fixtureRuleRevision, pos: 0,
    rule: { direction: "GROUP", action: "admin-net", iface: "", comment: "" },
  } })
  await waitFor(`(${first}).textContent.includes('admin-net') && (${first}).textContent.includes('${type === "lxc" ? "Enabled" : "Disabled"}')`)
  groupRuleEditor = false
  await resizeFirewallViewport(1440, 960)
  console.log(`Guest firewall security group rule: create and edit for ${type} at 320 px`)
}

async function verifyGuestFirewallObjects() {
  const dialog = "[...document.querySelectorAll('[role=dialog]')].at(-1)"
  const button = (label, scope = dialog) =>
    `[...(${scope}).querySelectorAll('button')].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const fill = (id, value) => evaluate(`(() => {
    const input = document.getElementById(${JSON.stringify(id)});
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value').set.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event('input',{bubbles:true}));
  })()`)
  const open = button("Aliases and IP sets", firewallDialog)
  await waitFor(`Boolean(${open})`)
  const lateObjects = await expireFirewallRead("objects", 55, () => click(open))
  await click(button("Refresh"))
  await waitFor(`Boolean(${button("Add alias")})`)
  await lateObjects()
  await resizeFirewallViewport(320, 740)
  await waitFor(`${dialog}.getAnimations().length === 0`)
  assert.ok(await evaluate(`${dialog}.scrollWidth <= ${dialog}.clientWidth + 1`))
  const submit = async (label, expectedLength, scope) => {
    await click(button(label, scope))
    await waitFor(`(${dialog}).textContent.includes("Firewall objects were updated.") && !(${dialog}).querySelector("form")`)
    assert.equal(guestObjectWrites.length, expectedLength)
  }
  await click(button("Add alias"))
  await fill("guest-firewall-object-name", "local-v6")
  await fill("guest-firewall-object-address", "2001:db8::8")
  await submit("Save", 1)
  await click(button("Add IP set"))
  await fill("guest-firewall-object-name", "lab-allowed")
  await submit("Save", 2)
  await click(button("lab-allowed"))
  await waitFor(`Boolean(${button("Add entry")})`)
  await click(button("Add entry"))
  await fill("guest-firewall-object-address", "192.0.2.0/24")
  await submit("Save", 3)
  const entryRow = `[...(${dialog}).querySelectorAll('li')].find(row => row.textContent.includes('192.0.2.0/24'))`
  await click(button("Edit", entryRow))
  assert.equal(await evaluate("document.getElementById('guest-firewall-object-address').readOnly"), true)
  await click(`(${dialog}).querySelector('input[type=checkbox]')`)
  await submit("Save", 4)
  assert.deepEqual(guestObjectWrites.at(-1).data, { cidr: "192.0.2.0/24", comment: "", nomatch: true })
  await click(button("Remove", entryRow))
  await waitFor(`(${dialog}).textContent.includes('Remove 192.0.2.0/24?')`)
  await submit("Remove", 5, `(${dialog}).querySelector("form")`)
  assert.deepEqual(guestObjects.entries, [])
  await click(button("Close"))
  await waitFor(`!document.querySelector('input[id^=guest-firewall-object]') && ![...document.querySelectorAll('[role=dialog] h2')].some(title => title.textContent === 'Aliases and IP sets')`)
  await resizeFirewallViewport(1440, 960)
  console.log("Guest firewall objects: alias, IP set and entry management at 320 px")
}

async function verifyGuestFirewallSettings() {
  firewallSettingsEditor = true
  const settings = "[...document.querySelectorAll('[role=dialog]')].at(-1)"
  const title = label => `${settings}?.querySelector('h2')?.textContent === ${JSON.stringify(label)}`
  const button = (label, dialog = firewallDialog) =>
    `[...${dialog}.querySelectorAll('button')].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const switches = `${settings}.querySelectorAll('[role=switch]')`
  const switchStates = `[...${switches}].map(control => [control.getAttribute('aria-checked'), control.previousElementSibling.textContent.trim()])`
  await click(labelled("View details for demo-container-with-a-long-name"))
  await click(labelled("Firewall"))
  await waitFor(firewallText("No network interfaces are configured."))
  assert.equal(await evaluate(`Boolean(${button("Add network interface")})`), false)
  assert.deepEqual(firewallSettingsRequests, [])
  const lateSettings = await expireFirewallRead("settings", 55, () => click(button("Configure firewall")))
  await click(button("Refresh", settings))
  await waitFor(title("Configure firewall"))
  await waitFor(`Boolean(${settings}?.querySelector('[role=switch]'))`)
  await lateSettings()
  assert.equal(await evaluate(`${button("Save", settings)}.disabled`), true)
  await click(`${settings}.querySelector('[role=switch]')`)
  assert.deepEqual(await evaluate(switchStates), [["true", "On"]])
  assert.equal(await evaluate(`Boolean(${button("Add network interface", settings)})`), false)
  assert.deepEqual(firewallSettingsWrites, [])
  assert.ok(await evaluate(`${button("Save", settings)}.classList.contains("border-green-500/30")`))
  await click(button("Save", settings))
  await waitFor(firewallText("Firewall settings saved."))
  const shownAt = Date.now()
  const missing = "This guest has no active network interface"
  await waitFor(firewallText(missing))
  assert.deepEqual(firewallSettingsWrites[0], { node: "fixture", type: "lxc", revision: "settings-revision",
    options: { enabled: true }, interfaces: {} })
  await waitFor(`!(${firewallText("Firewall settings saved.")})`)
  assert.ok(Date.now() - shownAt < 4000, "Settings confirmation should clear after 2.5 seconds")
  await openFirewallSection("Rules")
  await waitFor(firewallText(missing))
  await openFirewallSection("Logs")
  await waitFor(firewallText("No firewall events recorded yet."))
  await waitFor(firewallText(missing))
  assert.equal(await evaluate(firewallText("Default policies do not log.")), false)
  await openFirewallSection("Overview")

  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  firewallSettingsHasInterface = true
  await click(labelled("View details for demo-container-with-a-long-name"))
  await click(labelled("Firewall"))
  await waitFor(firewallText("net0"))
  await resizeFirewallViewport(320, 740)
  assert.equal(await evaluate(`Boolean(${button("Add network interface")})`), false)
  await click(button("Configure firewall"))
  await waitFor(title("Configure firewall"))
  await waitFor(`${switches}.length === 2`)
  await waitFor(`${settings}.getAnimations().length === 0`)
  assert.ok(await evaluate(`(() => {
    const dialog = ${settings};
    const box = dialog.getBoundingClientRect();
    return box.left >= 0 && box.right <= innerWidth && dialog.scrollWidth <= dialog.clientWidth + 1;
  })()`))
  assert.equal(await evaluate(`Boolean(${button("Add network interface", settings)})`), false)
  assert.deepEqual(await evaluate(switchStates), [["true", "On"], ["false", "Off"]])
  assert.deepEqual(await evaluate(`[...${switches}].map(control => getComputedStyle(control).backgroundColor)`), wizardSwitchColors)
  assert.ok(await evaluate(`${settings}.textContent.includes("Pending change")`))
  await click(`${switches}[1]`)
  await waitFor(`${switches}[1]?.getAttribute("aria-checked") === "true"`)
  await click(button("Save", settings))
  await waitFor(firewallText("Changes to net0 are pending."))
  assert.deepEqual(firewallSettingsWrites[1], { node: "fixture", type: "lxc", revision: "settings-revision",
    options: {}, interfaces: { net0: true } })
  assert.deepEqual(firewallSettingsRequests, [null, null])
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  await verifyFirewallOptionOverrides("demo-container-with-a-long-name", "lxc")
  await verifyFirewallOptionOverrides("demo-running-vm", "qemu")
  await resizeFirewallViewport(1440, 960)
  firewallSettingsEditor = false
  console.log("Guest firewall settings: no interface creation controls, existing switch, pending interface and save feedback")
}

async function verifyFirewallOptionOverrides(guest, type) {
  const dialog = "[...document.querySelectorAll('[role=dialog]')].at(-1)"
  const button = (label, scope = firewallDialog) =>
    `[...${scope}.querySelectorAll('button')].find(item => item.textContent.trim() === ${JSON.stringify(label)})`
  const open = async () => {
    await waitFor(`Boolean(${button("Configure firewall")})`)
    await click(button("Configure firewall"))
    await waitFor(`Boolean(${labelled("DHCP")})`)
  }
  const choose = async (label, value) => {
    const trigger = labelled(label)
    await evaluate(`(${trigger}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
    const option = `[...document.querySelectorAll('[role=option]')].find(item => item.textContent.trim() === ${JSON.stringify(value)})`
    await waitFor(`Boolean(${option})`)
    await click(option)
  }
  const save = async expected => {
    await click(button("Save", dialog))
    await waitFor(firewallText("Firewall settings saved."))
    assert.deepEqual(firewallSettingsWrites.at(-1), {
      node: "fixture", type, revision: "settings-revision", options: expected, interfaces: {},
    })
  }
  const expectValue = async (label, value) => waitFor(`(${labelled(label)})?.textContent === ${JSON.stringify(value)}`)
  await click(labelled(`View details for ${guest}`))
  await click(labelled("Firewall"))
  await open()
  await waitFor(`${dialog}.getAnimations().length === 0`)
  assert.ok(await evaluate(`innerWidth === 320 && ${dialog}.scrollWidth <= ${dialog}.clientWidth + 1`))
  assert.equal(await evaluate(`${button("Save", dialog)}.disabled`), true)
  await expectValue("DHCP", "Default (On)")
  await expectValue("IPv6 neighbor discovery (NDP)", "On")
  await expectValue("Send IPv6 router advertisements", "Off")
  await expectValue("MAC address filter", "Default (On)")
  await expectValue("Default IP address filters", "Default (Off)")
  // An explicit choice can match its default. Reverting the draft is a no-op.
  const writes = firewallSettingsWrites.length
  await choose("DHCP", "On")
  assert.equal(await evaluate(`${button("Save", dialog)}.disabled`), false)
  await choose("DHCP", "Default (On)")
  assert.equal(await evaluate(`${button("Save", dialog)}.disabled`), true)
  assert.equal(firewallSettingsWrites.length, writes)
  await choose("Send IPv6 router advertisements", "Default (Off)")
  await expectValue("Send IPv6 router advertisements", "Default (Off)")
  await choose("DHCP", "Off")
  await choose("IPv6 neighbor discovery (NDP)", "Default (On)")
  await choose("Send IPv6 router advertisements", "On")
  await choose("MAC address filter", "On")
  await choose("Default IP address filters", "Off")
  await save({ dhcp: false, ndp: null, radv: true, macfilter: true, ipfilter: false })
  await open()
  await expectValue("DHCP", "Off")
  await expectValue("IPv6 neighbor discovery (NDP)", "Default (On)")
  await expectValue("Default IP address filters", "Off")
  await choose("DHCP", "Default (On)")
  await choose("MAC address filter", "Default (On)")
  await save({ dhcp: null, macfilter: null })
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${firewallDialog}`)
  console.log(`Guest firewall settings: default and explicit option overrides for ${type} at 320 px`)
}

async function verifyPlainLxcWizard() {
  const button = (label, scope = "document") =>
    `[...${scope}.querySelectorAll('button')].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const dialog = "document.querySelector('[role=dialog]')"
  const control = (label, selector) =>
    `[...${dialog}.querySelectorAll('label')].find(el => el.firstElementChild?.textContent === ${JSON.stringify(label)})?.querySelector('${selector}')`
  async function fill(label, selector, value) {
    await evaluate(`(() => {
      const input = ${control(label, selector)};
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value').set.call(input, ${JSON.stringify(value)});
      input.dispatchEvent(new Event(input.tagName === 'SELECT' ? 'change' : 'input', {bubbles:true}));
    })()`)
  }
  async function advance(label) {
    const next = button(label, dialog)
    await waitFor(`Boolean(${next})`)
    await click(next)
  }
  async function assertDialogFits() {
    assert.ok(await evaluate(`(() => {
      const panel = ${dialog}; const bounds = panel.getBoundingClientRect();
      return bounds.left >= 0 && bounds.right <= innerWidth && panel.scrollWidth <= panel.clientWidth + 1;
    })()`))
  }
  for (const submit of [false, true]) {
    if (submit) {
      await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 812, deviceScaleFactor: 1, mobile: true })
      await waitFor("innerWidth === 390")
    }
    await click(button("Create LXC"))
    await waitFor(`Boolean(${dialog} && ${control("System template", "select")})`)
    await assertDialogFits()
    if (!submit) {
      wizardSwitchColors = await evaluate(`["true", "false"].map(state =>
        getComputedStyle(${dialog}.querySelector('[role=switch][aria-checked=' + state + ']')).backgroundColor)`)
      assert.notEqual(...wizardSwitchColors)
    }
    if (submit) {
      await fill("Container hostname", "input", "chosen-name")
      await advance("Download an official template")
      await waitFor(`Boolean(${button(catalogTemplate, dialog)})`)
      await click(button(catalogTemplate, dialog))
      await waitFor(`!(${button("Confirm download", dialog)}).disabled`)
      await assertDialogFits()
      await evaluate(`(() => { const download = ${button("Confirm download", dialog)}; download.click(); download.click(); })()`)
      // A finished download returns to System with that template chosen.
      await waitFor(`${control("System template", "select")}?.value === ${JSON.stringify(downloadedTemplate)}`)
      assert.equal(await evaluate(`${control("Container hostname", "input")}.value`), "chosen-name")
    } else {
      await advance("Download an official template")
      await waitFor(`Boolean(${button(catalogTemplate, dialog)})`)
      await click(button(catalogTemplate, dialog))
      await advance("Download an official template")
      assert.equal(lxcRequests.filter(call => call.action.startsWith("download")).length, 0)
      await fill("System template", "select", lxcTemplate)
    }
    await advance("Next")
    await fill("Root password", "input", "fixture-root-password")
    await fill("Confirm root password", "input", "fixture-root-password")
    await advance("Next")
    await advance("Next")
    await fill("Network bridge", "select", "")
    await advance("Next")
    // Review checks the plan on its own; its warnings are notices that the
    // confirmation accepts.
    const confirm = button("Confirm creation", dialog)
    await waitFor(`Boolean(${confirm})`)
    assert.ok(await evaluate(`${dialog}.textContent.includes('The container will have no network interface.')`))
    assert.equal(await evaluate(`(${confirm}).disabled`), false)
    if (!submit) {
      await advance("Cancel")
      await waitFor(`!${dialog}`)
      assert.equal(lxcRequests.filter(call => call.action === "create").length, 0)
      continue
    }
    await evaluate(`(() => { const confirm = ${confirm}; confirm.click(); confirm.click(); })()`)
    // The view follows each native task: the request reached Proxmox and the
    // container is being created.
    await waitFor(`${dialog}?.textContent.includes('Create the container') && !${dialog}.textContent.includes('Confirm creation')`)
    assert.ok(await evaluate(`${dialog}.textContent.includes('LXC 241 · chosen-name')`))
  }
  await advance("Close")
  await waitFor(`!${dialog}`)
  await send("Page.reload")
  await openInventory()
  await click(button("Create LXC"))
  await waitFor(`${dialog}?.textContent.includes('LXC 241') && ${dialog}.textContent.includes('Create the container')`)
  assert.equal(lxcRequests.filter(call => call.action === "create").length, 1)
  lxcCreateStatus = "succeeded"
  await waitFor(`${dialog}?.textContent.includes('Container created.')`)
  const receiptKey = "proxmenux.plainLxc.operation.v1"
  const successfulReceipt = await evaluate(`sessionStorage.getItem(${JSON.stringify(receiptKey)})`)
  assert.ok(successfulReceipt, "Keep an unacknowledged success recoverable")
  await advance("Close")
  await waitFor(`!${dialog}`)
  async function assertFreshWizard() {
    const statusChecks = lxcRequests.filter(call => call.action === "status").length
    await click(button("Create LXC"))
    await waitFor(`Boolean(${dialog} && ${control("System template", "select")})`)
    assert.equal(await evaluate(`${control("Container ID (VMID)", "input")}.value`), "242")
    // The hidden native select of the Monitor's Select shows its first option;
    // what the user sees is the trigger, still asking for a template.
    assert.equal(await evaluate(`${control("System template", "[role=combobox]")}.textContent`), "Select a template")
    assert.equal(await evaluate(`${control("Container hostname", "input")}.value`), "")
    assert.equal(lxcRequests.filter(call => call.action === "status").length, statusChecks)
    await advance("Cancel")
    await waitFor(`!${dialog}`)
  }
  await assertFreshWizard()
  // Revisit the same completed receipt to exercise the other dialog dismissal path.
  await evaluate(`sessionStorage.setItem(${JSON.stringify(receiptKey)}, ${JSON.stringify(successfulReceipt)})`)
  await click(button("Create LXC"))
  await waitFor(`${dialog}?.textContent.includes('Container created.')`)
  await send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor(`!${dialog}`)
  await assertFreshWizard()
  const plans = lxcRequests.filter(call => call.action === "plan")
  assert.equal(plans.length, 2)
  assert.equal(plans[1].body.spec.template.volume_id, downloadedTemplate)
  assert.ok(plans.every(call => call.body.spec.network === null && !JSON.stringify(call).includes("fixture-root-password")))
  assert.deepEqual(lxcRequests.filter(call => call.action === "create").map(call => call.body), [{
    check: "checked-plan", confirmed: true, accepted_warnings: ["no_network"], password: "fixture-root-password",
  }])
  assert.deepEqual(lxcRequests.filter(call => call.action === "download/plan").map(call => call.body), [{
    node: "fixture", catalog_id: catalogTemplate, template_storage: "local",
  }])
  assert.deepEqual(lxcRequests.filter(call => call.action === "download").map(call => call.body), [{
    check: "checked-download", confirmed: true,
  }])
  assert.ok(lxcRequests.filter(call => call.action === "status" && call.method === "GET").length >= 2)
  accessMode = "open"
  await send("Page.reload")
  await openInventory()
  assert.equal(await evaluate(`Boolean(${button("Create LXC")})`), true)
  accessMode = "proxmox"
  await send("Page.reload")
  await openInventory()
  assert.equal(await evaluate(`Boolean(${button("Create LXC")})`), true)
  isAdmin = false
  await send("Page.reload")
  await openInventory()
  assert.equal(await evaluate(`Boolean(${button("Create LXC")})`), false)
  accessMode = "read_only"
  await send("Page.reload")
  await openInventory()
  assert.equal(await evaluate(`Boolean(${button("Create LXC")})`), false)
  isAdmin = true
  accessMode = "password"
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false })
  await send("Page.reload")
  await openInventory()
  console.log("Plain LXC wizard: desktop, mobile, admin gating, downloads, duplicate clicks, recovery while running, and a fresh form after closing success")
}

async function verifyLxcRemoval() {
  const dialog = "[...document.querySelectorAll('[role=dialog]')].find(el => el.querySelector('h2')?.textContent.trim() === 'Remove LXC')"
  const button = label => `[...(${dialog})?.querySelectorAll(':scope > div:last-of-type button') ?? []].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const key = label => send("Input.dispatchKeyEvent", {type: "rawKeyDown", key: label, code: label,
    windowsVirtualKeyCode: label === "Escape" ? 27 : 13})
  const item = "[...document.querySelectorAll('[role=dialog] button')].find(el => el.textContent.trim() === 'Remove')"
  const openGuest = async name => {
    const guest = `${guestTargets("View details for ")}.find(el => el.getAttribute('aria-label').endsWith(${JSON.stringify(name)}))`
    await waitFor(`Boolean(${guest})`)
    await click(guest)
    await waitFor(`Boolean(document.querySelector('[role=dialog] h2')?.textContent.includes(${JSON.stringify(name)}))`)
  }
  const open = async name => {
    await openGuest(name)
    await waitFor(`!(${item})?.disabled && Boolean(${item})`)
    await click(item)
    await waitFor(`Boolean(${dialog})`)
  }
  const close = async (label = "Cancel") => {
    await click(button(label))
    await waitFor(`!(${dialog})`)
    if (await evaluate("Boolean(document.querySelector('[role=dialog]'))")) await key("Escape")
    await waitFor("!document.querySelector('[role=dialog]')")
  }
  await openGuest(guests[0].name)
  await waitFor(`(${item})?.disabled`)
  assert.match(await evaluate(`document.getElementById((${item}).getAttribute('aria-describedby'))?.textContent`),
    /Shut it down before removing it/)
  await evaluate(`(${item}).click()`)
  assert.equal(await evaluate(`Boolean(${dialog})`), false)
  assert.equal(removalRequests.length, 0)
  await key("Escape")
  await waitFor("!document.querySelector('[role=dialog]')")
  await openGuest(guests[1].name)
  assert.equal(await evaluate(`Boolean(${item})`), false, "VMs do not offer LXC removal")
  await key("Escape")
  await waitFor("!document.querySelector('[role=dialog]')")

  guests.push({ ...guests[0], vmid: 300, name: "removal-fixture-first", status: "stopped" },
    { ...guests[0], vmid: 301, name: "removal-fixture-second", status: "stopped" },
    { ...guests[0], vmid: 302, name: "removal-fixture-third", status: "stopped" })
  await send("Emulation.setDeviceMetricsOverride", {width: 390, height: 812, deviceScaleFactor: 1, mobile: true})
  await send("Page.reload")
  await openInventory()
  await open("removal-fixture-first")
  const confirm = button("Remove LXC")
  const options = `[...(${dialog}).querySelectorAll('[role=checkbox]')]`
  const optionStates = () => evaluate(`${options}.map(box => box.getAttribute('aria-checked'))`)
  await waitFor(`Boolean(${confirm})`)
  await waitFor(`(${dialog}).textContent.includes('removal-fixture-first (LXC 300)')`)
  assert.deepEqual(await optionStates(), ["false", "false"])
  assert.ok(await evaluate(`(() => {
    const panel = (${dialog}); const bounds = panel.getBoundingClientRect();
    return bounds.left >= 0 && bounds.right <= innerWidth && panel.scrollWidth <= panel.clientWidth + 1;
  })()`))
  await send("Emulation.setDeviceMetricsOverride", {width: 320, height: 700, deviceScaleFactor: 1, mobile: true})
  assert.ok(await evaluate(`(() => {
    const panel = (${dialog}); const bounds = panel.getBoundingClientRect();
    return bounds.left >= 0 && bounds.right <= innerWidth && panel.scrollWidth <= panel.clientWidth + 1;
  })()`))
  await send("Emulation.setDeviceMetricsOverride", {width: 390, height: 812, deviceScaleFactor: 1, mobile: true})
  const fill = value => evaluate(`(() => {
    const field = document.querySelector('#remove-lxc-vmid');
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value').set.call(field, ${JSON.stringify(value)});
    field.dispatchEvent(new Event('input', {bubbles:true}));
  })()`)
  await fill("300")
  assert.equal(await evaluate(`(${confirm}).disabled`), true)
  for (let attempt = 0; !releaseFirstRemovalPreview && attempt < 100; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 20))
  }
  assert.equal(typeof releaseFirstRemovalPreview, "function")
  await releaseFirstRemovalPreview()
  await fill("301")
  assert.equal(await evaluate(`(${confirm}).disabled`), true)
  await fill("300")
  await waitFor(`!(${confirm}).disabled`)
  await evaluate(`(() => {const confirm = (${confirm}); confirm.click(); confirm.click()})()`)
  await waitFor(`Boolean(${button("Check removal status")})`)
  assert.equal(await evaluate(`(${dialog}).textContent.includes('Nothing was removed')`), false)
  assert.equal(await evaluate("Boolean(sessionStorage.getItem('proxmenux.lxc-removal.300'))"), true)
  removalState = "unknown"
  await send("Page.reload")
  await openInventory()
  await waitFor(`Boolean(${button("Check removal status")})`)
  removalState = "running"
  await click(button("Check removal status"))
  await waitFor(`(${dialog}).textContent.includes('Proxmox accepted the native task')`)
  removalState = "succeeded"
  guests.splice(guests.findIndex(guest => guest.vmid === 300), 1)
  await waitFor(`(${dialog}).textContent.includes('LXC was removed')`)
  assert.equal(await evaluate(`Boolean(${button("Cancel")})`), false, "Cancel is gone after verified removal")
  await close("Close")
  await send("Emulation.setDeviceMetricsOverride", {width: 1440, height: 960, deviceScaleFactor: 1, mobile: false})
  await open("removal-fixture-second")
  await waitFor(`(${dialog}).textContent.includes('removal-fixture-second')`)
  assert.equal(await evaluate(`(${dialog}).textContent.includes('LXC was removed')`), false)
  assert.deepEqual(await optionStates(), ["false", "false"])
  await click(`${options}[0]`)
  await click(`${options}[1]`)
  assert.deepEqual(await optionStates(), ["true", "true"])
  await fill("301")
  await waitFor(`!(${confirm}).disabled`)
  await click(confirm)
  assert.equal(await evaluate("Boolean(sessionStorage.getItem('proxmenux.lxc-removal.301'))"), true)
  assert.equal(await evaluate(`${options}.every(box => box.disabled)`), true)
  await close()
  await open("removal-fixture-third")
  await waitFor(`(${dialog}).textContent.includes('removal-fixture-third')`)
  assert.equal(typeof rejectPreviousRemoval, "function")
  await rejectPreviousRemoval()
  await waitFor("!sessionStorage.getItem('proxmenux.lxc-removal.301')")
  await waitFor(`(${dialog}).textContent.includes('The container has pending configuration changes.')`)
  assert.equal(await evaluate(`Boolean(${button("Disable protection…")})`), false)
  assert.equal(await evaluate(`Boolean(${confirm})`), false)
  assert.equal(removalRequests.filter(([, action]) => action === "disable-removal-protection").length, 0)
  pendingProtectedLxc = false
  await click(button("Check again"))
  await waitFor(`Boolean(${button("Disable protection…")})`)
  await click(button("Disable protection…"))
  await click(button("Cancel"))
  assert.equal(removalRequests.filter(([, action]) => action === "disable-removal-protection").length, 0)
  await click(button("Disable protection…"))
  await click(button("Disable protection"))
  await waitFor(`Boolean(${confirm}) && (${confirm}).disabled`)
  assert.deepEqual(await optionStates(), ["false", "false"])
  await fill("302")
  await waitFor(`!(${confirm}).disabled`)
  await click(button("Cancel"))
  await waitFor(`!(${dialog})`)
  const start = "document.querySelector('[role=dialog] button[title=Start]')"
  await waitFor(`Boolean(${start}) && !(${start}).disabled`)
  await click(start)
  await waitFor("Boolean([...document.querySelectorAll('[role=dialog] [role=status]')].find(el => el.textContent.includes('completed the action with warnings (1)')))")
  await waitFor(`(${item})?.disabled && Boolean((${start})?.closest('[aria-busy=false]'))`)
  assert.deepEqual(startRequests, ["POST", "GET"])
  await key("Escape")
  await waitFor("!document.querySelector('[role=dialog]')")
  assert.deepEqual(removalRequests.filter(([, , method]) => method !== "GET"),
    [[300, "remove", "POST"], [301, "remove", "POST"], [302, "disable-removal-protection", "POST"]])
  assert.ok(removalRequests.filter(([, action]) => action === "remove-operation").length >= 2)
  guests.splice(guests.findIndex(guest => guest.vmid === 301), 1)
  guests.splice(guests.findIndex(guest => guest.vmid === 302), 1)
  await send("Page.reload")
  await openInventory()
  console.log("LXC removal: direct button, running guard and hint, exact ID, native options, mobile, task recovery, and cancel then start with warnings")
}

async function verifyHostFirewallForm() {
  const control = (selector, label) =>
    `[...document.querySelectorAll(${JSON.stringify(selector)})].find(el => el.textContent.trim() === ${JSON.stringify(label)})`
  const admin = control("button[aria-haspopup=menu]", "Admin")
  await waitFor(`Boolean(${admin})`)
  await evaluate(`(${admin}).dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))`)
  const security = control("[role=menuitem]", "Security")
  await waitFor(`Boolean(${security})`)
  await click(security)
  const addRule = control("button", "Add rule")
  await waitFor(`Boolean(${addRule})`)
  await click(addRule)
  await waitFor(`Boolean(${labelled("Apply to")})`)
  assert.equal(await evaluate(`Boolean(${labelled("Proxmox macro")} || ${labelled("Destination address")})`), false)
  assert.equal(await evaluate(`${labelled("Protocol")}.textContent`), "TCP")
  await click(control("button", "HTTPS"))
  await click(`[...document.querySelectorAll('button')].filter(el => el.textContent.trim() === 'Add rule').at(-1)`)
  for (let attempt = 0; hostFirewallWrites.length === 0 && attempt < 30; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  assert.equal(hostFirewallWrites.length, 1)
  assert.deepEqual({ ...hostFirewallWrites[0], comment: "" }, {
    direction: "IN", action: "ACCEPT", protocol: "tcp", dport: "443", sport: "",
    source: "", iface: "", comment: "", level: "host",
  })
  await openInventory()
  console.log("Host Security firewall: existing form, HTTPS preset and legacy payload")
}

async function verifyHostBackupLayout() {
  await evaluate('document.querySelector("[role=tab][id$=backup]").dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true}))')
  await waitFor('document.body.innerText.includes("50.0%") && document.body.innerText.includes("scheduled-host-backup")')
  await waitFor('Boolean(document.querySelector("[title=\\"Download keyfile\\"]"))')
  await evaluate("document.fonts.ready.then(() => true)", { awaitPromise: true })
  for (const width of [320, 768, 1024, 1280, 1440]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 960, deviceScaleFactor: 1, mobile: false })
    await evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))", { awaitPromise: true })
    const overflow = await evaluate("(" + (() => {
      const create = [...document.querySelectorAll("button")].find(b => b.textContent.trim() === "Create job")
      const job = document.querySelector('[title="scheduled-host-backup-with-a-long-name"]').closest("button")
      const name = document.querySelector('[title="/backup"]')
      const target = name.parentElement.parentElement
      const state = document.querySelector('[title="Show key fingerprint"]').getBoundingClientRect()
      const download = document.querySelector('[title="Download keyfile"]').getBoundingClientRect()
      return {
        create: Math.ceil(create.getBoundingClientRect().right - create.parentElement.getBoundingClientRect().right),
        job: job.scrollWidth - job.clientWidth,
        target: target.scrollWidth - target.clientWidth,
        name: name.scrollWidth - name.clientWidth,
        key: Math.min(state.right - download.left, state.bottom - download.top),
      }
    }).toString() + ")()")
    for (const [region, pixels] of Object.entries(overflow)) {
      assert(pixels <= 1, region + " overflows by " + pixels + "px at " + width + "px")
    }
  }
  console.log("Host backup actions, scheduled jobs and destinations fit phone, tablet and desktop widths")
}

async function run() {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" })
  sessionId = (await send("Target.attachToTarget", { targetId, flatten: true })).sessionId
  await send("Runtime.enable")
  await send("Page.enable")
  await send("Network.enable")
  await send("Fetch.enable", { patterns: [{ urlPattern: "*" }] })
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false })
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    if (!localStorage.getItem('proxmenux-ui-language')) localStorage.setItem('proxmenux-ui-language','en');
    localStorage.setItem('proxmenux-onboarding-seen','true');
    localStorage.setItem('proxmenux-last-seen-version',${JSON.stringify(version)});
    if (!sessionStorage.getItem('fixture-firewall-no-token')) localStorage.setItem('proxmenux-auth-token','fixture');
  ` })
  await send("Page.navigate", { url: origin + "/" })
  await openInventory()
  await verifyVmPackageUpdates()
  await verifyHostBackupLayout()
  await send("Page.reload")
  await openInventory()
  await verifyInfrastructure(true)
  isAdmin = false
  await send("Page.reload")
  await openInventory()
  await verifyInfrastructure(true)
  await setFirewallAccessMode("password")
  await verifyBackupComparison()
  await verifyNodeSwitcherDismissal()
  await verifyFilePreview()
  await verifyVmJournal()
  await verifyBoard()
  await verifyBackupInventory()
  await verifyFilesPage()
  await verifyPlainLxcWizard()
  await verifyPipelineReport()
  await setFirewallAccessMode("open")
  await verifyGuestFirewall()
  await verifyGuestFirewallSettings()
  console.log("Guest firewall: full open-mode flow without an authorization header")
  await setFirewallAccessMode("read_only")
  await verifyInfrastructure(false)
  await verifyReadOnlyGuestFirewall()
  await setFirewallAccessMode("password")
  await verifyHostFirewallForm()
  await verifyLxcRemoval()
  await waitFor("Boolean(localStorage.getItem('proxmenux.vmListLayout.v1'))")
  const initialSettings = await evaluate("JSON.parse(localStorage.getItem('proxmenux.vmListLayout.v1'))")

  assert.equal(new Set(await evaluate(`[${type("All types")},${type("VM")},${type("LXC")},${status("All")}].map(el=>el.getBoundingClientRect().height)`)).size, 1)
  await click(type("LXC"))
  await click(status("Updates"))
  assert.deepEqual(await visibleRows(), ["Row demo-container-with-a-long-name"])
  await click(type("VM"))
  assert.ok(await evaluate(`!(${status("Updates")}).disabled && (${status("Updates")}).getAttribute('aria-pressed') === 'true'`))
  await click(status("Updates"))
  await click(status("Stopped"))
  assert.deepEqual(await visibleRows(), ["Row demo-cortendesk-windows-builder-test"])
  await click(labelled("Expand visible"))
  await waitFor(`${guestTargets("View details for ")}.some(el=>el.tagName!=='BUTTON')`)
  // Every visible guest is open: the standard view has no columns to choose.
  assert.ok(await evaluate(`(${labelled("Column settings")}).disabled && !document.querySelector('[data-sort-column]')?.getClientRects().length`))

  await send("Page.reload")
  await openInventory()
  assert.equal(await evaluate(`(${type("VM")}).getAttribute('aria-pressed')`), "true")
  assert.deepEqual(await visibleRows(), ["Card demo-cortendesk-windows-builder-test"])
  await click(type("All types"))
  await click(status("All"))
  assert.deepEqual(await visibleRows(), ["Card demo-cortendesk-windows-builder-test", "Row demo-container-with-a-long-name", "Row demo-running-vm"])
  // A mixed list is not the standard view: its columns can be chosen.
  assert.ok(await evaluate(`!(${labelled("Column settings")}).disabled`))
  const details = `[...document.querySelectorAll('[aria-label="View details for demo-cortendesk-windows-builder-test"]')].find(el => el.getClientRects().length)`
  await click(details)
  await waitFor("document.querySelector('[role=dialog] h2')?.textContent.includes('demo-cortendesk-windows-builder-test')")
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor("!document.querySelector('[role=dialog]')")
  // A compact row opens the details too; it does not open a card.
  await click(`[...document.querySelectorAll('button[aria-label="View details for demo-running-vm"]')].find(el => el.getClientRects().length)`)
  await waitFor("document.querySelector('[role=dialog] h2')?.textContent.includes('demo-running-vm')")
  assert.deepEqual(await visibleRows(), ["Card demo-cortendesk-windows-builder-test", "Row demo-container-with-a-long-name", "Row demo-running-vm"])

  await evaluate("localStorage.setItem('proxmenux-ui-language', 'sk')")
  await send("Page.reload")
  await openInventory("VM a LXC", "Filtrovať podľa typu stroja")
  await click(labelled("Rozbaliť všetky"))
  const skOpen = "Zobraziť informácie o stroji "
  // The page runs the full width of the window: at 1194 px the toolbar has
  // room for its desktop row, and the tablet layout begins below that.
  for (const [width, tablet] of [[1194, false], [1024, true], [1440, false]]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 834, deviceScaleFactor: 1, mobile: false })
    const types = labelled("Filtrovať podľa typu stroja")
    await waitFor(`(${types}.parentElement.dataset.layout === 'tablet') === ${tablet}`)
    const layout = await evaluate(`(() => {
      const types = ${types};
      const toolbar = types.parentElement;
      const search = toolbar.querySelector('input');
      const status = ${labelled("Filtrovať virtuálne stroje a kontajnery")};
      const actions = [...toolbar.children].find(element => element !== types && element !== status && element.contains(search) === false);
      const center = element => { const rect = element.getBoundingClientRect(); return rect.top + rect.height / 2; };
      return {
        order: [...types.querySelectorAll('button')].map(button => button.textContent.trim()),
        leftToRight: types.getBoundingClientRect().right <= status.getBoundingClientRect().left,
        buttonCenters: [...toolbar.querySelectorAll('[role=group] button')].map(center),
        searchAbove: search.getBoundingClientRect().bottom <= types.getBoundingClientRect().top,
        searchFullWidth: search.getBoundingClientRect().width === toolbar.getBoundingClientRect().width,
        actionsLast: toolbar.lastElementChild === actions,
        rightEdge: Math.abs(actions.getBoundingClientRect().right - toolbar.getBoundingClientRect().right),
        searchCenter: center(search)
      };
    })()`)
    assert.deepEqual(layout.order, ["Všetky typy", "LXC", "OCI", "VM"])
    assert.ok(layout.leftToRight && layout.buttonCenters.length === 11)
    const centers = tablet ? layout.buttonCenters : [...layout.buttonCenters, layout.searchCenter]
    assert.ok(Math.max(...centers) - Math.min(...centers) < 2, `Toolbar wrapped at ${width}: ${JSON.stringify(layout)}`)
    if (tablet) assert.ok(layout.searchAbove && layout.searchFullWidth && layout.actionsLast && layout.rightEdge < 1)
    else assert.ok(!layout.searchAbove && !layout.actionsLast)
  }
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 })
  for (const width of [402, 390, 320]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 812, deviceScaleFactor: 1, mobile: true })
    const controls = await evaluate(`[...document.querySelectorAll('[aria-label="Filtrovať podľa typu stroja"] button, [aria-label="Filtrovať virtuálne stroje a kontajnery"] button')].map(button => {
      const rect = button.getBoundingClientRect();
      return {label:button.textContent.trim(), height:rect.height, insideViewport:rect.left>=0 && rect.right<=innerWidth};
    })`)
    assert.equal(controls.length, 8)
    assert.deepEqual(controls.slice(0, 4).map(control => control.label), ["Všetky typy", "LXC", "OCI", "VM"])
    assert.ok(controls.every(control => control.insideViewport && control.height === controls[0].height))
    const layout = await evaluate(`(() => {
      const visible = (e) => e.getClientRects().length > 0;
      const cards = [...document.querySelectorAll('div[role=button][aria-haspopup=dialog]')].filter(visible).map((card) => {
        const bounds = card.getBoundingClientRect();
        const list = card.closest('[role=region]');
        const listBounds = list.getBoundingClientRect();
        const inside = (element) => {
          const rect = element.getBoundingClientRect();
          return rect.left >= bounds.left && rect.right <= bounds.right;
        };
        const name = card.querySelector('.truncate');
        return { name: name.textContent, cardFits: bounds.left >= listBounds.left && bounds.right <= listBounds.right + 1 && listBounds.right <= innerWidth
            && list.scrollWidth <= list.clientWidth + 1,
          controlsFit: bounds.height >= 44,
          nameFits: inside(name) && name.clientWidth >= 16 && getComputedStyle(name).textOverflow === "ellipsis",
          nameTruncated: name.scrollWidth > name.clientWidth };
      });
      return { viewport: innerWidth, scroll: document.documentElement.scrollWidth, cards };
    })()`)
    assert.ok(layout.cards.length === guests.length && layout.cards.every(card => card.cardFits && card.controlsFit && card.nameFits)
      && guests.slice(0, 2).every(guest => layout.cards.some(card => card.name === guest.name && card.nameTruncated))
      && layout.viewport === width, `Mobile card overflow at ${width}: ${JSON.stringify(layout)}`)
  }
  await send("Emulation.setDeviceMetricsOverride", { width: 402, height: 812, deviceScaleFactor: 1, mobile: true })
  const mobileGuest = `${guestTargets(skOpen)}.find(el => el.getAttribute('aria-label').endsWith('demo-container-with-a-long-name'))`
  await tap(mobileGuest)
  await waitFor("document.querySelector('[role=dialog] h2')?.textContent.includes('demo-container-with-a-long-name')")
  await send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 })
  await waitFor("!document.querySelector('[role=dialog]')")
  await new Promise(resolve => setTimeout(resolve, 350))
  await send("Emulation.setTouchEmulationEnabled", { enabled: false })
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false })
  const currentLayout = () => evaluate("JSON.parse(localStorage.getItem('proxmenux.vmListLayout.v1'))")
  const added = ["imageOs", "state", "tags", "uptime", "net", "io"]
  assert.ok(added.every(column => (initialSettings.hidden).includes(column)))

  guests[0].image_os = "Debian 12"
  guests[2].image_os = "Ubuntu 24.04"
  const pinned = "lscr.io/linuxserver/qbittorrent:5.3.1_v2.1.3-ls491@sha256:" + "a".repeat(64)
  const ociName = "pinned-image-fixture"
  guests.push({ ...guests[0], vmid: 304, name: ociName, image_os: pinned,
    update_check: { is_oci_lxc: true }, tags: "", netout: 0, netin: 0, diskread: 0, diskwrite: 0 })
  const legacy = { order: ["type","name","cpu","ip","memory","disk","updates"], hidden: ["ip"],
    widths: { type: 112 }, sort: { column: "cpu", direction: "desc" }, expanded: false, exceptions: ["qemu:201"] }
  await evaluate(`localStorage.setItem('proxmenux.vmListLayout.v1', ${JSON.stringify(JSON.stringify(legacy))})`)
  await send("Page.reload")
  await openInventory("VM a LXC", "Filtrovať podľa typu stroja")
  await waitFor("JSON.parse(localStorage.getItem('proxmenux.vmListLayout.v1')).order.length===13")
  const migrated = await currentLayout()
  assert.deepEqual(migrated.order, [...legacy.order, ...added])
  assert.deepEqual(new Set(migrated.hidden), new Set([...legacy.hidden, ...added]))
  assert.deepEqual(migrated.widths, legacy.widths)
  assert.deepEqual(migrated.sort, legacy.sort)
  assert.deepEqual(migrated.exceptions, legacy.exceptions)

  const settings = labelled("Nastavenie stĺpcov")
  const input = title => `[...document.querySelectorAll('fieldset label')].find(el=>el.textContent.trim()===${JSON.stringify(title)})?.querySelector('input')`
  const sortButton = column => `document.querySelector('[data-sort-column="${column}"]')`
  const region = "document.querySelector('[role=region][aria-label=\"Virtuálne stroje a kontajnery\"]')"
  const headers = () => evaluate("[...document.querySelectorAll('[data-sort-column]')].map(e=>e.dataset.sortColumn)")
  const compact = name => `document.querySelector(${JSON.stringify(`button[aria-label="${skOpen}${name}"]`)})`
  const card = name => `[...document.querySelectorAll(${JSON.stringify(`div[role=button][aria-label="${skOpen}${name}"]`)})].find(el=>el.getClientRects().length)`
  const listOrder = () => evaluate(`[...(${region}).querySelectorAll('button[aria-haspopup=dialog][aria-label]')].map(el=>el.getAttribute('aria-label')).filter(label=>label.startsWith(${JSON.stringify(skOpen + "demo-")})).map(label=>label.slice(${JSON.stringify(skOpen)}.length))`)
  const cell = (name, column) => `(() => {
    const heading = ${sortButton(column)};
    const columnIndex = [...heading.parentElement.parentElement.children].indexOf(heading.parentElement);
    return [...(${compact(name)}).children].filter(el => el.id)[columnIndex];
  })()`
  const readCell = (name, column) => evaluate(`(${cell(name,column)}).textContent`)
  const testLxc = "demo-container-with-a-long-name"
  const stoppedVm = "demo-cortendesk-windows-builder-test"
  const runningVm = "demo-running-vm"
  await click(labelled("Zbaliť všetky"))
  await click(settings)
  for (const label of ["Stav", "Značky", "Doba behu", "Sieť I/O", "Disk I/O", "Obraz / OS"]) {
    assert.ok(await evaluate(`!(${input(label)}).checked`))
    await click(input(label))
  }
  assert.equal((await headers()).length,12)
  assert.equal(await readCell(testLxc, "imageOs"), "Debian 12")
  assert.equal(await readCell(stoppedVm, "imageOs"), "—")
  assert.equal(await readCell(runningVm, "imageOs"), "Ubuntu 24.04")
  assert.equal(await readCell(ociName, "imageOs"), "qbittorrent:5.3.1_v2.1.3-ls491")
  const imagePosition = await evaluate(`(() => {
    const target = (${cell(ociName,"imageOs")}).firstElementChild
    target.scrollIntoView({block:"center",inline:"center"})
    const rect = target.getBoundingClientRect()
    return {x:rect.left+10, y:rect.top+5}
  })()`)
  await send("Input.dispatchMouseEvent", { type:"mouseMoved", ...imagePosition })
  await waitFor(`document.querySelector('[role=tooltip]')?.textContent === ${JSON.stringify(pinned)}`)
  await send("Input.dispatchMouseEvent", { type:"mouseMoved", x:0, y:0 })
  await click(sortButton("imageOs"))
  assert.deepEqual(await listOrder(), [testLxc, runningVm, stoppedVm])
  console.log("Image / OS: hidden on migration, guest OS, pinned OCI tag, full tooltip and unknown values last")
  assert.match(await readCell(testLxc,"uptime"), /^6 d 2 h$/)
  assert.equal(await readCell(stoppedVm,"uptime"), "—")
  assert.equal(await readCell(runningVm,"uptime"), "< 1 min")
  assert.equal(await readCell(stoppedVm,"net"), "—")
  assert.match(await readCell(runningVm,"io"), /↓\s+—.*↑\s+5 GB/)
  assert.match(await readCell(runningVm,"net"), /↓\s+0 B.*↑\s+72 GB/)
  assert.match(await readCell(testLxc,"net"), /↓\s+36 GB.*↑\s+9 GB/)
  const fills=(name,column)=>evaluate(`[...(${cell(name,column)}).querySelectorAll('span[style*="width"]')].map(e=>e.style.width)`)
  assert.deepEqual(await fills(testLxc,"net"), ["50%", "12.5%"])
  assert.deepEqual(await fills(testLxc,"io"), ["100%", "12.5%"])
  await click(groupButton("Filtrovať podľa typu stroja", "LXC"))
  assert.deepEqual(await fills(testLxc,"net"), ["50%", "12.5%"])
  await click(groupButton("Filtrovať podľa typu stroja", "Všetky typy"))
  const setUnit = value => evaluate(`localStorage.setItem('proxmenux-network-unit',${JSON.stringify(value)}); window.dispatchEvent(new Event('networkUnitChanged'))`)
  await setUnit("Bits")
  await waitFor(`(${cell(testLxc,"net")}).textContent.includes('309.24 Gb')`)
  assert.match(await readCell(testLxc,"io"), /64 GB/)
  await setUnit("Bytes")
  const dotStyle = clickTarget => evaluate(`[...(${clickTarget}).querySelectorAll('span[style*="background-color"]')].map(e=>getComputedStyle(e).backgroundColor)`)
  const tagColors = await dotStyle(cell(testLxc,"tags"))
  assert.equal(tagColors.length, 8)
  assert.equal(await readCell(testLxc,"tags"), "")
  assert.equal(await readCell(runningVm,"tags"), "")
  await click(labelled("Rozbaliť všetky"))
  assert.deepEqual(await dotStyle(card(testLxc)), tagColors)
  await click(labelled("Zbaliť všetky"))

  await click(sortButton("net"))
  assert.deepEqual(await listOrder(), [runningVm, testLxc, stoppedVm])
  await click(sortButton("uptime"))
  assert.deepEqual(await listOrder(), [testLxc, runningVm, stoppedVm])
  const netIndex = (await headers()).indexOf("net")
  await evaluate(`(${sortButton("net")}).dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowLeft', shiftKey:true, bubbles:true, cancelable:true}))`)
  assert.equal((await headers()).indexOf("net"),netIndex-1)
  await evaluate(`(${sortButton("net")}).parentElement.querySelector('[aria-keyshortcuts="ArrowLeft ArrowRight"]').dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight',bubbles:true,cancelable:true}))`)
  const resized=await currentLayout()
  assert.equal(resized.widths.net,160)
  await click(input("Sieť I/O"))
  assert.ok(!(await headers()).includes("net"))
  await click(input("Sieť I/O"))
  const customized=await currentLayout()
  await send("Page.reload")
  await openInventory("VM a LXC", "Filtrovať podľa typu stroja")
  await waitFor(`Boolean(${sortButton("net")})`)
  assert.deepEqual(await currentLayout(),customized)
  assert.equal(await evaluate(`(${sortButton("net")}).parentElement.getBoundingClientRect().width`),160)
  await click(settings)
  await click(input("IP adresa"))
  await click(settings)
  assert.equal((await headers()).length,13)

  // Touch devices such as iPad keep a larger resize target.
  await send("Emulation.setDeviceMetricsOverride", { width: 1024, height: 834, deviceScaleFactor: 1, mobile: true })
  await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 1 })
  await waitFor("innerWidth===1024")
  const touchResize = `(${sortButton("type")}).parentElement.querySelector('[aria-keyshortcuts="ArrowLeft ArrowRight"]')`
  await waitFor(`matchMedia("(pointer: coarse)").matches`)
  assert.equal(await evaluate(`(${touchResize}).getBoundingClientRect().width`), 24)
  const resizeStart = await evaluate(`(() => {
    const handle = ${touchResize};
    const rect = handle.getBoundingClientRect();
    return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2,
      width: handle.parentElement.getBoundingClientRect().width };
  })()`)
  await send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: resizeStart.x, y: resizeStart.y }] })
  for (const step of [1, 2, 3, 4]) {
    await send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: resizeStart.x + step * 7, y: resizeStart.y }] })
    await new Promise(resolve => setTimeout(resolve, 30))
  }
  await send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] })
  await waitFor(`JSON.parse(localStorage.getItem('proxmenux.vmListLayout.v1')).widths.type > ${Math.round(resizeStart.width) + 16}`)
  const touchWidth = await evaluate(`(${sortButton("type")}).parentElement.getBoundingClientRect().width`)
  assert.ok(touchWidth >= Math.round(resizeStart.width) + 16, `Touch resize: ${touchWidth} vs ${resizeStart.width}`)
  console.log("Tablet touch: dragged a 24 px divider and saved the new column width")
  await send("Emulation.setTouchEmulationEnabled", { enabled: false })
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 960, deviceScaleFactor: 1, mobile: false })
  await waitFor("innerWidth===1440")

  for (const width of [1194,1024,834,768]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 834, deviceScaleFactor: 1, mobile: false })
    await waitFor(`innerWidth===${width}`)
    const frame = await evaluate(`(() => {
      const viewport = ${region};
      const row = ${compact(testLxc)};
      const heading = ${sortButton("net")};
      const transfer = ${cell(testLxc,"net")};
      const edge = viewport.getBoundingClientRect().right;
      const aligned = Math.abs(heading.parentElement.getBoundingClientRect().x-transfer.getBoundingClientRect().x)<1;
      return {viewportFits:edge<=innerWidth, canScroll:viewport.scrollWidth>viewport.clientWidth, aligned, height:row.offsetHeight};
    })()`)
    assert.ok(frame.viewportFits && frame.canScroll && frame.aligned && frame.height===36,`Tablet layout ${width}: ${JSON.stringify(frame)}`)
    console.log("Tablet width",width, "the wide list scrolls within its panel")
  }
  await evaluate(`(${region}).scrollLeft=(${region}).scrollWidth;`)
  // One open card among compact rows: open the LXC alone through the type filter.
  await click(groupButton("Filtrovať podľa typu stroja", "LXC"))
  await click(labelled("Rozbaliť zobrazené"))
  await click(groupButton("Filtrovať podľa typu stroja", "Všetky typy"))
  assert.ok(await evaluate(`(() => {
    const bounds=(${region}).getBoundingClientRect();
    const open=(${card(testLxc)}).getBoundingClientRect();
    return open.left >= bounds.left-1 && open.right<=bounds.right+1;
  })()`))

  await send("Emulation.setTouchEmulationEnabled", { enabled:true, maxTouchPoints:1 })
  for (const width of [402,390,320]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 812, deviceScaleFactor: 1, mobile: true })
    await waitFor(`innerWidth===${width}`)
    // The phone layout follows the viewport on the next render.
    await waitFor(`(${region}).dataset.phone === "true"`)
    const frame = await evaluate(`(() => {
      const viewport=${region};
      const row=${compact(stoppedVm)};
      const open=${card(testLxc)};
      return {
        noNestedScroll:viewport.scrollWidth<=viewport.clientWidth+1,
        rowHeight:row.getBoundingClientRect().height,
        rowFits:row.getBoundingClientRect().right<=innerWidth,
        cardFits:open.getBoundingClientRect().right<=innerWidth,
        phoneColumns:[...row.children].filter(el=>el.id).length
      };
    })()`)
    assert.equal(await evaluate(`[...${region}.querySelectorAll('[aria-keyshortcuts="ArrowLeft ArrowRight"]')].some(el => el.getClientRects().length)`), false)
    // A phone shows the name and its own columns: CPU, memory and disk by default.
    assert.deepEqual(frame,{noNestedScroll:true,rowHeight:44,rowFits:true,cardFits:true,phoneColumns:4})
    console.log("Mobile width",width,"fits with the phone columns")
  }
  await click(settings)
  assert.ok(await evaluate(`(() => {
    const picker=document.getElementById((${settings}).getAttribute('aria-controls'));
    return !picker.hidden && picker.querySelectorAll('input[type=checkbox]').length===12
      && picker.scrollWidth<=picker.clientWidth+1 && picker.getBoundingClientRect().right<=innerWidth;
  })()`))
  assert.ok(await evaluate(`(${input("Obraz / OS")}).disabled`))
  await click(input("CPU"))
  await click(input("Pamäť"))
  await click(input("Obraz / OS"))
  await waitFor(`(${compact(runningVm)}).textContent.includes('Ubuntu 24.04')`)
  assert.ok(await evaluate(`(${region}).scrollWidth <= (${region}).clientWidth + 1`))
  await click(settings)
  await tap(card(testLxc))
  await waitFor("document.querySelector('[role=dialog] h2')?.textContent.includes('demo-container-with-a-long-name')")
  await waitFor("document.querySelector('[role=dialog]').getAnimations().every(animation => animation.playState !== 'running')")
  assert.match(await evaluate("document.querySelector('[role=dialog]').textContent"), /Sieť I\/O/)
  await waitFor(`${firewallDialog}.getAnimations().length === 0`)
  const phoneFrame = await guestDetailFrame()
  await click(labelled("Firewall"))
  await waitFor(firewallText("Firewall pre tento stroj je vypnutý"))
  await waitFor(`${firewallDialog}.getAnimations().length === 0`)
  assert.deepEqual(await guestDetailFrame(), phoneFrame, "Firewall must keep the mobile detail frame")
  assert.ok(await evaluate(firewallText("Firewall na rozhraní · Zapnutý")))
  const firewallPhone = await firewallGeometry()
  assert.ok(firewallPhone.equalTabs && firewallPhone.fullWidth && firewallPhone.tintedActive)
  assert.equal(await evaluate(firewallText("web-access")), false)
  await openFirewallSection("Pravidlá")
  await waitFor(firewallText("Tento stroj nemá vlastné pravidlá firewallu."))
  assert.deepEqual(await firewallGeometry(), firewallPhone)
  await openFirewallSection("Záznamy")
  await waitFor(firewallText("Firewall je vypnutý, nové záznamy nepribúdajú."))
  assert.deepEqual(await firewallGeometry(), firewallPhone)
  assert.ok(await evaluate(`(() => {
    const dialog = ${firewallDialog};
    const panel = dialog.querySelector('[role=tabpanel]:not([hidden])');
    const bounds = panel.getBoundingClientRect();
    return bounds.left >= 0 && bounds.right <= innerWidth && panel.scrollWidth <= panel.clientWidth + 1;
  })()`))
  assert.ok(firewallRequests.every(call => call.method === "GET"))
  assert.deepEqual([...new Set(firewallRequests.map(call => call.vmid))].sort(), ["100", "202"])
  await openGuestDetailTab("Stav")
  assert.deepEqual(await guestDetailFrame(), phoneFrame)
  console.log("Firewall: VM status, rule order, ACL refusal, mocked active add and inline edit, empty logs and Slovak LXC log view")
  for (const width of [320, 390, 640, 768, 1024, 1440, 1920]) {
    const mobile = width < 640
    await send("Emulation.setDeviceMetricsOverride", {width, height: 860, deviceScaleFactor: 1, mobile})
    await send("Emulation.setTouchEmulationEnabled", {enabled: mobile})
    await waitFor(`innerWidth === ${width}`)
    const layout = await evaluate(`(() => {
      const terminal = [...document.querySelectorAll('[role=dialog] button')].find(el => el.textContent.trim() === 'Terminál');
      const footer = terminal.closest('[aria-busy]');
      const buttons = [...footer.querySelectorAll('button')];
      const remove = buttons.find(el => el.textContent.trim() === 'Odstrániť');
      return {
        removeDisabled: remove.disabled,
        removalHint: document.getElementById(remove.getAttribute('aria-describedby'))?.textContent.trim(),
        rows: new Set(buttons.map(button => button.offsetTop)).size,
        overflow: footer.scrollWidth > footer.clientWidth + 1,
        controls: buttons.map(button => {
          const text = button.querySelector('span');
          const label = document.createRange();
          label.selectNodeContents(text);
          const icon = button.querySelector('svg').getBoundingClientRect();
          const bounds = button.getBoundingClientRect();
          const line = label.getBoundingClientRect();
          const shown = text.getClientRects().length > 0;
          return { text: button.textContent.trim(), width: button.offsetWidth, height: button.offsetHeight, shown,
            fits: icon.width >= 11.5 && icon.left >= bounds.left - 0.5 && icon.right <= bounds.right + 0.5
              && (shown
                ? label.getClientRects().length === 1 && text.scrollWidth <= text.clientWidth + 1
                  && line.left >= icon.right - 0.5 && line.right <= bounds.right + 0.5
                : Boolean(button.getAttribute('aria-label') || button.getAttribute('title'))) };
        }),
      };
    })()`)
    assert.ok(layout.removeDisabled && !layout.overflow, `Removal guard and layout at ${width}px`)
    assert.equal(layout.removalHint, "Kontajner beží. Ak ho chcete odstrániť, najprv ho vypnite.")
    assert.equal(layout.controls.length, 6)
    assert.ok(layout.controls.some(control => control.text === "Vynútiť vypnutie"))
    const widths = layout.controls.map(control => control.width)
    assert.ok(Math.max(...widths) - Math.min(...widths) <= 1, `Equal button widths at ${width}px`)
    assert.ok(layout.controls.every(control => control.fits && control.height === 40),
      `A visible icon and a named button at ${width}px: ${JSON.stringify(layout)}`)
    assert.equal(layout.rows, 1, `One row of buttons at ${width}px`)
    if (mobile || width === 768) assert.ok(layout.controls.every(control => !control.shown), `Icons only at ${width}px`)
    if (width >= 1024) assert.ok(layout.controls.every(control => control.shown), `Labels shown at ${width}px`)
  }
  await send("Emulation.setDeviceMetricsOverride", {width: 768, height: 860, deviceScaleFactor: 1, mobile: false})
  await waitFor("innerWidth === 768")
  const forceStop = "document.querySelector('[role=dialog] button[title=\"Vynútiť vypnutie\"]')"
  const forceDialog = "[...document.querySelectorAll('[role=dialog]')].find(el => el.querySelector('h2')?.textContent.trim() === 'Vynútiť vypnutie VMID 100')"
  await click(forceStop)
  await waitFor(`Boolean(${forceDialog})`)
  assert.equal(await evaluate(`[...(${forceDialog}).querySelectorAll('button')].find(el => el.textContent.trim() === 'Vynútiť vypnutie').disabled`), true)
  await click(`[...(${forceDialog}).querySelectorAll('button')].find(el => el.textContent.trim() === 'Zrušiť')`)
  await waitFor(`!(${forceDialog})`)
  console.log("Optional metrics, legacy settings, tag colors, transfer scales, sorting and persisted column settings passed")
  assert.deepEqual(rejectedWrites, [])
  assert.deepEqual(errors, [])
  // Chromium can discard an interception when the page cancels a request,
  // for example during reload. Still fail on all writes and unrelated errors.
  const unexpectedInterceptions = failedInterceptions.filter(({ networkId, method, error }) =>
    !(method === "GET" && canceledRequests.has(networkId) && error === "Invalid InterceptionId."))
  assert.deepEqual(unexpectedInterceptions.map(({ method, url, error }) => `${method} ${url}: ${error}`), [])
  console.log("VM/LXC filters, saved selection, scoped expansion, rows and cards opening the details, tablet toolbar and mobile cards passed")
}

const deadline = setTimeout(() => {
  console.error("Browser check timed out")
  process.exitCode = 1
  browser.kill()
}, 120000)
async function cleanup() {
  clearTimeout(deadline)
  const forceClose = setTimeout(() => browser.kill("SIGKILL"), 5000)
  try {
    if (browser.exitCode === null && browser.signalCode === null) {
      // Let Chromium finish writing the profile before removing it.
      void send("Browser.close", {}, null).catch(() => browser.kill())
    }
    await browserClosed
    // Helper processes can outlive the browser for a moment; a temporary
    // profile left behind does not fail the check.
    await fs.promises.rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 }).catch(() => {})
  } finally {
    clearTimeout(forceClose)
  }
}

run()
  .catch(error => { console.error(error); process.exitCode = 1 })
  .finally(cleanup)
  .catch(error => { console.error(error); process.exitCode = 1 })
