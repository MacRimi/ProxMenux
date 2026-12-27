const assert = require("node:assert/strict")
const { loadTypeScript } = require("./ts-fixture.cjs")
const { guestImageOs } = loadTypeScript("lib/guest-type.ts")
const image = image_os => guestImageOs({ type: "lxc", update_check: { is_oci_lxc: true }, image_os })
const digest = "@sha256:" + "a".repeat(64)

assert.equal(image("wisdomsky/cloudflared-web:latest"), "cloudflared-web:latest")
assert.equal(image("lscr.io/linuxserver/qbittorrent:5.3.1_v2.1.3-ls491" + digest), "qbittorrent:5.3.1_v2.1.3-ls491")
assert.equal(image("registry.example:5000/group/team/app" + digest), "app")
assert.equal(image("lscr.io/linuxserver/qbittorrent" + digest), "qbittorrent")
assert.equal(image("  ghcr.io/org/app:1.2.3  "), "app:1.2.3")
assert.equal(image("alpine:3.20"), "alpine:3.20")
const registered = { type: "lxc", app_watches: [{ installed_via: "oci_image" }] }
assert.equal(guestImageOs({ ...registered, image_os: "ghcr.io/org/demo:v1" }), "demo:v1")
assert.equal(guestImageOs({ type: "lxc", app_watches: [{ installed_via: "docker" }], image_os: "Debian GNU/Linux" }), "Debian GNU/Linux")
for (const missing of [undefined, null, "", "  "]) {
  assert.equal(image(missing), undefined)
  assert.equal(guestImageOs({ type: "qemu", image_os: missing }), undefined)
}
for (const name of ["Debian 12", "Ubuntu 24.04", "Alpine 3.20", "Debian GNU/Linux 13"]) {
  for (const type of ["lxc", "qemu"]) assert.equal(guestImageOs({ type, image_os: name }), name)
}
console.log("PASS guest image and OS labels: registry ports, tags, digests, missing data and OS names")
