# EasyZFS

Web interface to manage ZFS pools, datasets, snapshots and shares, by [gnacho](https://github.com/gnacho/easyzfs).

This plugin installs EasyZFS on the host with its own installer, downloaded from its repository on every run. EasyZFS keeps its own address (port 8880) and its own sign-in. It installs in standalone mode until EasyZFS supports the integrated mode of the Monitor.

Uninstalling keeps its data and settings in `/var/lib/easyzfs` and `/etc/easyzfs`.
