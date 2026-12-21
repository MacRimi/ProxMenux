# EasyZFS

Web interface to manage ZFS pools, datasets, snapshots and shares, by [gnacho](https://github.com/gnacho/easyzfs).

This plugin installs EasyZFS on the host with its own installer, downloaded from its repository on every run. By default it installs inside the Monitor: EasyZFS listens only on `127.0.0.1:8880`, opens in a tab of the Storage page with the Monitor session and role of the user, and has no sign-in of its own. Chosen at install, standalone mode keeps its own address (port 8880) and its own sign-in instead.

Uninstalling keeps its data and settings in `/var/lib/easyzfs` and `/etc/easyzfs`.
