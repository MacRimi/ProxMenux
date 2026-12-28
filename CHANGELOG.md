
## 2026-12-27

### New version ProxMenux v1.3.1

![ProxMenux 1.3.1](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_131.png)

ProxMenux 1.3.1 updates the Nextcloud, Paperless, Tandoor and Immich stacks of **OCI manager Apps** as a whole from the menu, ProxMenux Monitor and scheduled updates. Post-install keeps the repositories and the kernel defaults of each host. ProxMenux Monitor can listen on a single address or only on the host, behind a reverse proxy, and its Secure Gateway can also run as an OCI app with the official Tailscale image. This release also hardens host backups in ProxMenux Monitor, so updating is recommended.

A special thank you goes to [@jcastro](https://github.com/jcastro), [@f3rs3n](https://github.com/f3rs3n), [@MaEscalanteHe](https://github.com/MaEscalanteHe) and [@WRCAs](https://github.com/WRCAs) for their contributions, to Prerit Pathak and VulnCheck for reporting security issues responsibly, and to everyone who reported a problem or tested the changes.

---

## 📦 OCI manager Apps

- **Nextcloud, Paperless, Tandoor and Immich stacks update as a whole** (reported on Telegram and in [#843](https://github.com/MacRimi/ProxMenux/issues/843)): a stack where an earlier update replaced only some of its containers is offered for update in the menu, the Monitor and scheduled updates, and its remaining containers are updated together with the rest.
- **The update mark of a stack follows its members** (reported on Telegram): when a member of a stack, such as the database of Overleaf, is updated, the menu and the Monitor check the application again, so its update mark matches what is installed.
- **Tailscale starts with fewer resources**: new installs of the Tailscale app take 1 core, 512 MB of memory, a 2 GB disk and a 1 GB volume for its state.
- **The catalog follows the host architecture** ([PR #867](https://github.com/MacRimi/ProxMenux/pull/867) and [PR #872](https://github.com/MacRimi/ProxMenux/pull/872), contributed by [@jcastro](https://github.com/jcastro)): the Monitor catalog and the menu search use the active OCI catalog and offer only the apps whose images run on the host. The Monitor catalog includes listmonk ([PR #864](https://github.com/MacRimi/ProxMenux/pull/864)).
- **Sound devices in OCI apps** ([#857](https://github.com/MacRimi/ProxMenux/issues/857)): updates and Modify keep the ALSA sound nodes of a container, whether they were added one by one or `/dev/snd` came as a whole from a Compose file.
- **Change the image tag of an app** (new, suggested in [discussion #812](https://github.com/MacRimi/ProxMenux/discussions/812)) ([PR #877](https://github.com/MacRimi/ProxMenux/pull/877), contributed by [@jcastro](https://github.com/jcastro)): Change image tag in Manage installed OCI applications of the ProxMenux menu moves an eligible standalone OCI app to another tag of the same image, such as a newer fixed version. It shows the architecture and digest before confirming and runs as an update, with its backup, health check and recovery.
- **Catalog apps follow their new versions**: Nutify, Authelia, Backrest, EMQX, HedgeDoc, Jaeger, Grafana Loki, Papyra, RustFS, Toxiproxy, Valkey, VictoriaLogs and Dell iDRAC Fan Controller install from their moving tag, and Apache Guacamole, Icecast, Typesense, CopyParty, Index-TTS, OpenClaw and TurboDiffusion follow their releases, so the menu and the Monitor offer each new version. An app installed earlier on a fixed version moves over with Change image tag, and the Monitor names the release a tracked app runs.
- **External build reports for OCI apps** (new, suggested in [discussion #778](https://github.com/MacRimi/ProxMenux/discussions/778)) ([PR #926](https://github.com/MacRimi/ProxMenux/pull/926), contributed by [@jcastro](https://github.com/jcastro)): the Updates tab of a single-container OCI app can show the result of an external build and test report, a root-owned local JSON file written by your own builder, checked against the installed image. It is for information only and never changes updates; the Monitor README describes the format.
- **Variables written as lxc.environment lines** (reported on Telegram): a variable added by hand in Proxmox with the classic `lxc.environment: NAME=value` line, as many Vaultwarden guides show, is taken by updates and Modify as a variable of the app, like `lxc.environment.runtime`, without showing its value, so updates and Modify go ahead.
- **Stack health checks keep to the startup time** ([PR #898](https://github.com/MacRimi/ProxMenux/pull/898), contributed by [@jcastro](https://github.com/jcastro)): the exec health checks of native stack members use the remaining startup time of the service, the probe stops when that time runs out, and a late result does not mark the member ready.
- **New applications on ARM hosts** ([PR #899](https://github.com/MacRimi/ProxMenux/pull/899), contributed by [@jcastro](https://github.com/jcastro)): the New applications count of the menu counts only the apps the host can run, so it clears after opening the list.
- **Community validations** ([PR #871](https://github.com/MacRimi/ProxMenux/pull/871), [PR #878](https://github.com/MacRimi/ProxMenux/pull/878) and [PR #900](https://github.com/MacRimi/ProxMenux/pull/900), contributed by [@jcastro](https://github.com/jcastro)): nextDash, OpenTodo, Cloudreve, Poznote, Actual Budget, Gotify and Mailpit read *Verified* after community tests of their installation, restart and restore.

## 🧭 OCI catalog — new applications

- **Paperless-GPT joins the catalog** (suggested in [discussion #440](https://github.com/MacRimi/ProxMenux/discussions/440)) ([PR #882](https://github.com/MacRimi/ProxMenux/pull/882), contributed by [@jcastro](https://github.com/jcastro)): suggests titles, tags, dates and correspondents and runs OCR with a vision model for an existing Paperless-ngx library, through its API. The installation asks for the Paperless-ngx address and API token and a text model and provider, and installs neither Paperless-ngx nor a model server. Its interface has no login, so it belongs on a trusted network or behind a reverse proxy with authentication.

## 🔒 Security

- **Host backups and notifications are hardened** (reported by Prerit Pathak and VulnCheck): Borg and PBS destinations, backup jobs and SSH keys check every value before it is saved, each saved password or key is used only with the server and certificate it was saved for, and notifications read the system journal in a safer way.
- **Host backup administration needs an administrator**: adding or changing backup destinations and PBS servers, restoring or downloading a host backup, and setting up, changing or downloading the PBS encryption key need an administrator account. Other profiles with backup permission back up to the destinations an administrator saved.

## 🖥️ ProxMenux Monitor

- **Listen address** (new): Settings → Monitor Listen Address in the ProxMenux menu sets where the Monitor accepts connections: every interface (the default), one address of the host, or the host only, behind a reverse proxy. ProxMenux scripts on the host keep reaching the Monitor on 127.0.0.1.
- **Intel iGPU SR-IOV** (new): Intel iGPU SR-IOV in the GPU menu and on the GPU card of the Monitor splits a supported Intel iGPU (Tiger Lake to Panther Lake, on Proxmox VE with kernel 7.0 or later) into up to 7 virtual GPUs for VMs, using the driver of the kernel. The iGPU stays with the host and its LXC containers, and everything is undone from the same place.
- **Intel GPUs on the xe driver**: the Monitor shows the usage, engines, processes and power of an Intel GPU driven by xe, as it does with i915.
- **Every failed login is notified** (reported on Telegram): each failed login to SSH, the Proxmox VE web interface or API in any realm, ProxMenux Monitor, su, sudo or a local console is its own notification, sent at once with the user and where it came from.
- **Proxmox VE sessions renew cleanly** ([PR #855](https://github.com/MacRimi/ProxMenux/pull/855), contributed by [@f3rs3n](https://github.com/f3rs3n)): the Monitor renews a Proxmox VE session only while you are signed in, and a refused renewal shows the sign-in screen.
- **Secure Gateway in an LXC or as an OCI app** (new, suggested in [#853](https://github.com/MacRimi/ProxMenux/issues/853)): the Security page installs the Secure Gateway as the Alpine LXC, the default, or as an OCI app with the official Tailscale image, set up as Tailscale documents it. A Tailscale app installed from the catalog is also managed as a gateway. Deploying, connecting or changing the key of a gateway needs an administrator account.
- **Check now for host updates** (new, suggested in [#841](https://github.com/MacRimi/ProxMenux/issues/841)) ([PR #912](https://github.com/MacRimi/ProxMenux/pull/912), contributed by [@jcastro](https://github.com/jcastro)): the Available updates row of the dashboard and the updates list refresh the package lists of the host on demand and count the updates again.
- **A half-installed kernel is named as the cause**: when a kernel package is half-installed or half-configured, the reboot check of System updates says so and suggests `dpkg --configure -a` to finish the installation.
- **The LXC terminal shows any shell prompt** ([#844](https://github.com/MacRimi/ProxMenux/issues/844)): the terminal of a container shows its prompt whatever its format, such as the default `~ #` of Alpine.
- **One terminal key bar on any device** (new, suggested in [#916](https://github.com/MacRimi/ProxMenux/issues/916)) ([PR #919](https://github.com/MacRimi/ProxMenux/pull/919) and [PR #937](https://github.com/MacRimi/ProxMenux/pull/937), contributed by [@jcastro](https://github.com/jcastro)): the Terminal tab, the LXC console and interactive script windows share the key bar with ESC, TAB, SPACE, arrows, Enter and Ctrl shortcuts, which appears on phones and touch tablets. Settings → Miscellaneous can also show it on desktop; the choice applies to the current browser.
- **Proxmox events follow the log period** (reported in [discussion #103](https://github.com/MacRimi/ProxMenux/discussions/103)) ([PR #915](https://github.com/MacRimi/ProxMenux/pull/915), contributed by [@jcastro](https://github.com/jcastro)): the System Logs page shows, counts and exports Proxmox events only from the selected period, like the journal entries. When only the events cannot be read, the journal entries still load and export, with a notice.
- **Docker updates follow republished tags** ([#852](https://github.com/MacRimi/ProxMenux/issues/852)): an image whose tag was republished with the same build is not reported as an update.
- **No pending beta update after leaving the beta** (reported in [#936](https://github.com/MacRimi/ProxMenux/issues/936)): once the host leaves the beta, the Monitor clears its pending beta update.
- **LXC update information stays current** (new) ([PR #816](https://github.com/MacRimi/ProxMenux/pull/816), contributed by [@MaEscalanteHe](https://github.com/MaEscalanteHe)): Settings → LXC Update Detection schedules the automatic check every 6, 12 or 24 hours, with an optional start time, and keeps its schedule across Monitor restarts. Check now, an icon next to the VMs & LXCs title, runs the full check at once for users who can run updates, with a 5-minute cooldown and without starting stopped containers. Packages updated inside an LXC outside ProxMenux, such as with `apt upgrade`, clear their count within minutes.
- **LXC security counts follow the last check** ([PR #910](https://github.com/MacRimi/ProxMenux/pull/910), contributed by [@jcastro](https://github.com/jcastro)): while an LXC update check has failed or is pending, the Monitor hides the security update count of the previous check, and a successful check shows the new one.
- **LXC updates in the API** ([#854](https://github.com/MacRimi/ProxMenux/issues/854)): the API reference documents the update fields of `GET /api/vms`, and the Home Assistant guide adds sensors for LXC app and system updates.
- **OCI installation plan in the API** (new) ([PR #861](https://github.com/MacRimi/ProxMenux/pull/861) and [PR #876](https://github.com/MacRimi/ProxMenux/pull/876), contributed by [@jcastro](https://github.com/jcastro)): `GET /api/catalog/oci-install-plan` previews a selection of up to 50 OCI apps on one node before opening the wizard, without saving answers or starting an installation. It requires Menux access and the `execute` permission and returns each app in selection order as `installed`, `duplicate`, `unavailable` or `needs_input`; an installation still being registered stays out of the interactive list.
- **Require OpenID Connect** (new) ([PR #858](https://github.com/MacRimi/ProxMenux/pull/858), contributed by [@jcastro](https://github.com/jcastro)): an administrator signed in with OpenID Connect can make it the only way to sign in to the Monitor. Password and Proxmox VE sign-in are blocked, and the ProxMenux menu on the host can restore password sign-in if the provider fails.
- **Image / OS column** (new, suggested in [#918](https://github.com/MacRimi/ProxMenux/issues/918)) ([PR #921](https://github.com/MacRimi/ProxMenux/pull/921), contributed by [@jcastro](https://github.com/jcastro) and [@WRCAs](https://github.com/WRCAs)): the VMs & LXCs list can show an optional Image / OS column, hidden by default. OCI apps show their repository and exact tag, with the full reference on hover, LXCs their distribution (Debian, Ubuntu, Alpine or Debian-based) when LXC Update Detection is on, and VMs the operating system reported by the QEMU guest agent, read in the background and never when the list opens.
- **Files tab for LXC containers** (new) ([PR #860](https://github.com/MacRimi/ProxMenux/pull/860), [PR #875](https://github.com/MacRimi/ProxMenux/pull/875), [PR #880](https://github.com/MacRimi/ProxMenux/pull/880), [PR #888](https://github.com/MacRimi/ProxMenux/pull/888), [PR #902](https://github.com/MacRimi/ProxMenux/pull/902), [PR #903](https://github.com/MacRimi/ProxMenux/pull/903), [PR #913](https://github.com/MacRimi/ProxMenux/pull/913), [PR #923](https://github.com/MacRimi/ProxMenux/pull/923), [PR #929](https://github.com/MacRimi/ProxMenux/pull/929), [PR #933](https://github.com/MacRimi/ProxMenux/pull/933) and [PR #934](https://github.com/MacRimi/ProxMenux/pull/934), contributed by [@jcastro](https://github.com/jcastro)): an administrator can preview selected log and system files of a running LXC, read-only, grouped in collapsible folders, and search them with a match counter and next and previous controls. Configuration keys, log levels and one JSON, YAML or key=value field per log line are highlighted, a log can be followed every five seconds, and the visible or filtered lines download as plain text. The systemd journal is available on demand, with up to the last 200 entries as plain text that can be filtered by service and exact priority; search, follow and download keep the filters. Edit copy changes up to the first 200 lines of a system file in the browser, steps through exact matches and replaces the selected one or all of them, compares the edited copy with the original preview and downloads the result as a local copy; nothing is written to the container. The previews include distribution release, locale and shell files, the kernel log and package logs of APT, dpkg, APK and pacman.
- **Linux VM journal** (new) ([PR #927](https://github.com/MacRimi/ProxMenux/pull/927), contributed by [@jcastro](https://github.com/jcastro)): the VM journal tab of a running Linux VM lets an administrator read on demand up to the last 200 journal entries through the QEMU guest agent, with service and priority filters, refresh, follow and download. The agent must be enabled, and opening the VM runs nothing inside it.
- **PBS verification, settings comparison and package changes in the Backups tab** (new) ([PR #904](https://github.com/MacRimi/ProxMenux/pull/904), [PR #907](https://github.com/MacRimi/ProxMenux/pull/907), [PR #909](https://github.com/MacRimi/ProxMenux/pull/909), [PR #911](https://github.com/MacRimi/ProxMenux/pull/911), [PR #914](https://github.com/MacRimi/ProxMenux/pull/914) and [PR #925](https://github.com/MacRimi/ProxMenux/pull/925), contributed by [@jcastro](https://github.com/jcastro)): each PBS backup of a VM or LXC shows the last verification result reported by PBS (passed, failed or no result), and a refresh replaces it. Compare settings names the settings added, changed or removed between a selected backup and the current settings or another backup of the same VM or LXC, never their values; it needs the backup permission and refuses a backup that belongs to another VM or LXC. An incomplete or unavailable storage read is told apart from an empty list, and a list kept after a failed refresh is marked as stale. On a running Debian or Ubuntu LXC, an administrator can also read the package actions (installs, upgrades and removals) in dpkg.log since the selected backup, up to the last 200.
- **LXC packages in Audit & Report** (new) ([PR #859](https://github.com/MacRimi/ProxMenux/pull/859) and [PR #874](https://github.com/MacRimi/ProxMenux/pull/874), contributed by [@jcastro](https://github.com/jcastro)): an audit run can check up to 8 selected Debian and Ubuntu LXCs for installed kernel image packages and half-installed or half-configured packages, and notes Docker Engine installed in a privileged LXC.
- **Release support and services of LXCs in Audit & Report** (new) ([PR #879](https://github.com/MacRimi/ProxMenux/pull/879), [PR #885](https://github.com/MacRimi/ProxMenux/pull/885), [PR #887](https://github.com/MacRimi/ProxMenux/pull/887), [PR #891](https://github.com/MacRimi/ProxMenux/pull/891), [PR #892](https://github.com/MacRimi/ProxMenux/pull/892), [PR #894](https://github.com/MacRimi/ProxMenux/pull/894) and [PR #928](https://github.com/MacRimi/ProxMenux/pull/928), contributed by [@jcastro](https://github.com/jcastro)): the selected LXCs are also checked for whether standard support of their Debian or Ubuntu release has ended or ends within 90 days, the state of the Fail2ban service with its jail and active ban counts (one row per LXC), processes killed under memory pressure (cgroup OOM kills), failed systemd services and services waiting for another automatic restart after repeated failures.
- **Access and hardening of LXCs in Audit & Report** (new) ([PR #889](https://github.com/MacRimi/ProxMenux/pull/889), [PR #890](https://github.com/MacRimi/ProxMenux/pull/890), [PR #895](https://github.com/MacRimi/ProxMenux/pull/895), [PR #896](https://github.com/MacRimi/ProxMenux/pull/896), [PR #897](https://github.com/MacRimi/ProxMenux/pull/897) and [PR #908](https://github.com/MacRimi/ProxMenux/pull/908), contributed by [@jcastro](https://github.com/jcastro)): the selected LXCs are also checked for their global SSH root login policy, nftables input chains, TCP listeners on all addresses, accounts with an empty local password, and the hardening index, warnings and age of an existing Lynis report, which is never installed or run. They also get a count of SSH authentication failure messages among the last 200 journal entries tagged as OpenSSH. Every LXC check only reads inside running containers and keeps no raw output, IP addresses, ports or account names.
- **Linux VM checks in Audit & Report** (new) ([PR #930](https://github.com/MacRimi/ProxMenux/pull/930), [PR #931](https://github.com/MacRimi/ProxMenux/pull/931), [PR #932](https://github.com/MacRimi/ProxMenux/pull/932) and [PR #935](https://github.com/MacRimi/ProxMenux/pull/935), contributed by [@jcastro](https://github.com/jcastro)): an audit run can check up to 8 explicitly selected running Linux VMs through the QEMU guest agent for the end of standard support of their Debian or Ubuntu release, failed systemd services and services waiting for another automatic restart after repeated failures. Reading the summary of an existing Lynis report is opt-in per VM, and Lynis is never installed or run. The checks only read and keep no unit names or raw output.
- **LXC activity and backup exclusions in audit comparisons** (new) ([PR #881](https://github.com/MacRimi/ProxMenux/pull/881), [PR #883](https://github.com/MacRimi/ProxMenux/pull/883), [PR #893](https://github.com/MacRimi/ProxMenux/pull/893), [PR #901](https://github.com/MacRimi/ProxMenux/pull/901) and [PR #924](https://github.com/MacRimi/ProxMenux/pull/924), contributed by [@jcastro](https://github.com/jcastro)): Audit & Report shows, when enabled for an LXC, the expiry of its default TLS certificate on 127.0.0.1:443. It also shows the estimated start time of each selected LXC and, when a completed Proxmox start or reboot task matches it, the task type. Comparing an audit with its reference names the LXC settings that changed, such as a mount or a network interface, a restart or replacement of the container, and new OOM kills since the reference while the host and the container have kept running. It also lists VM disks and LXC mount points excluded from backup that the reference audit did not have.
- **Local backups without a matching VMID** (new) ([PR #884](https://github.com/MacRimi/ProxMenux/pull/884) and [PR #906](https://github.com/MacRimi/ProxMenux/pull/906), contributed by [@jcastro](https://github.com/jcastro)): Audit & Report lists the local vzdump archives whose VMID matches no VM or LXC in the cluster, for information only, and deletes nothing. PBS, shared and remote storage are left out, and an uncertain guest list or a cluster without quorum leaves the check unverified. Backup age and PBS verification are matched by guest type and VMID, so an LXC that reuses the VMID of a removed VM, or a VM that reuses the VMID of a removed LXC, does not take its backups, and host archives and unreadable names on third-party storage plugins do not count as a missing guest backup.
- **Combined ZFS capacity** ([PR #865](https://github.com/MacRimi/ProxMenux/pull/865), contributed by [@jcastro](https://github.com/jcastro)): System Overview and the Storage page show the total, allocated and free space of all imported ZFS pools.
- **Guest firewall defaults** ([PR #862](https://github.com/MacRimi/ProxMenux/pull/862), contributed by [@jcastro](https://github.com/jcastro)): the firewall settings of a VM or LXC show which options Proxmox turns on by default.
- **Counts in every language** ([PR #863](https://github.com/MacRimi/ProxMenux/pull/863), contributed by [@jcastro](https://github.com/jcastro)): disk and running guest counts follow the plural rules of each language.
- **Each failed login counted once** ([PR #873](https://github.com/MacRimi/ProxMenux/pull/873), contributed by [@f3rs3n](https://github.com/f3rs3n)): the 24-hour count of failed logins in the health check counts each attempt once.

## 💿 Virtual machines

- **ISO storage for downloads** ([PR #866](https://github.com/MacRimi/ProxMenux/pull/866), contributed by [@jcastro](https://github.com/jcastro)): the VM wizard asks which Proxmox ISO storage receives new Linux, NAS and VirtIO downloads, and builds Windows ISOs from UUP Dump into it.

## 🔧 Post-install

- **Repositories stay as you have them**: the system update of the Automated and Customizable scripts checks repositories in the same way as Proxmox System Update. A host with an active subscription keeps its enterprise repositories, on a host without one, the user is asked before switching to no-subscription, and the Debian sources keep their mirrors, backports and deb-src lines. A deb-src line, or a line with options in brackets, is never taken for a duplicate of another source.
- **Higher kernel defaults are kept**: system limits leave `fs.file-max` and `fs.nr_open` at the kernel's values, and memory settings leave `vm.max_map_count` at the distribution's value (1048576 on Proxmox VE 9). The Monitor offers to update both optimizations.
- **Outgoing connections keep the default port range**: network optimizations leave `ip_local_port_range` at 32768-60999, so outgoing connections stay clear of the ports where VNC consoles, SPICE and NUT listen.
- **Kernel panic recovery sets only the reboot**: core dumps stay where the system puts them. The Automated script reboots the host 10 seconds after a kernel panic; the Customizable option also reboots on a kernel oops or a hard lockup.
- **IOMMU/VFIO turns on passthrough only**: the option enables IOMMU and the VFIO modules without `pcie_acs_override` and without blacklisting GPU drivers for the whole host, so a GPU used by the host or by LXC containers keeps working. Assigning a GPU to a VM handles the drivers of that GPU only.
- **Optimizations from ProxMenux 1.1.x are recognized** ([PR #840](https://github.com/MacRimi/ProxMenux/pull/840), contributed by [@f3rs3n](https://github.com/f3rs3n)): the system limits and logrotate profiles written by the Customizable script of 1.1.x are recognized from their exact content, so the Monitor offers their updates.
- **The Automated script says what it does**: its confirmation lists the steps that run and notes that repository changes are kept when the optimizations are reverted. The script records its repository step, so the Monitor shows that optimization as applied after a run. Uninstall ProxMenux lists the optimizations still applied, which stay in place, before going on.

## 2026-12-20

### New version ProxMenux v1.3.0

![ProxMenux 1.3.0](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_130.png)

ProxMenux 1.3.0 creates virtual machines that are ready in a minute, from the official cloud images of eight distributions or from Linux and Windows templates, in the menu and in ProxMenux Monitor. Disk Manager now replaces and mirrors the disks of a ZFS root pool, and the Monitor gains plugins, with EasyZFS inside the Storage page, a firewall for each VM and LXC, storage analysis and cleanup, and a Hardware page that maps the memory slots and watches every processor.

**OCI manager Apps** keeps what you change in Proxmox across every update, recovers interrupted operations without losing data, can block the updates of an application while still announcing them, and adds 27 applications. This release also hardens ProxMenux Monitor in several places, so updating is recommended.

A special thank you goes to [@jcastro](https://github.com/jcastro), [@Vaso73](https://github.com/Vaso73), [@WRCAs](https://github.com/WRCAs), [@f3rs3n](https://github.com/f3rs3n), [@grumlu](https://github.com/grumlu), [@MondoBoricua](https://github.com/MondoBoricua), [@giuseppe99barchetta](https://github.com/giuseppe99barchetta) and [@gnacho](https://github.com/gnacho) for their contributions, translations and reviews, to Nguyễn Hưng for reporting a security issue responsibly, and to everyone who reported a problem or tested the changes.

---

## 🔒 Security

- **A saved AI key is only sent to the address it was saved with** (reported by Nguyễn Hưng): testing the connection or loading the models of Ollama or a custom OpenAI endpoint with the masked key no longer sends the saved key to a different address the request names, and changing that address in the settings requires writing the key again.
- **Scripts run from the Monitor take only their own parameters**: the Monitor runs only the scripts its pages use, each with the parameters it declares. It refuses variables that change how the shell starts, and each run needs the permission of the page that asks for it. Removing an OCI application needs administration, and so does a ProxMenux option opened from the Catalog, since it opens the whole menu. An old script execution interface that no page used is removed.
- **Internal routes of the Monitor answer only the host**: the events that scripts of the host send to the Monitor, such as a shutdown notice, carry a token that only root can read. A request that comes through a reverse proxy on the same host is refused.
- **Read-only accounts see variable names, never their values**: the details of a container show the names of its variables without their values, since OCI applications keep their passwords there. The console log of an LXC and the logs of an OCI application need the *Control VMs and LXC* permission.
- **An image or a container cannot steer the installer on the host**: links an image ships are followed inside its own file system and never out to the host. A recovery takes from the copy of the record inside a container only the security settings that the restored configuration confirms, and loads only the kernel modules that the catalog or the host names. The Tailscale auth key of Secure Gateway reaches its container through a file, never through a command line.
- **A damaged Monitor login file keeps the Monitor closed**: the Monitor saves its login file in one step, so it is never left half written. A file it cannot read keeps every page closed and is never overwritten, instead of letting anyone choose how to reach the Monitor; the sign-in screen says so, and "Reset ProxMenux Monitor Password" in the menu sets the file aside and starts again with a new setup code.

## 📦 OCI manager Apps — installing and updating

- **Block the image updates of an application** ([#828](https://github.com/MacRimi/ProxMenux/issues/828), requested by [@WRCAs](https://github.com/WRCAs), [PR #832](https://github.com/MacRimi/ProxMenux/pull/832), contributed by [@jcastro](https://github.com/jcastro)): the OCI menu, the command line (`--action block-updates` and `unblock-updates`) and the Monitor can block manual, batch and scheduled image updates of a whole application, stacks included. Update checks and notifications keep working, a blocked scheduled run is recorded as skipped, and unblocking keeps the schedule.
- **An update keeps what you changed in Proxmox**: before updating, an application takes into its record what was changed in Proxmox, as OCI Manage already did: disks moved to another storage or grown, host directories changed or made read-only, mounts and devices added or taken away, variables (also when Proxmox VE 9.3 rewrites them as one `env` line), detached disks and raw `lxc.*` lines. This now happens however the update starts, from the menu, the Monitor or a scheduled update, and the update lists what it kept. A change that cannot be kept safely, such as a data volume removed, still stops it.
- **Settings changed in Proxmox stay with the application**: features such as fuse or keyctl, the user and group the application starts as, its stop signal, and a start command set by hand are kept by updates and by catalog options in Modify. Setting the start command back to the image's own command lets updates follow the image again. Variables that hold the container's address follow a new fixed IP unless they were edited by hand, and the user ids set with PUID/PGID take priority over the recipe's owner of the data volumes. A start command with extra arguments on Immich, Nextcloud, Paperless or Tandoor no longer stops a stack update.
- **Changes made in Proxmox no longer stop an update**: a disk grown by part of a GiB, devices such as /dev/net/tun, /dev/fuse or /dev/kvm, mount options such as acl or noatime on a disk or the root disk, USB lines and raw `lxc.*` lines written by hand, and an optional data disk taken off its path are kept by updates and recovery. Removing a disk or folder from a path the application requires is still refused before the application is stopped.
- **A volume replaced by a host directory in Proxmox is kept** ([#765](https://github.com/MacRimi/ProxMenux/issues/765), requested by [@SystemIdleProcess](https://github.com/SystemIdleProcess)): when a volume of an OCI app is changed by hand to a folder of the host, such as a NAS share mounted in Proxmox, Update and Modify take it into the app record after one confirmation, keep the `shared` and `replicate` options of the mount, and leave the previous disk in Proxmox as unused.
- **Volumes left out of backups are kept** (reported on Telegram): a Proxmox volume of an OCI application with Backup unticked, such as one for temporary files, no longer stops an update with *Proxmox volume adoption requires backup=1*. ProxMenux keeps the choice made in Proxmox, and ticking or unticking Backup there is taken into the record. If an update fails, the recovery gives that volume back as it is, with its current content, instead of the empty one Proxmox creates when it restores the backup.
- **A changed application user takes its data with it**: when PUID/PGID or the start user is changed in Proxmox, an update gives the files of the data volumes that still belong to the previous user to the new one, and leaves files of other users, links and other mounts as they are. An invalid user is refused before the application is stopped.
- **Privileged containers take any user ID**: PUID and PGID above 65535 are accepted in a privileged container, and a value that is not a number is named as such.
- **Settings waiting for a restart stop an operation before it starts**: a change that Proxmox keeps pending until the container restarts, such as a mount point taken off a running container, is no longer taken as a change of the user. Update and Modify name the setting and ask to restart the container or revert the change, without changing anything.
- **Modify keeps the GPU image of an application**: applying the current catalog template in Modify keeps the image of the GPU profile in use, such as the CUDA image of llama.cpp, instead of going back to the CPU one.
- **Modify works on applications with a GPU added in Modify**: Modify no longer refuses with *The changes need the application installer* to change a variable, the network or the resources of an application whose GPU uses the same group inside the container as on the host, such as a linuxserver.io application with `/dev/dri/renderD128` (reported for ScummVM).
- **NVIDIA applications update after a change made in Proxmox**: an application with the NVIDIA runtime in an unprivileged container, such as llama.cpp, no longer stops with `KeyError: '_nvidia_runtime'` on Update or Modify after its disk, a mount point, the network or a variable was changed in Proxmox; the change is taken into the application and the NVIDIA details are kept.
- **All the variables at once** ([#792](https://github.com/MacRimi/ProxMenux/issues/792), suggested by [@b52src](https://github.com/b52src)): Modify, in the menu and in the Monitor, can open the variables of an application or of a stack container as NAME=value text, where the lines of an .env file can be pasted. Secrets show as `<unchanged>` and keep their value, a deleted line removes its variable unless the application needs it, and the optional variables of the recipe are listed commented out with their example.
- **Variables with accents** ([#790](https://github.com/MacRimi/ProxMenux/issues/790)): an application whose variables have accents or other non-ASCII characters can be modified and updated again; its configuration is read the same in UTF-8 and in the Latin-1 Proxmox writes, and Modify saves the values in UTF-8, as the application expects them.
- **Host directories on ZFS can be shared with an application**: when the installation grants an application access to a host directory with ACLs, and the directory is on a ZFS dataset without ACL support, it turns that support on (`acltype=posixacl`, `xattr=sa`) for the dataset and for those mounted inside the directory, and says so before asking. The permissions of the files already there stay as they are.
- **Host directories are checked at installation and in Modify**: a missing directory is created only after asking, and one below a declared mount point that is not mounted is refused. A directory another container already mounts is shared only after a confirmation, and an existing one the application cannot write to is named. A directory that already holds data comes with a warning that new generated passwords or keys may not open it. The reviews of a multi-container application list the host directories its backups do not restore.
- **A private network from Modify**: Modify adds, changes or removes a second network device on an existing bridge or on a new private network that ProxMenux creates and removes with its last guest. The device is always host-managed, so Proxmox gives it its address, and a device added in Proxmox without that option is offered a fix and shown in the Monitor.
- **Every network device is kept**: devices added in Proxmox beyond the first two (net2, net3…) stay exactly as configured across Update, Modify, Recreate, recovery and stack updates, the same way net1 is kept.
- **Applications on DHCP have their address when they start**: Proxmox asks the DHCP address of an application container only once the application is running, so one that listens on its own address or reads it at start (AdGuard Home with its address set, Grafana Pyroscope) stopped before it had one. ProxMenux now asks the address first, in the network of the container and before the application starts, for the interfaces set to DHCP in that start; Proxmox keeps the lease as before. Containers with a fixed address are not touched, and a container moved to a node without ProxMenux starts as it does today.
- **Applications that need a static address ask for one**: a multi-container application that writes its public address when it is installed, such as Penpot, goes straight to the static IPv4 address and says why, instead of offering DHCP and then stopping the installation.
- **Images Proxmox cannot identify install and update** ([#783](https://github.com/MacRimi/ProxMenux/issues/783)): an image whose system Proxmox does not recognise, such as the Docker Hardened Images n8n now uses (`ID=dhi`), is created as an unmanaged container, with its DNS and hosts files prepared by ProxMenux, instead of stopping with "unable to detect OS distribution".
- **Host kernel modules come back after a reboot**: an application that needs kernel modules on the Proxmox host, such as WireGuard, loads them again every time its container starts, so it keeps working after the host restarts. Nothing is added to the host configuration.
- **The media server of the Arr suite updates**: Jellyfin, Plex and Emby installed with the Arr suite mount one shared `/data` instead of their own media paths, and their update no longer stops with *Required persistent paths cannot be removed*. A persistent path the container has mounted still cannot be taken away.
- **Applications installed with 1.2.7 update with the data kept in their root disk**: when an image keeps data in a path that the installation left on the container's own disk (Tor, Whoogle, Kanboard, BIND9 or Chrony installed with 1.2.7), the update takes that content into the new container before its first start, as Docker keeps the volumes of a container it recreates, instead of refusing with "The image declares data paths that are still stored in the rootfs".
- **Applications installed with 1.2.8 update again** ([#758](https://github.com/MacRimi/ProxMenux/issues/758), reported by [@makgiber1984](https://github.com/makgiber1984)): a host directory saved with a trailing slash is read as the same directory instead of being refused as an invalid path, and a volume of the image that the installation offered to leave out, such as Plex's `/transcode`, no longer blocks the update when it was left out.
- **Full volumes are named** ([#769](https://github.com/MacRimi/ProxMenux/issues/769)): before an update, any volume of the application more than 90% full is named, and when a container stops or fails its check while it starts, the error names the full volumes of the application, such as a database disk that fills up while Immich rebuilds its indexes.
- **Containers with storage replication can be updated**: the replication job, which kept Proxmox from replacing the container, is removed with its copies on the target before the container is rebuilt and created again with the same settings when the update or its recovery ends; its first sync copies the whole container. A target node that is offline stops the update before anything is touched.
- **PostgreSQL stays on the major version of its data**: when an image that follows `latest` moves to the next major version of PostgreSQL (as `postgres:latest` did from 18 to 19), the update takes the tag of the version the data has (`postgres:18`) instead of being refused, so applications such as Blinko keep updating. The Monitor and the menu announce an update of such an image only when that version has a new release.
- **PostgreSQL data is never moved to another major version**: when the image of an update would move the data to another PostgreSQL major version, the Monitor says the data must be migrated and does not offer the update. When the tag of the data's version cannot be read, the update is tried again later.
- **Stack updates check the web member where it is now**: the readiness check of a stack's web service asks the LAN address the container has at that moment, instead of the one it had when the stack was installed. A member that DHCP moved to another address no longer fails the update and rolls the whole stack back.
- **Multi-container updates protect every member**: no member starts with the host while the members are replaced, so a recovery does not lose what it wrote. A member that was stopped before the update only has to keep running and is stopped again afterwards. The start of the application checks each dependency from inside the dependency's own network. A Modify of a member that fails partway is undone, or names what is left to check in Proxmox.
- **Multi-container applications start in more situations**: members start with Proxmox snapshots or pending changes, on hosts whose name includes a domain, and on nodes without ProxMenux. A one-time job is checked before any container is created, stopped or replaced.
- **Updates check the application the way it answers now**: before stopping an application, ProxMenux asks it how it answers, from inside its own network, and checks the new version the same way. An application set up differently from its recipe, such as OpenCloud serving plain HTTP behind a reverse proxy, a port moved with a variable or an answer that needs a sign-in, updates without being rolled back. Recovery, Modify and stacks finish with a warning instead of staying half done when the restored application does not answer.
- **Start checks end at their timeout**: the wait for an application to answer, and the readiness waits of stacks, follow the clock, so a check of 240 s lasts 240 s however slowly the application refuses each request.
- **Proxmox snapshots no longer block an update**: the menu and the Monitor list the snapshots that an Update or Modify may remove, with their dates, and remove them only once you agree, after the operation's own backup. Scheduled updates skip the application with their own reason and a notification, and never remove a snapshot.
- **Scheduled updates run one after another and say why**: updates of the same minute wait their turn, for up to four hours, and an image already up to date is recorded as skipped without a notification. Each result names its reason, a restore is reported only when it happened, and the release delay counts from when ProxMenux first saw an image and installs exactly the image it checked.
- **Update checks see more**: a private registry account is used as soon as it is saved, a stack shows an update when any of its images changes, and an installed image the registry no longer serves is still compared. A refused image, a removed tag and a missing architecture each get their own message, the daily summary includes apps whose image states no version, catalog moves reach installed apps, and a PostgreSQL major move is checked on every new image.
- **Check again an installation kept after its start check**: an application still starting when its check ran out keeps its container, and *Check again* in the menu or the Monitor finishes the installation as a normal one once it answers.
- **Update confirmations name the application** ([#829](https://github.com/MacRimi/ProxMenux/issues/829), [PR #830](https://github.com/MacRimi/ProxMenux/pull/830), contributed by [@WRCAs](https://github.com/WRCAs)): the menu asks "Update OCI - qbittorrent" or "Update OCI stack - Karakeep" instead of a generic title, so each prompt of a batch update says which application it is about.
- **Clearer update messages**: a refused required path is named, adopted mount options and raw `lxc.*` lines are listed in the summary of changes taken from Proxmox, the hint for a missing start command shows the image's own command, and a start-user line deleted in Proxmox makes the application follow its recipe again. Data that an image keeps in the root disk is carried to the new container, and a mount that would hide it is refused.
- **Clearer messages**: registry account errors name the real cause in every language, a disabled or restricted firewall rule no longer counts as allowing the host monitor, a dry run no longer loads kernel modules, and translated catalog texts arrive with the catalog refresh.
- **Monitor links follow the application's port**: the web address of an OCI application in the Monitor uses the port set in its variables instead of the recipe's default.
- **The main container of a stack is checked at the path its recipe declares**, such as an interface served at /admin/, and the installation shows that address.
- **Applications that ignore the stop signal stop with Proxmox**: some applications have a first process that drops the stop request of Proxmox, which Docker hides by killing them after ten seconds. These now start behind a minimal init that passes the request on, so *Shutdown*, a host reboot and stop-mode backups stop them cleanly. The need is read from the running container at installation and on each update. Until its next update, an application installed earlier says to stop it with *Stop*.
- **A failed start shows the log of s6-overlay**: when an image that writes its output to the s6-overlay log does not start, the operation log and the error show its last lines. They are read inside the container without following links.
- **Updates from a terminal start the new container**: an update run from the OCI menu no longer stops with *got no worker upid* when the new container is started.
- **Network problems are found before the application stops**: the bridge, its address and the host-monitor network an update needs are checked first, so an update that could not create the new container leaves the running one untouched.
- **VMIDs and answers are checked before the download**: an empty VMID takes the first ID free in the whole cluster, a VMID in use anywhere is refused in the wizard and checked again before the container is created, and hostname, resources and host directories are checked right after each answer. A default installation uses the serial adapter the host has, or goes on without an optional one.
- **Downloaded images stay with their application**: an offline reinstall uses only an archive of the same image, checked by its digest. Deleting the downloaded image of a removed installation never takes an image another guest still uses. Before an update downloads anything, it checks that the backup fits together with the data it carries from the root disk.
- **ProxMenux updates wait for OCI operations**: the OCI engine is replaced in one swap while no OCI operation is running; when one is in progress, the current engine is kept and the update asks to be run again.

## 🛟 OCI manager Apps — recovery and safety

- **A failed recovery gives the application its data back**: before moving any disk, the recovery of an interrupted update checks that the backup can be restored (storages online, free space, protection). If Proxmox still refuses the restore, the container gets back its data volumes, host directories and detached disks as they were, and the recovery can be run again, instead of leaving the data in the temporary container and the application empty.
- **Recovering an interrupted image replacement checks before stopping anything** ([PR #793](https://github.com/MacRimi/ProxMenux/pull/793), contributed by [@jcastro](https://github.com/jcastro)): the registry stays locked while the new container installs, and the recovery checks the temporary container, its disks and its mounts before shutting anything down; when it cannot go on, the pending record and its verified backup are kept.
- **A restored container is registered only with its data**: the registration of OCI applications restored from a backup no longer registers a container whose data volumes are missing, as after an interrupted update. The menu and the Monitor explain which volumes are missing and which temporary container holds them, and nothing is changed.
- **Recovering an interrupted operation follows the container too**: when the restored container was changed in Proxmox before the recovery finished (its disks moved to another storage, its variables shown in the new format after a Proxmox upgrade), the recovery takes those changes into the record in the same way and completes, instead of stopping with "The configuration changed after the backup was restored". A change that cannot be kept safely still stops it, and now says which one.
- **A recovery that brought the previous installation back is completed even if the application does not respond**: the container is restored from its verified backup as it was before the operation, so the recovery is confirmed with a warning instead of staying pending, which blocked any further update or change.
- **A stack recovery that restored every container can keep their current state** ([#769](https://github.com/MacRimi/ProxMenux/issues/769)): when the recovery cannot start the application and a container is then changed in Proxmox, such as a database disk grown to make room, recovering it again from the menu offers to close the operation keeping how every container is now. A container the recovery already restored is never restored again from its backup, so what was written or changed in it afterwards is kept.
- **A recovered application can write to its volumes again, whatever its recipe**: after restoring the backup of a failed update, each managed volume gets back the owner and permissions the backup recorded for it. Until now only the volumes a recipe prepares got them back, so an application such as n8n, which runs as its own user, stopped right after its recovery.
- **Recovery puts each disk back on its own storage**: when an update fails, the restored disks return to the storage each one was on, and an update checks first that there is room to restore its backup.
- **Failed updates end sooner and always close**: when the new version stops while starting, the update reports it at once instead of waiting for the whole check time. If the restored container cannot start either, the recovery still finishes with a warning that gives the reason, instead of staying pending. The guest firewall is back in place before the new container first starts.
- **Keeping a recovered stack keeps what was changed in Proxmox** ([PR #809](https://github.com/MacRimi/ProxMenux/pull/809), contributed by [@jcastro](https://github.com/jcastro)): when *keep current state* closes a stack recovery, each container keeps the disks, memory, cores, variables and mounts it has now, the same way Manage adopts them; it is offered while the recovery is still running too, and only the containers that were running before are started.
- **Keeping a recovered stack keeps its repaired permissions** ([PR #803](https://github.com/MacRimi/ProxMenux/pull/803), contributed by [@jcastro](https://github.com/jcastro)): when *keep current state* is chosen on a stack recovered before, the members already restored keep the volume permissions repaired since, and a member without proof of its recovery is refused.
- **Recovery after a power loss**: a Proxmox lock left by an operation killed halfway is released once nothing holds it, a container whose creation was cut short is removed and the backup restored, and the error names the changed settings or the lock Proxmox reports. A stack changed in Proxmox while its update was still preparing closes without touching any container and keeps the change.
- **Recovery over a container created before Proxmox VE 9.3**: an update that fails on a container created before Proxmox VE 9.3, which had no guest identity, restores the previous installation again. A recovery that stopped this way completes when *Recover the previous installation* is chosen again.
- **Interrupted operations never leave an application half done**: Ctrl-C, a closed terminal or a lost SSH connection during an installation stops the download and removes the partly created container and its temporary files before the installer exits. Updates, Modify, recreation and removal run apart from the menu and the Monitor, so a closed browser tab or a Monitor restart does not cut them short, and leftovers of a killed run are cleaned on the next installation.
- **A failed installation gives the host back as it was**: host directories it created are removed while still empty, and the access rules and ZFS settings it changed are restored. Late steps such as the host monitor firewall rule only warn once the application works, and an application still starting when its check runs out keeps its container and can be removed from *Manage installed OCI applications*.
- **An application only acts on its own container**: OCI applications and Secure Gateway recognise their container by the mark in its Notes. A guest that later takes the VMID of a removed one is never started, stopped, updated, removed or restarted by a USB reconnection, and a multi-container application no longer starts a container that took the VMID of one of its dependencies. A container that lost the mark and was changed in Proxmox is shown but left alone: the message gives the mark to paste back, and the menu can forget the record without touching the container.
- **The identity mark survives Notes edits**: editing a container's Notes in the Monitor keeps the mark of its OCI application. A container that lost it is shown as such and gets it back with one click when its disks, network and image match, and a clone or a backup restored beside the original is shown as a copy and is not offered for recovery.
- **A deleted application releases what it added to the host**: when the container of an OCI application is gone, its host firewall rule, private network and start hook are released, also when a new installation takes its VMID. On a cluster, nothing is cleaned up while the list of guests cannot be read.
- **Removing an application checks every container first**: a protected or locked container stops the removal before anything is destroyed, and the summary lists the unused disks that go with the containers. For a member changed in Proxmox, the menu asks whether to remove it with the application or keep it as it is. Only the private network ProxMenux created is released, and a container whose main container is gone can still be removed on its own.
- **A removed application leaves no record copy**: removing an OCI application right after an update, or the last application of a container in the *App* tab, also deletes its copies inside the container and in the cluster, so it does not come back.
- **OCI operations keep the power controls**: while an update, recreation or recovery works on a container, or one waits for its recovery, *Start*, *Shutdown*, *Reboot* and *Stop* in the Monitor are disabled and say why. A scheduled update skips an application with an interrupted operation and says to recover it. An operation that was killed holds them only until its recovery.
- **Migrated, restored and HA-managed applications**: a relaxed seccomp profile is kept in /etc/pve/proxmenux, so the application starts on any node, and earlier installs move there. Each operation writes the record copy into the new container before it ends, a recovered application with the watchdog gets the watchdog service on its node, and Modify or removal of a container managed by HA stops before any change and says how to proceed.
- **Applications with Proxmox snapshots**: taking a snapshot is no longer taken as a manual change.
- **The watchdog and other operations**: a multi-container restart gets time for each dependency to start, the watchdog never holds up an update, removal or installation, and an application that crashes during an installation is restarted at once. A crash during a snapshot or suspend backup is restarted when the backup ends, and a snapshot rollback that stops a container is respected.
- **Uninstalling ProxMenux keeps the OCI applications**: the uninstall refuses while an update or recovery of an OCI application is left halfway, and otherwise keeps the records of the OCI applications with their backups, so reinstalling ProxMenux finds them again.

## 🧭 OCI catalog — new applications

- **PrivateBin, MovieClaw, Penpot and Documenso join the catalog** ([PR #787](https://github.com/MacRimi/ProxMenux/pull/787), [#786](https://github.com/MacRimi/ProxMenux/pull/786), [#789](https://github.com/MacRimi/ProxMenux/pull/789) and [#788](https://github.com/MacRimi/ProxMenux/pull/788), contributed by [@jcastro](https://github.com/jcastro)): PrivateBin shares text encrypted in the browser through links that can expire; MovieClaw is a media server that handles playback, automatic downloads, subtitles and requests in one container, free for personal use; Penpot is a design and prototyping platform for teams; Documenso signs documents electronically and asks for its SMTP server in the default installation.
- **Internxt WebDAV joins the catalog** ([PR #794](https://github.com/MacRimi/ProxMenux/pull/794), contributed by [@jcastro](https://github.com/jcastro)): the official Internxt image serves your Internxt Drive over WebDAV with HTTPS. The installation asks for the account and generates a separate password for WebDAV clients.
- **MT3K PPTP Client joins the catalog** ([PR #549](https://github.com/MacRimi/ProxMenux/pull/549), contributed by [@MondoBoricua](https://github.com/MondoBoricua)): connects to the legacy PPTP server of a home router and routes the networks you list through it, and can act as a gateway for the LAN. Its sheet warns that PPTP is broken cryptography, for trusted networks only.
- **Unsloth**: Unsloth Studio and JupyterLab with the Unsloth notebooks, to chat with and fine-tune LLMs. It uses an NVIDIA GPU with CUDA, Turing (RTX 20) or newer, or a supported AMD GPU with ROCm, and runs on the CPU for chat with GGUF models when the host has neither. Both web interfaces get a password generated at installation. It is the same application as the Community Scripts entry, shown once in the catalog.
- **Firefly III**: the personal finance manager installs as three containers: the application, MariaDB and the daily cron call it needs, with its keys generated at installation.
- **openNutrition**: the food, supplement and body-weight tracker of the openGym project installs with its PostgreSQL database.
- **Yamtrack**: the media tracker for movies, shows, anime, games and books installs with Redis.
- **May**: vehicle manager for fuel and charging logs, expenses, maintenance and reminders.
- **MusicGrabber**: finds a single track across several sources and files it, tagged, into an existing music library.
- **Subsyncarr**: aligns the subtitles of the media folders to the audio with ffsubsync, autosubsync and alass.
- **Strata**: runs large mixture-of-experts language models on one NVIDIA or AMD GPU, with a web chat and OpenAI- and Anthropic-compatible APIs; the installer picks the image for the GPU of the host.
- **Halogen Flash Server**: LLM inference server for the integrated GPU of the AMD Ryzen AI Max processors (Strix Halo).
- **openGym**: the open source gym and body-weight tracker installs as two containers, the API with its data volume and the web interface on port 8080. The installation asks for the address the browser uses, and the first profile created becomes the admin.
- **Joulenap joins the catalog**: wakes Proxmox Backup Servers that stay powered off with Wake-on-LAN, runs the backups of Proxmox VE through its API and powers them off again over SSH. The packet leaves from the container's own address on the LAN.
- **Calibre-Web NextGen joins the catalog**: the community continuation of Calibre-Web Automated, with automatic import of the books dropped in its ingest folder, Kobo and KOReader sync and OPDS. The library and the ingest folder go in a container volume or a host directory.
- **Selkies Desktop joins the catalog**: the official desktop image of the Selkies project, an Ubuntu LXQt desktop in the browser. Like the other Selkies desktops it opens without a password, asks for one only in the advanced installation, copies and pastes images, and offers an Intel/AMD or NVIDIA GPU during the installation.
- **Caddy with DNS modules joins the catalog** (suggested by [@adlpharm](https://github.com/adlpharm)): five builds of serfriz/caddy-custom-builds next to the official Caddy, with the Cloudflare, Cloudflare DDNS, DuckDNS, Porkbun and Cloudflare + CrowdSec modules, for certificates through the DNS challenge.
- **OpenTodo joins the catalog** (suggested by [@martin-hache](https://github.com/martin-hache)): the local-first task manager that works offline, with shared projects. The setup token shown at the end of the installation protects the creation of the owner account.
- **nextDash joins the catalog** (suggested by [@martin-hache](https://github.com/martin-hache)): a bookmark start page driven by the keyboard, with widgets and link health checks, without access to the Docker socket.
- **Wealthfolio joins the catalog** (suggested by [@pdafoto](https://github.com/pdafoto)): the private investment tracker for accounts, holdings and portfolio performance. The installation creates its login password, shows it at the end and gives the app only its Argon2id hash.
- **Homelable joins the catalog** (suggested by [@pdafoto](https://github.com/pdafoto)): maps, documents and watches the homelab with network scans, topology canvases and live status. Its backend sits on the LAN so that scans also find MAC addresses.
- **SiteWatcher joins the catalog** (suggested by [@NikKurkov](https://github.com/NikKurkov)): checks websites, their certificates and domains, and alerts by email or Telegram. The web and the worker run together in one container, with the owner account created at installation.
- **CUPS Print Server in the catalog** (requested on Telegram): shares printers on the network with the drivers of Debian, and announces them with Bonjour. The installation creates the password of the admin user and keeps it across updates.
- **Headscale in the catalog** (requested on Telegram): your own Tailscale control server, with Headplane to manage users, machines and access rules. The installation asks for the address Tailscale clients reach it at; Headplane is opened at port 3000, at /admin, with an API key of Headscale.

## 🧭 OCI catalog — applications and their sheets

- **Applications that only run on a GPU say so first**: on a host without a GPU the application supports, such as Strata or the CUDA image of Open WebUI, the installation stops before its first question and names the GPUs it needs. A host that can run only one of its GPU images installs that one without a message about falling back to the CPU.
- **NVIDIA GPUs too old for an image are not offered**: an application whose image needs a newer NVIDIA generation, such as Unsloth (Turing or newer), no longer offers its NVIDIA acceleration on an older GPU; the installation names the GPU and what the image needs before anything is downloaded, and installs it on the CPU.
- **Immich with GPU acceleration updates again**: an Immich installed by ProxMenux with an Intel or AMD GPU for machine learning or video no longer stops its update with *The translated recipe changed during the preparation*. The first update rebuilds all four containers, including PostgreSQL and Valkey when their image is unchanged, and an Immich already updated once with 1.2.9 updates again. If a translated recipe does change, the error names the container and the fields.
- **Ollama and llama.cpp come with the GPU of the host chosen**: their installation preselects NVIDIA (CUDA) when the host has an NVIDIA GPU and Vulkan on an Intel or AMD GPU, such as the Radeon 680M, instead of the CPU. ROCm stays available, and Modify keeps the acceleration in use.
- **Lemonade runs on Intel and AMD GPUs with Vulkan**: its installation offers a Vulkan profile, preselected on GPUs such as the Radeon 680M, besides ROCm for the AMD GPUs it supports, and Lemonade picks the Vulkan backend on its own. Its sheet gets a fuller description, up-to-date tips and official screenshots from the Lemonade project.
- **Open WebUI + Ollama asks for CPU or NVIDIA**: the installation offers the NVIDIA GPU (CUDA) for its bundled Ollama, preselected when the host has one, and the models run on it. On a host with an AMD or Intel GPU, which its image cannot use, the installation says to install Ollama and Open WebUI separately for it.
- **LM Studio installs and runs its models on the GPU**: its container gets a 32 GB disk, which its image needs, and the installation asks for the CPU, an Intel or AMD GPU (Vulkan) or an NVIDIA one (CUDA), with the GPU of the host preselected.
- **Pocket ID 3**: the catalog installs `latest-debian`, the image with a shell, and asks for the address Pocket ID is opened at, a domain name, since Pocket ID does not accept an IP address there. It runs as `1000:1000`, the user of version 2, with a new `/app/cache` volume. An installation of version 2 moves to version 3 with its data from *Modify* → *Catalog options*.
- **Authentik updates release by release**: an image whose project publishes one tag per release and no rolling tag can now follow its releases. Authentik moves one release branch at a time, so an installation several branches behind gets several updates in a row. The Monitor, its notification and the menu name the version, the server and the worker move together, and the catalog installs Authentik 2026.11.0.
- **Hermes gets ten minutes for its first start** ([issue #815](https://github.com/MacRimi/ProxMenux/issues/815)): after an image change Hermes prepares its plugins before it answers, so installations and updates now wait up to ten minutes. Existing installations take the longer wait on their next update, and a startup check changed by the user is kept.
- **AnythingLLM keeps its settings across updates**: the providers, models and keys set in AnythingLLM live in its data volume, so an update or a recreation keeps them. Installations that lost them in an earlier update need them entered again, or restored from a backup taken before that update.
- **wallabag keeps its articles and users across updates**: its database moves from the root disk into a new data volume of 4 GB on the next update, and stays there from then on.
- **BookOrbit can be updated**: the update no longer refuses its stack with *The image declares data paths that are still stored in the rootfs: /var/lib/postgresql*. Its database keeps all its data in `PGDATA`, on a volume mounted below the path PostgreSQL 18 images declare, and the update now recognises it, also for installations made before this version. It was tested in full: installation, web access, restart, Modify, stack update, and backup and restore with its data.
- **Stirling PDF installed with 1.2.7 or 1.2.8 updates again** (reported on Telegram): those installations still pulled the image through `docker.stirlingpdf.com`, a proxy whose shared Docker Hub quota is almost always used up, so the update failed with *The registry limited the requests*. They now use the official `ghcr.io/stirling-tools/stirling-pdf` image, the same one, when they update, are checked for updates or take the options of the current catalog.
- **JDownloader in headless mode updates**: with `JDOWNLOADER_HEADLESS=1` the image serves no web interface on port 5800, and the update no longer waits for it until it times out: it checks that the container keeps running. The web check comes back if the variable is removed.
- **Webtop asks which desktop to install**: the default and the advanced installation offer every desktop LinuxServer publishes for Webtop (Selkies on Ubuntu, the default, and XFCE, KDE Plasma, MATE, i3 and LXQt on Alpine, Arch, Debian, Fedora and Ubuntu), and updates keep the one chosen. Webtop also asks for the GPU in the default installation, and offers only the profiles each desktop supports.
- **Grafana Pyroscope keeps its data on its own disk**: the recipe now mounts `/data`, where Pyroscope stores its profiles, instead of a path it does not use. Existing installations keep the content of `/data` on every update.
- **NUT Server installs with the current image**: the configuration written for each UPS takes the group the image gives its folder, so `upsd`, which the image now runs as the `nut` user, can read it ([#762](https://github.com/MacRimi/ProxMenux/issues/762)).
- **Secure Gateway forwards IPv6 too** (reported on Telegram): the gateway turns on IPv4 and IPv6 forwarding inside its own container at every boot, so an exit node or an IPv6 route works, and keeps the IPv6 address and route the LAN gives it. Nothing is written in the host anymore. Gateways installed with earlier versions get it when they are started, restarted or updated from the Monitor.
- **Secure Gateway leaves nothing behind when it fails**: a rejected auth key, a gateway that does not reach the Tailscale control server, a failed start or settings that cannot be written remove the new container and say why, including when a single-use key is now spent. A tailnet that approves new devices gets a prompt to approve the machine. A new auth key keeps every Tailscale setting and brings the previous login back if the key is rejected. A gateway container whose hostname or settings were changed waits for *Confirm it is the gateway* before any action.
- **Vaultwarden links to its project only**: its sheet no longer names a community-run site as its official website; the project has none, and its source code link remains.
- **OpenCloud shows screenshots in its sheet**: four official images from the OpenCloud repositories, each one citing its source.
- **Screenshots and icons of the catalog sheets**: Pocket ID, SABnzbd, OctoPrint, ProjectSend, ente Photos, Metabase, Flowise, Baserow, Gameyfin and Miniflux show their screenshots again, and SickChill its icon, from where each project publishes them now.
- **Black logos show on the dark theme**: the logos of Documenso, netboot.xyz and NextDash, a black mark on a transparent background, are drawn light on the dark theme of the Monitor, and the logo of Notara shows again from the new path in its repository. A catalog refresh gives the logos of the applications it adds their dark version at once, instead of after ten minutes and a reload of the page (seen on CUPS Print Server).
- **Firefly is listed as what it is**: the WireGuard server of uusec moves to Remote Access & VPN with its own icon, so it is no longer mistaken for Firefly III.

## 💻 Virtual machines

- **Virtual machines from official cloud images**: "Create VM with Linux" can create a virtual machine, or a template to clone them from, out of the cloud image of Debian, Ubuntu, Fedora, Rocky, AlmaLinux, openSUSE, Alpine or Arch. The image is checked against the checksum its distribution publishes, and cloud-init sets the user, the SSH key or password (SSH sign-in with the password included, which cloud images keep off), the network and the QEMU guest agent at the first boot, so the machine is ready in a minute without an installer.
- **Virtual machines from cloud images in the Monitor**: the Virtual Machines page and the Catalog open a wizard that creates the same machine or template as the menu, with the same engine. Each step runs as a native Proxmox task, with the download progress and the task log in view, and the operation keeps going when the page is closed.
- **Virtual machines from templates with cloud-init**: "Create VM from template", in the Menux tab and the Linux and Windows menus, and the "Create VM from cloud image or template" button of the Monitor, clones a template with a Cloud-Init drive and gives the new machine its name, user, password or SSH keys, network and disk size, as native Proxmox tasks.
- **Windows templates with Cloudbase-Init**: the Windows menu has its three steps in order: "Prepare VM as template", "Convert prepared VM into template" and "Create VM from template". When there is nothing to convert or clone yet, the menu says what is missing and offers to start it, and the Monitor points to the menu option for Windows and creates a Linux template from a cloud image in one click. A ProxMenux disc carries a script that installs the VirtIO drivers, the QEMU guest agent and Cloudbase-Init and runs Sysprep; the stopped machine then becomes a template from the menu or the Monitor, and each clone starts with its own name, administrator password and network. The idea comes from [thundervm/proxmox-windows-template](https://github.com/thundervm/proxmox-windows-template); ProxMenux uses the Cloudbase-Init support Proxmox VE already has, without changing Proxmox files.
- **Windows installation menu lined up in every language**: the columns of its options are as wide as their longest text, so the heading sits over them, as in the Linux menu.

## 💽 Disks and storage

- **Proxmox boot disks (ZFS) in Disk Manager**: replaces a disk of the ZFS root pool, a failed one or one with a larger disk, adds a mirror to a single-disk pool and grows the pool after larger disks. It copies the partitions of a healthy disk and prepares the boot partition with proxmox-boot-tool, so every disk of the pool can boot the host, in UEFI and in BIOS. The Monitor shows the boot disks in the details of the root pool, with the same operations for administrators; an operation keeps running on the host when the browser is closed. The idea comes from the Proxmox scripts of [kneutron](https://github.com/kneutron/ansitest).
- **SMART self-tests on SAS drives**: starting a self-test on a SAS/SCSI drive is reported as started (they answer "Self Test has begun" instead of "Test will complete"), and a running test is found in the first row of their self-test log, so the menu shows it in progress and the long test, in the menu and in the Monitor, waits for it to end before saving its result ([#763](https://github.com/MacRimi/ProxMenux/issues/763)).
- **Errors of a USB enclosure stay with the enclosure**: each observation of a disk behind a USB bridge records the bridge it came through. After the disk is moved to another enclosure, the earlier ones are listed apart and no longer counted for the disk. Observations recorded before this change are told by the bridge smartd names in them, such as `[USB NVMe JMicron]`.
- **Proxmox storage in compact rows**: the Storage page lists each Proxmox storage in one row, with its type, usage bar, used and total space, free space and state, grouped into storage on this node, shared and network storage, and backup servers, with the count of active ones in the title.
- **ZFS pools and remote mounts in compact rows**: on wider screens each pool and each NFS or CIFS mount takes one row on the same columns as the Proxmox storage list, with its usage bar, used and free space and state, and its layout and last scrub, or its source, below; each opens its details. On a phone they keep their own cards.
- **Total capacity of the physical disks**: the Physical disks card shows the raw capacity of every disk together.
- **Temperature trend on each disk card**: beside the temperature of a disk, a small blue chart shows its last 24 hours, from the history the Monitor already keeps.
- **What each storage holds** (building on the storage analysis of [@jcastro](https://github.com/jcastro)): *Analyze space* opens a tab for every Proxmox storage of the node, starting with local, and a row of the storage list opens its own tab. Each tab lists, read-only and from Proxmox itself, the disks, snapshots and backups of every guest, with the space a thin or ZFS disk really takes up next to the space assigned, and the ISO images, templates and other content.
- **Storage analysis on demand** ([PR #805](https://github.com/MacRimi/ProxMenux/pull/805), contributed by [@jcastro](https://github.com/jcastro), [issue #760](https://github.com/MacRimi/ProxMenux/issues/760)): administrators can ask for a read-only breakdown of the space used on the host, a running local LXC or a Linux VM: largest directories, APT archives, the journal and Docker paths. A VM is read through the QEMU guest agent only after a second, explicit action, and nothing is ever deleted.
- **Free up space** ([PR #822](https://github.com/MacRimi/ProxMenux/pull/822) and [PR #823](https://github.com/MacRimi/ProxMenux/pull/823), contributed by [@jcastro](https://github.com/jcastro), [issue #760](https://github.com/MacRimi/ProxMenux/issues/760)): from *Analyze space*, administrators can clean the APT cache, archived journals that started more than 30 days ago, untagged Docker images and unused Docker build cache on the host, a running LXC or a VM. A preview shows the estimate and which categories are available, and nothing runs until it is confirmed; tagged images, volumes and application data are never touched. The journal estimate counts only the archives systemd removes.
- **SAS SMART tests in progress and their history** ([PR #798](https://github.com/MacRimi/ProxMenux/pull/798), contributed by [@jcastro](https://github.com/jcastro)): a SAS disk shows the test that is running with its progress, and its completed tests, instead of idle.

## 🖥️ Monitor — hardware

- **Memory slot map**: the Memory section of the Hardware page shows the installed memory and how it is made up, its type, speed and channel mode, ECC, and the installed memory against the most the board takes, saying whether it grows with free slots or larger modules; it warns when the modules run below their rated speed. A map draws every slot, filled or empty, grouped by channel or by processor; on servers with several processors it says whether the memory is split evenly between them, and each module shows its location, rank and part number in one row. On a host that does not publish its modules, such as a Raspberry Pi, the section shows the installed memory alone.
- **Voltage of each memory module**: the memory modules of the Hardware page show the voltage the firmware set for each one.
- **Hosts with several processors** ([#764](https://github.com/MacRimi/ProxMenux/issues/764)): the CPU temperature is the hottest processor's, so the health warning, the widget and its graph also watch the second one; the Temperature card lists each processor (CPU 1, CPU 2). The thermal section of the Hardware page shows each processor in its own block, with its package and its cores in compact rows and the sensor's high and critical limits, so a two-processor server takes a fraction of the space it did. Their bars and figures turn yellow from 60 °C and red from 75 °C, the same scale as the Temperature card and its graph.
- **The CPU temperature only comes from the CPU**: a host without its CPU sensor loaded no longer shows another sensor, such as a network card, as the CPU temperature. The card shows N/A and the module to load (`k10temp` on AMD, `coretemp` on Intel), and the value names the sensor it comes from.
- **Load of NVIDIA GPUs**: the GPU details of an NVIDIA card show the use of the GPU, its encoder and its decoder while they work, such as during a Jellyfin or Plex transcode, instead of empty Intel engine bars.
- **Shared memory of the GPU**: the GPU details show the memory it shares with the system after its own. On AMD it is the GTT, with total, used and free, where most of what an integrated Radeon uses lives; on an Intel integrated GPU, which has no fixed size, the memory its processes hold.
- **Power shows only measured values**: the Hardware page lists every power reading of the host (whole machine from IPMI or an ACPI power meter, UPS output, CPU from RAPL, SoC from the PMIC, other power sensors), each with what it covers, and says when no sensor measures the whole machine. A whole-machine reading comes first, ahead of the CPU.

## 🖥️ Monitor — VMs and LXC

- **Firewall of each VM and LXC** ([PR #716](https://github.com/MacRimi/ProxMenux/pull/716), contributed by [@Vaso73](https://github.com/Vaso73), [discussion #301](https://github.com/MacRimi/ProxMenux/discussions/301)): the Firewall tab in the details of a VM or LXC creates and edits rules with addresses, ports, Proxmox macros, protocols and ICMP types, aliases, IP sets and security groups, manages the guest's own aliases and IP sets, and sets DHCP, NDP, router advertisements and MAC and IP filtering. Read-only access cannot change it, and Proxmox accounts need their permissions on the guest.
- **Snapshots of VMs and LXC, with an age warning** ([PR #802](https://github.com/MacRimi/ProxMenux/pull/802), contributed by [@jcastro](https://github.com/jcastro), [issue #751](https://github.com/MacRimi/ProxMenux/issues/751)): the details of a guest list its snapshots with their creation time, and an optional age limit in Health Thresholds (off by default) sends one warning per snapshot older than that limit.
- **An OCI application can be removed from its container in the Monitor**: *Remove* on a container of OCI manager Apps no longer lists its volumes, host directories and LXC settings as obstacles. It offers *Remove with OCI manager Apps*, which opens the removal of the menu in the terminal: it shows what is deleted, asks first and removes the volumes and, in a multi-container application, the other containers. The container does not need to be stopped first.
- **Closing an update viewer no longer breaks other requests** ([PR #811](https://github.com/MacRimi/ProxMenux/pull/811), contributed by [@Vaso73](https://github.com/Vaso73)): closing the output of an LXC or host update ends its connection cleanly, so the VMs and LXC page no longer gets 502 errors at that moment, and the update keeps running in the background.
- **LXC action labels fit on tablets** ([PR #795](https://github.com/MacRimi/ProxMenux/pull/795), contributed by [@Vaso73](https://github.com/Vaso73)): below 800 px the action bar of an LXC shows its icons with a tooltip, so long labels such as the Slovak *Force stop* are no longer cut.
- **Terminals of the Monitor in Chrome and Edge without HTTPS** ([#782](https://github.com/MacRimi/ProxMenux/issues/782)): the Monitor served over HTTP uses the same server as with HTTPS, so a terminal, a Catalog run or an update view ends cleanly instead of failing with "Invalid frame header" and reconnecting.

## 🖥️ Monitor — LXC applications

- **OmniRoute updates are detected** ([PR #799](https://github.com/MacRimi/ProxMenux/pull/799), contributed by [@jcastro](https://github.com/jcastro), [discussion #306](https://github.com/MacRimi/ProxMenux/discussions/306)): a global npm installation of OmniRoute in an LXC is recognised and compared with the latest npm release.
- **Test detector works with OCI apps** ([PR #818](https://github.com/MacRimi/ProxMenux/pull/818), contributed by [@Vaso73](https://github.com/Vaso73)): in the app editor of an OCI container, the test shows the installed and the latest image as the regular update check does, from any registry, including rebuilds of the same version.

## 🖥️ Monitor — health, logs and updates

- **The temperature warning follows the CPU temperature on screen** ([#764](https://github.com/MacRimi/ProxMenux/issues/764), reported by [@68vtm7s98c-ship-it](https://github.com/68vtm7s98c-ship-it)): the health check reads the same CPU sensor as the temperature widget and its history, and warns only when every reading of the last three minutes is above 80 °C. A network card or controller that runs hot for a moment no longer raises it, and the warning shows the temperature that triggered it.
- **A Proxmox package update no longer marks every storage as unavailable** ([#766](https://github.com/MacRimi/ProxMenux/issues/766), reported by [@Joshua1264](https://github.com/Joshua1264)): when Proxmox reports the status of a storage as unknown, as it does for all of them while pve-cluster or pvestatd restart, the Monitor asks the node before raising an alert. A storage that is down is still reported at once; one whose status cannot be confirmed for 15 minutes is reported then, and a recovery says the storage is available again.
- **No false "reboot required" after updating an older kernel branch** ([#779](https://github.com/MacRimi/ProxMenux/issues/779), [PR #780](https://github.com/MacRimi/ProxMenux/pull/780), contributed by [@WRCAs](https://github.com/WRCAs)): on a host running a newer kernel branch, a reboot marker that only names kernels not newer than the running one no longer keeps the warning; a newer installed kernel, another package or a ProxMenux change still asks for the reboot.
- **The pending host updates can be listed** ([discussion #53](https://github.com/MacRimi/ProxMenux/discussions/53)): in the Monitor, the package count under System Information and *View packages* in the updates of the health monitor open the list of what the host update would do: each package with the installed and the new version, the new packages it installs (such as a new kernel) and the security updates marked, with a filter. Both places now count the same packages. It only shows them: the host is updated as before.
- **The health audit no longer reports a working Telegram or email channel as incomplete** ([#770](https://github.com/MacRimi/ProxMenux/issues/770), reported by [@ajmasia](https://github.com/ajmasia)): a Telegram channel without a topic and an email channel without a login or SMTP host count as configured, since those fields are optional.
- **Hide entries in System Logs** ([#781](https://github.com/MacRimi/ProxMenux/issues/781), suggested by [@V4ler1an](https://github.com/V4ler1an)): texts added under the filters, or from the details of an entry, leave out the entries that contain them, such as a storage that is offline on purpose and floods the journal. `journalctl` leaves them out on the host, so the list loads the entries that remain and the counters do not count them; each text is a tag that brings them back when removed.
- **Security settings read 2FA again**: the Security page asks the state of the account with its session, so an account with two-factor authentication gets the code field when it creates an API token or changes its password, and the option to disable 2FA instead of enabling it ([#761](https://github.com/MacRimi/ProxMenux/issues/761)).

## 🖥️ Monitor — Catalog tab

- **New applications of the OCI catalog**: the catalog entry of OCI manager Apps is now "New applications", with the ones added since the last visit, the ones added in the last 30 days, newest first, and the catalog refresh; the Catalog tab of the Monitor gets a "New in the last 30 days" tile. On a stable installation an application counts as new from the day the host receives it, and an installation or update counts the ones added since the last visit from the catalog it brings ([#767](https://github.com/MacRimi/ProxMenux/issues/767)).
- **Help and info commands open at once from the Catalog**: each one shows an icon of what it is, with the ProxMenux mark beside its name, and opens in the terminal without going through its sheet. Any option of the menu can name its icon the same way: the options that create a NAS, Windows or Linux VM or an LXC from a template, and Fail2Ban and Lynis, now show theirs.

## 🧩 Monitor — Plugins

- **Apps of other projects in a tab of their page**: a plugin app installed inside the Monitor opens in its own tab of the page it belongs to, with *Back* to the ProxMenux page. The Monitor serves it at its own address, with the user's Monitor session and role and no sign-in of its own, so it works the same by IP or through a reverse proxy, without extra ports.
- **Standalone apps**: an app that supports it can be installed standalone instead, chosen at install, with its own address and sign-in and no tab in the Monitor. ProxDnx is a standalone app.
- **EasyZFS inside the Monitor** (with [@gnacho](https://github.com/gnacho)): EasyZFS opens in a tab of the Storage page with the Monitor session and role of the user, listening only on the host, and can still be installed standalone.
- **Plugins in the Catalog**: Catalog → ProxMenux plugins lists the official plugins, which come with ProxMenux (EasyZFS, ProxDnx and AOOSTAR LCD cards), with screenshots and what each one asks for. Plugins for specific hardware show the hardware they need and install only where it is present. Installing copies the plugin and runs the installer of its app in the Catalog terminal; new versions are announced and installed from the same place, and uninstalling shows what is removed and always keeps the data of the app. On Proxmox Backup Server the same list is in Admin → ProxMenux plugins.
- **Plugin blocks**: a plugin can add cards to its Monitor page, drawn by the Monitor from what its collector reads every few minutes in an isolated, read-only unit; AOOSTAR LCD cards adds the state of its service and panel to Hardware.
- **Plugins that read the Monitor**: a plugin such as ProxDnx gets a read-only API token of its own, whichever account installs it, that lasts until the plugin is uninstalled.
- **Plugins get their Monitor token once accounts are on**: a plugin that reads the Monitor API and was installed while the Monitor had no accounts receives its read-only token at its next install or update, instead of never getting one.
- **EasyZFS on kernels without ZFS**: on a kernel that does not ship ZFS, such as the one of Raspberry Pi OS, installing EasyZFS first builds the ZFS module with `zfs-dkms`, which DKMS rebuilds on every kernel update.

## 🦾 Raspberry Pi and other ARM boards

- **Memory on the Hardware page**: a Memory section shows the installed and usable memory, its type, speed and error correction when the system publishes them, and the slots in use, also on boards without SMBIOS, which take the size from the device tree. The ZRAM devices move here from the Overview memory card, with their compression ratio, savings and, when set, the writeback device and what it has written.
- **eMMC and SD cards as disks**: an eMMC or SD card is shown with its kind, model and wear from the card itself (life used and spare blocks), without SMART standby errors. The hardware boot areas of an eMMC, empty card readers and empty USB bays are no longer listed as disks, and the total capacity counts only real disks.
- **Sensors, board and network named as on the hardware**: Ethernet PHY sensors carry their interface name, the CPU temperature of ARM SoCs goes in the CPU group, bus captions such as *ISA adapter* are hidden only for device-tree devices, the board shows its SoC, the CPU counts the cores of every cluster, and an on-board Ethernet port that is not on PCI is listed. The SoC GPU appears on the Hardware page with its `/dev/dri` nodes.
- **Power and supply voltage**: the power of the SoC measured on the PMIC rails appears with the input voltage, and a supply voltage alarm (undervoltage or overvoltage) appears on the Hardware page and in Health, with a notification.
- **Reboot after a kernel update on non-Proxmox kernels**: an updated or newer kernel package of the same variant, such as the Raspberry Pi kernel, is detected as a pending reboot.
- **Firewall without legacy iptables**: when the kernel has no `ip_tables` module and iptables uses the legacy backend, the Security page explains that rules are saved but not applied, and Health shows one warning with the fix (switch iptables to `iptables-nft` or use the nftables `proxmox-firewall`) instead of critical, cascade and persistent errors.
- **Live GPU data for SoC GPUs**: clicking a SoC GPU (V3D, Mali, Adreno…) on the Hardware page opens the GPU window with its load per engine, clock, SoC temperature, the shared memory in use and the processes using it, including those inside containers. The details of an LXC name the GPU it receives: Intel, AMD, NVIDIA or the SoC GPU, such as Broadcom V3D.
- **Only what runs on ARM in the Catalog and the menus**: on an ARM host the VM options that create x86 machines (NAS, Windows, macOS, Synology, ZimaOS, Linux from ISO), the NVIDIA driver installer and PCI passthrough to VMs are hidden in the Catalog, the menu search and the menus; VMs from cloud images and templates stay.
- **OCI apps use the SoC GPU**: the GPU of an ARM board is detected and offered to every application that can use it. Selkies desktops (Webtop and the other desktop apps) render the desktop on it while the CPU encodes the video; applications that need VA-API, NVIDIA, ROCm or CUDA say why the board's GPU is not offered.

## 🔔 Notifications

- **Health notifications name the full file system**: a warning says "Host root filesystem (/) on rpool/ROOT/pve-1" with its free space instead of "/", and the routine readings smartd logs ("Temperature_Celsius changed from 61 to 62") are no longer passed to the AI rewrite as if they were faults.
- **A failed service is one notification that says why**: the lines systemd writes for one failure count as one event, named by its service, and the message adds what the service wrote before it stopped (for logrotate, "state file is already locked"). A group of failures lists each service with its reason and no longer suggests a node reboot.
- **Grouped notifications only when there is a group**: the same event arriving twice is no longer counted as one more, a single extra event arrives with its own message instead of a "+1 more" summary, and events too few to group are no longer dropped. A real group lists every event it holds, without the AI rewrite, which left lines out of the list.
- **Cluster notices speak from the node that sends them** ([#791](https://github.com/MacRimi/ProxMenux/issues/791), reported by [@Joshua1264](https://github.com/Joshua1264)): a peer that leaves or comes back is reported as "Lost contact with node …" or "Contact with node … restored", with the time it was absent from this node's cluster membership. When this node was outside the quorum itself at that time, the notice adds that the cause may be on this node or its network. Grouped notices use the same names.
- **High CPU alerts name the busiest processes** ([PR #801](https://github.com/MacRimi/ProxMenux/pull/801), contributed by [@jcastro](https://github.com/jcastro), [discussion #727](https://github.com/MacRimi/ProxMenux/discussions/727)): a sustained high CPU alert lists up to three processes with their PID and share of the host CPU, without command lines.
- **Silent Telegram delivery for notices and warnings** ([PR #800](https://github.com/MacRimi/ProxMenux/pull/800), contributed by [@jcastro](https://github.com/jcastro), [discussion #686](https://github.com/MacRimi/ProxMenux/discussions/686)): an option of the Telegram channel, off by default, delivers INFO, WARNING and recovery messages without sound; critical alerts still sound.
- **Notifications in Russian** ([PR #807](https://github.com/MacRimi/ProxMenux/pull/807), contributed by [@jcastro](https://github.com/jcastro)): the Monitor includes the Russian notification catalog, so notifications set to Russian no longer arrive in English.
- **Thinking mode for Ollama** ([PR #820](https://github.com/MacRimi/ProxMenux/pull/820), contributed by [@giuseppe99barchetta](https://github.com/giuseppe99barchetta)): the Ollama provider has a thinking mode setting: automatic (the model's default), disabled or enabled. Disabled, the recommended choice, answers faster and leaves more tokens for the notification text; models that require thinking keep using it.

## 💾 Backups

- **Restoring a host backup keeps the OCI applications of the host**: the records of OCI applications, with their pending operations and backups, are never deleted or replaced by a restore of the ProxMenux host backup, live or at boot; only the ones this host is missing are added. The same applies to the copies of those records in the cluster.
- **Host backups use the PBS namespace** ([issue #810](https://github.com/MacRimi/ProxMenux/issues/810), reported by [@bartclone](https://github.com/bartclone)): backups of the host to Proxmox Backup Server go to the namespace set on the PBS storage, or on a destination added in ProxMenux, for manual and scheduled runs, retention, listings, restores and key recovery, from the menu and the Monitor. Snapshots taken earlier in the datastore root stay listed and restorable.
- **Host backups with HA running** ([issue #821](https://github.com/MacRimi/ProxMenux/issues/821), reported by [@Joshua1264](https://github.com/Joshua1264)): the temporary files Proxmox writes in `/etc/pve`, such as those of the HA manager, are left out of the copy, and a directory whose files vanish while it is copied is copied again once instead of aborting the backup.
- **Boot configuration of ARM boards in the host backup**: `config.txt` and `cmdline.txt` of the Raspberry Pi firmware and the U-Boot `extlinux.conf` are saved when the host has them, and restored before the reboot; a `cmdline.txt` whose root disk does not exist on the host is kept as it is.
- **Backup destinations in compact rows**: the destinations of the Backup page share the design of the storage lists of the Storage page: one row each with its type, usage bar, used and free space and its actions, and the repository, kind and source below.
- **Backup jobs in aligned tables**: the scheduled host jobs and the VM and LXC backup jobs show one row per job under column headings (schedule, storage or retention, next and last run, state), with the count of active ones in the title; the storage retention rows and the PBS datastores follow the same columns, and the backups list takes the row style of the VM list.

## 🖥️ Proxmox Backup Server

- **Encrypted backup of the PBS configuration** ([PR #806](https://github.com/MacRimi/ProxMenux/pull/806), contributed by [@jcastro](https://github.com/jcastro)): the PBS menu makes an `age`-encrypted backup of `/etc/proxmox-backup` in `/root`, checks it by decrypting it and saves it with mode 0600. Datastore contents are not included.

## 📝 Log2RAM

- **Log2RAM keeps the history of the logs**: when rotating cannot bring the folder in RAM below 85%, because what fills it is not a log that rotates, the watch no longer rotates every log again every ten minutes; it waits until the folder grows. It also waits for the daily rotation of the system instead of making it fail.
- **Updating an optimization asks to restart when it needs it**: an update applied from the menu or from the Monitor that only takes effect at the next boot, such as Log2RAM while the journal and the task logs are still in RAM, asks whether to restart now, as the post-install already did. The pending reboot is recorded with what asked for it, so the Monitor's health shows "ProxMenux changes take effect after the next reboot: log2ram" until the host restarts. Log2RAM asks for it only while those folders are still in RAM.

## 🧭 Menu and installation

- **Installing or updating ProxMenux no longer fills /tmp**: each run left its copy of the repository, of about 500 MB, in `/tmp`, which Proxmox VE 9 keeps in RAM, so after several updates the host ran out of memory and filled its swap. The installer now removes its copy when it ends, and also the ones earlier runs left behind.
- **An update shows its catalog changes at once**: a catalog refreshed before updating ProxMenux no longer hides the sheets, notes and recipes the new version brings; the menu and the Monitor use them until their next refresh.
- **Persistent network names migrate the files of their first version**: the update recognises the `.link` files of the first version whatever the case of their MAC address, so it removes them and the ones it writes are the ones that apply ([#768](https://github.com/MacRimi/ProxMenux/issues/768)).
- **Uninstalling ProxMenux leaves nothing running**: the OCI watchdog service is stopped and removed, and the uninstall stops before removing anything when the routes of multi-container applications cannot be updated first.

## 🌐 Translations

- **Italian up to date for 1.3.0** ([PR #825](https://github.com/MacRimi/ProxMenux/pull/825), contributed by [@f3rs3n](https://github.com/f3rs3n)): the Monitor, the console and the documentation in Italian, with the new Plugins guide.
- **Better French in the menu** ([PR #831](https://github.com/MacRimi/ProxMenux/pull/831), contributed by [@grumlu](https://github.com/grumlu)): 80 menu texts in French are rewritten, with the English words left untranslated, broken spacing before colons and wrong wording fixed.
- **Spanish calls VMs and LXC containers by their name**: the Monitor, the menu and the documentation say VM and LXC where they said "invitado", and Samba guest access keeps its usual name. The texts of the security audit and of the VM and LXC firewall read naturally.
- **Analyze space reads well in every language**: thin pools, snapshots, snippets and ISO images are named as Proxmox VE names them in each language, and on a storage that only holds backups the list of VMs and LXC is titled Backups.

## 📚 Documentation and website

- **Documentation for VMs from cloud images**: a new page, "VM from cloud image", explains what cloud images and cloud-init are, each step of the wizard, how to sign in to the machine, how to change its configuration later and how to clone templates.
- **Documentation for VMs from templates**: a new page, "VM from template", explains how to prepare a Windows template, what the script does inside Windows, how to convert it and how to create machines from Linux and Windows templates.
- **English and Italian guides checked against ProxMenux** ([PR #826](https://github.com/MacRimi/ProxMenux/pull/826) and [PR #827](https://github.com/MacRimi/ProxMenux/pull/827), contributed by [@f3rs3n](https://github.com/f3rs3n)): the pages on VMs, cloud-init, templates, plugins and OCI networking describe what ProxMenux does.
- **Documentation links open in the right language**: the Docs badges written into the Notes of OCI applications, LXC and VMs follow the ProxMenux language, and a link without a language, including those already in existing Notes, opens the same page in the visitor's language instead of a not-found page.

## 🙏 Acknowledgments

- **[@jcastro](https://github.com/jcastro)** — storage analysis and cleanup, update protection for OCI applications, the safer recovery of interrupted image replacements, the encrypted PBS configuration backup, silent Telegram delivery, the busiest processes in high CPU alerts, snapshots with an age warning, SAS SMART tests, OmniRoute detection, notifications in Russian, and PrivateBin, MovieClaw, Penpot, Documenso and Internxt WebDAV in the catalog.
- **[@Vaso73](https://github.com/Vaso73)** — the firewall of each VM and LXC, update viewers that close cleanly, the LXC action bar on tablets and the test detector for OCI applications.
- **[@WRCAs](https://github.com/WRCAs)** — the name of the application in update confirmations, reboot markers of older kernel branches, and the request behind update protection.
- **[@f3rs3n](https://github.com/f3rs3n)** — the Italian translation for 1.3.0 and the English and Italian guides checked against ProxMenux.
- **[@grumlu](https://github.com/grumlu)** — the French menus.
- **[@MondoBoricua](https://github.com/MondoBoricua)** — MT3K PPTP Client.
- **[@giuseppe99barchetta](https://github.com/giuseppe99barchetta)** — the thinking mode of Ollama.
- **[@gnacho](https://github.com/gnacho)** — EasyZFS, the first app to run inside the Monitor.
- **Nguyễn Hưng** — the responsible report of a security issue fixed in this release.
- **Everyone who reported a problem or suggested an application**, named next to each change.

## 2026-11-26

### New version ProxMenux v1.2.9

![ProxMenux 1.2.9](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_129.png)

ProxMenux 1.2.9 goes straight to stable instead of a beta, so that everyone gets its fixes at once: Proxmox VE 9.2.33 and later keep a new identity line in every container, and OCI manager Apps needs this release to go on updating and modifying applications there. It also fixes four security issues in ProxMenux Monitor, so updating is recommended.

**ProxMenux Monitor** gains several users with profiles, sign-in with Proxmox VE and OpenID Connect accounts, a Catalog tab with everything ProxMenux can install or run, and wizards to create and remove LXC. **OCI manager Apps** adds dozens of applications, passes USB devices by their identity, updates faster and keeps what you change in Proxmox, also in stacks. ProxMenux Monitor now runs on ARM64 hosts, and ProxMenux speaks Russian.

A special thank you goes to [@jcastro](https://github.com/jcastro), [@Vaso73](https://github.com/Vaso73), [@f3rs3n](https://github.com/f3rs3n), [@MaEscalanteHe](https://github.com/MaEscalanteHe), [@domotick](https://github.com/domotick), [@dodog](https://github.com/dodog), [@Umnov91](https://github.com/Umnov91), [@devil1210](https://github.com/devil1210), [@danibauti94](https://github.com/danibauti94), [@phyrexia](https://github.com/phyrexia), [@gskbyte](https://github.com/gskbyte) and [@ilopmar](https://github.com/ilopmar) for their contributions, translations and reviews, to Rajan Nagarajan, Liam Giannini and hackchang for reporting security issues responsibly, and to everyone who reported a problem or tested the changes.

---

## 🔒 Security

- **ProxMenux Monitor serves its static files only from their own folder** (reported by Rajan Nagarajan): a crafted request to the route of the web interface's static files could read a file from outside that folder without signing in. The route now refuses any path that leaves it. Affects ProxMenux Monitor 1.1.7 to 1.2.8; updating is recommended.
- **A new Monitor no longer opens to anyone who reaches it** (reported by hackchang): until its owner sets a password, or chooses read-only or open access knowing the risk, a new installation serves only its first-run screen, protected by the setup code the installer shows. Affects ProxMenux Monitor 1.1.7 to 1.2.8; see *The owner chooses how the Monitor is reached* below.
- **Reading the snippets storage no longer changes it** (reported by Liam Giannini): the request that lists the storages able to hold snippets requires an administrator and only reads, so it no longer turns on snippets on the `local` storage. Affects ProxMenux Monitor 1.2.1.1 to 1.2.8.
- **The Monitor tells nothing about the host or the account before signing in** (reported by IS): the sign-in page no longer learns the name of the account or whether it uses two-factor authentication, and `/api/system-info` answers only whether the host is healthy, which is what status checkers such as Uptime Kuma read. The host name, uptime and security details need a session or a token. Affects ProxMenux Monitor 1.2.8 and earlier.

## 📦 OCI manager Apps — installing and updating

- **Update and Modify work on Proxmox VE 9.2.33 and later** ([#731](https://github.com/MacRimi/ProxMenux/issues/731), reported by [@jarvislamejor](https://github.com/jarvislamejor) and confirmed by [@ajmasia](https://github.com/ajmasia)): Proxmox now keeps a read-only `meta:` line with the creation time and identity of each container and renews it on its own. OCI manager Apps no longer takes it for a setting outside its profile or for a change made by someone else during an update. On Proxmox VE 9.3, which refuses to restore a backup over a container with another identity, an update that fails after replacing the container still restores the previous installation ([PR #741](https://github.com/MacRimi/ProxMenux/pull/741), contributed by [@jcastro](https://github.com/jcastro)).
- **A restored application can write to its volumes again**: on LVM storage, a restore gives the root of each managed volume to the root of the container, and an application that does not run as root, such as OpenCloud or Lemonade, could no longer write there. The rollback of a failed update, the recovery of a stack and the adoption of a restored backup in OCI Manage give each root back the owner the installation gave it (found by [@jcastro](https://github.com/jcastro) while testing Lemonade).
- **USB devices stay with their container after a reboot**: a UPS, a Zigbee or Z-Wave adapter or any USB device is passed by its vendor, product, serial number and port instead of the number the kernel gives it, so the container still starts and finds it when that number changes. A udev rule of the host lets the container write to that device only, and a serial adapter keeps the path the application uses. Installed applications switch to this on their next update or Modify, and so do the containers of a multi-container application such as Immich or Nextcloud. When a device comes back while its container runs, the container restarts by itself so the application finds it again.
- **NUT Server watches every UPS of the host**: the installation takes all the UPS found on USB (the advanced one lets you choose them), proposes the NUT driver each vendor needs, and writes the configuration of all of them each time the container is created. Two UPS of the same model are told apart by their serial number or their USB port, with a notice when NUT could not tell them apart.
- **Stacks keep what you change in Proxmox across every update**: the RAM, cores, variables, hostname, disk size and start at boot set in Proxmox on a member of Immich, Nextcloud, Paperless or Tandoor stay after any number of updates or recreations. Every stack now takes these changes into its record the same way a single application does.
- **Modify works on every container of a stack**: any member, the database and cache included, can change its CPU, RAM and swap (applied without a restart), its environment variables, and its extra paths and devices, from the menu and from the Monitor. In Immich the server's CPU_CORES follows its cores, and switching recognition between CPU and GPU no longer lowers the RAM you set. Its device tests were brought in step by [@f3rs3n](https://github.com/f3rs3n) ([PR #678](https://github.com/MacRimi/ProxMenux/pull/678)).
- **Modify changes the paths of an application, not only adds them**: *Paths* lists every path of the container. Any path mounted from the host, the application's own included, can point to another host directory, and extra paths can switch to read-only or be removed, in single applications and in every container of a stack. A removed container volume is deleted with its data once confirmed, and the application's own data is never removed.
- **Host directories can map the container user to a host user** ([PR #607](https://github.com/MacRimi/ProxMenux/pull/607), contributed by [@jcastro](https://github.com/jcastro), requested in [issue #518](https://github.com/MacRimi/ProxMenux/issues/518) by [@JMarcosHP](https://github.com/JMarcosHP)): the advanced installation and Modify offer **Mount user mapping (idmap)** for each host directory of an unprivileged single-container application, with presets for container root or the application user and a custom mapping. Files written in the container belong to the chosen host UID/GID, existing files keep their owners, and the mapping is kept through Update, Modify, recreation and restore. Proxmox validates every mapping, and mappings onto host root, NFS directories and nested mounts are refused.
- **Choose the VMID of each container of a stack** ([PR #674](https://github.com/MacRimi/ProxMenux/pull/674), contributed by [@jcastro](https://github.com/jcastro), requested in [issue #648](https://github.com/MacRimi/ProxMenux/issues/648) by [@jairignaciogg](https://github.com/jairignaciogg)): the advanced installation can give each service its own VMID instead of a consecutive block, in Compose stacks, Immich, Nextcloud, Paperless, Tandoor and the Arr suite. The IDs are checked against every VM and LXC of the cluster before anything is created.
- **Stack members without a LAN address reach the internet**: as on a Docker network, a member on the private network only, such as a headless browser or a worker, goes out through the main container, and nothing outside the application can open a connection to it. The host keeps its own forwarding setting. New installations get it; stacks installed before keep their network as it was.
- **Stacks keep their LAN address in the application URLs after an image update**: the address written once the stack is reachable on the LAN, as in Seafile, Snipe-IT or Baserow, is also saved in the record, so an update no longer brings back the private one.
- **Compose stacks show in the Monitor with their name and web address**: the main container of a stack such as Blinko, Planka or Sure is registered as the application, with its link, instead of the name of its Compose service, such as "web", without an address. Stacks registered before are corrected the next time the Monitor starts, unless their name was changed by hand.
- **Compose files with tmpfs mounts install** ([PR #619](https://github.com/MacRimi/ProxMenux/pull/619) and [PR #623](https://github.com/MacRimi/ProxMenux/pull/623), contributed by [@jcastro](https://github.com/jcastro)): `tmpfs:` and `volumes` of type tmpfs become a volatile mount of the LXC with their size, permissions and owner, in single applications and every member of a stack, and the summary before installing shows their size. Updates render them the same way.
- **Stacks bind their LAN address before the first start** ([PR #620](https://github.com/MacRimi/ProxMenux/pull/620), contributed by [@jcastro](https://github.com/jcastro)): an application URL that names the LAN address of the stack, such as `EXTRA_PUBLIC_URLS`, is set before its web service starts, so the first check passes.
- **Volumes belong to the user the image runs as** ([#728](https://github.com/MacRimi/ProxMenux/issues/728), reported by [@ajmasia](https://github.com/ajmasia)): an image that runs as a user other than root, with no PUID/PGID variables, gets its new volumes owned by that user, so it can write to them from the first start. Variables such as PUID/PGID and `volume_owner` still take precedence.
- **A command with quotes starts as written** ([#729](https://github.com/MacRimi/ProxMenux/issues/729), reported by [@ajmasia](https://github.com/ajmasia)): a Compose `command` such as `sh -c "... awk '{print $4}' ..."` reaches the container whole, and an argument that holds both kinds of quotes, which LXC cannot start, stops the installation and is named in the message.
- **An application without a health check has to stay up to finish the installation**: when it stops within its first seconds, the installation stops there and keeps its console messages in the log instead of reporting it as installed.
- **Every reason a Compose file cannot be installed is explained in words**: a path in memory (tmpfs) with an option that cannot be applied, its own networks, a logging driver, a runtime or network mode that cannot be used and the other cases the review detects now show a sentence in the user's language instead of an internal code.
- **Images with absolute paths in their layers install and update** ([PR #662](https://github.com/MacRimi/ProxMenux/pull/662), contributed by [@jcastro](https://github.com/jcastro)): some publisher images, such as recent Tailscale releases, name their files `/usr/local/bin/...`, which the Proxmox OCI import refuses. ProxMenux now prepares a compatible copy of the image before stopping the application, so the update never begins when the image cannot be imported, and the original image and its digest stay intact.
- **Images without /etc/passwd update like they install**: images built from scratch that run as a numeric user, such as DDNS Updater, update and recreate from the same temporary copy with `/etc/passwd` and `/etc/group` that their installation uses, which Proxmox needs to create the container. The downloaded image keeps its digest.
- **Images without DNS files reach the network** ([PR #650](https://github.com/MacRimi/ProxMenux/pull/650), contributed by [@jcastro](https://github.com/jcastro)): an image that ships without `/etc/resolv.conf` or `/etc/hosts` gets them before its first start, from the DNS settings of the container or the host.
- **An application installs again without reaching its registry**: when an application is removed, its last downloaded image stays in the template storage, and installing it again with the registry out of reach uses that image, with a notice. An update brings it to the current version once the registry is reachable.
- **Image copies work on filesystems that refuse quick copies** ([PR #608](https://github.com/MacRimi/ProxMenux/pull/608), contributed by [@jcastro](https://github.com/jcastro)): when a reflink is not allowed, the archive is copied normally instead of stopping the installation.
- **Stack updates reuse the image they already verified** ([PR #612](https://github.com/MacRimi/ProxMenux/pull/612), contributed by [@jcastro](https://github.com/jcastro)): Update and Recreate check the saved archive of each member and use it instead of downloading it again; a changed or damaged archive is downloaded as usual.
- **Faster updates of applications and stacks** ([PR #651](https://github.com/MacRimi/ProxMenux/pull/651) and [PR #654](https://github.com/MacRimi/ProxMenux/pull/654), contributed by [@jcastro](https://github.com/jcastro)): in a stack, members whose image did not change stay in place, and a stack with no new image is not stopped at all. The data of a container is held in a small placeholder instead of extracting the image again, and Proxmox is read through its own API instead of starting the command line for every check. In the tests, a complete update took about half the time.
- **Several updates in one go, without waiting between them** ([PR #654](https://github.com/MacRimi/ProxMenux/pull/654), contributed by [@jcastro](https://github.com/jcastro)): when several applications are selected, every question is asked first, and the updates then run one after another without pauses. The queue stops at the first failure unless chosen otherwise, and ends with a summary of each application and how long it took.
- **Outdated saved images are discarded at once** ([PR #656](https://github.com/MacRimi/ProxMenux/pull/656), contributed by [@jcastro](https://github.com/jcastro)): a saved image that is not the one to install is recognised by its manifest before its layers are read, so it no longer costs a full check of every layer. An image that is reused is still checked in full.
- **A failed update restores the previous installation by itself** ([PR #583](https://github.com/MacRimi/ProxMenux/pull/583), contributed by [@jcastro](https://github.com/jcastro)): when the new image fails after the container was already changed, Update and Modify run the same guarded recovery as "Recover the previous installation" in the menu, so the application returns to its previous image with its data. The recovery step stays in the menu for the cases it cannot restore safely.
- **Open WebUI keeps its sessions and two-factor authentication across updates**: the secret key the image generates on its first start lived outside the data volume, so every update created a new one, signed every user out and, with two-factor authentication enabled, stopped the application from starting. The update now gives the rebuilt container the existing key, and new installations generate it as a setting of the application.
- **A start command that points to a file added inside the container is caught before stopping anything**: when the start command set in Proxmox runs a file that is not in the new image, the update stops before touching the application and says how to set the start command of the image back.
- **Experimental: ZFS recovery points and shared layers** ([PR #655](https://github.com/MacRimi/ProxMenux/pull/655) and [PR #657](https://github.com/MacRimi/ProxMenux/pull/657), contributed by [@jcastro](https://github.com/jcastro)): two options, off by default. `PROXMENUX_OCI_RECOVERY=auto` takes a ZFS snapshot of the application instead of a vzdump backup before replacing its image; it is a local recovery point, not a portable backup. `PROXMENUX_OCI_LAYER_CACHE=1` keeps the downloaded layers so that images that share them download less.
- **Fewer updates left stuck halfway** ([issue #666](https://github.com/MacRimi/ProxMenux/issues/666), reported by [@jarvislamejor](https://github.com/jarvislamejor)): creating a container no longer keeps its new disk busy while showing progress, and a container left locked as `mounted` by a failed unmount is unlocked once nothing is mounted, so backups no longer fail on it. A changed member configuration now names the settings that changed, a relative entrypoint in a new image stops the update before the container is touched, and *Recover the previous installation* frees a record left pending by an operation that had already ended. A `lock: mounted` saved by mistake in the record of a stack member, from a moment it was mounted, no longer stops every later update with "A member configuration changed during the preparation".
- **The first update after the host restarts accepts the shared system folders** ([issue #668](https://github.com/MacRimi/ProxMenux/issues/668), reported by [@nortuzar](https://github.com/nortuzar)): folders under `/run`, `/dev`, `/proc` and `/sys` that a recipe shares, such as `/run/dbus` for Home Assistant, come back with another inode every time the host starts. They are now told by their filesystem, so the update no longer stops with "A shared source does not match its recorded identity".
- **Devices added from the Proxmox interface no longer stop an update** ([issue #603](https://github.com/MacRimi/ProxMenux/issues/603), reported by [@fernando-maqueda-rufo](https://github.com/fernando-maqueda-rufo)): Proxmox writes the path of a device it adds itself as `dev0: /dev/dri/renderD128,gid=993`, without `path=`. Update, Modify, adoption and the update of stacks such as Immich now read both forms, so these containers update instead of stopping with "dictionary update sequence element #0 has length 1" or "Immich device without a validated translation".
- **The group of a device inside the container is kept** ([PR #601](https://github.com/MacRimi/ProxMenux/pull/601), contributed by [@jcastro](https://github.com/jcastro)): when a GPU or device has a different GID inside the container than on the host, for example `44` for `video`, Update, Modify and recreation keep it, also when it was changed in Proxmox after the last operation. The host device is still verified as before, and applications that use an NVIDIA GPU, which comes through its runtime without a device group of its own, update and change as usual.
- **Backups and installations work with a restrictive umask** ([PR #597](https://github.com/MacRimi/ProxMenux/pull/597) and [PR #598](https://github.com/MacRimi/ProxMenux/pull/598), contributed by [@jcastro](https://github.com/jcastro)): with `umask 077` on the host, the backup on Proxmox Backup Server before an update and the creation of a new application no longer fail with permission errors. The image cache and the saved records keep their private permissions.
- **Applications of several containers that serve HTTPS install correctly** ([PR #591](https://github.com/MacRimi/ProxMenux/pull/591), contributed by [@jcastro](https://github.com/jcastro)): the check at the end of the installation accepts the certificate the image generates itself, as the installation of a single container already did.
- **Applications open from the address the installation shows**: the startup check now asks for `https://IP/` instead of `https://IP:443/`, the address a browser sends. An application that trusts the host of its first request, like Nextcloud, opens from the LAN address without an untrusted domain error.
- **A container in high availability is told what to do before anything is downloaded**: Update and Modify still cannot replace a container that HA manages, and now stop at the first check, before the image download, with the steps to remove it from HA, repeat the operation and add it back.
- **Updates respect the shutdown time of each application** ([PR #625](https://github.com/MacRimi/ProxMenux/pull/625), contributed by [@jcastro](https://github.com/jcastro)): the stop grace an application declares applies to updates, recoveries and stack stops, and a recovery checks the application on its Proxmox interface.
- **Each node lists only its own applications**: *Manage installed OCI applications* shows the containers the node hosts, so one migrated to another node of the cluster is managed there and no longer shows on the node it left. Its record stays on that node as history.
- **Installing from the OCI menu loads every helper it needs**, including the one that releases a container left locked while mounted.
- **Installing and updating show how the image download and its check advance**: the download shows the MiB received, the percentage, the layers and the seconds, also when updating an application or stack, and the integrity check shows the MiB checked and the percentage, for installs and updates alike.
- **The installation summary reads in groups**: the container and its resources, its data, its network, its variables and its start are set apart, each path shows its target below it, the variables sit in two aligned columns, and a stack shows its resources once.
- **OCI manager Apps opens about three times faster** ([PR #663](https://github.com/MacRimi/ProxMenux/pull/663), contributed by [@jcastro](https://github.com/jcastro)): the menu reuses the catalog data it prepared the last time, until any file of the catalog changes, and checks its Python modules without loading them twice. Installing an application still reads and validates its recipe.
- **New applications arrive without waiting for a ProxMenux update** ([PR #582](https://github.com/MacRimi/ProxMenux/pull/582), contributed by [@jcastro](https://github.com/jcastro)): OCI Manager opens at once (about twice as fast as before: the Proxmox version is read from the package database) with its local catalog and checks for new applications and recipe fixes in the background, without interrupting the menu (a new catalog shows the next time the menu is drawn), from `main` on stable hosts and from `develop` in the beta program. When there are new applications, the catalog entry of the menu says how many and opens their list, ready to install; they stay new until that list is opened. Otherwise the entry is **Refresh catalog**, which checks again on demand and says so if it could not. Only catalog files are downloaded, each checked against its Git hash; a recipe that needs a newer engine waits until ProxMenux is updated, and old copies of the catalog are cleaned up.
- **The first *Refresh catalog* always runs** ([PR #664](https://github.com/MacRimi/ProxMenux/pull/664), contributed by [@jcastro](https://github.com/jcastro)): choosing it right after opening the menu starts the refresh, even when the automatic check has just finished.
- **New applications arrive translated**: refreshing the catalog also brings the translations of its texts from the same version, so the sheet of an application added after the installation shows its tagline and description in the menu and the Monitor language instead of English. Only the language files that changed are downloaded.
- **Refreshing the catalog shows its progress**: *Refresh catalog* opens a progress bar with each step, from checking the catalog version to applying it, and counts the files as they download.
- **The OCI menu shows how many applications are installed**: the entry to manage them carries the count of installed containers, read from their saved records without waiting for Proxmox, and every count of the menu lines up in one column in every language.
- **Every container of a stack is listed with the name of its application**: in the lists of installed OCI applications and of updates, the containers of a stack show the name of the application and their role, such as *BookOrbit · postgres*, instead of the name of their Compose service.
- **The menu search finds each word of a name joined with capitals**: "craft" finds CADCraft, DeckCraft and every other ArtCraft application, and "cad" finds CADCraft, as in the Catalog tab of the Monitor.

## 🧭 OCI catalog — new applications

- **Proxmox Backup Server, Datacenter Manager and Mail Gateway, Windows, Windows ARM and ChromeOS Flex join the catalog** (Dockur images): each one in an unprivileged LXC with a password generated at installation. Windows and ChromeOS run as a QEMU virtual machine inside the LXC, with a menu to choose the Windows version or the ChromeOS channel; Windows ARM is offered on ARM64 hosts.
- **HedgeDoc, Planka, Sure, UniFi Network Application and ArchiveBox join the catalog**: applications that were waiting to run several containers now install with their own PostgreSQL, MongoDB or Redis, with the passwords and keys generated at installation and the administrator account shown at the end where the application has one. UniFi Network Application with MongoDB replaces the UniFi Controller image, which is no longer maintained, and ArchiveBox installs its current version as a single container.
- **Karakeep joins the catalog**: links, notes and images saved in one place, with full-text search by Meilisearch and its headless Chrome fetching the title, images and a copy of each page. Each service runs in its own unprivileged LXC, with the keys generated at installation, and Chrome is reachable only by Karakeep.
- **Mindwtr joins the catalog**: the GTD to-do app with its web app and its own sync server, in two LXCs. The web app forwards the sync API to the server, so the browser, desktop and mobile apps all sync through one address with the token generated during the installation.
- **BookOrbit joins the catalog** ([PR #645](https://github.com/MacRimi/ProxMenux/pull/645), contributed by [@devil1210](https://github.com/devil1210)): the reading platform and library manager for eBooks and light novels, with its PostgreSQL with pgvector in a second LXC. The books go in a host directory or a container volume. Compose stacks that use the `pgvector/pgvector` image get the same database handling as PostgreSQL.
- **Byparr joins the *Arr Suite*** ([PR #647](https://github.com/MacRimi/ProxMenux/pull/647), contributed by [@devil1210](https://github.com/devil1210)): a FlareSolverr replacement for Prowlarr, Jackett and the other *Arr applications, to get past Cloudflare challenge pages.
- **Zabbix joins the catalog** ([PR #689](https://github.com/MacRimi/ProxMenux/pull/689), contributed by [@jcastro](https://github.com/jcastro)): Zabbix 7.0 LTS with its web interface, server and PostgreSQL, each in its own unprivileged LXC, with the database password generated at installation and the server's export and SNMP trap data kept in backed-up volumes.
- **Seafile CE joins the catalog** ([PR #690](https://github.com/MacRimi/ProxMenux/pull/690), contributed by [@jcastro](https://github.com/jcastro)): file sync and sharing with its MariaDB and Redis in their own LXCs, every password generated at installation and the Go file server turned on.
- **PeerTube joins the catalog** ([PR #691](https://github.com/MacRimi/ProxMenux/pull/691), contributed by [@jcastro](https://github.com/jcastro)): the video platform with PostgreSQL and a password-protected Redis, a check that rejects a malformed public hostname before the first start, and 32 GB for videos by default.
- **netboot.xyz joins the catalog** ([PR #693](https://github.com/MacRimi/ProxMenux/pull/693), contributed by [@jcastro](https://github.com/jcastro)): a PXE boot menu to install systems or run rescue tools over the network. Its assets can live in a host folder, and the tips give the DHCP options to set and warn that its web interface on port 3000 has no login.
- **Music Assistant joins the catalog** ([PR #688](https://github.com/MacRimi/ProxMenux/pull/688), contributed by [@jcastro](https://github.com/jcastro)): the music library and streaming server, with the music folder of the host mounted read-only at `/media`.
- **Dispatcharr joins the catalog** ([PR #695](https://github.com/MacRimi/ProxMenux/pull/695), contributed by [@jcastro](https://github.com/jcastro)): IPTV streams, channels and program guides, with its bundled PostgreSQL, Redis and internal services reachable only inside the container.
- **Plik and Roundcube join the catalog** ([PR #696](https://github.com/MacRimi/ProxMenux/pull/696), contributed by [@jcastro](https://github.com/jcastro)): temporary file sharing, with a notice that uploads are anonymous by default, and a webmail for an existing IMAP and SMTP server whose session key is generated at installation and kept across updates.
- **Rallly joins the catalog** ([PR #697](https://github.com/MacRimi/ProxMenux/pull/697), contributed by [@jcastro](https://github.com/jcastro)): meeting polls with a private PostgreSQL, optional SMTP, administrator email, allowed emails and registration settings, and a check that stops with a clear message when a true/false setting has another value.
- **OmniTools joins the catalog** ([PR #707](https://github.com/MacRimi/ProxMenux/pull/707), contributed by [@jcastro](https://github.com/jcastro)): everyday tools for images, video, PDF files, text and data that run in the browser, so files never leave the device that opens them, in a single unprivileged LXC.
- **TP-Link Omada Controller joins the catalog** ([PR #713](https://github.com/MacRimi/ProxMenux/pull/713), contributed by [@danibauti94](https://github.com/danibauti94)): the controller for Omada access points, switches and gateways in an unprivileged LXC, with its discovery and management ports on the container's own address and its data and logs in backed-up volumes.
- **Nutify joins the catalog** ([PR #719](https://github.com/MacRimi/ProxMenux/pull/719), contributed by [@danibauti94](https://github.com/danibauti94)): the web interface for Network UPS Tools, with real-time battery, load and voltage dashboards, alerts and reports, for a USB UPS passed to its LXC or a remote NUT server. Its data, logs and certificate live in backed-up volumes.
- **Dell iDRAC Fan Controller joins the catalog** ([PR #720](https://github.com/MacRimi/ProxMenux/pull/720), contributed by [@danibauti94](https://github.com/danibauti94)): it holds the fans of a Dell PowerEdge at a low duty cycle while the CPUs are cool and hands control back to Dell's profile above a set temperature, through the iDRAC over the network. It works on iDRAC 6, 7 and 8, and on iDRAC 9 up to firmware 3.30.30.30.
- **Jellystat and Tunarr join the catalog** ([PR #698](https://github.com/MacRimi/ProxMenux/pull/698), contributed by [@jcastro](https://github.com/jcastro)): Jellyfin statistics with its own PostgreSQL, and TV channels built from a Plex, Jellyfin or Emby library.
- **Kutt, Joplin Server and Shlink join the catalog** ([PR #699](https://github.com/MacRimi/ProxMenux/pull/699) and [PR #700](https://github.com/MacRimi/ProxMenux/pull/700), contributed by [@jcastro](https://github.com/jcastro)): two URL shorteners, Kutt with a notice that its login needs HTTPS and Shlink with its API key shown after installation, and the Joplin notes sync server with PostgreSQL.
- **OpenProject joins the catalog** ([PR #701](https://github.com/MacRimi/ProxMenux/pull/701), contributed by [@jcastro](https://github.com/jcastro)): project planning with tasks, boards and Gantt charts, an administrator password generated at installation, and its database, cache and mail service reachable only inside the container.
- **Paperclip joins the catalog** ([PR #578](https://github.com/MacRimi/ProxMenux/pull/578), contributed by [@jcastro](https://github.com/jcastro)): the official image with its embedded PostgreSQL in one unprivileged LXC, data in `/paperclip`, authenticated setup, an automatic instance URL and optional provider API keys. Database migrations apply on their own during an update.
- **Movistar / O2 Cloud WebDAV Proxy joins the catalog**: it opens Movistar and O2 Cloud to WebDAV clients and backup tools, with a web dashboard to link the account through its SMS flow, authenticated WebDAV with a generated password, and the account credentials kept encrypted in a volume of their own.
- **Authelia joins the catalog** ([PR #581](https://github.com/MacRimi/ProxMenux/pull/581), contributed by [@jcastro](https://github.com/jcastro)): single sign-on and multi-factor authentication in one unprivileged LXC, with its configuration and SQLite database in a volume of its own, a generated administrator password and secrets, and the portal URL and cookie domain asked during the installation.
- **AirDC++ Web Client joins the catalog** ([PR #584](https://github.com/MacRimi/ProxMenux/pull/584), contributed by [@jcastro](https://github.com/jcastro)): Direct Connect file sharing with a web interface, its configuration in a volume of its own, and the download and share folders on volumes or host directories. The native Direct Connect ports are kept.
- **KitchenOwl, Krusader, Spoolman, Unbound and Z-Wave JS UI join the catalog** ([PR #580](https://github.com/MacRimi/ProxMenux/pull/580), contributed by [@jcastro](https://github.com/jcastro)): the KitchenOwl grocery and recipe manager as a two-container stack with a generated signing key, the Krusader file manager in the browser with a generated password, the Spoolman filament tracker, the Unbound recursive DNS resolver, and Z-Wave JS UI with authentication on and an optional USB or serial controller.
- **Thirteen ArtCraft applications join the catalog** ([PR #585](https://github.com/MacRimi/ProxMenux/pull/585), contributed by [@jcastro](https://github.com/jcastro)): CADCraft, DeckCraft, DesignCraft, EffectCraft, FigCraft, FilmCraft, GridCraft, LightCraft, PdfCraft, PhotoCraft, SoundCraft, VectorCraft and WordCraft, each the native Linux application streamed to the browser, with its settings in a volume of its own and documents on a volume or a host directory.
- **Nextcloud with MariaDB and Redis from LinuxServer** ([PR #590](https://github.com/MacRimi/ProxMenux/pull/590), contributed by [@jcastro](https://github.com/jcastro)): a new catalog application with LinuxServer Nextcloud, MariaDB and Redis in three containers. It installs itself with a generated administrator whose password is shown at the end of the installation, and user files can go to a host or NAS directory.
- **OpenCloud joins the catalog** ([PR #739](https://github.com/MacRimi/ProxMenux/pull/739), contributed by [@jcastro](https://github.com/jcastro), from the recipe of [@ajmasia](https://github.com/ajmasia)): file sync and sharing with its own identity provider, a generated administrator password and HTTPS on port 9200, with its configuration and data in backed-up volumes.
- **Papyra joins the catalog**: notes in Keep-style cards, each one a Markdown file in a volume you own, with a setup wizard on the first visit.
- **The official Cloudflare Tunnel image joins the catalog**: `cloudflare/cloudflared` runs the tunnel with the token of the Cloudflare Zero Trust dashboard, next to the image with a web interface that was already offered.
- **More applications** contributed by [@jcastro](https://github.com/jcastro): Lastboard ([PR #609](https://github.com/MacRimi/ProxMenux/pull/609)); miniserve, Wizarr, Unmanic, Restreamer and Recyclarr ([PR #610](https://github.com/MacRimi/ProxMenux/pull/610)); Semaphore UI, YOURLS, Snipe-IT and listmonk ([PR #611](https://github.com/MacRimi/ProxMenux/pull/611)); Apache Guacamole, with its web interface, guacd and PostgreSQL in their own LXCs ([PR #613](https://github.com/MacRimi/ProxMenux/pull/613)); GitLab Community Edition with a generated root password ([PR #614](https://github.com/MacRimi/ProxMenux/pull/614)); Ente Photos with its own S3 storage ([PR #615](https://github.com/MacRimi/ProxMenux/pull/615)); Baserow ([PR #616](https://github.com/MacRimi/ProxMenux/pull/616)); StopLiga for UniFi ([PR #624](https://github.com/MacRimi/ProxMenux/pull/624)); macOS from Dockur ([PR #626](https://github.com/MacRimi/ProxMenux/pull/626)); and HolyArrs ([PR #650](https://github.com/MacRimi/ProxMenux/pull/650)).

## 🧭 OCI catalog — applications and their sheets

- **Every application of the catalog has its own sheet**: a description of what it is, first-access notes and official screenshots, translated into the nine languages. Every image of the same application, from its project or from LinuxServer.io, shows the same text and screenshots, and the short line of the list stays as it was.
- **Every image of an application carries the name of its project**: Plex, Jellyfin, Emby and Duplicati no longer add "Official", and 111 names follow the spelling of their project, such as qBittorrent, FreshRSS, SABnzbd or WireGuard. Who publishes each image, the project itself or LinuxServer.io, shows in the source column.
- **Applications wear their official coloured logo**: DeepSeek Harness, Swagger UI, phpMyAdmin, Directus and Opengist use the coloured logo of their project, and black SVG icons such as Dgraph get their dark-theme version like any other black icon.
- **Docker keeps its blue whale**: the icon source now serves Docker's new monochrome mark at the address the Monitor used, which left Docker black and hard to see on the dark theme. The Monitor shows the blue logo again, also on Docker containers already registered.
- **The Tailscale logo stays readable in the dark theme of the Monitor**: like llama.cpp, Frigate, Portainer and Vaultwarden, it switches to its light version on a dark background.
- **Every application is listed under its own category name**: some applications named their category in their own words, such as *Productivity* or *AI*, so the Catalog tab showed them in English and as separate categories. They now use the name of the catalog, translated in every language.
- **Tdarr and Wizarr are listed in the *Arr Suite***, the category where Community Scripts also places them.
- **The Arr suite describes what it installs**: its entry lists the applications to choose, each in its own LXC, and the optional Jellyfin, Plex or Emby, with links to the Servarr wiki and the ProxMenux stacks page.
- **The Suite Arr sheet describes the whole suite** instead of Prowlarr alone.
- **AI applications start with room to work**: Ollama, Open WebUI with Ollama, llama.cpp, LM Studio and Stable Diffusion WebUI get 8 GB and 4 cores; Hermes, OpenClaw, AnythingLLM, Open WebUI and Faster-Whisper get 4 GB. Cores follow the RAM (one for every 2 GB, up to 8), and a default the node cannot give is lowered to what it has, with a notice.
- **Ollama and llama.cpp get a context window that fits their memory**: decided once the GPU is chosen, from where the model will live (the container's RAM, the GPU's own memory, or the system memory an AMD integrated GPU maps) and from the size of its context cache: 32k tokens on the CPU with 8 GB. The cache is compressed where every model can load with it, fully on the CPU and only its keys for llama.cpp on a GPU, and llama.cpp splits a model between the GPU and the CPU when it does not fit. On Update, an installation that still has the previous defaults is offered the new ones once, without recreating the container; values the user changed are kept.
- **llama.cpp runs faster on integrated GPUs and installs with every GPU**: with Vulkan it uses flash attention and larger batches, about 60% faster on a Radeon Vega, while staying stable when a model cannot use flash attention. An Intel integrated GPU gets 12 GB, since its memory comes from the container, and the Intel (SYCL) and AMD (ROCm) images get the larger disk they need.
- **llama.cpp is ready to load models**: every GGUF file saved in `/models` appears in its web UI and loads when it is chosen. The installation proposes 4 CPU cores, 8 GB of RAM and a 32 GB volume for the models, and its last screen shows how to download one from the container console. Its context size is now applied (8192 tokens instead of the model maximum), and with Intel/AMD (Vulkan) flash attention is off, which kept integrated Radeon GPUs such as the 680M from being reset in the middle of an answer.
- **The acceleration menu offers what the GPU can run, without warnings about ROCm**: on an AMD GPU that ROCm does not support, such as the Vega graphics of a Ryzen mini PC, llama.cpp and Ollama offer it with Vulkan, Frigate with VA-API and Immich for video, and the installation no longer shows a message saying that the ROCm image does not support it. Tested with llama.cpp on a Ryzen 7 5700U, with the GPU doing the work.
- **The ArtCraft applications can use the GPU**: the advanced installation of the thirteen ArtCraft applications offers an Intel or AMD GPU, and NVIDIA when the host has its driver and the NVIDIA Container Toolkit, like the other Selkies desktops of the catalog. With it, the desktop, the application and the video stream run on the GPU instead of falling back to CPU rendering. Tested with PhotoCraft on a Radeon 680M.
- **Copy and paste of images works in every Selkies desktop**: the 106 applications streamed with Selkies, the ArtCraft ones and the LinuxServer.io desktops, browsers and games, turn on the image clipboard, so an image or formatted text copied in the browser pastes into the application. A tip notes that the clipboard needs HTTPS. Installed applications get it on their next update from the menu or the Monitor, which offers it as a recommended setting.
- **Video, photo and design applications propose the resources they need**: the default installation of FilmCraft, EffectCraft, LightCraft, Kdenlive, Shotcut, OpenShot, HandBrake, Blender, darktable and RawTherapee proposes 6 cores and 8 GB of RAM, PhotoCraft, DesignCraft, GIMP, Krita and digiKam 4 cores and 6 GB, the drawing, CAD and audio ones 4 cores and 4 GB, and the office ones 2 cores and 3 GB. They draw on the CPU, and on a smaller node the proposal is lowered to what it can give.
- **Krita, Microsoft Edge and Pelorus open their desktop over HTTPS on port 3001**, the address current Selkies images accept.
- **Tailscale stays running**: the application received a disk mounted where its `/dev/net/tun` device should be, so `tailscaled` could not start and the container stopped over and over. It now receives the host device, and the catalog passes any Compose file that binds `/dev/net/tun`, `/dev/fuse` or `/dev/kvm` as a device instead of a volume. An existing Tailscale installation needs to be installed again to receive the device.
- **Tailscale keeps starting after configuring a subnet**: to change settings from its web interface, Tailscale turns on its web client, which takes port 5252 on the Tailscale address. The web interface on the LAN listened on every address of that port, could no longer start and the container restarted over and over. It now listens on the LAN address of the container, and IP forwarding is turned on inside the container so that subnet routes work. Existing installations get it with their next update.
- **AdGuard Home updates once it is set up**: the setup wizard answers on port 3000 and, once AdGuard Home is configured, the web interface moves to port 80. The check after an update or a Modify now accepts either port, so a configured installation is no longer reported as a failed update. It applies to existing installations as well.
- **AdGuard Home Sync updates with its API turned off**: the check after an update or a recovery follows `API_PORT`, so with the API off (`API_PORT=0`) the container only has to keep running, and with another port that port is checked.
- **Stirling PDF installs from its official GitHub registry** ([PR #600](https://github.com/MacRimi/ProxMenux/pull/600), contributed by [@jcastro](https://github.com/jcastro)): the registry it used stopped serving the image, so the installation failed before any container was created. It now uses `ghcr.io/stirling-tools/stirling-pdf`.
- **Vikunja keeps users signed in after a restart**: the installation generates the key that signs the sessions, so a restart of the container no longer signs everyone out. The advanced installation asks for the public URL used behind a reverse proxy or a custom name, and Vikunja is now tested in the ProxMenux lab.
- **netboot.xyz gets through a slow first start** ([PR #694](https://github.com/MacRimi/ProxMenux/pull/694), contributed by [@jcastro](https://github.com/jcastro)): it waits for the network before downloading its menus, recovers from a saved menu version that no longer exists, and starts its web interface and TFTP anyway when there is no internet.

## 🖥️ Monitor — users, profiles and sign-in

- **The owner chooses how the Monitor is reached**: until someone decides, the Monitor serves only its first-run screen, and a new installation asks for the setup code the installer shows (also in *Settings → Show Monitor Setup Code*). Without a password it can be read-only, where it is seen but nothing runs or changes, or open, chosen knowing the risk; removing the password asks which of the two it becomes. An installation already without a password stays as it was.
- **Every action of the Monitor is checked against its own permission**: running scripts and tools, controlling VMs and LXC, managing backups, updating, opening terminals and administering are allowed request by request, and the single-use ticket of a terminal, script or download carries the permissions of whoever asked for it. Each sign-in keeps the access it has today, and the user profiles build on this.
- **Several users, each with a profile**: in *Security → Users* an administrator adds local users, each with their own password, two-factor authentication and avatar, and a profile: Administrator, Operator with terminal, Operator without terminal or Observer. The current account becomes the first administrator without signing in again and keeps its API tokens; an API token never does more than its user, and the Monitor always keeps one administrator. A user can also be deactivated and kept: they cannot sign in and their sessions and API tokens stop working until they are activated again.
- **Each profile sees the buttons it can use**: controlling VMs and LXC, backups, updates, scripts, terminals and the Monitor settings appear only to the profiles that allow them, and an Observer sees everything without being offered actions. Anything refused for the profile says so in the language of the dashboard.
- **A custom profile chooses areas and actions**: next to the fixed profiles, *Custom* picks the parts of the dashboard a user sees (General, Apps, Menux, VMs and LXC, Node, Backup, Logs) and the actions they may take, and the Monitor refuses the rest, also to their API tokens. Security, Settings and the own account are always available; the audit and administering stay with administrators.
- **OpenID Connect and Proxmox VE accounts get a profile too**: each allowed OpenID Connect subject has a name and a profile, and signs in as itself, not as the local account. Rules give Proxmox VE users and groups a profile (the rule of the user first, then the first rule of one of their groups); without one, Sys.Modify on `/` is Administrator and Sys.Audit Observer, and saving rules never removes the administration of whoever saves them.
- **Sign in with Proxmox VE accounts** ([issue #589](https://github.com/MacRimi/ProxMenux/issues/589), requested by [@LoganJFisher](https://github.com/LoganJFisher)): the users and realms of Proxmox VE, with their two-factor authentication, sign in to the Monitor, next to its local account or instead of it. A session open in the Proxmox VE web interface signs in to the Monitor too when both are opened over HTTPS at the same address. Users with Sys.Modify on `/` get full access, and those with only Sys.Audit, read-only access.
- **Sign in with OpenID Connect** ([PR #466](https://github.com/MacRimi/ProxMenux/pull/466), contributed by [@jcastro](https://github.com/jcastro), requested in [issue #123](https://github.com/MacRimi/ProxMenux/issues/123)): with a local password, *Security → OpenID Connect* adds sign-in through an identity provider such as Authentik, Keycloak or Pocket ID. Only the provider users listed by their subject get in, with administrator access, and the local password and its 2FA keep working. A provider with a certificate from a private CA is trusted once that CA is added to the host with `update-ca-certificates`.
- **A new password ends the other sessions, and an access log names who did what**: changing a password, or an administrator setting one, signs out that user's other browser sessions while their API tokens keep working. *Security → Access activity* lists sign-ins, changes to accounts, profiles and sign-in settings, and every action a profile refused, with the account and address; passwords, codes and tokens are never recorded.
- **Proxmox and OpenID Connect accounts can set their avatar and display name**: they are kept in the Monitor for that account, only decorate the header, and its identity and permissions still come from where it signs in.
- **The sign-in page marks the account in use**: when both local and Proxmox VE accounts can sign in, the selected one is shown in blue, and the page is titled simply *Sign in*.
- **Profile changes wait for Edit**: the avatar can only be replaced or removed after pressing *Edit*, and the card shows what can be changed with the same contrast as the other settings.
- **Access activity opens on demand**: in *Security*, the list of sign-ins and changes stays folded under its title and is read when it is opened, so the page no longer grows with every sign-in.
- **The Security page opens faster**: the Secure Gateway card reads its status, networks and storages at once, and the whole folded header of *Access activity* responds to the pointer.
- **The PBS keyfile and host backups download only with administrator access**: an API token with read-only scope keeps reading the Monitor, while the encryption key and the backup archives require a full administrator token or a signed-in session.
- **The PBS keyfile downloads with sign-in enabled** ([issue #661](https://github.com/MacRimi/ProxMenux/issues/661), reported by [@danibauti94](https://github.com/danibauti94)): *Download* in the PBS keyfile panel saves `pbs-key.conf` when the Monitor asks for a password, the same way host backup archives download.

## 🖥️ Monitor — Catalog tab

- **A Catalog tab gathers everything ProxMenux can install or run**: OCI applications, Community Scripts, the virtual machines of *Create VM* and the tools of every menu, with a global search (by name, category or publisher, such as LinuxServer.io), a random featured carousel and sections that mirror the menu. Each item opens a sheet with what it is, notes, screenshots with their source, resources and links, and runs in the Monitor terminal with the same dialogs as the menu. Scripts maintained outside ProxMenux are marked as third-party. Like the OCI menu, the tab checks for a newer application catalog in the background, at most every six hours, without slowing the page. Its list is prepared when the Monitor starts, and the Community Scripts list is renewed in the background, so the tab opens at once.
- **One application, one category in the Catalog tab**: the same application from OCI and Community Scripts sits in the category of its OCI image, and its sheet offers the other sources under *Also available* even when their names differ (Crafty and Crafty Controller, Kiwix Serve and Kiwix…). An installed script keeps the category Community Scripts gives it.
- **Downloads is its own category**: it holds only download clients (qBittorrent, Transmission, SABnzbd, JDownloader…), and storage and sharing applications are listed under *Files & Sharing*.
- **Community Scripts tools hold only host management scripts**: a host script filed under another category, such as Scrutiny Collector under Monitoring & Analytics, now sits with the applications of that category instead of opening a section of tools of its own.
- **Installing from the Catalog tab creates the container** ([issue #548](https://github.com/MacRimi/ProxMenux/issues/548), reported by [@dodog](https://github.com/dodog)): an app or option launched from the Catalog tab no longer passes `BASH_ENV` down to `pct` and `qm`, whose taint mode refused to run any command with it, so creating the container or VM failed with "Insecure $ENV{BASH_ENV}" on every host.
- **VM menus open at once from the Catalog**: *Create VM System NAS*, *Windows* and *Linux* open their menu in the terminal, as in the console, without their sheet first.
- **Catalog sheets keep long links inside the window**: a long documentation address is shortened instead of pushing the sheet sideways, and a Community Scripts link written without its web address, such as ARR-Stack's documentation, opens its GitHub page.
- **Every black app icon shows on the dark theme**: icons drawn as a black mark, such as AnythingLLM, LibreOffice, Umami or the Apple logo of macOS, use their light version on the dark theme, or are shown inverted when there is none. The catalog marks these icons, so a new application gets it with a catalog refresh, without waiting for a ProxMenux update.
- **Community Scripts logos and refreshed catalogs follow the dark theme too**: black Community Scripts logos, such as Cockpit or AFFiNE, use their light version, and the Monitor reads the catalog the engine is using, so a refreshed catalog brings its icons without a ProxMenux update.
- **The Hermes logo can be seen in the dark theme**: like Frigate and llama.cpp, Hermes uses a light version of its logo when the Monitor is in the dark theme. It applies to existing installations as well.

## 🖥️ Monitor — VMs and LXC

- **Containers created from an OCI image are their own type in the Monitor**: the VM and LXC list shows them as "OCI" in their own colour, the type filter has an OCI option, and the Overview and the VM and LXC summary count them apart from the other LXC.
- **A compact list of VMs and LXC** ([PR #683](https://github.com/MacRimi/ProxMenux/pull/683), contributed by [@Vaso73](https://github.com/Vaso73)): each guest can show as one row with the columns you choose, reorder, resize and sort by, next to the usual cards, with a filter by type. A row or a card opens the guest details. On a phone the list keeps CPU, memory and disk as icons with their bars, and updates as a violet line.
- **Create an LXC from the Monitor** ([PR #706](https://github.com/MacRimi/ProxMenux/pull/706), contributed by [@Vaso73](https://github.com/Vaso73)): *Create LXC* in VMs & LXCs walks through system, access, resources (with mount points and GPU, Coral, NPU or USB hardware), network and review to create an unprivileged container from an official Proxmox template, downloading and verifying the template when needed, with the same engine as the console wizard. It is offered to administrators. While it creates, each Proxmox task (create, prepare, start) is listed with its state, time, live log and the warnings Proxmox wrote, and reopening the page during a creation follows the same operation. Nesting is on by default, as in the Proxmox interface, since systemd 255 and later need it; its switch is in the System step together with starting on boot, starting after creation and the first-boot preparation, which explains what it changes. A download shows its progress and the template is chosen right away, as is one already on the storage, and *Create LXC from template* in the Catalog tab opens the same wizard.
- **LXCs created from a template carry the ProxMenux Notes**: once the creation ends, the container's Notes in Proxmox show the ProxMenux logo, the template, CPU, RAM, disk, mount points, network and hardware, with the Docs, Code and Ko-fi badges, as the VMs and OCI applications already do. This applies to the Monitor wizard and the console menu, and Notes the user has already changed are left alone.
- **LXCs created from a template carry the ProxMenux tags**: `proxmenux`, `lxc` and the distribution of the template, such as `debian` or `alpine`, as VMs and OCI applications carry theirs.
- **Remove an LXC from the Monitor** ([PR #708](https://github.com/MacRimi/ProxMenux/pull/708), contributed by [@Vaso73](https://github.com/Vaso73)): administrators remove a stopped, ordinary LXC after typing its ID, with the Proxmox options to purge it from jobs and destroy unreferenced disks. The dialog explains what blocks a removal and offers to turn off Proxmox protection in a separate step, and it reports success only once Proxmox confirms the container and its disk are gone.
- **App registrations travel with their container** ([issue #665](https://github.com/MacRimi/ProxMenux/issues/665), reported by [@macedot](https://github.com/macedot)): the apps registered for a container are also kept inside it and in the cluster. A container restored under another VMID, or in another order, gets its own apps back instead of those of the VMID, and one that migrates keeps them on its new node. A container whose registrations may belong to another one, from a backup made before this version, is marked as such in `/api/vms`.
- **No more false OCI update alerts in the Monitor** ([PR #704](https://github.com/MacRimi/ProxMenux/pull/704), contributed by [@jcastro](https://github.com/jcastro)): an image published in the Docker format is saved under another digest, and the Monitor took that for a new version. It now compares the image the same way the updater does, by its layers and build time, and still reports real rebuilds that keep their version number.
- **Scheduled LXC updates of the system only finish as completed**: a schedule saves the targets shown on screen, and a container whose applications have no update method runs its system packages and reports the run as completed. An application chosen by name whose update method is gone is still reported.
- **Paperless and Tandoor updates accept the hosts the user allows**: after an update the stack counts any answer of the application below 500 as running, as single containers already do, so restricting the allowed hosts in Proxmox no longer makes the update wait and fail.
- **AdGuard Home shows the same address everywhere**: the Apps page and the App tab read the same registration, which offers the interface on port 80 and the first-run setup on port 3000 only while it is still pending.

## 🖥️ Monitor — Proxmox Backup Server

- **A Proxmox Backup Server signs in with its own accounts**: on a PBS, the Proxmox accounts of the Monitor are those of Proxmox Backup Server, with its `pam` and `pbs` realms, its second factor, its web interface session on port 8007 and its users for the profile rules, and the sign-in page and Security name it.
- **Profiles of a Proxmox Backup Server choose among its own pages**: a custom profile on a PBS offers General, Datastores, Tasks and System Logs with the actions that apply there (running tools, updating, terminals), and its Datastores and Tasks tabs follow those choices.
- **A Proxmox Backup Server shows its network and hardware**: the Network and Hardware tabs, with the new system information, the memory, PCI, USB and disks, follow the Datastores and Tasks of a PBS, without the Proxmox VE tools such as GPU driver installers, the GPU switch mode or the network flow of guests. Custom profiles choose them as *Network and hardware*.
- **On a Proxmox Backup Server, the update button of the Health Monitor runs the PBS update**: it refreshes the repositories PBS already has, shows the package upgrade for review and never runs the Proxmox VE steps.
- **The estimated full date of a new PBS datastore reads "Not enough data yet"** until PBS has a trend to estimate from.
- **Rules for Proxmox Backup Server accounts start with a user**: *Add rule* on a PBS starts a rule for a user, since PBS has no groups, and the Hardware tab no longer suggests installing Coral TPU drivers, which a PBS does not offer.

## 🖥️ Monitor — performance and health

- **The Monitor reads the status Proxmox already collects** ([#687](https://github.com/MacRimi/ProxMenux/issues/687), reported by [@matferna](https://github.com/matferna)): guest and storage lists, guest states and configurations come straight from the files Proxmox keeps in `/etc/pve`, instead of starting `pvesh`, `qm` and `pct` every minute. An idle host goes from about 9% of a CPU core to 2.5%, the per-minute load spikes are gone, VM disk usage is read every 5 minutes and only from VMs with the guest agent enabled, so a VM with `agent: 0` no longer leaves a `qga command failed` error in the journal ([#730](https://github.com/MacRimi/ProxMenux/issues/730), reported by [@Epic-Gamer2002](https://github.com/Epic-Gamer2002)), and the graph data is only prepared while someone uses the Monitor. A node with no guests yet reads them the same way (thanks [@itasli](https://github.com/itasli)). The first minutes after the Monitor starts are light as well: commands inside the containers run without starting `pct`, each backup storage is read once for every guest, and the storage status is shared between containers. On a host with 57 guests the start went from about 330 seconds of CPU to 34.
- **The Overview follows the host live**: while it is open, CPU and memory refresh every 2 seconds, with CPU measured over that interval, and guests and network every 10 seconds, the pace at which Proxmox updates guest status. The VMs & LXCs list follows the same 10 seconds, and these refreshes pause while the browser tab is hidden.
- **The Monitor reads CPU, memory and temperature once for everything**: the dashboard, the health checks, the Prometheus export and the temperature history all take the reading of the vital-signs sampler instead of reading the host on their own. Health checks no longer start `sensors` or take a CPU sample of their own, and high CPU, memory and temperature alerts follow the time the readings cover, so they fire the same whether or not the Monitor is open. The temperature alert now fires after three minutes above 80 °C with the sampler alone.
- **How often the Monitor reads the host can be changed** ([PR #721](https://github.com/MacRimi/ProxMenux/pull/721), contributed by [@gskbyte](https://github.com/gskbyte)): *Health Monitor Thresholds* has a section for the intervals between readings of the CPU, temperature and memory, so a small or passively cooled host can read less often. Changes apply at once, and every health alert still needs readings sustained over its whole window.
- **Dismiss works on an unavailable storage and on RAM and swap usage**: in the Health Monitor, dismissing these alerts now silences them for the chosen time, the same as every other dismissable alert.
- **A network share mounted read-only on purpose is healthy**: an NFS or CIFS mount whose Proxmox storage, `/etc/fstab` entry, systemd mount unit or container mount point (`ro=1`) asks for read-only shows as reachable and read-only, with no warning. The warning is kept for a mount that is read-only while its configuration asks for read-write.
- **NVIDIA GPU temperature with decimals** ([issue #659](https://github.com/MacRimi/ProxMenux/issues/659), reported by [@MacAre](https://github.com/MacAre)): drivers that report the temperature with decimals, such as `70.57 C`, show it in the Monitor and its API instead of an empty value.
- **SSD wear read from the drive itself** ([PR #677](https://github.com/MacRimi/ProxMenux/pull/677), contributed by [@jcastro](https://github.com/jcastro), reported in [issue #646](https://github.com/MacRimi/ProxMenux/issues/646) by [@yimgame](https://github.com/yimgame)): on SATA SSDs whose attribute 230 counts up or down depending on the firmware, such as WD Green and WD Red, the Monitor reads the standard ATA endurance statistic instead, so a new drive no longer shows 0% life left. An NVMe drive in a USB enclosure keeps its wear bar.
- **A Lynis installed from a package is recognized** ([issue #675](https://github.com/MacRimi/ProxMenux/issues/675), reported by [@ottnorml](https://github.com/ottnorml)): the Lynis menu, the Security page and Audit & Report find a Lynis from the Debian package or the CISOfy APT repository in `/usr/sbin`, and run its audit. ProxMenux updates and removes only the copy it installs; a Lynis installed another way is updated and removed the same way it was installed.
- **The report of the last Lynis audit is kept**: the Security page, Audit & Report and the Lynis menu read the Lynis version from its script without running Lynis, so `/var/log/lynis-report.dat` keeps the last audit with its hardening index and date.
- **A renewed custom certificate is used without a restart** ([issue #307](https://github.com/MacRimi/ProxMenux/issues/307), reported by [@peterurbanec](https://github.com/peterurbanec)): HTTPS with a custom certificate now follows its files the same way the Proxmox certificate option does. When Proxmox ACME, certbot or any other tool renews them, the next connection gets the new certificate.

## 🖥️ Monitor — interface

- **The Monitor uses the whole window**: every page runs the full width of the screen. On a desktop the header sits on the page with the tabs in one block that stays at the top, and clicking anywhere on the header opens the health monitor. On a phone the tab bar spans the screen. On both, the tab bar hides when scrolling down and comes back when scrolling up, without flickering at small movements. Corners are a little less rounded throughout.
- **Every page fits a phone**: counters, badges and long names wrap or shorten on narrow screens instead of overlapping, the system log no longer scrolls sideways, the threshold sliders keep their values apart, card titles are smaller, and counts read in singular when there is one. The buttons of the VM and LXC window fit one row, with their names on hover.
- **Lists fit on phones**: remote mounts show their whole path on a line of its own with the badges below it, active suppressions put the alert under its badge and button, and the backup list of a VM or CT wraps its buttons and offers *Delete selected* only when there are backups.
- **The terminal on phones uses its full height and works sideways**: it takes 60% of the screen again instead of 24 rows, and turning the phone keeps the open session instead of leaving the terminal blank. Held upright it shows a hint to turn the phone to see ProxMenux menus in full; sideways, the terminal fits the screen and the dashboard header scrolls away instead of covering half of it.
- **The install prompt on Android says what is possible**: Chrome installs the Monitor as an app only over HTTPS with a valid certificate. Over plain HTTP the prompt explains it, links to the HTTPS setup and shows how to add a shortcut, and over HTTPS it names the menu entry Chrome shows, *Install app*.
- **The welcome dialogs open one at a time and close at the first tap**: the welcome tour, the release notes and the install prompt opened together, one on top of another, and the install prompt could not be tapped while a dialog was open. Now each one waits for the previous to close.
- **The Monitor keeps its icon on an iPhone home screen over HTTPS**: with Proxmox's own certificate, as when the Monitor is opened by IP, iOS could not download the icon when adding the Monitor to the home screen. The icon now comes inside the page.
- **Charts end at their time axis**: the CPU, memory and network charts of the overview and the network page, and the metrics of VMs and containers, close right under their hours.
- **Bridges and VM and LXC interfaces share one list**: on the network page, *Virtual interfaces* shows each one on a single line with its state, link, address, speed and traffic since boot, filtered by kind and state and searchable, while physical interfaces keep their cards. As in the VM and LXC list, *Expand all* shows every interface as a full card and *Collapse all* returns to the list; the browser keeps the choice.
- **Open vSwitch on the network page** ([PR #595](https://github.com/MacRimi/ProxMenux/pull/595), contributed by [@jcastro](https://github.com/jcastro), requested in [issue #499](https://github.com/MacRimi/ProxMenux/issues/499)): OVS bridges, bonds and internal VLAN ports appear with their tags, and each VM or CT shows on its OVS bridge, also behind the Proxmox firewall. Linux bridges are shown as before.
- **A compact network flow that can be folded**: the *Network flow* diagram draws smaller nodes and uses the whole width, so a host with many containers needs about half the height, and a bridge with few guests, such as a stack, takes a single row. Clicking its header folds it away, and the browser remembers it.
- **System information shows the processor and the board at a glance**: on the hardware page the CPU is drawn as one chip per socket with its cores and threads, next to its L1, L2 and L3 caches, frequency range and virtualization; the board sheet carries a schematic with its sockets and memory modules, the BIOS version and how old it is. On a phone the CPU reads as figures and the schematic is left out.
- **Disabled firewall rules show as disabled**: a rule turned off in Proxmox is listed dimmed with its direction and action, left out of the accept, drop and reject counts and the ports covered, and keeps its place when another rule is edited or deleted. Editing it keeps it disabled.
- **The top processes by memory are ordered by the memory each one uses**, so two processes with the same rounded percentage show in their real order.
- **Deleting a host backup job attached to a Proxmox job says what happens**: the Proxmox job keeps backing up its guests without that host backup. The USB picker says to press Refresh to look for drives again.
- **Secure Gateway installs Tailscale once the container is online**: the deploy waits until every Alpine repository answers before installing, so a container whose DNS is not ready right after it starts no longer fails with *package installation failed*. If it still cannot install, the wizard says why and removes the half-made container, so a retry starts clean.
- **A console dashboard on the node's own screen** ([PR #472](https://github.com/MacRimi/ProxMenux/pull/472), contributed by [@phyrexia](https://github.com/phyrexia)): `proxmenux-console`, run as root on the node's monitor or over SSH, shows a read-only text view of the node and the cluster: CPU, memory, network and disk with live and 60-minute graphs, quorum, the top guests by CPU and memory and the guest table, in the language set in ProxMenux. The Monitor feeds it from the status Proxmox keeps in `/etc/pve`, only while a console is open.
- **Disk sizes and SD cards read right whatever the language of the host** ([PR #636](https://github.com/MacRimi/ProxMenux/pull/636), contributed by [@domotick](https://github.com/domotick), reported in [issue #548](https://github.com/MacRimi/ProxMenux/issues/548) by [@dodog](https://github.com/dodog)): the Monitor runs its system commands with the C locale, so a host in French or Slovak no longer shows a disk such as an SD card with 0 MB, and SD cards are named as such.
- **The integrations guide opens in the language of the Monitor** ([PR #642](https://github.com/MacRimi/ProxMenux/pull/642), contributed by [@domotick](https://github.com/domotick)).

## 📝 Log2RAM

- **The journal stays protected until it is on disk** ([PR #579](https://github.com/MacRimi/ProxMenux/pull/579), contributed by [@f3rs3n](https://github.com/f3rs3n)): after installing or updating, Log2RAM keeps rotating the journal before each sync until the boot helper has moved it to disk, and a move that fails keeps Log2RAM from starting. Installations made with 1.2.8 receive the correction when post-install updates Log2RAM.

## 💻 Virtual machines and LXC

- **Create a plain LXC from the console** ([PR #671](https://github.com/MacRimi/ProxMenux/pull/671), contributed by [@Vaso73](https://github.com/Vaso73)): *Create LXC from template*, in the main menu's *Create VM and LXC from template or script* and in the Catalog tab, walks through system, access, resources, network and DNS, mount points and hardware (Intel, AMD and NVIDIA GPU, Coral, NPU and USB) with the same device handling as OCI manager Apps, then shows the whole plan in one review that creates the container or edits any step. A template downloaded during the wizard is used right away, and only system templates are offered, never OCI or Docker image archives.
- **Whole GPUs and USB devices that survive a reboot in new LXC**: an Intel or AMD GPU is passed with its card and render nodes, plus `/dev/kfd` on AMD, as *Add GPU to LXC* does. USB devices (UPS, Zigbee or Bluetooth dongles, serial adapters, Coral USB) are passed by their identity, as in OCI manager Apps, so the container still starts when the kernel numbers them again and restarts when one is reconnected. A device held this way by another container blocks only that device, not the rest.
- **Current Linux releases and seven new distributions**: the Linux VM creator offers Ubuntu 26.10 and 26.04 LTS, Fedora 45, Rocky Linux 10, Linux Mint 22.3 with Cinnamon or Xfce, openSUSE Leap 16, Alpine 3.24, Kali 2026.3 and Manjaro 26.1, and adds AlmaLinux, CentOS Stream, Oracle Linux, Pop!_OS, Zorin OS, CachyOS and NixOS. Ubuntu 20.04 and 25.10 and Debian 11, out of support, leave the list.
- **The ZimaOS VM asks which version to install**: the recent ZimaOS releases are listed, marked stable or beta, with the newest stable one selected. ZimaOS publishes its betas as regular releases, so the image downloaded is no longer a beta by default.

## 🔌 Hardware

- **Share a USB device with another machine over SSH** ([PR #468](https://github.com/MacRimi/ProxMenux/pull/468), contributed by [@jcastro](https://github.com/jcastro), requested in [issue #350](https://github.com/MacRimi/ProxMenux/issues/350)): from *Hardware: GPUs and Coral-TPU → USB/IP over SSH*, a host shares a selected device, such as a Zigbee or Z-Wave dongle, a printer or a Bluetooth adapter, and a Linux VM or machine connects it through SSH. It reconnects by itself after a network cut or when the device is unplugged and plugged back. Clients use a dedicated account limited to USB/IP, never the root keys of the cluster, and only the selected devices can be imported. Hubs, USB storage and USB network adapters are not offered.

## 💾 Backups

- **"Run now" on a scheduled VM/CT backup job no longer stops after 25 seconds** ([issue #588](https://github.com/MacRimi/ProxMenux/issues/588), reported by [@pixelido](https://github.com/pixelido)): the backup runs as its own Proxmox task, separate from the Monitor, and the Monitor follows it by its task ID while it carries on, however long it takes. A single VM or CT backup longer than ten seconds is no longer reported as failed while it is still running.
- **Local host backups follow every retention rule** ([PR #681](https://github.com/MacRimi/ProxMenux/pull/681), contributed by [@f3rs3n](https://github.com/f3rs3n)): a scheduled host backup to a local folder now applies the hourly, daily, weekly, monthly and yearly rules inherited from its Proxmox job, the same way vzdump does, together with keep-last. Archives kept by a calendar-only policy are pruned at the next successful backup.

## 🟢 NVIDIA

- **The installer recognizes GPUs listed with their subsystem IDs** ([PR #593](https://github.com/MacRimi/ProxMenux/pull/593), contributed by [@jcastro](https://github.com/jcastro), reported in [issue #592](https://github.com/MacRimi/ProxMenux/issues/592) by [@SystemIdleProcess](https://github.com/SystemIdleProcess)): cards such as the T400 and T1000 appear in NVIDIA's table with several IDs in one cell, so the installer said no version supported them while ProxMenux Monitor announced an update. They are now read from each row's identifier, and the list of supported GPUs each host keeps is rebuilt.
- **ProxMenux Monitor announces the driver the installer recommends**: the update shown in the Hardware tab and in notifications is now worked out by the NVIDIA installer itself, with its checks of the running kernel, NVIDIA's maintained branches, the host's GPUs and the NVENC patch. The Monitor no longer announces a version the installer would not offer.

## 🧭 Main menu

- **The menu opens at once, with or without internet** ([#684](https://github.com/MacRimi/ProxMenux/issues/684), reported by [@uppsju](https://github.com/uppsju)): the check for a new ProxMenux version waits at most one second for GitHub, so a new version is still offered as the menu opens, and without internet the menu opens right away with the version read on a previous start. `menu -o` (or `--offline`) skips the check entirely.

## 🦾 ARM64

- **ProxMenux Monitor runs on ARM64 hosts** ([PR #617](https://github.com/MacRimi/ProxMenux/pull/617), contributed by [@domotick](https://github.com/domotick), requested in [issue #548](https://github.com/MacRimi/ProxMenux/issues/548)): each release publishes a native ARM64 AppImage next to the x86_64 one, and the installer downloads the one for the host.
- **Native ARM64 build** ([PR #596](https://github.com/MacRimi/ProxMenux/pull/596), contributed by [@jcastro](https://github.com/jcastro)): ProxMenux Monitor can be built on ARM64 with its own tools and a verified AppImage runtime, and host backups on ARM use the system's Borg. The x86_64 build is unchanged.
- **The Hardware page shows the CPU and the board on ARM** ([PR #621](https://github.com/MacRimi/ProxMenux/pull/621), contributed by [@domotick](https://github.com/domotick)): boards without DMI, such as the Raspberry Pi, take the model from the device tree.
- **PXVIRT keeps its own repositories** ([PR #622](https://github.com/MacRimi/ProxMenux/pull/622) and [PR #628](https://github.com/MacRimi/ProxMenux/pull/628), contributed by [@domotick](https://github.com/domotick)): the post-install and the repository check recognise this ARM port of Proxmox VE, also when the Proxmox API does not answer, and leave its APT sources unchanged instead of switching it to the official ones.
- **Upgrade PVE 8 to PVE 9 explains the upgrade on PXVIRT** ([PR #643](https://github.com/MacRimi/ProxMenux/pull/643), contributed by [@domotick](https://github.com/domotick)): the assistant follows the official Proxmox VE upgrade, so on PXVIRT it shows how to upgrade instead: a Debian upgrade from bookworm to trixie, with the Lierfang source moved to trixie too.
- **An ARM host is offered only what runs on ARM** ([issue #548](https://github.com/MacRimi/ProxMenux/issues/548)): the Catalog tab of the Monitor, the menu search, the Community Scripts menu and the OCI menu list only the applications and scripts that declare ARM support, so nothing that would fail to install is offered. An amd64 host keeps the whole catalog.

## 🔔 Notifications

- **Telegram rich cards** ([PR #705](https://github.com/MacRimi/ProxMenux/pull/705), contributed by [@devil1210](https://github.com/devil1210)): a new Telegram option, off by default, sends each alert as a native card with a summary table and sections that expand, such as the guests of a backup with their result, size and time, or the events of the daily digest by category. When a card cannot be sent, the usual message goes out instead.
- **A Telegram topic for each category** ([PR #744](https://github.com/MacRimi/ProxMenux/pull/744), contributed by [@ilopmar](https://github.com/ilopmar)): in a supergroup with topics, each notification category can go to its own topic, such as Backups or Security. A category without one uses the *Default Topic ID*.
- **Rich messages for Apprise**: the Apprise channel has the *Rich messages* switch of the other channels, so notifications reach Matrix and the other Apprise services with their category emojis.
- **Grouped notifications say what happened**: when several events of the same kind arrive within a minute, such as OCI updates or backups starting, the summary names the kind of event in the language of the notifications and lists each additional one by its application and container, or by the guests of the backup.
- **Remote storage exclusions also cover its mounts**: a storage excluded in *Remote storage exclusions* no longer raises the stale mount alert, or its *Resolved* message, when its server goes offline. This applies to the storage mount on the host and to the same share mounted inside a container, such as a PBS in an LXC that keeps its datastore on that share.
- **A Corosync restart is not reported as a node failure** ([issue #605](https://github.com/MacRimi/ProxMenux/issues/605), reported by [@Joshua1264](https://github.com/Joshua1264)): a node that leaves the cluster is reported once it is still away after 60 seconds. If it comes back sooner, as during a package update, one notice names the node and how long it was away, sent when *Node reconnected* is enabled. It says that Corosync was stopped and started again only when the node announced that stop; otherwise it says the node lost contact with the cluster. Placeholder words such as *lost* or *unknown* are no longer shown as node names, and the peers a node sees after restarting its own Corosync are not reported as reconnected.
- **Every notification respects the notification categories**: each channel's category and event switches now apply to every route, not only to queued events. They cover notifications from scripts and the API, the GPU mode and SMART test results, recoveries (sent only to channels that accept the original alert), each category of a health summary, and rows held for the daily digest or quiet hours. Turning notifications off also stops the shutdown and reboot notices. Script and API notifications without an event of their own have a switch under **System**.
- **A local AI gets more time to answer**: with Ollama or an OpenAI-compatible server at the user's own address, the Monitor waits up to 60 seconds for the AI to rewrite and translate a notification, instead of 25. Long system mails, such as a returned mail or a smartd warning, now reach the AI's language on slower hardware. Cloud providers keep the 25-second limit.
- **The AI knows how often an error repeats**: the context passed to the AI includes again how many times an error has occurred and how often it comes back.
- **Current Groq and OpenRouter models first** ([PR #594](https://github.com/MacRimi/ProxMenux/pull/594), contributed by [@jcastro](https://github.com/jcastro)): Groq lists GPT-OSS and Qwen before the older families, and two free OpenRouter models that are no longer served were removed from the list.
- **Times stay whole in the digest email** ([issue #669](https://github.com/MacRimi/ProxMenux/issues/669), reported by [@christiannieveslauz](https://github.com/christiannieveslauz)): the HTML email of the daily digest and of the quiet-hours summary keeps a line such as `• 14:47  2 app updates available` in one row instead of splitting it at the time. Clock times and addresses are not taken as labels either.
- **Security warnings of the Health Monitor are not reported as failed logins** ([issue #733](https://github.com/MacRimi/ProxMenux/issues/733), reported by [@Carbanog](https://github.com/Carbanog)): an expiring certificate, a long uptime without updates, many failed logins in a day or Fail2Ban bans arrive as a new health issue with their reason, instead of an authentication failure with an empty source IP, user and service.
- **The container of an out-of-memory event is named in every notification**: the Health Monitor reads the whole kernel report of an OOM, so its notifications also say which LXC reached its memory limit instead of an unknown memory cgroup.

## 🧩 Community Scripts

- **Helper-Scripts is now Community Scripts**: the project changed its name and logo, and the main menu, the search, the launchers that run its scripts and ProxMenux Monitor show the new ones. The fastfetch logo menu keeps the Helper-Scripts logo as a tribute to tteck and adds the Community Scripts one. The menu sections that group scripts from other projects are now called *External Scripts*.

## 🌐 Translations

- **Russian** (suggested in [issue #599](https://github.com/MacRimi/ProxMenux/issues/599) by [@Umnov91](https://github.com/Umnov91)): ProxMenux Monitor, its notifications, the console menus and the documentation are available in Russian. It can be chosen when installing, in *Settings → Change language* of the menu, in the Monitor's interface language and on the documentation site.
- **Russian keeps one style** ([PR #630](https://github.com/MacRimi/ProxMenux/pull/630), [PR #631](https://github.com/MacRimi/ProxMenux/pull/631), [PR #632](https://github.com/MacRimi/ProxMenux/pull/632), [PR #633](https://github.com/MacRimi/ProxMenux/pull/633), [PR #634](https://github.com/MacRimi/ProxMenux/pull/634), [PR #635](https://github.com/MacRimi/ProxMenux/pull/635), [PR #644](https://github.com/MacRimi/ProxMenux/pull/644) and [PR #649](https://github.com/MacRimi/ProxMenux/pull/649), contributed by [@Umnov91](https://github.com/Umnov91)): the Monitor (6,612 texts), the console menus and the documentation were proofread with the polite form, the ВМ abbreviation, the menu names as the menus show them and «» quotes, and the contributing guide has a Russian style section.
- **Portuguese is Brazilian Portuguese everywhere**: the Monitor and the website, which mixed European and Brazilian forms (contentor and contêiner, ficheiro and arquivo, utilizador and usuário), now use Brazilian Portuguese like the menu, and the documentation quotes the Monitor's labels as they appear.
- **Slovak in ProxMenux Monitor** ([PR #576](https://github.com/MacRimi/ProxMenux/pull/576), contributed by [@dodog](https://github.com/dodog), reviewed by [@Vaso73](https://github.com/Vaso73)): clearer wording in several Monitor texts.
- **Slovak uses the formal address** ([PR #709](https://github.com/MacRimi/ProxMenux/pull/709), contributed by [@dodog](https://github.com/dodog), reviewed by [@Vaso73](https://github.com/Vaso73)), with clearer text in the Create LXC wizard, the console dashboard, the sign-in settings and Secure Gateway ([PR #710](https://github.com/MacRimi/ProxMenux/pull/710), [PR #712](https://github.com/MacRimi/ProxMenux/pull/712) and [PR #717](https://github.com/MacRimi/ProxMenux/pull/717), contributed by [@Vaso73](https://github.com/Vaso73)), and Slovak reviews of the Monitor and the plain LXC wizard ([PR #680](https://github.com/MacRimi/ProxMenux/pull/680), contributed by [@dodog](https://github.com/dodog), and [PR #692](https://github.com/MacRimi/ProxMenux/pull/692), contributed by [@Vaso73](https://github.com/Vaso73)).
- **French and Italian reviews of the new Monitor texts** ([PR #714](https://github.com/MacRimi/ProxMenux/pull/714), contributed by [@domotick](https://github.com/domotick), and [PR #711](https://github.com/MacRimi/ProxMenux/pull/711) and [PR #679](https://github.com/MacRimi/ProxMenux/pull/679), contributed by [@f3rs3n](https://github.com/f3rs3n)): the console dashboard, the compact VM/LXC list and the Create LXC wizard read naturally instead of word for word.
- **French reads naturally** ([PR #618](https://github.com/MacRimi/ProxMenux/pull/618), contributed by [@domotick](https://github.com/domotick)): machine-translation errors and French typography corrected across the translation.
- **Automatic translations of the console menus**: new Russian strings contain only the translated text, and every language keeps the capital letter at the start of a sentence.

## 📚 Documentation and website

- **The documentation follows the current interface** (contributed by [@MaEscalanteHe](https://github.com/MaEscalanteHe)): every section was checked against ProxMenux and brought in line ([PR #574](https://github.com/MacRimi/ProxMenux/pull/574), [PR #575](https://github.com/MacRimi/ProxMenux/pull/575), [PR #586](https://github.com/MacRimi/ProxMenux/pull/586), [PR #587](https://github.com/MacRimi/ProxMenux/pull/587), [PR #637](https://github.com/MacRimi/ProxMenux/pull/637), [PR #638](https://github.com/MacRimi/ProxMenux/pull/638), [PR #639](https://github.com/MacRimi/ProxMenux/pull/639), [PR #640](https://github.com/MacRimi/ProxMenux/pull/640), [PR #641](https://github.com/MacRimi/ProxMenux/pull/641) and [PR #652](https://github.com/MacRimi/ProxMenux/pull/652)), with new pages for the notification events ([PR #702](https://github.com/MacRimi/ProxMenux/pull/702)), custom Compose stacks, tmpfs and USB devices by identity ([PR #703](https://github.com/MacRimi/ProxMenux/pull/703)) and the Backup tab of the Monitor ([PR #724](https://github.com/MacRimi/ProxMenux/pull/724)), and the OCI manager pages quoting the current wording ([PR #725](https://github.com/MacRimi/ProxMenux/pull/725)).
- **An up-to-date website** (contributed by [@MaEscalanteHe](https://github.com/MaEscalanteHe)): Next 16, TypeScript 7 and Node 26 ([PR #667](https://github.com/MacRimi/ProxMenux/pull/667)), Tailwind 4 ([PR #676](https://github.com/MacRimi/ProxMenux/pull/676)) and Mermaid 12 ([PR #670](https://github.com/MacRimi/ProxMenux/pull/670)), fewer dependencies ([PR #557](https://github.com/MacRimi/ProxMenux/pull/557), [PR #673](https://github.com/MacRimi/ProxMenux/pull/673) and [PR #682](https://github.com/MacRimi/ProxMenux/pull/682)), a repaired sitemap, search index and internal links ([PR #685](https://github.com/MacRimi/ProxMenux/pull/685)) and evenly spaced numbered steps ([PR #726](https://github.com/MacRimi/ProxMenux/pull/726)).
- **Pages for creating an LXC from a template and for the Catalog tab**: the steps of the LXC wizard, what the container gets and how it is removed, and what the Catalog offers, its sheets and how each item runs, with screenshots. The Docs badge in the Notes of these LXCs opens the LXC page.

## 🙏 Acknowledgments

- **[@jcastro](https://github.com/jcastro)** — sign-in with OpenID Connect, USB/IP over SSH, Open vSwitch on the network page, the native ARM64 build, faster updates that recover by themselves, user mapping for host directories, the choice of VMIDs in stacks, the catalog refreshed without updating ProxMenux, and dozens of new catalog applications.
- **[@Vaso73](https://github.com/Vaso73)** — the Create LXC wizards in the console and the Monitor, LXC removal, the compact list of VMs and LXC, and the Slovak reviews.
- **[@f3rs3n](https://github.com/f3rs3n)** — the protection of the journal in Log2RAM, every retention rule in local host backups, and the Italian translation.
- **[@MaEscalanteHe](https://github.com/MaEscalanteHe)** — the documentation brought in line with the interface, the new documentation pages and the upgrade of the website.
- **[@domotick](https://github.com/domotick)** — ProxMenux Monitor on ARM64, the Raspberry Pi and PXVIRT, disk sizes in any host language, and the French translation.
- **[@Umnov91](https://github.com/Umnov91)** — the Russian translation of the Monitor, the menus and the documentation.
- **[@dodog](https://github.com/dodog)** — the Slovak translation and the ARM reports that started its support.
- **[@devil1210](https://github.com/devil1210)** — Telegram rich cards, BookOrbit and Byparr.
- **[@danibauti94](https://github.com/danibauti94)** — TP-Link Omada Controller, Nutify and Dell iDRAC Fan Controller.
- **[@phyrexia](https://github.com/phyrexia)** — the console dashboard on the node's own screen.
- **[@gskbyte](https://github.com/gskbyte)** — the reading intervals of the Health Monitor.
- **Rajan Nagarajan, Liam Giannini and hackchang** — the responsible reports of security issues fixed in this release.
- **[@matferna](https://github.com/matferna)**, **[@itasli](https://github.com/itasli)**, **[@ajmasia](https://github.com/ajmasia)** and **[@jarvislamejor](https://github.com/jarvislamejor)** — the measurements and diagnoses behind the lighter Monitor and the OCI fixes for Proxmox VE 9.2.33.
- **Everyone who reported a problem or suggested an application**, named next to each change.

## 2026-11-02

### New version ProxMenux v1.2.8

![ProxMenux 1.2.8](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_128.png)

ProxMenux 1.2.8 is a short corrective release built on what users reported after 1.2.7. **OCI manager Apps** gains the most: Compose files with several services, updates that keep what you change in Proxmox, a VLAN tag for the access interface and seventeen new applications. **Log2RAM 2.0** keeps the journal and the Proxmox logs on disk, and ProxMenux Monitor adds ZFS pool details, storage controllers and Proxmox updates that carry on after signing out.

A special thank you goes to [@Vaso73](https://github.com/Vaso73), [@f3rs3n](https://github.com/f3rs3n), [@jcastro](https://github.com/jcastro) and [@DrOwl](https://github.com/DrOwl) for their contributions and reviews, and to everyone who reported a problem or suggested an application.

---

## 📦 OCI manager Apps

- **Custom image installs Compose files with several services** ([PR #550](https://github.com/MacRimi/ProxMenux/pull/550), contributed by [@jcastro](https://github.com/jcastro)): one LXC per service on a private network, started in dependency order, like the multi-container applications of the catalog. Image references, environment files, dependencies, shared data and one-shot jobs are kept, and updates, backups, recovery after a restore and removal work on the whole stack.
- **Your own variables stay in an OCI container.** Add or change a variable in the Proxmox options of the container and it is kept: it is saved in the oci-compose of the application and the update carries on with it, manual or scheduled, as with Docker. This works on single applications and on every member of a stack. A variable the image defines and that you removed comes back with its image value.
- **Updates keep the rest of what you change in Proxmox**: the start command, network options, DNS, hostname, features, protection, disk sizes, added host directories and `lxc.*` lines stay on the rebuilt container, also in scheduled updates.
- **The access interface takes a VLAN tag** ([#565](https://github.com/MacRimi/ProxMenux/issues/565), requested by [@xistoso](https://github.com/xistoso)): the advanced installation asks for it next to the address, and Modify changes or removes it on a single application. With a tag, the application is checked from inside its container, so the host needs no access to that VLAN.
- **Ollama and llama.cpp run on Intel and AMD integrated GPUs**: a new Vulkan profile uses the GPU through its render node, and on Radeon iGPUs such as the 680M and 780M the ROCm profile is offered as experimental.
- **Seventeen new applications.** As stacks: Authentik ([PR #563](https://github.com/MacRimi/ProxMenux/pull/563)), TeslaMate ([PR #555](https://github.com/MacRimi/ProxMenux/pull/555)), Umami ([PR #541](https://github.com/MacRimi/ProxMenux/pull/541)) and Scanopy ([suggested](https://github.com/MacRimi/ProxMenux/discussions/440) by [@gabglus](https://github.com/gabglus)), whose daemon scans the network from an unprivileged LXC. As single containers: Zigbee2MQTT ([PR #545](https://github.com/MacRimi/ProxMenux/pull/545)), with the adapter as an optional USB device, Scrypted ([PR #546](https://github.com/MacRimi/ProxMenux/pull/546)), NetAlertX ([PR #547](https://github.com/MacRimi/ProxMenux/pull/547)), and Activepieces, Bytebase, Campfire, Chhoto URL, Ech0, Kopia, Metabase, OpenHabitTracker, Restic REST Server and Watcharr ([PR #538](https://github.com/MacRimi/ProxMenux/pull/538)). All but Scanopy were contributed by [@jcastro](https://github.com/jcastro).
- **New stacks get readable container names** ([PR #555](https://github.com/MacRimi/ProxMenux/pull/555), contributed by [@jcastro](https://github.com/jcastro)), as in `teslamate`, `teslamate-db` and `teslamate-grafana`.
- **The Ollama entry describes what the image provides** ([PR #566](https://github.com/MacRimi/ProxMenux/pull/566), contributed by [@jcastro](https://github.com/jcastro)): its HTTP API on port 11434, with its link and startup check on `/api/version`.
- **An update clears the snapshot an interrupted backup leaves** ([#565](https://github.com/MacRimi/ProxMenux/issues/565), reported by [@kiosvantra](https://github.com/kiosvantra)). A snapshot made by the user stops the update, because a rebuilt container cannot keep it.
- **A container that ignores the shutdown signal is stopped after 60 seconds**, as `docker stop` does, during an update and when an interrupted operation is recovered.
- **Modify and updates accept every application whose image declares a data path**: SearXNG, Tor, Whoogle and BIND9 keep it in a volume of its own, Kanboard keeps its certificates, and Chrony, Jaeger, PlantUML, UrBackup, GoToSocial, AceStream HTTP Proxy and RomM mark the paths that hold no data. When an installation still keeps such a path in the container, the message names it.

## 🖥️ Monitor — Proxmox updates and pending reboots

- **The Proxmox update runs as a job on the server** ([PR #551](https://github.com/MacRimi/ProxMenux/pull/551), contributed by [@Vaso73](https://github.com/Vaso73)): closing the terminal or signing out leaves it running, and signing back in reopens the same update. A finished update opens as a read-only result.
- **A pending reboot is shown when the running kernel is older than the installed one**, also after updates made outside the Monitor. The restart button checks the host, active updates and package locks before rebooting.
- **The ProxMenux version row** stays compact when the installed version is the latest and shows both versions when a newer one is available.

## 💽 Monitor — storage

- **ZFS pools show their layout and health** ([PR #561](https://github.com/MacRimi/ProxMenux/pull/561), contributed by [@DrOwl](https://github.com/DrOwl)): vdevs and their members, the last scrub or resilver, error counts per device, fragmentation and dedup ratio, with OpenZFS 2.3 or later.
- **Each disk shows the storage controller it hangs off** ([PR #562](https://github.com/MacRimi/ProxMenux/pull/562), contributed by [@DrOwl](https://github.com/DrOwl)), in its details and in the Hardware page. Storage can group the physical disks by controller, an option in Settings.
- **VM disk thresholds in Settings** ([#543](https://github.com/MacRimi/ProxMenux/issues/543), suggested by [@byte21516](https://github.com/byte21516)).
- **Every disk is monitored unless it is excluded in Settings**: a mechanical disk with no activity keeps showing its type, model, serial number, temperature and SMART data ([#542](https://github.com/MacRimi/ProxMenux/issues/542), reported by [@ovikiss](https://github.com/ovikiss); [#553](https://github.com/MacRimi/ProxMenux/issues/553), reported by [@peterurbanec](https://github.com/peterurbanec)). A disk in Disk exclusions receives nothing, so it can spin down on its own timer, and a disk that is already parked stays asleep.

## 📝 Log2RAM 2.0

- **The journal and the task logs of Proxmox VE and Proxmox Backup Server stay on disk** ([#540](https://github.com/MacRimi/ProxMenux/issues/540), reported by [@shtefko](https://github.com/shtefko)), so they keep their history. Log2RAM holds the logs that change all the time, such as the pveproxy access log.
- **A guard watches the ramdisk every 10 minutes**: past 85% it rotates the logs, compresses the ones just rotated and writes everything to disk. No log is emptied.
- **Every sync is flushed to disk**, so a finished sync survives a power cut. An installed Log2RAM updates to this design with ProxMenux, and the change takes effect at the next boot.

## 🔔 Notifications

- **Ollama (Local) accepts an optional API key** for servers behind an authenticated proxy or gateway. The key is stored encrypted and shown masked, and the connection test tells an authentication failure apart from a server it cannot reach.

## 🛠️ Fixes

- **Host backup jobs run on their schedule**: the menu checks the schedule when a job is created, and updating ProxMenux repairs saved jobs whose timer systemd did not accept, such as `daily 02:00`.
- **A service reloading or restarting counts as running** ([#567](https://github.com/MacRimi/ProxMenux/issues/567), reported by [@Joshua1264](https://github.com/Joshua1264)): a restart gets a few seconds to finish, and nothing is concluded while a package update runs. A service that has failed or never finishes starting is still reported.
- **The Intel GPU view ends `intel_gpu_top` with each reading** ([#568](https://github.com/MacRimi/ProxMenux/issues/568), reported by [@FromTheCToTheG](https://github.com/FromTheCToTheG)), which also makes the reading half a second faster.
- **VM disk usage counts every filesystem of the guest** ([#559](https://github.com/MacRimi/ProxMenux/issues/559), with the fix proposed by [@TheFoxCraft](https://github.com/TheFoxCraft)), also on guests whose agent reports no device name, such as Alpine.
- **The LVM check keeps the Proxmox filter for zvols and RBD images** on hosts whose only volume groups belong to their VMs ([#552](https://github.com/MacRimi/ProxMenux/issues/552), reported by [@osipovdm-dot](https://github.com/osipovdm-dot)).
- **A volume group with no active volumes counts as healthy**, such as a disk left over from another installation, stopped guests or shared LVM. A storage Proxmox cannot use is still reported by the storage check.
- **The NVIDIA installer stops before touching the driver when Secure Boot is enabled** ([#571](https://github.com/MacRimi/ProxMenux/issues/571), reported by [@Balethorn](https://github.com/Balethorn)), because the kernel would refuse the unsigned module, and any installer failure stays on screen with its reason.
- **Bitwarden recognizes the 2FA field on the Monitor login** ([#570](https://github.com/MacRimi/ProxMenux/issues/570), reported by [@shtefko](https://github.com/shtefko)): the backup code hint keeps its text and place, outside the group of the field.
- **Secure Gateway installs on Proxmox hosts on BTRFS** ([#564](https://github.com/MacRimi/ProxMenux/issues/564), reported by [@78v5](https://github.com/78v5)): the Alpine template goes to an active storage that holds container templates.
- **A disk I/O error from the kernel is recorded on its disk**, with its serial number, also when the error names a partition.
- **Every view of a disk shows the same type**: the Storage page, the disk details, the SMART report and the Audit & Report inventory take it from one source. A hard disk smartctl cannot read keeps its type, model and serial number, and a hard disk that reports no speed shows as HDD.
- **The Monitor installs as an app (PWA) from the browser**: it serves its own web app manifest and service worker, with the 192 and 512 px icons Chrome requires.
- **The Y-axis titles stay inside the overview charts** ([PR #539](https://github.com/MacRimi/ProxMenux/pull/539), contributed by [@f3rs3n](https://github.com/f3rs3n)).
- **The application version-tracking catalog builds from the current Helper-Scripts repositories**.
- **The system update confirmation opens with Yes selected**, in post-install and in the Proxmox VE 8 and VE 9 update scripts, and the package list stays aligned.

## 🙏 Acknowledgments

- **[@jcastro](https://github.com/jcastro)** — the import of multi-service Compose files, tested on real stacks, sixteen of the new applications and the guide for proposing applications to the OCI catalog.
- **[@Vaso73](https://github.com/Vaso73)** — the server-side Proxmox update job and the pending reboot detection, tested through a real upgrade and reboot, and the Slovak translation.
- **[@DrOwl](https://github.com/DrOwl)** — the storage controller mapping and the ZFS pool details.
- **[@f3rs3n](https://github.com/f3rs3n)** — the overview charts and the Italian translation.
- **Carlos Cáceres** — the report and configuration example that prompted the API key for local Ollama.
- **Everyone who reported a problem or suggested an application**, named next to each change.

## 2026-10-26

### New version ProxMenux v1.2.7

![ProxMenux 1.2.7](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_127.png)

ProxMenux 1.2.7 brings two new tools. **Audit & Report**, a new page under Admin in ProxMenux Monitor, documents a Proxmox node, assesses it against forty-three checks and prints the result as a report you can hand to somebody else, next to a journal of everything ProxMenux itself has changed on the host. **OCI manager Apps**, a new entry in the main menu, installs applications straight from their official container images as native Proxmox LXC containers, with no Docker engine anywhere: a catalog of 514 applications, multi-container applications such as Immich, Nextcloud and Paperless, hardware acceleration profiles, updates that keep the data, and recovery after a restore or on another host, all of it also managed from the Monitor.

Around them: a **search in the main menu** across ProxMenux options, OCI applications and Helper-Scripts, **ProxMenux on Proxmox Backup Server**, the **backup jobs of VMs and CTs** managed from ProxMenux, read-only API tokens that can only read, notifications written in the reader's language, Docker applications registered with their own identity, a disk history that follows each disk by its serial number, and a long list of improvements across backups, notifications, the Monitor, the installer and the translations, in eight languages.

This version gathers everything the 1.2.6.1 and 1.2.6.2 betas brought. A special thank you goes to [@Vaso73](https://github.com/Vaso73), [@f3rs3n](https://github.com/f3rs3n) and [@jcastro](https://github.com/jcastro). Between them they contributed more than a hundred pull requests during this cycle: real installations compared against their Docker originals, ProxMenux on Proxmox Backup Server, private registries and faster operations in OCI manager, corrections across the Monitor, backups and notifications, a review of hundreds of messages so that each one says exactly what happened, the documentation reviewed in every language, and the Slovak and Italian of everything new. Their testing and debugging are a large part of why this version is available.

---

## 🔎 Audit & Report — a new page under Admin

The page holds three views, and every one of them only reads: an assessment never modifies the host.

**Assessment** evaluates the node and lists what it finds. **Changes** shows what ProxMenux has done to it. **Policy** is where you declare what the host is supposed to be, which is what turns a description into a judgement.

### The assessment

- **Forty-three Proxmox-specific checks** across backup, system, guests, security, storage, network and hardware. Among them: which guests no enabled backup job covers and how old the copies the destinations actually hold are; whether Proxmox Backup Server verified the newest copy of each guest; how the recorded backup runs ended; space *and inodes* on the filesystems the node itself needs; ZFS pool integrity and device error counters; software RAID and multipath redundancy; Ceph's own verdict; cluster quorum and the corosync links carrying it; high availability where quorum cannot answer; the EFI partitions that would start the kernel; essential services and units systemd gave up on; certificate validity; how SSH admits root; the update chain; and whether the channels that would notify you are themselves working.
- **Every finding carries the evidence it rests on** — the command output or configuration fragment — together with what the check examines and where the reading came from. Evidence is presented as tables and labelled values, with field names humanised and figures formatted by what they are: bytes as a size, hours as a duration, an instant as a date in your own locale.
- **Six results, each with a definition it has to earn.** *Critical* is an interruption or an urgent threat to availability, integrity or recoverability, with evidence. *Warning* is a verified degradation, an absent protection that was expected, or a declared policy that is not met. *Observation* is configuration, a limit or planning information. *Conformant* means the criterion was verified and met. *Unverified* means there was not enough information to conclude. *Not applicable* means there was nothing to evaluate.
- **A check that could not be evaluated says what it could not read** — the destination that refused the connection, the command that failed — beside the result rather than two collapsed panels below it. Missing evidence is never counted as a favourable result.
- **Gravity belongs to the situation, not to the check.** A storage at 90% capacity and an unreachable storage come from the same check and no longer share a severity; a finding takes the gravest of the objects it reports on.
- **Accepted risks** are recorded against a finding with a mandatory reason and an optional review period. The technical classification stands and the decision sits beside it, so a report still shows that a critical finding was accepted and by whom. When the period ends, the finding returns to the active set.
- **An accepted risk can carry a review date without an expiry** ([#343](https://github.com/MacRimi/ProxMenux/discussions/343), with [@Vaso73](https://github.com/Vaso73)): the decision stays in force and comes back to be looked at.
- **The assessment describes its own effects accurately** ([PR #352](https://github.com/MacRimi/ProxMenux/pull/352), contributed by [@f3rs3n](https://github.com/f3rs3n)), and the Lynis removal says what happened ([PR #404](https://github.com/MacRimi/ProxMenux/pull/404)).
- **Lynis is read, not reimplemented.** Its warnings keep their test identifiers and are collapsed to one row per distinct warning with the number of times it was raised. Where Lynis is installed but has no usable report, the assessment offers to run one before it starts, so the choice of paying that minute is yours.
- Findings store the identity of their message and its values rather than a rendered sentence, so a report reads in the language of whoever opens it.

### Changes — what ProxMenux did to this host

The complaint that lands hardest against a tool like this one is not that it changes things: it is that afterwards nobody can say what it changed. Reading the script does not answer it either — a function of four hundred lines may alter two values, and the reader has no way to know which two.

- **Three blocks answer the three questions an administrator actually asks**: what the post-install left configured, which ProxMenux scripts wrote to the host and what each one changed, and which packages and utilities are now installed. Every entry names the script it came from, so a change traces back to the menu that made it.
- **Only the change is shown.** `optimize_logrotate` reads as `rotate 7` → `rotate 14`, not as forty lines of shell. What was replaced is kept in a content store keyed by digest, so it survives somebody tidying `/etc`.
- **What was changed is separated from what was run.** A function that rewrites a file authored that change; an upgrade launched from a menu did not — apt decided what changed. Both are recorded, in different classes, and the interface says so.
- **How well the previous state is known travels with each entry**: captured as it happened, captured on re-application to an already-modified host, or never captured because it predates the journal. Each entry also declares how exactly it could be undone — exact, partial, or not at all.
- **Installations record the difference they made**, not the name that was asked for: the packages that were absent and are now present, dependencies included.
- **The journal shows the host as it stands now**, not a log of every time a script ran. Re-running the post-install, moving between the stable and beta channels or reinstalling a utility updates the existing entry in place, origin state on one side and current state on the other.
- **Recording never costs an operation.** One small JSON file written whole into a spool the Monitor consolidates: no database, no Python, no network on the writing side. If the journal cannot be written at all, the change still happens.
- **The customizable post-install is listed under its own option.** Figurine, Fastfetch and the other options applied from that menu appear in the post-install section by their name, next to the ones of the automatic post-install.
- The journal has its own section in the printable report, which is where it defends a host.

### Policy — declaring what is expected

- **An assessment can see what a host does, not what it is for.** Whether a guest needs a backup, whether a service must come back by itself, whether a storage is essential — none of that is discoverable, and guessing at it turns ordinary configurations into alarms. A host with nothing declared produces a complete report that describes rather than judges.
- **Declaring is picking from what is there.** Guests and storages are listed from this node's own inventory rather than typed in by identifier. Per guest: whether a backup is required, whether it is expected to start with the host, and a recovery objective in hours where the workload has one. Per storage: essential, optional, or nothing stated. Plus every threshold the checks measure against, each showing the shipped value as its placeholder — leaving a field empty keeps that value.
- **Inheritance is explicit.** *Inherit* shows the site default and removes the per-resource override; *Not stated* is stored as such, so it cannot silently reactivate an inherited requirement.
- **An exempt guest stays visible**, carrying the decision that removed it from the count: *excluded by policy*, which is a different thing from an accepted risk. The report also states which policy it applied, so two reports of the same host — one measured against stated expectations, one against none — no longer read identically.

### What changed since last time

- **An assessment now has a before.** Any run can be marked as the reference, and every later one is read against it.
- **Fixed is not the same as accepted.** A finding that stopped being reported because the host changed and one that stopped because somebody accepted the risk both leave the list, and only the first is progress. They are counted separately.
- **The comparison says which way a finding moved** ([#343](https://github.com/MacRimi/ProxMenux/discussions/343), with [@Vaso73](https://github.com/Vaso73)): worse, better or held, in the view and in the printed report.
- **A check that disappears is reported as no longer assessed**, not as resolved: nothing verified that it stopped failing, only that it stopped being asked.

### Reports

- **A report answers one question**, so the profile selects both the checks that run and the sections the document carries: *Full audit*, *Inventory*, *Security review*, *Backup assurance*, *Capacity and wear* and *Quick diagnosis*. Each focused report opens with its own posture header. Sections a profile did not ask for are absent rather than empty, so an omission is never read as a result.
- **The document describes the node before judging it.** Identity, cluster, architecture, disks, network, storage, guests, passthrough and managed software come first; the findings follow, because a finding about a bridge means little to a reader who has not been shown the bridge.
- **Diagrams carry the relations, not the lists**: processor and memory in their slots and what hangs off each controller; the path from the wire to each guest through adapter, bond, bridge; where guest disks live and which destination backs them up; cluster membership over the corosync links that join it. Every diagram is inline SVG, so it prints as vector and the document stays self-contained.
- **Quick diagnosis carries only what is asking to be decided** — the critical and warning findings with the evidence needed to act on them, and the readings that could not be taken. Every check still runs: a short report that skipped checks would be quick and untrustworthy.
- **The inventory profile runs no checks at all**, so a node that has never been assessed can still produce its structural document: memory module by module with slot, type, speed and part number; physical disks with model, serial, bus and SMART state; adapters with link speed, driver and PCI address; PCI passthrough with its IOMMU group; and network latency per target.
- **The disks section carries the observation log** — what happened over time, including events a disk recovered from, with type, severity, count and the first and last time each was seen.
- SMART, Lynis, latency and audit reports now share one shell: the same header, numbered sections, cards and callouts, and an icon-only action bar that disappears when the page is printed.
- **Audit findings and printable reports fit narrow screens** ([PR #399](https://github.com/MacRimi/ProxMenux/pull/399), contributed by [@f3rs3n](https://github.com/f3rs3n)).
- **The whole page works on a phone.** Dense tables stack into blocks where the heading travels with the value instead of scrolling sideways, controls take a row each below the small breakpoint, and the report opens as a real navigation so an installed web app keeps its own back and close controls.

---

## 📦 OCI manager Apps (Technology Preview) — official container images as native Proxmox LXC

ProxMenux does not build its own containers for these applications: it reads the published recipe of each one and turns it into a native Proxmox OCI LXC. OCI manager Apps carries the Technology Preview label that Proxmox VE gives to application containers from OCI images, until Proxmox VE marks them as stable.

### The catalog

- **514 applications** from LinuxServer.io, other public image repositories and recipes written for ProxMenux, in the same layout as the Helper-Scripts: a search, the full list, 29 categories and the installed applications. Every application carries its icon and the architectures its image supports.
- **A ✓ marks what was tested for real.** 43 applications read *Verified*: 41 tested in the ProxMenux lab, and PocketBase and Glances tested by the community, by [@Vaso73](https://github.com/Vaso73). An issue form records a new test, and the tester is credited in `oci/VALIDATION.md`.
- **Files & Sharing is a category of its own**, with the sixteen applications that serve or synchronise files. Among them is **ShareCoveX**, a file server with a web panel that publishes directories over SMB, NFS or both, with Samba users and Time Machine destinations.
- **An image that is not in the catalog can be installed too**, from its Compose file, a `docker run` command or its reference, with the result shown for review before any LXC is created.
- **An oci-compose written by hand can be installed.** *Install an image that is not in the catalog* takes the JSON file an application is installed from: pasted in the terminal, read from the host or downloaded from an address. The file states the image, its ports, variables and volumes, and what the installation asks; ProxMenux completes the rest, checks it and names each error by its field. `oci/README.md` describes the format block by block, with two examples in `oci/examples/`.

### Installing an application

- **The menus of OCI manager Apps number their options**, as the rest of ProxMenux does, so each description has the whole width; a storage, a bridge or a device keeps its name.
- **OCI manager Apps opens on Proxmox VE 9.1 or later**, the first release that runs OCI images as LXC containers. On an older host it says so, with the installed version, before installing anything.
- **The page of an application shows what it will create before anything is installed**: its image, the address it will answer on, where its persistent data goes, the acceleration profiles it offers and, for a multi-container application, every container of the set.
- **Two ways to install.** The default one asks what every installation decides (storage, where its data goes, DHCP or a static address, how it starts) and takes the rest from the recipe. The advanced one opens every decision in order: VMID and resources, each data path with its location, storage and size, extra paths and devices, the network, the application settings, the GPU and how it starts.
- **Every question says what it asks for**, with an example or a proposed value. An application that needs a database or a Redis server that is already running, such as BookStack, NetBox or Manyfold, says so first, with the address of its image documentation.
- **An application is not asked for its own address.** BookStack, Healthchecks, Speedtest Tracker and NetBox are given the address of the container: the fixed one, or the one DHCP gives, obtained before the application starts for the first time.
- **The data folders belong to the application.** Downloads, series, music, books and backups are created for the user the application runs as, as a container volume or as a host directory, and a new volume starts with what the image holds at that path.
- **FileBrowser Quantum opens the folder it is given.** It starts with the configuration of its recipe, written for version 2 of the application, which serves the folder chosen in the installation. The starting file a recipe writes takes the place of the copy the image ships in a new volume, and never of a file that was already there.
- **Images from private registries install and update** ([PR #460](https://github.com/MacRimi/ProxMenux/pull/460), contributed by [@jcastro](https://github.com/jcastro), and requested by several users). *Registry accounts* saves an account once the registry accepts it, and a registry that refuses an image offers to sign in on the spot. The accounts are kept in `/etc/pve/priv` for every node of the cluster, and updates, the watchdog and the Monitor use them.
- **USB and serial devices are chosen from a list**, by name and type, and every application accepts extra paths and devices in the advanced installation.
- **Applications start with the memory they need**: 1024 MB unless the recipe asks for more or sets a limit.
- **The summary ends with what is needed to use the application**: its address, and the user and password to sign in with. A service with no web interface, such as MariaDB, PostgreSQL or an SSH server, is given by its address and port.
- **A mistyped value asks the same question again**, a static address already in use on the network is not accepted, and creating the container shows its progress while a large image is unpacked.
- **Images built from scratch with a numeric user install**, such as ddns-updater: the container is created from a copy of the image that adds the `/etc/passwd` and `/etc/group` Proxmox VE needs, and the application runs with the user and group the image declares. The downloaded image is kept as it was.
- **The downloaded image can be deleted when the installation ends**, and images no installation uses are removed on their own.

### Applications made of several containers

- **One LXC per service**, wired through a private bridge of their own and started in order. Immich, Nextcloud, Paperless and Tandoor have their own recipes, ten more come from their published Compose file, and the Arr suite installs each application as an independent LXC connected to the others.
- **Immich asks what runs its video and its recognition**: the CPU or each GPU of the host, together or split between two GPUs, with VA-API or NVENC for video and OpenVINO, ROCm or CUDA for recognition.
- **The address offered is the one a browser can reach**: the LAN address of the container, in the summary and in its Proxmox notes.

### Hardware acceleration

- **The acceleration menu offers only what the host can run**: NVIDIA with the driver and the Container Toolkit, Intel or AMD where that GPU is present. The render node proposed is the one of that GPU.
- **AI applications take the image built for the chosen GPU.** Ollama gains an AMD (ROCm) profile, llama.cpp offers CPU, CUDA, ROCm and SYCL, and Faster Whisper and Piper offer NVIDIA.
- **Frigate detects objects on an AMD GPU, an Intel NPU or a Coral** (NPU and Coral suggested by [@jcastro](https://github.com/jcastro)), and its CPU detector runs on AMD processors.
- **ROCm is offered according to the generation of the AMD GPU**, as an experimental option on the ones the image does not carry kernels for, and Immich checks the GPU with a real inference before accepting it.

### Storage and shared directories

- **A host directory that already exists can be opened to the application that shares it**, with access rules (ACL) that leave the owner of the files as it is.
- **A shared host directory shows what the host has mounted inside it**: network shares, disks and ZFS datasets, also the ones mounted while the container runs.
- **A shared host directory is recognised by its filesystem**, so an application keeps being updated after the host restarts or a disk comes back under another device name (reported by Charly Silva).
- **The installer proposes the place each application expects for a path**: a library, a recording folder or the files Duplicati backs up are proposed on a host directory, and the user can still choose a container disk.

### Updating, modifying and recreating

- **An update replaces the image and keeps the data.** The container is backed up, rebuilt from the new image and asked to answer before the operation is committed; if it does not, everything returns to how it was. Resource changes made from Proxmox are carried over.
- **Every installed application can be updated and modified**, privileged containers, host monitors and the applications of the Arr suite included.
- **Modify** changes the settings of an installed application; on a multi-container one it adds or removes extra paths and devices without rebuilding anything, and changes what runs recognition in Immich.
- **A multi-container application can be rebuilt as it is** ([PR #423](https://github.com/MacRimi/ProxMenux/pull/423), contributed by [@Vaso73](https://github.com/Vaso73)). *Recreate every container with its saved configuration* rebuilds each container from the image it was installed with.
- **Proxmox tags can be changed freely** ([PR #473](https://github.com/MacRimi/ProxMenux/pull/473), contributed by [@jcastro](https://github.com/jcastro)): Update, Modify and Recreate keep the tags a container has, or none if they were removed, also on the containers of a multi-container application.
- **A volume mounted read-only is left as it is** when a container is rebuilt ([PR #494](https://github.com/MacRimi/ProxMenux/pull/494), contributed by [@jcastro](https://github.com/jcastro)), such as `/run/secrets`; its files, owner and permissions are not touched.
- **An application that runs as a user its image does not list gets `/` as its home** ([PR #496](https://github.com/MacRimi/ProxMenux/pull/496), contributed by [@Vaso73](https://github.com/Vaso73)), as Docker does, and the image's user file is read without following links.
- **Services that are not web pages update and recover like the rest**: MariaDB, SSH or a speech server answer on their own protocol, and Update, Modify and Recover take that answer as the service being up.
- **The backup of an operation can be made on another storage** when it does not fit on the system disk, and an operation that has no room says so before anything is stopped.
- **A damaged image download or working backup is written a second time** before anything fails, and a failed update leaves no temporary container behind.
- **A registry that fails for a moment is asked again**, up to three times, before an update gives up, and a failure says why: the registry limited the requests, refused access, does not have the image or could not be reached.
- **Modify is a menu of settings** ([PR #495](https://github.com/MacRimi/ProxMenux/pull/495), contributed by [@jcastro](https://github.com/jcastro)): each row shows the current value, only the chosen setting is edited, and the changes are kept until they are reviewed and applied together, or discarded. Refreshing the catalog options is one more entry of the menu.
- **Manage opens at once** ([PR #493](https://github.com/MacRimi/ProxMenux/pull/493), contributed by [@jcastro](https://github.com/jcastro)): the configuration of each application is read again only when it changed, so a host with 26 applications goes from 15 seconds to a fraction of a second.
- **Modify and Update open without waiting** ([PR #498](https://github.com/MacRimi/ProxMenux/pull/498), contributed by [@jcastro](https://github.com/jcastro)): the space for the backup is checked once the operation is accepted, and Escape goes back at once.
- **Modify changes the running container when it can** ([PR #497](https://github.com/MacRimi/ProxMenux/pull/497), contributed by [@jcastro](https://github.com/jcastro)): CPU and memory apply live, and the network, variables, host paths and devices are changed in place, with a rollback if a step fails. Only what cannot be changed in place rebuilds the container.
- **Variables changed in Proxmox are carried over.** A password changed after the first login, or a variable added from Proxmox, is listed by name, without its value, and saved in oci-compose before Update or Modify continues.
- **The downloaded image is offered for deletion only after a container was rebuilt from it**, not after a change applied to the running container.
- **The list of installed applications comes back after each operation**, an update, a change or a removal, without reading every application again.
- **An application that mounts a system path of the host, such as `/run/dbus` in Home Assistant or `/run/udev` in Roon Server, is updated and modified like any other** ([#531](https://github.com/MacRimi/ProxMenux/issues/531), reported by [@nortuzar](https://github.com/nortuzar)).

### Watchdog, backups and clusters

- **An application can be put under watchdog.** Proxmox has no restart policy; with the watchdog on, an application that stops on its own is started again, with a notification. A stop asked by the user, a backup, a migration or a ProxMenux operation is never undone.
- **A multi-container application starts while one of its containers is being backed up.** Its start waits until vzdump releases that container and then continues, and the watchdog waits as well. Updating ProxMenux brings the new start hook to the applications already installed.
- **The watchdog restarts only the application it watches** ([PR #529](https://github.com/MacRimi/ProxMenux/pull/529), contributed by [@jcastro](https://github.com/jcastro)): before starting a container it checks that it is still the installation it recorded, so a VMID reused by another container, such as the one that holds the disks during an update, is never started by mistake.
- **The record of an application travels with its container.** A copy lives inside it and another in `/etc/pve`, so a vzdump or PBS backup always carries it.
- **A restored application is offered for recovery**, on a new Proxmox installation, on another host or with another ID. The recovery puts back what the host kept for it, such as the private network of a multi-container application, and checks everything before the host is changed.
- **In a cluster, the record follows the container.** A migrated or HA-moved single-container application starts and is registered on the node it arrives at.
- **A container that reboots itself keeps its DHCP address**, as Home Assistant OS does from its settings.

### Removing an application

- **Everything the installation kept on the host goes with it** and the result says whether anything was left undone ([PR #402](https://github.com/MacRimi/ProxMenux/pull/402), contributed by [@f3rs3n](https://github.com/f3rs3n)). Host directories are kept, and an application of the Arr suite is removed on its own.

### Tested against their Docker originals (contributed by [@Vaso73](https://github.com/Vaso73))

Real installations compared side by side with the same images under Docker, and what they brought:

- **An image's initial data reaches its new volume** ([PR #394](https://github.com/MacRimi/ProxMenux/pull/394)), as PocketBase needs.
- **A host monitor is reached through the firewall, on request** ([PR #393](https://github.com/MacRimi/ProxMenux/pull/393), [PR #395](https://github.com/MacRimi/ProxMenux/pull/395)): Glances gets a narrow rule, confirmed separately and removed with the application.
- **Stack members keep their data on a prepared volume** ([PR #410](https://github.com/MacRimi/ProxMenux/pull/410)), including the data path of current PostgreSQL images.
- **Stremio, Uptime Kuma and images that need a home directory start as they do under Docker** ([PR #411](https://github.com/MacRimi/ProxMenux/pull/411), [PR #412](https://github.com/MacRimi/ProxMenux/pull/412), [PR #413](https://github.com/MacRimi/ProxMenux/pull/413)).

---

## 📱 OCI applications in ProxMenux Monitor

- **The App tab registers what ProxMenux installed.** The application of an OCI container is registered by itself with its name, logo, address and version tracking, read from the installation record, also while the container is stopped. Every service an application serves gets its own link, and a service with no web interface shows its address and port as text.
- **An application installed from the menu shows in the Monitor on its own.** The Apps page and the list of containers register it within seconds of the end of its installation, without opening its container.
- **Updates are tracked by the image.** The card shows the version of the application and the image it runs, with its build date and digest; a new image under the same tag is an update.
- **The Updates tab updates and modifies the container.** **Update** and **Modify** open the Monitor terminal on the same flow as the OCI menu. The backup taken before updating can be kept, image updates can be scheduled, a multi-container application is updated from its main container, and a restored application shows a **Recover** button.
- **A new Logs tab shows what the application writes to its console**, kept on the host from the first start: the last lines since the last start, followed live, with a filter and a download.
- **The Proxmox console of an OCI container opens a shell**, the equivalent of `docker exec`, whenever the image ships one.
- **The Watchdog switch** sits in the container modal, under Start at boot.
- **An OCI operation sends one notification with its result**, instead of one per step. Modify and the rebuild of a multi-container application have notifications of their own.
- **The update icon of the Apps page opens the Updates tab** of that container.

---

## 🔎 Search in the main menu

- **The main menu opens with Search options and applications.** A name or part of it finds an option of ProxMenux, an application of the OCI catalog or a Helper-Script, in that order, by name first and then by category.
- **Every result opens what its name says**: a script at its first screen, an application at its page, an option of the post-install or a system utility in its list with it already marked. Nothing is run by the search itself.
- **The Helper-Scripts catalog is kept on the host** and refreshed once a day, so the search also answers without a connection.

---

## 🧩 Helper-Scripts addons run where they belong

- **An addon is run where its catalog says**: on the Proxmox host, inside an LXC picked from a list, or wherever is chosen when it can be both. A stopped LXC is started on confirmation, and OCI containers are left out.
- **Descriptions and notes are shown as plain text**, and a script is downloaded whole before anything runs.

---

## 🗄 ProxMenux on Proxmox Backup Server ([PR #467](https://github.com/MacRimi/ProxMenux/pull/467), contributed by [@jcastro](https://github.com/jcastro))

- **ProxMenux installs on a Proxmox Backup Server** with the same command as on PVE, and opens a menu of its own: version and packages, datastores, recent tasks, system utilities and a package update that shows its plan before applying it.
- **The post-install menu works on PBS**: Automated, Customizable, updates and uninstall, with the options that apply to a backup server. Without a subscription it offers the no-subscription repository before upgrading, and Community Scripts lists the Helper-Scripts PBS post-install and microcode.
- **The Monitor of a PBS has the design of the PVE one**: the same header, health and administration, CPU, memory and network charts from the history PBS keeps, a Datastores tab with the use of each datastore and the disks and pools of the server, and a Tasks tab with recent tasks and maintenance schedules. What only applies to PVE is left out, settings included.
- **The maintenance jobs of a PBS show the state of their last run** in its own Monitor too, read from the PBS API like a remote PBS.
- **Log2RAM compresses rotated logs at once**: the most recent rotated log no longer stays uncompressed in `/var/log`, which on a busy PBS filled a 128M Log2RAM and stopped its tasks from being recorded. Hosts that already have Log2RAM or the logrotate optimization are offered the update in *Settings → ProxMenux Optimizations*.
- **A remote PBS can be watched from PVE** in *Backup → Proxmox Backup Server*. Signing in with a PBS user and password creates a read-only API token for the Monitor and keeps only that token, or an existing token can be entered. The certificate fingerprint is checked before any credential is sent. The PBS servers configured as storage are offered with their address and fingerprint filled in, and a PBS installed on the same host is read directly, without a token.

---

## 💾 VM and CT backup jobs managed from ProxMenux ([PR #421](https://github.com/MacRimi/ProxMenux/pull/421), contributed by [@MattiaC46](https://github.com/MattiaC46))

- **The Backup tab of the Monitor has two views, Host and VMs and LXCs.** The second one, and the Host Backup & Restore menu, list the scheduled jobs of Proxmox, the same ones as Datacenter → Backup, and create, edit, enable, disable, delete and run them through the Proxmox API.
- **Run now starts a Proxmox task on each node that has a guest of the job.** Changing a job needs an administrator session; a read-only API token can only list them.

---

## 💾 Backups and restore

- **VM and CT backups can be selected and deleted from the Monitor** ([PR #461](https://github.com/MacRimi/ProxMenux/pull/461), contributed by [@jcastro](https://github.com/jcastro)): up to 20 at a time, after a confirmation, through Proxmox itself. A protected backup cannot be selected, and a batch that includes one is refused whole.
- **The retention of each backup storage is edited from the Monitor** ([PR #462](https://github.com/MacRimi/ProxMenux/pull/462), contributed by [@jcastro](https://github.com/jcastro)): keep all, a number of backups per period, or the Proxmox default. Saving changes the policy in Proxmox and deletes no backup.
- **Backup notifications say how the job ended** ([PR #406](https://github.com/MacRimi/ProxMenux/pull/406), contributed by [@f3rs3n](https://github.com/f3rs3n)): clean, with warnings, failed or unconfirmed, naming the guest that failed, with long diagnostics kept readable. The recovery summary counts each guest once ([PR #356](https://github.com/MacRimi/ProxMenux/pull/356)).
- **A backup started from the Monitor runs in its own systemd unit** and continues whatever happens to the Monitor.
- **A host backup works on a host with SELinux** ([#398](https://github.com/MacRimi/ProxMenux/issues/398), reported by [@sbaghdadi](https://github.com/sbaghdadi)) and keeps all of ProxMenux's host state under `/var/lib/proxmenux`.
- **Every run of a host backup is notified** ([#425](https://github.com/MacRimi/ProxMenux/discussions/425), reported by @sahartford): each run is sent when it ends, like a VM or CT backup, also on a channel with the daily digest enabled and with HTTPS enabled in the Monitor.
- **A remote Borg repository authenticates with the key saved on its destination** ([#357](https://github.com/MacRimi/ProxMenux/issues/357), reported by [@bartclone](https://github.com/bartclone)), offering only that key, and keeps its remote path as it was written.
- **The host backup list shows this node's backups on a cluster** ([#445](https://github.com/MacRimi/ProxMenux/issues/445), requested by [@Joshua1264](https://github.com/Joshua1264)): a This node / All nodes choice, with a count that follows it, sets apart the backups of other nodes kept on a shared PBS or Borg repository.
- **A local host backup made by a job that no longer exists is marked as Former job** ([#446](https://github.com/MacRimi/ProxMenux/issues/446), requested by [@Joshua1264](https://github.com/Joshua1264)), read from the job and node recorded with the backup. It is kept until it is deleted, and deleting it also removes its metadata file and log.
- **A host restore is scheduled only once it is complete** ([PR #341](https://github.com/MacRimi/ProxMenux/pull/341), contributed by [@f3rs3n](https://github.com/f3rs3n)): each restore is prepared in its own directory and becomes the pending one only when every step succeeded.

### 🔐 Node web certificate restore ([#333](https://github.com/MacRimi/ProxMenux/issues/333), reported by [@tropicaljoe](https://github.com/tropicaljoe))

- Host backups already preserved the node-local certificate pair; the post-boot restore now maps it from the source node to the current one instead of leaving Proxmox on its generated certificate.
- Before installing, ProxMenux validates the certificate, rejects encrypted or invalid private keys and confirms both public keys match; an incomplete pair leaves the current certificate untouched and adds a warning to the restore result. Installation goes through `pvenode cert set`, followed by fingerprint and service verification, with a fallback to the previous certificate if that verification fails.

---

## 🟢 NVIDIA installer and GPU passthrough

- **The NVIDIA Container Toolkit is installed with the driver.** It is what lets a container see the host's GPU. It can also be put back on its own, and it is recorded in the Changes view of Audit & Report.
- **The version picker offers the drivers that support the GPU and can build against the running kernel**, and opens in about five seconds.
- **A version is proved to build before the working driver is removed.** One that does not build returns to the list with the current driver untouched, and the answer is remembered for that kernel.
- **The result reports what the driver does**: a driver that installs but does not drive the GPU is recorded as failed, with the kernel's own reason.
- **Adding an NVIDIA GPU to a VM writes its VFIO rule again when it is missing** (reported by kn): a host whose rule was removed by hand gets it back, and is asked to reboot, instead of being taken as already configured.
- **Changing the mode of a GPU leaves its neighbours alone** ([#435](https://github.com/MacRimi/ProxMenux/issues/435), reported by [@LucasR3C3](https://github.com/LucasR3C3)). A GPU is its own function, the audio at its slot and the devices of its IOMMU group. On an AMD APU, a USB controller that shares the slot of the integrated graphics stays in the VM it was passed to when the GPU goes back to LXC mode or moves to another VM.
- **Containers created from an OCI image stay out of the LXC menus that install into a container**: driver propagation, Add GPU to LXC, Coral, disks and shares. Their devices and paths are changed from OCI manager Apps.

---

## 💽 Disks

- **The observations of a disk belong to its serial number.** A replaced disk starts with a clean history, the history follows a disk to another device name, and it is permanent: the same observation seen again adds to its count.
- **Mechanical disks are left to spin down** ([#347](https://github.com/MacRimi/ProxMenux/issues/347), reported by [@spectante](https://github.com/spectante)). A rotational disk nothing is using is not read at all, the storage view says *Idle* or *Excluded* beside *Standby*, and *Settings → Disk exclusions* keeps a disk out of every scheduled read.
- **The LVM checks leave excluded and idle disks alone** ([PR #464](https://github.com/MacRimi/ProxMenux/pull/464), contributed by [@jcastro](https://github.com/jcastro)): while a disk is excluded, idle or asleep, the scan reads only the LVM physical volumes on the other disks, and its own reads do not keep a disk counted as busy.
- **Disk formatting keeps what it promises to keep** ([PR #339](https://github.com/MacRimi/ProxMenux/pull/339), [PR #340](https://github.com/MacRimi/ProxMenux/pull/340), contributed by [@f3rs3n](https://github.com/f3rs3n)): removing signatures leaves the partition table alone, and the system disk is recognised through stacked LVM, RAID or ZFS.
- **The storage summary distinguishes unavailable disk temperatures and qualifies the SMART status** ([PR #365](https://github.com/MacRimi/ProxMenux/pull/365), [PR #372](https://github.com/MacRimi/ProxMenux/pull/372), contributed by [@f3rs3n](https://github.com/f3rs3n)).
- **A notice of smartd about its own configuration, or fstrim on a disk that cannot discard, is not reported as a failure.**
- **Volume mount points on block storage show their usage** in the Mount Points tab.

---

## 🔔 Notifications

- **Notifications in the reader's language** ([PR #348](https://github.com/MacRimi/ProxMenux/pull/348), contributed by [@Vaso73](https://github.com/Vaso73)): titles, bodies, channel labels and daily digests follow the language chosen for notifications, long Telegram messages are split without breaking their formatting, and the wording was reviewed by hand.
- **Temperature and health alerts carry their values** ([PR #408](https://github.com/MacRimi/ProxMenux/pull/408), contributed by [@f3rs3n](https://github.com/f3rs3n)): the reading, the threshold and the category in the reader's language.
- **A cluster event notification says what happened** ([PR #403](https://github.com/MacRimi/ProxMenux/pull/403), contributed by [@f3rs3n](https://github.com/f3rs3n)), with the original message from Proxmox.
- **A cluster node that goes down or comes back is notified by its name** ([PR #444](https://github.com/MacRimi/ProxMenux/pull/444), contributed by [@fklnc94](https://github.com/fklnc94)), read from the membership changes corosync reports on the other nodes.
- **A health problem that comes back is reported again** ([PR #443](https://github.com/MacRimi/ProxMenux/pull/443), contributed by [@f3rs3n](https://github.com/f3rs3n)): a condition that was resolved and returns is a new episode, listed as active and notified once. Dismissals, also the permanent ones, stay as they were set.
- **Apprise explains how to set up Slack and Matrix** ([PR #463](https://github.com/MacRimi/ProxMenux/pull/463), contributed by [@jcastro](https://github.com/jcastro)), with example addresses and their documentation, and a recovery is sent as a success, in green, as on the other channels.
- **The notification settings show the delivery history** ([#425](https://github.com/MacRimi/ProxMenux/discussions/425), reported by @sahartford): the last 20 notifications with the result of each send, the error when one failed, and every run of the daily digest, also on days with nothing to send.
- **Proxmox notifications arrive with HTTPS enabled on the Monitor**, through a local listener that answers only the notification webhook.
- **The Monitor leaves `/etc/pve` alone while Proxmox restarts its cluster service** ([#427](https://github.com/MacRimi/ProxMenux/issues/427), reported by [@shtefko](https://github.com/shtefko)). Notification settings are written only while `/etc/pve` is mounted and only when they change, their copies are kept with ProxMenux, and uninstalling the Monitor removes its target from Proxmox.
- **A log pattern is reported as persistent only while it keeps recurring** ([#386](https://github.com/MacRimi/ProxMenux/issues/386), reported by [@Joshua1264](https://github.com/Joshua1264)).
- **An alert dismissed permanently stays dismissed** (reported by Maragath): for as long as the condition lasts, when it recovers and comes back, and when the suppression settings are saved, until it is re-enabled from Active Suppressions.
- **Excluded storages stay out of the capacity alert** (reported by @christiannieveslauz), and a storage that is filling up says how full it is.
- **A private bridge with nothing connected is not reported as down.**
- **The field icons of a notification show in French too** ([PR #523](https://github.com/MacRimi/ProxMenux/pull/523), contributed by [@f3rs3n](https://github.com/f3rs3n)), where a non-breaking space comes before the colon of each label.
- **A health problem of a VM or CT names the guest**, such as a QMP command that timed out during a backup, in its notification and in the Quiet Hours summary, and a recovery shows its category by name, such as *VMs and containers*, in the reader's language.
- **The AI rewrite works with the current Claude models** ([PR #530](https://github.com/MacRimi/ProxMenux/pull/530), contributed by [@MaEscalanteHe](https://github.com/MaEscalanteHe)): the Anthropic list moves to the 5.x family with Claude Haiku 5.5 recommended, and a model that declines or answers with no text leaves the original notification to be sent.
- **The AI rewrite works with the current OpenAI models** ([PR #532](https://github.com/MacRimi/ProxMenux/pull/532), contributed by [@MaEscalanteHe](https://github.com/MaEscalanteHe)): the list moves to GPT-5.x and GPT-6 with GPT-6 Luna recommended, and each model gets the parameters it accepts. A saved model that leaves the list is replaced by the recommended one, with a notification.
- **The AI model lists were reviewed against each provider**: Gemini adds 3.6, 3.7 and 3.8 Flash, Groq adds GPT-OSS 120B, and the Groq and OpenRouter models no longer served were removed.

### 📦 Grouped application update notifications

- **An automatic check now produces one complete notification instead of one message per application.** Pending updates are grouped by LXC and keep the application name plus the installed and available versions, so a quieter inbox does not cost you the detail.
- A scan with a single pending application keeps the individual notification, and explicit checks you make yourself stay individual. The existing **App update available** setting controls both forms, and per-application exclusions are still respected.

### 🧭 Cluster-owned guest health notifications

- **LXC rootfs and VM filesystem capacity are evaluated only by the node that currently owns the guest**, so several Monitor instances in a cluster no longer record and notify the same condition independently. Guest Agent disk refreshes follow the same boundary.
- A guest that moves between nodes is retired quietly on the previous one. A migration is not reported as a recovery; the new owner is responsible for the current condition.

### ⚙️ Attributable kernel diagnostics

- **A kernel diagnostic is reported by the line that explains it.** Kernel warnings, blocked tasks, lockups, protection faults, oops and memory-safety diagnostics now name the diagnostic type, process and component when present, and carry the journal excerpt around them — instead of a bare `Call Trace:` marker that identifies nothing and could count one incident twice.
- **Kernel warnings and diagnostic traces have their own per-channel switch**, and hidden burst summaries inherit the category of the event they summarise, so silencing one event also silences its `+N more`.

### 📮 Notification delivery

- **Events buffered during Quiet Hours are released when the window closes**, and the release is recorded like any other delivery, so it appears in the history and the counters rather than arriving on the channel with no trace. The buffer is cleared only once the channel confirms delivery, so an overnight window is never discarded for a summary nobody received.
- The 24-hour digest is composed and delivered the same way.
- **Pending ProxMenux optimization updates re-fire on Monitor restart** alongside every other update report, so a host carrying optimizations it never applied surfaces them again after an update or a reboot. Each version is still announced once per service lifetime.

---

## 🔐 Read-only API tokens only read (reported by [@f3rs3n](https://github.com/f3rs3n))

- **Every API action that changes something requires a full-admin token**: controlling guests, starting backups and SMART tests, running scripts, editing the firewall, Fail2Ban or SSL, and managing 2FA and API tokens. A read-only token keeps reading dashboards and metrics, and the session of the interface works as before.
- **Reading health data requires a token once authentication is set up**, and every Health Monitor route that changes something requires a full-admin token. `/api/system-info` stays public for external probes such as Uptime Kuma.
- **Opening a Monitor terminal and disabling authentication require a full-admin token.** Both the terminal-ticket route and the authentication-disable endpoint are guarded by the same admin-scope check the other privileged routes use, and the terminal WebSocket still accepts only a fresh single-use ticket — now issued exclusively to full-admin callers.
- **Reading a stored credential back in cleartext requires a full-admin token too.** The settings page masks every stored secret, and the one route that returns a value — the eye toggle beside a field — is guarded the same way. A read-only token issued to a monitoring integration reaches none of them: the GitHub token, the Telegram bot token, the mail password, the AI provider keys, the Discord webhook. A session login carries full-admin implicitly, so the toggle behaves as before for whoever is using the interface.
- **The API token dialog now asks which scope to mint.** Read-only is the default and is enough for dashboards and metrics; full-admin is there for integrations that drive the Actions API, and the dialog says plainly what each one can reach.
- **The GitHub API card names the token it needs**: that token exists only to raise the anonymous rate limit when checking upstream versions of registered applications, and every call made with it reads public data, so a fine-grained token with read-only access to public repositories and no account permissions is enough.

---

## 🐳 Docker applications — one identity, one update state

- **Applications running inside Docker can be registered in the App tab** with their own name, logo, web links and installed version, while their updates stay linked to the Docker image. They no longer appear twice in Updates: Portainer, Arcane and their equivalents keep their App entry, and the image row carries the versions.
- **Available versions can be read from image metadata** in Docker Hub, GHCR and other compatible registries when the image publishes a usable version label — which describes what the selected tag would install, not necessarily the latest upstream release. Digest-based detection remains available when no label can be read.
- **Installed versions follow the image the container actually uses**, including after recreation or when a pulled image has not been applied yet, and image aliases are matched to the workload's configured reference.
- Image metadata resolves in the background without holding up the inventory, and App and Updates share the result.

Thank you to [@byGarcia](https://github.com/byGarcia) for the implementation, verified detectors and detailed testing in [PR #337](https://github.com/MacRimi/ProxMenux/pull/337) and [PR #338](https://github.com/MacRimi/ProxMenux/pull/338), building on the collaboration in [discussion #206](https://github.com/MacRimi/ProxMenux/discussions/206).

### Docker web links in the App tab

- **The VM and LXC inventory stays available while Docker data warms up.** A Docker inventory can exist before its optional application record is loaded, and that state is now an empty app list rather than an empty guest list.
- **Stopped Docker workloads keep their registrable links.** Discovery reads a container's persistent published-port configuration when the live mapping is empty, so a stopped Compose service such as HandBrake, MakeMKV or MKVToolNix keeps its detected name and host port ready for registration.
- **Docker LXCs retain every useful candidate**: named mappings keep their application, icon and published ports, while listening ports that belong to no mapping — host-network containers, native services in the same LXC — remain available as one-click suggestions, without duplicating a port a named mapping already covers.
- **Adding a detected link stays added.** Link insertion and the delayed catalogue-category response update the editor independently, so the category lookup can no longer restore a snapshot from before the insertion.
- Discovery remains suggestion-only: you choose which published ports actually expose a web interface and save only those.

---

## 🖥 ProxMenux Monitor

- **The node name in the header opens other Monitors**: the nodes of the cluster, the configured PBS servers and nodes added by hand, each with its state. Each Monitor keeps its own sign-in. Arriving from another one offers, in one dialog, to add it and the Monitors it links, so after visiting each node once every Monitor can reach all of them. A Proxmox Backup Server without a Monitor is shown as its web interface, a PBS installed on the node itself opens on the address in use, and the node form follows the edit-mode style of the other forms.
- **The terminal of a container that cannot be entered says why** and closes: an image that has no shell, as PeaNUT's, is pointed to its Logs tab, and a stopped container shows the reason Proxmox gives.
- **The web terminals send Ctrl+D from their Ctrl menu**, which ends a text pasted in the terminal, such as a Compose file or an oci-compose in OCI manager Apps, also from a phone or a tablet. A single Ctrl+D ends the paste, also right after its last line.
- **A VM or LXC edited from Proxmox shows its current settings** the next time its modal opens: start at boot, tags, cores, memory, network and mount points.
- **An LXC changed outside the Monitor shows its current data** ([PR #441](https://github.com/MacRimi/ProxMenux/pull/441), contributed by [@Vaso73](https://github.com/Vaso73)): a new DHCP address, a setting edited in Proxmox while its modal is open, and the operating system of a restored or reinstalled container. The Updates tab marks a result older than 48 hours as outdated, and the card keeps showing the number of pending updates.
- **A guest that is destroyed takes its App tab with it**: its registered applications and scheduled updates are forgotten, also when it was removed while the Monitor was stopped, so a new container that reuses the VMID starts empty. An OCI update, which recreates its own container, keeps them.
- **Updating a stopped LXC keeps its result** ([PR #447](https://github.com/MacRimi/ProxMenux/pull/447), contributed by [@Vaso73](https://github.com/Vaso73)): its packages and applications are read before it is stopped again, so the Updates tab shows what was installed and what is still pending. A run that never got to start the container keeps the previous result.
- **An LXC update keeps running when the browser session ends** ([PR #527](https://github.com/MacRimi/ProxMenux/pull/527), contributed by [@Vaso73](https://github.com/Vaso73)): the update runs as a job of the Monitor, so closing or reloading the page leaves it running, and after signing in again its output is shown from where it was. Ctrl+C still cancels it.
- **Checking and installing LXC packages are separate steps** ([PR #448](https://github.com/MacRimi/ProxMenux/pull/448), contributed by [@Vaso73](https://github.com/Vaso73)): Check system packages refreshes the package indexes of a running container and counts what is pending without installing anything, and installing needs a recent successful check. A stopped container is asked to be started first and keeps its last result with its date.
- **A scheduled update leaves a stopped LXC stopped** ([PR #456](https://github.com/MacRimi/ProxMenux/pull/456), contributed by [@Vaso73](https://github.com/Vaso73)): the run is skipped and the Updates tab says why, while the container is still stopped and afterwards. An update started by hand still starts it.
- **Find applications recognises applications installed by hand in an LXC** ([PR #492](https://github.com/MacRimi/ProxMenux/pull/492), contributed by [@Vaso73](https://github.com/Vaso73)): systemd and OpenRC services, processes and listening ports of programs under `/opt`, `/srv`, `/usr/local` or a home directory are proposed with their evidence and version, and registered after confirming them in the editor.
- **JDownloader opens on HTTPS and Prowlarr shows its first-run address** ([PR #506](https://github.com/MacRimi/ProxMenux/pull/506), contributed by [@Vaso73](https://github.com/Vaso73)), as their images serve them.
- **Snapshot backups of OCI applications work on ZFS** ([PR #514](https://github.com/MacRimi/ProxMenux/pull/514), contributed by [@jcastro](https://github.com/jcastro)): the files an image ships where a data volume is mounted are kept aside in the container, so ZFS can mount each snapshot during a vzdump. They are kept, never deleted, also after an update or a recreation.
- **OCI applications start after a direct Proxmox restore** ([PR #507](https://github.com/MacRimi/ProxMenux/pull/507), contributed by [@Vaso73](https://github.com/Vaso73)): the empty `lost+found` that a restore creates on each data volume is removed before the application starts, also when ProxMenux recovers a running container.
- **The OCI menu shows which applications have an update and updates the ones selected** ([PR #504](https://github.com/MacRimi/ProxMenux/pull/504), contributed by [@jcastro](https://github.com/jcastro)): «Check for updates» asks ProxMenux Monitor, which checks every application at once and keeps the result the App tab shows; each selected update goes through the usual review, backup and recovery, one after another, with the number of each one on screen while its container is checked.
- **The App editor finds the real icon of a local application** ([PR #503](https://github.com/MacRimi/ProxMenux/pull/503), contributed by [@Vaso73](https://github.com/Vaso73)): «Find icon» reads the web port chosen inside the running container, from the container's own network, and keeps a cleaned copy that still shows while the container is stopped. The image is decoded by an unprivileged process.
- **Find applications also lists Docker containers with published ports** ([PR #505](https://github.com/MacRimi/ProxMenux/pull/505), contributed by [@Vaso73](https://github.com/Vaso73)): each one can be registered with its web address and scheme already filled in, and registering never configures updates.
- **Find applications on a stopped LXC says why it cannot search** ([PR #501](https://github.com/MacRimi/ProxMenux/pull/501), contributed by [@Vaso73](https://github.com/Vaso73)): the search needs the container running, and the cards and evidence found before are kept.
- **The power buttons of VMs and LXCs finish when Proxmox does** ([PR #449](https://github.com/MacRimi/ProxMenux/pull/449), contributed by [@Vaso73](https://github.com/Vaso73)): start, shutdown, reboot and stop follow their Proxmox task, also for guests managed by HA, and the guest is released for other actions when it ends.
- **The VM and LXC search finds a container by any of its addresses** ([PR #385](https://github.com/MacRimi/ProxMenux/pull/385), contributed by [@Vaso73](https://github.com/Vaso73)), and the card shows how many more it has.
- **Available updates on the overview follow the host** ([#359](https://github.com/MacRimi/ProxMenux/issues/359), reported by [@ash34](https://github.com/ash34)), whichever way the packages were installed.
- **The Proxmox update log says what was updated** ([#358](https://github.com/MacRimi/ProxMenux/issues/358), reported by [@ash34](https://github.com/ash34)), and the list of packages is shown before the update is accepted.
- **A dismissed remote mount warning stops counting in the health status** ([PR #453](https://github.com/MacRimi/ProxMenux/pull/453), contributed by [@wolly6973](https://github.com/wolly6973)): a stale or read-only NFS/CIFS mount, on the host or inside an LXC, can be dismissed from its row in Health, and the overall status returns to healthy.
- **Docker containers pinned by digest stay in the inventory** ([#206](https://github.com/MacRimi/ProxMenux/discussions/206), reported by [@byGarcia](https://github.com/byGarcia)), marked *Pinned to a digest* and never offered an update.
- **LazyLibrarian and PeaNUT join the LXC application catalog** (with [@pdafoto](https://github.com/pdafoto)); LazyLibrarian is the first entry tracked by commit.
- **The name of the node is read without waiting for the Proxmox API** ([#438](https://github.com/MacRimi/ProxMenux/issues/438), reported by [@sponger544](https://github.com/sponger544)), in the Monitor and in its storage check, so a host where `pvesh` answers slowly is not asked for it on every request.
- **Secure Gateway shows the same update state** on the Security page and in the Updates tab of its container.
- **Typing a number in a script terminal keeps the session open.**
- **The RAM Critical threshold set in Settings applies to the RAM check.**
- **`/api/health` reports the installed ProxMenux version**, and the Prometheus disk metrics are exported in bytes, as their names say.
- **A backup started from a VM or LXC notifies according to the notification settings**, the same as any other backup; its dialog no longer has its own notification menu.
- **Each notification channel keeps its own AI rewrite**, and a detailed email attaches the original message only when the AI rewrote it.

### 🛠 Explicit application updater selection (feedback from [@SystemIdleProcess](https://github.com/MacRimi/ProxMenux/discussions/306))

- **Registering an application no longer enables an updater on your behalf.** Choose and save **Helper-Scripts** or **Custom command** before running an update; version tracking stays independent of that choice.
- Each application owns its choice, including in LXCs with several applications, and a custom command replaces that application's helper rather than running both.
- **Editing shows the command that will actually run** — the detected launcher or your saved custom command. Modifying a helper launcher switches to Custom command so your edits are used by manual, bulk and scheduled runs; leaving it untouched keeps the official method.
- **A failed or empty updater download stops before execution**, so an empty shell command can no longer be reported as a successful update.
- Information dialogs explain both options, link to each application's documentation and source, and include examples to adapt — which never fill in or execute anything by themselves.

### 🔍 VM and LXC list — instant search and updates filter ([PR #334](https://github.com/MacRimi/ProxMenux/pull/334), contributed by [@Vaso73](https://github.com/Vaso73))

- **A search box that matches across name, ID, guest type, tags, PVE note, IP address and registered application names.** Multiple terms narrow together and the match ignores accents, so `nuria` finds `Núria` and `virtualny` finds `virtuálny`.
- **An Updates filter** isolates the LXCs with pending work — OS packages, registered applications and Docker images all count towards its badge — and its state is remembered per device.
- **Searching by guest type works in every Monitor language**: `contenedor`, `conteneur`, `contenitore`, `contêiner`, `kontajner` and `Container` all find the LXCs on the node.

### 🗂 LXC mount points — targets written with a trailing slash ([PR #336](https://github.com/MacRimi/ProxMenux/pull/336), contributed by [@Vaso73](https://github.com/Vaso73))

- **A bind mount configured as `mp=/path/` is recognised as mounted.** Proxmox accepts the trailing slash while the container's mount table reports the path without it; both spellings now resolve to the same mount point. The path stays on screen exactly as written in the container configuration.
- The same match applies to ad-hoc detection, so a configured mount is no longer listed as an unmanaged one created inside the container.

### 🔎 LXC application version detection — runtime-verified detectors ([PR #332](https://github.com/MacRimi/ProxMenux/pull/332), contributed by [@Vaso73](https://github.com/Vaso73))

- **A bundled override set ships inside the Monitor** with detectors proven against real containers, and it takes precedence over the remote catalog. It is deliberately not fetched remotely, so an installed Monitor cannot pull an older entry that would resurrect a stale marker over a detector already verified.
- **Legacy helper markers become a fallback** rather than disappearing, so containers installed with older layouts keep a valid version source while newer installs read the application's own binary, package or file.
- **Traefik** is the first application on-boarded to the new set, and **Changedetection.io** joins the catalog this cycle (suggested by [@SystemIdleProcess](https://github.com/SystemIdleProcess) in [discussion #306](https://github.com/MacRimi/ProxMenux/discussions/306)).
- A successful custom-command update marks the reported version unverified, so the refresh that follows re-reads the live version instead of re-affirming the old one.

### 📦 Readable LXC package updates ([#342](https://github.com/MacRimi/ProxMenux/issues/342), reported by [@ash34](https://github.com/ash34))

- **Package names are no longer sacrificed to long Debian version strings.** Each pending package keeps its complete name on its own line, followed by the installed and available versions in separate, equally sized columns.
- Long names and version identifiers wrap inside the panel instead of truncating or overflowing, and the security marker stays attached to its package.

### 🔐 Password change with two-factor authentication

- **Changing the Monitor password works with and without 2FA enabled.** With two-factor authentication on, the form asks for the current authenticator code or a backup code and sends it with the change. Missing or invalid fields are rejected as validation errors.
- An already-open browser tab can still complete a password change after the Monitor is updated.

### 🐍 Portable Python runtime for HTTPS and WebSockets ([#331](https://github.com/MacRimi/ProxMenux/issues/331), reported by [@f3rs3n](https://github.com/f3rs3n))

- The Monitor AppImage carries isolated gevent runtimes for both CPython 3.11 (Proxmox VE 8) and CPython 3.13 (Proxmox VE 9), and `AppRun` selects the matching tree from the host interpreter before starting Flask — restoring the intended gevent HTTPS/WSS server on every supported Proxmox VE generation.
- Native dependencies are pinned and packaged deterministically, and every build imports the bundled stack with real 3.11 and 3.13 interpreters before publishing.

### 📊 Shared historical metrics on slower hosts (reported by Rafael Fernández Díez)

- CPU, memory and network charts share one in-flight query per time range, with the default 24-hour view warmed in advance and a bounded budget per query.
- A temporary failure keeps the last valid snapshot with its retrieval time and a translated stale-data notice, and charts recover on their own without replacing a newer range with an older response.

### 🔄 Consistent application versions across App and Updates (reported by Nicolas Ortuzar)

- Registered LXC applications use one shared, file-versioned snapshot for the App tab, Updates and the modal cache, so the App tab can no longer show an older available version or check date than the notification you just received.
- Open App cards receive version-state changes through the existing data feed, without new polling, and a background refresh leaves unsaved editor fields untouched.

---

## 📦 Installer, updates and post-install

- **The installer shows its steps, not apt's output**, and a host without a subscription installs without apt errors on screen. Duplicate repository declarations are commented out.
- **Dependency checks keep the configured Proxmox repositories** ([PR #407](https://github.com/MacRimi/ProxMenux/pull/407), contributed by [@f3rs3n](https://github.com/f3rs3n)): the switch to no-subscription is offered, not applied, and it is recorded in Audit & Report.
- **pigz keeps working after a gzip update** ([PR #414](https://github.com/MacRimi/ProxMenux/pull/414), [PR #415](https://github.com/MacRimi/ProxMenux/pull/415), contributed by [@pbr85](https://github.com/pbr85)): gzip is diverted instead of replaced, and its compression level is applied. The journal helpers report a copy that cannot be written ([PR #417](https://github.com/MacRimi/ProxMenux/pull/417), [PR #418](https://github.com/MacRimi/ProxMenux/pull/418)).
- **The Bashrc customization never loses what is already there** ([PR #515](https://github.com/MacRimi/ProxMenux/pull/515), contributed by [@f3rs3n](https://github.com/f3rs3n)): a rerun keeps incomplete or nested blocks as they are, and the new file replaces the old one in a single step, so a failed write leaves it untouched.
- **Each optimization is described by what it does** ([PR #517](https://github.com/MacRimi/ProxMenux/pull/517), contributed by [@f3rs3n](https://github.com/f3rs3n)): Log2RAM, kexec, AMD, the guest agent and the backup limits no longer promise what their functions do not provide.
- **A VM is created only from a complete ISO** ([PR #458](https://github.com/MacRimi/ProxMenux/pull/458), contributed by [@f3rs3n](https://github.com/f3rs3n)): the image and the VirtIO drivers are published only once fully downloaded, a failed download stops before the VM is created, and the Debian 13, Rockstor and OpenMediaVault images point to their current sources.
- **The Synology loaders download and unpack again** ([PR #459](https://github.com/MacRimi/ProxMenux/pull/459), contributed by [@f3rs3n](https://github.com/f3rs3n)): the M-shell selector takes the Alpine image the publisher now provides, and a failed download or extraction stops before the VM is created, keeping the previous image.
- **FygoOS joins the NAS systems of Create VM.** ProxMenux downloads the latest installer published on fygonas.com and prepares the VM with the same wizard as TrueNAS or OpenMediaVault: UEFI without Secure Boot keys, the storage plan and the optional GPU.
- **The Cloud-Init VM installers of Helper-Scripts run again** ([PR #457](https://github.com/MacRimi/ProxMenux/pull/457), contributed by [@f3rs3n](https://github.com/f3rs3n)): Arch Linux, Debian and Ubuntu use the maintained scripts, which ask for the release themselves, and a failed download stops with an error before anything runs.
- **A system update stopped by a repository of another Proxmox version names it**: the message says which Proxmox VE or Ceph repository is for another Debian suite, in which file, and that it is disabled in Node > Updates > Repositories.
- **The PVE 8 → 9 upgrade stops when the plan would remove `proxmox-ve`** ([PR #349](https://github.com/MacRimi/ProxMenux/pull/349), contributed by [@f3rs3n](https://github.com/f3rs3n)), and a failed index refresh is reported as one.
- **Post-install reads the host's memory in any language** ([#353](https://github.com/MacRimi/ProxMenux/issues/353), reported by [@linux-fertxo](https://github.com/linux-fertxo)), and Log2RAM 1.6 sizes itself from it.
- **Log2RAM 1.7 keeps the newest records of the journal** (reported by [@f3rs3n](https://github.com/f3rs3n)). Its sync no longer leaves an old active journal file on disk, so after a reboot journald starts a new sequence and removes its oldest archives first. Hosts with Log2RAM are offered the update; it takes effect from the next reboot.
- **An update of several optimizations shows only its steps**, whichever post-install flow each one comes from.
- **The automated post-install tunes firewall bridges after the udev rules of systemd**, as the customizable one does (contributed by [@Vaso73](https://github.com/Vaso73)). Hosts with the network optimization are offered the update.
- **A ZRAM swap profile in the customizable post-install** ([PR #450](https://github.com/MacRimi/ProxMenux/pull/450), contributed by [@phyrexia](https://github.com/phyrexia)): a compressed swap in RAM, a tenth of its size, used before the swap on disk. It leaves any other ZRAM setup alone, can be reverted from Uninstall Optimizations, and the Memory card of the Monitor shows its use and compression ratio.
- **Figurine 2.1.1 installs the build for the host** ([PR #465](https://github.com/MacRimi/ProxMenux/pull/465), contributed by [@jcastro](https://github.com/jcastro)): amd64, arm64 or ARMv7. Hosts with Figurine are offered the update.
- **Fastfetch keeps its system modules on current releases** ([PR #355](https://github.com/MacRimi/ProxMenux/pull/355), contributed by [@f3rs3n](https://github.com/f3rs3n)).
- **The Proxmox VE 8 to 9 upgrade keeps the guests running while it prepares the host** and stops if the Proxmox VE 8 update fails or is cancelled, before any repository is moved to Trixie. Without a subscription, the enterprise repository that pve-manager 9 adds during the upgrade is left disabled. The unattended option starts the upgrade, and the interactive mode installs grub-efi-amd64 without waiting on a hidden prompt.
- **Uninstalling ProxMenux leaves nothing under its installation directory**, and Show version information counts jq installed from GitHub as installed. The release channel is called «canal de versiones» in Spanish.
- **The help menu adds `qm unlock` and `pct unlock`**, and choosing the CT users option no longer runs the previous command again.
- **Menu texts with a leading or trailing space are translated**, such as the prompts and the back option of the help menu, in every script.
- **The storage commands of the help menu scan an NFS server for its exports** with a valid `pvesm scan nfs` command, and `pveupgrade` is described as the interactive package upgrade it starts.
- **Uninstalling the post-install optimizations removes the open-file limits it set**, in systemd and in the root profile, and the Log2RAM check runs every 10 minutes at low priority in both post-install modes.
- **Adding a GPU to a VM lists the devices that share its IOMMU group** when it includes devices from another slot, which the VM receives together with the GPU, before the summary.
- **The NVIDIA installer keeps the NVENC patch state of the installed driver**, so the version menu recognises a patched driver.
- **The AMD fixes say when a CPU does not need them** ([#519](https://github.com/MacRimi/ProxMenux/issues/519), reported by [@rollingafull](https://github.com/rollingafull)): an AMD processor that is neither EPYC nor Ryzen is recognised as AMD and left unchanged, with a message that says so.

### 🧰 Safe migration of historical Bashrc customizations ([#328](https://github.com/MacRimi/ProxMenux/issues/328), reported by [@f3rs3n](https://github.com/f3rs3n))

- The Bashrc customization migrates the exact unmarked block written by ProxMenux v1.1.3 and earlier — and the historical variant that wrote its markers literally — into one canonical block, instead of appending a second copy of the prompt, history settings and aliases.
- Detection requires the complete ProxMenux signature and leaves incomplete marker ranges untouched, so unrelated customizations are never removed. The selected short or full prompt path survives the migration, and atomic replacement keeps the original permissions and ownership.

### 🛡 Log2RAM updates without interrupting the active journal ([#327](https://github.com/MacRimi/ProxMenux/issues/327), reported by [@f3rs3n](https://github.com/f3rs3n))

- Existing installations use an in-place ProxMenux migration instead of re-running the upstream installer, whose reinstall path removes both backing directories and temporarily leaves journald without its active `/var/log` mount.
- The update preserves the configuration, sync interval, active tmpfs mount and running services, replacing only the files ProxMenux manages. First-time installations defer activation to the reboot the post-install flow already asks for.

### 🌀 Post-install prompts appear on their own line

- Each step closes its progress spinner before the next question or menu is drawn, so a prompt such as the Log2RAM install choice is shown on a clean line instead of over a still-turning indicator.

---

## 🌍 Languages and wording

- **Messages say exactly what happened** (contributed by [@f3rs3n](https://github.com/f3rs3n)). A review of the menus, the backup, storage, Samba, Rclone, scheduler and OCI messages so that each one is a complete sentence that can be translated as a whole and claims only what was verified: [PR #363](https://github.com/MacRimi/ProxMenux/pull/363), [PR #364](https://github.com/MacRimi/ProxMenux/pull/364), [PR #367](https://github.com/MacRimi/ProxMenux/pull/367), [PR #368](https://github.com/MacRimi/ProxMenux/pull/368), [PR #369](https://github.com/MacRimi/ProxMenux/pull/369), [PR #370](https://github.com/MacRimi/ProxMenux/pull/370), [PR #371](https://github.com/MacRimi/ProxMenux/pull/371), [PR #375](https://github.com/MacRimi/ProxMenux/pull/375), [PR #384](https://github.com/MacRimi/ProxMenux/pull/384), [PR #389](https://github.com/MacRimi/ProxMenux/pull/389), [PR #390](https://github.com/MacRimi/ProxMenux/pull/390), [PR #397](https://github.com/MacRimi/ProxMenux/pull/397), [PR #400](https://github.com/MacRimi/ProxMenux/pull/400), [PR #401](https://github.com/MacRimi/ProxMenux/pull/401).
- **Terminal command descriptions in every language** ([PR #351](https://github.com/MacRimi/ProxMenux/pull/351), [PR #354](https://github.com/MacRimi/ProxMenux/pull/354), contributed by [@f3rs3n](https://github.com/f3rs3n); [PR #362](https://github.com/MacRimi/ProxMenux/pull/362), contributed by [@Vaso73](https://github.com/Vaso73)).
- **Italian** ([PR #422](https://github.com/MacRimi/ProxMenux/pull/422), [PR #424](https://github.com/MacRimi/ProxMenux/pull/424), [PR #426](https://github.com/MacRimi/ProxMenux/pull/426), [PR #429](https://github.com/MacRimi/ProxMenux/pull/429), [PR #432](https://github.com/MacRimi/ProxMenux/pull/432), [PR #437](https://github.com/MacRimi/ProxMenux/pull/437), [PR #516](https://github.com/MacRimi/ProxMenux/pull/516), [PR #522](https://github.com/MacRimi/ProxMenux/pull/522), contributed by [@f3rs3n](https://github.com/f3rs3n)) **and Slovak** ([PR #391](https://github.com/MacRimi/ProxMenux/pull/391), [PR #396](https://github.com/MacRimi/ProxMenux/pull/396), [PR #430](https://github.com/MacRimi/ProxMenux/pull/430), [PR #431](https://github.com/MacRimi/ProxMenux/pull/431), [PR #436](https://github.com/MacRimi/ProxMenux/pull/436), contributed by [@Vaso73](https://github.com/Vaso73)) cover everything new in this version, written by people who speak them.
- **Slovak of everything new, in the Monitor and the terminal** ([PR #508](https://github.com/MacRimi/ProxMenux/pull/508), [PR #509](https://github.com/MacRimi/ProxMenux/pull/509), [PR #510](https://github.com/MacRimi/ProxMenux/pull/510), [PR #511](https://github.com/MacRimi/ProxMenux/pull/511), [PR #512](https://github.com/MacRimi/ProxMenux/pull/512), [PR #513](https://github.com/MacRimi/ProxMenux/pull/513), contributed by [@Vaso73](https://github.com/Vaso73)): PBS connections and status, linked nodes, host backup, ZRAM and PBS post-install, OCI manager, the application editor and the optimization source viewer. Their errors are shown in the reader's language, a cancelled OCI update or modify says it was cancelled, and the same texts are complete in the other six languages.
- **German of the Monitor reviewed by a native speaker** ([PR #455](https://github.com/MacRimi/ProxMenux/pull/455), contributed by [@detlefs](https://github.com/detlefs)): mistranslated terms corrected and the wording made consistent across the interface.
- **A translation that exists is never replaced.** The translation builds only write where there is nothing, keep lists as lists and protect the names that are not words: `nouveau`, `initramfs`, `vfio-pci`, Debian release names and the rest.
- **Swedish can be chosen when installing ProxMenux, and every translation keeps commands and names intact** ([PR #475](https://github.com/MacRimi/ProxMenux/pull/475), contributed by [@jcastro](https://github.com/jcastro)): an offline check rejects a translation that changes a command, a path, a variable or a placeholder, in the menus and in the documentation, and the texts that did were corrected in every language.
- **Monitor labels corrected in German, Swedish, Portuguese and French**: the Port field, the 2FA buttons, the name of the backup codes and the European Portuguese words for user name, password and force stop.
- **The Spanish of the Monitor and the menus follows one style**: the reader is addressed as *tú*, buttons and menu options use the infinitive, and the vocabulary is that of Spain (*pulsar*, *introducir*, *añadir*, the key *Intro*). Backup, snapshot, host, pool and slot stay in English, and several mistranslated texts were corrected. The guide for translators describes it.
- **The Spanish of the menus and of the OCI catalog was rewritten by hand**, and the 28 catalog categories are written by hand in every language.
- **The offline test suites cover every shipped locale** ([PR #380](https://github.com/MacRimi/ProxMenux/pull/380), [PR #381](https://github.com/MacRimi/ProxMenux/pull/381), [PR #383](https://github.com/MacRimi/ProxMenux/pull/383), contributed by [@f3rs3n](https://github.com/f3rs3n)).
- **The Monitor is complete in Slovak**, Audit & Report included ([PR #329](https://github.com/MacRimi/ProxMenux/pull/329), [PR #330](https://github.com/MacRimi/ProxMenux/pull/330), [PR #344](https://github.com/MacRimi/ProxMenux/pull/344), [PR #345](https://github.com/MacRimi/ProxMenux/pull/345), contributed by [@Vaso73](https://github.com/Vaso73)). Application categories are translated for display while the catalogue's own values stay untouched for filtering, so search matches whichever of the two you type.
- **The remaining texts of the dashboard and the menus are translated** ([PR #470](https://github.com/MacRimi/ProxMenux/pull/470), contributed by [@jcastro](https://github.com/jcastro)), and adding a new message no longer breaks the translation tests ([PR #469](https://github.com/MacRimi/ProxMenux/pull/469)).
- **`host` and `cluster` read as themselves in every language**, in labels and in prose alike, each language using the term its own catalogue already established.
- **The network interface panel counts packets again**: errors and dropped packets are named for reception and transmission instead of being translated as ordinary sentences.
- **Numbers are formatted in the reader's language**, and the running state reads as a state rather than as the physical act of running, in German, Spanish, French, Italian, Portuguese and Swedish.
- Weekday names in scheduled updates resolve correctly, and VM and LXC power actions follow Proxmox's own Spanish wording: *Apagar* for the graceful action, *Parar* for the forced one.

---

## 📚 Documentation

- **The website documentation was reviewed in all seven translations** ([PR #476](https://github.com/MacRimi/ProxMenux/pull/476), [PR #477](https://github.com/MacRimi/ProxMenux/pull/477), [PR #478](https://github.com/MacRimi/ProxMenux/pull/478), [PR #479](https://github.com/MacRimi/ProxMenux/pull/479), [PR #480](https://github.com/MacRimi/ProxMenux/pull/480), [PR #481](https://github.com/MacRimi/ProxMenux/pull/481), [PR #482](https://github.com/MacRimi/ProxMenux/pull/482), [PR #483](https://github.com/MacRimi/ProxMenux/pull/483), [PR #484](https://github.com/MacRimi/ProxMenux/pull/484), [PR #485](https://github.com/MacRimi/ProxMenux/pull/485), [PR #486](https://github.com/MacRimi/ProxMenux/pull/486), [PR #487](https://github.com/MacRimi/ProxMenux/pull/487), [PR #488](https://github.com/MacRimi/ProxMenux/pull/488), [PR #489](https://github.com/MacRimi/ProxMenux/pull/489), [PR #490](https://github.com/MacRimi/ProxMenux/pull/490), [PR #491](https://github.com/MacRimi/ProxMenux/pull/491), contributed by [@jcastro](https://github.com/jcastro)): installation and reference pages, post-install, VM creation, disks, storage sharing, networking, backup and restore, security, settings, utilities, the Monitor, OCI manager, command references, practical guides and the GPU and Coral guides.
- **OCI manager has its own documentation**: what it installs and how, the catalog, multi-container applications, updates and recovery, the oci-compose format and its use from the Monitor, with diagrams and screenshots.
- **The contributors page thanks the people behind each release**: those developing, reviewing, translating and testing ProxMenux today, and those who helped it take its first steps.

---

## 🙏 Acknowledgments

- **[@Vaso73](https://github.com/Vaso73)** — the side-by-side testing of OCI applications against their Docker originals and the fixes that came from it, the rebuild of multi-container applications from their saved state, notifications in the reader's language, Find applications for services installed by hand and for Docker containers, the VM and LXC search and updates filter, the runtime-verified detectors, the update results of stopped containers and the power controls that follow their Proxmox task, the Audit & Report review dates and comparison, LXC updates that keep running when the session ends, and the complete Slovak of the Monitor and the terminal.
- **[@f3rs3n](https://github.com/f3rs3n)** — the review of hundreds of messages across the menus, backups, storage and OCI manager, backup, health, temperature and cluster notifications, the disk formatting and host restore safeguards, the repository and PVE upgrade checks, the Synology loaders, the Bashrc and Log2RAM migrations, the API token scope report, the portable Python runtime, the test suites, and the complete Italian of this version.
- **[@jcastro](https://github.com/jcastro)** — ProxMenux on Proxmox Backup Server, the private registry accounts of OCI manager Apps, a hundred and sixty-seven curated catalog applications ([PR #520](https://github.com/MacRimi/ProxMenux/pull/520), [PR #521](https://github.com/MacRimi/ProxMenux/pull/521), [PR #524](https://github.com/MacRimi/ProxMenux/pull/524), [PR #525](https://github.com/MacRimi/ProxMenux/pull/525), [PR #526](https://github.com/MacRimi/ProxMenux/pull/526)), the watchdog check of the installation it restarts ([PR #529](https://github.com/MacRimi/ProxMenux/pull/529)), faster Manage, Modify and Update, Modify applied to the running container, update checks from the OCI menu, snapshot backups on ZFS, Proxmox tags kept across operations, Figurine for every architecture, the Slack and Matrix guide for Apprise, the retention of backup storages, the deletion of guest backups, LVM checks that respect disk exclusions, the translation checks, the remaining translations and the review of the documentation in every language.
- **[@byGarcia](https://github.com/byGarcia)** — Docker application registration and image version tracking, with verified detectors and lab testing, and Docker images pinned by digest.
- **[@MattiaC46](https://github.com/MattiaC46)** — the VM and CT backup jobs.
- **[@SystemIdleProcess](https://github.com/SystemIdleProcess)** — the explicit updater selection design and the Changedetection.io detector.
- **[@detlefs](https://github.com/detlefs)** — the review of the German of the Monitor.
- **[@pbr85](https://github.com/pbr85)** — the gzip diversion for pigz and the journal helpers.
- **[@phyrexia](https://github.com/phyrexia)** — the ZRAM swap profile and its metrics in the Monitor.
- **[@MaEscalanteHe](https://github.com/MaEscalanteHe)** — the current Claude models for the AI rewrite.
- **[@fklnc94](https://github.com/fklnc94)** and **[@wolly6973](https://github.com/wolly6973)** — the cluster node notifications and the dismissal of stale remote mounts.
- **[@pdafoto](https://github.com/pdafoto)**, **[@gabglus](https://github.com/gabglus)**, **[@dave100fuegos](https://github.com/dave100fuegos)** and **[@WRCAs](https://github.com/WRCAs)** — the applications suggested for the OCI catalog and their tests, and the LazyLibrarian and PeaNUT detectors.
- **[@shtefko](https://github.com/shtefko)**, **[@Joshua1264](https://github.com/Joshua1264)**, **[@sbaghdadi](https://github.com/sbaghdadi)**, **[@ash34](https://github.com/ash34)**, **[@bartclone](https://github.com/bartclone)**, **[@spectante](https://github.com/spectante)**, **[@linux-fertxo](https://github.com/linux-fertxo)**, **[@sponger544](https://github.com/sponger544)**, **[@LucasR3C3](https://github.com/LucasR3C3)**, **[@tropicaljoe](https://github.com/tropicaljoe)**, **[@rollingafull](https://github.com/rollingafull)**, **@sahartford**, **@christiannieveslauz**, **Maragath**, **Charly Silva**, **Nicolas Ortuzar** and **Rafael Fernández Díez** — the reports behind the `/etc/pve` handling, persistent log errors, host backups with SELinux, the update count and log, remote Borg repositories, disk spin-down, post-install on any locale, the node name on slow hosts, GPU passthrough on AMD APUs, the certificate restore, the AMD fixes, backup notifications over HTTPS, storage exclusions, permanent dismissals, shared host directories, host backups on a cluster, backups of former jobs, the notification history, application version consistency and historical metrics on slower hosts.

Feedback is welcome in [Discussions](https://github.com/MacRimi/ProxMenux/discussions) or as an issue.

---

For the full history of changes, see [Releases](https://github.com/MacRimi/ProxMenux/releases).

---


## 2026-09-02

### New version ProxMenux v1.2.6

A focused release that restores AI Assistant support for OpenAI-compatible endpoints hosted on private IPs, loopback and Docker networks, aligns the Secure Gateway wizard with the host's real architecture, and consolidates several improvements landing on develop: atomic notification delivery, custom SSH ports for Borg remote targets, an optional GitHub API token for app version tracking, and richer replication failure notifications.

---

## 🛠 AI Assistant custom OpenAI endpoint — LAN / Docker / localhost URLs

- Custom OpenAI-compatible endpoints reachable on private IPs, loopback or Docker networks (LiteLLM, LM Studio, LocalAI, vLLM, OmniRoute, self-hosted proxies…) are now accepted by the Notifications API when loading the model catalogue and validating the AI configuration.
- The dropdown surfaces the reason returned by the server (or the underlying network error) directly under the *Load* button, so misconfigurations are visible instead of silent.
- Translated into every Monitor language.

Reported in [#325](https://github.com/MacRimi/ProxMenux/issues/325) by [@jorgeffonte](https://github.com/jorgeffonte).

---

## 🛠 Secure Gateway wizard — LXC template matches host architecture

- Alpine template download filters `pveam available` results by the host's architecture (via `dpkg --print-architecture`, falling back to `uname -m`), so an x86_64 Proxmox host receives the `amd64` template and an arm64 host receives the `arm64` template.
- Local template selection applies the same architecture filter when reusing a previously downloaded Alpine template.
- `pct create` is invoked with an explicit `--arch <host>` so the container metadata matches the host's real architecture.

Reported in [#324](https://github.com/MacRimi/ProxMenux/issues/324) by [@N0X4DD0](https://github.com/N0X4DD0).

---

## 🔔 Atomic notification delivery

- Notification events reserve their deduplication fingerprint atomically before AI processing and channel delivery, so concurrent collectors, completion callbacks or accidental parallel Monitor processes cannot send the same event twice.
- The reservation is shared through SQLite, expires safely if an execution is interrupted and is released when no channel succeeds, preserving retries after temporary transport failures.

---

## 🗄 Borg remote target — custom SSH port

- The *Add Borg destination* dialog in the Monitor and the shell TUI (`menu` → *Host Backup* → *New Borg target*) accept a custom SSH port. The default stays at `22`; any value between 1 and 65535 is embedded in the persisted `ssh://user@host:port/path` URL.
- `BORG_RSH` honours the custom port at backup time, so scheduled jobs and manual runs reach the correct port.
- The auto key install flow (`generate-auto`) targets the custom port too.
- Fully backwards compatible with existing `borg-targets.txt` entries created without an explicit port.
- Capacity probes over SSH also honour the custom port, so the *Available* badge stays accurate on non-standard ports.

Reported in [discussion #236](https://github.com/MacRimi/ProxMenux/discussions/236) by [@songochain](https://github.com/songochain).

---

## 🎯 App version tracking — optional GitHub API token

- **Settings → GitHub API** accepts an optional personal access token for release and tag checks when GitHub's anonymous quota is exhausted.
- The token is encrypted at rest, is never returned to the browser and can be replaced or removed independently of the Notifications service.
- The anonymous GitHub flow remains the default; a token is not required while the shared quota is available.
- The rate-limit error points to the actual setting and is translated in every Monitor language.

Reported in [discussion #306](https://github.com/MacRimi/ProxMenux/discussions/306) by [@SystemIdleProcess](https://github.com/SystemIdleProcess).

---

## 🔁 Replication failure notifications — complete job context

- Native Proxmox replication webhooks resolve the replication job ID, affected VM/LXC ID and guest name before rendering the notification.
- The exact error block supplied by Proxmox is preserved as the reason, including multiline failures, with the complete message retained as a safe fallback when the block is absent.
- Replication notifications are identified by their complete job ID, keeping failures from different replication jobs independent during deduplication.

Reported by Ale R.

---

For the full history of changes, see [Releases](https://github.com/MacRimi/ProxMenux/releases).

---


## 2026-09-01

### New version ProxMenux v1.2.5

This release turns LXC application management into a first-class Monitor feature. The new **Apps** dashboard consolidates the node's web endpoints, while **Easy Updates** lets the user check and apply operating system, application, Docker Engine and Docker image updates independently. ProxMenux v1.2.5 also ships a detection catalog with more than 380 applications, the Monitor in eight languages, customisable navigation order and substantial improvements across host backup, automation, system health, hardware and post-install.

---

## 🚀 Apps — one launcher for the node's services

- New top-level **Apps** tab with every web link registered inside LXCs and the user's own custom links.
- Search, categories, sorting and shortcut back to the related LXC or VM modal.
- Custom links cover services hosted inside virtual machines, external endpoints, reverse proxies or any URL the user relies on.
- Docker applications appear as services of the engine that hosts them, rather than as separate native LXC apps.
- Icons, categories and states adapt to the selected theme and language.

---

## 🔄 Easy Updates for LXC

- The **Updates** tab clearly separates OS packages, each registered application, Docker Engine and each Docker project or image.
- Methods compatible with **Proxmox VE Helper-Scripts**, including old and current containers, are recognised automatically when a valid updater exists.
- Manually installed applications can carry custom version detectors and update commands.
- New **Bulk update**: the user decides which applications, Docker Engine and Docker projects go alongside the mandatory OS update.
- Services belonging to the same Compose project are updated in a single operation to avoid repeated recreations.
- Docker image checks rely on the registry digest, follow the 24-hour cycle and can also be forced through **Check now**.
- Results are kept in cache and refreshed after saving an application, completing an update or any guest start / stop / restart / restore event.

---

## 🎯 Application detection catalog

- New catalog generated from the real LXC scripts of `community-scripts/ProxmoxVE`, pinning a specific commit so every generation is reproducible.
- More than **380 applications** covered through dpkg / apk package, binary, file-with-regex, Python distribution and Docker detectors.
- Alternative detectors and verified paths recognise both modern installs and historical layouts.
- Name, official website, default port, category and logo can be filled automatically and remain editable.
- The **Find applications** button runs a full detection only for the selected LXC when something new has been installed.

---

## 🌍 Multilingual Monitor and customisable navigation

- The Monitor is available in **English, Spanish, German, French, Italian, Portuguese, Slovak and Swedish**.
- New **Navigation order** option to reorganise the main tabs and indirectly choose which view opens first.
- The selection is preserved per device and is also honoured in the mobile menu.
- Documentation ships with an incremental, resumable flow that keeps languages in sync without overwriting human-reviewed translations.

---

## ⚡ Monitor, automation and user experience

- VM/LXC modals and their tabs reuse per-guest preloaded data, cutting waits and avoiding full reloads when switching views.
- New **Actions API** for host reboot / shutdown, Proxmox safe update, ProxMenux update and VM/LXC operations from Home Assistant, Ansible or other automations.
- **Pushover** joins as a native notification channel with encrypted credentials, priority for critical alerts and the same filters as the rest of the channels.
- Fail2Ban lets the user manage trusted networks and IPs from Security.
- Network Flow recognises bond interfaces and honours the Bits/Bytes preference.

---

## 🩺 Health, storage and hardware

- Memory alerts combine high swap usage with actually available RAM, cutting false positives on Proxmox hosts running ZFS.
- The Monitor correlates NVMe and `drivetemp` sensors with the physical device, model and serial.
- VMs running the QEMU Guest Agent report real aggregated filesystem usage and receive low-space alerts.
- The NVIDIA installer picks the branch by kernel, GPU and PCI ID, and multi-GPU passthrough works by exact BDF so one GPU can stay on the host while another belongs to a VM.
- Proxmox storage availability is decided by the real state, even when a backend like iSCSI does not report capacity.

---

## 🗄 Host backup and restore

- Backups preserve the full ProxMenux job configuration and rebuild the timers or hooks in a validated way after restore.
- Custom paths are copied exactly as the user selected them, without applying generic exclusions meant for the built-in profile.
- Staging aborts on real copy failures so an incomplete file never counts as valid.
- pmxcfs's `config.db` is captured through a consistent SQLite backup and ZFS data pools can be imported automatically during restore.

---

## 🛡 Post-install and compatibility

- Post-install functions with more precise rollback and Debian 13 readiness.
- ZFS ARC optimisation aligned with the Proxmox policy, safe reconciliation of duplicate limits and OOM diagnostics based on the full kernel block.
- Bashrc customisation with the choice between current directory and full path.
- Persistent NIC names, firewall bridge tuning, Log2RAM on hosts with PBS and DKMS rebuild after a new kernel are reinforced for safe updates and reruns.

---

## 🩹 Notable fixes

- Long VM/LXC backups no longer bounded by a 60-second HTTP wait.
- Remote PVE webhooks preserve the secret correctly and long `vzdump` reports reach the parser complete.
- The Monitor respects disks in standby and scheduled SMART tests accept `/dev/...` paths correctly.
- Scheduled PBS jobs preserve the server fingerprint and the runner parses legacy `.env` files safely.
- Safe updates use HTTPS connectivity checks instead of relying on ICMP.
- The Proxmox/ACME certificate used by HTTPS is renewed on new TLS connections; if the pair is still being written or mismatches, the Monitor keeps the last validated context.
- The authentication setup can be reopened after having declined the initial configuration.
- Fixes for installations, uninstalls and updates of several legacy optimisations without altering user-managed settings.

---

## 🙏 Acknowledgments

A special thank you to **@vaso73**, whose sustained collaboration shaped this release: the i18n scaffolding that made the multilingual Monitor possible, the full Slovak translation and a series of hardening PRs across authentication, Fail2Ban, LXC flows and `vzdump` webhooks throughout the 1.2.4 beta cycle.

Thanks also to **@agarmoli, @SystemIdleProcess, @TCBWZA, @DeXon18, @mrkaffeine92, @Turtletrumpet, @Skynet011, @mon5termatt, @gail7-github, @f3rs3n, @bofrot0603, @MrCaringi, @nikp79, @ThisWasNotTaken, @yeager, @mfmen, @Marceenek, @beyercenter, @peterurbanec, @tropicaljoe, @Dark-Witcher, @benginx, @Atredis76 and LeidenSpain** for ideas, testing, translations, diagnostics, patches and reports during the 1.2.4.1 and 1.2.4.2 betas.

> 📖 **For every change and the full narrative, see the releases:** [ProxMenux Releases on GitHub](https://github.com/MacRimi/ProxMenux/releases)

---

## 2026-07-22

### New version ProxMenux v1.2.4

This release adds two in-dashboard improvements — a one-click Proxmox update trigger from the Health Monitor and a mobile PWA install prompt — extends the Backups restore flow with atomic pmxcfs (`config.db`) snapshots and automatic ZFS data-pool import, sharpens Log2RAM behaviour on hosts running Proxmox Backup Server as a service, hardens firewall bridge sysctl tuning across VM lifecycle events, narrows the ZFS ARC optimization to its own scope, makes persistent NIC naming idempotent across reruns, rebuilds DKMS drivers automatically when a new kernel is staged, keeps the Monitor terminal session intact when a ProxMenux update is available, and reinforces five notification templates plus three Health panel checks.

---

## 🩺 Update Now button in Health Monitor

- New **Update Now** button inside the Health Monitor modal, under the **System Updates** section.
- Runs the standard Proxmox update flow (`apt update` + `dist-upgrade` + post-update cleanup) in an in-dashboard terminal — no need to open a shell.
- Only appears when updates are pending; when the system is up to date the button stays hidden.
- On close, the Health Monitor forces a cache-busting refresh (`/api/health/full?refresh=1`) so the pending-update count and kernel row reflect the post-update state right away, instead of the pre-update value that the background cache had stored moments before the run.
- The underlying script is context-aware: on an already-configured production host it respects the user's custom repositories (never disables enterprise/ceph, never deletes legacy sources, never purges alternate NTP, never force-installs zfsutils/chrony); on a bare host it lays down only the missing base repos. It also detects a newly installed kernel that isn't the running one and prompts for reboot at the end.
- During the upgrade, `service_fail` notifications for PVE services (pve-cluster, pveproxy, corosync…) are suppressed — their restart is a normal part of the upgrade cycle. Suppression extends 60 s past apt exit so the trailing restart events don't leak through.

---

## 📱 In-app Install prompt for mobile

- First-time visitors on **Android** (Chrome / Brave) and **iOS Safari** now see a bottom-sheet with clear instructions for adding the Monitor as a PWA to their home screen.
- Installation goes through the browser's own menu entry ("Add to Home Screen"), which produces a real installed PWA that launches in standalone mode. The sheet doesn't intercept the browser's `beforeinstallprompt` event — intercepting it and not calling `prompt()` degrades the manual menu path to a plain shortcut, which is what showed up in field testing.
- Two dismissal levels: **Not now** (temporary, reappears in 30 days) and **Don't show again** (permanent, stored in `localStorage`).
- Never shown on desktop, or once the Monitor is already running standalone.

---

## 🔔 Notification content — five rendering refinements

- **Backup destination in title and body** — VM/CT backup emails and Telegram messages carry the storage / PBS target, so users with several backup destinations can tell at a glance which one produced the event.
- **Migration bodies carry the real target node** — pulled from the PVE task log for `qmigrate` / `vzmigrate` events.
- **Snapshot bodies carry the real snapshot name** — pulled from the PVE task log for `qmsnapshot` / `vzsnapshot` events.
- **Generic `system_problem` notifications include the real reason** — PVE payload messages are surfaced as the notification body.
- **NVIDIA / Coral driver update emails render the *New Version* row correctly** — the template placeholder is now aligned with the field the renderer reads.

---

## 🩹 Health panel — three checks reinforced

- **Dismiss now silences storage alerts.** The acknowledge flow includes `storage_unavailable`, `mount_stale`, `mount_readonly`, `lxc_disk_low`, `lxc_mount_low`, `pve_storage_full` and `zfs_pool_full` under the `storage` category, and the storage cache is invalidated on dismiss so the panel refreshes immediately.
- **VMs & Containers check tolerates persisted errors with a NULL `details` column** (#255). `_check_vms_cts_with_persistence` coalesces missing `details` to an empty dict before reading nested keys, so a single sparse row no longer takes the whole VM/CT check offline.
- **`system_startup` notification fires once per boot.** `_check_startup_aggregation` marks aggregation as done right after queuing the event, so the boot summary lands one time regardless of how many polling ticks fit inside the session.

---

## 🛠 Mobile & webhook

- **Mobile dashboard polling stays live on HTTPS + reverse proxy setups.** `pwa-register.tsx` auto-unregisters any Service Worker on load so mobile-browser background throttling stops interfering with the polling fetches, and PWA installability is now driven by the new in-app install prompt above.
- **Webhook auth trusts every host-local IP.** The internal webhook (`/api/notifications/webhook`) accepts requests from any interface IP the host owns (Tailscale, WireGuard, LAN, IPv6, plus IPv4-mapped-in-IPv6 form `::ffff:x.x.x.x` that Flask emits on dual-stack binds), so PVE Test buttons work through any of them.

---

## 🛡 Update flow — Monitor-terminal-aware for update and channel switch

- **The Monitor's WebSocket terminal now exposes `PROXMENUX_TERMINAL=monitor`** in the environment of every shell it opens, and every child inherits it. This gives `menu` (and any other flow that cares) a reliable, deterministic way to tell that the current session lives inside the Monitor process — a session that would be cut mid-install if the Monitor service was restarted.
- **`menu` update prompt** — when a new ProxMenux version is available and the session is running inside the Monitor terminal, the classic yes/no update prompt is replaced by an informational msgbox. The msgbox names the new version and shows the canonical one-liner (`bash -c "$(wget -qLO - …)"`) to run the update from SSH or the Proxmox host console. Because the flow has already decided the in-terminal update path is unsafe (see the [msgbox-ack rule](memory/feedback_whiptail_msgbox_ack.md)), there's a single OK button — no yes/no that could trigger the destructive update by accident.
- **Settings → Release Channel** — the same guard is applied in `config_menu.sh`'s `apply_release_channel()`. Selecting Stable ↔ Beta from the Monitor terminal shows an informational msgbox with the exact `wget` one-liner for the target channel (using the same URL the flow would have downloaded itself) and returns to the menu instead of running the installer in place.
- **After OK, both flows continue normally**. The user keeps using ProxMenux from the same terminal without restrictions; only the destructive step is routed elsewhere. There is no lockdown and no forced action.
- **SSH sessions, the Proxmox host console, and any environment where `PROXMENUX_TERMINAL` isn't `monitor` keep the previous behaviour** and can update or switch channels as always. The change only affects the case where doing it in place would break the running session.
- **Bootstrap note**: because `PROXMENUX_TERMINAL=monitor` is added by the AppImage this release ships, the guard only starts protecting sessions once the host is on 1.2.4 or newer. The very first update to 1.2.4, if triggered from the Monitor terminal, can still hit the old behaviour — from 1.2.4 forward the guard is in place.

---

## 🔧 Update flow — DKMS drivers rebuilt when a new kernel lands

- **After `apt full-upgrade` stages a kernel newer than the one currently running, `update-pve-safe.sh` now rebuilds ProxMenux-installed DKMS drivers against the new kernel.** The Update Now button in the Health Monitor and the `utilities/proxmox_update.sh` CLI both delegate to `update-pve-safe.sh`, so both routes gain the behaviour. The step reads `components_status.json`, cross-references the DKMS-managed components ProxMenux tracks (`nvidia_driver`, `coral_driver`), installs the matching kernel headers (`proxmox-headers-<newkver>` or `pve-headers-<newkver>`) if they aren't already present, and runs `dkms autoinstall -k <newkver>`. Then it verifies via `dkms status` that each expected module (`gasket` for Coral, `nvidia` for the NVIDIA driver) actually reached `installed` state for the new kernel — if any module didn't, it falls back to each installer's `--auto-reinstall` path.
- **A whiptail msgbox announces the rebuild before it runs.** Single OK button — no yes/no. Names the incoming kernel version and lists the DKMS components that are going to be rebuilt, so the user sees exactly what's about to happen. Because leaving DKMS drivers unbuilt would leave the system with a working kernel but non-functional TPU / GPU at boot, this is transparency, not a decision — pressing OK acknowledges the follow-up work and the flow proceeds. Non-interactive invocations (cron, headless batch, missing whiptail) skip the msgbox and log the same information.
- **Only components already registered as `installed` in `components_status.json` are considered.** A host with no ProxMenux-managed DKMS drivers sees no msgbox and no rebuild step. Hosts that never ran the Coral or NVIDIA installer are unaffected.
- **Failure to rebuild does not abort the update.** If a DKMS module can't be rebuilt against the new kernel (upstream API break, missing dependency), the update flow completes normally, the specific components that failed are named in the summary, and the user can re-run their installer manually after reboot. The step is best-effort by design — a kernel/driver mismatch is an upstream problem, not something the update flow should fail on.
- Shared helper `pmx_rebuild_dkms_after_kernel` lives in `scripts/global/utils-install-functions.sh`, so future updaters or CLI utilities can pick it up with a one-line call.

---

## 🔌 Post-install — Persistent NIC naming becomes idempotent

- **ProxMenux-owned `.link` files now carry a distinctive filename prefix and internal marker.** Files are written as `10-proxmenux-<iface>.link` and the first line of every file is `# Managed by ProxMenux — do not edit`. Both are checked by the reconciliation and uninstall paths before touching a file, so anything the user wrote by hand or that came from another package is safe.
- **Reruns of `setup_persistent_network` reconcile ProxMenux entries.** Every invocation walks the existing `10-proxmenux-*.link` files, extracts the `MACAddress=` value, compares it against the MACs currently present under `/sys/class/net/`, and removes only the ProxMenux-owned entries whose MAC is no longer there. Hardware replacements, NIC swaps and hardware migrations stop leaving orphan mappings behind on every rerun.
- **Legacy 1.0-format files (`10-<iface>.link` written by the previous revision) are migrated on the first run of the new function.** If the file matches the exact template the 1.0 code used to write (two sections, `MACAddress=` + `Name=`, nothing else), it's removed and replaced with the new `10-proxmenux-<iface>.link` in one step. Any file that doesn't match the template exactly is left alone.
- **The uninstall path (`uninstall_persistent_network`) now only removes files that carry both the `10-proxmenux-` filename prefix and the marker on the first line.** The previous `rm -f /etc/systemd/network/*.link` blanket sweep is gone — user-authored `.link` files stay in place regardless of their filename.
- **Single shared implementation.** The three duplicated `setup_persistent_network` bodies (`auto_post_install.sh`, `customizable_post_install.sh`, `network_menu.sh`) plus the uninstall path now all delegate to `pmx_setup_persistent_network` / `pmx_uninstall_persistent_network` in `scripts/global/utils-install-functions.sh`. Future fixes can't miss a copy.
- `FUNC_VERSION` bumped 1.0 → 1.1 on all three call sites so the ProxMenux update detector re-runs the function on hosts that already had the 1.0 build. That first re-run performs the legacy migration + reconciliation in one shot.

---

## 🧮 Post-install — ZFS ARC optimization narrowed to its scope

- **`optimize_zfs_arc` now sets only `zfs_arc_max`.** The function writes a single line to `/etc/modprobe.d/99-zfsarc.conf`: `options zfs zfs_arc_max=<cap>`. `zfs_arc_min` stays at the OpenZFS default (auto-calculated as the larger of 32 MiB and ~1/32 of RAM), and L2ARC (`l2arc_noprefetch`, `l2arc_write_max`) and TXG (`zfs_txg_timeout`) tunables — which are outside the scope of an ARC optimization — are left at their OpenZFS defaults unless the user configures them elsewhere.
- **The initramfs is now regenerated after writing the config.** On ZFS-on-root systems the ZFS module loads from the initramfs before the running system reads `/etc/modprobe.d/`, so a plain reboot wasn't enough for the new cap to take effect. `update-initramfs -u -k all` runs right after the file is written, plus `proxmox-boot-tool refresh` on systemd-boot hosts, so the value is picked up at the next boot instead of being shadowed by the initramfs's stale copy.
- **The function is guarded on the presence of a live ZFS pool** (`zpool list` check) so it becomes a no-op on hosts that don't use ZFS.
- **Cap values use clean binary sizes**: 512 MiB up to 16 GB RAM, 1 GiB up to 32 GB, RAM/8 above that — with a floor of 512 MiB so a bad memory reading never leaves an unusably small ARC.
- `FUNC_VERSION` bumped 1.0 → 1.1 so the ProxMenux update detector re-runs the function on hosts that already had the 1.0 build. Because the write is a full rewrite of `99-zfsarc.conf`, running the updated function once replaces the whole file cleanly. The uninstall path now also runs `update-initramfs` + `proxmox-boot-tool refresh` after restoring or removing the config, so the revert propagates to the initramfs the same way.

---

## 🔥 Post-install — Firewall bridge sysctl tuning hardened

- **The `rp_filter=0` and `log_martians=0` tuning for `fwbr*`, `fwln*`, `fwpr*` and `tap*` interfaces now also applies to interfaces Proxmox spins up when a VM starts, stops, reboots or migrates.** A new `/etc/udev/rules.d/99-proxmenux-fwbr-tune.rules` fires a helper on every `net`/`add` event matching those prefixes, so each fresh interface picks up the correct value immediately — no reboot and no rerun of the post-install needed.
- **The tuning logic is now in a standalone helper** at `/usr/local/sbin/proxmenux-fwbr-tune`, shared by the initial sweep (`proxmenux-fwbr-tune.service`, oneshot) and by the udev rule. An explicit invocation at install time ensures the current session sees the change without waiting for the next VM cycle.
- **The customizable post-install flow (`customizable_post_install.sh`) now installs the same helper + oneshot service + udev rule + initial sweep as the automatic flow**, so both variants leave the system in the same end state.
- Both `apply_network_optimizations` functions bumped `FUNC_VERSION` 1.0 → 1.1, so the ProxMenux update detector re-runs the function on hosts that already had the 1.0 build. The uninstall path (`uninstall_network_optimization`) is extended to remove the new helper and udev rule, and reload udev.

---

## 🧰 Post-install — Log2RAM + PBS

- **PBS API log rotation applied automatically when `proxmox-backup-server` runs as a service on the host.** Both Log2RAM installers (`install_log2ram_auto` and the customizable `configure_log2ram`) detect PBS via `dpkg-query` and drop `/etc/logrotate.d/proxmox-backup-api` with a 20MB × 3 rotation rule plus `/etc/cron.hourly/proxmox-backup-logrotate`. On a PVE host that also runs PBS as a service, `pvestatd`'s local-datastore poll writes to `/var/log/proxmox-backup/api/access.log` and `auth.log` every few seconds — the upstream PBS package ships no logrotate rule for those files, and this rule keeps them bounded so a tmpfs-backed `/var/log` stays comfortably under budget. No-op on hosts without PBS as a service.
- **Upstream `log2ram` script patched to `rsync -aXv --no-acls` right after `install.sh`.** Both installers rewrite the call in place with a `sed` guarded by `grep -q` (backup at `.proxmenux.bak`, no-op if a future upstream release already dropped `-A`). Extended attributes (`-X`) are preserved. Result: `log2ram write` finishes cleanly on `/var/log.hdd` filesystems that don't accept POSIX ACLs (ZFS with `acltype=off`, ext4 mounted without the `acl` option) — no more `set_acl: Operation not supported` / exit 23 messages.
- **Emergency block of `log2ram-check.sh` rotates PBS logs before truncating.** When `/var/log` crosses the 92% threshold, the auto-sync script now runs `logrotate -f /etc/logrotate.d/proxmox-backup-api` (only if the rule file exists) *before* truncating `pveproxy/access.log`, `pveproxy/error.log` and `pveam.log`. Recent PBS access/auth history is preserved in the rotated `.gz` files instead of being lost. Both `install_log2ram_auto` and `configure_log2ram` bumped `FUNC_VERSION` 1.2 → 1.3, and the embedded `log2ram-check.sh` header comment bumped v1.2 → v1.3.

## 🗄 Backup restore — pmxcfs snapshot + ZFS data pools

- **`/var/lib/pve-cluster/config.db` is now captured with `sqlite3 .backup`.** pmxcfs (`/etc/pve`) is served by `pve-cluster` from that SQLite store, so a plain rsync of the raw file with the service running can catch it mid-WAL checkpoint and land in the archive as an inconsistent copy. `hb_prepare_staging` now runs `sqlite3 /var/lib/pve-cluster/config.db ".backup '$staging/…/config.db'"` before the general rsync — the canonical way (documented by Proxmox) to snapshot the store consistently while `pve-cluster` keeps serving traffic, with zero downtime for the cluster. The general rsync of `/var/lib/pve-cluster` now excludes `config.db`, `config.db-wal` and `config.db-shm` so nothing overwrites the atomic dump. Hosts without `sqlite3` fall back to a raw copy named `config.db.raw-fallback`, which the recovery helper promotes to `config.db` before starting `pve-cluster`. Metadata records which path was used via `pmxcfs_config_db=sqlite_backup|raw_fallback` in `metadata/run_info.env` for trace. The restore path continues to use the canonical `systemctl stop pve-cluster → cp → systemctl start pve-cluster` pattern (`apply_pending_restore.sh` and the standalone recovery helper written next to every extracted cluster dir), so the DB the user brings back is now guaranteed consistent instead of a raw file copy of state in flight.

- **Separate ZFS data pools listed in the backup are now imported automatically at restore time.** The new `_rs_import_data_pools` step runs after config apply, walks `storage_inventory.zfs_pools[]`, skips the root pool (already mounted by the system), and issues `zpool import <name>` for every non-root pool whose disks are all present on this host. When ZFS rejects the import as *foreign* — the typical case after a fresh install regrabs the pool label with a new `hostid` — the step retries with `-f` and reports the pool as forced so the user has trace. Pools missing any disk are skipped with a clear warning rather than imported degraded. Together this closes the common case where `zfs-import-scan.service` failed at boot after a fresh install and left the separate data pool unavailable until `zpool import -f` was run manually.
- **The auto-import result persists to the post-restore progress card.** The step writes a `data_pools_import` section into `/var/lib/proxmenux/restore-state.json` (the same JSON the Backups-tab card polls) and a raw log at `/var/log/proxmenux/restore-datapools-<timestamp>.log`. The Backups tab card renders a dedicated block inside Details with five color-coded rows (Imported / Forced / Skipped partial / Skipped missing / Failed) so the summary stays consultable after the restore terminal is closed, and the entry is preserved in the run's history for later review.
- **ZFS pools created with `by-partuuid` or raw `/dev/sdX` are recognised by the disk-presence check.** The auto-import step and `validate_storage.sh` treat `devices_by_id` entries that start with `/` as absolute paths and only prepend `/dev/disk/by-id/` to bare basenames, so pools built against partition UUIDs or a raw block device are detected as present when their disks are on the host.
- **`/etc/systemd/network` added to the default backup paths.** That directory holds systemd `.link` files that pin NIC names to their MAC across kernel updates and reinstalls — `setup_persistent_network` in the post_install writes them for every physical interface, and users can drop their own to rename a NIC to something meaningful. Preserving them across a fresh-install restore keeps the source host's NIC naming policy intact on the target, so `/etc/network/interfaces` entries that reference custom NIC names continue to resolve after the restore.

---

## 🙏 Acknowledgments

- **@pepenai** — mobile dashboard on HTTPS + reverse proxy.
- **Pepo** — webhook auth from a Tailscale FQDN.
- **@ash34** (#255) — VM/CT check with a NULL `details` row.
- **@f3rs3n** (#256, #257, #258) — firewall bridge sysctl tuning, ZFS ARC optimization scope, and persistent NIC naming reconciliation.
- **Juan C.** — ZFS data pool auto-import after a fresh install.
- **David Barbero (@sikete)** — DKMS driver rebuild on kernel upgrade.


## 2026-07-14

### New version ProxMenux v1.2.3


![ProxMenux Backups](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_backup.png)

Stable consolidation of the **v1.2.2.x beta cycle** (v1.2.2.1 → v1.2.2.2 → v1.2.2.3). The headline is a new **Backups** section with a create / schedule / restore flow against Local, PBS and Borg, a live post-restore progress card, a PBS encryption dialog, and a direction-aware restore that handles cross-kernel jumps. Around it: a new Network Flow topology view, redesigned cards across Overview / VM & LXC / Storage / Network, notifications with richer information without needing AI, a refreshed Health Monitor Thresholds panel, and a full re-verification of the AI-model catalogue for the five supported providers.

---

## 🗄️ Backups integrated in the Monitor

- **Create / schedule / restore** host backups against **Local**, **Proxmox Backup Server** and **Borg** destinations from the dashboard.
- **Two scheduling modes**: dedicated systemd timer, or *attached* (recommended) to an existing PVE vzdump job with retention inherited from the backup task on each run.
- **PBS encryption with recovery blob**: encrypted backups store a passphrase-wrapped copy of the keyfile as a `-keyrecovery` group next to each backup, so a new Proxmox install can always get the key back with the user's passphrase.
- **Direction-aware restore**: reapplies IOMMU / VFIO / GRUB tunings on cross-kernel jumps, protects critical packages from cascade-remove, auto-remaps NICs after a motherboard swap.
- **Live post-restore progress card**: after the reboot, the Backups tab shows a real-time card with step-by-step milestones, per-component status (NVIDIA, Intel GPU tools, Coral, AMD tools) and a log tail with an Issues-only filter. Past restores are archived and browsable.
- **PBS keyfile management inline in the Monitor**: each PBS destination row exposes Download / Upload / Delete for the keyfile plus a Yes/No + passphrase + contextual Apply toggle for the escrow. When the installed keyfile does not match the backup's manifest, View contents / Download / Restore now show a structured amber panel with the required fingerprint so the user knows which keyfile to import.

---

## 🌐 Network Flow diagram

- New live topology view on the **Network** tab: NICs → host → bridges → LXCs / VMs.
- Animated rx / tx pulses on every internal link — immediate answer to *"which guest is pulling / pushing right now"* without cross-referencing multiple panels.
- Tree layout designed to read cleanly on mobile devices.

---

## 🎨 Redesigned cards across Overview / VM & LXC / Storage / Network

- Layouts reworked for faster reading and denser, more practical information.
- Key numbers surface at a glance, grouped by relevance.
- Responsive grid behaves cleanly from a phone up to an ultrawide.
- **Physical Disks** and **Physical Interfaces** cards on Storage and Network get the largest visual change — clearer per-item presentation.

---

## 🔔 Richer notifications out of the box

For users who do **not** use an AI enhancement agent, the templated body now adds more useful content:

- Titles name the affected object (`Storage 'PBS' unavailable` instead of `1 Proxmox storage(s) unavailable`, `Network connectivity lost — vmbr0`, `3 health checks degraded — Storage (myPBS), Network (vmbr0), CPU`).
- Long lists surface the top offenders with an `…and N more` tail so nothing is silently dropped.
- Recovery notifications preserve the same identity used in the alert.
- Users with AI enrichment keep getting their tailored rewrite on top of this improved base.

---

## 🩺 Health Monitor Thresholds redesigned

- The **Settings → Health Monitor Thresholds** panel that controls per-category Warning and Critical levels (CPU, memory, temperature, storage, disks, …) was reworked with clearer visual grouping and inline hints.
- Tuning a threshold now takes a couple of clicks instead of scrolling through a wall of numbers.

---

## 🛠 Notable fixes

- **USB-NVMe / USB-SATA SMART on `removable=0` enclosures** — enclosures reporting `removable=0` (ASMedia, JMicron, Realtek, ASM105x) now walk sysfs to detect USB attachment, so `-d snt*` pass-through is tried and the drive's real model, serial, temperature, power-on hours and health surface. Temperature history sampler picks up the same fix.
- **PBS encryption prompt reworked** to a single explicit *Encrypt this backup?* Yes/No — nothing is uploaded to PBS unless the answer is Yes. Only when a keyfile is not yet installed does a second dialog ask whether to generate a new one or import an existing one. Cancelling never leaves a phantom keyfile behind.
- **Attached scheduled backups now inherit retention on every run** — jobs attached to a PVE vzdump parent re-read the parent's `prune-backups` config at each run and rewrite `KEEP_*` accordingly. Previously frozen to the value at job creation time.
- **Installer no longer auto-relaunches `menu` after an update** — the `exec MENU_SCRIPT` at the tail of the update path triggered *"line: syntax"* errors when bash tried to read the just-rewritten `/usr/local/bin/menu` under its feet. Flow now exits cleanly; user types `menu` when ready. `change_release_channel` in Settings unaffected.
- **PBS restore listing broken on Proxmox 9 / jq 1.7** — `hb_pbs_list_snapshots` switched from the prefix form `and not (...)` (rejected by jq 1.7) to the postfix form `and ((...) | not)` (accepted by both jq 1.6 and 1.7). Silent stderr redirect removed so future parse errors surface.
- **`run_scheduled_backup.sh` no longer crashes when `LANGUAGE` is unset** — cron / systemd invocations now load language + initialize the translation cache before sourcing utility functions that require it.
- **Local archive restore prompts no longer freeze silently** — `hb_prompt_restore_source_dir` and `hb_prompt_local_archive` use the fd-9 TTY handoff already applied elsewhere.
- **Terminal modal auto-focuses xterm** so `dialog --yesno` inside CLI scripts receives arrow keys instead of the Close button.
- **NVIDIA VFIO passthrough writes back `vfio_passthrough` in `components_status.json`** — `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh` and `add_gpu_vm.sh` update component status when they flip the driver posture. Post-restore auto-reinstall no longer kicks the NVIDIA installer on hosts intentionally left in VFIO mode.
- **Secure Gateway update notifications no longer trail a bare `— v`** — when only sidecar packages need updating (Tailscale itself unchanged), the title now reads `secure-gateway update available — v<current> (packages only)` and the body shows a single line "Tailscale: v… (unchanged — only sidecar packages need updating)" instead of the confusing `v → v` arrow.
- **AI model auto-migration for deprecated aliases** — users with `claude-3-5-haiku-latest`, `claude-3-5-sonnet-latest` or `claude-3-opus-latest` (all 404 upstream now) are silently migrated to the current recommendation (`claude-haiku-4-5`, etc.) within 24 h of upgrade, with an `ai_model_migrated` notification explaining what happened.
- **NVIDIA installer no longer locked to the recommended branch** (#248) — `filter_option_c_branch` used to require an EXACT major match against the kernel-recommended branch, so kernel 7.0.14 users only saw 580.x drivers even when specific 580.x builds failed to compile on the newer PVE 9.1 toolchain. Filter now accepts branch ≥ recommended, so newer stable branches (590 / 595 / 600) are selectable in-menu when they compile. `MIN_DRIVER_VERSION` still gates the floor.
- **PBS keyfile auto-detection in the Monitor** — the *Upload PBS keyfile* modal (per-destination row) and the encrypted-backup keyfile-required panel (View contents / Download / Restore) now query `/etc/pve/priv/storage/<NAME>.enc` for the selected PBS repository and, when a match is found, offer a one-click *Use this key* import — the same convenience the shell TUI already provided.
- **Upload PBS keyfile — clearer placeholder** — the *Absolute path on this host* input placeholder was showing the ProxMenux canonical destination path (`/usr/local/share/proxmenux/pbs-key.conf`), which reads as "reuse the file already there". Replaced with a source-path example (`e.g. /etc/pve/priv/storage/<NAME>.enc or /root/my-pbs-key`).
- **Assorted minor** — PVE webhook URL follows the active SSL state; disk observations recorded before the SMART gate; Login screen no longer swallows a 401 forever after a brief stale-token state; toggles visible on light theme.

---

## 🤖 AI providers refresh

`AppImage/config/verified_ai_models.json` refreshed with functional verification against all five supported providers (`_updated: 2026-07-14`):

| Provider    | Removed (deprecated / 404)                                                                     | Added / kept                                                                                                       | Recommended                       |
|-------------|-----------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------|-----------------------------------|
| groq        | `llama-3.1-70b-versatile`, `llama3-70b/8b-8192`, `mixtral-8x7b`, `gemma2-9b-it`                | `llama-3.3-70b-versatile`, `llama-3.1-8b-instant`, `llama-4-scout`, `openai/gpt-oss-20b`, `openai/gpt-oss-120b`    | `llama-3.3-70b-versatile`         |
| gemini      | `gemini-2.0-flash*`, `gemini-1.5-flash`, `gemini-1.0-pro`                                     | `gemini-flash-lite-latest`, `gemini-2.5-flash-lite/flash`, `gemini-3-flash-preview`, `gemini-3.1/3.5-flash-lite/flash` | `gemini-2.5-flash-lite`           |
| openai      | `gpt-5.4-nano`, `gpt-5.4-mini` (HTTP 400)                                                     | `gpt-4.1-nano/mini`, `gpt-4o-mini`, `gpt-4.1`, `gpt-4o`, `gpt-5-chat-latest`, `gpt-5-nano`                          | `gpt-4.1-nano`                    |
| anthropic   | `claude-3-5-haiku-latest`, `claude-3-5-sonnet-latest`, `claude-3-opus-latest` (404 upstream)  | `claude-haiku-4-5`, `claude-sonnet-5`, `claude-opus-4-8`, `claude-sonnet-4-6`, `claude-opus-4-6`, `claude-fable-5` | `claude-haiku-4-5`                |
| openrouter  | `claude-3.5-*`, `gemini-flash-1.5`, `mistral-7b`, `mixtral-8x7b`                              | `llama-4-scout`, `claude-haiku-4.5`, `claude-sonnet-4.6`, `gemini-2.5-flash/lite`, `mistral-small-3.2-24b`         | `meta-llama/llama-3.3-70b-instruct` |

Auto-migration is built-in: `PollingCollector._check_ai_model_availability()` runs every 24 h and moves users whose configured model was removed to the recommended replacement, with an `ai_model_migrated` notification explaining what happened.

---

## ⬆ Upgrading from v1.2.2

- ProxMenux notifies stable users automatically on the next `menu` launch.
- Monitor service restarts in-place — **no host reboot is needed** for the upgrade itself.
- Users on the v1.2.2.x beta channel: the same `menu` flow detects the switch to stable and offers to move the install off the beta installer.
- Health Monitor settings, dismissed alerts and per-category suppression durations are preserved verbatim.
- AI configurations pointing at now-deprecated models (`claude-3-5-*-latest`, some `gemini-2.0-*`, retired Groq / OpenRouter IDs) are auto-migrated to the recommended replacement within 24 h of the first Monitor poll after the upgrade, with an explanatory notification sent through every enabled channel.

---

## 🙏 Acknowledgments

Special thanks to the community members who shaped this release with concrete designs, field reports and testing:

- **[@JF_Car](https://github.com/JF_Car)** — proposed the tree layout for the new Network Flow diagram so it reads correctly on mobile devices.
- **[@ghosthvj](https://github.com/ghosthvj)** — contributed the design for the new **Physical Disks** and **Physical Interfaces** cards.
- **[@riglesias](https://github.com/riglesias)**, **[@princo56](https://github.com/princo56)** and **[@jonatanc](https://github.com/jonatanc)** — tested the beta cycle end-to-end and provided the suggestions that closed most of the user-visible gaps.

And to every user who opened an issue, commented in [GitHub Discussions](https://github.com/MacRimi/ProxMenux/discussions), reported a bug on the community channel, or told us what worked and what didn't on their hardware — most internal fixes in this release started as one of those reports. Keep them coming.

---

## 2026-06-02

### New version ProxMenux v1.2.2 — *Stable consolidation of the v1.2.1.x cycle*

Stable release that brings the four prereleases of the **v1.2.1.x** cycle to the main channel in one move. The work over those four betas centred on three themes: making the Health Monitor genuinely configurable instead of just observable (per-category thresholds, per-event dismiss durations, an audit log of active suppressions), expanding the notification stack to cover roughly 80 services through Apprise while persisting events across Quiet Hours, and turning the Monitor process itself into a quieter, more predictable system citizen on idle hosts. On top of those, this release lands automatic upgrade detection for LXC containers, an end-to-end rewrite of the Coral TPU installer with the latest upstream drivers, and a long list of user-visible fixes — HTTPS terminal handshake, kernel-update detection on PVE 9.x, NVIDIA installer flow on Alpine LXC, mixed-GPU passthrough audio companion handling, and several runtime optimizations on the Monitor scanning loops. Five direct code contributions from the community ship alongside ([@jcastro](https://github.com/jcastro) ×5, [@pespinel](https://github.com/pespinel) ×1) and the GPU passthrough work was driven by [@ghosthvj](https://github.com/ghosthvj)'s detailed field reports — see the Acknowledgments at the end.

---

## 🩺 Health Monitor — Configurable, Granular, Auditable

Three coupled pieces that together let the user tune the Health Monitor to the actual envelope of their host instead of working around its defaults, and to manage dismisses with the same fine-grained control they already have over the rest of the dashboard.

### Per-category Warning / Critical thresholds

Every check the Health Monitor runs is parameterised by a pair of numbers — a *Warning* and a *Critical* — and both are now exposed under **Settings → Health Monitor Thresholds**. The defaults that ship with ProxMenux are reasonable for the average Proxmox host, but every environment has its own envelope:

- A small homelab with a single-disk SSD wants to page earlier on capacity (75 / 90 %) to leave room for snapshots.
- A datacentre node with redundant Ceph storage can be far more relaxed on memory warnings (90 % working set is normal under ZFS ARC).
- A passively-cooled mini-PC needs lower temperature thresholds than a server with forced-air cooling — same drive class, different physical envelope.

Edits take effect on the next scan — the Health Monitor re-reads the values from `/usr/local/share/proxmenux/health_thresholds.json` on every cycle, no service restart. The same numbers also feed the colour ranges of every dashboard widget (storage bars, CPU/memory rings, temperature chips, the dot on the disk modal), so the visual classification anywhere in the Monitor maps to a definite range relative to the configured pair.

### Per-event dismiss duration with a Permanent badge

The *Dismiss* button on each Health Monitor alert now opens a small dropdown with three options:

- **24 hours** — previous default, behaves exactly as before
- **7 days** — handy for a temporary condition you don't want to hear about during a week-long migration
- **Permanently** — silences this specific `error_key` indefinitely

Permanent dismisses persist with `suppression_hours = -1` in the persistence DB, never re-emit, never re-notify and are marked with a distinct amber **Permanent** badge in the Health Monitor so the user always knows which alerts are intentionally silenced. The backend infrastructure for the permanent sentinel already existed — the UI just lacked a way to set it. The API contract is small and backwards-compatible: `POST /api/health/acknowledge` accepts an optional `suppression_hours` body field (positive integer for hours, `-1` for permanent); omitting it preserves the previous behaviour and uses the category's configured suppression. A second new endpoint `POST /api/health/un-acknowledge {error_key}` clears a previously-recorded acknowledgment so the alert becomes eligible to fire again — used by the Active Suppressions panel below.

### Active Suppressions panel in Settings

A new section inside **Settings → Health Monitor**, right below the per-category suppression durations, lists every currently-silenced alert — both time-limited dismisses (with a *22h remaining* / *6d remaining* badge) and permanent ones (with the amber *Permanent* badge from the dashboard). Each row carries the `error_key`, category, severity, the timestamp the dismiss was recorded, and a **Re-enable** button that clears the acknowledgment server-side. Re-enables are **queued** — clicking the button marks the row green with a strike-through and changes the button to *Undo*, and the actual `POST /api/health/un-acknowledge` only fires when the user clicks **Save**, so a batch of re-enables ships atomically alongside any pending per-category dropdown changes. The action is gated by the Health Monitor *Edit* toggle at the top of the card. Permanent dismisses **can only be reverted from here** — the dashboard intentionally does not expose a per-alert un-dismiss affordance to avoid accidental re-enables, so the Settings panel is the deliberate audit + revert surface for them. The list also refreshes automatically when an alert is dismissed from the Health Monitor modal while the Settings page is already open, via a `health-suppression-changed` browser event plus listeners on `window focus` and `document visibilitychange`.

### Disk I/O severity tiers

A sliding 24 h window now classifies dmesg ATA / SCSI errors into three buckets: silent (0–10 transient events), WARNING (11–100) and CRITICAL (100+, or any hard error like UNC / Buffer I/O / Sense Key Hardware Error). Quiet days stay quiet, but a single Buffer I/O event still pages immediately.

---

## 📨 Apprise Notification Channel — Full Feature Parity

The Apprise integration that landed as a basic adapter in 1.2.1.4-beta has graduated to full parity with the native channels. One Apprise URL now reaches roughly 80 notification services (Pushover, ntfy, Slack, Matrix, mailto, signal, Pushbullet, Mattermost, Microsoft Teams via webhooks, …) without ProxMenux needing a dedicated adapter for each. The Apprise tab in Notifications exposes the same controls as Telegram, Gotify, Discord and Email:

- The full **Notification Categories** block — the same 10 categories with their per-event sub-toggles, identical to the other channels
- **Quiet Hours** — start/end window per channel, with the same buffering behaviour (events fired during the window are persisted to SQLite and released as a grouped summary when the window closes, rather than being silently dropped)
- **Daily Digest** — opt-in once-a-day summary delivery at a chosen time

The backend's per-channel filtering already applied generically to every channel including Apprise via the `channel_overrides` block — the UI just wasn't surfacing it.

Three reliability fixes ship alongside, all surfaced after the initial beta rollout:

1. **Mobile overflow** on narrow viewports. The Apprise URL row used to break the design — the placeholder packed four full example URLs into one line and the inline `<code>` examples had no `break-all` rule. The placeholder is now a single concise example (`tgram://bottoken/ChatID`), the URL input wrapper enforces `min-w-0 / flex-1 / shrink-0` on its children, and the examples paragraph uses `break-all min-w-0` so it wraps cleanly at any width.

2. **Backend whitelist regression** that rejected Apprise with HTTP 400. The notifications-test validator's hard-coded channel set (`{telegram, gotify, discord, email, all}`) was missing `apprise`, so every Apprise test or send returned `400 Invalid channel` before the library was even invoked. The whitelist is now derived live from `notification_channels.CHANNEL_TYPES`, so adding a new channel implementation in the future cannot silently regress this validator again.

3. **Opaque error reporting** when the destination returned a non-2xx response. When a destination (`jsons://`, `ntfy://`, `slack://`, …) rejected the payload, the user only saw a generic *"Apprise rejected the notification (transport failure)"* message. The channel now captures Apprise's internal logger during `notify()` and surfaces the real HTTP status code plus the destination's response body (capped at 300 chars) — so a beta tester debugging a custom webhook can immediately see whether the upstream server is rejecting their payload schema.

---

## 📦 LXC Update Detection

A new dedicated section in **Settings** (between *Health Monitor Thresholds* and *Notifications*) with a single toggle that gates the per-CT `apt list --upgradable` / `apk list -u` scan end-to-end. Default ON. When OFF the scan stops entirely (no `pct exec` calls), every `type=lxc` entry is purged from the managed-installs registry immediately, and the matching notification toggle in *Notifications → Services* disappears from the UI while preserving its stored preference.

The checker also reads the `mtime` of each CT's package-manager metadata cache and triggers `apt-get update` / `apk update` from outside via `pct exec` if it's older than 24 h, with a 60 s timeout and silent failure. Long-running appliance CTs whose caches were months stale finally surface their real upstream backlog — a Debian 12 CT with a 524-day-old cache went from "0 updates" to "117 (12 security)" on lab hardware.

---

## 🐧 Coral TPU on LXC — Latest Upstream Drivers

The Coral installer for LXC (`scripts/gpu_tpu/install_coral_lxc.sh`) was rewritten end-to-end to install the **latest upstream `gasket-dkms` driver** and the **latest `libedgetpu1` runtime** (220 lines added, 150 removed). Coral M.2 / mPCIe modules that previously failed to build on PVE 9 kernels now install and bind cleanly. The registry-driven update notifications that landed in 1.2.1.2 keep both packages fresh going forward: the Hardware tab + Notifications signal when feranick/gasket-driver publishes a newer release, and the `apt`-tracked `libedgetpu1` runtime gets the standard System Updates flow.

The companion **Coral installer uninstall path** also lands in this cycle — mirroring the NVIDIA flow so a Coral install can be cleanly reversed if the user re-deploys the host without TPU acceleration.

---

## ⚡ Monitor Performance Optimizations

A 10-minute strace + sampling run on a live host surfaced three places where the Monitor's background scanner was spawning subprocesses more aggressively than it needed to. All three are fixed in 1.2.2:

### fail2ban subprocess storm
On hosts where `fail2ban-client` was not installed, the cache wrapper around `_f2b_get_banned_ips()` only updated its timestamp on success. Every HTTP request to the dashboard fell through the cache check and fired a fresh `execve("fail2ban-client", ...)` that immediately failed with `ENOENT` — 250+ failed `execve` calls in a 10-minute window. `shutil.which('fail2ban-client')` is now resolved **once** at module load and the cache timestamp is updated unconditionally. Hosts without Fail2Ban now have zero `fail2ban-client` syscalls per request.

### smartctl scheduler collision
Disk SMART temperature polling, CPU temperature read and latency probe used to fire at the same offset within each minute, producing a measurable CPU / IO spike when all their subprocesses spawned together. The polls are now staggered (latency first, then CPU temperature, then disk SMART) while preserving the per-disk 60 s cadence — the spike is gone, total CPU under load is unchanged.

### LXC inventory subprocess
The mount monitor used to call `lxc-info -n <vmid> -p` for every running CT just to get its init PID. It now reads `/proc/<lxc-start-pid>/task/<lxc-start-pid>/children` directly and falls back to `lxc-info` only when the `/proc` read fails. One subprocess per CT per scan cycle eliminated — measurable on hosts with 20+ containers.

---

## 🔌 HTTPS Terminal Handshake

Every terminal modal in the Monitor (dashboard terminal, LXC terminal, script terminal) used to fail with *WebSocket connection error* on hosts where HTTPS was enabled. The root cause was specific to the `gevent + SSL` path: the gevent-websocket `WebSocketHandler` was stacked on top of flask-sock's protocol implementation, so the server emitted **two** consecutive `HTTP/1.1 101 Switching Protocols` headers and the browser closed the connection as a corrupt frame. Dropping the explicit `handler_class=WebSocketHandler` argument restores a single 101 response and the handshake completes normally. The fix is invisible to users running on plain HTTP — they were unaffected — but unblocks every HTTPS-fronted install (reverse proxies, certificate-managed deployments, anything behind nginx/Traefik).

Additionally, the terminal panel used to lose its WebSocket connection when the user enabled the browser's auto-translate feature (Chrome / Edge / Safari "translate this page" prompts). The translator moves DOM nodes that React still holds refs to, and the WebSocket React component breaks because its container ref points to a moved node. Added `translate="no"` on the terminal container divs so the translator skips the embedded tty entirely — translations on the rest of the page still work.

---

## 🐧 Health Monitor — Kernel Update Detection on PVE 9.x (#208)

On Proxmox VE 9.x hosts, the *System Updates → Kernel / PVE* row used to report "Kernel/PVE up to date" even when an update for the running kernel was waiting upstream. Three combined causes, three combined fixes:

1. **Kernel-package prefix list** now includes `proxmox-kernel-*` and `proxmox-firmware-*` — PVE 9.x ships kernels under `proxmox-kernel-`, not the `pve-kernel-` prefix from 7.x / 8.x. The previous regex never matched the new packages and so never flagged any kernel update on 9.x.

2. **Dry-run switched from `apt-get upgrade --dry-run` to `apt-get dist-upgrade --dry-run`**. PVE 9 ships kernel updates packaged as new installs (not as straight upgrades of an existing package), and the plain `upgrade --dry-run` does not consider new installs at all. `dist-upgrade --dry-run` does.

3. **Running-kernel detection** now reads `uname -r` and flags an update as a *running-kernel update* when the package matches the running release exactly or its branch meta-package (e.g. `proxmox-kernel-6.14` for a host on `6.14.11-4-pve`). The row text distinguishes *"Running kernel update available (reboot required)"* from *"N kernel update(s) available (none for running kernel)"* so the user knows whether they need to reboot or just install.

---

## 🟢 NVIDIA Installer

Several improvements driven by [@ghosthvj](https://github.com/ghosthvj)'s detailed field reports on mixed GPU configurations (see Acknowledgments):

- **Kernel compatibility window** — the version menu now respects the running kernel's compatible driver range, only offering branches that won't fail to compile against the host kernel.
- **Alpine LXC support** — the container-side userspace install was reworked so it succeeds on Alpine hosts; free-space detection works reliably across all storage layouts (LVM-thin, ZFS, directory, etc).
- **NVENC patch awareness** — when the host has the NVENC patch applied, the version menu narrows to drivers supported by the patch so reinstalling never silently loses it.
- **Uninstall feedback** — the uninstall path now reports a clear completion message instead of returning to the menu silently.

---

## 🌐 Documentation Site — Full i18n Migration

The companion documentation site (proxmenux.com) now ships under locale-prefixed URLs (`/en/...` and `/es/...`) with the next-intl plumbing. Every doc page is bilingual — 107 pages translated to Spanish (no copy-of-English placeholders). The root `/` redirects to `/en/` via meta-refresh + JS so the apex URL still resolves to something useful. RSS feeds work per-locale at `/en/rss.xml` and `/es/rss.xml`, with the canonical `/rss.xml` kept for backward compatibility with existing feed subscribers. Client-side search is wired up via **Pagefind** — the index is built fresh on every CI deploy from the final HTML output and downloaded fragmentally by the client, so search works without a server backend.

New documentation pages cover the **Active Suppressions** section in the Settings tab and the **per-event Dismiss dropdown** in the Health Monitor modal, both with screenshots reflecting the new UI.

---

## 🔧 Other Improvements

- **AI Enhancement section in Notifications** — rewritten from a muted uppercase row that testers consistently scrolled past, to a normal-case foreground label with a leading `Sparkles` icon and a persistent badge (green *Active* when AI is enabled, neutral *Optional* when it isn't) so the feature is discoverable regardless of state.
- **Disk temperature monitoring** — improved readings, smarter caching across SMART probes, and a redesigned history modal that opens at 24 h by default with min / avg / max statistics.
- **Post-install function update detection** — the Monitor tracks installed ProxMenux optimizations (Log2Ram, Memory Settings, System Limits, Logrotate, …) and notifies when a newer version is available, with one-click apply from Settings.
- **Secure Gateway (Tailscale) update flow** — one-click Tailscale update from Settings with Last-checked / Installed / Latest indicators and notification when a new version is published.
- **Helper-Scripts menu** — richer context and useful information for each entry, making it easier to know what every script does before running it.
- **Burst aggregation wording** — burst summaries now report only the *additional* events that arrived after the initial individual alert, so the user no longer sees the first event counted twice.
- **Known-error classifier** — word-boundary regex on ATA / UNC patterns so kernel messages like `nvidia_uvm:FatalError` are no longer misclassified as ATA cable issues.
- **VM / CT control errors** — failed start / stop / restart now surfaces the real `pvesh` stderr (e.g. *"no space left on device"*) in the UI toast and fires a `vm_fail` / `ct_fail` notification, instead of the bare 500 INTERNAL SERVER ERROR the user used to see.
- **log2ram apply path** — the auto / update flow now restarts log2ram after writing the new size, so a configured `512M` actually takes effect on the running tmpfs without a manual restart.
- **PVE webhook URL** — the notification webhook now follows the active SSL state automatically, switching between `http://` and `https://` when you toggle HTTPS in the panel.
- **Frontend 401 cascade** — the login screen no longer swallows a 401 forever after a brief stale-token state; the dedup flag is cleared on mount and on successful login.

---

## 🙏 Acknowledgments

This release includes direct code contributions from the community and a substantial amount of design-shaping feedback. Particular thanks to:

### Code contributors

**[@jcastro](https://github.com/jcastro)** landed five direct improvements that ship with v1.2.2:

- **Select VM ISOs from all ISO storages** — new shared helper `scripts/global/iso_storage_helpers.sh` plus integration in `vm_creator.sh`, `select_linux_iso.sh` and `select_windows_iso.sh`. The ISO picker now reads from every Proxmox storage tagged as ISO content instead of being pinned to `local`. Commit [`092b548d`](https://github.com/MacRimi/ProxMenux/commit/092b548d).
- **Release channel switcher in Settings** — a proper menu under `scripts/menus/config_menu.sh` to flip between the stable and beta install channels in-place, with the right `version.txt` / `beta_version.txt` handling on each side. Commit [`f8a8c43d`](https://github.com/MacRimi/ProxMenux/commit/f8a8c43d).
- **ZFS autotrim in the auto post-install** — `auto_post_install.sh` now enables `autotrim=on` on root ZFS pools by default (with the matching disable in the uninstall path), so SSD-backed installs reclaim freed space without manual intervention. Commit [`8877f987`](https://github.com/MacRimi/ProxMenux/commit/8877f987).
- **Webhook loopback detection + update handoff** — `flask_notification_routes.py` correctly classifies `127.0.0.1` / `localhost` webhooks as loopback, and the `menu` script's update handoff no longer flakes on edge cases. Commit [`70ab072c`](https://github.com/MacRimi/ProxMenux/commit/70ab072c).
- **Figurine bumped to 2.0.0** — banner tool refresh in `customizable_post_install.sh`, with the doc page updated to match. Commit [`aba94028`](https://github.com/MacRimi/ProxMenux/commit/aba94028).

**[@pespinel](https://github.com/pespinel)** fixed a beta-installer regression that broke service paths after the move to the new runtime layout — `install_proxmenux_beta.sh` now resolves the right systemd unit paths on first install and on update. Commit [`0daab74a`](https://github.com/MacRimi/ProxMenux/commit/0daab74a).

### Field reports that shaped the GPU + Coral work

**[@ghosthvj](https://github.com/ghosthvj)**'s detailed reports and suggestions on the hardware passthrough flow drove the GPU script improvements in this release. The NVIDIA installer fixes, the GPU + audio companion lifecycle hardening on `switch_gpu_mode.sh`, and the iGPU audio-companion checklist on `add_gpu_vm.sh::detect_optional_gpu_audio` all started from his reports of edge cases that the previous code paths handled poorly.

### Everyone else

A huge thank you to every user who opened an issue on GitHub, commented in [GitHub Discussions](https://github.com/MacRimi/ProxMenux/discussions), reported a bug on the community channel, or stopped by to share what worked and what didn't on their hardware. **Many of the internal improvements in this release — the smartctl scheduler stagger, the fail2ban cache fix, the `lxc-info /proc` replacement, the HTTPS terminal handshake, the kernel-update detection on PVE 9.x, the entire Apprise wiring — started as a report from somebody running into the issue.** Keep them coming.

---


## 2026-04-20

### New version ProxMenux v1.2.1 — *SR-IOV Awareness & GPU Passthrough Hardening*

Targeted release on top of **v1.2.0** addressing three community-reported areas that needed fixing before the next stable cycle: full SR-IOV awareness across the GPU/PCI subsystem, robust handling of GPU + audio companions during passthrough attach and detach (Intel iGPU with chipset audio, discrete cards with HDMI audio, mixed-GPU VMs), and compatibility fixes for the AI notification providers (OpenAI-compatible custom endpoints such as LiteLLM/MLX/LM Studio, OpenAI reasoning models, and Gemini 2.5+/3.x thinking models). Also bundles quality-of-life fixes in the NVIDIA installer, the disk health monitor, and the LXC lifecycle helpers used by the passthrough wizards.

---

## 🎛️ SR-IOV Awareness Across the GPU Subsystem

Intel `i915-sriov-dkms` and AMD MxGPU split a GPU's Physical Function (PF) into Virtual Functions (VFs) that can be assigned independently to LXCs and VMs. Previously ProxMenux had zero SR-IOV awareness: it treated VFs and PFs identically, which could rewrite `vfio.conf` with the PF's vendor:device ID, collapse the VF tree on the next boot, and leave users unable to start their guests. Every path that could disrupt an active VF tree has been audited and hardened.

### Detection helpers
- New `_pci_is_vf`, `_pci_has_active_vfs`, `_pci_sriov_role`, `_pci_sriov_filter_array` in `scripts/global/pci_passthrough_helpers.sh`
- HTTP/JSON equivalents in the Flask GPU route — the Monitor UI reads VF/PF state directly from sysfs (`physfn`, `sriov_totalvfs`, `sriov_numvfs`, `virtfn*`)

### Pre-start hook (`gpu_hook_guard_helpers.sh`)
The VM pre-start guard now recognises Virtual Functions. Both the slot-only syntax branch (which used to iterate every function of the slot and demand `vfio-pci` everywhere) and the full-BDF branch skip VFs, so Proxmox can perform its per-VF vfio-pci rebind as usual. The false "GPU passthrough device is not ready" block on SR-IOV VMs is gone.

### Mode-switch scripts refuse SR-IOV operations
`switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh`, `add_gpu_vm.sh`, `add_gpu_lxc.sh`, `vm_creator.sh`, `synology.sh`, `zimaos.sh` and `add_controller_nvme_vm.sh` all reject VFs and PFs with active VFs before touching host configuration. A clear "SR-IOV Configuration Detected" dialog explains the situation. For wizards invoked mid-flow (VM creators) the message is delivered through `whiptail` so it interrupts cleanly, followed by a per-device `msg_warn` line for the log trail.

### New "SR-IOV active" state in the Monitor UI
The GPU card in the Hardware page gains a third visual state with a dedicated teal colour, an in-line `SR-IOV ×N` pill (or `SR-IOV VF` for a Virtual Function), and dashed/faded LXC and VM branches. The Edit button is hidden because the state is hardware-managed.

![SR-IOV active card and modal](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/sriov-indicator.png)

### Modal dashboard for SR-IOV GPUs
Opening the modal for a Physical Function with active VFs now shows:
- Aggregate-metrics banner ("Metrics below reflect the Physical Function, aggregate across N VFs")
- Normal GPU real-time telemetry for the PF
- A **Virtual Functions** table, one row per VF, with the current driver (`i915`, `vfio-pci`, unbound) and the specific VM or LXC that consumes it, including running/stopped state — consumers are discovered by cross-referencing `hostpci` entries and `/dev/dri/renderDN` mount lines against the VF's BDF and DRM render node

Opening the modal for a Virtual Function shows its parent PF (clickable to navigate back to the PF's modal), current driver, and consumer.

### VM Conflict Policy popup no longer fires for SR-IOV VFs
The regex in `detect_affected_vms_for_selected` matched the slot (`00:02`) against VMs that had a VF (`00:02.1`) assigned, producing a confusing "Keep GPU in VM config" dialog. With the SR-IOV gate upstream, the flow never reaches that code path for SR-IOV slots.

---

## 🔊 GPU + Audio Passthrough — Full Lifecycle Hardening

A round of fixes around how GPU passthrough handles its audio companion device. Previously, only the `.1` sibling of a discrete GPU was picked up automatically; Intel iGPU passthrough to a VM — where the audio lives separately on the chipset at `00:1f.3` and not at `00:02.1` — was silently skipped. On detach, the old `sed` that wiped hostpci lines by slot substring could also remove an unrelated GPU whose BDF happened to contain the search slot as a substring (e.g. slot `00:02` matching inside `0000:02:00.0`). Both paths are now robust.

### iGPU audio-companion checklist on attach
`add_gpu_vm.sh::detect_optional_gpu_audio` keeps the auto-include fast path for the classic `.1` sibling (discrete NVIDIA / AMD with HDMI audio on the card). When no `.1` audio exists, the script now:
- Scans sysfs for every PCI audio controller on the host
- Skips anything already covered by the GPU's IOMMU group
- Asks the user via a `_pmx_checklist` (`dialog` in standalone mode, `whiptail` in wizard mode called from `vm_creator`/`synology`/`zimaos`) which audio controllers to pass through alongside the GPU
- Displays each entry with its current host driver (`snd_hda_intel`, `snd_hda_codec_*`, etc.) so the decision is informed
- Defaults to **none** — the user actively opts in

### Orphan audio cascade on detach
When the user picks "Remove GPU from VM config" during a mode switch, the scripts now follow up with a targeted cleanup:
- `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh` and `add_gpu_vm.sh::cleanup_vm_config` (source-VM cleanup on the "move GPU" flow) all call the shared helper `_vm_list_orphan_audio_hostpci`
- The helper uses a two-pass scan of the VM config: pass 1 records slot bases of display/3D hostpci entries; pass 2 classifies audio entries and **skips any audio whose slot still has a display sibling in the same VM** — protecting the HDMI audio of other dGPUs left in the VM
- Previously the bare substring match would have flagged NVIDIA's `02:00.1` as orphan when detaching an Intel iGPU at `00:02.0`
- The interactive switch flow confirms removals with a `dialog` checklist (default ON). The web variant auto-removes without prompting — the runner has no good way to render a checklist — and logs every BDF it touched

### vfio.conf cascade extension
For each audio removed by the cascade, the switch-mode scripts now check whether its BDF is still referenced by any other VM via `_pci_bdf_in_any_vm`. If nothing else uses it, the `vendor:device` is appended to `SELECTED_IOMMU_IDS` before the `/etc/modprobe.d/vfio.conf` update runs. That closes the loop for the Intel iGPU case: `8086:51c8` (PCH HD Audio) is now pulled from `vfio.conf` alongside `8086:46a3` (iGPU) when both leave VM mode and no other VM references them. If another VM still uses the audio, the ID is deliberately kept — no breaking side effects on other VMs. `add_gpu_vm.sh` does NOT extend the cleanup in the *move* flow, because the GPU is still in use elsewhere and its IDs must remain.

### Precise hostpci removal regex
Every inline `sed` used to detach a GPU from a VM config previously matched the slot as a free substring:
```
/^hostpci[0-9]+:.*${slot}/d
```
For `slot=00:02` that pattern matches the substring inside `0000:02:00.0` (an unrelated NVIDIA dGPU at slot `02:00`) and would wipe both cards. The fix anchors the match to the real BDF shape:
```
/^hostpci[0-9]+:[[:space:]]*(0000:)?${slot}\.[0-7]([,[:space:]]|$)/d
```
Applied in `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh` and `add_gpu_vm.sh::cleanup_vm_config`. The awk-based helper in `vm_storage_helpers.sh::_remove_pci_slot_from_vm_config` (used by the NVMe wizards) already used the correct pattern and did not need changes.

---

## 🤖 AI Provider Compatibility — OpenAI-Compatible, Reasoning & Thinking Models

Three coordinated fixes that unblock model categories previously rejected by the notification enhancement pipeline.

### OpenAI-compatible endpoints
LiteLLM, MLX, LM Studio, vLLM, LocalAI, Ollama-proxy — the provider's `list_models()` used to require `"gpt"` in every model name, so local setups serving `mlx-community/...`, `Qwen3-...`, `mistralai/...` saw an empty model list. When a Custom Base URL is set, the `"gpt"` substring check is now skipped and `EXCLUDED_PATTERNS` (embeddings, whisper, tts, dall-e) is the only filter. The Flask route layer also stops intersecting the result against `verified_ai_models.json` for custom endpoints — the verified list only describes OpenAI's official model IDs and was erasing every local model the user actually served.

### OpenAI reasoning models
`o1`, `o3`, `o3-mini`, `o4-mini`, `gpt-5`, `gpt-5-mini`, `gpt-5.1`, `gpt-5.2-pro`, `gpt-5.4-nano`, etc. (excluding the `*-chat-latest` variants) use a stricter API contract: `max_completion_tokens` instead of `max_tokens`, no `temperature`. Sending the classic chat parameters produced HTTP 400 Bad Request for every one of them. A detector in `openai_provider.py` now branches the payload accordingly and sets `reasoning_effort: "minimal"` — by default these models spend their output budget on internal reasoning and return an empty reply for the short notification-translation request.

### Gemini 2.5+ / 3.x thinking models
`gemini-2.5-flash`, `2.5-pro`, `gemini-3-pro-preview`, `gemini-3.1-pro-preview`, etc. have internal "thinking" enabled by default. With the small token budget used for notification enrichment (≤250 tokens), the thinking budget consumed the entire allowance and the model returned empty output with `finishReason: MAX_TOKENS`. `gemini_provider.py` now sets `thinkingConfig.thinkingBudget: 0` for non-`lite` variants of 2.5+ and 3.x, so the available tokens go to the user-visible response. Lite variants (no thinking enabled) are untouched.

---

## 📋 Verified AI Models Refresh

`AppImage/config/verified_ai_models.json` refreshed for the providers re-tested against live APIs. The new private maintenance tool (kept out of the AppImage) re-runs a standardised translate+explain test against every model each provider advertises, classifies pass / warn / fail, and prints a ready-to-paste JSON snippet. Re-run before each ProxMenux release to keep the list current.

| Provider | New recommended | Notes |
|----------|-----------------|-------|
| **OpenAI** | `gpt-4.1-nano` | `gpt-4.1-nano`, `gpt-4.1-mini`, `gpt-4o-mini`, `gpt-4.1`, `gpt-4o`, `gpt-5-chat-latest`, plus `gpt-5.4-nano` / `gpt-5.4-mini` from 2026-03. Dated snapshots and legacy models excluded. Reasoning models supported by code but not listed by default — slower / costlier without improving notification quality |
| **Gemini** | `gemini-2.5-flash-lite` | `gemini-2.5-flash-lite`, `gemini-2.5-flash` (works now), `gemini-3-flash-preview`. `latest` aliases intentionally omitted — resolved to different models across runs and produced timeouts in some regions. Pro variants reject `thinkingBudget=0` and are overkill for notification translation |
| Groq / Anthropic / OpenRouter | *unchanged* | Marked with a `_note` — will be re-verified as soon as keys are available |

---

## 🩺 Disk Health Monitor — Observation Persistence in the Journal Watcher

A latent bug in `notification_events.py::_check_disk_io` meant real-time kernel I/O errors caught by the journal watcher were surfaced as notifications but never written to the permanent per-disk observations table. In practice the parallel periodic dmesg scan usually recorded the observation shortly after, but under timing edge cases (stale dmesg window, service restart right after the error, buffer rotation) the observation could go missing.

The journal watcher now records the observation before the 24h notification cooldown gate, using the same family-based signature classification (`io_<disk>_ata_connection_error`, `io_<disk>_block_io_error`, `io_<disk>_ata_failed_command`) as the periodic scan. Both paths now deduplicate into the same row via the UPSERT in `record_disk_observation`, so occurrence counts are accurate regardless of which detector fired first.

---

## 🔧 NVIDIA Installer Polish

### `lsmod` race condition silenced
During reinstall, the module-unload verification in `unload_nvidia_modules` produced spurious `lsmod: ERROR: could not open '/sys/module/nvidia_uvm/holders'` errors because `lsmod` reads `/proc/modules` and then opens each module's `holders/` directory, which disappears transiently while the module is being removed. The check now reads `/proc/modules` directly and inserts short sleeps to let the kernel finalise the unload before re-verifying. Applied in the same spirit to the four other `lsmod` call sites in the script.

### Dialog → whiptail in the LXC update flow
The "Insufficient Disk Space" message in `update_lxc_nvidia` and the "Update NVIDIA in LXC Containers" confirmation now use `whiptail`-style dialogs consistent with the rest of the in-flow messaging, avoiding the visual break that `dialog --msgbox` caused when rendered mid-sequence in the container-update phase.

---

## 🧵 LXC Lifecycle Helper — Timeout-Safe Stop

A plain `pct stop` can hang indefinitely when the container has a stale lock from a previous aborted operation, when processes inside (Plex, Jellyfin, databases) ignore TERM and fall into uninterruptible-sleep while the GPU they were using is yanked out, or when `pct shutdown --timeout` is not enforced by pct itself. Field reports of 5+ min waits during GPU mode switches made this a real UX hazard.

New shared helper `_pmx_stop_lxc <ctid> [log_file]` in `pci_passthrough_helpers.sh`:
1. Returns 0 immediately if the container is not running
2. Best-effort `pct unlock` (silent on failure) — most containers aren't actually locked; we only care about the cases where they are
3. `pct shutdown --forceStop 1 --timeout 30` wrapped in an external `timeout 45` so we never wait longer than that for the graceful phase, even if pct stalls on backend I/O
4. Verifies actual status via `pct status` — pct can return non-zero while the container is in fact stopped
5. If still running, `pct stop` wrapped in `timeout 60`. Verify again
6. Returns 1 only if the container is truly stuck after ~107 s total — the wizard moves on instead of hanging

Wired into the three GPU-mode paths that stop LXCs during a switch: `switch_gpu_mode.sh`, `switch_gpu_mode_direct.sh`, and `add_gpu_vm.sh::cleanup_lxc_configs`.

---

## ⚙️ `add_gpu_vm.sh` Reboot Prompt Stability

The final "Reboot Required" prompt of the GPU-to-VM assignment wizard was triggering spurious reboots in certain menu-chain invocations (`menu` → `main_menu` → `hw_grafics_menu` → `add_gpu_vm`). With the `_pmx_yesno` helper it sometimes returned exit 0 without the user having actually confirmed, calling `reboot` immediately. With a bare `read` in its place the process would get SIGTTIN-suspended when the menu chain detached the script from the terminal's foreground process group, leaving `[N]+ Stopped menu` on the parent shell with no chance to answer.

The prompt now uses `whiptail --yesno` invoked directly (the pattern verified to work reliably in that menu chain) and inserts a `Press Enter to continue ... read -r` pause between the "Yes" answer and the actual `reboot` call — so an accidental Enter on the confirm button cannot trigger an immediate reboot without a visible confirmation step first.

---

### 🙏 Thanks

Thank you to the users who reported the SR-IOV, LiteLLM/MLX and GPU + audio cases — these improvements exist because of detailed, reproducible reports. Feel free to keep reporting issues or suggesting improvements 🙌.

---


## 2026-04-17

### New version ProxMenux v1.2.0 — *AI-Enhanced Monitoring*


![ProxMenux AI](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/images/ProxMenux_ai.png)

This release is the culmination of the v1.1.9.1 → v1.1.9.6 beta cycle and introduces the biggest evolution of **ProxMenux Monitor** to date: AI-enhanced notifications, a redesigned multi-channel notification system, a fully reworked hardware and storage experience, and broad performance improvements across the monitoring stack. It also consolidates all recent work on the Storage, Hardware and GPU/TPU scripts.

---

## 🤖 ProxMenux Monitor — AI-Enhanced Notifications

Notifications can now be enhanced using AI to generate clear, contextual messages instead of raw technical output.

Example — instead of `backup completed exitcode=0 size=2.3GB`, AI produces: *"The web server backup completed successfully. Size: 2.3GB"*.

### What AI does
- Transforms technical notifications into readable messages
- Translates to your preferred language
- Lets you choose detail level: minimal, standard, or detailed
- Works with Telegram, Discord, Email, Pushover, and Webhooks

### What AI does NOT do
- It is **not** a chatbot or assistant
- It does **not** analyze your system or make decisions
- It does **not** have access to data beyond the notification being processed
- It does **not** execute commands or modify the server
- It does **not** store history or learn from your data

### Multi-Provider Support
Choose between 6 AI providers, each with its own API key stored independently:
- **Groq** — fast inference, generous free tier
- **Google Gemini** — excellent quality/price ratio, free tier available
- **OpenAI** — industry standard
- **Anthropic Claude** — excellent for writing and translation
- **OpenRouter** — 300+ models with a single API key
- **Ollama** — 100% local execution, no internet required

### Verified AI Models
A curated list of models (`verified_ai_models.json`) tested specifically for notification enhancement.

- **Hybrid verification**: the system fetches provider-side models and filters to only show those tested to work correctly
- **Per-Provider Model Memory**: selected model is saved per provider, so switching providers preserves each choice
- **Daily verification**: background task checks model availability and auto-migrates to a verified alternative if the current model disappears
- **Incompatible models excluded**: Whisper, TTS, image/video, embeddings, guard models, etc. are filtered out per provider

| Provider | Recommended | Also Verified |
|----------|-------------|---------------|
| Gemini | gemini-2.5-flash-lite | gemini-flash-lite-latest |
| OpenAI | gpt-4o-mini | gpt-4.1-mini |
| Groq | llama-3.3-70b-versatile | llama-3.1-70b-versatile, llama-3.1-8b-instant, llama3-70b-8192, llama3-8b-8192, mixtral-8x7b-32768, gemma2-9b-it |
| Anthropic | claude-3-5-haiku-latest | claude-3-5-sonnet-latest, claude-3-opus-latest |
| OpenRouter | meta-llama/llama-3.3-70b-instruct | meta-llama/llama-3.1-70b-instruct, anthropic/claude-3.5-haiku, google/gemini-flash-2.5-flash-lite, openai/gpt-4o-mini, mistralai/mixtral-8x7b-instruct |
| Ollama | (all local models) | No filtering — shows all installed models |

### Custom AI Prompts
Advanced users can define their own prompt for full control over formatting and translation.

- **Prompt Mode selector** — Default Prompt or Custom Prompt
- **Export / Import** — save and share custom prompts across installations
- **Example Template** — starting point to build your own prompt
- **Community Prompts** — direct link to GitHub Discussions to share templates
- Language selector is hidden in Custom Prompt mode (you define the output language in the prompt itself)

### Enriched Context
- System **uptime** is included only for error/warning events (not informational ones) — helps distinguish startup vs runtime errors
- **Event frequency** tracking — indicates recurring vs one-time issues
- **SMART disk health** data is passed for disk-related errors
- **Known Proxmox errors** database improves diagnosis accuracy
- Clearer prompt instructions to prevent AI hallucinations

---

## 📨 Notification System Redesign

- **Multi-Channel Architecture** — Telegram, Discord, Pushover, Email, and Webhook channels running simultaneously
- **Per-Event Configuration** — enable/disable specific event types per channel
- **Channel Overrides** — customize notification behaviour per channel
- **Secure Webhook Endpoint** — external systems can send authenticated notifications
- **Encrypted Storage** — API keys and sensitive data stored encrypted
- **Queue-Based Processing** — background worker with automatic retry for failed notifications
- **SQLite-Based Config Storage** — replaces file-based config for reliability

### Telegram Topics Support
Send notifications to a specific topic inside groups with Topics enabled.
- New **Topic ID** field on the Telegram channel
- Automatic detection of topic-enabled groups
- Fully backwards compatible

### ProxMenux Update Notifications
The Monitor now detects when a new ProxMenux version is released.
- **Dual-channel** — monitors both stable (`version.txt`) and beta (`beta_version.txt`)
- **GitHub integration** — compares local vs remote versions
- **Dashboard Update Indicator** — the ProxMenux logo changes to an update variant when a new version is detected (non-intrusive, no popups)
- **Persistent state** — status stored in `config.json`, reset by update scripts
- Single toggle in Settings controls both channels (enabled by default)

---

## 🖥️ Hardware Panel — Expanded Detection

The Hardware page has been significantly expanded, with better detection and richer per-device detail.

- **SCSI / SAS / RAID Controllers** — model, driver and PCI slot shown in the storage controllers section
- **PCIe Link Speed Detection** — NVMe drives show current link speed (PCIe generation and lane width), making it easy to spot drives underperforming due to limited slot bandwidth
- **Enhanced Disk Detail Modal** — NVMe, SATA, SAS, and USB drives now expose their specific fields (PCIe link info, SAS version/speed, interface type) instead of a generic view
- **Smarter Disk Type Recognition** — uniform labelling for NVMe SSDs, SATA SSDs, HDDs and removable disks
- **Hardware Info Caching** (`lspci`, `lspci -vmm`) — 5 min cache avoids repeated scans for data that doesn't change

---

## 💽 Storage Overview — Health, Observations, Exclusions

The Storage Overview has been reworked around real-time state and user-controlled tracking.

### Disk Health Status Alignment
- Badges now reflect the **current** SMART state reported by Proxmox, not a historical worst value
- **Observations preserved** — historical findings remain accessible via the "X obs." badge
- **Automatic recovery** — when SMART reports healthy again, the disk immediately shows **Healthy**
- Removed the old `worst_health` tracking that required manual clearing

### Disk Registry Improvements
- **Smart serial lookup** — when a serial is unknown the system checks for an existing entry with a serial before inserting a new one
- **No more duplicates** — prevents separate entries for the same disk appearing with/without a serial
- **USB disk support** — handles USB drives that may appear under different device names between reboots

### Storage and Network Interface Exclusions
- **Storage Exclusions** section — exclude drives from health monitoring and notifications
- **Network Interface Exclusions** — new section for excluding interfaces (bridges `vmbr`, bonds, physical NICs, VLANs) from health and notifications; ideal for intentionally disabled interfaces that would otherwise generate false alerts
- **Separate toggles** per item for Health monitoring and Notifications

### Disk Detection Robustness
- **Power-On-Hours validation** — detects and corrects absurdly large values (billions of hours) on drives with non-standard SMART encoding
- **Intelligent bit masking** — extracts the correct value from drives that pack extra info into high bytes
- **Graceful fallback** — shows "N/A" instead of impossible numbers when data cannot be parsed

---

## 🧠 Health Monitor & Error Lifecycle

### Stale Error Cleanup
Errors for resources that no longer exist are now resolved automatically.
- **Deleted VMs / CTs** — related errors auto-resolve when the resource is removed
- **Removed Disks** — errors for disconnected USB or hot-swap drives are cleaned up
- **Cluster Changes** — cluster errors clear when a node leaves the cluster
- **Log Patterns** — log-based errors auto-resolve after 48 hours without recurrence
- **Security Updates** — update notifications auto-resolve after 7 days

### Database Migration System
- **Automatic column detection** — missing columns are added on startup
- **Schema compatibility** — works with both old and new column naming conventions
- **Backwards compatible** — databases from older ProxMenux versions are supported
- **Graceful migration** — no data loss during schema updates

---

## 🧩 VM / CT Detail Modal

The VM/CT detail modal has been completely redesigned for usability.

- **Tabbed Navigation** — *Overview* (general information, status, resource usage) and *Backups* (dedicated history)
- **Visual Enhancements** — icons throughout, improved hierarchy and spacing, better VM vs CT distinction
- **Mobile Responsiveness** — adapts correctly to mobile screens in both webapp and direct browser access, no more overflow on small devices
- **Touch-Friendly Controls** — larger buttons and spacing

### Secure Gateway Modal
- **Scrollable storage list** when many destinations are available
- Mobile-adapted layout and improved visual hierarchy

### Terminal Connection
- **Reconnection loop fix** that was affecting mobile devices
- Improved WebSocket handling for mobile browsers
- More graceful connection timeout recovery

### Fail2ban & Lynis Management
- **Delete buttons** added in Settings for both tools
- Clean removal of packages and configuration files
- Confirmation dialog to prevent accidental deletion

---

## ⚡ Performance Optimizations

Major reduction in CPU usage and elimination of spikes on the Monitor.

### Staggered Polling Intervals
Collectors now run on offset schedules to prevent simultaneous execution:

| Collector | Schedule |
|-----------|----------|
| CPU sampling | Every 30s at offset 0 |
| Temperature sampling | Every 15s at offset 7s |
| Latency pings | Every 60s at offset 25s |
| Temperature record | Every 60s at offset 40s |
| Health collector | Starts at 55s offset |
| Notification polling | Health=10s, Updates=30s, ProxMenux=45s, AI=50s |

### Cached System Information
Expensive commands now cached to reduce repeated execution:

| Command | Cache TTL | Impact |
|---------|-----------|--------|
| `pveversion` | 6 hours | Eliminates 23%+ CPU spikes from Perl execution |
| `apt list --upgradable` | 6 hours | Reduces package manager queries |
| `pvesh get /cluster/resources` | 30 seconds | 6 API calls per request reduced to 1 |
| `sensors` | 10 seconds | Temperature readings cached between polls |
| `smartctl` (SMART health) | 30 minutes | Disk health checks reduced from every 5 min |
| `lspci` / `lspci -vmm` | 5 minutes | Hardware info cached (doesn't change) |
| `journalctl --since 24h` | 1 hour | Login attempts count cached (92% reduction) |

### Increased journalctl Timeouts
Prevents timeout cascades under system load:

| Query Type | Before | After |
|------------|--------|-------|
| Short-term (3-10 min) | 3s | 10s |
| Medium-term (1 hour) | 5s | 15s |
| Long-term (24 hours) | 5s | 20s |

### Reduced Polling Frequency
- `TaskWatcher` interval raised from **2s → 5s** (60% fewer checks)

### GitHub Actions
- All workflow actions upgraded to **v6** for Node.js 24 compatibility
- Deprecation warnings eliminated in CI/CD

---

## 🧰 Scripts — Storage, Hardware and GPU/TPU Work

This release also consolidates significant work on the core ProxMenux scripts.

### Storage scripts
- **SMART scheduled tests** and improved interactive SMART test workflow with clearer progress feedback
- **Disk formatting** (`format-disk.sh`) rework with safer device selection and dialog flow
- **Disk passthrough** for VMs and CTs — updated device enumeration, serial-based identification, and cleaner teardown
- **NVMe controller addition for VMs** — improved controller type selection and slot detection
- **Import disk image** — smoother path validation and progress reporting
- **Disk & storage manual guide** refresh

### Hardware / GPU / TPU scripts
- **Coral TPU installer** updated for current kernels and udev rules (Proxmox VE 8 & VE 9)
- **NVIDIA installer** — cleaner driver installation, kernel header handling, and VM/LXC attachment flow
- **GPU mode switch** (direct and interactive variants) — safer switching between iGPU modes
- **Add GPU to VM / LXC** — unified selection dialogs and permission handling
- **Intel / AMD GPU tools** kept in sync with the new shared patterns
- **Hardware & graphics menu** restructured for consistency with the rest of ProxMenux


## 2026-03-14

### New version v1.1.9 — *Helper Scripts Catalog Rebuilt*

### Changed

- **Helper Scripts Menu — Full Catalog Rebuild**
  The Helper Scripts catalog has been completely rebuilt to adapt to the new data architecture of the [Community Scripts](https://community-scripts.github.io/ProxmoxVE/) project.

  The previous implementation relied on a `metadata.json` file that no longer exists in the upstream repository. The catalog now connects directly to the **PocketBase API** (`db.community-scripts.org`), which is the new official data source for the project.

  A new GitHub Actions workflow generates a local `helpers_cache.json` index that replaces the old metadata dependency. This new cache is richer, more structured, and includes:
  - Script type, slug, description, notes, and default credentials
  - OS variants per script (e.g. Debian, Alpine) — each shown as a separate selectable option in the menu
  - Direct GitHub URL and **Mirror URL** (`git.community-scripts.org`) for every script
  - Category names embedded directly in the cache — no external requests needed to build the menu
  - Additional metadata: default port, website, logo, update support, ARM availability

  Scripts that support multiple OS variants (e.g. Docker with Alpine and Debian) now correctly show **one entry per OS**, each with its own GitHub and Mirror download option — restoring the behavior that existed before the upstream migration.

---

### 🎖 Special Acknowledgment

This update would not have been possible without the openness and collaboration of the **Community Scripts** maintainers.

When the upstream metadata structure changed and broke the ProxMenux catalog, the maintainers responded quickly, explained the new architecture in detail, and provided all the information needed to rebuild the integration cleanly.

Special thanks to:

- **MickLeskCanbiZ ([@MickLesk](https://github.com/MickLesk))** — for documenting the new script path structure by type and slug, and for the clear and direct technical guidance.
- **Michel Roegl-Brunner ([@michelroegl-brunner](https://github.com/michelroegl-brunner))** — for explaining the new PocketBase collections structure (`script_scripts`, `script_categories`).

The Helper Scripts project is an extraordinary resource for the Proxmox community. The scripts belong entirely to their authors and maintainers — ProxMenux simply offers a guided way to discover and launch them. All credit goes to the community behind [community-scripts/ProxmoxVE](https://github.com/community-scripts/ProxmoxVE).

## 2025-09-18

### New version v1.1.8 — *ProxMenux Offline Mode*

![ProxMenux Offline](https://macrimi.github.io/ProxMenux/ProxMenux_offline.png)

---

### Added

- **Offline Execution Mode (no GitHub dependency)**  
  All ProxMenux core scripts now run **entirely locally**, without requiring live requests to GitHub (`raw.githubusercontent.com`).  
  This change provides:
  - Greater stability during execution
  - No interruptions due to network timeouts or regional GitHub blocks
  - Support for **offline or isolated environments**

  ⚠️ This update resolves recent issues where users in certain regions were unable to run scripts due to CDN or TLS filtering errors while downloading `.sh` files from GitHub raw URLs.

  **🎖 Special Acknowledgment: @cod378**  
  This offline conversion has been made possible thanks to the extraordinary work of **@cod378**,  
  who redesigned the entire internal logic of the installer and updater, refactored the file management system,  
  and implemented the new fully local execution workflow.  
  Without his collaboration, dedication, and technical contribution, this transformation would not have been possible.

- **ProxMenux Monitor v1.0.1**  
  This update brings a major leap in the **ProxMenux Monitor** interface.  
  New features and improvements:
  - `Proxy Support`: Access ProxMenux through reverse proxies with full functionality
  - `Authentication System`: Secure your dashboard with password protection
  - `Two-Factor Authentication (2FA)`: Optional TOTP support for enhanced security
  - `PCIe Link Speed Detection`: View NVMe connection speeds and detect performance bottlenecks
  - `Enhanced Storage Display`: Auto-formats disk sizes (GB → TB when appropriate)
  - `SATA/SAS Interface Info`: Detect and show storage type (SATA, SAS, NVMe, etc.)
  - `Health Monitoring System`: Built-in system health check with dismissible alerts
  - Improved rendering across browsers and better performance

- **Helper Scripts Menu (Mirror Support)**  
  The `Helper Scripts` menu now:
  - Detects **mirror URLs** and shows alternative download options when available
  - Lists available OS versions when a helper script is version-dependent (e.g. template installers)

---

### Fixed

- Minor fixes and refinements throughout the codebase to ensure full offline compatibility and a smoother user experience.



## 2025-09-04

### New version v1.1.7

### Added

- **ProxMenux Monitor**  
  Your new monitoring tool for Proxmox. Discover all the features that will help you manage and supervise your infrastructure efficiently.

  ProxMenux Monitor is designed to support future updates where **actions can be triggered without using the terminal**, and managed through a **user-friendly interface** accessible across multiple formats and devices.

  Access it at: **http://your-server-ip:8008**

  ![ProxMenux Monitor](https://macrimi.github.io/ProxMenux/monitor/welcome.png)
- **New Banner Removal Method**  
  A new function to disable the Proxmox subscription message with improved safety:
  - Creates a full backup before modifying any files
  - Shows a clear warning that breaking changes may occur with future GUI updates
  - If the GUI fails to load, the user can revert changes via SSH from the post-install menu using the **"Uninstall Options → Restore Banner"** tool

  Special thanks to **@eryonki** for providing the improved method.

---

### Improved

- **CORAL TPU Installer Updated for PVE 9**  
  The CORAL TPU driver installer now supports both **Proxmox VE 8 and VE 9**, ensuring compatibility with the latest kernels and udev rules.

- **Log2RAM Installation & Integration**  
  - Log2RAM installation is now idempotent and can be safely run multiple times.
  - Automatically adjusts `journald` configuration to align with the size and behavior of Log2RAM.
  - Ensures journaling is correctly tuned to avoid overflows or RAM exhaustion on low-memory systems.

- **Network Optimization Function (LXC + NFS)**  
  Improved to prevent “martian source” warnings in setups where **LXC containers share storage with VMs** over NFS within the same server.

- **APT Upgrade Progress**  
  When running full system upgrades via ProxMenux, a **real-time progress bar** is now displayed, giving the user clear visibility into the update process.

---

### Fixed

- Other small improvements and fixes to optimize runtime performance and eliminate minor bugs.



## 2025-01-10

### New version v1.1.6

![Shared Resources Menu](https://macrimi.github.io/ProxMenux/share/storage-share-menu.png)


### Added

- **New Menu: Mount and Share Manager**  
  Introduced a comprehensive new menu for managing shared resources between Proxmox host and LXC containers:

  **Host Configuration Options:**
  - **Configure NFS Shared on Host** - Add, view, and remove NFS shared resources on the Proxmox server with automatic export management
  - **Configure Samba Shared on Host** - Add, view, and remove Samba/CIFS shared resources on the Proxmox server with share configuration  
  - **Configure Local Shared on Host** - Create and manage local shared directories with proper permissions on the Proxmox host

  **LXC Integration Options:**
  - **Configure LXC Mount Points (Host ↔ Container)** - **Core feature** that enables mounting host directories into LXC containers with automatic permission handling. Includes the ability to **view existing mount points** for each container in a clear, organized way and **remove mount points** with proper verification that the process completed successfully. Especially optimized for **unprivileged containers** where UID/GID mapping is critical.
  - **Configure NFS Client in LXC** - Set up NFS client inside privileged containers
  - **Configure Samba Client in LXC** - Set up Samba client inside privileged containers  
  - **Configure NFS Server in LXC** - Install NFS server inside privileged containers
  - **Configure Samba Server in LXC** - Install Samba server inside privileged containers

  **Documentation & Support:**
  - **Help & Info (commands)** - Comprehensive guides with step-by-step manual instructions for all sharing scenarios

  The entire system is built around the **LXC Mount Points** functionality, which automatically detects filesystem types, handles permission mapping between host and container users, and provides seamless integration for both privileged and unprivileged containers.

---

### Improved

- **Log2RAM Auto-Detection Enhancement**  
  In the automatic post-install script, the Log2RAM installation function now prompts the user when automatic disk ssd/m2 detection fails.
  This ensures Log2RAM can still be installed on systems where automatic disk detection doesn't work properly.

---

### Fixed

- **Proxmox Update Repository Verification**  
  Fixed an issue in the Proxmox update function where empty repository source files would cause errors during conflict verification. The function now properly handles empty `/etc/apt/sources.list.d/` files without throwing false warnings.

  Thanks to **@JF_Car** for reporting this issue.

---

### Acknowledgments

Special thanks to **@JF_Car**, **@ghosthvj**, and **@jonatanc** for their testing, valuable feedback, and suggestions that helped refine the shared resources functionality and improve the overall user experience.



## 2025-08-20

### New version v1.1.5

### Added

- **New Script: Upgrade PVE 8 to PVE 9**  
  Added a full upgrade tool located under `Utilities and Tools`. It provides:
  1. **Automatic upgrade** from PVE 8 to 9
  2. **Interactive upgrade** with step-by-step confirmations
  3. **Check-only mode** using `check-pve8to9`
  4. **Manual instructions** shown in order for users who prefer to upgrade manually

- **New Tools in System Utilities**
  - [`s-tui`](https://github.com/amanusk/s-tui): Terminal-based CPU monitoring with graphs
  - [`intel-gpu-tools`](https://gitlab.freedesktop.org/drm/igt-gpu-tools): Useful for Intel GPU diagnostics

---

### Improved

- **APT Upgrade Handling**  
  The PVE upgrade function now blocks the process if any package prompts for manual confirmation. This avoids partial upgrades and ensures consistency.

- **Network Optimization (sysctl)**  
  - Obsolete kernel parameters removed (e.g., `tcp_tw_recycle`, `nf_conntrack_helper`) to prevent warnings in **Proxmox 9 / kernel 6.14**
  - Now generates only valid, up-to-date sysctl parameters

- **AMD CPU Patch Handling**  
  - Now applies correct `idle=nomwait` and KVM options (`ignore_msrs=1`, `report_ignored_msrs=0`)
  - Expected warning is now documented and safely handled for stability with Ryzen/EPYC

- **Timezone & NTP Fixes**  
  - Automatically detects timezone using public IP geolocation
  - Falls back to UTC if detection fails
  - Restarts Postfix after timezone set → resolves `/var/spool/postfix/etc/localtime` mismatch warning

- **Repository & Package Installer Logic**  
  - Now verifies that working repositories exist before installing any package
  - If none are available, adds a fallback **Debian stable** repository
  - Replaces deprecated `mlocate` with `plocate` (compatible with Debian 13 and Proxmox 9)

- **Improved Logs and User Feedback**  
  - Actions that fail now provide precise messages (instead of falsely marking as success)
  - Helps users clearly understand what's been applied or skipped



## 2025-08-06

### New version v1.1.4

### Added

- **Proxmox 9 Compatibility Preparation**  
  This version prepares **ProxMenux** for the upcoming **Proxmox VE 9**:
  - The function to add the official Proxmox repositories now supports the new `.sources` format used in Proxmox 9, while maintaining backward compatibility with Proxmox 8.
  - Banner removal is now optionally supported for Proxmox 9.

- **xshok-proxmox Detection**  
  Added a check to detect if the `xshok-proxmox` post-install script has already been executed.  
  If detected, a warning is shown to avoid conflicting adjustments:

  ```
  It appears that you have already executed the xshok-proxmox post-install script on this system.

  If you continue, some adjustments may be duplicated or conflict with those already made by xshok.

  Do you want to continue anyway?
  ```

---

### Improved

- **Banner Removal (Proxmox 8.4.9+)**  
  Updated the logic for removing the subscription banner in **Proxmox 8.4.9**, due to changes in `proxmoxlib.js`.

- **LXC Disk Passthrough (Persistent UUID)**  
  The function to add a physical disk to an LXC container now uses **UUID-based persistent paths**.  
  This ensures that disks remain correctly mounted, even if the `/dev/sdX` order changes due to new hardware.

  ```bash
  PERSISTENT_DISK=$(get_persistent_path "$DISK")
  if [[ "$PERSISTENT_DISK" != "$DISK" ]] ...
  ```

- **System Utilities Installer**  
  Now checks whether APT sources are available before installing selected tools.  
  If a new Proxmox installation has no active repos, it will **automatically add the default sources** to avoid installation failure.

- **IOMMU Activation on ZFS Systems**  
  The function that enables IOMMU for passthrough now verifies existing kernel parameters to avoid duplication if the user has already configured them manually.

---

### Fixed

- Minor code cleanup and improved runtime performance across several modules.



## 2025-07-20

### Changed

- **Subscription Banner Removal (Proxmox 8.4.5+)**  
  Improved the `remove_subscription_banner` function to ensure compatibility with Proxmox 8.4.5, where the banner removal method was failing after clean installations.

- **Improved Log2RAM Detection**  
  In both the automatic and customizable post-install scripts, the logic for Log2RAM installation has been improved.  
  Now it correctly detects if Log2RAM is already configured and avoids triggering errors or reconfiguration.

- **Optimized Figurine Installation**  
  The `install_figurine` function now avoids duplicating `.bashrc` entries if the customization for the root prompt already exists.


### Added

- **New Function: Persistent Network Interface Naming**  
  Added a new function `setup_persistent_network` to create stable network interface names using `.link` files based on MAC addresses.  
  This avoids unpredictable renaming (e.g., `enp2s0` becoming `enp3s0`) when hardware changes, PCI topology shifts, or passthrough configurations are applied.

  **Why use `.link` files?**  
  Because predictable interface names in `systemd` can change with hardware reordering or replacement. Using static `.link` files bound to MAC addresses ensures consistency, especially on systems with multiple NICs or passthrough setups.

  Special thanks to [@Andres_Eduardo_Rojas_Moya] for contributing the persistent  
  network naming function and for the original idea.

```bash
[Match]
MACAddress=XX:XX:XX:XX:XX:XX

[Link]
Name=eth0
```


## 2025-07-01

### New version v1.1.3

![Installer Menu](https://macrimi.github.io/ProxMenux/install/install.png)

- **Dual Installation Modes for ProxMenux**  
  The installer now offers two distinct modes:  
  1. **Lite version (no translations):** Only installs two official Debian packages (`dialog`, `jq`) to enable menus and JSON parsing. No files are written beyond the configuration directory.  
  2. **Full version (with translations):** Uses a virtual environment and allows selecting the interface language during installation.  

  When updating, if the user switches from full to lite, the old version will be **automatically removed** for a clean transition.

### Added

- **New Script: Automated Post-Installation Setup**  
  A new minimal post-install script that performs essential setup automatically:  
  - System upgrade and sync  
  - Remove enterprise banner  
  - Optimize APT, journald, logrotate, system limits  
  - Improve kernel panic handling, memory settings, entropy, network  
  - Add `.bashrc` tweaks and **Log2RAM auto-install** (if SSD/M.2 is detected)

- **New Function: Log2RAM Configuration**  
  Now available in both the customizable and automatic post-install scripts.  
  On systems with SSD/NVMe, Log2RAM is **enabled automatically** to preserve disk life.

- **New Menus:**
  - 🧰 **System Utilities Menu**  
    Lets users select and install useful CLI tools with proper command validation.
  - 🌐 **Network Configuration & Repair**  
    A new interactive menu for analyzing and repairing network interfaces.

### Improved

- **Post-Install Menu Logic**  
  Options are now grouped more logically for better usability.

- **VM Creation Menu**  
  Enhanced with improved CPU model support and custom options.

- **UUP Dump ISO Creator Script**  
  - Added option to **customize the temporary folder location**  
  - Fixed issue where entire temp folder was deleted instead of just contents  
    💡 Suggested by [@igrokit](https://github.com/igrokit)  
    [#17](https://github.com/MacRimi/ProxMenux/issues/17), [#11](https://github.com/MacRimi/ProxMenux/issues/11)

- **Physical Disk to LXC Script**  
  Now handles **XFS-formatted disks** correctly.  
  Thanks to [@antroxin](https://github.com/antroxin) for reporting and testing!

- **System Utilities Installer**  
  Rewritten to **verify command availability** after installation, ensuring tools work as expected.  
  🐛 Fix for [#18](https://github.com/MacRimi/ProxMenux/issues/18) by [@DST73](https://github.com/DST73)

### Fixed

- **Enable IOMMU on ZFS**  
  The detection and configuration for enabling IOMMU on ZFS-based systems is now fully functional.  
  🐛 Fix for [#15](https://github.com/MacRimi/ProxMenux/issues/15) by [@troponaut](https://github.com/troponaut)

### Other

- Performance and code cleanup improvements across several modules.



## 2025-06-06

### Added

- **New Menu: Proxmox PVE Helper Scripts**  
  Officially introduced the new **Proxmox PVE Helper Scripts** menu, replacing the previous: Esenciales Proxmox.  
  This new menu includes:
  - Script search by name in real time
  - Category-based browsing

  It’s a cleaner, faster, and more functional way to access community scripts in Proxmox.

  ![Helper Scripts Menu](https://macrimi.github.io/ProxMenux/menu-helpers-script.png)


- **New CPU Models in VM Creation**  
  The CPU selection menu in VM creation has been greatly expanded to support advanced QEMU and x86-64 CPU profiles.  
  This allows better compatibility with modern guest systems and fine-tuning performance for specific workloads, including nested virtualization and hardware-assisted features.


  ![CPU Config](https://macrimi.github.io/ProxMenux/vm/config-cpu.png)

  Thanks to **@Nida Légé (Nidouille)** for suggesting this enhancement.


- **Support for `.raw` Disk Images**  
  The disk import tool for VMs now supports `.raw` files, in addition to `.img`, `.qcow2`, and `.vmdk`.  
  This improves compatibility when working with disk exports from other hypervisors or backup tools.

  💡 Suggested by **@guilloking** in [GitHub Issue #5](https://github.com/MacRimi/ProxMenux/issues/5)


- **Locale Detection in Language Skipping**  
  The function that disables extra APT languages now includes:
  - Automatic locale detection (`LANG`)
  - Auto-generation of `en_US.UTF-8` if none is found
  - Prevents warnings during script execution due to undefined locale


### Improved

- **APT Language Skipping Logic**  
  Improved locale handling ensures system compatibility before disabling translations:
  ```bash
  if ! locale -a | grep -qi "^${default_locale//-/_}$"; then
      echo "$default_locale UTF-8" >> /etc/locale.gen
      locale-gen "$default_locale"
  fi
  ```

- **System Update Speed**  
  Post-install system upgrades are now faster:  
  - The upgrade process (`dist-upgrade`) is separated from container template index updates.
  - Index refresh is now an optional feature selected in the script.



## 2025-05-27

### Fixed
- **Kali Linux ISO URL Updated**  
  Fixed the incorrect download URL for Kali Linux ISO in the Linux installer module. The new correct path is:  
  ```
  https://cdimage.kali.org/kali-2025.1c/kali-linux-2025.1c-installer-amd64.iso
  ```

### Improved
- **Faster Dialog Menu Transitions**  
  Improved UI responsiveness across all interactive menus by replacing `whiptail` with `dialog`, offering faster transitions and smoother navigation.

- **Coral USB Support in LXC**  
  Improved the logic for configuring Coral USB TPU passthrough into LXC containers:
  - Refactored configuration into modular blocks with better structure and inline comments.
  - Clear separation of Coral USB (`/dev/coral`) and Coral M.2 (`/dev/apex_0`) logic.
  - Maintains backward compatibility with existing LXC configurations.
  - Introduced persistent Coral USB passthrough using a udev rule:
    ```bash
    # Create udev rule for Coral USB
    SUBSYSTEM=="usb", ATTRS{idVendor}=="18d1", ATTRS{idProduct}=="9302", MODE="0666", TAG+="uaccess", SYMLINK+="coral"
    
    # Map /dev/coral if it exists
    if [ -e /dev/coral ]; then
        echo "lxc.mount.entry: /dev/coral dev/coral none bind,optional,create=file" >> "$CONFIG_FILE"
    fi
    ```
  - Special thanks to **@Blaspt** for validating the persistent Coral USB passthrough and suggesting the use of `/dev/coral` symbolic link.


### Added
- **Persistent Coral USB Passthrough Support**  
  Added udev rule support for Coral USB devices to persistently map them as `/dev/coral`, enabling consistent passthrough across reboots. This path is automatically detected and mapped in the container configuration.

- **RSS Feed Integration**  
  Added support for generating an RSS feed for the changelog, allowing users to stay informed of updates through news clients.

- **Release Service Automation**  
  Implemented a new release management service to automate publishing and tagging of versions, starting with version **v1.1.2**.


## 2025-05-13

### Fixed

- **Startup Fix on Newer Proxmox Versions**\
  Fixed an issue where some recent Proxmox installations lacked the `/usr/local/bin` directory, causing errors when installing the execution menu. The script now creates the directory if it does not exist before downloading the main menu.\
  Thanks to **@danielmateos** for detecting and reporting this issue.

### Improved

- **Updated Lynis Installation Logic in Post-Install Settings**\
  The `install_lynis()` function was improved to always install the **latest version** of Lynis by cloning the official GitHub repository:
  ```
  https://github.com/CISOfy/lynis.git
  ```
  The installation process now ensures the latest version is always fetched and linked properly within the system path.

  Thanks to **@Kamunhas** for reporting this enhancement opportunity.

- **Balanced Memory Optimization for Low-Memory Systems**  
  Improved the default memory settings to better support systems with limited RAM. The previous configuration could prevent low-spec servers from booting. Now, a more balanced set of kernel parameters is used, and memory compaction is enabled if supported by the system.

  ```bash
  cat <<EOF | sudo tee /etc/sysctl.d/99-memory.conf
  # Balanced Memory Optimization
  vm.swappiness = 10
  vm.dirty_ratio = 15
  vm.dirty_background_ratio = 5
  vm.overcommit_memory = 1
  vm.max_map_count = 65530
  EOF

  # Enable memory compaction if supported by the system
  if [ -f /proc/sys/vm/compaction_proactiveness ]; then
    echo "vm.compaction_proactiveness = 20" | sudo tee -a /etc/sysctl.d/99-memory.conf
  fi

  # Apply settings
  sudo sysctl -p /etc/sysctl.d/99-memory.conf
  ```

  These values help maintain responsiveness and system stability even under constrained memory conditions.

  Thanks to **@chesspeto** for pointing out this issue and helping refine the optimization.


## 2025-05-04

### Added
- **Interactive Help & Info Menu**  
  Added a new script called `Help and Info`, which provides an interactive command reference menu for Proxmox VE through a dialog-based interface.  
  This tool offers users a quick way to browse and copy useful commands for managing and maintaining their Proxmox server, all in one centralized location.

  ![Help and Info Menu](https://macrimi.github.io/ProxMenux/help/help-info-menu.png)

  *Figure 1: Help and Info interactive command reference menu.*

- **Uninstaller for Post-Install Utilities**  
  A new script has been added to the **Post-Installation** menu, allowing users to uninstall utilities or packages that were previously installed through the post-install script.

### Improved
- **Utility Selection Menu in Post-Installation Script**  
  The `Install Common System Utilities` section now includes a menu where users can choose which utilities to install, instead of installing all by default. This gives more control over what gets added to the system.

- **Old PV Header Detection and Auto-Fix**  
  After updating the system, the post-update script now includes a security check for physical disks with outdated LVM PV (Physical Volume) headers.  
  This issue can occur when virtual machines have passthrough access to disks and unintentionally modify volume metadata. The script now detects and automatically updates these headers.  
  If any error occurs during the process, a warning is shown to the user.

- **Faster Translations in Menus**  
  Several post-installation menus with auto-translations have been optimized to reduce loading times and improve user experience.


## 2025-04-14

### Added
- **New Script: Disk Passthrough to a CT**
Introduced a new script that enables assigning a dedicated physical disk to a container (CT) in Proxmox VE.
This utility lists available physical disks (excluding system and mounted disks), allows the user to select a container and one disk, and then formats or reuses the disk before mounting it inside the CT at a specified path.
It supports detection of existing filesystems and ensures permissions are properly configured. Ideal for use cases such as Samba, Nextcloud, or video surveillance containers.

### Improved  
- Visual Identification of Disks for Passthrough to VMs
Enhanced the disk detection logic in the Disk Passthrough to a VM script by including visual indicators and metadata.
Disks now display tags like ⚠ In use, ⚠ RAID, ⚠ LVM, or ⚠ ZFS, making it easier to recognize their current status at a glance. This helps prevent selection mistakes and improves clarity for the user.

## 2025-03-24  
### Improved  
- Improved the logic for detecting physical disks in the **Disk Passthrough to a VM** script. Previously, the script would display disks that were already mounted in the system on some setups. This update ensures that only unmounted disks are shown in Proxmox, preventing confusion and potential conflicts.  

- This improvement ensures that disks already mounted or assigned to other VMs are excluded from the list of available disks, providing a more accurate and reliable selection process.

## [1.1.1] - 2025-03-21
### Improved
- Improved the logic of the post-install script to prevent overwriting or adding duplicate settings if similar settings are already configured by the user.
- Added a warning note to the documentation explaining that using different post-installation scripts is not recommended to avoid conflicts and duplicated settings.

### Added
- **Create Synology DSM VM**:  
  A new script that creates a VM to install Synology DSM. The script automates the process of downloading three different loaders with the option to use a custom loader provided by the user from the local storage options.  
  Additionally, it allows the use of both virtual and physical disks, which are automatically assigned by the script.  

  ![VM description](https://macrimi.github.io/ProxMenux/vm/synology/dsm_desc.png)
  
  *Figure 1: Synology DSM VM setup overview.*

- **New VM Creation Menu**:  
  A new menu has been created to enable VM creation from templates or custom scripts.

- **Main Menu Update**:  
  Added a new entry to the main menu for accessing the VM creation menu from templates or scripts.

## 2025-03-06
### Added
- Completed the web documentation section to expand information on updated scripts.

## [1.1.0] - 2025-03-04
### Added
- Created a customizable post-install script for Proxmox with 10 sections and 35 different selectable options.

## [1.0.7] - 2025-02-17
### Added
- Created a menu with essential scripts from the Proxmox VE Helper-Scripts community.

## [1.0.6] - 2025-02-10
### Added
- Added real-time translation support using Google Translate.
- Modified existing scripts to support multiple languages.
- Updated installation script to install and configure:
  - `jq` (for handling JSON data)
  - Python 3 and virtual environment (required for translations)
  - Google Translate (`googletrans`) (for multi-language support)
- Introduced support for the following languages:
  - English
  - Spanish
  - French
  - German
  - Italian
  - Portuguese
- Created a utility script for auxiliary functions that support the execution of menus and scripts.

## [1.0.5] - 2025-01-31
### Added
- Added the **Repair Network** script, which includes:
  - Verify Network
  - Show IP Information
- Created the **Network Menu** to manage network-related functions.

## [1.0.4] - 2025-01-20
### Added
- Created a script to add a passthrough disk to a VM.
- Created the **Storage Menu** to manage storage-related functions.

## [1.0.3] - 2025-01-13
### Added
- Created a script to import disk images into a VM.

## [1.0.2] - 2025-01-09
### Modified
- Updated the **Coral TPU configuration script** to:
  - Also include Intel iGPU setup.
  - Install GPU drivers for video surveillance applications to support VAAPI and QuickSync.
- Added a function to **uninstall ProxMenux**.

## [1.0.1] - 2025-01-03
### Added
- Created a script to add **Coral TPU support in an LXC** for use in video surveillance programs.

## [1.0.0] - 2024-12-18
### Added
- Initial release of **ProxMenux**.
- Created a script to add **Coral TPU drivers** to Proxmox.
