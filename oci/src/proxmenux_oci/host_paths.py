"""Host directories named for a container: where a new one lands, which other
containers already use it and whether the application can write to it."""
from __future__ import annotations

from contextlib import contextmanager
import os
from typing import Any

from . import host
from .i18n import source_text, translate

SYSTEM_PATHS = ("/dev", "/proc", "/sys", "/run", "/var/run", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot")


def _from_recipe(ui) -> bool:
    from .stack import DefaultsUI
    return isinstance(ui, DefaultsUI)


# The containers a Modify is editing: the directories they mount themselves
# are not another container's.
_EDITED: tuple[str, ...] = ()


@contextmanager
def editing(vmid):
    global _EDITED
    previous = _EDITED
    if vmid is not None:
        _EDITED = (*_EDITED, str(vmid))
    try:
        yield
    finally:
        _EDITED = previous


def system_path(path: str) -> bool:
    return any(host.inside(path, root) for root in SYSTEM_PATHS)


def accept_host_path(ui, source: str, writable: bool = True) -> bool:
    """Whether the user keeps a host directory once told what is unusual
    about it: a mount point declared on the host that is not mounted, a new
    directory outside the shared root, or a directory another container
    already writes to. A missing directory below a mount point that is not
    mounted is refused: it would be hidden once the mount point is mounted.
    Paths that are not absolute are left to the validation."""
    if not isinstance(source, str) or not source.startswith("/"):
        return True
    source = os.path.normpath(source)
    unmounted = host.unmounted_mountpoint(source)
    if unmounted and not os.path.lexists(source):
        ui.message(translate("{path} is below {mountpoint}, a mount point declared in {file} that is not mounted "
                             "now. ProxMenux does not create a directory there: it would go to the disk below it "
                             "and be hidden once the mount point is mounted.\n\nMount it first or choose another "
                             "directory.").format(path=source, mountpoint=unmounted[0], file=unmounted[1]))
        return False
    if unmounted:
        text = translate("{path} is below {mountpoint}, a mount point declared in {file} that is not mounted now. "
                         "What is written there goes to the disk below it and is hidden once it is mounted."
                         "\n\nUse this directory anyway?").format(path=source, mountpoint=unmounted[0],
                                                                    file=unmounted[1])
        if not ui.confirm(text, False):
            return False
    elif not os.path.exists(source) and not host.inside(source, host.SHARED_ROOT):
        parent = host.existing_parent(source)
        filesystem = host.filesystem_at(parent)
        if filesystem:
            text = translate("{path} does not exist. ProxMenux creates it below {parent}, on the {type} filesystem "
                             "mounted at {mountpoint}.\n\nCreate this directory?").format(
                path=source, parent=parent, type=filesystem[0], mountpoint=filesystem[1])
        else:
            text = translate("{path} does not exist. ProxMenux creates it below {parent}."
                             "\n\nCreate this directory?").format(path=source, parent=parent)
        if not ui.confirm(text, True):
            return False
    if writable:
        users = host.host_bind_users(source, exclude=_EDITED, writers_only=True)
        if users:
            text = translate("{path} overlaps a host directory already mounted in: {containers}. Two applications "
                             "writing to the same directory can damage each other's data.\n\nShare this "
                             "directory?").format(path=source, containers=", ".join(f"CT {vmid}" for vmid in users))
            if not ui.confirm(text, False):
                return False
    return True


def ask_host_path(ui, text: str, default: str, writable: bool = True, alternative: str | None = None) -> str:
    """A host directory asked to the user, asked again while the user does
    not keep it. `alternative` is proposed after a refusal."""
    rejected, repeated = None, 0
    while True:
        source = ui.ask(text, default)
        if _from_recipe(ui):
            return source
        repeated = repeated + 1 if source == rejected else 0
        if repeated >= 3:
            # An interface that keeps giving the same answer is not asked forever.
            raise ValueError(translate("Choose another host directory"))
        from .custom_mounts import valid_path
        try:
            valid_path(str(source).strip())
        except ValueError as error:
            ui.message(str(error))
        else:
            if accept_host_path(ui, str(source).strip(), writable):
                return source
        rejected = source
        default = alternative if alternative and alternative != source else source


def offer_access(ui, title: str, mount: dict[str, Any], uid: int, gid: int, shift: int) -> None:
    """An existing directory the application cannot write to: offer ACL rules
    for the identity it writes with. The answer is kept in `grant_access`."""
    if host.can_write(mount["source"], uid, gid):
        return
    # The rules name the identity of the application and, in an unprivileged
    # container, the one its root has on the host.
    ids = ", ".join(str(value) for value in dict.fromkeys([uid, gid, *([shift] if shift else [])]))
    text = translate(
        "{path} already exists and belongs to another user of the host, so {app} cannot "
        "write to it.\n\nProxMenux can add access rules (ACL) to this directory, to "
        "everything inside it and to what is created there later, for the users and groups "
        "{app} runs as on the host (IDs {ids}). The owner of the files does not change and "
        "whatever reads or writes them today keeps doing so; the owner of the directory "
        "also gets access to the files {app} creates.\n\nGrant {app} access to this "
        "directory?").format(path=mount["source"], app=title, ids=ids)
    datasets = host.zfs_datasets_without_acl(mount["source"])
    if datasets:
        # A ZFS dataset keeps no ACL until it is told to.
        body, _, question = text.rpartition("\n\n")
        text = "\n\n".join([body, translate(
            "The directory is on ZFS without ACL support ({datasets}). ProxMenux turns it on "
            "for it (acltype=posixacl, xattr=sa); the permissions of the files that are there "
            "do not change.").format(datasets=", ".join(datasets)), question])
    if ui.confirm(text, True):
        mount["grant_access"] = True


def offer_host_access(ui, template: dict[str, Any], deployment: dict[str, Any], profile: dict[str, Any],
                      mounts: list[dict[str, Any]] | None = None, config: str | None = None) -> None:
    """The write check and ACL offer for the existing, writable host
    directories of a container, with the identity the installer gives the
    application (see oci_mount_idmap.application_ids). The user of the image
    is known only once it is imported: the installer checks again with it and
    warns about a directory the application cannot write to. Only the
    installer of a standalone container applies `grant_access`; the members
    of a stack are not offered it, and their installer and Modify warn."""
    if _from_recipe(ui):
        return
    from . import mount_idmap
    try:
        uid, gid = mount_idmap.application_ids(deployment, profile, config)
    except ValueError:
        return
    shift = 100000 if deployment.get("security", {}).get("unprivileged", True) is not False else 0
    title = source_text(template.get("catalog_ui", {}).get("title")) or template.get("id", "").removeprefix("image-")
    for mount in deployment.get("mounts", []) if mounts is None else mounts:
        source = str(mount.get("source") or "")
        if (mount.get("type") != "host-bind" or mount.get("read_only") or mount.get("idmap")
                or "grant_access" in mount or system_path(source)
                or system_path(str(mount.get("container_path") or "")) or not os.path.isdir(source)):
            continue
        offer_access(ui, title, mount, uid + shift, gid + shift, shift)
