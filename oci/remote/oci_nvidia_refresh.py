#!/usr/bin/env python3
"""Explicit stopped-CT NVIDIA refresh. Never changes the desired deployment."""
from __future__ import annotations

import argparse
import copy
import os
from pathlib import Path
import subprocess

import oci_host_mounts as host_mounts
import oci_instances as instances
import oci_nvidia_runtime as nv
import oci_usb_passthrough as usb_passthrough
from oci_ui import translate, msg_info, msg_ok, msg_error
import oci_mount_lock


def destination(root, name):
    if not name.startswith('/') or '..' in Path(name).parts:
        raise ValueError(translate('Invalid NVIDIA destination'))
    parent = (root / name.lstrip('/')).parent.resolve()
    if parent != root and root not in parent.parents:
        raise ValueError(translate('The NVIDIA destination escapes the rootfs'))
    return parent / Path(name).name


def prepare(root, plan):
    root = root.resolve()
    # Validate every destination before making any rootfs change.
    files = {name: destination(root, name) for name in plan['inventory']['files']}
    links = {name: destination(root, name) for name in plan['links']}
    for path in list(files.values()) + list(links.values()):
        if path.exists() and not path.is_file() and not path.is_symlink():
            raise ValueError(translate('The NVIDIA destination cannot be replaced'))
    for path in files.values():
        create_parent(path.parent, root)
        if path.is_symlink():
            path.unlink()
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            os.close(fd)
            owner = path.parent.stat()
            os.chown(path, owner.st_uid, owner.st_gid)
    for name, path in links.items():
        create_parent(path.parent, root)
        if path.exists() or path.is_symlink():
            path.unlink()
        path.symlink_to(plan['links'][name])
    # Native LXC cannot mount onto an alias in a usr-merged image.
    lines = []
    for line in plan['config'].decode().splitlines():
        if (line.startswith('lxc.mount.entry: ') and not usb_passthrough.own(line)
                and not nv.own_manifest(line)):
            fields = line.split(': ', 1)[1].split()
            fields[1] = str(files['/' + fields[1]].relative_to(root))
            line = 'lxc.mount.entry: ' + ' '.join(fields)
        lines.append(line)
    return ('\n'.join(lines) + '\n').encode()


def create_parent(path, root):
    if path.exists():
        if not path.is_dir():
            raise ValueError(translate('The parent of an NVIDIA destination is not a directory'))
        return
    if path == root:
        raise ValueError(translate('The rootfs is not mounted'))
    create_parent(path.parent, root)
    path.mkdir(mode=0o755)
    owner = path.parent.stat()
    os.chown(path, owner.st_uid, owner.st_gid)



def recorded_inventory(record):
    # Older records may lack the runtime inventory; the live host fills it.
    value = (record['observed'].get('gpu_devices') or {}).get(nv.KEY)
    return value if value is not None else nv.snapshot()

def rebuild(root, vmid, same_gpu=False):
    """Point a stopped container at the NVIDIA driver of this host. The caller
    holds the registry and the container is not started: it is the step a
    restore on a host with another driver needs before the first start.
    Returns whether anything had to change."""
    record = instances.read(root, vmid)
    config = instances.command('pct', 'config', str(vmid))
    if not instances.same_config_except_notes(record, config):
        raise ValueError(translate('The container identity or configuration changed'))
    plan = nv.refresh_plan(config, recorded_inventory(record), same_gpu=same_gpu,
                           manifests=nv.manifest_lines(record['deployment']), deployment=record['deployment'])
    if not plan['changed']:
        return False
    if instances.command('pct', 'status', str(vmid)).strip() != b'status: stopped':
        # What it runs with is of this host: the rest waits for a refresh.
        if not plan['required']:
            return False
        raise ValueError(translate('Stop the container before the NVIDIA refresh'))
    if not oci_mount_lock.mount(vmid, instances.command):
        raise ValueError(f"{translate('Could not mount the container filesystem:')} CT {vmid}")
    try:
        candidate = prepare(Path(f'/var/lib/lxc/{vmid}/rootfs'), plan)
    finally:
        oci_mount_lock.release(vmid, instances.command)
    Path(f'/etc/pve/lxc/{vmid}.conf').write_bytes(candidate)
    updated = copy.deepcopy(record)
    updated['observed'] = instances.observe(vmid, record['installation_id'],
        record['observed']['archive_path'], record['observed']['resolved_registry_digest'],
        record['observed']['image'])
    host_mounts.keep_recorded(record['observed'], updated['observed'])
    nv.check_mounts(updated['observed']['config'].encode(), plan['inventory'])
    nv.check_devices(updated['observed']['config'].encode(), plan['attached'])
    instances.write(instances.location(root, vmid), updated)
    return True


