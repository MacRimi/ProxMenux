#!/usr/bin/env python3
"""Image archives that ProxMenux downloaded to the template storage and that
no installation uses any more are removed after a successful operation. The
newest archive of an application that is no longer installed is kept, so it can
be installed again when the registry cannot be reached."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import time

import oci_instances as instances
from oci_installation_state import REGISTRY_TRANSIENT, image_from_archive, moved_reference, registry_cause, sha
from oci_ui import translate
from oci_image_names import NAME, archive_group

# Names given by the OCI installers and by updates; other archives are never touched.
# The archive an installation downloads: <application>_<architecture>_<digest>.tar
APP_ARCHIVE = re.compile(r'((?:image|linuxserver)-[A-Za-z0-9._-]+_[a-z0-9]+)_([0-9a-f]{16})\.tar')
UPDATE_ARCHIVE = re.compile(r'proxmenux-update-([a-z0-9]+)-([0-9a-f]{64})\.tar')
IN_PROGRESS = {'installing', 'assembling', 'updating', 'recovering'}
# A recent archive may belong to an installation that has not saved its record yet.
MIN_AGE_SECONDS = 3600
# What a killed installation leaves beside the archives: a partial download and
# its log, or the copy that adds the user databases, named after its process.
LEFTOVER = re.compile(r'.+\.(?:tar\.partial\.([0-9]+)(?:\.log)?|user-databases\.([0-9]+)\.tar(?:\.partial)?)')
# And in the staging directory: its inputs, image-volume seeds, the directory
# of its download and its import copy.
STAGING = Path('/var/tmp')
STAGING_LEFTOVER = re.compile(
    r'proxmenux-oci-(?:(?:inputs|seed|download)-[0-9]+\.[A-Za-z0-9]+|import-[A-Za-z0-9_]+)')
PROC = Path('/proc')


def safe_app(app_id):
    """The application part of an archive name, as the installer writes it."""
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', f'{app_id}\n')
    return name[:-1] if name.endswith('_') else name


def cache_group(record):
    """The name prefix of the archives of an installation: the template id,
    or the name a dedicated stack installer gave them."""
    group = archive_group(record)
    if group:
        return group
    app_id = (record.get('template') or {}).get('id')
    return safe_app(app_id) if app_id else None


def normalized_reference(reference):
    """The image a reference names, in one spelling: a digest that follows a
    tag is checked on its own, and Docker Hub names get their full form."""
    reference = moved_reference(str(reference))
    name, _, digest = reference.partition('@')
    tag = None
    if ':' in name.rsplit('/', 1)[-1]:
        name, tag = name.rsplit(':', 1)
    first = name.split('/', 1)[0]
    if '/' not in name or not ('.' in first or ':' in first or first == 'localhost'):
        name = 'docker.io/' + name
    if name.startswith('docker.io/') and name.count('/') == 1:
        name = 'docker.io/library/' + name[len('docker.io/'):]
    if tag:
        return f'{name}:{tag}'
    return f'{name}@{digest}' if digest else f'{name}:latest'


def record_reference(record):
    reference = (((record.get('template') or {}).get('container_contract') or {}).get('image') or {}).get('reference')
    return normalized_reference(reference) if isinstance(reference, str) and reference else None


def reference_file(archive):
    """The image references an archive was downloaded for, kept beside it."""
    archive = Path(archive)
    return archive.with_name(f'.{archive.name}.reference')


def noted_references(archive):
    try:
        references = json.loads(reference_file(archive).read_text()).get('references')
    except (OSError, ValueError, AttributeError):
        return []
    return [r for r in references if isinstance(r, str)] if isinstance(references, list) else []


def note_reference(archive, reference):
    """Adds the reference an archive holds the image of. The archive name holds
    the digest, so every reference noted for it names the same image."""
    path = reference_file(archive)
    if path.is_symlink() or Path(archive).is_symlink():
        raise ValueError(translate('Unsafe OCI archive path'))
    references = noted_references(archive)
    reference = normalized_reference(reference)
    if reference in references:
        return
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.proxmenux-reference-')
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump({'references': references + [reference]}, out)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def forget_references(archive):
    path = reference_file(archive)
    if not path.is_symlink():
        path.unlink(missing_ok=True)


def diff_ids(archive, config_digest):
    """The uncompressed layer digests the configuration of an archive lists."""
    name = 'blobs/sha256/' + config_digest.removeprefix('sha256:')
    with tarfile.open(archive) as tar:
        member = next(m for m in tar.getmembers() if m.isfile() and m.name.removeprefix('./') == name)
        if member.size > 16 * 1024 * 1024:
            raise ValueError(translate('OCI metadata too large'))
        data = tar.extractfile(member).read()
    if 'sha256:' + sha(data) != config_digest:
        raise ValueError(translate('OCI metadata integrity mismatch'))
    return json.loads(data)['rootfs']['diff_ids']


def matches_inspection(archive, inspection, architecture):
    """Whether an archive holds the image the registry described: the same
    manifest, or the same layers when the copy rewrote the manifest. A layer
    the registry serves uncompressed is compressed by the copy: its registry
    digest is then the uncompressed digest the configuration lists."""
    try:
        image = image_from_archive(archive)
        if image['architecture'] != architecture or image.get('os') not in (None, 'linux'):
            return False
        if image['manifest_digest'] == inspection.get('Digest'):
            return True
        layers = inspection.get('Layers')
        if not layers or len(layers) != len(image['layers']):
            return False
        if image['layers'] == layers:
            return True
        uncompressed = diff_ids(archive, image['config_digest'])
        return len(uncompressed) == len(layers) and all(
            wanted in (stored, plain) for wanted, stored, plain in zip(layers, image['layers'], uncompressed))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration, tarfile.TarError):
        return False


def local_registry_complete(root):
    """A missing record cannot protect its archive in a shared template cache.
    Check current local LXC Notes, not snapshots or another node's registry.
    """
    try:
        marks = {}
        for path in (instances.PVE / 'local/lxc').iterdir():
            if path.suffix == '.conf' and path.stem.isdecimal():
                identity = instances.native_identity(path.read_bytes(), strict=True)
                if identity:
                    marks[int(path.stem)] = identity
        records = {vmid: instances.read(root, vmid) for vmid in marks if instances.has_contract(root, vmid)}
        known = {record['installation_id'] for vmid, record in records.items()
                 if record['installation_id'] == marks[vmid]}
        try:
            skipped = json.loads((Path(root) / '.unrecoverable.json').read_text())
        except FileNotFoundError:
            skipped = {}
        for vmid, identity in marks.items():
            record = records.get(vmid)
            if record is None:
                # A clone carries the mark of its original, and a guest
                # that cannot be recovered will never have a record.
                if identity in known or skipped.get(str(vmid)) == identity:
                    continue
                return False
            if record['installation_id'] != identity:
                return False
            # A failed installation that was kept may have no archive yet.
            if record.get('status') == 'failed':
                continue
            archive = (record.get('observed') or {}).get('archive_path')
            if not isinstance(archive, str) or not Path(archive).is_absolute():
                return False
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False
    return True


def unused_archives(root=instances.ROOT):
    """Archives no installed guest uses, except the newest one of each
    application and noted image reference that is no longer installed; empty
    while any operation is pending, a record cannot be read or the cluster
    cannot list its guests."""
    guests = instances.cluster_guests()
    if guests is None or not local_registry_complete(root):
        return []
    keep, folders, installed_images = set(), set(), set()
    for path in Path(root).glob('*/oci-compose.json'):
        try:
            record = json.loads(path.read_text())
            vmid = int(record['vmid'])
        except (OSError, ValueError, KeyError, TypeError):
            return []
        exists = vmid in guests or instances.guest_exists(vmid)
        if (record.get('pending_transaction') or record.get('pending_stack_transaction')
                or (exists and record.get('status') in IN_PROGRESS)):
            return []
        observed = record.get('observed') or {}
        archive = observed.get('archive_path')
        if not archive:
            continue
        folders.add(Path(archive).parent)
        if exists:
            keep.add(Path(archive))
            architecture = (observed.get('image') or {}).get('architecture')
            group = cache_group(record)
            reference = record_reference(record)
            if architecture and group and reference:
                installed_images.add((Path(archive).parent, f'{group}_{architecture}', reference))
    now = time.time()
    result, newest = [], {}
    for folder in folders:
        for candidate in folder.glob('*.tar'):
            if candidate in keep or not NAME.fullmatch(candidate.name) or candidate.is_symlink():
                continue
            info = candidate.stat()
            if not candidate.is_file() or now - info.st_mtime < MIN_AGE_SECONDS:
                continue
            result.append((candidate, info.st_size))
            match = APP_ARCHIVE.fullmatch(candidate.name)
            if not match:
                continue
            # An archive without a noted reference is never installed without
            # the registry, so it is not kept for that.
            for reference in noted_references(candidate):
                group = (folder, match.group(1), reference)
                if group not in installed_images and (group not in newest
                                                      or info.st_mtime > newest[group].stat().st_mtime):
                    newest[group] = candidate
    kept = set(newest.values())
    return [(candidate, size) for candidate, size in result if candidate not in kept]


def note_record_reference(archive, record):
    reference = record_reference(record)
    if reference and archive.is_file() and not archive.is_symlink():
        try:
            note_reference(archive, reference)
        except (OSError, ValueError):
            pass


def keep_for_reinstall(record):
    """Runs before the record of a removed installation is deleted, so its
    archive is found when the application is installed again: the image
    reference is noted, and an archive that carries an update's name is linked
    under the application's name. Returns the linked archive."""
    archive = (record.get('observed') or {}).get('archive_path')
    if not archive:
        return None
    path = Path(archive)
    if APP_ARCHIVE.fullmatch(path.name):
        note_record_reference(path, record)
        return None
    match = UPDATE_ARCHIVE.fullmatch(path.name)
    group = cache_group(record)
    if not match or not group:
        return None
    target = path.with_name(f'{group}_{match.group(1)}_{match.group(2)[:16]}.tar')
    if not APP_ARCHIVE.fullmatch(target.name) or path.is_symlink() or not path.is_file() or target.exists():
        return None
    try:
        os.link(path, target)
    except OSError:
        return None
    note_record_reference(target, record)
    return target


