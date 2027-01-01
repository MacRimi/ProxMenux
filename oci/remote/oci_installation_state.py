#!/usr/bin/env python3
"""Private installation evidence and read-only update diagnostics. No updater."""
from __future__ import annotations

import argparse
import contextlib
import copy
import datetime
import decimal
import fcntl
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import uuid

from oci_ui import translate, msg_error, msg_ok
import oci_native_reads as native_reads

# A registry login saved by ProxMenux lets skopeo read private images.
REGISTRY_AUTH_FILE = '/etc/pve/priv/proxmenux/registry-auth.json'


def registry_environment():
    """The environment skopeo runs with: the registry logins saved by
    ProxMenux, looked up at every call, so a long-running process uses an
    account added after it started. An auth file chosen by the caller is kept."""
    environment = dict(os.environ)
    if not environment.get('REGISTRY_AUTH_FILE') and os.path.isfile(REGISTRY_AUTH_FILE):
        environment['REGISTRY_AUTH_FILE'] = REGISTRY_AUTH_FILE
    return environment


ROOT = Path('/var/lib/proxmenux/oci-installations')
FIELDS = ('Entrypoint', 'Cmd', 'Env', 'User', 'WorkingDir', 'StopSignal', 'Volumes', 'ExposedPorts', 'Healthcheck')
VERSION_ENV_RE = re.compile(r'^([A-Z][A-Z0-9_]*)_VERSION$')
# Repositories whose version variable is not named after the image.
VERSION_ENV_NAMES = {'postgres': 'PG'}
# A version label that only repeats the tag of the build names no version.
MUTABLE_TAGS = frozenset(('latest', 'stable', 'main', 'master', 'edge', 'nightly',
                          'develop', 'dev', 'rolling', 'lts'))


def version_from_labels(labels):
    for name in ('org.opencontainers.image.version', 'build_version'):
        version = labels.get(name)
        if version and str(version).strip().lower() not in MUTABLE_TAGS:
            return version
    return None


def version_from_environment(repository, environment):
    """The application version an image states in its own environment.

    Official library images publish no labels at all, yet they carry the
    version as NEXTCLOUD_VERSION, REDIS_VERSION, MONGO_VERSION. Most also
    carry their dependencies there — GOSU_VERSION, PHP_VERSION, NJS_VERSION —
    so only a variable that names this image is accepted. A version variable
    that names something else is never taken for the application's, not even
    when it is the only one: an application built on a Python base carries
    PYTHON_VERSION alone, and Paperless-ngx would read as 3.14.7. Anything
    that does not name the image is left to the label.
    """
    found = {}
    for entry in environment or []:
        name, _, value = entry.partition('=')
        match = VERSION_ENV_RE.match(name)
        if match and value.strip():
            found[match.group(1)] = value.strip()
    if not found:
        return None
    basename = repository.rsplit('/', 1)[-1]
    expected = VERSION_ENV_NAMES.get(basename, basename.replace('-', '_')).upper()
    return found.get(expected)


# What a registry answer means, read from skopeo's error output. Only the
# cause is reported: the output itself can carry credentials.
REGISTRY_ERRORS = (
    (('toomanyrequests', 'too many requests', 'rate limit', 'registry 429'),
     'The registry limited the requests. Try again later, or add an account for this registry.'),
    (('unauthorized', 'authentication required', 'access to the resource is denied', '403 forbidden',
      'registry 401', 'registry 403'),
     'The registry refused access to the image.'),
    (('manifest unknown', 'name unknown', '404 not found'),
     'The image or its tag does not exist in the registry.'),
    (('no image found in manifest list',),
     'A single matching image platform cannot be resolved'),
    (('no such host', 'i/o timeout', 'connection refused', 'connection reset', 'network is unreachable',
      'tls handshake timeout', 'context deadline exceeded', ': eof'),
     'The registry could not be reached. Check the connection and try again.'),
)


REGISTRY_UNREACHABLE = REGISTRY_ERRORS[-1][1]
REGISTRY_RATE_LIMITED = REGISTRY_ERRORS[0][1]
# Causes that pass on their own: the registry did not refuse the image.
REGISTRY_TRANSIENT = (REGISTRY_RATE_LIMITED, REGISTRY_UNREACHABLE)


def registry_cause(errors):
    """The untranslated cause of a registry failure; None when unknown."""
    text = (errors.decode(errors='replace') if isinstance(errors, bytes) else str(errors)).casefold()
    for patterns, message in REGISTRY_ERRORS:
        if any(pattern in text for pattern in patterns):
            return message
    return None


def registry_error(errors):
    cause = registry_cause(errors)
    return translate(cause) if cause else None


def command(*args):
    fresh = native_reads.read(args)
    if fresh is not None:
        return fresh
    if args[:2] in (('skopeo', 'inspect'), ('skopeo', 'list-tags')):
        # A registry that fails for a moment is asked again before giving up.
        args = args[:2] + ('--retry-times', '3', '--retry-delay', '5s') + args[2:]
    result = subprocess.run(args, capture_output=True, timeout=300,
                            env=registry_environment() if args[0] == 'skopeo' else None)
    if result.returncode:
        # Tool errors may contain credentials or environment values.
        reason = registry_error(result.stderr) if args[0] == 'skopeo' else None
        raise RuntimeError(reason or f"{args[0]} {translate('failed with exit code')} {result.returncode}")
    if tuple(args[:2]) == ('pct', 'config'):
        return native_reads.pve_config_bytes(result.stdout)
    return result.stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


def image_from_archive(path):
    with tarfile.open(path) as archive:
        members = {m.name.removeprefix('./'): m for m in archive.getmembers() if m.isfile()}

        def read(name, digest=None):
            member = members[name]
            if member.size > 16 * 1024 * 1024:
                raise ValueError(translate('OCI metadata too large'))
            data = archive.extractfile(member).read()
            if digest and 'sha256:' + sha(data) != digest:
                raise ValueError(translate('OCI metadata integrity mismatch'))
            return json.loads(data)

        def blob(digest):
            if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
                raise ValueError(translate('Invalid OCI digest'))
            return read('blobs/sha256/' + digest[7:], digest)

        descriptors = read('index.json')['manifests']
        if len(descriptors) != 1:
            raise ValueError(translate('A single-platform OCI archive is required'))
        digest = descriptors[0]['digest']
        manifest = blob(digest)
        config = blob(manifest['config']['digest'])
        return {'manifest_digest': digest, 'config_digest': manifest['config']['digest'],
                'layers': [layer['digest'] for layer in manifest.get('layers', [])],
                'created': config.get('created'),
                'architecture': config['architecture'], 'os': config.get('os'),
                'defaults': {k: config.get('config', {}).get(k) for k in FIELDS}}


