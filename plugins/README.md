# ProxMenux Monitor plugins

A plugin adds to ProxMenux Monitor something another project develops: a web app in a tab of a Monitor page, a service that runs on the server, or blocks of information in a Monitor page. The app stays its developer's: they maintain it, release it and decide how it works. ProxMenux installs it from the Catalog, shows it where it belongs, keeps it up to date and uninstalls it.

This folder holds the **official plugins**. Each one is a folder, `plugins/<id>/`, that comes with every ProxMenux installation and update. A new plugin, or a new version of one, comes in through a pull request.

## Contents

- [The folder](#the-folder)
- [The manifest](#the-manifest-pluginjson)
- [The app](#the-app)
- [Commands](#install-update-and-uninstall-commands)
- [Integrated mode: the app in a tab of the Monitor](#integrated-mode-the-app-in-a-tab-of-the-monitor)
- [Reading the Monitor API](#reading-the-monitor-api)
- [Blocks in a Monitor page](#blocks-in-a-monitor-page)
- [Hardware requirements](#hardware-requirements)
- [What the user sees](#what-the-user-sees)
- [Checklist for a pull request](#checklist-for-a-pull-request)
- [Examples](#examples)

## The folder

```
plugins/<id>/
  plugin.json     the manifest
  icon.svg        the icon (optional, up to 64 KB)
  app/            the commands that install, update and uninstall the app
  collector/      the program that reads the data of its blocks
  lang/<code>.json  the texts of its blocks, per language
  README.md       what the plugin does and what it installs
```

The folder must not contain symbolic links or special files. Files are copied as they are; a script that has to run keeps its executable bit, although `.sh` files are run with `bash` and `.py` files with `python3` anyway.

The icon is shown only as an image, never as part of the page, so an SVG with scripts does not run. Use the project's own logo; without an icon the Catalog shows a generic one.

## The manifest: `plugin.json`

```json
{
  "schema": 1,
  "id": "easyzfs",
  "name": "EasyZFS",
  "version": "1.0.0",
  "description": "Web interface to manage ZFS pools, datasets, snapshots and shares.",
  "author": "gnacho",
  "license": "AGPL-3.0",
  "homepage": "https://easyzfs.cloudless.club",
  "monitor_api": ">=1 <2",
  "products": ["pve"],
  "architectures": ["amd64", "arm64"],
  "page": "storage",
  "area": "node",
  "permissions": ["host:service"],
  "packages": ["zfsutils-linux", "smartmontools", "util-linux", "curl", "ca-certificates"],
  "app": {
    "runtime": "host",
    "port": 8880,
    "modes": ["standalone"],
    "install": ["app/install.sh", "--port", "8880"],
    "update": ["app/install.sh", "--yes"],
    "uninstall": ["app/install.sh", "--uninstall", "--yes"],
    "version": "/api/public/version",
    "data": ["/var/lib/easyzfs", "/etc/easyzfs"]
  }
}
```

| Field | Required | Content |
| --- | --- | --- |
| `schema` | yes | `1` |
| `id` | yes | `^[a-z0-9][a-z0-9-]{1,47}$`, the same as the folder name. `official` and `repositories` are reserved. |
| `name` | yes | Up to 64 characters. |
| `version` | yes | The version of the **plugin package** (this folder), not of the app. Semantic versioning. Raise it only when the package changes: the Catalog then offers the update. |
| `description` | no | One or two sentences, up to 300 characters: the text of its Catalog card. |
| `author`, `license`, `homepage` | no | Shown in its Catalog sheet. |
| `screenshots` | no | Up to 10 `https://` addresses of screenshots that the project of the app publishes, shown in its Catalog sheet. Each one is cited under the image: an address on `raw.githubusercontent.com` cites its repository, any other address its site. |
| `monitor_api` | yes | The versions of this contract it works with, such as `">=1 <2"`. |
| `products` | yes | `pve`, `pbs` or both. |
| `architectures` | yes | `amd64`, `arm64` or both. |
| `page` | yes | The Monitor page it belongs to: `overview`, `apps`, `storage`, `network`, `hardware`, `vms`, `backup`, `logs` or `datastores` (Proxmox Backup Server). |
| `area` | yes | The permission area it falls under: `general`, `apps`, `guests`, `node`, `backup`, `logs` (on Proxmox Backup Server, `datastores` or `tasks`). Users whose profile cannot see that area do not see its tab. |
| `permissions` | no | What it needs, shown before installing: `host:service` (installs a service on the host), `root` (its service or its collector runs as root; the collector still in a read-only system), `network:any` (its collector may use the network) and `monitor:api:read` (reads the Monitor API, see [Reading the Monitor API](#reading-the-monitor-api)). `host:service` and `root` make the administrator type the plugin id to confirm. The commands always run as root, so a plugin whose service runs under a user of its own, and that has no collector, does not declare `root`. |
| `packages` | no | Debian packages its installer adds, shown before installing. |
| `requires` | no | The hardware it is for. See [Hardware requirements](#hardware-requirements). |
| `app` | no | The app it installs. See [The app](#the-app). |
| `collector`, `contributes` | no | Its blocks and the program that reads their data. See [Blocks in a Monitor page](#blocks-in-a-monitor-page). |

A server where the product or the architecture does not match does not list the plugin in the Catalog at all. One that lacks the hardware lists it without the install button (see [Hardware requirements](#hardware-requirements)).

## The app

| Field | Content |
| --- | --- |
| `runtime` | Where the app runs. Today: `host`. Apps in an LXC container built from an OCI image (`oci`), in a plain LXC container (`lxc`) and in a virtual machine (`vm`) are planned. |
| `port` | The port of its web interface, chosen by the developer. 8006, 8007 and 8008 are reserved. Leave it out for a service without a web interface: then it has no address and no tab. |
| `modes` | `integrated`: the Monitor serves the app in a tab of its page, with the session of whoever opens it (see [Integrated mode](#integrated-mode-the-app-in-a-tab-of-the-monitor)); it needs a `port`. `standalone`: the app keeps its own address and its own sign-in, without a tab. A plugin lists the modes its app supports; it is installed integrated unless the administrator chooses standalone. |
| `install`, `update`, `uninstall` | The commands, see below. |
| `version` | Path of an endpoint that answers **without a sign-in** with `{"version": "x.y.z"}` (other keys are ignored). The Monitor shows this version of the installed app, so it stays right when the app updates itself. Without it, no app version is shown. |
| `health` | Path of a health endpoint, for a later version of the Monitor. |
| `data` | The paths where the app keeps the user's data and settings. They are shown before installing and uninstalling, and they are never deleted. |

## Install, update and uninstall commands

Each command is a list: a program inside the plugin folder, as a relative path, and its arguments.

```json
"install": ["app/install.sh"],
"update": ["app/install.sh", "--yes"],
"uninstall": ["app/install.sh", "--uninstall", "--yes"]
```

- They run as root in the Catalog terminal, from the plugin folder, so they can ask the user questions (a password, a choice) and the user sees their output. The user has already confirmed in the plugin sheet before `uninstall` runs, so `uninstall` should not ask again.
- They receive `PROXMENUX_PLUGIN_ID` and `PROXMENUX_MODE` (`integrated` or `standalone`). In integrated mode they also receive `PROXMENUX_BASE_PATH`, `PROXMENUX_LISTEN` and `PROXMENUX_PLUGIN_SECRET` (see [Integrated mode](#integrated-mode-the-app-in-a-tab-of-the-monitor)). A plugin that reads the Monitor API receives `PROXMENUX_MONITOR_URL` and `PROXMENUX_MONITOR_TOKEN`.
- Exit code `0` means it worked; anything else means it failed. After a failed install or update, or a terminal closed too early, the plugin sheet offers to run it again, so a command must be safe to run twice.
- `update` runs only when a new version of the plugin package arrives. The app can keep its own update mechanism: the plugin does not need a new version for every app release.
- `uninstall` removes what `install` added, except the paths of `app.data`. Without an `uninstall` command, uninstalling only removes the plugin folder.
- A plugin can install its app with the developer's own installer, downloaded on every run, as EasyZFS does, or with its own script, as the AOOSTAR LCD plugin does.
- In a bash script, do not name a function like a command it calls (`install`, `test`…): the function hides the command and the script calls itself. With `set -o pipefail`, a `grep` that finds nothing fails the whole pipeline: add `|| true` where finding nothing is fine.
- Leave the host as it was. Install only the packages that are missing and write down which ones, so uninstalling removes only those. Before taking a port of the host (Caddy on 80 and 443, for example), check that it is free and say clearly which process uses it if not.
- Print at the end what the user needs: the address, a first password or token, the file to edit.

## Integrated mode: the app in a tab of the Monitor

An app installed in integrated mode opens in a tab of its page; while it is shown, a *Back* tab returns to the regular page, and the app can also open in a new window with the same session. Only the Monitor can show it inside a page. The Monitor serves it under its own address, at `/plugins/<id>/`, so it works the same whether the Monitor is opened by its IP or through a reverse proxy, without any other port or domain. The user does not sign in to the app: they are already signed in to the Monitor.

The install, update and uninstall commands receive:

| Variable | Content |
| --- | --- |
| `PROXMENUX_BASE_PATH` | `/plugins/<id>/`: the path the app is served under. Every page, asset, API call and WebSocket of the app has to live under it. |
| `PROXMENUX_LISTEN` | `127.0.0.1:<port>`: where the app listens. Only the Monitor reaches it; it is not open to the network. |
| `PROXMENUX_PLUGIN_SECRET` | The key that signs who opens the app: 32 random bytes, written as 64 hexadecimal characters. It is the same on every run of the commands; keep it where the app reads its settings, readable only by the app. |

The app receives every request at its full path, prefix included, with four headers that say who opens it:

| Header | Content |
| --- | --- |
| `X-ProxMenux-User` | The Monitor account, percent-encoded as UTF-8 (an ASCII name arrives as it is); empty when the Monitor has no accounts. |
| `X-ProxMenux-Role` | `admin` (administers the Monitor), `user` (may run actions in the area of the plugin) or `viewer` (may only look). |
| `X-ProxMenux-Timestamp` | Seconds since 1970 when the Monitor sent the request. |
| `X-ProxMenux-Signature` | HMAC-SHA256, in hexadecimal, of user (as it arrives), role and timestamp joined by line breaks (`user\nrole\ntimestamp`), with the 32 bytes of `PROXMENUX_PLUGIN_SECRET` (decoded from hexadecimal) as the key. |

The app trusts a request only when the signature matches and the timestamp is within five minutes, and then skips its own sign-in and applies the role: a `viewer` must not be able to change anything. Without valid headers it refuses the request. In Python:

```python
import hashlib, hmac, time
from urllib.parse import unquote

def proxmenux_user(headers, secret):
    user, role = headers.get("X-ProxMenux-User", ""), headers.get("X-ProxMenux-Role", "")
    stamp, signature = headers.get("X-ProxMenux-Timestamp", ""), headers.get("X-ProxMenux-Signature", "")
    expected = hmac.new(bytes.fromhex(secret), f"{user}\n{role}\n{stamp}".encode(), hashlib.sha256).hexdigest()
    if not stamp.isdigit() or abs(time.time() - int(stamp)) > 300 or not hmac.compare_digest(signature, expected):
        return None
    return unquote(user), role
```

What the Monitor does with the app:

- Only someone whose profile sees the area of the plugin can open the tab. Opening it gives the browser a session for `/plugins/<id>/` only, which the Monitor renews while it stays open and removes when the user signs out of the Monitor. The Monitor removes that session cookie, the cookies of Proxmox sign-ins and any `X-ProxMenux-*` header the browser sends before the request reaches the app.
- Requests that change something (any method but `GET`, `HEAD` and `OPTIONS`) and WebSocket connections reach the app only when they come from the Monitor's own pages; others are refused, so another site cannot act in the app as the user.
- The app receives `X-Forwarded-Proto`, `X-Forwarded-Host`, `X-Forwarded-For` and `X-Forwarded-Prefix` (`/plugins/<id>`) as the Monitor sees the request.
- A request body can be up to 8 GB.
- Cookies the app sets are kept to its base path. A redirect to `http://127.0.0.1:<port>/...` becomes the same path in the Monitor.
- The app may be shown only inside the Monitor (`frame-ancestors 'self'`).
- The app shares the address of the Monitor, so its pages must not run code they did not write: render user data as text, never as HTML.

The first load carries `?proxmenux_theme=light|dark&proxmenux_lang=<code>`, and when the user changes them the Monitor sends the page `postMessage({type: "proxmenux:context", theme, lang})`. The app can use them or ignore them.

An app that does not support this yet lists only `standalone` in `modes`. The mode is chosen when the plugin is installed and kept on updates; to move an installation to another mode, uninstall it and install it again (the paths of `app.data` are kept).

## Reading the Monitor API

A plugin whose app reads the Monitor (its guests, their apps, its metrics) declares `monitor:api:read`. When it is installed, the Monitor gives it:

- `PROXMENUX_MONITOR_URL`: the address of the Monitor from the server itself, such as `http://127.0.0.1:8008` (`https://` when the Monitor uses its own certificate);
- `PROXMENUX_MONITOR_TOKEN`: an API token of its own, with **read-only scope**, listed with the other API tokens as `Plugin <id>`. It belongs to the plugin, whichever account installed it (local, Proxmox VE or single sign-on), and does not expire: it lasts until the plugin is uninstalled. Use it as `Authorization: Bearer <token>`. It is empty when the Monitor has no accounts (open or read-only access), which then needs no token.

Both reach the commands in their environment, never through the browser. The install command writes them where the app reads its settings. Uninstalling the plugin revokes the token. The plugin never gets a token that can change anything; an app that needs to write to the Monitor is not possible yet.

## Blocks in a Monitor page

A plugin can add blocks to its page: cards drawn by the Monitor itself, with its own components, after the page's own cards. Nothing of the plugin runs in the browser, and every value is shown as text, so a block cannot carry HTML or scripts. Each block shows discreetly which plugin it comes from.

### The collector

```json
"collector": {"command": ["collector/run.py"], "interval": 120, "timeout": 30}
```

The Monitor runs the collector every `interval` seconds (30 to 86400), from the plugin folder, in a transient systemd unit:

- a read-only system (`ProtectSystem=strict`, `ProtectHome=yes`, a private `/tmp`), so it cannot change anything;
- a dynamic unprivileged user, unless the plugin declares `root`;
- no network, unless the plugin declares `network:any`;
- at most 256 MB of memory, half a CPU and `timeout` seconds (1 to 60).

It writes one JSON object to its standard output and exits with `0`:

```json
{
  "schema": 1,
  "status": "ok",
  "message": "",
  "values": {"package_w": 10.3, "bios": "AMI 5.27"},
  "rows": {"modules": [{"slot": "DIMM0", "size": 34359738368}]}
}
```

- `status` is `ok`, `warning` or `error`; with `warning` or `error`, `message` is shown above the block.
- `values` holds single values (text, numbers, true or false); `rows` holds lists of rows for tables and status lists. Keys use letters, digits, `_`, `.` and `-`.
- Up to 1 MB of output and 500 rows per list.

If the collector fails, the block keeps showing the last good reading with the reason of the failure; the last reading survives a restart of the Monitor. A program that needs to write something uses `/tmp`; a Python collector runs with `PYTHONDONTWRITEBYTECODE=1`.

### The blocks

```json
"contributes": [
  {"type": "block", "id": "memory", "title": "memory.title", "layout": [
    {"piece": "key_value", "items": [{"label": "memory.max", "value": "memory_max_bytes", "format": "bytes"}]},
    {"piece": "table", "rows": "modules", "columns": [
      {"key": "slot", "label": "memory.slot"},
      {"key": "size", "label": "memory.size", "format": "bytes"}
    ]}
  ]}
]
```

Up to 10 blocks per plugin and 10 pieces per block. The pieces:

| `piece` | Shows | Fields |
| --- | --- | --- |
| `stat` | One value in large | `label`, `value`, `unit`, `format` |
| `key_value` | Pairs of label and value | `items`: up to 40 of `label`, `value`, `unit`, `format` |
| `table` | A table | `rows`, `columns`: up to 12 of `key`, `label`, `unit`, `format` |
| `status_list` | Rows with a state | `rows`; each row has `name`, `detail` and `status` |
| `progress` | A bar | `label`, `value`, `max` (a value key or a number), `unit`, `format` |
| `badge` | A state | `value`, `label` |
| `text` | Plain text | `value`, `label` |

`value` names a key of `values`; `rows` names a list of `rows`. `format` is `bytes`, `percent`, `number`, `date` (seconds since 1970 or a date), `duration` (seconds) or `boolean`; `unit` is added after the value. A `status` of `ok`, `warning`, `critical`, `error` or `off` is coloured and named in the user's language; any other value is shown as it comes.

### Texts

`title` and every `label` can be a key of `lang/<code>.json`, where `<code>` is a language of the Monitor (`en`, `es`, `de`, `fr`, `it`, `pt`, `ru`, `sk`, `sv`). The Monitor uses the user's language and falls back to `lang/en.json`, then to the text as written. The values the collector writes are not translated.

## Hardware requirements

A plugin for specific hardware lists it in `requires`. The Catalog lists it on every server, with the `label` on its card, so whoever has that hardware finds it; only a server that matches can install it. Once installed, it stays managed from there even if the device is unplugged.

```json
"requires": {
  "label": "AOOSTAR WTR MAX or GEM12+ PRO with its front LCD",
  "usb": ["0416:90a1"]
}
```

| Key | Matches |
| --- | --- |
| `label` | Required: the hardware in words, shown in the plugin sheet. |
| `dmi_vendor` | Any of these names in the system or board vendor (`/sys/class/dmi/id/sys_vendor`, `board_vendor`), without case, as a substring. |
| `dmi_product` | The same with the product and board name (`product_name`, `board_name`). |
| `usb` | Any of these `vendor:product` ids among the connected USB devices. |

Every key given must match; within a key, any of its values is enough.

## What the user sees

1. **Catalog → ProxMenux plugins** (on Proxmox Backup Server, **Admin → ProxMenux plugins**): a card per plugin, with its sheet: what it does, its versions, what it asks for, what it installs and where it keeps its data.
2. **Install**: the mode, integrated unless the administrator chooses standalone, confirmation (typing the id when it asks for `host:service` or `root`), the install command in the terminal, then the plugin enabled and, in integrated mode, its tab.
3. **Update**: when this folder brings a higher `version` that the server can install, the card and the sheet say so; updating copies the new folder and runs the update command. If the new version asks for new permissions or packages, or moves its app to another port, the user confirms again.
4. **Uninstall**: a summary of what is removed and what is kept, then the uninstall command. If it fails, the plugin stays as "uninstall incomplete", with the reason, a button to run it again and another to remove the plugin without its uninstaller, which leaves on the server what the app installed.

## Checklist for a pull request

- The folder name and `id` match, and the manifest has every required field.
- `version` starts at `1.0.0`; a change to the folder raises it.
- `permissions`, `packages`, `requires` and `app.data` describe what the commands really do.
- The commands work in a fresh install, when run again, and after a failure; `uninstall` leaves nothing but `app.data`.
- The commands were run on a test server, from the Catalog terminal.
- A short `README.md` says what the plugin installs, where, and what uninstalling keeps.

## Examples

- [`easyzfs`](easyzfs/): a web app on the host, integrated by default and standalone if chosen at install. It runs the developer's own installer, which reads the base path, the local address and the signing key of integrated mode.
- [`aoostar-lcd`](aoostar-lcd/): a service without a web interface, for servers with the AOOSTAR front LCD, with a block that shows the state of the service, the panel and its cards. Its installer follows the steps of the project's README.
- [`proxdnx`](proxdnx/): a standalone web app that reads the Monitor API with its own token. It installs the packages it needs only when they are missing, checks ports 80 and 443 first, and removes only what it installed.