def saved_archive(folder, app_id, architecture, reference, digest=None):
    """The newest archive kept for this application and image reference, for
    an installation that cannot reach the registry. A reference pinned to a
    digest accepts only that image. The registry digest of a multi-platform
    image is not stored in the archive: the image's own manifest digest
    stands for it then."""
    group = f'{safe_app(app_id)}_{architecture}'
    wanted = normalized_reference(reference)
    found = []
    for candidate in Path(folder).glob(f'{group}_*.tar'):
        match = APP_ARCHIVE.fullmatch(candidate.name)
        if (not match or match.group(1) != group or candidate.is_symlink() or not candidate.is_file()
                or (digest and not digest.startswith(f'sha256:{match.group(2)}'))
                or wanted not in noted_references(candidate)):
            continue
        found.append(candidate)
    if not found:
        return None
    path = max(found, key=lambda p: p.stat().st_mtime)
    image = image_from_archive(path)
    if image['architecture'] != architecture:
        return None
    return {'archive': str(path), 'digest': digest or image['manifest_digest'],
            'created': image.get('created') or ''}


def leftovers(folders, now=None, staging=STAGING):
    """What killed installations left behind, older than MIN_AGE_SECONDS: in
    the archive folders, files whose process is gone; in the staging
    directory, the directories of earlier runs. Called with the registry lock
    held, which every installation keeps while those exist."""
    now = time.time() if now is None else now
    found = []
    for folder in {Path(folder) for folder in folders}:
        try:
            candidates = list(folder.iterdir())
        except OSError:
            continue
        for candidate in candidates:
            match = LEFTOVER.fullmatch(candidate.name)
            if not match or (PROC / (match.group(1) or match.group(2))).exists():
                continue
            found.append(candidate)
    try:
        if staging is not None:
            found += [path for path in Path(staging).iterdir() if STAGING_LEFTOVER.fullmatch(path.name)]
    except OSError:
        pass
    result = []
    for path in found:
        try:
            info = path.lstat()
        except OSError:
            continue
        if now - info.st_mtime >= MIN_AGE_SECONDS and not path.is_symlink():
            result.append(path)
    return sorted(result)