def without_guest_identity(config):
    """The configuration without the `meta:` line of Proxmox VE: the creation
    time and identity of the guest, which Proxmox writes and renews on its own.
    It is never a setting of the application."""
    return b''.join(line for line in config.splitlines(keepends=True) if not line.startswith(b'meta: '))


GUEST_UID = re.compile(r'(?:^|,)uid=[a-z0-9]+(?:,|$)')


@functools.lru_cache(maxsize=1)
def restore_knows_identity():
    """Whether `pct restore` of this host has the identity override. The
    identity is written by the guest library and the option belongs to `pct`:
    Proxmox VE upgrades them as separate packages."""
    try:
        result = subprocess.run(['pct', 'help', 'restore', '--verbose'], capture_output=True, timeout=60,
                                check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return b'allow-identity-mismatch' in result.stdout


def guest_identity_override(config):
    """The `pct restore` option to restore a verified backup of an
    installation over its own container `config`. Proxmox VE refuses a backup
    whose guest identity differs from the container's: a container the
    operation created again has a new one, and a guest created before
    identities existed gets its first one with a later configuration write,
    such as the backup itself. A `pct` without the option does not check
    identities, and restores without it."""
    meta = parse_config(config.split(b'\n[', 1)[0]).get('meta', '')
    if not GUEST_UID.search(meta) or not restore_knows_identity():
        return []
    return ['--allow-identity-mismatch', '1']


def listed_snapshots(config):
    """The snapshots of the user a configuration file lists, newest first,
    with the time each was taken. The one a backup leaves while it runs is
    not the user's, nor are the pending changes of Proxmox."""
    if isinstance(config, bytes):
        config = config.decode(errors='replace')
    found, current = [], None
    for line in config.splitlines():
        if line.startswith('['):
            match = re.fullmatch(r'\[([A-Za-z][A-Za-z0-9_-]*)\]', line.strip())
            current = None
            if match and match.group(1) != 'vzdump':
                current = {'name': match.group(1), 'time': None}
                found.append(current)
        elif current is not None and line.startswith('snaptime: ') and line[10:].strip().isdigit():
            current['time'] = int(line[10:].strip())
    return sorted(found, key=lambda snapshot: snapshot['time'] or 0, reverse=True)


def parse_config(data):
    values = {}
    for line in data.decode().splitlines():
        if line and not line.startswith('#') and ': ' in line:
            key, value = line.split(': ', 1)
            values[key] = value
    return values


def disk_size_gb(value):
    """The size of a Proxmox volume line (8G, 8704M...) in GiB, rounded up to
    whole MiB: an integer for whole GiB, otherwise the exact fraction, as a
    disk resized in Proxmox by a few hundred MiB has. None without a size."""
    match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)([KMGT]?)', value or '')
    if not match:
        return None
    units = {'': 1, 'K': 1024, 'M': 1024**2, 'G': 1024**3, 'T': 1024**4}
    size = decimal.Decimal(match[1]) * units[match[2]]
    mib = int((size / 1024**2).to_integral_value(rounding=decimal.ROUND_CEILING))
    return mib // 1024 if mib % 1024 == 0 else mib / 1024