def refresh(root, vmid, apply=False):
    with instances.locked(root):
        record = instances.read(root, vmid)
        if record['status'] != 'installed' or record.get('pending_transaction'):
            raise ValueError(translate('The instance has a pending operation'))
        if not nv.enabled(record['deployment']):
            raise ValueError(translate('The instance does not use NVIDIA'))
        instances.await_watchdog_start([vmid])
        config = instances.command('pct', 'config', str(vmid))
        if not instances.same_config_except_notes(record, config):
            raise ValueError(translate('The container identity or configuration changed'))
        previous = recorded_inventory(record)
        plan = nv.refresh_plan(config, previous, manifests=nv.manifest_lines(record['deployment']),
                               deployment=record['deployment'])
        journal = instances.location(root, vmid).parent / 'nvidia-refresh.json'
        if journal.exists() or journal.is_symlink():
            raise ValueError(translate('A previous NVIDIA refresh is pending review'))
        if not apply:
            msg_ok(translate('Current NVIDIA inventory resolved: a refresh is required') if plan['changed']
                   else translate('Current NVIDIA inventory resolved: no refresh is required'))
            return
        if not plan['changed']:
            msg_ok(translate('The NVIDIA runtime is up to date; the container is not modified or started'))
            return
        if instances.command('pct', 'status', str(vmid)).strip() != b'status: stopped':
            raise ValueError(translate('Stop the container before the NVIDIA refresh'))
        msg_info(translate('Refreshing the NVIDIA runtime...'))
        if not oci_mount_lock.mount(vmid, instances.command):
            raise ValueError(f"{translate('Could not mount the container filesystem:')} CT {vmid}")
        try:
            instances.write(journal, {'phase': 'preparing', 'record': record,
                                      'inventory': plan['inventory']})
            candidate = prepare(Path(f'/var/lib/lxc/{vmid}/rootfs'), plan)
        finally:
            oci_mount_lock.release(vmid, instances.command)
        nv.verify(plan['inventory'])
        if instances.command('pct', 'config', str(vmid)) != config:
            raise ValueError(translate('The configuration changed during the NVIDIA refresh'))
        conf = Path(f'/etc/pve/lxc/{vmid}.conf')
        # Same native configuration file used by the common installer.
        conf.write_bytes(candidate)
        instances.write(journal, {'phase': 'validating', 'record': record,
                                  'inventory': plan['inventory']})
        instances.command('pct', 'start', str(vmid))
        try:
            nv.validate_runtime(vmid, plan['inventory'], record['deployment'])
        finally:
            instances.command('pct', 'shutdown', str(vmid), '--timeout', '30')
        updated = copy.deepcopy(record)
        updated['observed'] = instances.observe(vmid, record['installation_id'],
            record['observed']['archive_path'], record['observed']['resolved_registry_digest'],
            record['observed']['image'])
        host_mounts.keep_recorded(record['observed'], updated['observed'])
        nv.check_mounts(updated['observed']['config'].encode(), plan['inventory'])
        nv.check_devices(updated['observed']['config'].encode(), plan['attached'])
        if not nv.same_inventory((updated['observed'].get('gpu_devices') or {}).get(nv.KEY) or nv.NOTHING,
                                 plan['inventory']):
            raise ValueError(translate('The observed inventory differs from the validated runtime'))
        nv.verify(plan['inventory'])
        instances.write(instances.location(root, vmid), updated)
        journal.unlink()
        msg_ok(translate('NVIDIA refresh validated; the container is stopped and its settings are kept'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int)
    parser.add_argument('--root', type=Path, default=instances.ROOT)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        refresh(args.root, args.vmid, args.apply)
    except BlockingIOError as error:
        msg_error(instances.busy_reason(
            error, translate('Another OCI operation is using the registry. This operation was not started.')))
        raise SystemExit(1)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        msg_error(str(error) if not isinstance(error, KeyError) else
                  translate('The saved OCI record is incomplete or has an unexpected format.'))
        raise SystemExit(1)