def remove_leftovers(folders, staging=STAGING):
    removed = []
    for path in leftovers(folders, staging=staging):
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError:
            continue
        removed.append(path)
    return removed


def prune(root=instances.ROOT, lock=True):
    """Removes the unused archives and returns them as (path, size). Callers
    that already hold the registry lock pass lock=False."""
    if lock:
        with instances.locked(root):
            return prune(root, lock=False)
    remove_leftovers({archive.parent for _, archive in recorded_archives(root)})
    note_installed_references(root)
    removed = []
    for candidate, size in unused_archives(root):
        try:
            candidate.unlink()
        except OSError:
            continue
        forget_references(candidate)
        removed.append((candidate, size))
    forget_stale_references(root)
    return removed


def recorded_archives(root):
    for path in Path(root).glob('*/oci-compose.json'):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        archive = (record.get('observed') or {}).get('archive_path') if isinstance(record, dict) else None
        if isinstance(archive, str) and archive:
            yield record, Path(archive)


def note_installed_references(root):
    """Notes the image of each archive an installation was created from, for
    archives downloaded before their references were kept."""
    for record, archive in recorded_archives(root):
        reference = record_reference(record)
        if (reference and APP_ARCHIVE.fullmatch(archive.name) and archive.is_file()
                and not archive.is_symlink() and not reference_file(archive).exists()):
            try:
                note_reference(archive, reference)
            except (OSError, ValueError):
                continue