def existing_disk_size(value):
    """Whether a recorded size fits a disk that already exists: a positive
    number of GiB in whole MiB. A disk created new takes whole GiB."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
            and float(value * 1024).is_integer())


# Options of a mount point or root disk the engine does not set itself and
# that a new container gets back as they were set in Proxmox.
MOUNT_OPTION = re.compile(r'(?:noatime|lazytime|nodev|noexec|nosuid|discard)')
PROXMOX_MOUNT_OPTIONS = {'acl': re.compile(r'[01]'), 'quota': re.compile(r'[01]'),
                         'replicate': re.compile(r'[01]'), 'shared': re.compile(r'[01]'),
                         'mountoptions': re.compile(rf'{MOUNT_OPTION.pattern}(?:;{MOUNT_OPTION.pattern})*')}
ENGINE_MOUNT_OPTIONS = ('mp', 'size', 'backup', 'ro', 'idmap')


def proxmox_mount_options(options, unprivileged=True):
    """The options of a mount point or root disk the record keeps, from its
    parsed fields. Raises ValueError for one that cannot be set again, as
    quota, which Proxmox takes only on a privileged container."""
    kept = {name: value for name, value in options.items() if name not in ENGINE_MOUNT_OPTIONS}
    if (any(name not in PROXMOX_MOUNT_OPTIONS or not PROXMOX_MOUNT_OPTIONS[name].fullmatch(value)
            for name, value in kept.items()) or (unprivileged and kept.get('quota') == '1')):
        raise ValueError(translate('Unsupported mount options'))
    return kept


def container_namespace(vmid, run=command):
    """The command prefix that enters the network of this container. A
    container with an interface of Proxmox is asked from inside its own
    network: the host may have no route to its VLAN or zone, and its firewall
    filters what comes from the host. A stopped container, or one without such
    an interface, is asked from the host: the prefix is empty."""
    config = parse_config(run('pct', 'config', str(vmid)))
    if not any(re.fullmatch(r'net[0-9]+', key) for key in config):
        return []
    try:
        pid = run('lxc-info', '-n', str(vmid), '-pH').decode().strip()
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return []
    if not pid.isdigit():
        return []
    return ['nsenter', f'--net=/proc/{pid}/ns/net']


def container_curl(vmid, run=command):
    """curl for an address of this container, from inside its network when
    it can be entered."""
    return [*container_namespace(vmid, run), 'curl']


def private_directory(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_uid != os.geteuid():
        raise ValueError(translate('Unsafe registry directory'))
    path.chmod(0o700)


def save_record(root, record):
    private_directory(root)
    with (root / '.lock').open('a') as lock:
        os.chmod(root / '.lock', 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root / f"{record['vmid']}.json"
        if path.exists() or path.is_symlink():
            if path.is_symlink():
                raise ValueError(translate('Unsafe record'))
            history = root / 'history'
            private_directory(history)
            # Keep the current record present until its replacement is durable.
            os.link(path, history / f"{record['vmid']}-{uuid.uuid4().hex}.json")
        fd, temporary = tempfile.mkstemp(dir=root, prefix='.record-')
        try:
            with os.fdopen(fd, 'w') as out:
                json.dump(record, out, indent=2, ensure_ascii=True)
                out.write('\n')
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, path)
            directory_fd = os.open(root, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def record_install(args):
    template = json.loads(Path(args.template).read_text())
    deployment = json.loads(Path(args.deployment).read_text())
    config = command('pct', 'config', str(args.vmid))
    image = image_from_archive(args.archive)
    record = {'schema_version': 1, 'installation_id': str(uuid.uuid4()), 'vmid': args.vmid,
              'recorded_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'provenance': 'installer-completed', 'image': image,
              'reference': template['container_contract']['image']['reference'],
              'resolved_registry_digest': args.digest, 'archive_path': args.archive,
              'template': template, 'deployment': deployment,
              'config_sha256': sha(config), 'config': config.decode(),
              'start_after_create_requested': bool(deployment.get('start_after_create')),
              'automatic_update_enabled': False}
    save_record(args.state_dir, record)


def resolve_candidate(reference, architecture, *, _known_metadata=None):
    # Also for readers of a saved record that do not follow a moved image.
    reference = moved_reference(reference)
    repo = reference.split('@', 1)[0]
    if ':' in repo.rsplit('/', 1)[-1]:
        repo = repo.rsplit(':', 1)[0]
    transport = reference
    if '@' in reference:
        transport = repo + '@' + reference.split('@', 1)[1]
    raw = command('skopeo', 'inspect', '--raw', 'docker://' + transport)
    registry_digest = 'sha256:' + sha(raw)
    manifest = json.loads(raw)
    indexed = 'manifests' in manifest
    if indexed:
        matches = [m for m in manifest['manifests'] if m.get('platform', {}).get('architecture') == architecture
                   and m.get('platform', {}).get('os') == 'linux']
        if len(matches) != 1:
            raise ValueError(translate('A single matching image platform cannot be resolved'))
        digest = matches[0]['digest']
    else:
        digest = registry_digest
    # The Monitor needs only the published version/build and digest. A fresh
    # tag/index lookup proving the same immutable platform digest also proves
    # its previously verified metadata; fetching its manifest and config again
    # adds no information. Install/update callers do not pass this option and
    # always receive the complete verified image contract below.
    if (isinstance(_known_metadata, dict)
            and re.fullmatch(r'sha256:[0-9a-f]{64}', str(digest))
            and _known_metadata.get('manifest_digest') == digest
            and _known_metadata.get('architecture') == architecture):
        return {'manifest_digest': digest, 'registry_digest': registry_digest,
                'version': _known_metadata.get('version'), 'created': _known_metadata.get('created')}
    if indexed:
        raw = command('skopeo', 'inspect', '--raw', 'docker://' + repo + '@' + digest)
        if 'sha256:' + sha(raw) != digest:
            raise ValueError(translate('The manifest does not match its digest'))
    digest = 'sha256:' + sha(raw)
    config = json.loads(command('skopeo', 'inspect', '--config', 'docker://' + repo + '@' + digest))
    if config.get('architecture') != architecture or config.get('os') != 'linux':
        raise ValueError(translate('Incompatible image platform'))
    labels = config.get('config', {}).get('Labels') or {}
    defaults = {k: config.get('config', {}).get(k) for k in FIELDS}
    # The environment is read first because a self-naming variable cannot be
    # inherited: `org.opencontainers.image.version` is copied from the base
    # image by enough publishers that mongo and rabbitmq both report the
    # Ubuntu release there instead of their own version.
    version = (version_from_environment(repo, defaults.get('Env'))
               or version_from_labels(labels))
    # The build date identifies the image as the publisher released it: it is
    # what changes when an image is rebuilt, whether or not the application
    # version inside it moved.
    return {'manifest_digest': digest, 'registry_digest': registry_digest,
            'layers': [layer['digest'] for layer in json.loads(raw).get('layers', [])],
            'size': sum(int(layer.get('size') or 0) for layer in json.loads(raw).get('layers', [])),
            'defaults': defaults, 'version': version, 'created': config.get('created')}


def image_repository(reference):
    repo = reference.split('@', 1)[0]
    if ':' in repo.rsplit('/', 1)[-1]:
        repo = repo.rsplit(':', 1)[0]
    return repo


# Images their publisher serves now from another repository: the same image,
# with the same digests, under another name. The previous address no longer
# answers anonymous requests, so saved recipes follow the image to the new one.
# Kept in the engine: a move rewrites every saved recipe that names the old
# repository, so it is reviewed with the code and not taken from catalog data.
MOVED_IMAGE_REPOSITORIES = {
    'docker.stirlingpdf.com/stirlingtools/stirling-pdf': 'ghcr.io/stirling-tools/stirling-pdf',
}


def moved_reference(reference):
    """The reference in the repository its image moved to, with its tag and digest."""
    if not isinstance(reference, str):
        return reference
    old = image_repository(reference)
    new = MOVED_IMAGE_REPOSITORIES.get(old)
    return new + reference[len(old):] if new else reference


def follow_moved_image(template):
    """Point a saved recipe at the repository its image moved to."""
    image = (template.get('container_contract') or {}).get('image')
    if not isinstance(image, dict) or not isinstance(image.get('reference'), str):
        return
    old = image_repository(image['reference'])
    new = MOVED_IMAGE_REPOSITORIES.get(old)
    if not new:
        return
    image['reference'] = moved_reference(image['reference'])
    if image.get('repository') == old:
        image['repository'] = new
    if image.get('registry') == old.split('/', 1)[0]:
        image['registry'] = new.split('/', 1)[0]
    for service in (template.get('compose_stack') or {}).get('services') or []:
        for holder in (service, service.get('compose')) if isinstance(service, dict) else ():
            if isinstance(holder, dict) and isinstance(holder.get('image'), str):
                holder['image'] = moved_reference(holder['image'])
    source = template.get('source')
    if isinstance(source, dict) and source.get('image_repository_url') == 'https://' + old:
        source['image_repository_url'] = 'https://' + new


def catalog_directories():
    """The catalog shipped with the engine and the reviewed ones it downloaded."""
    engine = Path(__file__).resolve().parent
    cache = engine.parent.parent / 'catalog-cache' if engine.parent.name == 'engine' else engine.parent / '.catalog-cache'
    snapshots = sorted(path for path in (cache / 'snapshots').glob('*') if path.is_dir()) \
        if (cache / 'snapshots').is_dir() else []
    return [engine.parent / 'catalog', *snapshots]


TAG = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}')
NUMBER = re.compile(r'[0-9]{1,9}')


def tracking_entry(entry):
    """A version tracking declaration of a recipe, checked: None when it is
    not one the engine can follow."""
    if not isinstance(entry, dict):
        return None
    repository, pattern, sequential = entry.get('repository'), entry.get('pattern'), entry.get('sequential')
    if (not isinstance(repository, str) or not repository or not isinstance(pattern, str)
            or not 0 < len(pattern) <= 256 or sequential not in (None, 'branch')):
        return None
    try:
        groups = re.compile(pattern).groups
    except re.error:
        return None
    if groups < (2 if sequential == 'branch' else 1):
        return None
    return {'repository': image_repository(moved_reference(repository)), 'pattern': pattern,
            'sequential': sequential}


def declared_version_tracking(template, repository):
    """The version tracking a recipe declares for one image repository."""
    lifecycle = (template or {}).get('lifecycle') if isinstance(template, dict) else None
    entries = lifecycle.get('version_tracking') if isinstance(lifecycle, dict) else None
    for entry in entries if isinstance(entries, list) else ():
        checked = tracking_entry(entry)
        if checked and checked['repository'] == repository:
            return checked
    return None


def active_catalog():
    """The catalog the menu installs and modifies from: the snapshot its
    channel points to when the engine accepts it, otherwise the one shipped
    with the engine."""
    root = Path(__file__).resolve().parent.parent
    source = str(root / 'src')
    try:
        if source not in sys.path:
            sys.path.append(source)
        from proxmenux_oci.catalog_refresh import current_catalog
        return Path(current_catalog(root))
    except (ImportError, OSError, ValueError):
        return root / 'catalog'


def stacked(recipe):
    """Whether a recipe installs as a stack of several containers."""
    services = (recipe.get('compose_stack') or {}).get('services') if isinstance(recipe, dict) else None
    return isinstance(services, list) and len(services) > 1


@functools.lru_cache(maxsize=4)
def _catalog_tracking(directory, _stamp):
    found = {}
    for path in sorted([*Path(directory).glob('curated/*.json'), *Path(directory).glob('apps/*.json')]):
        try:
            text = path.read_text(encoding='utf-8')
            if '"version_tracking"' not in text:
                continue
            template = json.loads(text)
        except (OSError, ValueError):
            continue
        if not isinstance(template, dict) or not isinstance(template.get('id'), str):
            continue
        lifecycle = template.get('lifecycle')
        entries = lifecycle.get('version_tracking') if isinstance(lifecycle, dict) else None
        for entry in entries if isinstance(entries, list) else ():
            checked = tracking_entry(entry)
            if checked:
                found.setdefault((template['id'], stacked(template), checked['repository']), checked)
    return found


def catalog_version_tracking(recipe, repository):
    """The version tracking the active catalog declares now for an image of
    the recipe an installation was made from, the stack's for its members:
    installations made before their recipe declared it follow it too. None
    for a definition the user wrote, which keeps the tags it was given."""
    proxmox = recipe.get('proxmox') if isinstance(recipe, dict) else None
    if (not isinstance(recipe, dict) or not isinstance(recipe.get('id'), str)
            or isinstance(proxmox, dict) and proxmox.get('custom_definition')):
        return None
    directory = active_catalog()
    try:
        stamp = max(item.stat().st_mtime_ns for item in (directory, directory / 'apps', directory / 'curated')
                    if item.exists())
    except (OSError, ValueError):
        return None
    found = _catalog_tracking(str(directory), stamp).get((recipe['id'], stacked(recipe), repository))
    return dict(found) if found else None


@functools.lru_cache(maxsize=4)
def _catalog_volume_files(directory, _stamp):
    """The files each application of the catalog keeps in a data volume, read
    from its recipe composed as an installation is made: with its overlay,
    which is where the catalog declares them."""
    from proxmenux_oci.catalog import Catalog
    catalog = Catalog(Path(__file__).resolve().parent.parent, catalog_dir=Path(directory))
    found = {}
    for item in catalog.load_index().get('applications') or []:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            continue
        sources = [catalog.catalog_dir / 'overlays' / f"{item['id']}.json",
                   catalog.catalog_dir / 'apps' / f"{item['id']}.json"]
        if isinstance(item.get('curated_path'), str):
            sources.append(catalog._curated_path(item))
        try:
            if not any(path.is_file() and '"volume_files"' in path.read_text(encoding='utf-8')
                       for path in sources):
                continue
            template = catalog._compose_item(item)
        except Exception:
            # An application of the catalog that cannot be read says nothing
            # about the installations of another one.
            continue
        if not isinstance(template, dict) or not isinstance(template.get('id'), str):
            continue
        image = (template.get('container_contract') or {}).get('image') or {}
        entries = ((template.get('proxmox') or {}).get('installer_profile') or {}).get('volume_files')
        if isinstance(image.get('reference'), str) and isinstance(entries, list) and entries:
            key = (template['id'], stacked(template), image_repository(moved_reference(image['reference'])))
            found.setdefault(key, json.dumps(entries))
    return found


def follow_catalog_volume_files(template):
    """Give a saved recipe the files the active catalog now keeps in a data
    volume for the same application and image, when the recipe says nothing
    of them: installations made before their recipe declared a file, such as
    a settings file the application writes next to its code, keep it from
    their next update on. A definition the user wrote is left as it is."""
    proxmox = template.get('proxmox') if isinstance(template, dict) else None
    profile = proxmox.get('installer_profile') if isinstance(proxmox, dict) else None
    image = (template.get('container_contract') or {}).get('image') if isinstance(template, dict) else None
    if (not isinstance(template.get('id') if isinstance(template, dict) else None, str)
            or not isinstance(proxmox, dict) or proxmox.get('custom_definition')
            or isinstance(profile, dict) and 'volume_files' in profile
            or not isinstance(image, dict) or not isinstance(image.get('reference'), str)):
        return
    directory = active_catalog()
    try:
        stamp = max(item.stat().st_mtime_ns for item in (directory, directory / 'index.json', directory / 'apps',
                                                         directory / 'curated', directory / 'overlays')
                    if item.exists())
        found = _catalog_volume_files(str(directory), stamp).get(
            (template['id'], stacked(template), image_repository(moved_reference(image['reference']))))
    except Exception:
        # A catalog that cannot be read leaves the recipe as it was saved.
        return
    if not found:
        return
    # Only when they fit the volumes of the saved recipe.
    import oci_volume_files
    candidate = {'container_contract': template.get('container_contract'),
                 'proxmox': {'installer_profile': {'volume_files': json.loads(found)}}}
    try:
        oci_volume_files.entries(candidate)
    except (ValueError, KeyError, TypeError, AttributeError):
        return
    proxmox.setdefault('installer_profile', {})['volume_files'] = json.loads(found)


def version_tracking(template, recipe=None):
    """How updates follow the versions of the image of a saved recipe: the
    declaration the recipe kept, or the one the catalog makes now for the
    recipe the installation was made from (`recipe`, the stack's for its
    members; the template itself when not given). None for an image that
    follows its tag."""
    image = ((template or {}).get('container_contract') or {}).get('image') if isinstance(template, dict) else None
    reference = moved_reference((image or {}).get('reference'))
    if not isinstance(reference, str) or not reference or '@' in reference:
        return None
    repository = image_repository(reference)
    return (declared_version_tracking(template, repository)
            or catalog_version_tracking(template if recipe is None else recipe, repository))


@functools.lru_cache(maxsize=2)
def _catalog_items(directory, _stamp):
    from proxmenux_oci.catalog import Catalog
    catalog = Catalog(Path(__file__).resolve().parent.parent, catalog_dir=Path(directory))
    found = {}
    for item in catalog.load_index().get('applications') or []:
        if isinstance(item, dict) and isinstance(item.get('template_id'), str):
            found.setdefault(item['template_id'], []).append(item)
    return found


@functools.lru_cache(maxsize=64)
def _catalog_recipe(directory, stamp, template_id):
    """The recipe the catalog installs for a template id, composed as an
    installation is made: with its overlay. None when the id names no single
    application."""
    matching = _catalog_items(directory, stamp).get(template_id) or []
    if len(matching) != 1:
        return None
    from proxmenux_oci.catalog import Catalog
    catalog = Catalog(Path(__file__).resolve().parent.parent, catalog_dir=Path(directory))
    return json.dumps(catalog._compose_item(matching[0]))


def catalog_image_change(template, recipe=None):
    """The image the active catalog installs now for the recipe an
    installation was made from, when it is not the one the installation
    keeps: another repository, or another tag for an image that follows its
    tag. An update keeps the image of the installation, so this is what tells
    the user the catalog moved on. None when both agree, for a definition the
    user wrote, for a stack and for an image pinned by digest."""
    recipe = template if recipe is None else recipe
    image = ((template or {}).get('container_contract') or {}).get('image') if isinstance(template, dict) else None
    reference = moved_reference((image or {}).get('reference'))
    proxmox = recipe.get('proxmox') if isinstance(recipe, dict) else None
    if (not isinstance(reference, str) or not reference or '@' in reference or not isinstance(recipe, dict)
            or not isinstance(recipe.get('id'), str) or stacked(recipe) or stacked(template)
            or isinstance(proxmox, dict) and proxmox.get('custom_definition')):
        return None
    directory = active_catalog()
    try:
        stamp = max(item.stat().st_mtime_ns for item in (directory / 'index.json', directory / 'apps',
                                                         directory / 'curated', directory / 'overlays')
                    if item.exists())
        composed = _catalog_recipe(str(directory), stamp, recipe['id'])
        current = json.loads(composed) if composed else None
        latest = moved_reference(current['container_contract']['image']['reference']) if current else None
    except Exception:
        # A catalog that cannot be read says nothing about the installation.
        return None
    if not isinstance(latest, str) or '@' in latest or current.get('id') != recipe['id'] or stacked(current):
        return None
    if image_repository(latest) != image_repository(reference):
        return latest
    # One of the images the recipe offers to choose from at installation.
    choices = (((current.get('proxmox') or {}).get('installer_profile') or {}).get('image_choices') or {})
    offered = {item.get('tag') for item in choices.get('choices') or [] if isinstance(item, dict)} \
        if isinstance(choices, dict) else set()
    if image_tag(latest) == image_tag(reference) or image_tag(reference) in offered:
        return None
    return None if version_tracking(template, recipe) else latest


ROOTFS_VOLUMES = 'volumes_from_rootfs'


def rootfs_volume_targets(template):
    """The paths of the volumes a recipe declares in `volumes_from_rootfs`:
    volumes it added after installations were made without them, which kept
    that path in their rootfs."""
    profile = ((template or {}).get('proxmox') or {}).get('installer_profile') if isinstance(template, dict) else None
    entries = profile.get(ROOTFS_VOLUMES) if isinstance(profile, dict) else None
    return {entry['container_path'] for entry in entries if isinstance(entry, dict)
            and isinstance(entry.get('container_path'), str)} if isinstance(entries, list) else set()


def catalog_rootfs_volumes(template):
    """The volumes of `volumes_from_rootfs` the active catalog declares now for
    the recipe an installation was made from, same application and image,
    that the saved recipe does not have: each with its preparations, ready to
    be added to that recipe. Nothing for a definition the user wrote or a
    stack."""
    proxmox = template.get('proxmox') if isinstance(template, dict) else None
    image = (template.get('container_contract') or {}).get('image') if isinstance(template, dict) else None
    reference = moved_reference(image.get('reference')) if isinstance(image, dict) else None
    if (not isinstance(template.get('id') if isinstance(template, dict) else None, str)
            or not isinstance(proxmox, dict) or proxmox.get('custom_definition') or stacked(template)
            or not isinstance(reference, str) or not reference):
        return []
    directory = active_catalog()
    try:
        # Docker Hub names are compared in their full form.
        from oci_image_cache import normalized_reference
        stamp = max(item.stat().st_mtime_ns for item in (directory / 'index.json', directory / 'apps',
                                                         directory / 'curated', directory / 'overlays',
                                                         directory / 'volume-policy.json')
                    if item.exists())
        composed = _catalog_recipe(str(directory), stamp, template['id'])
        current = json.loads(composed) if composed else None
        if (not isinstance(current, dict) or current.get('id') != template['id'] or stacked(current)
                or image_repository(normalized_reference(current['container_contract']['image']['reference']))
                != image_repository(normalized_reference(reference))):
            return []
        wanted = rootfs_volume_targets(current)
        profile = (current.get('proxmox') or {}).get('installer_profile') or {}
        saved = {volume.get('container_path') for volume in (template.get('container_contract') or {}).get('volumes') or []
                 if isinstance(volume, dict)}
        found = []
        for volume in current['container_contract'].get('volumes') or []:
            path = volume.get('container_path') if isinstance(volume, dict) else None
            if (path not in wanted or path in saved or 'managed-volume' not in (volume.get('installation_choice') or [])
                    or not isinstance((volume.get('managed_volume') or {}).get('default_size_gb'), int)):
                continue
            found.append({'volume': copy.deepcopy(volume),
                          'profile': {key: [copy.deepcopy(item) for item in profile.get(key) or []
                                            if isinstance(item, dict) and item.get('container_path') == path]
                                      for key in (ROOTFS_VOLUMES, 'volume_preparations', 'volume_seeds')}})
        return found
    except Exception:
        # A catalog that cannot be read leaves the recipe as it was saved.
        return []


def installed_recipe(record, primary=None):
    """The recipe an installation was made from: the stack's for a member of
    one, read from its main container (`primary`); {} when that is unknown."""
    if not isinstance(record, dict):
        return {}
    for holder in (record, primary):
        stack = holder.get('stack') if isinstance(holder, dict) else None
        if isinstance(stack, dict) and isinstance(stack.get('template'), dict):
            return stack['template']
    member = record.get('stack_member')
    if isinstance(member, dict) and member.get('primary_vmid') not in (None, record.get('vmid')):
        return {}
    return record.get('template') if isinstance(record.get('template'), dict) else {}


def image_tag(reference):
    name = reference.split('@', 1)[0].rsplit('/', 1)[-1]
    return name.split(':', 1)[1] if ':' in name else 'latest'


def release(tag, tracking):
    """The numeric components of a release tag, compared as integers; None
    for any other tag, such as a candidate, a variant or a moving tag."""
    match = re.fullmatch(tracking['pattern'], tag) if isinstance(tag, str) and TAG.fullmatch(tag) else None
    if not match or not all(isinstance(group, str) and NUMBER.fullmatch(group) for group in match.groups()):
        return None
    return tuple(int(group) for group in match.groups())


def next_release(installed, tags, tracking):
    """The tag an update of the installed release moves to, or None when no
    newer release is published. An image updated by branch (every component
    but the last) takes the newest release of its own branch first, and only
    then the newest release of the next branch: it never skips one."""
    current = release(installed, tracking)
    if current is None:
        return None
    newer = {}
    for tag in sorted(tag for tag in tags if isinstance(tag, str)):
        value = release(tag, tracking)
        if value is not None and value > current:
            newer.setdefault(value, tag)
    if not newer:
        return None
    if tracking.get('sequential') == 'branch':
        same = [value for value in newer if value[:-1] == current[:-1]]
        branch = current[:-1] if same else min(value[:-1] for value in newer)
        return newer[max(value for value in newer if value[:-1] == branch)]
    return newer[max(newer)]


def list_tags(repository):
    """The tags the registry publishes for an image repository."""
    data = json.loads(command('skopeo', 'list-tags', 'docker://' + repository))
    tags = data.get('Tags') if isinstance(data, dict) else None
    if not isinstance(tags, list):
        raise RuntimeError(translate('Could not query the image registry'))
    return [tag for tag in tags if isinstance(tag, str)]


def update_reference(template, published=None, after=None, recipe=None):
    """The reference an update installs for an image that follows its
    versions: the next release the registry publishes. None when the image
    follows its tag, its tag names no release, or no newer one exists.
    `published` keeps the tags read, by repository, for the next calls.
    `after` is a newer release that serves the installed image: the release
    taken is the one that follows it. `recipe` is the one the installation
    was made from, as for version_tracking()."""
    tracking = version_tracking(template, recipe)
    if not tracking:
        return None
    reference = moved_reference(template['container_contract']['image']['reference'])
    if after is not None:
        if not isinstance(after, str) or image_repository(after) != image_repository(reference):
            raise ValueError(translate('Invalid image tag.'))
        reference = after
    installed = image_tag(reference)
    if release(installed, tracking) is None:
        return None
    repository = image_repository(reference)
    published = {} if published is None else published
    if repository not in published:
        published[repository] = list_tags(repository)
    target = next_release(installed, published[repository], tracking)
    return f'{repository}:{target}' if target else None


def tracked_release(template, recipe=None):
    """The release the tag of a saved recipe names, for an image that follows
    its versions: the version installed, which a label inherited from the
    base image would misstate. None for any other image."""
    tracking = version_tracking(template, recipe)
    if not tracking:
        return None
    tag = image_tag(moved_reference(template['container_contract']['image']['reference']))
    return tag if release(tag, tracking) is not None else None


def update_references(templates, published=None, recipe=None):
    """The reference each recipe of the members of a stack updates to, by
    key. The members that run the same image move together, from the oldest
    release any of them has, and none of them moves back. `recipe` is the
    stack's, the one the installation was made from."""
    published = {} if published is None else published
    groups = {}
    for key, template in templates.items():
        tracking = version_tracking(template, {} if recipe is None else recipe)
        if not tracking:
            continue
        reference = moved_reference(template['container_contract']['image']['reference'])
        value = release(image_tag(reference), tracking)
        if value is not None:
            groups.setdefault(image_repository(reference), []).append((value, key, tracking))
    result = {}
    for members in groups.values():
        _, oldest, tracking = min(members, key=lambda member: member[0])
        target = update_reference(templates[oldest], published, recipe={} if recipe is None else recipe)
        if not target:
            continue
        wanted = release(image_tag(target), tracking)
        result.update({key: target for value, key, _ in members if wanted is not None and wanted > value})
    return result


