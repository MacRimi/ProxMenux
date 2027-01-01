"""What each profile may do in the Monitor, and what each route needs.

A profile is a set of permissions: the areas it sees and the actions below.
Every protected route needs one of them, found from its rule and method:

  view      read the dashboard, without secrets, in the areas of the route
  execute   run scripts and tools
  guests    control VMs and LXC
  backup    manage backups
  update    update the host, guests and ProxMenux
  terminal  open terminals
  admin     administer the Monitor: accounts, settings and secrets

Readings need `view` unless listed in _READING, and `view` is met in the
areas _AREA gives the route: any of them, or any area at all for what every
page uses (the header, the health of the host, the own account, settings).
Anything else is found in _ACTION by the longest matching prefix; a route
that matches none needs `admin`, and a test keeps every route listed.
"""

AREAS = ("general", "apps", "menux", "guests", "node", "backup", "logs", "datastores", "tasks")
# What a custom profile chooses from on a Proxmox Backup Server, which has no
# apps, catalog or guests: its own pages (Node is its network and hardware;
# its storage is in Datastores), and the actions that do something there
# (SMART tests, host updates, terminals). The other areas are Proxmox VE's.
PBS_AREAS = ("general", "datastores", "tasks", "node", "logs")
PBS_ACTIONS = ("execute", "update", "terminal")
PVE_AREAS = ("general", "apps", "menux", "guests", "node", "backup", "logs")


def custom_choices(pbs):
    """The areas and actions a custom profile offers on this product."""
    if pbs:
        return list(PBS_AREAS), list(PBS_ACTIONS)
    return list(PVE_AREAS), list(CUSTOM_ACTIONS)
ACTIONS = ("execute", "guests", "backup", "update", "terminal", "admin")
PERMISSIONS = ("view",) + ACTIONS
_ALL_AREAS = frozenset("area." + area for area in AREAS)

PROFILES = {
    "admin": frozenset(PERMISSIONS) | _ALL_AREAS,
    "observer": frozenset({"view"}) | _ALL_AREAS,
    "operator": frozenset({"view", "execute", "guests", "backup", "update", "terminal"}) | _ALL_AREAS,
    "operator_no_terminal": frozenset({"view", "execute", "guests", "backup", "update"}) | _ALL_AREAS,
}

# A custom profile chooses its areas and actions. Administering is not one
# of them: whoever administers can give themselves any profile, which is
# what the Administrator profile already is.
CUSTOM = "custom"
CUSTOM_ACTIONS = tuple(action for action in ACTIONS if action != "admin")


def custom_profile(areas, actions):
    """The profile of a custom choice, as a session carries it:
    custom:<areas>:<actions>. None when the choice is not valid."""
    areas = [a for a in AREAS if a in set(areas or ())]
    actions = [a for a in CUSTOM_ACTIONS if a in set(actions or ())]
    if not areas or set(areas or ()) - set(AREAS):
        return None
    return f"{CUSTOM}:{','.join(areas)}:{','.join(actions)}"


def parse_custom(profile):
    """(areas, actions) of a custom profile, else None."""
    if not isinstance(profile, str) or not profile.startswith(CUSTOM + ":"):
        return None
    parts = profile.split(":")
    if len(parts) != 3:
        return None
    areas = [a for a in parts[1].split(",") if a in AREAS]
    actions = [a for a in parts[2].split(",") if a in CUSTOM_ACTIONS]
    return (areas, actions) if areas else None


