#!/usr/bin/env python3
"""Adapt the OCI menu to the ProxMenux Monitor checker and its native cache.

This module never contacts a registry or writes an update-status cache.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
import time

import oci_instances as instances
from oci_installation_state import TAG, moved_reference, parse_config
from oci_ui import translate

APPS = Path('/etc/proxmenux/apps')
SOCKET = Path('/run/proxmenux-monitor/oci-check.sock')
# The Monitor checks once a day; a result is kept a while longer, so the menu
# does not show it as unknown just before the next check.
MAX_AGE = 36 * 60 * 60
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def title(record):
    try:
        template = (record.get('stack') or {}).get('template') or record.get('template') or {}
        name = (template.get('catalog_ui') or {}).get('title')
        if isinstance(name, dict):
            name = name.get('en_US') or name.get('en')
        return str(name or record.get('deployment', {}).get('hostname') or f"CT {record['vmid']}")
    except (AttributeError, TypeError):
        return f"CT {record['vmid']}"


def snapshot(root=instances.ROOT, configs=Path('/etc/pve/lxc')):
    """Use local native config files: opening the menu makes no PVE/API calls."""
    records = {}
    if not root.is_dir() or root.is_symlink():
        return []
    for path in sorted(root.iterdir()):
        if not path.name.isdecimal() or int(path.name) < 100:
            continue
        vmid = int(path.name)
        native = configs / f'{vmid}.conf'
        if not native.is_file():
            continue  # Deleted guests and guests on another node are not this host's apps.
        try:
            record = instances.read(root, vmid)
            config = native.read_bytes()
            current = config.split(b'\n[', 1)[0]
            identity = instances.native_identity(current)
            architecture = parse_config(current).get('arch')
            reference = moved_reference(record['template']['container_contract']['image']['reference'])
            image = (record.get('observed') or {}).get('image') or {}
            ready = (record.get('status') == 'installed'
                     and not record.get('pending_transaction')
                     and not record.get('pending_stack_transaction')
                     and identity == record['installation_id']
                     and architecture in ('amd64', 'arm64')
                     and isinstance(reference, str) and reference
                     and DIGEST.fullmatch(str(image.get('manifest_digest', ''))))
            primary = int((record.get('stack_member') or {}).get('primary_vmid') or vmid)
            records[vmid] = {'vmid': vmid, 'primary': primary, 'record': record,
                             'reference': reference,
                             'architecture': architecture, 'image': image,
                             'ready': bool(ready)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Never call an unreadable, incomplete or mismatched guest up to date.
            records[vmid] = {'vmid': vmid, 'primary': vmid, 'record': {'vmid': vmid},
                             'ready': False}
    groups = {}
    for member in records.values():
        groups.setdefault(member['primary'], []).append(member)
    applications = []
    for primary, members in sorted(groups.items()):
        main = records.get(primary)
        try:
            expected = instances.stack_members_by_vmid((main or {}).get('record', {}))
            complete = main is not None and main['primary'] == primary
        except (ValueError, TypeError, KeyError, AttributeError):
            expected, complete = {}, False
        # A previous installation at this VMID may have left other members.
        if main is not None:
            members = [m for m in members if m['vmid'] == primary or m['vmid'] in expected]
        present = {m['vmid'] for m in members}
        complete = complete and expected.keys() <= present and all(
            vmid == primary or instances.stack_member_matches(main['record'], saved, records[vmid]['record'])
            for vmid, saved in expected.items())
        applications.append({'vmid': primary, 'title': title((main or members[0])['record']),
                             'members': members,
                             'complete': complete})
    return applications


def cached(root=instances.ROOT, configs=Path('/etc/pve/lxc'), now=None, apps=APPS, failed=()):
    """Read the Monitor's sidecars; obey its primary-container stack policy.
    An application whose last check failed keeps no older result."""
    inventory = snapshot(root, configs)
    result = {'checked': False, 'available': [], 'unknown': 0, 'applications': len(inventory)}
    instant = time.time() if now is None else now
    for app in inventory:
        try:
            if app['vmid'] in failed:
                result['checked'] = True
                raise ValueError('Check failed')
            if not app['complete'] or not all(member['ready'] for member in app['members']):
                raise ValueError('Incomplete installation')
            main = next(member for member in app['members'] if member['vmid'] == app['vmid'])
            path = apps / f"{app['vmid']}.json"
            if path.is_symlink():
                raise ValueError('Invalid cache')
            data = json.loads(path.read_text())
            candidates = [row for row in data['apps'] if row.get('installed_via') == 'oci_image']
            if str(data['vmid']) != str(app['vmid']) or len(candidates) != 1:
                raise ValueError('Ambiguous application')
            state = candidates[0]['state']
            stamp = datetime.datetime.strptime(state['checked_at'], '%Y-%m-%dT%H:%M:%SZ')
            age = instant - stamp.replace(tzinfo=datetime.timezone.utc).timestamp()
            # The Monitor names the image as the record saved it, before or after it moved.
            if (not 0 <= age <= MAX_AGE or state.get('error')
                    or state.get('installed_digest') != main['image']['manifest_digest']
                    or moved_reference(state.get('image_reference')) != main['reference']
                    or type(state.get('update_available')) is not bool
                    or not DIGEST.fullmatch(str(state.get('latest_digest', '')))):
                raise ValueError('Unusable result')
            # The check of a stack read the image of every member too: once one
            # of them changed, a dependencies-only update included, it no longer
            # describes what is installed.
            checked_members = state.get('members') if isinstance(state.get('members'), dict) else {}
            live = {str(m['vmid']) for m in app['members'] if m['vmid'] != app['vmid']}
            if (checked_members and set(checked_members) != live) or any(
                    not isinstance(item, dict) or str(item.get('vmid')) not in live
                    for item in state.get('changed_members') or []):
                raise ValueError('Unusable result')
            for member in app['members']:
                saved = checked_members.get(str(member['vmid']))
                if member['vmid'] == app['vmid'] or not isinstance(saved, dict):
                    continue
                if saved.get('installed_digest') and saved['installed_digest'] != member['image']['manifest_digest']:
                    raise ValueError('Unusable result')
                if saved.get('image_reference') and moved_reference(saved['image_reference']) != member['reference']:
                    raise ValueError('Unusable result')
            result['checked'] = True
            if state['update_available']:
                entry = {'vmid': app['vmid'], 'title': app['title']}
                # Keep the notification. Only the choice to install changes.
                if instances.updates_blocked(main['record']):
                    entry['updates_blocked'] = True
                # The release an image that follows its versions moves to.
                if isinstance(state.get('latest_tag'), str) and TAG.fullmatch(state['latest_tag']):
                    entry['version'] = state['latest_tag']
                result['available'].append(entry)
            if state.get('registry_retry'):
                result['unknown'] += 1  # Same retained result and retry as the Monitor.
        except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
            result['unknown'] += 1
    return result


def monitor_available(path=SOCKET):
    try:
        parent, endpoint = path.parent.lstat(), path.lstat()
        if not (stat.S_ISDIR(parent.st_mode) and parent.st_uid == 0
                and not parent.st_mode & 0o077 and stat.S_ISSOCK(endpoint.st_mode)
                and endpoint.st_uid == 0 and not endpoint.st_mode & 0o077):
            return False
        # A Monitor that stopped without cleaning up leaves the socket behind.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            probe.connect(str(path))
        return True
    except OSError:
        return False


def check(root=instances.ROOT, configs=Path('/etc/pve/lxc'), progress=None, path=SOCKET):
    """Request the existing checker in its own Monitor process, without HTTP."""
    if not monitor_available(path):
        raise RuntimeError('ProxMenux Monitor checker unavailable')
    inventory = snapshot(root, configs)
    rows = []
    for app in inventory:
        if not app['complete'] or not all(member['ready'] for member in app['members']):
            continue
        main = next(member for member in app['members'] if member['vmid'] == app['vmid'])
        rows.append({'vmid': app['vmid'], 'installation_id': main['record']['installation_id']})
    total, skipped = len(inventory), len(inventory) - len(rows)
    if progress:
        progress(0, total)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(600)  # Native registry timeouts and retries remain authoritative.
        connection.connect(str(path))
        connection.sendall((json.dumps({'applications': rows}) + '\n').encode())
        completed = -1
        with connection.makefile('rb') as stream:
            while True:
                line = stream.readline(4097)
                if not line or len(line) > 4096:
                    raise RuntimeError('Monitor check incomplete')
                event = json.loads(line)
                if event.get('done') is True and completed == len(rows):
                    failed = event.get('failed', [])
                    if not isinstance(failed, list) or any(type(vmid) is not int for vmid in failed):
                        raise RuntimeError('Monitor check incomplete')
                    return failed
                done, count = event.get('completed'), event.get('total')
                if (type(done) is not int or type(count) is not int
                        or count != len(rows) or not completed <= done <= count or done < 0):
                    raise RuntimeError('Monitor check unavailable')
                completed = done
                if progress:
                    progress(skipped + completed, total)


def emit(event):
    message = (json.dumps(event) + '\n').encode()
    try:
        os.write(sys.stdout.fileno(), message)
    except (BlockingIOError, BrokenPipeError):
        pass


def emit_progress(completed, total):
    emit({'completed': completed, 'total': total})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=instances.ROOT)
    parser.add_argument('--configs', type=Path, default=Path('/etc/pve/lxc'))
    parser.add_argument('--progress', action='store_true', help=translate('Emit numeric progress for the OCI menu'))
    args = parser.parse_args()
    try:
        if args.progress:
            os.set_blocking(sys.stdout.fileno(), False)
        failed = check(args.root, args.configs, progress=emit_progress if args.progress else None)
        if args.progress and failed:
            emit({'failed': failed})
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