def manual_tag_source(record):
    """Only a standalone image following its own tag can change it freely."""
    template = record.get('template') or {}
    image = (template.get('container_contract') or {}).get('image') or {}
    reference = moved_reference(image.get('reference'))
    if (not isinstance(reference, str) or not reference or '@' in reference or image.get('digest')
            or record.get('stack') or record.get('stack_member') or record.get('native_stack_intent')
            or (record.get('deployment') or {}).get('stack_managed') or stacked(template)):
        return None
    # A different channel may need other settings or a sequence of releases.
    profile = (template.get('proxmox') or {}).get('installer_profile') or {}
    profiles = (profile.get('hardware_acceleration') or {}).get('profiles') or []
    if profile.get('image_choices') or any(item.get('image') for item in profiles) or version_tracking(template):
        return None
    return reference


def manual_tag_reference(record, tag):
    source = manual_tag_source(record)
    if not source or not isinstance(tag, str) or not TAG.fullmatch(tag) or tag == image_tag(source):
        raise ValueError(translate('Invalid image tag.'))
    return image_repository(source) + ':' + tag


def tag_selection_base(record, config):
    """Bind the preview to the installation and the configuration the user saw."""
    return sha(json.dumps(record, sort_keys=True).encode() + b'\0' + config)


def with_image_reference(template, reference):
    """Point a recipe at another tag of the same image repository: the
    release selected by version tracking or explicitly by the user."""
    image = template['container_contract']['image']
    current = moved_reference(image['reference'])
    if (not isinstance(reference, str) or '@' in reference or image_repository(reference) != image_repository(current)
            or not TAG.fullmatch(image_tag(reference)) or not reference.endswith(':' + image_tag(reference))):
        raise ValueError(translate('Invalid image tag.'))
    image['reference'] = reference
    image['tag'] = image_tag(reference)
    # Keep the effective single-service description in sync. The original
    # Compose text is the source the user supplied and stays untouched.
    services = (template.get('compose_stack') or {}).get('services') or []
    if len(services) == 1:
        for declaration in (services[0], services[0].get('compose') or {}):
            if 'image' in declaration:
                declaration['image'] = reference
    return template


