#!/usr/bin/env python3
"""Resolve a saved image channel and invoke the native update transaction."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time

import oci_instances as instances
import oci_native_reads as native_reads
import oci_instance_transaction as transaction
import oci_work_backup as work_backup
import oci_layer_cache as layer_cache
from oci_installation_state import (image_from_archive, image_tag, manual_tag_reference, moved_reference, postgres_major, same_image,
                                     same_major_reference, sha, tag_selection_base, update_reference, validate_database_transition)
from oci_ui import translate, msg_info, msg_ok, msg_warn, msg_error, msg_info2, msg_progress

# A registry login saved by ProxMenux lets skopeo read private images.
REGISTRY_AUTH_FILE = '/etc/pve/priv/proxmenux/registry-auth.json'
if not os.environ.get('REGISTRY_AUTH_FILE') and os.path.isfile(REGISTRY_AUTH_FILE):
    os.environ['REGISTRY_AUTH_FILE'] = REGISTRY_AUTH_FILE


def repository(reference):
    repo = reference.split('@', 1)[0]
    if ':' in repo.rsplit('/', 1)[-1]:
        repo = repo.rsplit(':', 1)[0]
    return repo


# What the next run_quiet shows on screen while it runs: set by showing().
_shown = None


@contextlib.contextmanager
def showing(show, env=None):
    """Within it, run_quiet reports the progress of its helper with
    show(pid, seconds, output_path) every second, with `env` added."""
    global _shown
    previous, _shown = _shown, (show, env or {})
    try:
        yield
    finally:
        _shown = previous


def run_quiet(args, error, capture=False):
    """Runs a helper with its output in the private log; error is the message of a failure."""
    if _shown is not None and not capture:
        return run_shown(args, error, *_shown)
    transaction.log('$ ' + shlex.join(args))
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=dict(os.environ, PYTHONPATH=str(Path(__file__).parent)))
    try:
        while True:
            try:
                output, errors = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                continue
            if process.returncode:
                transaction.log(f'  exit {process.returncode}')
            transaction.log_output(None if capture else output, errors)
            if process.returncode:
                raise RuntimeError(error)
            return output
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def run_shown(args, error, show, env=None):
    """Like run_quiet, while show(pid, seconds, output_path) reports its
    progress on screen every second (see showing())."""
    transaction.log('$ ' + shlex.join(args))
    with tempfile.NamedTemporaryFile(prefix='.proxmenux-run-', suffix='.log') as output:
        process = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT,
                                   env=dict(os.environ, PYTHONPATH=str(Path(__file__).parent), **(env or {})))
        started = time.monotonic()
        try:
            while process.poll() is None:
                show(process.pid, int(time.monotonic() - started), output.name)
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            output.seek(0)
            transaction.log_output(output.read())
            if process.returncode:
                transaction.log(f'  exit {process.returncode}')
                raise RuntimeError(error)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _bytes_read(pid):
    """What a process has read so far, network included."""
    try:
        with open(f'/proc/{pid}/io', encoding='ascii') as io:
            for line in io:
                if line.startswith('rchar:'):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0


def show_download(candidate):
    """The download progress of an image, as the installer shows it: MiB of
    its compressed layers, percentage, layers started and seconds."""
    total, count = int(candidate.get('size') or 0), len(candidate.get('layers') or [])

    def show(pid, seconds, output_path):
        done = _bytes_read(pid)
        if total > 0:
            done = min(done, total * 99 // 100)
            try:
                with open(output_path, encoding='utf-8', errors='replace') as output:
                    started = output.read().count('Copying blob ')
            except OSError:
                started = 0
            text = (f"{translate('Downloading the image:')} {done >> 20} / {(total + 1048575) >> 20} MiB "
                    f"({done * 100 // total}%), {translate('layers')} {min(started, count)}/{count}, {seconds}s")
        else:
            text = f"{translate('Downloading the image:')} {done >> 20} MiB, {seconds}s"
        msg_progress(transaction.fit(text))
    return show


def verify_shown(verifier, path, error):
    """Verifies an archive showing how much of it is checked; the detail of
    each blob goes to the private log."""
    msg_info(translate('Verifying the image integrity...'))
    with tempfile.TemporaryDirectory(prefix='.proxmenux-verify-') as directory:
        status = Path(directory) / 'status'

        def show(pid, seconds, output_path):
            try:
                checked, total = (int(value) for value in status.read_text(encoding='ascii').split()[:2])
            except (OSError, ValueError):
                return
            if total > 0:
                msg_progress(transaction.fit(f"{translate('Verifying the image integrity:')} {checked >> 20} / "
                                             f"{(total + 1048575) >> 20} MiB ({checked * 100 // total}%), {seconds}s"))
        with showing(show, {'OCI_VERIFY_STATUS': str(status)}):
            run_quiet([sys.executable, str(verifier), str(path)], error)


def next_version(desired, after=None, published=None):
    """The reference of the next release an update installs for an image
    that follows its versions, said on screen; None for any other image.
    `after` is a newer release that serves the installed image."""
    reference = update_reference(desired.get('template'), published, after)
    if reference:
        transaction.log(f'next release: {reference}')
        msg_info2(f"{translate('New version:')} {image_tag(reference)}")
    return reference


def resolve_archive(desired, config, current=None, check=None, required_digest=None, local_archives=(),
                    reference=None, transition=None):
    # Shared by individual and coordinated operations; no guest mutation here.
    # When the registry still serves the current digest nothing is downloaded.
    # Stack members reach here with their saved record, not a candidate contract.
    # `reference` is the next release of an image that follows its versions.
    # `transition` is the PostgreSQL major change an upgrade of the data makes.
    reference = reference or moved_reference(desired['template']['container_contract']['image']['reference'])
    architecture = transaction.parse_config(config)['arch']
    if required_digest is not None and not re.fullmatch(r'sha256:[a-f0-9]{64}', required_digest):
        raise ValueError(translate('Invalid saved image digest'))
    verifier = Path(__file__).with_name('verify_oci_archive.py')
    # An archive that failed the integrity check is not checked again.
    damaged = set()
    # An unverified archive may hold well-formed JSON of the wrong shape; it
    # is rejected and downloaded again, never a reason to stop.
    unreadable = (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError)

    def intact(path, image):
        if str(path) in damaged:
            return False
        try:
            # Metadata is only a rejection filter. A stale archive is never
            # read/decompressed in full just to discover it is the old image.
            if not same_image(image, image_from_archive(str(path))):
                return False
        except unreadable:
            return False
        try:
            verify_shown(verifier, path, translate('The image did not pass the integrity check'))
        except unreadable:
            damaged.add(str(path))
            return False
        try:
            # Recheck the contract after verification as well: a candidate
            # must still match before it can be returned to the transaction.
            return same_image(image, image_from_archive(str(path)))
        except unreadable:
            return False

    def saved_archives():
        # Never delete a rejected recorded path: another instance may still refer to it.
        return [Path(saved) for saved in local_archives
                if saved and not Path(saved).is_symlink() and Path(saved).is_file()]

    required_is_installed = False
    if required_digest is not None:
        # The image the application runs, kept on this node and verified,
        # needs no registry.
        recorded = desired.get('observed') or {}
        installed = recorded.get('image') or {}
        required_is_installed = bool(installed.get('manifest_digest')) and required_digest in (
            recorded.get('resolved_registry_digest'), installed['manifest_digest'])
        if required_is_installed:
            for path in saved_archives():
                if intact(path, installed):
                    transaction.log(f'image: {reference} ({architecture}) from {path}')
                    msg_ok(translate('Using the verified image from the cache'))
                    return path, required_digest
    msg_info(translate('Checking the image in the registry...'))
    transaction.log(f'image: {reference} ({architecture})')
    lookup = repository(reference) + '@' + required_digest if required_digest else reference
    # The reason of a failure reaches the log as one line, not as a traceback.
    code = ('import json,sys; from oci_installation_state import resolve_candidate\n'
            'try: print(json.dumps(resolve_candidate(sys.argv[1],sys.argv[2])))\n'
            'except (RuntimeError, ValueError, OSError) as error: sys.exit(str(error))')
    try:
        candidate = json.loads(run_quiet([sys.executable, '-c', code, lookup, architecture],
                                         translate('Could not query the image registry'), capture=True))
    except RuntimeError:
        if required_digest is None:
            raise
        if not required_is_installed:
            raise RuntimeError(f"{translate('The new image checked for this update could not be downloaded from the registry:')} "
                               f"{lookup}") from None
        raise RuntimeError(f"{translate('The installed image is not on this node and could not be downloaded from the registry:')} "
                           f"{reference}") from None
    kept = None if required_digest else same_major_reference(reference, current or desired.get('observed', {}).get('image'), candidate)
    if kept:
        try:
            same_major = json.loads(run_quiet([sys.executable, '-c', code, kept, architecture],
                                              translate('Could not query the image registry'), capture=True))
        except (RuntimeError, ValueError, subprocess.SubprocessError):
            # Not an answer about the data: the update is tried again later.
            raise ValueError(f"{translate('The tag of the PostgreSQL version of the data could not be read; try again later:')} {kept}") from None
        if same_major and postgres_major(same_major) == postgres_major(current or desired.get('observed', {}).get('image')):
            transaction.log(f'{reference} moved to PostgreSQL {postgres_major(candidate)}; '
                            f'the data is of PostgreSQL {postgres_major(same_major)}: {kept}')
            msg_info2(f"{translate('The image moved to another PostgreSQL major version; the update stays on the one of the data:')} {kept}")
            reference, candidate = kept, same_major
    # Without the tag of its major version, the data is never given another one.
    installed = current or desired.get('observed', {}).get('image')
    if installed:
        validate_database_transition(installed, candidate, transition)
    digest = candidate['manifest_digest']
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
        raise ValueError(translate('Invalid registry digest'))
    registry_digest = candidate.get('registry_digest')
    if registry_digest is not None and not re.fullmatch(r'sha256:[a-f0-9]{64}', registry_digest):
        raise ValueError(translate('Invalid registry digest'))
    if required_digest is not None and registry_digest != required_digest:
        raise ValueError(translate('The registry did not return the saved image digest'))
    msg_ok(f"{translate('Image:')} {reference} ({candidate.get('version') or digest[7:19]})")
    if current and same_image(candidate, current):
        return None, digest
    if check:
        check()
    # Initial installations and updates use different archive names. The
    # instance record knows the actual archive; validate it before looking
    # only for the deterministic update-cache name.
    for path in saved_archives():
        if intact(path, candidate):
            msg_ok(translate('Using the verified image from the cache'))
            return path, digest
    storage = desired['deployment']['template_storage']
    if not re.fullmatch(r'[A-Za-z0-9_-]+', storage):
        raise ValueError(translate('Invalid template storage'))
    archive = Path(instances.command('pvesm', 'path',
        f'{storage}:vztmpl/proxmenux-update-{architecture}-{digest[7:]}.tar').decode().strip())
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.is_symlink():
        raise ValueError(translate('Unsafe OCI archive path'))
    if archive.exists():
        if intact(archive, candidate):
            msg_ok(translate('Using the verified image from the cache'))
            return archive, digest
        msg_warn(translate('The cached image is damaged; it will be downloaded again.'))
        archive.unlink()
    # The compressed layers are what the download writes; nothing was changed yet.
    size, free = int(candidate.get('size') or 0), work_backup.available(archive.parent)
    required = int(size * 1.1) + 256 * 1024**2
    if size and free < required:
        raise ValueError(f"{translate('The new image does not fit on the storage where images are downloaded:')} {storage}. "
                         f"{translate('Needed:')} {work_backup.gib(required)}. "
                         f"{translate('Free:')} {work_backup.gib(free)}. {translate('The application was not modified.')}")
    # A download can come back complete yet damaged when the connection drops
    # and the transfer resumes; the integrity check catches it, and a second
    # download is what repairs it.
    for attempt in (1, 2):
        msg_info(transaction.fit(f"{translate('Downloading the image:')} {reference}"))
        transaction.log(f'download attempt {attempt}/2')
        fd, name = tempfile.mkstemp(prefix='.proxmenux-update-', suffix='.tar', dir=archive.parent)
        os.close(fd)
        partial = Path(name)
        try:
            source = 'docker://' + repository(reference) + '@' + digest
            cached = False
            if layer_cache.enabled():
                try:
                    with showing(show_download(candidate)):
                        layer_cache.pull(source, architecture, partial, local_archives, candidate,
                            lambda args: run_quiet(args, translate('Could not download the image')),
                            available=work_backup.available)
                    cached = True
                except layer_cache.CacheUnavailable as error:
                    transaction.log(f'optional layer cache unavailable: {error}')
                    msg_warn(translate('The shared layer cache is unavailable; downloading the image normally.'))
                    partial.unlink(missing_ok=True)
            if not cached:
                with showing(show_download(candidate)):
                    run_quiet(['skopeo', 'copy', '--override-arch', architecture, source,
                        'oci-archive:' + str(partial)], translate('Could not download the image'))
            msg_ok(translate('Image downloaded'))
            if intact(partial, candidate):
                partial.chmod(0o644)
                os.replace(partial, archive)
                msg_ok(translate('Image integrity verified'))
                return archive, digest
        except RuntimeError:
            if attempt == 2:
                raise
        finally:
            partial.unlink(missing_ok=True)
        if attempt == 2:
            raise RuntimeError(translate('Could not obtain an intact image after two attempts'))
        msg_warn(translate('The image download did not complete correctly; downloading it again...'))


def kept_settings(changes, deployment):
    """Names of the settings changed in Proxmox that the new container keeps."""
    labels = {'memory': translate('Memory'), 'swap': translate('Swap'), 'cores': translate('CPU cores'),
              'cpulimit': translate('CPU cores'), 'cpuunits': translate('CPU priority'),
              'onboot': translate('Start with Proxmox'), 'hostname': translate('Hostname'),
              'entrypoint': translate('Start command'),
              'bridge': translate('Network'), 'ipv4': translate('Network'), 'gateway': translate('Network'),
              'firewall': translate('Network'), 'vlan_tag': translate('VLAN tag')}
    kept = []
    for key, value in changes.items():
        if key == 'entrypoint' and value is None:
            # Released: the new container follows the image.
            continue
        section, name = transaction.ADOPTABLE[key]
        if (deployment.get(section, {}) if section else deployment).get(name) == value:
            kept.append(labels[key])
    return list(dict.fromkeys(kept))


def report_own_address(record, desired):
    """Name the variables that took the new address of the container."""
    before = {item['name']: item.get('value') for item in record['deployment'].get('environment', [])}
    names = [item['name'] for item in desired['deployment'].get('environment', [])
             if isinstance(item.get('address_template'), str) and isinstance(item.get('address'), str)
             and before.get(item['name']) != item.get('value')
             and item.get('value') == item['address_template'].replace(instances.ADDRESS_MARK, item['address'])]
    if names:
        msg_info2(f"{translate('Variables built from the address of the container take its new address:')} "
                  f"{', '.join(names)}")
        transaction.log(f"variables following the container address: {', '.join(names)}")


def application_name(record, vmid):
    """The name the user knows the application by, for its notifications."""
    for template in ((record.get('stack') or {}).get('template') or {}, record.get('template') or {}):
        title = (template.get('catalog_ui') or {}).get('title')
        if isinstance(title, dict):
            title = title.get('en_US') or next(iter(title.values()), '')
        if isinstance(title, str) and title.strip():
            return title.strip()
    return f'CT {vmid}'


def backup_native_settings(vmid, storage):
    """An optional retained backup does not require rebuilding the guest."""
    if storage:
        import oci_keep_backup
        oci_keep_backup.validate(storage)
        transaction.run('vzdump', str(vmid), '--storage', storage, '--mode', 'snapshot',
                        '--lockwait', '30', '--compress', 'zstd', '--notes-template',
                        'ProxMenux OCI: before modifying container settings')


def adopt_proxmox_changes(record, config, vmid):
    """Take into the record what the user changed in Proxmox since the last
    operation, as OCI Manage does before it acts: disks moved or grown, their
    options, host directories, mounts and devices added or taken away, data
    volumes taken off an optional path (kept as unused disks), variables,
    detached disks and raw lxc.* lines. The update then keeps them in the new
    container instead of refusing them. A change that cannot be kept safely,
    such as a disk taken off a path the recipe requires, still stops here and
    says why."""
    if (record.get('stack') or record.get('stack_member') or record.get('native_stack_intent')
            or record.get('deployment', {}).get('stack_managed')
            or sha(config) == record.get('observed', {}).get('config_sha256')):
        return record, config
    import oci_instance_reconcile as reconcile
    adoption = reconcile.propose(record, config)
    if not adoption:
        return record, config
    record = reconcile.commit_locked(instances.ROOT, vmid, adoption)
    msg_ok(translate('Changes made in Proxmox kept in the application record'))
    for line in adoption['details']:
        msg_info2(line)
        transaction.log(f'adopted from Proxmox: {line}')
    return record, instances.command('pct', 'config', str(vmid))


def backup_room(vmid, record, desired):
    """Room for the backup before the image is downloaded, with what the
    update carries from the rootfs next to it, as the update counts it."""
    extra = work_backup.carry_room(vmid, record, desired['deployment'], desired.get('template'))
    return work_backup.locate(instances.location(instances.ROOT, vmid).parent / 'transactions' / 'check',
                              [vmid], record, vmid, extra)


def in_place_changes(record, desired, config, operation):
    """How a Modify is applied without replacing the container: ('resources',
    changes) for CPU and memory, ('native', None) for what Proxmox changes in
    place, or (None, None) when the container is replaced."""
    if operation != 'recreate' or transaction.external_changes(record, config):
        return None, None
    import oci_resource_modify
    resource_changes = oci_resource_modify.changes(record, desired, config)
    if resource_changes:
        return 'resources', resource_changes
    import oci_native_modify
    if oci_native_modify.changes(record, desired, config):
        return 'native', None
    return None, None


def replaces_container(vmid, proposal=None, config=None):
    """Whether an update, or a Modify with this proposal, replaces the
    container: what decides whether its snapshots in Proxmox are lost. When
    it cannot be told, it is said to replace it."""
    try:
        record = instances.read(instances.ROOT, vmid)
        if proposal is None:
            return True
        if config is None:
            config = instances.command('pct', 'config', str(vmid))
        desired = transaction.candidate_contract(record, 'recreate', proposal)
        return in_place_changes(record, desired, config, 'recreate')[0] is None
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        return True


def installed_digest(record):
    """A protected recreation must never fall back to a floating tag."""
    observed = record.get('observed') or {}
    digest = observed.get('resolved_registry_digest') or (observed.get('image') or {}).get('manifest_digest')
    if not digest:
        raise ValueError(translate('Invalid saved image digest'))
    return digest


def update(vmid, acknowledge_external_data=False, proposal=None, keep_backup=None, pinned=None,
           acknowledge_snapshots=(), tag_selection=None):
    """`pinned` is the image a scheduled update or a manual tag preview checked: its digest
    and, for an image that follows its versions, the release it belongs to.
    `acknowledge_snapshots`: the snapshots the user agreed to lose."""
    operation = 'recreate' if proposal is not None else 'update'
    pinned = pinned if operation == 'update' else None
    msg_info(translate('Checking the container before the update...') if operation == 'update'
             else translate('Checking the container before modifying it...'))
    with native_reads.session(log=transaction.log), instances.locked(instances.ROOT, timeout=instances.OPERATION_WAIT):
        record = instances.read(instances.ROOT, vmid)
        if record['status'] != 'installed' or record.get('pending_transaction') or record.get('pending_stack_transaction'):
            raise ValueError(translate('The instance is not ready to be updated'))
        if operation == 'update':
            instances.require_updates_allowed(instances.ROOT, record)
        instances.await_watchdog_start([vmid])
        config = instances.command('pct', 'config', str(vmid))
        if tag_selection is not None:
            base, tag = tag_selection
            if not pinned or pinned[1] or tag_selection_base(record, config) != base:
                raise ValueError(translate('The application changed. Open it again and retry.'))
            # Recheck eligibility under the lock and derive the repository from the record.
            pinned = pinned[0], manual_tag_reference(record, tag)
        if operation == 'update':
            # A Modify proposal was prepared on the record as it is; it is not
            # changed under it.
            record, config = adopt_proxmox_changes(record, config, vmid)
        desired = transaction.candidate_contract(record, operation, proposal)
        try:
            changes = transaction.external_changes(record, config)
        except transaction.UnsupportedSettings:
            if operation != 'recreate':
                raise
            # Modify takes them, or says why it cannot, when it opens.
            raise ValueError(translate('The instance changed while it was being edited; open Modify again')) from None
        route, resource_changes = in_place_changes(record, desired, config, operation)
        # CPU/RAM edits retain the installed image and all unrelated native
        # settings. They do not implicitly update the application or depend
        # on the registry and the narrower recreation profile.
        if route == 'resources':
            import oci_resource_modify
            msg_ok(translate('Container checked'))
            import oci_operation_notice
            with oci_operation_notice.operation([vmid], 'modify', application_name(record, vmid)):
                backup_native_settings(vmid, keep_backup)
                return oci_resource_modify.apply(instances.ROOT, record, desired, config, resource_changes)
        if route == 'native':
            import oci_native_modify
            import oci_operation_notice
            with oci_operation_notice.operation([vmid], 'modify', application_name(record, vmid)):
                # Validate the native plan before an optional full backup.
                running = instances.command('pct', 'status', str(vmid)).strip() == b'status: running'
                oci_native_modify.refuse_high_availability(vmid, oci_native_modify.plan(record, desired, config),
                                                           running)
                report_own_address(record, desired)
                backup_native_settings(vmid, keep_backup)
                return oci_native_modify.apply(instances.ROOT, record, desired, config,
                                               acknowledge_external_data=acknowledge_external_data)
        # An unsupported native edit still uses the existing installer. Decide
        # the route before changing anything; actual validation/API failures
        # must not silently switch to a destructive fallback.
        # Also refuses a container that HA manages, before the image is downloaded.
        # Its snapshots matter once a new image is found.
        transaction.preflight(record, desired, config, snapshots=None)
        msg_ok(translate('Container checked'))
        if operation == 'update':
            transaction.warn_nearly_full([vmid])
        current = record['observed']['image'] if operation == 'update' else None
        check = lambda: backup_room(vmid, record, desired)
        published = {}
        if pinned:
            # The checked image, never what the tag moved to since.
            pinned_digest, target = pinned
            archive = None
            if pinned_digest not in (record['observed'].get('resolved_registry_digest'), current.get('manifest_digest')):
                if target:
                    msg_info2(f"{translate('New version:')} {image_tag(target)}")
                moved = {'reference': target} if target else {}
                archive, digest = resolve_archive(desired, config, current, check, required_digest=pinned_digest,
                                                  **moved)
        else:
            target = next_version(desired, published=published) if operation == 'update' else None
        cached = operation == 'recreate' or layer_cache.enabled()
        while not pinned:
            moved = {'reference': target} if target else {}
            if cached:
                options = dict(moved, local_archives=[record['observed'].get('archive_path')])
                if operation == 'recreate' and instances.updates_blocked(record):
                    options['required_digest'] = installed_digest(record)
                archive, digest = resolve_archive(desired, config, current, check, **options)
            else:
                archive, digest = resolve_archive(desired, config, current, check, **moved)
            if archive is not None or not target:
                break
            # A newer release that serves the installed image is no update:
            # the release after it is.
            transaction.log(f'{target} serves the installed image')
            following = next_version(desired, after=target, published=published)
            if not following:
                break
            target = following
        if archive is None:
            msg_ok(translate('The image is already up to date; nothing was changed.'))
            transaction.report_result('up-to-date')
            return
        # Replacing the container deletes its snapshots: only those the user
        # agreed to lose, before anything is stopped.
        found = transaction.refuse_snapshots(config, acknowledge_snapshots, vmid)
        if found:
            msg_info2(f"{translate('Snapshots of the container that are removed after its backup:')} "
                      f"{', '.join(snapshot['name'] for snapshot in found)}")
        # The transaction checks them again; here, before a kept backup.
        transaction.freeze_host_sources(record, desired, acknowledge_external_data,
                                        transaction.runtime_settings.file_binds(config))
        report_own_address(record, desired)
        file_storage = None
        if keep_backup:
            import oci_keep_backup
            oci_keep_backup.validate(keep_backup)
            if oci_keep_backup.dump_dir(keep_backup) is None:
                msg_info(f"{translate('Creating a backup in')} {keep_backup}...")
                oci_keep_backup.before_update(vmid, keep_backup)
                msg_ok(f"{translate('Backup created in')} {keep_backup}")
            else:
                file_storage = keep_backup
        kept = kept_settings(changes, desired['deployment'])
        if kept:
            msg_info2(f"{translate('Keeping the settings changed in Proxmox:')} {', '.join(kept)}")
        import oci_operation_notice
        # A single container is only recreated to apply the changes of Modify.
        kind = 'update' if operation == 'update' else 'modify'
        with oci_operation_notice.operation([vmid], kind, application_name(record, vmid)):
            transaction.apply(instances.ROOT, vmid, archive, operation, proposal=proposal,
                              registry_digest=digest, acknowledge_external_data=acknowledge_external_data,
                              keep_backup=file_storage, **({'force_archive': True} if keep_backup else {}), **moved,
                              acknowledge_snapshots=acknowledge_snapshots)
    marker = os.environ.get('OCI_RECREATED_MARKER')
    if marker:
        try:
            Path(marker).touch()
        except OSError:
            pass  # the menu that asked for it is gone


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int)
    parser.add_argument('--acknowledge-external-data', action='store_true')
    parser.add_argument('--acknowledge-snapshots', action='append', default=[], metavar='VMID:NAME,...')
    parser.add_argument('--proposal', type=Path)
    parser.add_argument('--keep-backup', metavar='STORAGE')
    parser.add_argument('--pinned-digest', metavar='DIGEST')
    parser.add_argument('--pinned-release', metavar='REFERENCE')
    parser.add_argument('--tag-selection', nargs=2, metavar=('BASE', 'TAG'))
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    try:
        proposal = json.loads(args.proposal.read_text()) if args.proposal else None
        if args.pinned_digest and not re.fullmatch(r'sha256:[a-f0-9]{64}', args.pinned_digest):
            raise ValueError(translate('Invalid registry digest'))
        pinned = (args.pinned_digest, args.pinned_release) if args.pinned_digest else None
        snapshots = transaction.acknowledged_snapshots(args.acknowledge_snapshots).get(args.vmid, ())
        selection = {'tag_selection': args.tag_selection} if args.tag_selection else {}
        update(args.vmid, args.acknowledge_external_data, proposal, args.keep_backup, pinned, snapshots, **selection)
        return 0
    except instances.UpdatesBlocked as error:
        msg_error(str(error))
        transaction.report_result('updates-blocked')
        return 1
    except BlockingIOError as error:
        msg_error(instances.busy_reason(
            error, translate('Another OCI operation is using the registry. This operation was not started.')))
        transaction.report_result('busy')
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        transaction.report_error(error, f'update-{args.vmid}')
        journal = transaction.pending_journal()
        if journal and not transaction.recover_failed_update(instances.ROOT, journal):
            transaction.recovery_hint()
        # Skipped for its snapshots, or for a shared directory a person has to
        # accept, only when nothing was stopped or changed.
        if transaction.failure_result() == 'not-modified':
            transaction.report_skipped(error)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
