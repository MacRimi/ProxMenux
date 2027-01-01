# OCI application validation

<!-- Generated from oci/catalog/verification.json by .github/scripts/oci_validation.py. Do not edit by hand. -->

140 applications of the OCI catalog have been tested for real: 72 in the ProxMenux lab and 72 by the community. The OCI installer shows them as verified, with a ✓ in the lists.

Each test describes the scenario that was run and names the image it ran on. It does not cover every possible configuration of the application, and a newer image has not been tested until someone reports it.

## Taking part

Any application that is not listed here is open for testing.

1. Check the [ProxMenux Roadmap](https://github.com/users/MacRimi/projects/1) to see which applications someone is already testing. With access to the board, create a card for the application and move it to In progress while you test it.
2. Test the application with the OCI manager and fill in the [OCI validation report](https://github.com/MacRimi/ProxMenux/issues/new?template=oci-validation.yml). The report records the image and the exact scenario: install mode, storage, network and GPU.
3. A reviewer reads the report and comments `/validated` on it. The application is then added to this list with your GitHub user and shown as verified in the OCI installer, and the report is closed.

Reviewers are listed in [.github/oci-validation-reviewers](../.github/oci-validation-reviewers), and a reviewer does not validate their own report. A validation can also be added with a pull request that adds the entry to `oci/catalog/verification.json` and regenerates this file with `python3 .github/scripts/oci_validation.py render`; CI checks that the entry credits the author of the pull request.

An application that cannot be validated for a reason outside the tester's hands — hardware nobody has, something only Docker provides, a fix still pending in ProxMenux — moves to Blocked on the board, with a line saying why and what would make it worth trying again.

Questions and ideas about OCI testing go in [discussion #440](https://github.com/MacRimi/ProxMenux/discussions/440).

## Tested by the community

| Application | Tested by | Date | Image | Scenario | Report |
|---|---|---|---|---|---|
| AceStream HTTP Proxy | [@WRCAs](https://github.com/WRCAs) | 2026-12-06 | `df18b2cd` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image OCI · ghcr.io/martinbjeldbak/acestream-http-proxy:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/777) |
| Actual Budget | [@jcastro](https://github.com/jcastro) | 2026-12-26 | `01c6e43e8067` | PVE 9.3.1 amd64, OCI defaults with isolated static IPv4, unprivileged LXC, managed ZFS volume, no GPU. Chrome sign-in page over localhost. Set a test password via API and verified login after restart and vzdump restore to another VMID with OCI registration. | — |
| Apache Guacamole | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `50484043eadd` | PVE 9.2 amd64/ZFS; default/advanced; browser login and real SSH; private guacd/DB; restart/Modify; 1.6 refresh and controlled rollback; four-member backup/restore/Manage; Remove/PBS cleanup; official image mirror verified. | — |
| Baserow | [@jcastro](https://github.com/jcastro) | 2026-11-08 | `d10301e2dc5e` | PVE 9.2 amd64/ZFS; default/advanced static IPv4; browser login/workspace; 256 MiB upload SHA, no OOM; 512 MiB /tmp; delayed restarts/Modify; managed 3-CT backup/restore/Manage; host data. Tested with #619/#620; other architectures/storage untested. | — |
| Beszel | [@WRCAs](https://github.com/WRCAs) | 2026-12-23 | `d436e1a3fd53` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image henrygd/beszel:latest (v0.21.2) | [Report](https://github.com/MacRimi/ProxMenux/issues/847) |
| Bichon | [@WRCAs](https://github.com/WRCAs) | 2026-12-28 | `74abd7d2` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image docker.io/rustmailer/bichon:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/954) |
| changedetection.io | [@WRCAs](https://github.com/WRCAs) | 2026-12-06 | `fac490f8` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image OCI · lscr.io/linuxserver/changedetection.io:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/774) |
| Cloudflared | [@WRCAs](https://github.com/WRCAs) | 2026-12-25 | `ea4bf825a1e2` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image wisdomsky/cloudflared-web:latest (2026.12.2) | [Report](https://github.com/MacRimi/ProxMenux/issues/845) |
| Cloudreve | [@jcastro](https://github.com/jcastro) | 2026-12-26 | `5d48be31e9d8` | PVE 9.3.1 amd64, OCI defaults, unprivileged LXC, managed volume, DHCP, no GPU. Cloudreve sign-in screen in Chrome, HTTP 200 after restart. Restored a vzdump backup and verified the volume marker and OCI registration. | — |
| CUPS Print Server | [@WRCAs](https://github.com/WRCAs) | 2026-12-28 | `de0a4709` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image ydkn/cups:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/953) |
| Dispatcharr | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `3716ebb0aba1` | PVE 9.2.32 amd64/ZFS; default/advanced, Chrome login, channel group/reboot, in-place Modify, cold restore/Manage, same-digest no-op and 0.34.0 to 0.34.1 update preserved data, resources, MAC/IP and storage. PostgreSQL, Redis and Daphne remained on loopback. | — |
| Documenso | [@jcastro](https://github.com/jcastro) | 2026-12-10 | `f9976d2142d3` | PVE 9.3.1 amd64/ZFS; default install with SMTP, account verification, login, PKCS#12 and signed PDF. Advanced, reboot, Modify, unchanged-image Update and two-CT backup/restore passed on the prior digest. ARM64 manifest only. | — |
| Ente Photos | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `5224466c15f7` | PVE 9.2 amd64/ZFS; default/advanced; browser page, real OTP auth and Museum-configured S3; managed/host data; restart/Modify; cached refresh and automatic readiness rollback; five-CT backup/restore/Manage. S3 host data external; browser password/SRP and uploads not tested. | — |
| Forgejo | [@WRCAs](https://github.com/WRCAs) | 2026-12-28 | `f9b2824c` | Advanced configuration · Volume on Proxmox storage · DHCP · No GPU · Proxmox VE 9.3.1 · image codeberg.org/forgejo/forgejo:17 | [Report](https://github.com/MacRimi/ProxMenux/issues/955) |
| GitLab CE | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `60fc37e470ac` | PVE 9.2 amd64/ZFS; default/advanced managed storage; browser/root login; restart; CPU/RAM/timezone Modify; cached recreation; native failed-candidate recovery; backup/restore/Manage; Remove/PBS audit. Host-bind not offered. CLI trigger and cross-release upgrades not E2E-tested. | — |
| Glances | [@Vaso73](https://github.com/Vaso73) | 2026-09-27 | — | — | [Report](https://github.com/MacRimi/ProxMenux/discussions/392#discussioncomment-18623868) |
| Gotify | [@jcastro](https://github.com/jcastro) | 2026-12-26 | `52ef667159da` | PVE 9.3.1 amd64, OCI defaults with isolated static IPv4, unprivileged LXC, managed ZFS volume, no GPU. Chrome login page. Generated admin password and test notification verified via API after restart and vzdump restore to another VMID with OCI registration. | — |
| Halogen Flash Server | [@casa-72](https://github.com/casa-72) | 2026-12-14 | — | Tested by the requester on Proxmox VE 9 with an AMD Ryzen AI Max (Strix Halo, gfx1151) GPU. | [Report](https://github.com/MacRimi/ProxMenux/discussions/440#discussioncomment-20375607) |
| Hermes | [@WRCAs](https://github.com/WRCAs) | 2026-12-23 | `fd346b664ce0` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image nousresearch/hermes-agent:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/849) |
| HolyArrs | [@jcastro](https://github.com/jcastro) | 2026-11-11 | `112c3f03d8ce` | PVE 9.2 amd64/ZFS; default/advanced/PUID/PGID, managed/host media; owner login, Chrome setup/Explore/movie details and metadata; restart/Modify; 1.0.18 to 1.0.19/no-op; backup/restore/Manage and readiness rollback. Fresh install validates automatic DNS files. Downloads/playback/ARM not tested. | — |
| Homarr | [@WRCAs](https://github.com/WRCAs) | 2026-12-06 | `3ccdbdb8` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image OCI · ghcr.io/homarr-labs/homarr:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/772) |
| Internxt WebDAV | [@jcastro](https://github.com/jcastro) | 2026-12-11 | `b8fd9bdcdef3` | PVE 9.3.1 amd64/ZFS; real login and transfer, restart, Modify, update/rollback. With the upstream TLS helper and simulated login, the same certificate survived v1.6.12 to v1.6.13 and alternate-VMID backup/restore. ARM64 manifest only; live TOTP untested. | — |
| Jellyfin | [@WRCAs](https://github.com/WRCAs) | 2026-12-23 | `3d818f19fe11` | Advanced configuration · Both · Static address · Intel · Proxmox VE 9.3.1 · image jellyfin/jellyfin:latest (12.4.0) | [Report](https://github.com/MacRimi/ProxMenux/issues/850) |
| Jellystat | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `e61c759ec706` | PVE 9.2.32 amd64/ZFS; default/advanced, private PostgreSQL, Chrome and login. Reboot, CPU/RAM Modify, host-bind app backup, native backup/restore of both CTs into OCI Manage and same-digest stack Update passed. Changed digest and rollback were not exercised. | — |
| Joplin Server | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `e99c6fe49c78` | PVE 9.2.32 amd64/ZFS; default/advanced, Chrome admin login, API and profile edit, private PostgreSQL. Dependency-first restart and cold two-CT restore/Manage kept access and profile. CPU/RAM Modify and stock same-digest Update kept both native configs; Remove/PBS checked. | — |
| KitchenOwl | [@jcastro](https://github.com/jcastro) | 2026-12-20 | `3176b208cb0f` | PVE 9.3.1 amd64, directory storage. KitchenOwl v0.9.1 on two unprivileged CTs. HTTP 8080, Chrome login and shopping list. Managed volume and advanced host path, restart, RAM edit, unchanged-image Update, Recreate, backup and restore to new IDs, removal. | — |
| Kutt | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `0ddd5ee76e21` | PVE 9.2.32 amd64/ZFS. Default/advanced, SQLite and host CSS, Chrome login via HTTPS; direct HTTP rejects Secure cookie. Link redirect, restart, CPU/RAM Modify, cold restore in Manage and image update 3.2.5 to 3.2.6 preserved login and data. | — |
| Lastboard | [@jcastro](https://github.com/jcastro) | 2026-11-06 | `33501ce2e281` | PVE 9.2/amd64/ZFS: default/advanced OCI-compose install; browser login; managed/host data, PUID/PGID, restart, Modify, 1.10.1 to 1.10.2 update, failed-health rollback, managed backup/restore to new VMID/Manage, removal. ARM64 manifest only; optional integrations untested. | — |
| listmonk | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `7fb5a41120ab` | PVE 9.2 amd64/ZFS; default/advanced; generated login, lists/media; managed/host data; restart/Modify; 6.1 to 6.2 and controlled rollback using verified official cached images; full-group backup/restore/Manage; Remove/PBS cleanup. | — |
| macOS | [@jcastro](https://github.com/jcastro) | 2026-11-08 | `08d1bcaac74a` | PVE 9.2 Intel amd64/ZFS; Sequoia Recovery, KVM/browser, guest HTTPS and APFS file; default/advanced, managed/host storage; restart/CPU-RAM Modify; 3.11 to 3.12, backup/restore/Manage and readiness rollback. Full desktop installation/login, AMD and GPU not tested. | — |
| Mailpit | [@jcastro](https://github.com/jcastro) | 2026-12-26 | `c77114b22db5` | PVE 9.3.1 amd64, OCI defaults with isolated static IPv4, unprivileged LXC, managed ZFS volume, no GPU. Captured a local SMTP message in Chrome. Verified it via API after restart and vzdump restore to another VMID with OCI registration. | — |
| May | [@aly-06](https://github.com/aly-06) | 2026-12-15 | — | Checked by the requester on Proxmox VE 9. | [Report](https://github.com/MacRimi/ProxMenux/discussions/440#discussioncomment-20429396) |
| miniserve | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `70de52ea4754` | PVE 9.2/amd64/ZFS: default/advanced; browser and HTTP files; managed/host persistence, restart, Modify; 0.34.0 to 0.35.0 update/no-op/rollback; managed backup/restore to new VMID/Manage; Remove. ARM64 manifest only; optional authentication untested. | — |
| MovieClaw | [@jcastro](https://github.com/jcastro) | 2026-12-09 | `c3e687352755` | PVE 9.3.1 amd64/ZFS: default and advanced installs; Chrome setup and admin login; managed data and three host binds; reboot and in-place CPU/RAM Modify; restore to another VMID in OCI Manage; 0.52.3 to 0.52.4 update, forced startup failure and automatic recovery. ARM64 manifest only; GPU untested. | — |
| MusicGrabber | [@aly-06](https://github.com/aly-06) | 2026-12-15 | — | Checked by the requester on Proxmox VE 9. | [Report](https://github.com/MacRimi/ProxMenux/discussions/440#discussioncomment-20429379) |
| NetAlertX | [@WRCAs](https://github.com/WRCAs) | 2026-12-23 | `484e54dbbcbc` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image ghcr.io/netalertx/netalertx:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/846) |
| netboot.xyz | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `a3af92f8447d` | PVE 9.2.32 amd64/ZFS; clean DHCP install retried DNS and downloaded menus once. HTTP 200 and TFTP worked after reboot with identical files and timestamps. Prior isolated SeaBIOS PXE reached Debian 13 installer; host-bind, same-digest update and Remove passed. | — |
| nextDash | [@jcastro](https://github.com/jcastro) | 2026-12-25 | `3119b51f9019` | Advanced configuration · Volume on Proxmox storage · DHCP · No GPU · Proxmox VE 9.3.1 amd64 · ghcr.io/jordibrouwer/nextdash:latest · Verified the dashboard in Chrome. A bookmark persisted across a restart and an update from 1.37.0 to 1.38.0. | — |
| OmniTools | [@jcastro](https://github.com/jcastro) | 2026-11-22 | `60fc4617ab04` | PVE 9.2.32 amd64/ZFS/DHCP. Default and advanced installs, Chrome JPEG/PNG, PDF merge and trusted-origin video compression, in-place CPU/RAM changes, reboot, restore/Manage, 0.6.0 to latest and automatic rollback on failed startup health check. | [Report](https://github.com/MacRimi/ProxMenux/discussions/440#discussioncomment-19816860) |
| Open WebUI | [@WRCAs](https://github.com/WRCAs) | 2026-12-06 | `1d4d7119` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image OCI · ghcr.io/open-webui/open-webui:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/773) |
| OpenCloud | [@jcastro](https://github.com/jcastro) | 2026-11-27 | `8474a6ece9e0` | PVE 9.3.1 amd64/ZFS. Chrome upload and read after reboot on managed storage and TrueNAS NFS 4.2/noac, with xattrs verified. Managed backup restored to another CT and opened the file. NAS file excluded from CT backup and kept on Remove. Prior validation also confirmed image updates. | [Report](https://github.com/MacRimi/ProxMenux/discussions/440#discussioncomment-19902914) |
| openNutrition | [@aly-06](https://github.com/aly-06) | 2026-12-15 | — | Checked by the requester on Proxmox VE 9. | [Report](https://github.com/MacRimi/ProxMenux/discussions/440#discussioncomment-20429607) |
| OpenProject | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `2d9a77fd8b77` | PVE 9.2.32 amd64/ZFS; default/advanced, admin reset, project/task and host-bind attachment, loopback-only internal ports. Restart, CPU/RAM Modify, stock same-digest Update and cold restore/Manage preserved project/attachment and restarted PostgreSQL with corrected permissions. | — |
| OpenTodo | [@jcastro](https://github.com/jcastro) | 2026-12-25 | `98cea7764c9f` | Advanced configuration · Volume on Proxmox storage · DHCP · No GPU · Proxmox VE 9.3.1 amd64 · ghcr.io/opentodoapp/opentodo:stable · Registered with the generated setup token. Login and a saved task survived a restart and an update from 1.28.0 to 1.29.0. | — |
| Paperless-GPT | [@jcastro](https://github.com/jcastro) | 2026-12-26 | `e87a91b70908` | Default and advanced · Proxmox VE 9.3.1 amd64 · DHCP · Three managed volumes · No GPU · ghcr.io/icereed/paperless-gpt:latest · Verified in Chrome. Read a synthetic document and tag via Paperless-ngx, generated a title with local Ollama and saved settings and a prompt. | — |
| Papyra | [@WRCAs](https://github.com/WRCAs) | 2026-12-06 | `789b81f1` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image OCI · docker.io/lyfie/papyra:v1.2.0 | [Report](https://github.com/MacRimi/ProxMenux/issues/776) |
| PeerTube | [@jcastro](https://github.com/jcastro) | 2026-11-20 | `8baefef245da` | PVE 9.2.32 amd64/ZFS; advanced install, 32 GiB data, Redis 8 auth and rejected invalid hostnames; HTTPS via Caddy with verified local CA and default proxy trust; admin login, private upload/HLS; cold backup and Manage restore to new IDs, same HTTPS origin, login, media and Redis auth. | — |
| Plex | [@WRCAs](https://github.com/WRCAs) | 2026-12-23 | `e7066a01f80f` | Advanced configuration · Volume on Proxmox storage · Static address · AMD · Proxmox VE 9.3.1 · image plexinc/pms-docker:latest (1.43.6.11212-fa660d0cd) | [Report](https://github.com/MacRimi/ProxMenux/issues/851) |
| Plik | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `7b450ff320b3` | PVE amd64/ZFS; native install, Chrome, anonymous upload/download confirmed, managed and host volumes, restart, CPU/RAM Modify and same-image no-op. Verified-cache upgrade kept data and settings; cold restore adopted in OCI Manage and served the same upload. | — |
| PocketBase | [@Vaso73](https://github.com/Vaso73) | 2026-09-27 | — | — | [Report](https://github.com/MacRimi/ProxMenux/discussions/392#discussioncomment-18623868) |
| Poznote | [@jcastro](https://github.com/jcastro) | 2026-12-26 | `6ea680d508d0` | PVE 9.3.1 amd64, OCI defaults, unprivileged LXC, managed volume, DHCP, no GPU. HTTP 200 after restart, signed in to Poznote in Chrome. Restored a vzdump backup and verified the volume marker and OCI registration. | — |
| PrivateBin | [@jcastro](https://github.com/jcastro) | 2026-12-09 | `5f612ad8c4c1` | PVE 9.3.1 amd64/ZFS: default and advanced, Chrome decryption, managed/host-bind storage, reboot and CPU/RAM Modify, restore into another VMID in OCI Manage, 2.1.0 to 2.1.1 update and forced startup recovery. Removed test guests; host data survived Remove. ARM64 manifest only. | — |
| Rallly | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `2c35b8ec567a` | PVE amd64/ZFS; private PostgreSQL 18, SMTP OTP in Chrome, allowlist rejected a nonmatching email, initial admin claimed the role, support email configured. Prior poll persisted through restart, in-place Modify, cold restore and same-image update. | — |
| Recyclarr | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `1a8370c4e830` | PVE 9.2/amd64/ZFS: default/advanced OCI-compose; cron/CLI and sync to temporary Radarr; managed/host persistence, UID 1000, restart, Modify; 8.7.3 to 8.8.1 update/no-op/rollback; managed backup/restore to new VMID/Manage; Remove. Internet required. ARM64 manifest only. | — |
| Restreamer | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `9bced1da8a42` | PVE 9.2/amd64/ZFS: default/advanced; browser/API login; config/media persistence, restart, Modify; 2.11.0 to 2.12.0 update (served JS changed), no-op/rollback; managed backup/restore to new VMID/Manage; Remove. ARM64 manifest only; GPU/publishing untested. | — |
| Roundcube | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `47f63977a1a1` | PVE amd64/ZFS; default setup asked for IMAP/SMTP ports and applied SSL 993/465. Real 1.7.5 to 1.7.6 update retained the generated DES key and endpoints. Earlier browser mail login/read/send, SQLite and restore verified with the disposable mail fixture. | — |
| Scrutiny | [@WRCAs](https://github.com/WRCAs) | 2026-12-28 | `0f11899b` | Advanced configuration · Volume on Proxmox storage · DHCP · No GPU · Proxmox VE 9.3.1 · image ghcr.io/analogj/scrutiny:latest-omnibus | [Report](https://github.com/MacRimi/ProxMenux/issues/957) |
| Seafile CE | [@jcastro](https://github.com/jcastro) | 2026-11-20 | `fe1f111e93f8` | PVE 9.2 amd64/ZFS: default/advanced; active Go file server, browser/API and byte-exact transfers; managed/host storage, restart/Modify; 13.0.29 to 13.0.30 and no-op; backup/restore of all three CTs into Manage; cleanup and PBS check. Host bind stored separately. | — |
| SearXNG | [@WRCAs](https://github.com/WRCAs) | 2026-12-06 | `aec94a68` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image OCI · searxng/searxng:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/775) |
| Semaphore UI | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `426816c986cc` | PVE 9.2 amd64/ZFS; default and advanced; managed/host persistence; browser login; restart/Modify; 2.19.16 to 2.19.17; rollback; backup/restore/Manage; removal and PBS cleanup. | — |
| Shlink | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `248d38c8d7fd` | PVE 9.2.32 amd64/ZFS; default/advanced, private PostgreSQL 18, generated key and real link/redirect. Reboot, cold two-CT restore/Manage, writable restored DB, CPU/RAM Modify and stock same-digest Update passed. Remove/disks/PBS checked. | — |
| Snipe-IT | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `2917d721b97e` | PVE 9.2 amd64/ZFS; default/advanced; browser login and inventory; managed/host uploads; restart/Modify; native 8.8.2 to 8.8.3; rollback; full-group backup/restore/Manage; removal/PBS cleanup. | — |
| Stirling-PDF | [@WRCAs](https://github.com/WRCAs) | 2026-12-28 | `5f31be8f` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image ghcr.io/stirling-tools/stirling-pdf:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/956) |
| StopLiga | [@jcastro](https://github.com/jcastro) | 2026-11-08 | `9332aa8ad286` | PVE 9.2 amd64/ZFS; UniFi dry-run authentication/health; default/advanced, managed data, restart/Modify, 0.1.29 to 0.1.30, rollback, backup/restore/Manage and removal. No router writes or arm64 runtime test. | — |
| Tailscale | [@WRCAs](https://github.com/WRCAs) | 2026-12-06 | `91b7c58c` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image OCI · tailscale/tailscale:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/771) |
| TeslaMate | [@jcastro](https://github.com/jcastro) | 2026-10-29 | `c85b3d447502` | MS03/amd64: default and advanced install, browser login, volumes/restart, Modify, 4.3 to 4.4 update, controlled rollback, native backup/restore to new VMIDs and removal. No vehicle tokens used. | — |
| TP-Link Omada Controller | [@danibauti94](https://github.com/danibauti94) | 2026-11-23 | `9f0fb0da0106` | amd64/PVE: native OCI LXC built from an existing controller dataset; the HTTPS UI on 8043 and /api/info answered after a clean restart, and host networking kept the LAN discovery ports. | [Report](https://github.com/MacRimi/ProxMenux/discussions/440#discussioncomment-19829190) |
| Tunarr | [@jcastro](https://github.com/jcastro) | 2026-11-21 | `50919e89db8c` | PVE 9.2.32 amd64/ZFS; default/advanced, Chrome and FFmpeg. The managed SQLite DB and a real channel survived reboot, CPU/RAM Modify, same-digest Update, a 2026.11.1→2026.11.2 image upgrade and cold backup/restore to another VMID in OCI Manage. | — |
| Unmanic | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `b249cba0d773` | PVE 9.2/amd64/ZFS: default/advanced; browser/API; managed/host library, UID/GID 1000/1001, restart, FFmpeg CPU encode, Modify; 0.4.0 to 0.4.1 update/no-op/rollback; managed backup/restore to new VMID/Manage; Remove. ARM64 manifest only; GPU/full plugin flows untested. | — |
| Wealthfolio | [@WRCAs](https://github.com/WRCAs) | 2026-12-23 | `631a1fec9ce3` | Advanced configuration · Volume on Proxmox storage · Static address · No GPU · Proxmox VE 9.3.1 · image docker.io/wealthfolio/wealthfolio:latest | [Report](https://github.com/MacRimi/ProxMenux/issues/848) |
| Wizarr | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `5e1b78572088` | PVE 9.2/amd64/ZFS: default and advanced OCI-compose; browser admin login; managed/host data, UID/GID, restart, Modify; 2026.10.0 to 2026.10.1 update/no-op/rollback; managed backup/restore to new VMID/Manage; Remove. ARM64 manifest only; media integrations untested. | — |
| YOURLS | [@jcastro](https://github.com/jcastro) | 2026-11-07 | `774dc1d1f421` | PVE 9.2 amd64/ZFS; default/advanced; browser login and redirect; managed/host data; restart/Modify; live coordinated update; controlled rollback with verified cached images; whole-group backup/restore/Manage; Remove/PBS cleanup. | — |

## Tested in the ProxMenux lab

| Application | Category |
|---|---|
| 2FAuth | Authentication & Security |
| AdGuard Home | Adblock & DNS |
| AdGuard Home Sync | Adblock & DNS |
| Alby Hub ✨ | Finance & Budgeting |
| Alist | Files & Sharing |
| aMule | Downloads |
| ArchiveBox | Documents & Notes |
| Authentik | Authentication & Security |
| BookOrbit | Documents & Notes |
| ChromeOS Flex | Browsers & Web Desktops |
| Chromium | Browsers & Web Desktops |
| CodeProject.AI Server | AI / Coding & Dev-Tools |
| CopyParty | Files & Sharing |
| Crafty | Gaming & Leisure |
| ddclient | Adblock & DNS |
| Duplicati | Backup & Recovery |
| Etherpad | Documents & Notes |
| FileBrowser Quantum | Files & Sharing |
| Firefly III | Finance & Budgeting |
| FlareSolverr | *Arr Suite |
| FlexGet | *Arr Suite |
| Frigate | NVR & Cameras |
| Grafana | Monitoring & Analytics |
| HAOS One | IoT & Smart Home |
| HedgeDoc | Documents & Notes |
| Immich | Media & Streaming |
| JDownloader | Downloads |
| Jenkins CI/CD | AI / Coding & Dev-Tools |
| Karakeep | Documents & Notes |
| KROMA | Media & Streaming |
| Linkwarden | Documents & Notes |
| MariaDB | Databases |
| May | Finance & Budgeting |
| Memos | Documents & Notes |
| Mindwtr | Productivity & Workflows |
| MineOS | Gaming & Leisure |
| Motioneye | NVR & Cameras |
| MusicGrabber | Downloads |
| Navidrome | Media & Streaming |
| Nextcloud | Productivity & Workflows |
| Nextcloud + PostgreSQL | Productivity & Workflows |
| OpenList | Files & Sharing |
| openNutrition | Productivity & Workflows |
| OpenSSH Server | Remote Access & VPN |
| Paperless-ngx | Productivity & Workflows |
| phpMyAdmin | Databases |
| Planka | Productivity & Workflows |
| Prowlarr | *Arr Suite |
| Proxmox Backup Server | Backup & Recovery |
| Proxmox Datacenter Manager | Host Management |
| Proxmox Mail Gateway | Authentication & Security |
| qBittorrent | Downloads |
| Rclone WebUI | Backup & Recovery |
| Real-Debrid Torrent Client | Downloads |
| Scanopy | Network & Firewall |
| ShareCoveX | Files & Sharing |
| SnapOtter | Media & Streaming |
| Sonarr | *Arr Suite |
| Strata | AI / Coding & Dev-Tools |
| Subsyncarr | *Arr Suite |
| Sure | Finance & Budgeting |
| Tandoor Recipes | Productivity & Workflows |
| The Lounge | Communication & Community |
| TP-Link Omada Controller | Network & Firewall |
| Trilium | Documents & Notes |
| UniFi Network Application | Network & Firewall |
| Vaultwarden | Authentication & Security |
| Vikunja | Productivity & Workflows |
| Windows | Browsers & Web Desktops |
| WireGuard | Remote Access & VPN |
| WireGuard Easy | Remote Access & VPN |
| Yamtrack | Media & Streaming |
