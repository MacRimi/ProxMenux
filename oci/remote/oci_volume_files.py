#!/usr/bin/env python3
"""Files an application keeps outside its volumes, such as the settings file
AnythingLLM writes next to its code, kept in a data volume instead.

The recipe declares them in `installer_profile.volume_files`, each with the
`container_path` the application reads and writes and the `volume_path`
where it is kept, inside a volume of the recipe. The container reaches the
kept file through a link at its path, so a new image does not take the file
back to the defaults it ships. The volume starts with the file the image
ships there, or with the one the old container kept in its rootfs. A volume
just filled with the data of the image holds the copy the image keeps there,
never one of the user: the file the application reads takes its place.
The file the old container kept in its rootfs is the one the application
read, so it also takes the place of a different one the volume holds; that
one, like anything else the volume holds there that is not a regular file,
is kept next to it with the suffix `.before-update`, never over an earlier
one.

A mount at that path, such as a line the user added in Proxmox, holds the
file instead: nothing is linked or copied then. A volume the host cannot
write to, such as a share that maps root to another user, leaves the file
in the rootfs, as it was before the recipe declared it.

Only a recipe of a single container declares them: the members of a stack
are made from their own recipes, which do not carry the declaration."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys

from oci_rootfs_paths import resolve

KEY = 'volume_files'
# What the volume held in place of the file the container uses, kept next to it.
PREVIOUS_SUFFIX = '.before-update'
CHUNK = 1 << 20
# What the user is told, one line each on the output of `link`: the kind and
# the container path it concerns.
KEPT_PREVIOUS = 'kept-previous'
NOT_LINKED = 'not-linked'


def normalized(path):
    """An absolute container path without empty, `.` or `..` components."""
    if not isinstance(path, str) or not path.startswith('/') or '\0' in path or '\n' in path:
        raise ValueError(f'Invalid container path: {path!r}')
    parts = [part for part in path.split('/') if part]
    if not parts or any(part in ('.', '..') for part in parts):
        raise ValueError(f'Invalid container path: {path!r}')
    return '/' + '/'.join(parts)


def inside(path, parent):
    """Whether `path` is `parent` or below it."""
    parent = parent.rstrip('/') or '/'
    return path == parent or path.startswith(parent + '/') or parent == '/'


def entries(template):
    """The files the recipe keeps in a volume, checked. Raises ValueError for
    an entry that does not name two different files, the second one inside
    a volume of the recipe and the first one outside them all."""
    profile = ((template or {}).get('proxmox') or {}).get('installer_profile') or {}
    declared = profile.get(KEY) or []
    if not isinstance(declared, list):
        raise ValueError(f'{KEY} must be a list')
    services = ((template or {}).get('compose_stack') or {}).get('services')
    if declared and isinstance(services, list) and len(services) > 1:
        raise ValueError(f'{KEY} is not supported in a stack')
    volumes = [normalized(volume['container_path'])
               for volume in ((template or {}).get('container_contract') or {}).get('volumes') or []
               if isinstance(volume, dict) and isinstance(volume.get('container_path'), str)]
    result = []
    for item in declared:
        if not isinstance(item, dict):
            raise ValueError(f'Invalid {KEY} entry: {item!r}')
        path, kept = normalized(item.get('container_path')), normalized(item.get('volume_path'))
        if not any(kept != volume and inside(kept, volume) for volume in volumes):
            raise ValueError(f'The kept file is not inside a volume of the recipe: {kept}')
        if any(inside(path, volume) for volume in volumes):
            raise ValueError(f'The file is already inside a volume of the recipe: {path}')
        if inside(kept, path):
            raise ValueError(f'The kept file is inside the path it replaces: {kept}')
        result.append({'container_path': path, 'volume_path': kept})
    return result


def mount_targets(deployment, config_lines=()):
    """The container paths something is mounted on: the mounts of the
    deployment, its own raw lines and the lines of a configuration."""
    targets = []
    for mount in (deployment or {}).get('mounts') or []:
        if isinstance(mount, dict) and isinstance(mount.get('container_path'), str):
            targets.append(mount['container_path'])
    for line in [*((deployment or {}).get('custom_lxc') or []), *config_lines]:
        if not isinstance(line, str):
            continue
        key, _, value = line.partition(':')
        key = key.strip()
        if key == 'lxc.mount.entry':
            fields = value.split()
            if len(fields) >= 2:
                targets.append('/' + fields[1].lstrip('/'))
        elif key.startswith('mp') and key[2:].isdigit():
            for option in value.strip().split(','):
                if option.startswith('mp='):
                    targets.append(option[3:])
    found = []
    for target in targets:
        try:
            found.append(normalized(target))
        except ValueError:
            continue
    return found


def held(path, deployment, config_lines=()):
    """Whether a mount holds the file or a folder above it."""
    return any(inside(path, target) for target in mount_targets(deployment, config_lines))


def volume_mount(kept, deployment):
    """The writable mount of the deployment the kept file lives in, the
    innermost one. None when the installation has no such mount."""
    found = None
    for mount in (deployment or {}).get('mounts') or []:
        try:
            target = normalized(mount.get('container_path'))
        except (AttributeError, ValueError):
            continue
        if kept != target and inside(kept, target) and (found is None or len(target) > len(found[0])):
            found = (target, mount)
    if found is None or found[1].get('read_only'):
        return None
    return found[1]


def pending(template, deployment, config_lines=()):
    """The declared files the installation keeps in one of its volumes: those
    no mount holds and whose volume is mounted and writable."""
    return [entry for entry in entries(template)
            if not held(entry['container_path'], deployment, config_lines)
            and volume_mount(entry['volume_path'], deployment) is not None]


def regular_file(rootfs, path):
    """Whether the rootfs holds a regular file at the path, reached without
    following any link the container could have placed on the way."""
    current = Path(rootfs)
    parts = [part for part in normalized(path).split('/') if part]
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return False
        last = index == len(parts) - 1
        if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) if last else stat.S_ISDIR(info.st_mode)):
            return False
    return True


def _write(source_fd, target, mode, owner):
    os.lseek(source_fd, 0, os.SEEK_SET)
    while True:
        chunk = os.read(source_fd, CHUNK)
        if not chunk:
            break
        view = memoryview(chunk)
        while view:
            view = view[os.write(target, view):]
    os.fchown(target, *owner)
    os.fchmod(target, mode)


def _copy(source_fd, destination, mode, owner):
    """Write what `source_fd` holds into a new file, never through a link.
    Nothing is left at `destination` when it cannot be written whole."""
    target = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        _write(source_fd, target, mode, owner)
    except BaseException:
        os.close(target)
        _remove(destination)
        raise
    os.close(target)


def _replace(source_fd, destination, mode, owner):
    """Put what `source_fd` holds at `destination`, in place of what is
    there, only once it is written whole."""
    temporary = destination + '.proxmenux-new'
    _remove(temporary)
    _copy(source_fd, temporary, mode, owner)
    try:
        os.rename(temporary, destination)
    except BaseException:
        _remove(temporary)
        raise


def _regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False


def _free_aside(destination):
    """A name next to `destination` that nothing uses yet."""
    candidate, number = destination + PREVIOUS_SUFFIX, 1
    while os.path.lexists(candidate):
        candidate, number = f'{destination}{PREVIOUS_SUFFIX}.{number}', number + 1
    return candidate


def _set_aside(source_fd, destination, mode, owner):
    """Put what `source_fd` holds at `destination` and keep what was there,
    whatever it is, next to it under a free name, which is returned. Nothing
    changes when it cannot be done whole."""
    temporary = destination + '.proxmenux-new'
    _remove(temporary)
    _copy(source_fd, temporary, mode, owner)
    aside = _free_aside(destination)
    try:
        os.rename(destination, aside)
    except BaseException:
        _remove(temporary)
        raise
    try:
        os.rename(temporary, destination)
    except BaseException:
        _remove(temporary)
        os.rename(aside, destination)
        raise
    return aside


def _remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _same_content(first_fd, second_path):
    try:
        second_fd = os.open(second_path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        if os.fstat(first_fd).st_size != os.fstat(second_fd).st_size:
            return False
        os.lseek(first_fd, 0, os.SEEK_SET)
        while True:
            one, two = os.read(first_fd, CHUNK), os.read(second_fd, CHUNK)
            if one != two:
                return False
            if not one:
                return True
    finally:
        os.close(second_fd)


def _make_parents(directory, top, owner):
    """Create the missing folders between the root of the volume and the
    kept file, owned like the root of the volume. Returns the folders made,
    the deepest first."""
    missing = []
    current = directory
    while not os.path.lexists(current) and current != top:
        missing.append(current)
        current = os.path.dirname(current)
    made = []
    try:
        for folder in reversed(missing):
            os.mkdir(folder, 0o755)
            made.insert(0, folder)
            os.lchown(folder, *owner)
    except BaseException:
        _remove_folders(made)
        raise
    return made


def _remove_folders(folders):
    for folder in folders:
        try:
            os.rmdir(folder)
        except OSError:
            pass


def _point(source, kept, owner):
    """Make `source` a link to `kept`, in place of the file it is, at once."""
    temporary = source + '.proxmenux-link'
    _remove(temporary)
    os.symlink(kept, temporary)
    try:
        os.lchown(temporary, *owner)
        os.rename(temporary, source)
    except BaseException:
        _remove(temporary)
        raise


def link(rootfs, template, deployment, log=print, notice=None, filled_from_image=()):
    """Keep each declared file in its volume and link the container path to
    it. Returns the container paths linked. `notice(kind, path)` hears what
    the user is told: what the volume held in place of the file the
    container uses, kept next to it, and a file left in the rootfs because
    the volume could not be written to. `filled_from_image` names the
    volumes this installation has just filled with the data of the image."""
    notice = notice or (lambda kind, path: None)
    filled = [normalized(path) for path in filled_from_image]
    rootfs = os.path.realpath(rootfs)
    carried = set(((deployment or {}).get('transaction_rootfs_carry') or {}).get('paths') or [])
    linked = []
    for entry in entries(template):
        path, kept = entry['container_path'], entry['volume_path']
        if held(path, deployment):
            log(f'A mount holds {path}; it is not linked to the volume')
            continue
        mount = volume_mount(kept, deployment)
        if mount is None:
            log(f'No writable volume holds {kept}; {path} stays in the rootfs')
            continue
        volume_root = resolve(rootfs, normalized(mount['container_path']))
        source = resolve(rootfs, path, follow_last=False)
        destination = resolve(rootfs, kept, follow_last=False)
        if not inside(destination, volume_root) or destination == volume_root:
            raise ValueError(f'The kept file is not inside its volume: {kept}')
        if not inside(source, rootfs) or inside(source, volume_root):
            raise ValueError(f'The file is not in the rootfs: {path}')
        try:
            source_info = os.lstat(source)
        except FileNotFoundError:
            source_info = None
        if source_info is not None and not stat.S_ISREG(source_info.st_mode):
            log(f'{path} is not a regular file in the new container; it is left as the image ships it')
            continue
        if not os.path.isdir(os.path.dirname(source)) or os.path.islink(os.path.dirname(source)):
            log(f'The folder of {path} is not in the new container; it is not linked to the volume')
            continue
        try:
            previous = _keep(path, kept, source, source_info, destination, volume_root, mount, path in carried,
                             any(inside(kept, volume) for volume in filled), log)
        except OSError as error:
            # A volume the host cannot write to, such as a share that maps
            # root to another user: the file stays where the image has it.
            log(f'{kept} could not be written ({error}); {path} stays in the rootfs')
            notice(NOT_LINKED, path)
            continue
        if previous:
            notice(KEPT_PREVIOUS, os.path.dirname(kept) + '/' + os.path.basename(previous))
        linked.append(path)
    return linked


def _keep(path, kept, source, source_info, destination, volume_root, mount, carried, from_image, log):
    """Keep one file in its volume and link its path to it. Whatever this
    made in the volume is taken back when it fails, so the rootfs keeps the
    file and the next update starts again from it. Returns where what the
    volume held in place of the file was kept, or None."""
    made_file, made_folders, aside = None, [], None
    # A volume mapped with its own IDs sees the owners of the rootfs
    # differently: the file takes the owner of its folder there.
    mapped = bool(mount.get('idmap'))
    source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW) if source_info is not None else None
    try:
        root_info = os.lstat(volume_root)
        regular = _regular(destination)
        if regular and from_image and source_fd is not None:
            parent = os.lstat(os.path.dirname(destination))
            owner = ((parent.st_uid, parent.st_gid) if mapped
                     else (source_info.st_uid, source_info.st_gid))
            _replace(source_fd, destination, stat.S_IMODE(source_info.st_mode), owner)
            log(f'{kept} came with the image; it takes the file '
                f'{"the old container kept" if carried else "of the image"} at {path}')
        elif regular and not (carried and source_fd is not None and not _same_content(source_fd, destination)):
            log(f'Keeping the file of the volume: {kept}')
        else:
            # The volume has no file there, or holds what the application
            # did not read: a different copy, a link or a folder. The file
            # of the container is the one kept.
            present = os.path.lexists(destination)
            if not present:
                made_folders = _make_parents(os.path.dirname(destination), volume_root,
                                             (root_info.st_uid, root_info.st_gid))
            parent = os.lstat(os.path.dirname(destination))
            if source_fd is not None:
                content, mode = source_fd, stat.S_IMODE(source_info.st_mode)
                owner = ((parent.st_uid, parent.st_gid) if mapped
                         else (source_info.st_uid, source_info.st_gid))
                origin = 'the file the old container kept' if carried else 'the file of the image'
            else:
                content, mode, owner = os.open(os.devnull, os.O_RDONLY), 0o644, (parent.st_uid, parent.st_gid)
                origin = f'an empty file: the image has no file at {path}'
            try:
                if present:
                    aside = _set_aside(content, destination, mode, owner)
                    made_file = destination
                    log(f'{kept} takes {origin}; what the volume held there is kept at {aside}')
                else:
                    _copy(content, destination, mode, owner)
                    made_file = destination
                    log(f'{kept} starts with {origin}')
            finally:
                if content is not source_fd:
                    os.close(content)
        folder = os.lstat(os.path.dirname(source))
        owner = ((source_info.st_uid, source_info.st_gid) if source_info is not None
                 else (folder.st_uid, folder.st_gid))
        _point(source, kept, owner)
    except BaseException:
        if made_file:
            _remove(made_file)
        if aside:
            try:
                os.rename(aside, destination)
            except OSError:
                pass
        _remove_folders(made_folders)
        raise
    finally:
        if source_fd is not None:
            os.close(source_fd)
    log(f'{path} links to {kept}')
    return aside


def check(template, deployment):
    """Refuse, before the container is made, a declaration the installation
    cannot follow: one that does not fit the volumes of the recipe, or one
    given to a member of a stack."""
    if entries(template) and (deployment or {}).get('stack_managed'):
        raise ValueError(f'{KEY} is not supported in a stack')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('check', 'link'):
        command = sub.add_parser(action)
        if action == 'link':
            command.add_argument('--filled-from-image', action='append', default=[])
            command.add_argument('rootfs', type=Path)
        command.add_argument('template', type=Path)
        command.add_argument('deployment', type=Path)
    args = parser.parse_args(argv)
    # The output carries only what the user is told; the rest goes to the log.
    log = lambda text: print(text, file=sys.stderr)  # noqa: E731
    try:
        template, deployment = json.loads(args.template.read_text()), json.loads(args.deployment.read_text())
        if args.action == 'check':
            check(template, deployment)
        else:
            link(args.rootfs, template, deployment, log, lambda kind, path: print(f'{kind}\t{path}', flush=True),
                 args.filled_from_image)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f'volume files: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