def postgres_major(image):
    return next((value.split('=', 1)[1] for value in (image or {}).get('defaults', {}).get('Env') or []
                 if isinstance(value, str) and value.startswith('PG_MAJOR=')), None)


def validate_database_transition(previous, candidate, allowed=None):
    """The data of one PostgreSQL major version does not start on another.
    `allowed` is the one change, from and to, of an operation that converts
    the data."""
    old, new = postgres_major(previous), postgres_major(candidate)
    if old is not None and old != new and (old, new) != allowed:
        raise ValueError(translate('The new image changes the PostgreSQL major version; the data must be migrated before updating'))


def same_major_reference(reference, current, candidate):
    """The tag that keeps a PostgreSQL image on the major version its data
    has, when the moving tag it follows (latest, alpine) moved to the next
    one: the data of one major version does not start on another. None when
    the tag names its version already or nothing changed."""
    old, new = postgres_major(current), postgres_major(candidate)
    if not new or old == new:
        return None
    return postgres_major_reference(reference, old)


def postgres_major_reference(reference, major):
    """The only tag that can stand in for a moving PostgreSQL tag of this variant."""
    if not major or '@' in reference or not re.fullmatch(r'[0-9]+', major):
        return None
    name = reference.rsplit('/', 1)[-1]
    tag = name.split(':', 1)[1] if ':' in name else 'latest'
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]*', tag):
        return None
    return f"{image_repository(reference)}:{major if tag == 'latest' else f'{major}-{tag}'}"