def forget_stale_references(root):
    folders = {archive.parent for _, archive in recorded_archives(root)}
    for folder in folders:
        for path in folder.glob('.*.tar.reference'):
            name = path.name[1:-len('.reference')]
            if NAME.fullmatch(name) and not (folder / name).exists() and not path.is_symlink():
                path.unlink(missing_ok=True)


def archives_of(vmids, root=instances.ROOT):
    """The downloaded archives the given installations were created from and
    no other installed guest still uses; none while that cannot be told."""
    vmids = {int(vmid) for vmid in vmids}
    guests = instances.cluster_guests()
    if guests is None or not local_registry_complete(root):
        return {}
    used = set()
    for path in Path(root).glob('*/oci-compose.json'):
        try:
            record = json.loads(path.read_text())
            vmid = int(record['vmid'])
        except (OSError, ValueError, KeyError, TypeError):
            return {}
        if vmid in vmids or not (vmid in guests or instances.guest_exists(vmid)):
            continue
        if (record.get('pending_transaction') or record.get('pending_stack_transaction')
                or record.get('status') in IN_PROGRESS):
            return {}
        archive = (record.get('observed') or {}).get('archive_path')
        if archive:
            used.add(Path(archive))
    result = {}
    for vmid in sorted(vmids):
        archive = (instances.read(root, vmid).get('observed') or {}).get('archive_path')
        path = Path(archive) if archive else None
        if (path and path not in used and NAME.fullmatch(path.name) and path.is_file()
                and not path.is_symlink()):
            result[path] = path.stat().st_size
    return result


def registry_refusal(errors):
    """The reason the registry gave when it answered and refused the image;
    None when it could not be reached, limited the requests or the cause is
    not known, the only cases an installation may use a kept image instead."""
    cause = registry_cause(errors)
    return None if cause is None or cause in REGISTRY_TRANSIENT else translate(cause)


def main(arguments):
    command = arguments[0] if arguments else 'prune'
    if command == 'saved' and len(arguments) in (5, 6):
        saved = saved_archive(*arguments[1:])
        if not saved:
            return 1
        print(json.dumps(saved))
        return 0
    if command == 'note' and len(arguments) == 3:
        note_reference(arguments[1], arguments[2])
        return 0
    if command == 'matches' and len(arguments) == 3:
        return 0 if matches_inspection(arguments[1], json.load(sys.stdin), arguments[2]) else 1
    if command == 'registry-refusal' and len(arguments) == 2:
        refusal = registry_refusal(Path(arguments[1]).read_bytes())
        if not refusal:
            return 1
        print(refusal)
        return 0
    if command == 'leftovers':
        # Without folders: those of the recorded archives and the staging
        # directory; with them, only those folders.
        with instances.locked(instances.ROOT):
            if len(arguments) > 1:
                folders, staging = set(arguments[1:]), None
            else:
                folders, staging = {archive.parent for _, archive in recorded_archives(instances.ROOT)}, STAGING
            for path in remove_leftovers(folders, staging=staging):
                print(translate('removed what an interrupted installation left: {path}').format(path=path))
        return 0
    if command == 'prune':
        for path, size in prune():
            print(translate('removed unused image archive: {path} ({size} bytes)').format(path=path, size=size))
        return 0
    if command not in ('list', 'remove') or not all(a.isdigit() for a in arguments[1:]):
        print(translate('Usage:') + ' oci_image_cache.py [prune | list VMID... | remove VMID...]', file=sys.stderr)
        return 2
    with instances.locked(instances.ROOT):
        archives = archives_of([int(a) for a in arguments[1:]], instances.ROOT)
        freed = 0
        if command == 'remove':
            removed = {}
            for path, size in archives.items():
                try:
                    path.unlink()
                except OSError:
                    continue
                forget_references(path)
                removed[path] = size
                freed += size
            archives = removed
    print(json.dumps({'archives': [{'path': str(p), 'size': s} for p, s in archives.items()],
                      'freed': freed}))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, BlockingIOError) as error:
        print(f"{translate('Image cache')}: {error}", file=sys.stderr)
        sys.exit(1)
