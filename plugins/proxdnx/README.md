# ProxDnx

Publishes every app of your LXC containers as `https://<app>.local`, by [macedot](https://github.com/macedot/ProxDnx). It reads the apps ProxMenux Monitor knows about, and publishes them through Caddy (reverse proxy with its own certificate authority) and Avahi (mDNS).

The plugin installs `caddy`, `avahi-daemon` and `avahi-utils` when they are missing, checks first that ports 80 and 443 are free (or already used by Caddy), and then runs ProxDnx's own installer. It connects ProxDnx to the Monitor with a read-only API token of its own, "Plugin proxdnx", which uninstalling revokes. Its portal keeps its own address (port 9973) and asks the first time for the token the installer prints. It installs in standalone mode until ProxDnx supports the integrated mode of the Monitor.

Uninstalling runs ProxDnx's own uninstaller and removes the packages the plugin installed. Its configuration in `/root/.config/proxdnx` and its logs are kept. Caddy's `/etc/caddy/Caddyfile` keeps the backups ProxDnx made (`*.pre-proxdnx-*`).