def resolve_candidate_metadata(reference, architecture, known=None):
    """Monitor-only metadata fast path through the normal native resolver."""
    return resolve_candidate(reference, architecture, _known_metadata=known)


def same_image(candidate, image):
    """Whether what the registry serves is the image of an archive or a record.

    The OCI archive made from a manifest published in the Docker format has
    another manifest and another configuration digest: both are rewritten. Its
    layers and the moment the image was built are the same in both."""
    if candidate['manifest_digest'] == image.get('manifest_digest'):
        return True
    return bool(candidate.get('layers') and candidate.get('created')
                and candidate['layers'] == image.get('layers') and candidate['created'] == image.get('created'))


def is_port_variable(name):
    """A variable named after a port: PORT, WEBUI_PORT, HTTP_PORT_1 or
    webUIPort, and not SUPPORT_EMAIL or REPORT_INTERVAL."""
    return bool(re.search(r'(^|_)PORT($|_)', name.upper()) or re.search(r'Port($|[A-Z0-9_])', name))


def told_port(template, port, environment):
    """The port the container was told to use in place of a port of its
    recipe: the value of a port variable of the recipe whose example is that
    port. 0 turns it off; None when no variable moves it."""
    port = str(port)
    if not environment or not port.isdigit():
        return None
    for variable in ((template or {}).get('container_contract') or {}).get('environment') or []:
        if not isinstance(variable, dict):
            continue
        name = str(variable.get('name') or '')
        default = variable.get('example', variable.get('default'))
        if not is_port_variable(name) or str(default).strip() != port:
            continue
        value = str(environment.get(name, '')).strip()
        if not value.isdigit() or int(value) == int(port):
            continue
        if int(value) <= 65535:
            return int(value)
    return None


