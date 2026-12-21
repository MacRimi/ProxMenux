# AOOSTAR LCD cards

Status cards for the 960x376 USB LCD on the front of AOOSTAR mini PCs and NAS (WTR MAX, GEM12+ PRO), by [phyrexia](https://github.com/phyrexia/aoostar-lcd-cards).

The Catalog lists the plugin on every amd64 server, so whoever has the panel finds it, and installs it only on a server with the panel connected (USB `0416:90a1`). It installs, as its README describes for the machine with the LCD: `asterctl` in `/usr/local/bin`, the package in a virtual environment in `/opt/aoostar-lcd`, the configuration in `/etc/aoostar-lcd/config.yaml` (created from the example the first time), the udev rule and the `aoostar-lcd` service.

It installs `python3-venv` only when it is missing. Updating fetches the latest code and keeps the configuration. Uninstalling removes `python3-venv` if the plugin installed it, and keeps the configuration and the history in `/var/lib/aoostar-lcd`.

In the Hardware page, its block shows whether the service is running, whether the panel is connected and which cards it shows. The Monitor reads it every minute with `collector/status.py`.
