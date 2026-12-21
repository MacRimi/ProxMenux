#!/usr/bin/env python3
"""Resolve the effective OCI process after Compose runtime overrides."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

from oci_ui import translate


class RuntimeResolutionError(RuntimeError):
    pass


def _member(archive: tarfile.TarFile, name: str) -> tarfile.TarInfo:
    for item in archive.getmembers():
        if item.name.lstrip("./") == name:
            return item
    raise RuntimeResolutionError(f"{translate('Not found in the OCI archive:')} {name}")


def _json_member(archive: tarfile.TarFile, name: str) -> dict[str, Any]:
    source = archive.extractfile(_member(archive, name))
    if source is None:
        raise RuntimeResolutionError(f"{translate('Cannot read')} {name}")
    value = json.load(source)
    if not isinstance(value, dict):
        raise RuntimeResolutionError(f"{translate('Not a JSON object:')} {name}")
    return value


def _blob_name(digest: str) -> str:
    algorithm, separator, value = digest.partition(":")
    if separator != ":" or algorithm != "sha256" or len(value) != 64:
        raise RuntimeResolutionError(f"{translate('Unsupported OCI digest:')} {digest}")
    return f"blobs/sha256/{value}"


def image_entrypoint(archive_path: Path) -> list[str]:
    with tarfile.open(archive_path, mode="r:*") as archive:
        index = _json_member(archive, "index.json")
        manifests = index.get("manifests") or []
        if len(manifests) != 1:
            raise RuntimeResolutionError(translate("The OCI archive does not contain exactly one manifest"))
        manifest = _json_member(archive, _blob_name(str(manifests[0]["digest"])))
        config = _json_member(archive, _blob_name(str(manifest["config"]["digest"])))
    entrypoint = (config.get("config") or {}).get("Entrypoint") or []
    if isinstance(entrypoint, str):
        return [entrypoint]
    if not isinstance(entrypoint, list) or not all(isinstance(item, str) for item in entrypoint):
        raise RuntimeResolutionError(translate("Invalid OCI Entrypoint"))
    return entrypoint


def _layer_entries(archive: tarfile.TarFile, descriptor: dict[str, Any], read=frozenset(), texts=None):
    """Names in one image layer, decompressed as its media type says. The text
    of a small regular file named in `read` goes into `texts`."""
    member = _member(archive, _blob_name(str(descriptor["digest"])))
    source = archive.extractfile(member)
    if source is None:
        raise RuntimeResolutionError(f"{translate('Cannot read')} {member.name}")
    media = str(descriptor.get("mediaType", ""))
    if "zstd" in media:
        process = subprocess.Popen(["zstd", "-dc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
        feeder = threading.Thread(target=lambda: (shutil.copyfileobj(source, process.stdin), process.stdin.close()),
                                  daemon=True)
        feeder.start()
        try:
            with tarfile.open(fileobj=process.stdout, mode="r|") as layer:
                for item in layer:
                    _read_small(layer, item, read, texts)
                    yield item
        finally:
            process.stdout.close()
            process.wait()
            feeder.join()
        return
    with tarfile.open(fileobj=source, mode="r|gz" if "gzip" in media else "r|") as layer:
        for item in layer:
            _read_small(layer, item, read, texts)
            yield item


def _read_small(layer: tarfile.TarFile, item: tarfile.TarInfo, read, texts) -> None:
    name = "/".join(part for part in item.name.split("/") if part not in ("", "."))
    if read and texts is not None and item.isfile() and item.size <= 65536 and name in read:
        handle = layer.extractfile(item)
        texts[name] = handle.read().decode("utf-8", "replace") if handle else ""


def missing_user_databases(archive_path: Path) -> list[str]:
    """Files Proxmox needs to resolve the image User, absent from its rootfs.

    Proxmox VE resolves a User through /etc/passwd and /etc/group inside the
    image, even a numeric one, and refuses to create the container without
    them. An image built from scratch often has neither."""
    with tarfile.open(archive_path, mode="r:*") as archive:
        index = _json_member(archive, "index.json")
        manifests = index.get("manifests") or []
        if len(manifests) != 1:
            raise RuntimeResolutionError(translate("The OCI archive does not contain exactly one manifest"))
        manifest = _json_member(archive, _blob_name(str(manifests[0]["digest"])))
        config = _json_member(archive, _blob_name(str(manifest["config"]["digest"])))
        if not (config.get("config") or {}).get("User"):
            return []
        state = {"etc/passwd": None, "etc/group": None}
        # The topmost layer that names a path decides whether it exists.
        for descriptor in reversed(manifest.get("layers") or []):
            pending = [path for path, found in state.items() if found is None]
            if not pending:
                break
            names = {item.name.removeprefix("./").strip("/") for item in _layer_entries(archive, descriptor)}
            for path in pending:
                folder, _, leaf = path.rpartition("/")
                if path in names:
                    state[path] = True
                elif (f"{folder}/.wh.{leaf}" in names or f"{folder}/.wh..wh..opq" in names
                      or f".wh.{folder}" in names):
                    state[path] = False
        return ["/" + path for path, found in state.items() if not found]




# The distributions Proxmox VE sets up, with the os-release IDs it maps to
# them (PVE::LXC::Setup), and the files its fallback detection looks for.
PVE_OSTYPES = {"alpine", "archlinux", "centos", "debian", "devuan", "fedora", "gentoo", "nixos",
               "openeuler", "opensuse", "ubuntu", "opensuse-leap", "opensuse-tumbleweed",
               "opensuse-slowroll", "openEuler", "arch", "sles", "rocky", "almalinux"}
PVE_FALLBACK_FILES = ("etc/lsb-release", "etc/debian_version", "etc/devuan_version", "etc/SuSE-brand",
                      "etc/SuSE-release", "etc/fedora-release", "etc/centos-release", "etc/redhat-release",
                      "etc/arch-release", "etc/alpine-release", "etc/gentoo-release", "etc/openEuler-release",
                      "nix/store")


def os_release_fields(text: str) -> dict[str, str]:
    fields = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.isidentifier():
            fields[key] = value.strip().strip('"').strip("'")
    return fields


def choose_pve_ostype(os_release: Optional[str], present: set[str]) -> str:
    """"unmanaged" for an image Proxmox VE refuses to create: its os-release
    names a distribution PVE does not set up, such as a Docker Hardened Image
    (ID=dhi), and none of the files its fallback detection looks for is
    there. PVE always detects the distribution itself and only skips that
    for an unmanaged container. "" when its own detection works."""
    if os_release is None:
        return ""
    image_id = os_release_fields(os_release).get("ID", "")
    if not image_id or image_id in PVE_OSTYPES or present & set(PVE_FALLBACK_FILES):
        return ""
    return "unmanaged"


def image_pve_ostype(archive_path: Path) -> str:
    """choose_pve_ostype for an OCI archive: its os-release and the files that
    tell its distribution, as the layers leave them."""
    wanted = {"etc/os-release", "usr/lib/os-release", *PVE_FALLBACK_FILES}
    with tarfile.open(archive_path, mode="r:*") as archive:
        index = _json_member(archive, "index.json")
        manifests = index.get("manifests") or []
        if len(manifests) != 1:
            raise RuntimeResolutionError(translate("The OCI archive does not contain exactly one manifest"))
        manifest = _json_member(archive, _blob_name(str(manifests[0]["digest"])))
        tree = _image_tree(archive, manifest, read={"etc/os-release", "usr/lib/os-release"})
    present = {path for path in wanted if image_has_file({k: v[:2] for k, v in tree.items()}, "/" + path)}
    text = None
    for path in ("etc/os-release", "usr/lib/os-release"):
        if image_has_file({k: v[:2] for k, v in tree.items()}, "/" + path):
            entry = tree.get(path)
            if entry and entry[0] == "file":
                text = entry[2]
            elif entry and entry[0] == "link":
                target = tree.get("usr/lib/os-release")
                text = target[2] if target and target[0] == "file" else None
            break
    return choose_pve_ostype(text, present)


def image_start_command(archive_path: Path) -> list[str]:
    """What the image runs by default: its Entrypoint followed by its Cmd."""
    with tarfile.open(archive_path, mode="r:*") as archive:
        index = _json_member(archive, "index.json")
        manifests = index.get("manifests") or []
        if len(manifests) != 1:
            return []
        manifest = _json_member(archive, _blob_name(str(manifests[0]["digest"])))
        config = (_json_member(archive, _blob_name(str(manifest["config"]["digest"]))).get("config") or {})
    words = []
    for key in ("Entrypoint", "Cmd"):
        value = config.get(key) or []
        value = [value] if isinstance(value, str) else value
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return []
        words += value
    return words

def _image_tree(archive: tarfile.TarFile, manifest: dict[str, Any], read=frozenset()) -> dict[str, tuple]:
    """Every path of the image rootfs as the layers leave it, with whiteouts
    applied: name -> (kind, link target), and the text of the files in
    `read` as a third field."""
    tree: dict[str, tuple] = {}
    for descriptor in manifest.get("layers") or []:
        added: dict[str, tuple] = {}
        removed: list[str] = []
        opaque: list[str] = []
        texts: dict[str, str] = {}
        for item in _layer_entries(archive, descriptor, read, texts):
            name = "/".join(part for part in item.name.split("/") if part not in ("", "."))
            folder, _, leaf = name.rpartition("/")
            if leaf == ".wh..wh..opq":
                opaque.append(folder)
            elif leaf.startswith(".wh."):
                removed.append(f"{folder}/{leaf[4:]}" if folder else leaf[4:])
            elif name:
                kind = "link" if item.issym() else "dir" if item.isdir() else "file"
                added[name] = (kind, item.linkname if item.issym() else "")
                if name in read and kind == "file":
                    added[name] += (texts.get(name, ""),)
        for folder in opaque:
            prefix = folder + "/" if folder else ""
            for key in [key for key in tree if key.startswith(prefix)]:
                del tree[key]
        for path in removed:
            for key in [key for key in tree if key == path or key.startswith(path + "/")]:
                del tree[key]
        tree.update(added)
    return tree


def image_has_file(tree: dict[str, tuple[str, str]], path: str) -> Optional[bool]:
    """Whether an absolute path exists in the image, following its symlinks.
    None when it cannot be decided, so that a doubt never blocks anything."""
    if not path.startswith("/"):
        return None
    pending = [part for part in path.split("/") if part]
    current: list[str] = []
    hops = 0
    while pending:
        part = pending.pop(0)
        if part == ".":
            continue
        if part == "..":
            if current:
                current.pop()
            continue
        name = "/".join(current + [part])
        entry = tree.get(name)
        if entry is None:
            if any(key.startswith(name + "/") for key in tree):
                current.append(part)
                continue
            return False
        if entry[0] == "link":
            hops += 1
            if hops > 40:
                return None
            target = entry[1]
            pending = [p for p in target.split("/") if p] + pending
            if target.startswith("/"):
                current = []
            continue
        current.append(part)
    return True


def missing_start_file(archive_path: Path, command: str) -> Optional[str]:
    """The program a start command runs when the image does not contain it.

    A start command changed in Proxmox is kept on the rebuilt container, but a
    file added inside the old container is not: the new rootfs is the image.
    Returns None when the program exists, the command is relative or nothing
    can be decided."""
    try:
        words = shlex.split(command or "")
    except ValueError:
        return None
    if not words or not words[0].startswith("/"):
        return None
    with tarfile.open(archive_path, mode="r:*") as archive:
        index = _json_member(archive, "index.json")
        manifests = index.get("manifests") or []
        if len(manifests) != 1:
            return None
        manifest = _json_member(archive, _blob_name(str(manifests[0]["digest"])))
        tree = _image_tree(archive, manifest)
    return words[0] if image_has_file(tree, words[0]) is False else None


USER_DATABASES = {
    "etc/passwd": b"root:x:0:0:root:/root:/sbin/nologin\n",
    "etc/group": b"root:x:0:\n",
}


def _tar_entry(name: str, kind: bytes, mode: int, size: int = 0) -> tarfile.TarInfo:
    entry = tarfile.TarInfo(name)
    entry.type, entry.mode, entry.size = kind, mode, size
    entry.uid = entry.gid = entry.mtime = 0
    entry.uname = entry.gname = "root"
    return entry


def add_user_databases(source: Path, destination: Path) -> list[str]:
    """Copy of an image with a top layer that adds the /etc/passwd and
    /etc/group it lacks, holding only root.

    Only a numeric User is resolved this way: Proxmox VE then applies the
    UID and GID as given, as Docker does for a user absent from the image."""
    missing = missing_user_databases(source)
    if not missing:
        return []
    with tarfile.open(source, mode="r:*") as archive:
        index = _json_member(archive, "index.json")
        manifest_descriptor = (index.get("manifests") or [{}])[0]
        manifest = _json_member(archive, _blob_name(str(manifest_descriptor["digest"])))
        config = _json_member(archive, _blob_name(str(manifest["config"]["digest"])))
        user = str((config.get("config") or {}).get("User", ""))
        if not all(part.isdigit() for part in user.split(":", 1)):
            raise RuntimeResolutionError(translate("The image user is not numeric:") + " " + user)

        layer = io.BytesIO()
        with tarfile.open(fileobj=layer, mode="w", format=tarfile.PAX_FORMAT) as files:
            files.addfile(_tar_entry("etc", tarfile.DIRTYPE, 0o755))
            for path in missing:
                body = USER_DATABASES[path.lstrip("/")]
                files.addfile(_tar_entry(path.lstrip("/"), tarfile.REGTYPE, 0o644, len(body)), io.BytesIO(body))
        blobs: dict[str, bytes] = {}

        def blob(data: bytes) -> dict[str, Any]:
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            blobs[digest] = data
            return {"digest": digest, "size": len(data)}

        layer_data = layer.getvalue()
        docker = "docker" in str(manifest.get("mediaType", ""))
        layer_descriptor = blob(layer_data)
        layer_descriptor["mediaType"] = ("application/vnd.docker.image.rootfs.diff.tar" if docker
                                         else "application/vnd.oci.image.layer.v1.tar")
        config.setdefault("rootfs", {"type": "layers", "diff_ids": []}).setdefault("diff_ids", []).append(
            layer_descriptor["digest"])
        if isinstance(config.get("history"), list):
            config["history"].append({"created_by": "ProxMenux: " + " ".join(missing) + " for Proxmox VE"})
        manifest["layers"] = list(manifest.get("layers") or []) + [layer_descriptor]
        manifest["config"] = {**manifest["config"], **blob(json.dumps(config).encode())}
        index["manifests"] = [{**manifest_descriptor, **blob(json.dumps(manifest).encode())}]
        index_data = json.dumps(index).encode()

        partial = destination.with_name(destination.name + ".partial")
        try:
            with tarfile.open(partial, mode="w", format=tarfile.PAX_FORMAT) as output:
                for member in archive:
                    if member.name.removeprefix("./") == "index.json":
                        continue
                    output.addfile(member, archive.extractfile(member) if member.isfile() else None)
                for digest, data in blobs.items():
                    output.addfile(_tar_entry(_blob_name(digest), tarfile.REGTYPE, 0o644, len(data)), io.BytesIO(data))
                output.addfile(_tar_entry("index.json", tarfile.REGTYPE, 0o644, len(index_data)),
                               io.BytesIO(index_data))
            os.replace(partial, destination)
        finally:
            partial.unlink(missing_ok=True)
    return missing



@contextlib.contextmanager
def creatable_archive(archive: Path, *, paths_prepared: bool = False):
    """The archive Proxmox VE can create a container from: the image itself,
    or a temporary copy with the /etc/passwd and /etc/group it lacks, removed
    afterwards. The image and its digest stay as they were downloaded."""
    archive = Path(archive)
    descriptor, name = tempfile.mkstemp(prefix=f".{archive.stem}.user-databases-", suffix=".tar",
                                        dir=archive.parent)
    os.close(descriptor)
    copy = Path(name)
    compatible = copy.with_name(copy.name + '.paths.tar')
    try:
        # Local import avoids a module cycle with the streaming tar helpers.
        import oci_layer_paths
        prepared = None if paths_prepared else oci_layer_paths.prepare(archive, compatible)
        source = compatible if prepared else archive
        if add_user_databases(source, copy):
            copy.chmod(0o644)
            yield copy
        else:
            yield source
    finally:
        compatible.unlink(missing_ok=True)
        copy.unlink(missing_ok=True)

def _arguments(value: Any, label: str) -> list[str]:
    if isinstance(value, str):
        return shlex.split(value)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise RuntimeResolutionError(f"{translate('The Compose value must be text or a list:')} {label}")


def effective_entrypoint(
    archive_path: Path,
    command: Any,
    compose_entrypoint: Any = None,
) -> str:
    entrypoint = (
        image_entrypoint(archive_path)
        if compose_entrypoint is None
        else _arguments(compose_entrypoint, "entrypoint")
    )
    if command is None:
        arguments: list[str] = []
    elif isinstance(command, str):
        arguments = shlex.split(command)
    elif isinstance(command, list) and all(isinstance(item, str) for item in command):
        arguments = command
    else:
        raise RuntimeResolutionError(f"{translate('The Compose value must be text or a list:')} command")
    process = entrypoint + arguments
    if not process:
        raise RuntimeResolutionError(translate("The Entrypoint/Cmd combination is empty"))
    return " ".join(lxc_init_word(item) for item in process)


def lxc_init_word(item: str) -> str:
    """One argument as LXC splits lxc.init.cmd: a word is either bare or
    wrapped whole in one kind of quote, with no escapes and no joined parts."""
    if item and shlex.quote(item) == item:
        return item
    if "'" not in item:
        return f"'{item}'"
    if '"' not in item:
        return f'"{item}"'
    raise RuntimeResolutionError(
        f"{translate('An argument of the command uses both single and double quotes, which LXC cannot start:')} {item}")


def home_directory(passwd_path: Path, uid: int) -> str | None:
    """Read a regular image passwd file; only an absent UID defaults to /."""
    if uid < 0:
        return None
    # The caller supplies <mounted rootfs>/etc/passwd. Pin etc so an image
    # symlink or a rename during lookup cannot redirect the host-side read.
    directory = os.open(passwd_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.stat(passwd_path.name, dir_fd=directory, follow_symlinks=False).st_mode):
            return None
        descriptor = os.open(
            passwd_path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
        )
        try:
            # Recheck the opened object, not its name; a FIFO replacement
            # must neither block open() nor reach a read operation.
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            with os.fdopen(descriptor, encoding="utf-8", closefd=False) as stream:
                content = stream.read()
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)
    for line in content.splitlines():
        fields = line.split(":")
        if len(fields) < 3 or fields[2] != str(uid):
            continue
        if len(fields) != 7:
            return None
        home = fields[5]
        safe = home.startswith("/") and not any(ord(char) < 32 or ord(char) == 127 for char in home)
        return home if safe else None
    return "/"


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--home":
        try:
            uid = int(sys.argv[3])
            home = home_directory(Path(sys.argv[2]), uid)
        except (OSError, ValueError) as exc:
            print(f"{translate('Cannot resolve the container home directory:')} {exc}", file=sys.stderr)
            return 1
        if home is None:
            return 1
        print(home)
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--pve-ostype":
        try:
            print(image_pve_ostype(Path(sys.argv[2])))
        except (OSError, ValueError, tarfile.TarError, RuntimeResolutionError) as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--user-databases":
        try:
            missing = missing_user_databases(Path(sys.argv[2]))
        except (OSError, tarfile.TarError, json.JSONDecodeError, KeyError, RuntimeResolutionError) as exc:
            print(f"{translate('Cannot read the OCI archive:')} {exc}", file=sys.stderr)
            return 1
        if missing:
            print(" ".join(missing))
            return 3
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "--add-user-databases":
        try:
            print(" ".join(add_user_databases(Path(sys.argv[2]), Path(sys.argv[3]))))
        except (OSError, tarfile.TarError, json.JSONDecodeError, KeyError, RuntimeResolutionError) as exc:
            print(f"{translate('Cannot prepare the OCI archive:')} {exc}", file=sys.stderr)
            return 1
        return 0
    if len(sys.argv) not in (3, 4):
        print(
            f"{translate('Usage:')} {sys.argv[0]} OCI_ARCHIVE COMMAND_JSON [ENTRYPOINT_JSON]",
            file=sys.stderr,
        )
        return 2
    try:
        command = json.loads(sys.argv[2])
        compose_entrypoint = json.loads(sys.argv[3]) if len(sys.argv) == 4 else None
        print(effective_entrypoint(Path(sys.argv[1]), command, compose_entrypoint))
    except (OSError, tarfile.TarError, json.JSONDecodeError, KeyError, RuntimeResolutionError) as exc:
        print(f"{translate('Cannot apply the Compose command:')} {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
