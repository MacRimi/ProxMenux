# ProxMenux Monitor

A modern, responsive dashboard for monitoring Proxmox VE systems built with Next.js and React.

---

## Table of Contents

- [Overview](#overview)
- [Features](#features)
- [Technology Stack](#technology-stack)
- [Installation](#installation)
- [Console Monitor (TUI)](#console-monitor-tui)
- [Authentication & Security](#authentication--security)
  - [Setup Authentication](#setup-authentication)
  - [Two-Factor Authentication (2FA)](#two-factor-authentication-2fa)
  - [Security Best Practices for API Tokens](#security-best-practices-for-api-tokens)
- [API Documentation](#api-documentation)
  - [API Authentication](#api-authentication)
  - [Generating API Tokens](#generating-api-tokens)
  - [Available Endpoints](#available-endpoints)
- [Integration Examples](#integration-examples)
  - [External OCI build reports](#external-oci-build-reports)
  - [Homepage Integration](#homepage-integration)
  - [Home Assistant Integration](#home-assistant-integration)
- [License](#license)

---

## Overview

**ProxMenux Monitor** is a comprehensive, real-time monitoring dashboard for Proxmox VE environments. Built with modern web technologies, it provides an intuitive interface to monitor system resources, virtual machines, containers, storage, network traffic, backups, health status and system logs — all from a single browser tab.

The application runs as a standalone AppImage on your Proxmox server and serves a web interface accessible from any device on your network.

**Full documentation:** [proxmenux.com/en/docs/monitor](https://proxmenux.com/en/docs/monitor) — per-feature walkthroughs, API reference and integration guides.


## Screenshots

A tour of the Monitor's main areas. See the [public documentation](https://proxmenux.com/en/docs/monitor) for the full walkthrough.

### Dashboard overview

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/dashboard-home.png" alt="Dashboard home" width="900"/>
  <br/>
  <em>Real-time CPU, memory, temperature, storage and network activity on one glance-optimised page.</em>
</p>

### Backup & Restore

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/images/docs/backup-restore/scheduled-backup-monitor.png" alt="Scheduled backup jobs" width="900"/>
  <br/>
  <em>Integrated host backup & restore — Local, PBS or Borg destinations; own timer or attached to a PVE vzdump job with live-inherited retention; PBS encryption with paired recovery blobs; direction-aware cross-kernel restore.</em>
</p>

### Storage & SMART

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/storage-top-row.png" alt="Storage top row" width="900"/>
  <br/>
  <em>Per-disk cards with capacity palette shared across Storage and Backups. USB-NVMe enclosures (ASMedia / JMicron / Realtek) show the drive's real identity and temperature, not the bridge.</em>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/disk-modal-smart.png" alt="Disk SMART modal" width="900"/>
  <br/>
  <em>Per-disk detail modal — SMART attributes, temperature history, observations and downloadable PDF report.</em>
</p>

### Network — live topology

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/network-flow-overview.png" alt="Network Flow diagram" width="900"/>
  <br/>
  <em>Network Flow — live view of NICs → host → bridges → guests with animated rx / tx pulses on every link. Bridges without active guests are hidden.</em>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/network-latency-historical.png" alt="Network latency historical" width="900"/>
  <br/>
  <em>Latency modal — historical view and real-time ping test against Gateway / Cloudflare / Google, with a downloadable PDF report.</em>
</p>

### Virtual machines & LXCs

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/vms-top-row.png" alt="VMs & LXCs overview" width="900"/>
  <br/>
  <em>Inventory of running VMs and containers with resource usage and per-guest controls.</em>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/vms-modal-status.png" alt="VM detail modal — status" width="900"/>
  <br/>
  <em>Per-guest modal with status, backups, mounts and (for LXC) apt / apk / community-scripts update inventory.</em>
</p>

### Health Monitor

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/health-monitor.png" alt="Health Monitor" width="900"/>
  <br/>
  <em>Ten categories of proactive health checks with hysteresis, per-error dismiss (24 h / 7 d / permanent) and an Active Suppressions panel to revoke.</em>
</p>

### System overview — top processes

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/system-overview-top-processes.png" alt="Top processes" width="900"/>
  <br/>
  <em>Per-process CPU / memory / I/O sorted by consumer, with a click-through detail modal.</em>
</p>

### Mobile

<p align="center">
  <img src="https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/mobile-home.png" alt="Mobile responsive layout" width="360"/>
  <br/>
  <em>Fully responsive — every panel adapts to phone and tablet layouts.</em>
</p>


---

## Features

- **Host Backup & Restore** — integrated section covering Local, PBS and Borg destinations; schedule with a systemd timer or attach to an existing PVE vzdump job; PBS encryption with paired recovery blobs; direction-aware cross-kernel restore with kernel-agnostic hydration (IOMMU / VFIO / GRUB), cascade-safe package replay, and NIC auto-remap by MAC after a motherboard swap
- **System Overview** — real-time CPU / memory / temperature / uptime with a per-process drill-down (Top Processes view) and click-through detail modal
- **Storage & SMART** — per-disk cards in a responsive grid; temperature history, SMART attributes and a downloadable PDF SMART report per drive. USB-NVMe bridges (ASMedia / JMicron / Realtek) show the real drive's identity and temperature instead of the enclosure's
- **Network** — live topology (Network Flow) with animated rx / tx pulses, per-interface RRD charts, latency modal against Gateway / Cloudflare / Google with a downloadable PDF report
- **Virtual Machines & LXCs** — inventory, per-guest metrics and controls, per-LXC update inventory (apt / apk / community-scripts), backup state, mount inspection
- **Hardware** — CPU / GPU / PCIe / disks / NICs, with correct SSD vs HDD classification even behind USB-SATA bridges
- **System Logs** — journalctl with severity / since / free-text filters and a download-as-text action
- **Health Monitor** — ten categories of proactive checks with hysteresis and configurable thresholds; per-error dismiss (24 h / 7 d / permanent) and an Active Suppressions panel to revoke
- **Notifications** — five channels (Telegram, Discord, Gotify, Email, Apprise for ~80 endpoints), per-event toggles, Quiet Hours, Daily Digest, optional AI enrichment (Groq / OpenAI / Ollama / Gemini / Anthropic / OpenRouter)
- **Authentication & 2FA** — optional password protection with TOTP-based two-factor authentication and long-lived API tokens (365 days) for integrations
- **RESTful API** — complete access with JWT auth; ready-made recipes for Homepage, Home Assistant and custom dashboards; Prometheus scrape endpoint
- **Reports (PDF)** — SMART report per-disk and Network Latency report per-target, ready to send to a vendor or an ISP
- **Dark / Light Theme** — Proxmox-inspired palette with live switch
- **Responsive Design** — desktop, tablet and mobile layouts
- **Release Notes** — automatic notification of new features on each Monitor upgrade

### VM and LXC audit profile

Select **VM and LXC audit** in **Audit & Report** to focus on guest settings. A normal run uses Proxmox metadata. To include internal readings, an administrator must select **Assess with LXC checks** or **Assess with VM checks** and choose the targets again for every run. Findings use the existing accepted-risk register.

### Read-only VM checks

In **Audit & Report**, administrators can choose **Assess with VM checks** for one full, diagnostic or VM and LXC assessment. Select up to eight running Linux VMs with the QEMU guest agent enabled. Opening the list reads only local configuration and process metadata. Cancelling leaves the guests untouched.

Only the selected VMs receive a fixed `/bin/cat /etc/os-release` request through the agent. The Monitor checks Debian and Ubuntu against the host’s `distro-info-data` calendar and flags standard support ending within 90 days or already ended. Extended support is outside this check. A missing calendar, an unsupported distribution, an unavailable agent or a changed VM instance leaves the result unverified. If a VM restarted, select it again in a new assessment.

A separate fixed `systemctl show` request checks for failed system services on each selected Linux VM. The same snapshot also flags a service waiting for an automatic restart after a failure when systemd has recorded at least three automatic restarts. A high count alone is insufficient. Missing counters keep the retry check unverified unless another service meets the threshold. Service names and raw output are not stored. Missing systemd, failed requests and incomplete output leave the service check unverified.

For each selected VM, a separate unchecked option reads an existing `/var/log/lynis-report.dat` for this assessment. The same fixed Perl reader as in LXC returns only the report timestamp, hardening index and warning count. The VM needs Perl, and missing Perl or an unreadable report leaves the result unverified. If all selected reports are absent, this check is omitted. Neither this option nor the separate host scan starts Lynis in a VM.

On a Debian or Ubuntu VM, **Check the global SSH root login policy** is a separate, one-run choice. A fixed Perl reader under GNU `timeout` checks the OpenSSH server package with `dpkg-query` and reads the global `PermitRootLogin` setting with `sshd -T`. Only the category returns to Monitor. A failed read leaves the check unverified. On Ubuntu with socket activation this can happen before the first SSH connection starts the service. The check neither attempts a login nor determines whether one would succeed.

On Debian and Ubuntu VMs, tick **Count SSH authentication failure messages** separately for each VM you want to check. The option starts unchecked on every assessment. A fixed reader inside the VM uses Perl, GNU `timeout` and `journalctl` to count failure messages in up to 200 of the latest entries tagged as OpenSSH during the current boot, going back at most 24 hours. Only counts return to the Monitor. The journal text, usernames and addresses stay in the VM.

An empty or unreadable sample leaves the result unverified. A further entry marks the sample as partial. Any failure messages found in that sample are reported as an observation. A partial sample with no matches remains unverified. The tags cannot establish the source of a message or prove an attack.

### VM tools in Audit & Report

Signed-in administrators can select a running Debian or Ubuntu VM with systemd and the QEMU guest agent. Listing targets reads local metadata only. **Check status** inspects Fail2ban, bans by jail and the installed Lynis units. Live addresses stay out of the audit report. For multiple VMs, inspect the selection and confirm the eligible machines before installing and enabling Fail2ban. Keep console access available because the rules may block your connection.

`POST /api/audit/vm-tools` accepts a single `target` (VMID and current identity), an `action` and a boolean `confirm`. Use false for `inspect` and true for `install` (Fail2ban), `scan` (installed Lynis service), `enable` or `disable` (Lynis timer). A submitted job may still fail. Refresh before retrying. If a VM restarts, reopen VM tools to select its new instance. These operations are separate from read-only assessments.

## Technology Stack

- **Frontend**: Next.js 15, React 19, TypeScript
- **Styling**: Tailwind CSS v4 with custom Proxmox-inspired theme
- **Charts**: Recharts for data visualization
- **UI Components**: Radix UI primitives with shadcn/ui
- **Backend**: Flask (Python) server for system data collection
- **Packaging**: AppImage for easy distribution and deployment

## Installation

**ProxMenux Monitor is integrated into [ProxMenux](https://proxmenux.com) and comes enabled by default.** No manual installation is required if you're using ProxMenux.

The monitor automatically starts when ProxMenux is installed and runs as a systemd service on your Proxmox server.

### Accessing the Dashboard

You can access ProxMenux Monitor in two ways:

1. **Direct Access**: `http://your-proxmox-ip:8008`
2. **Via Proxy** (Recommended): `https://your-domain.com/proxmenux-monitor/`

**Note**: All API endpoints work seamlessly with both direct access and proxy configurations. When using a reverse proxy, the application automatically detects and adapts to the proxied environment.

### Proxy Configuration

ProxMenux Monitor includes built-in support for reverse proxy configurations. If you're using Nginx, Caddy, or Traefik, the application will automatically:

- Detect the proxy headers (`X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`)
- Adjust API endpoints to work correctly through the proxy
- Maintain full functionality for all features including authentication and API access

## Console Monitor (TUI)

A read-only text dashboard for the node's physical console or any root shell. It shows the node and cluster state: CPU, memory, network, disks, quorum and coverage, the top guests by CPU and memory, and a guest table. On an installed node, run `proxmenux-console` as root.

```bash
./ProxMenux-<version>.AppImage --tui                  # interactive
./ProxMenux-<version>.AppImage --tui --once           # render one frame and exit
./ProxMenux-<version>.AppImage --tui --glyphs ascii   # acs | unicode | ascii
```

It reads the snapshot that the Monitor writes to `/run/proxmenux-monitor/console.json` (readable by root only) while a console is open, from Proxmox's own status files in `/etc/pve` and the node history kept by `rrdcached`. Neither the console nor the Monitor runs `pvesh` for it, and nothing in the configuration changes. It needs Proxmox VE; on Proxmox Backup Server it exits with a message.

| Key | Action |
|---|---|
| `q` | Quit |
| `Tab` | Switch between Node and Cluster views |
| `r` | Refresh now |
| `a` | Cycle glyph set (`acs` → `ascii` → `unicode`) |
| `c` / `m` | Sort the guest table by CPU or memory (Cluster view) |

The text is sanitized before it is drawn, so guest names and tags cannot inject terminal escape sequences. Labels follow the language set in ProxMenux.



## Authentication & Security

ProxMenux Monitor includes an optional authentication system to protect your dashboard with a password and two-factor authentication.

### Setup Authentication

On first launch, you'll be presented with three options:

1. **Set up authentication** - Create a username and password to protect your dashboard
2. **Enable 2FA** - Add TOTP-based two-factor authentication for enhanced security
3. **Skip** - Continue without authentication (not recommended for production environments)

![Authentication Setup](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/auth-setup.png)

### Two-Factor Authentication (2FA)

After setting up your password, you can enable 2FA using any TOTP authenticator app (Google Authenticator, Authy, 1Password, etc.):

1. Navigate to **Settings > Authentication**
2. Click **Enable 2FA**
3. Scan the QR code with your authenticator app
4. Enter the 6-digit code to verify
5. Save your backup codes in a secure location

![2FA Setup](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/2fa-setup.png)

### Embedding in Trusted Iframes

By default, ProxMenux Monitor blocks embedding in iframes with `frame-ancestors 'none'` and `X-Frame-Options: DENY`.

If you run a trusted local portal or monitoring page and need to embed the Monitor, set `PROXMENUX_ALLOWED_FRAME_ANCESTORS` to the exact parent origins that may frame it:

```bash
PROXMENUX_ALLOWED_FRAME_ANCESTORS="https://portal.example.com http://raspberrypi.local:8080"
```

Only exact `http://` or `https://` origins are accepted. Paths, wildcards, broad schemes, credentials, and malformed values are ignored. When this setting is present, the Monitor sends a matching CSP `frame-ancestors` allowlist and omits `X-Frame-Options`, because that legacy header cannot express multiple allowed parents.

`ALLOWED_FRAME_ANCESTORS` is also accepted as a compatibility alias when `PROXMENUX_ALLOWED_FRAME_ANCESTORS` is not set.

### Security Best Practices for API Tokens

**IMPORTANT**: Never hardcode your API tokens directly in configuration files or scripts. Instead, use environment variables or secrets management.

**Option 1: Environment Variables**

Store your token in an environment variable:

```bash
# Linux/macOS - Add to ~/.bashrc or ~/.zshrc
export PROXMENUX_API_TOKEN="your_actual_token_here"

# Windows PowerShell - Add to profile
$env:PROXMENUX_API_TOKEN = "your_actual_token_here"
```

Then reference it in your scripts:

```bash
# Linux/macOS
curl -H "Authorization: Bearer $PROXMENUX_API_TOKEN" \
  http://your-proxmox-ip:8008/api/system

# Windows PowerShell
curl -H "Authorization: Bearer $env:PROXMENUX_API_TOKEN" `
  http://your-proxmox-ip:8008/api/system
```

**Option 2: Secrets File**

Create a dedicated secrets file (make sure to add it to `.gitignore`):

```bash
# Create secrets file
echo "PROXMENUX_API_TOKEN=your_actual_token_here" > ~/.proxmenux_secrets

# Secure the file (Linux/macOS only)
chmod 600 ~/.proxmenux_secrets

# Load in your script
source ~/.proxmenux_secrets
```

**Option 3: Homepage Secrets (Recommended)**

Homepage supports secrets management. Create a `secrets.yaml` file:

```yaml
# secrets.yaml (add to .gitignore!)
proxmenux_token: "your_actual_token_here"
```

Then reference it in your `services.yaml`:

```yaml
- ProxMenux Monitor:
    widget:
      type: customapi
      url: http://proxmox.example.tld:8008/api/system
      headers:
        Authorization: Bearer {{HOMEPAGE_VAR_PROXMENUX_TOKEN}}
```

**Option 4: Home Assistant Secrets**

Home Assistant has built-in secrets support. Edit `secrets.yaml`:

```yaml
# secrets.yaml
proxmenux_api_token: "your_actual_token_here"
```

Then reference it in `configuration.yaml`:

```yaml
sensor:
  - platform: rest
    name: ProxMenux CPU
    resource: http://proxmox.example.tld:8008/api/system
    headers:
      Authorization: !secret proxmenux_api_token
```

**Token Security Checklist:**
- ✅ Store tokens in environment variables or secrets files
- ✅ Add secrets files to `.gitignore`
- ✅ Set proper file permissions (chmod 600 on Linux/macOS)
- ✅ Rotate tokens periodically (every 3-6 months)
- ✅ Use different tokens for different integrations
- ✅ Delete tokens you no longer use
- ❌ Never commit tokens to version control
- ❌ Never share tokens in screenshots or logs
- ❌ Never hardcode tokens in configuration files

---

## API Documentation

ProxMenux Monitor provides a comprehensive RESTful API for integrating with external services like Homepage, Home Assistant, or custom dashboards.

### API Authentication

When authentication is enabled on ProxMenux Monitor, all API endpoints (except `/api/health` and `/api/auth/*`) require a valid JWT token in the `Authorization` header.

### API Endpoint Base URL

**Direct Access:**
```
http://your-proxmox-ip:8008/api/
```

**Via Proxy:**
```
https://your-domain.com/proxmenux-monitor/api/
```

**Note**: All API examples in this documentation work with both direct and proxied URLs. Simply replace the base URL with your preferred access method.

### Generating API Tokens

To use the API with authentication enabled, you need to generate a long-lived API token.

#### Option 1: Generate via Web Panel (Recommended)

The easiest way to generate an API token is through the ProxMenux Monitor web interface:

1. Navigate to **Settings** tab in the dashboard
2. Scroll to the **API Access Tokens** section
3. Enter your password
4. If 2FA is enabled, enter your 6-digit code
5. Provide a name for the token (e.g., "Homepage Integration")
6. Click **Generate Token**
7. Copy the token immediately - it will not be shown again

![Generate API Token](https://raw.githubusercontent.com/MacRimi/ProxMenux/main/web/public/monitor/api-tokens.png)

The token will be valid for **365 days** (1 year) and can be used for integrations with Homepage, Home Assistant, or any custom application.

#### Option 2: Generate via API Call

For advanced users or automation, you can generate tokens programmatically:

```bash
curl -X POST http://your-proxmox-ip:8008/api/auth/generate-api-token \
  -H "Content-Type: application/json" \
  -d '{
    "username": "your-username",
    "password": "your-password",
    "totp_token": "123456",
    "token_name": "Homepage Integration"
  }'
```

**Response:**
```json
{
  "success": true,
  "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_name": "Homepage Integration",
  "expires_in": "365 days",
  "message": "API token generated successfully. Store this token securely, it will not be shown again."
}
```

**Notes:**
- If 2FA is enabled, include the `totp_token` field with your 6-digit code
- If 2FA is not enabled, omit the `totp_token` field
- The token is valid for **365 days** (1 year)
- Store the token securely - it cannot be retrieved again

#### Option 3: Generate via cURL (without 2FA)

```bash
# Without 2FA
curl -X POST http://your-proxmox-ip:8008/api/auth/generate-api-token \
  -H "Content-Type: application/json" \
  -d '{"username":"pedro","password":"your-password","token_name":"Homepage"}'
```

### Using API Tokens

Once you have your API token, include it in the `Authorization` header of all API requests:

```bash
curl -H "Authorization: Bearer YOUR_API_TOKEN_HERE" \
  http://your-proxmox-ip:8008/api/system
```

---

### Available Endpoints

Below is a complete list of all API endpoints with descriptions and example responses.

#### System & Metrics

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/system` | GET | Yes | Complete system information (CPU, memory, temperature, uptime) |
| `/api/system-info` | GET | No (health status only) | Lightweight system info for header (hostname, uptime, health); without a token, only the health status |
| `/api/node/metrics` | GET | Yes | Historical metrics data (RRD) for CPU, memory, disk I/O |
| `/api/prometheus` | GET | Yes | Export metrics in Prometheus format |

**Example `/api/system` Response:**
```json
{
  "hostname": "pve",
  "cpu_usage": 15.2,
  "memory_usage": 45.8,
  "temperature": 42.5,
  "uptime": 345600,
  "kernel": "6.2.16-3-pve",
  "pve_version": "8.0.3"
}
```

#### Storage

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/storage` | GET | Yes | Complete storage information with SMART data |
| `/api/storage/summary` | GET | Yes | Optimized storage summary (without SMART) |
| `/api/proxmox-storage` | GET | Yes | Proxmox storage pools information |
| `/api/backups` | GET | Yes | List of all backup files |
| `/api/backups?scope=guests` | GET | Yes | VM and LXC backups visible from this node. When `incomplete` is true, counts or sizes may be partial even if the list is empty. |

**Example `/api/storage/summary` Response:**
```json
{
  "total_capacity": 1431894917120,
  "used_space": 197414092800,
  "free_space": 1234480824320,
  "usage_percentage": 13.8,
  "disks": [
    {
      "device": "/dev/sda",
      "model": "Samsung SSD 970",
      "size": "476.94 GB",
      "type": "SSD"
    }
  ]
}
```

#### Network

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/network` | GET | Yes | Complete network information for all interfaces |
| `/api/network/summary` | GET | Yes | Optimized network summary |
| `/api/network/<interface>/metrics` | GET | Yes | Historical metrics (RRD) for specific interface |

**Example `/api/network/summary` Response:**
```json
{
  "interfaces": [
    {
      "name": "vmbr0",
      "ip": "192.168.1.100",
      "state": "up",
      "rx_bytes": 1234567890,
      "tx_bytes": 987654321
    }
  ]
}
```

#### Virtual Machines & Containers

**VM package checks**

The Monitor runs `apt list --upgradable` through the standard QEMU Guest Agent on
local Debian and Ubuntu VMs. It uses the package lists already on disk. It never
starts a VM, runs `apt update` or installs packages. Scheduled checks are off by
default.

**Checking a VM**

Sign in as an administrator, open **VMs & LXCs**, select a VM and open
**Updates**. Click **Check updates** for a one-off check. The tab shows the
installed and candidate versions and marks security updates. Opening the tab
or the inventory only reads cached data.

Turn on **Scheduled VM update checks** to save results and include this VM in
the inventory's update counts and **Updates** filter. Turning it off clears the
saved result, even if the VM is stopped. With scheduling off, a one-off result
stays in the open tab.

**Notifications**

On each channel you want to use, enable **VM package updates available** under
**VM / CT**. It's off by default. Only scheduled checks send notifications.

Each node sends one summary for VMs with new or changed updates. The totals
include all affected VMs. The message lists up to 25 VM IDs with package and
security counts and flags unreliable package lists. Package names and guest
output stay on the node.

**API**

Sign in as an administrator and use `/api/qemu/<vmid>/updates`. Start with a
`GET` and copy the returned `instance` into the request body where shown below.

| Method | JSON body | Action |
|---|---|---|
| GET | None | Read `enabled`, `instance` and the cached `update_check` without calling the guest agent. |
| POST | `{"check":true,"instance":"<instance>"}` | Check now. Save the result only if scheduled checks are enabled. |
| PUT | `{"enabled":true,"instance":"<instance>"}` | Enable scheduled checks for this VM. |
| PUT | `{"enabled":false}` | Disable checks and drop the cached result. Works on stopped VMs too. |

Enabling checks requires a running VM with a VM generation ID or SMBIOS UUID.
A snapshot rollback keeps the choice.
After a restart, repeat the `GET` to pick up the new `instance`. If you replace
a VM and reuse its VMID, enable checks again.

The Monitor asks the agent for the guest OS before running a command. An
unsupported OS returns `422`. The probe also checks `/etc/os-release` inside
the guest. If the guest is unavailable or its identity changes, expect `409`.
For `429`, wait 60 seconds before retrying. A registry I/O error returns `503`. A registry with
invalid content is kept as `managed_installs.json.corrupt` and rebuilt at the
next detection. Checks enabled for a VM are kept when they can still be read.

The worker checks up to two VMs at a time. It uses the LXC interval and start
time, with a separate last-run timestamp. A manual LXC check or a refresh of
managed installs leaves the VM schedule alone.

For the whole node, `GET /api/managed-installs` returns a `vm_updates` map to
signed-in administrators. Each selected VMID maps to counts, availability,
check time and list age, or `null` if there's no current result. Use the
per-VM endpoint for package names and versions.

**Reading the result**

A check that ran a minute ago can still be using last week's package lists.
`checked_at` tells you when the Monitor queried APT. `package_lists_age_seconds`
comes from the oldest local `InRelease` or `Release` publication for the
distribution's `-updates` and `-security` targets. This excludes the base release
and third-party repositories. Neither timestamp tells you when `apt update`
last succeeded.

| `package_lists_status` | Meaning |
|---|---|
| `fresh` | Both channels have valid metadata less than 72 hours old. |
| `stale` | The oldest publication is at least 72 hours old. |
| `expired` | A `Valid-Until` deadline has passed, even if the lists are less than 72 hours old. |
| `unknown` | A channel is missing or a publication date is invalid or in the future. |

The Monitor checks these dates again on each read. `package_lists_valid_until`
holds the earliest advertised deadline in Unix seconds, or `null` if none was
given. Only `fresh` clears `package_lists_stale`.

If APT lists updates, the Monitor shows them even with stale metadata. If APT
lists none, only fresh metadata gives `available: false` and a count of zero.
Otherwise `available`, `count` and `security_count` are `null`.

A missing or failed check, a result from a previous VM instance or a result
at least 48 hours old gives `update_check: null`. A snapshot or a change of the
VM notes or settings keeps the saved result.

**LXC file previews** — Signed-in administrators can list available sources with `GET /api/lxc/<vmid>/files` on a running local container. To read one, send its returned `key` and `instance` to the same endpoint. Refresh the list after a restart. Paths are fixed and symbolic links are excluded.

System files show their first 200 lines: `/usr/lib/os-release`, `/etc/hostname`, `/etc/hosts`, `/etc/resolv.conf`, `/etc/timezone`, `/etc/debian_version`, `/etc/alpine-release`, `/etc/locale.conf` and `/etc/shells`. Logs show their last 200 lines: `/var/log/syslog`, `/var/log/messages`, `/var/log/daemon.log`, `/var/log/kern.log`, `/var/log/apk.log`, `/var/log/pacman.log`, `/var/log/apt/term.log`, `/var/log/dpkg.log`, `/var/log/apt/history.log` and the last 200 journal entries. Only sources present in the container are listed. Previews over 64 KiB are rejected. Logs can contain sensitive data.

**Service logs** — Send the current `instance` from the files endpoint, `action` (`list` or `read`) and `path` as JSON. Start at `/var/log` and choose a regular `.log` file from the list. The viewer reads up to 200 lines from the last 64 KiB of UTF-8 text. It skips symbolic links, hard links and separate mounts. It cannot edit or restore logs. If a log rotates during a read, reopen the directory and select the new file.

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/lxc/<vmid>/log-files` | POST | Signed-in admin | List or read service logs on a running, unprivileged, non-OCI LXC with Python 3 |
| `/api/vms` | GET | Yes | List of all VMs and LXC containers |
| `/api/vms/<vmid>` | GET | Yes | Detailed configuration for specific VM/LXC |
| `/api/vms/<vmid>/metrics` | GET | Yes | Historical metrics (RRD) for specific VM/LXC |
| `/api/qemu/<vmid>/journal` | GET | Signed-in admin | Get the local instance token, then pass `?key=journal&instance=TOKEN` for up to 200 Linux VM journal entries via QEMU Guest Agent |
| `/api/vms/<vmid>/logs` | GET | Yes | Download real logs for specific VM/LXC |
| `/api/vms/<vmid>/control` | POST | Yes | Control VM/LXC (start, stop, shutdown, reboot) |
| `/api/vms/<vmid>/config` | PUT | Yes | Update VM/LXC configuration (description/notes) |

The optional **Image / OS** column uses `image_os`. It contains the full OCI image reference from the installation record, the distribution observed during an LXC update check, or the cached OS reported by the QEMU guest agent. Missing values are `null`. Reading the list does not trigger an OS probe.

**Example `/api/vms` response (selected fields)**

```json
[
  {
    "vmid": 100,
    "name": "ubuntu-server",
    "type": "qemu",
    "image_os": "Ubuntu 24.04 LTS",
    "status": "running",
    "cpu": 2,
    "maxcpu": 4,
    "mem": 2147483648,
    "maxmem": 4294967296,
    "uptime": 86400
  }
]
```

#### Hardware

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/hardware` | GET | Yes | Complete hardware information (CPU, GPU, PCIe, disks) |
| `/api/gpu/<slot>/realtime` | GET | Yes | Real-time monitoring for specific GPU |

**Example `/api/hardware` Response:**
```json
{
  "cpu": {
    "model": "AMD Ryzen 9 5950X",
    "cores": 16,
    "threads": 32,
    "frequency": "3.4 GHz"
  },
  "gpus": [
    {
      "slot": "0000:01:00.0",
      "vendor": "NVIDIA",
      "model": "GeForce RTX 3080",
      "driver": "nvidia"
    }
  ]
}
```

#### Logs, Events & Notifications

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/logs` | GET | Yes | System logs (journalctl) with filters |
| `/api/logs/download` | GET | Yes | Download logs as text file |
| `/api/notifications` | GET | Yes | Proxmox notification history |
| `/api/notifications/download` | GET | Yes | Download full notification log |
| `/api/events` | GET | Yes | Recent Proxmox tasks and events. Optional `since_days` (1–90) filters by task start time before applying `limit`. |
| `/api/task-log/<upid>` | GET | Yes | Full log for specific task using UPID |

**Example `/api/logs` Query Parameters:**
```
/api/logs?severity=error&since=1h&search=failed
```

#### Health Monitoring

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/health` | GET | No | Basic health check (for external monitoring) |
| `/api/health/status` | GET | Yes | Summary of system health status |
| `/api/health/details` | GET | Yes | Detailed health check results |
| `/api/health/acknowledge` | POST | Yes | Dismiss/acknowledge health warnings |
| `/api/health/active-errors` | GET | Yes | Get active persistent errors |

#### ProxMenux Optimizations

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/proxmenux/installed-tools` | GET | Yes | List of installed ProxMenux optimizations |

#### Authentication

| Endpoint | Method | Auth Required | Description |
|----------|--------|---------------|-------------|
| `/api/auth/status` | GET | No | Current authentication status |
| `/api/auth/login` | POST | No | Authenticate and receive JWT token |
| `/api/auth/generate-api-token` | POST | No | Generate long-lived API token (365 days) |
| `/api/auth/setup` | POST | No | Initial setup of username/password |
| `/api/auth/enable` | POST | No | Enable authentication |
| `/api/auth/disable` | POST | Yes | Disable authentication |
| `/api/auth/change-password` | POST | No | Change password |
| `/api/auth/totp/setup` | POST | Yes | Initialize 2FA setup |
| `/api/auth/totp/enable` | POST | Yes | Enable 2FA after verification |
| `/api/auth/totp/disable` | POST | Yes | Disable 2FA |

---

## Integration Examples

### External OCI build reports

An administrator can opt in by publishing one local file for a registered, single-container OCI application. The Monitor reads it when opening the container. **Updates** shows the external source, report time, stable and candidate tags, candidate digest and any matching check result or planned UTC window. The installed version comes from the Monitor when available. External data never selects the update image, changes counts or notifications, or schedules a deployment.

A trusted local adapter reads only the needed fields from `/usr/local/share/proxmenux/oci/instances/<VMID>/oci-compose.json`. Use `installation_id` for the file name and `observed.image.manifest_digest` for `installed_digest`. The latter identifies the installed archive and may differ from the registry digest. Never send the installation record to a builder or include credentials in a report.

Write UTF-8 JSON (at most 4096 bytes) to `/usr/local/share/proxmenux/oci/pipeline-status/<installation_id>.json`. Use a root-owned directory (0700) and regular file (0600), no symlinks. Write a temporary file in that directory and atomically rename it. Delete the file to opt out. Reopen the container to refresh the snapshot.

```json
{
  "schema_version": 1,
  "reported_at": 1800000000,
  "source": "Build 23",
  "installed_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "stable": "2.4.0",
  "candidate": "2.4.1",
  "candidate_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "checks": {
    "digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "result": "passed"
  },
  "window_utc": "02:00-03:00"
}
```

Replace the example timestamp with Unix seconds at publication. Reports from the future, at least 24 hours old, malformed or for a different installed digest are ignored. Use a short source name (up to 64 ASCII characters, starting with a letter or digit, then letters, digits, spaces, dots, underscores or hyphens) and valid image tags. The two optional fields are `checks` (only `passed`, `failed` or `pending` for the exact candidate digest) and `window_utc` (`HH:MM-HH:MM`). The Monitor displays the adapter's claims without connecting to the builder or validating the build itself.

### Homepage Integration

[Homepage](https://gethomepage.dev/) is a modern, fully static, fast, secure fully proxied, highly customizable application dashboard.

#### Basic Configuration (No Authentication)

```yaml
- ProxMenux Monitor:
    href: http://proxmox.example.tld:8008/
    icon: lucide:flask-round
    widget:
      type: customapi
      url: http://proxmox.example.tld:8008/api/system
      refreshInterval: 10000
      mappings:
        - field: uptime
          label: Uptime
          icon: lucide:clock-4
          format: text
        - field: cpu_usage
          label: CPU
          icon: lucide:cpu
          format: percent
        - field: memory_usage
          label: RAM
          icon: lucide:memory-stick
          format: percent
        - field: temperature
          label: Temp
          icon: lucide:thermometer-sun
          format: number
          suffix: °C
```

#### With Authentication Enabled (Using Secrets)

First, generate an API token via the web interface (Settings > API Access Tokens) or via API.

Then, store your token securely in Homepage's `secrets.yaml`:

```yaml
# secrets.yaml (add to .gitignore!)
proxmenux_token: "your_actual_api_token_here"
```

Finally, reference the secret in your `services.yaml`:

```yaml
- ProxMenux Monitor:
    href: http://proxmox.example.tld:8008/
    icon: lucide:flask-round
    widget:
      type: customapi
      url: http://proxmox.example.tld:8008/api/system
      headers:
        Authorization: Bearer {{HOMEPAGE_VAR_PROXMENUX_TOKEN}}
      refreshInterval: 10000
      mappings:
        - field: uptime
          label: Uptime
          icon: lucide:clock-4
          format: text
        - field: cpu_usage
          label: CPU
          icon: lucide:cpu
          format: percent
        - field: memory_usage
          label: RAM
          icon: lucide:memory-stick
          format: percent
        - field: temperature
          label: Temp
          icon: lucide:thermometer-sun
          format: number
          suffix: °C
```

#### Advanced Multi-Widget Configuration

```yaml
# Store token in secrets.yaml
# proxmenux_token: "your_actual_api_token_here"

- ProxMenux System:
    href: http://proxmox.example.tld:8008/
    icon: lucide:server
    description: Proxmox VE Host
    widget:
      type: customapi
      url: http://proxmox.example.tld:8008/api/system
      headers:
        Authorization: Bearer {{HOMEPAGE_VAR_PROXMENUX_TOKEN}}
      refreshInterval: 5000
      mappings:
        - field: cpu_usage
          label: CPU
          icon: lucide:cpu
          format: percent
        - field: memory_usage
          label: RAM
          icon: lucide:memory-stick
          format: percent
        - field: temperature
          label: Temp
          icon: lucide:thermometer-sun
          format: number
          suffix: °C

- ProxMenux Storage:
    href: http://proxmox.example.tld:8008/#/storage
    icon: lucide:hard-drive
    description: Storage Overview
    widget:
      type: customapi
      url: http://proxmox.example.tld:8008/api/storage/summary
      headers:
        Authorization: Bearer {{HOMEPAGE_VAR_PROXMENUX_TOKEN}}
      refreshInterval: 30000
      mappings:
        - field: usage_percentage
          label: Used
          icon: lucide:database
          format: percent
        - field: used_space
          label: Space
          icon: lucide:folder
          format: bytes

- ProxMenux Network:
    href: http://proxmox.example.tld:8008/#/network
    icon: lucide:network
    description: Network Stats
    widget:
      type: customapi
      url: http://proxmox.example.tld:8008/api/network/summary
      headers:
        Authorization: Bearer {{HOMEPAGE_VAR_PROXMENUX_TOKEN}}
      refreshInterval: 5000
      mappings:
        - field: interfaces[0].rx_bytes
          label: Received
          icon: lucide:download
          format: bytes
        - field: interfaces[0].tx_bytes
          label: Sent
          icon: lucide:upload
          format: bytes
```

### Home Assistant Integration

[Home Assistant](https://www.home-assistant.io/) is an open-source home automation platform.

#### Store Token Securely

First, add your API token to Home Assistant's `secrets.yaml`:

```yaml
# secrets.yaml
proxmenux_api_token: "Bearer your_actual_api_token_here"
```

**Note**: Include "Bearer " prefix in the secrets file for Home Assistant.

#### Configuration.yaml

```yaml
# ProxMenux Monitor Sensors
sensor:
  - platform: rest
    name: ProxMenux CPU
    resource: http://proxmox.example.tld:8008/api/system
    headers:
      Authorization: !secret proxmenux_api_token
    value_template: "{{ value_json.cpu_usage }}"
    unit_of_measurement: "%"
    scan_interval: 30

  - platform: rest
    name: ProxMenux Memory
    resource: http://proxmox.example.tld:8008/api/system
    headers:
      Authorization: !secret proxmenux_api_token
    value_template: "{{ value_json.memory_usage }}"
    unit_of_measurement: "%"
    scan_interval: 30

  - platform: rest
    name: ProxMenux Temperature
    resource: http://proxmox.example.tld:8008/api/system
    headers:
      Authorization: !secret proxmenux_api_token
    value_template: "{{ value_json.temperature }}"
    unit_of_measurement: "°C"
    device_class: temperature
    scan_interval: 30

  - platform: rest
    name: ProxMenux Uptime
    resource: http://proxmox.example.tld:8008/api/system
    headers:
      Authorization: !secret proxmenux_api_token
    value_template: >
      {% set uptime_seconds = value_json.uptime | int %}
      {% set days = (uptime_seconds / 86400) | int %}
      {% set hours = ((uptime_seconds % 86400) / 3600) | int %}
      {% set minutes = ((uptime_seconds % 3600) / 60) | int %}
      {{ days }}d {{ hours }}h {{ minutes }}m
    scan_interval: 60
```

#### Lovelace Card Example

```yaml
type: entities
title: Proxmox Monitor
entities:
  - entity: sensor.proxmenux_cpu
    name: CPU Usage
    icon: mdi:cpu-64-bit
  - entity: sensor.proxmenux_memory
    name: Memory Usage
    icon: mdi:memory
  - entity: sensor.proxmenux_temperature
    name: Temperature
    icon: mdi:thermometer
  - entity: sensor.proxmenux_uptime
    name: Uptime
    icon: mdi:clock-outline
```

---

## License

This project is licensed under the **GNU General Public License, version 3 (GPL-3.0)**.

You are free to use, study, share and modify the software under the terms of the licence. Any distributed derivative work must be licensed under the same terms and include the full source code — see the [full licence text](https://www.gnu.org/licenses/gpl-3.0.html) or the [`LICENSE`](https://github.com/MacRimi/ProxMenux/blob/main/LICENSE) file at the repository root.



---

**ProxMenux Monitor** - Made with ❤️ for the Proxmox community