# Special needs, not permissions of a profile:
#   self    a signed-in account changing itself: password, profile, avatar and
#           its own collections. A read-only token never changes them, even
#           when it belongs to an account whose profile could.
#   ticket  a single-use ticket for a WebSocket or a download; it carries the
#           permissions of whoever asked for it, and each use checks its own.
SELF = "self"
TICKET = "ticket"

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Readings that carry secrets or another action's output.
_READING = {
    "/api/auth/oidc/config": "admin",
    "/api/plugins": "admin",
    "/api/plugins/catalog": "admin",
    "/api/plugins/repositories": "admin",
    "/api/audit/changes": "admin",
    "/api/audit/checks": "admin",
    "/api/audit/compare": "admin",
    "/api/audit/exceptions": "admin",
    "/api/audit/inventory": "admin",
    "/api/audit/lynis-readiness": "admin",
    "/api/audit/lxc-targets": "admin",
    "/api/audit/vm-targets": "admin",
    "/api/audit/policy": "admin",
    "/api/audit/profiles": "admin",
    "/api/audit/runs": "admin",
    "/api/audit/runs/<run_id>": "admin",
    "/api/audit/status": "admin",
    "/api/auth/users": "admin",
    "/api/auth/pve/profiles": "admin",
    "/api/auth/events": "admin",
    "/api/notifications/settings": "admin",
    "/api/notifications/proxmox/read-cfg": "admin",
    "/api/proxmenux/snippets-storage": "admin",
    "/api/terminal/search-command": "terminal",
    "/api/proxmenux/self-update/preferences": "update",
    "/api/host-update-jobs": "update",
    "/api/host-update-jobs/<run_id>/result": "update",
    "/api/system/updates/refresh-check/<job_id>": "update",
    "/api/lxc-update-jobs": "update",
    "/api/health/reboot-after-update/status": "update",
    "/api/health/reboot-context": "update",
    "/api/plain-lxc/v1/context": "admin",
    "/api/plain-lxc/v1/status": "admin",
    "/api/plain-lxc/v1/log": "admin",
    "/api/cloud-vm/v1/context": "admin",
    "/api/cloud-vm/v1/status": "admin",
    "/api/cloud-vm/v1/log": "admin",
    "/api/zfs-boot/v1/context": "admin",
    "/api/zfs-boot/v1/status": "admin",
    "/api/vms/<int:vmid>/remove-preview": "admin",
    "/api/vms/<int:vmid>/remove-operation": "admin",
    "/api/vms/<int:vmid>/backups/delete-status": "backup",
    "/api/vms/<int:vmid>/backups/compare": "backup",
    "/api/vms/<int:vmid>/backups/packages": "admin",
    "/api/vms/<int:vmid>/backups/changed-files": "admin",
    # What an application prints may include its passwords, or a login link.
    "/api/lxc/<int:vmid>/files": "admin",
    "/api/qemu/<int:vmid>/journal": "admin",
    "/api/qemu/<int:vmid>/updates": "admin",
    "/api/lxc/<int:vmid>/console-log": "guests",
    "/api/oci/installed/<app_id>/logs": "guests",
    # A host backup holds the secrets of the host, as the encryption key
    # of PBS does: taking one away administers the Monitor.
    "/api/host-backups/archives/<path:archive_id>/download": "admin",
    "/api/host-backups/pbs-encryption/download-keyfile": "admin",
    "/api/host-backups/remote-archives/export/<task_id>/download": "admin",
}

# The areas whose pages read a route, by rule prefix: the longest one that
# matches wins. BASE is read by every page, whatever its areas.
BASE = ()
_AREA = {
    # The header, the health of the host, the own account and the pages of
    # the Admin menu every session has (Security, Settings, About).
    "/api/auth/": BASE,
    "/api/health": BASE,
    "/api/info": BASE,
    "/api/platform": BASE,
    "/api/system": BASE,
    "/api/monitor-links": BASE,
    "/api/monitor-links/infrastructure": ("node", "guests"),
    # Each plugin tab is filtered by the area of its plugin.
    "/api/plugins/pages/": BASE,
    "/api/plugins/blocks/": BASE,
    "/api/proxmenux/": BASE,
    "/api/updates/post-install": BASE,
    "/api/security/": BASE,
    "/api/ssl/": BASE,
    "/api/terminal/": BASE,
    "/api/lxc-updates/": BASE,
    "/api/apps/github-token": BASE,
    "/api/apps/categories": BASE,
    "/api/notifications/status": BASE,
    "/api/notifications/history": BASE,
    # General, and the pages that show the same data.
    "/api/storage/summary": ("general",),
    "/api/network/summary": ("general",),
    "/api/temperature/": ("general",),
    "/api/processes": ("general",),
    "/api/prometheus": ("general",),
    "/api/node/metrics": ("general", "node"),
    "/api/network/<interface_name>/metrics": ("general", "node"),
    "/api/proxmox-storage": ("general", "node"),
    "/api/pbs/status": ("general", "backup", "datastores", "tasks"),
    "/api/vms": ("general", "guests", "apps"),
    # Apps and the Menux catalog.
    "/api/apps/": ("apps", "guests", "menux"),
    "/api/apps/custom-links": ("apps",),
    "/api/catalog/": ("menux",),
    "/api/oci/": ("apps", "menux"),
    "/api/vms/modal-cache-all": ("guests", "apps", "menux"),
    "/api/vms/<int:vmid>": ("guests", "apps", "menux"),
    "/api/vms/<int:vmid>/apps": ("guests", "apps", "menux"),
    # VMs and LXC.
    "/api/vms/<int:vmid>/": ("guests",),
    "/api/lxc/": ("guests",),
    "/api/backup-storages": ("guests", "backup"),
    # Node: storage, network and hardware. On a Proxmox Backup Server the
    # Datastores page shows the disks and pools.
    "/api/storage": ("node", "datastores"),
    "/api/network": ("node",),
    "/api/hardware": ("node",),
    "/api/gpu/": ("node",),
    "/api/disk/": ("node", "datastores"),
    "/api/mounts": ("node", "datastores"),
    "/api/managed-installs": ("node",),
    # Backups.
    "/api/host-backups/": ("backup",),
    "/api/vm-backup-jobs": ("backup",),
    "/api/vm-backup-storages": ("backup",),
    "/api/pbs/servers": ("backup", "datastores", "tasks"),
    "/api/backups": ("backup", "logs"),
    # Logs.
    "/api/logs": ("logs",),
    "/api/events": ("logs",),
    "/api/task-log/": ("logs", "guests"),
    "/api/notifications": ("logs",),
}