def stated_image_volumes(template):
    """Image volumes the recipe states hold no data."""
    stated = ((template or {}).get('proxmox', {}).get('installer_profile', {})
              .get('non_persistent_image_volumes', []))
    return {path for path in stated if isinstance(path, str)}


def transient_image_volumes(template):
    """Image volumes that do not block an update when they are not mounted:
    those the recipe states hold no data, and those it lets the installation
    leave out, a choice the user made then (Plex's /transcode, for one)."""
    template = template or {}
    stated = template.get('proxmox', {}).get('installer_profile', {}).get('non_persistent_image_volumes', [])
    optional = [volume.get('container_path') for volume in template.get('container_contract', {}).get('volumes', [])
                if 'skip' in (volume.get('installation_choice') or [])]
    return set(stated) | {path for path in optional if isinstance(path, str)}


def image_environment(entries):
    """OCI Env is optional. A missing field is stored as null in image observations."""
    return dict(item.split('=', 1) for item in entries or () if isinstance(item, str) and '=' in item)


def unmounted_image_volumes(declared, targets, environment=(), image_env=()):
    """The volumes an image declares whose content would stay in the rootfs:
    those outside every mount. PostgreSQL keeps all its data in PGDATA, so a
    volume that holds the mount PGDATA points into is covered: some
    applications mount /var/lib/postgresql/data below the /var/lib/postgresql
    that PostgreSQL 18 images declare."""
    def inside(path, parent):
        return path == parent or path.startswith(parent.rstrip('/') + '/')

    values = image_environment(image_env)
    values.update({item['name']: str(item.get('value', '')) for item in environment or ()
                   if isinstance(item, dict) and isinstance(item.get('name'), str)})
    pgdata = values.get('PGDATA', '')
    pgdata = os.path.normpath(pgdata) if pgdata.startswith('/') else None
    return sorted(path for path in declared
                  if not any(inside(path, target) for target in targets)
                  and not (pgdata and any(inside(target, path) and inside(pgdata, target) for target in targets)))


