"""Notice package and registered-app changes made outside ProxMenux.

Every PROBE_INTERVAL_SEC the collector runs one `stat` in each running CT
over its package database and the files of registered `file` and `binary`
apps (apps read from dpkg or apk follow the package database). A path that
changed after the last stored observation has its state read again, locally:
pending packages against the existing index, and installed app versions.
This never refreshes an index, queries an upstream or sends a notification.
"""
import datetime

import lxc_apps
import lxc_check_job
import managed_installs

PROBE_INTERVAL_SEC = 900
_PACKAGE_DB = {"debian": "/var/lib/dpkg/status", "ubuntu": "/var/lib/dpkg/status",
               "alpine": "/lib/apk/db/installed"}
_APP_PACKAGE_DB = {"dpkg": "/var/lib/dpkg/status", "apk": "/lib/apk/db/installed"}


def _observed_at(value):
    """Whole seconds of a stored ISO timestamp, the resolution of a ctime."""
    try:
        return int(datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def watched(row, apps):
    """[(path, observed_at, app_id)] for one CT; app_id is None for its OS packages."""
    entries = []
    if row:
        path = _PACKAGE_DB.get(row.get("_os_family"))
        observed = _observed_at((row.get("update_check") or {}).get("last_check"))
        if path and observed:
            entries.append((path, observed, None))
    for app in apps:
        via = app.get("installed_via")
        if via in _APP_PACKAGE_DB:
            path = _APP_PACKAGE_DB[via]
        elif via == "file":
            path = app.get("file_path")
        elif via == "binary":
            path = app.get("binary_path")
        else:
            continue
        state = app.get("state") or {}
        observed = max(filter(None, (_observed_at(state.get(key)) for key in ("checked_at", "observed_at"))),
                       default=None)
        if isinstance(path, str) and path.startswith("/") and observed:
            entries.append((path, observed, app.get("id")))
    return entries


def _ctimes(vmid, paths):
    """{path: ctime} for the paths that exist in the CT: one `pct exec`, no shell.

    ctime, unlike mtime, cannot be set back by tar or cp -p; -L follows a
    binary's symlink to the file an update replaces.
    """
    _code, out, _err = lxc_apps._pct_exec(vmid, ["stat", "-L", "-c", "%n|%Z", "--", *paths], timeout=5)
    ctimes = {}
    for line in out.splitlines():
        path, _, ctime = line.rpartition("|")
        if path in paths and ctime.isdigit():
            ctimes[path] = int(ctime)
    return ctimes


def probe(vmid, row, apps):
    entries = watched(row, apps)
    if not entries:
        return
    ctimes = _ctimes(vmid, sorted({path for path, _, _ in entries}))
    changed = [app_id for path, observed, app_id in entries if ctimes.get(path, -1) >= observed]
    if not changed:
        return
    # Only now, as guard() can run pct commands for every OCI app.
    lxc_check_job.guard(vmid)  # RuntimeError for OCI, locked or disabled
    reservation = lxc_check_job.acquire(vmid)  # BlockingIOError while another operation runs
    try:
        if None in changed:
            managed_installs.refresh_lxc(int(vmid), refresh_package_cache=False)
        app_ids = {app_id for app_id in changed if app_id}
        if app_ids:
            observations = lxc_apps.capture_installed_observations(vmid, app_ids)
            # An unverified version is not stored: the next round tries again.
            lxc_apps.store_installed_observations(vmid, [item for item in observations if item["verified"]])
    finally:
        reservation.close()


def run():
    """One round over every running CT; a failing CT never stops the others."""
    if not managed_installs._lxc_updates_detection_enabled():
        return
    rows = {str(item.get("_vmid")): item for item in managed_installs.get_active_items()
            if item.get("type") == "lxc"}
    # Read once per round; guard() checks again a CT that changed.
    oci = managed_installs._get_oci_managed_vmids()
    # A Proxmox Backup Server has no pct, so its inventory is empty.
    for ct in managed_installs._list_pve_lxcs():
        if ct.get("status") != "running" or ct["vmid"] in oci:
            continue
        vmid = ct["vmid"]
        try:
            probe(vmid, rows.get(vmid), (lxc_apps.load_sidecar(vmid) or {}).get("apps") or [])
        except (BlockingIOError, RuntimeError):
            continue  # busy, OCI or locked; a pending change is still there next round
        except Exception as exc:
            print(f"[ProxMenux] LXC change probe: CT {vmid} skipped: {exc}")