# Everything else, by rule prefix: the longest one that matches wins.
_ACTION = {
    # Accounts and the Monitor itself.
    "/api/auth/": "admin",
    "/api/auth/change-password": SELF,
    "/api/auth/profile": SELF,
    "/api/ssl/": "admin",
    "/api/monitor-links": "admin",
    "/api/plugins": "admin",
    "/api/apps/custom-links": "admin",
    "/api/apps/github-token": "admin",
    "/api/notifications/": "admin",
    "/api/health/": "admin",
    "/api/health/reboot-after-update": "update",
    "/api/security/": "admin",
    "/api/security/lynis/": "execute",
    "/api/audit/": "admin",
    "/api/audit/run": "execute",
    "/api/proxmenux/snippets-storage": "admin",
    "/api/system/power/": "admin",
    "/api/plain-lxc/v1/": "admin",
    "/api/cloud-vm/v1/": "admin",
    "/api/zfs-boot/v1/": "admin",
    # The collections of the Catalog are the own state of the signed-in
    # account, like its password: anyone signed in keeps their own, and a
    # Monitor without accounts keeps them for its one local owner. A
    # read_only token only reads them.
    "/api/catalog/collections": SELF,
    "/api/catalog/refresh": "execute",
    # Scripts and tools.
    "/api/storage/cleanup/": "admin",
    "/api/storage/analysis/": "admin",
    "/api/storage/contents/": "admin",
    "/api/storage/smart/": "execute",
    "/api/managed-installs/refresh": "execute",
    "/api/oci/deploy": "execute",
    # Logging a Secure Gateway in joins the host's network to a tailnet, as
    # deploying the LXC one does (admin, enforced in /api/oci/deploy).
    "/api/oci/oci-gateway/<int:vmid>/connect": "admin",
    "/api/oci/oci-gateway/<int:vmid>/update-auth-key": "admin",
    "/api/oci/oci-gateway/<int:vmid>/apply-settings": "admin",
    "/api/oci/installed/<app_id>/update-auth-key": "admin",
    # VMs, LXC and their apps.
    "/api/vms/<int:vmid>/remove": "admin",
    "/api/vms/<int:vmid>/disable-removal-protection": "admin",
    "/api/vms/<int:vmid>/firewall/objects": "admin",
    "/api/vms/<int:vmid>/firewall/rules": "admin",
    "/api/vms/<int:vmid>/firewall/settings": "admin",
    "/api/vms/<int:vmid>/": "guests",
    "/api/lxc/<int:vmid>/": "guests",
    "/api/lxc/<int:vmid>/config-files": "admin",
    "/api/lxc/<int:vmid>/log-files": "admin",
    # Restoring the mark rewrites the Notes, as editing them does.
    "/api/lxc/<int:vmid>/oci-mark": "guests",
    "/api/oci/installed/": "guests",
    # Confirming that a container is the app's own lets it be managed as a guest.
    "/api/oci/installed/<app_id>/adopt": "guests",
    # Backups.
    "/api/host-backups/": "backup",
    # An export is only there to be downloaded.
    "/api/host-backups/remote-archives/export": "admin",
    # Where backups go and the PBS key they are encrypted with are chosen
    # by an administrator: a backup holds the secrets of the host.
    "/api/host-backups/destinations/local": "admin",
    "/api/host-backups/destinations/borg": "admin",
    "/api/host-backups/destinations/pbs": "admin",
    "/api/host-backups/ssh-keys/generate": "admin",
    "/api/host-backups/usb-drives/format": "admin",
    "/api/host-backups/pbs-encryption/import": "admin",
    "/api/host-backups/pbs-encryption/remove": "admin",
    "/api/host-backups/pbs-encryption/set-escrow-mode": "admin",
    "/api/host-backups/pbs-encryption/passphrase": "admin",
    "/api/host-backups/pbs-recovery/setup": "admin",
    "/api/host-backups/pbs-recovery/restore": "admin",
    # Restoring a host backup rewrites the host as root, whatever it holds.
    "/api/host-backups/restore/prepare": "admin",
    "/api/host-backups/restore/cleanup": "admin",
    "/api/host-backups/archives/<path:archive_id>/preflight": "admin",
    "/api/host-backups/archives/<path:archive_id>/prepare-restore": "admin",
    "/api/vm-backup-jobs": "backup",
    "/api/vm-backup-storages/": "backup",
    # A saved connection carries its API token.
    "/api/pbs/servers": "admin",
    "/api/vms/<int:vmid>/backup": "backup",
    "/api/vms/<int:vmid>/backups/": "backup",
    # Updates.
    "/api/system/pve-update": "update",
    "/api/system/updates/refresh-check": "update",
    "/api/proxmenux/self-update/": "update",
    "/api/lxc-updates/": "update",
    "/api/lxc/<int:vmid>/oci-update-protection": "update",
    "/api/lxc-apps/dockerhub-tag-preview": "update",
    "/api/vms/<int:vmid>/updates/": "update",
    "/api/vms/<int:vmid>/bulk-update": "update",
    "/api/oci/installed/<app_id>/update": "update",
    # Terminals, scripts and updates ask for a ticket first.
    "/api/terminal/ticket": TICKET,
}