def compare(record, current, candidate=None):
    blockers = []
    cfg = parse_config(current)
    if sha(current) != record['config_sha256']:
        blockers.append('configuration-drift-or-vmid-reused')
    mounts = []
    for key, value in cfg.items():
        if not re.fullmatch(r'mp\d+', key):
            continue
        parts = value.split(',')
        source = parts[0].removeprefix('volume=')
        options = dict(p.split('=', 1) for p in parts[1:] if '=' in p)
        managed = not source.startswith('/') and ':' in source
        mounts.append(options.get('mp'))
        if not managed or options.get('backup', '0') not in ('0', '1'):
            blockers.append('persistent-mount-needs-backup:' + key)
    declared = set(record['image']['defaults'].get('Volumes') or {})
    declared -= set(record['template'].get('proxmox', {}).get('installer_profile', {})
                    .get('non_persistent_image_volumes', []))
    declared.update(v['container_path'] for v in record['template'].get('container_contract', {}).get('volumes', []) if v.get('container_path'))
    for path in sorted(declared):
        if path not in mounts:
            blockers.append('image-volume-not-externalized:' + path)
    deployment = record['deployment']
    if deployment.get('stack_managed'):
        blockers.append('stack-member-requires-coordination')
    if deployment.get('deployment_kind') not in (None, 'single-lxc'):
        blockers.append('stack-or-special-deployment-requires-coordination')
    if cfg.get('hookscript'):
        blockers.append('hookscript-requires-coordination')
    if record['template'].get('installer_profile', {}).get('post_start_configurations') or deployment.get('post_start_configurations'):
        blockers.append('rootfs-adaptations-require-replay')
    report = {'vmid': record['vmid'], 'registered': True, 'update_available': None,
              'automatic_update_enabled': False, 'blockers': blockers,
              'requires': ['consistent-backup', 'review-rootfs-only-data', 'transactional-updater-not-implemented']}
    if candidate:
        replaced = candidate['manifest_digest'] != record['image']['manifest_digest']
        report['update_available'] = replaced
        report['candidate_digest'] = candidate['manifest_digest']
        # The two sides read the image configuration through different paths:
        # the record from the archive's own config blob, the candidate from
        # `skopeo inspect --config`, which normalises to the OCI schema and
        # drops Docker extensions such as Healthcheck. A field the candidate
        # cannot report is unknown, not changed, and an identical digest means
        # the configuration is byte-identical whatever either side returns.
        report['changed_image_fields'] = [
            key for key in FIELDS
            if replaced and candidate['defaults'].get(key) is not None
            and record['image']['defaults'].get(key) != candidate['defaults'].get(key)
        ]
        old_env = image_environment(record['image']['defaults'].get('Env'))
        new_env = image_environment(candidate['defaults'].get('Env'))
        report['changed_environment_names'] = sorted(
            k for k in old_env.keys() | new_env.keys() if replaced and old_env.get(k) != new_env.get(k))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', type=Path, default=ROOT)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('inventory')
    diagnose = sub.add_parser('diagnose')
    diagnose.add_argument('vmid', type=int)
    diagnose.add_argument('--check-registry', action='store_true')
    record = sub.add_parser('record', help=translate('Internal installer operation; not legacy adoption'))
    record.add_argument('vmid', type=int)
    for flag in ('template', 'deployment', 'archive', 'digest'):
        record.add_argument('--' + flag, required=True)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error(translate('Run as root on the Proxmox node; the registry contains private data'))
    try:
        if args.action == 'record':
            record_install(args)
            msg_ok(translate('Private installation record saved'))
        elif args.action == 'inventory':
            rows = command('pct', 'list').decode().splitlines()[1:]
            print(json.dumps([{'vmid': int(row.split()[0]), 'registered': (args.state_dir / (row.split()[0] + '.json')).is_file()}
                              for row in rows if row.strip()], indent=2))
        else:
            path = args.state_dir / f'{args.vmid}.json'
            if not path.exists():
                print(json.dumps({'vmid': args.vmid, 'registered': False, 'automatic_update_enabled': False,
                                  'blockers': ['unregistered-installation-no-automatic-adoption']}))
                return 0
            record = json.loads(path.read_text())
            if record.get('schema_version') != 1 or record.get('vmid') != args.vmid:
                raise ValueError(translate('Incompatible record'))
            current = command('pct', 'config', str(args.vmid))
            candidate = resolve_candidate(record['reference'], record['image']['architecture']) if args.check_registry else None
            print(json.dumps(compare(record, current, candidate), indent=2))
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired, tarfile.TarError):
        with contextlib.redirect_stdout(sys.stderr):
            msg_error(translate('The record or diagnosis could not be completed; no update was run.'))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