# Actions whose need depends on the method of the exact rule.
_METHOD_ACTION = {
    ("POST", "/api/qemu/<int:vmid>/updates"): "admin",
    ("PUT", "/api/qemu/<int:vmid>/updates"): "admin",
    # Removing an app destroys its container, as removing a guest does.
    ("DELETE", "/api/oci/installed/<app_id>"): "admin",
}


def permissions_of(profile):
    custom = parse_custom(profile)
    if custom is not None:
        areas, actions = custom
        return frozenset({"view"} | {"area." + a for a in areas} | set(actions))
    return PROFILES.get(profile, frozenset())


def _longest(table, rule):
    matches = [prefix for prefix in table if rule == prefix or rule.startswith(prefix)
               and (prefix.endswith("/") or rule[len(prefix)] == "/")]
    return max(matches, key=len) if matches else None


def read_areas(rule):
    """The areas whose pages read `rule` (BASE for every page), or None when
    the route is not listed."""
    prefix = _longest(_AREA, rule)
    return _AREA[prefix] if prefix is not None else None


def classify(rule, method):
    """The need of a route, or None when it is not listed."""
    method = (method or "GET").upper()
    if method in _READ_METHODS:
        return _READING.get(rule, "view")
    if (method, rule) in _METHOD_ACTION:
        return _METHOD_ACTION[(method, rule)]
    prefix = _longest(_ACTION, rule)
    return _ACTION[prefix] if prefix is not None else None


def required(rule, method):
    """The need of a route: what is not listed needs `admin`."""
    return classify(rule, method) or "admin"


def allows(permissions, need, signed_in=False, areas=BASE, scope=None):
    """Whether `permissions` meet `need`; a reading needs one of `areas`, or
    any area for BASE. `scope` is the real scope of the verified token, if
    any: a `read_only` token never changes the own state of its account."""
    if need == "view":
        if "view" not in permissions:
            return False
        return not areas or any("area." + area in permissions for area in areas)
    if need == SELF:
        if scope == "read_only":
            return False
        return signed_in or "admin" in permissions
    if need == TICKET:
        return bool(permissions & {"execute", "guests", "update", "terminal", "backup"})
    return need in permissions
