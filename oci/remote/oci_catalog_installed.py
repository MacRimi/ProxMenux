#!/usr/bin/env python3
"""Local recipe identities for the Monitor catalog and its install wizard."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys

import oci_instances as instances
from oci_installation_state import installed_recipe, private_directory
from oci_ui import translate

ROOT = instances.ROOT
CONFIGS = instances.PVE / 'lxc'
LOCKS = Path('/run/proxmenux/oci-catalog')


def _represents_application(record):
    """Do not fall back to a service's own image on a broken stack link."""
    member = record.get('stack_member')
    stack = record.get('stack')
    if member is None and stack is None:
        return not (record.get('deployment') or {}).get('stack_managed')
    if not isinstance(stack, dict) or not isinstance(stack.get('template'), dict):
        return False
    own = record['installation_id']
    if member is not None and (member.get('primary_vmid') != record['vmid']
                               or member.get('stack_id', own) != own):
        return False
    return stack.get('id', own) == own


def _pending_stack(path, vmid):
    # Before publication the primary still carries its own service image.
    # Only the assembly journal identifies the requested application.
    saved, members = instances._read_assembly(path / 'stack-assembly.json', vmid)
    for member in members:
        expected = saved['expected_installation_ids'][str(member)]
        if (instances.read(ROOT, member)['installation_id'] != expected
                or instances.native_identity((CONFIGS / f'{member}.conf').read_bytes()) != expected):
            return {}
    return saved['template']


def installed():
    return installation_inventory()[0]


def installation_inventory():
    guests, pending = installed_guests()
    return set(guests), pending


def installed_guests():
    """The containers of each installed recipe, and the recipes in progress.
    Only the main container represents a stack. A stopped guest still
    counts. Neither a stale contract nor a copy of the Notes is enough."""
    templates, pending = {}, set()
    if ROOT.is_symlink():
        raise ValueError(translate('Unsafe registry directory'))
    try:
        paths = list(ROOT.iterdir())
    except FileNotFoundError:
        return templates, pending
    # PVE exposes only this node's guests here. Do not treat an unavailable
    # cluster filesystem as an empty inventory.
    CONFIGS.stat()
    for path in paths:
        if not path.name.isdecimal() or path.is_symlink():
            continue
        vmid = int(path.name)
        try:
            config = (CONFIGS / f'{vmid}.conf').read_bytes()
            record = instances.read(ROOT, vmid)
            if (record.get('status') not in ('installed', 'updating', 'recovering', 'installing', 'assembling')
                    or instances.native_identity(config) != record['installation_id']):
                continue
            if instances.unpublished_member(record):
                recipe = _pending_stack(path, vmid)
            elif _represents_application(record):
                recipe = installed_recipe(record)
            else:
                continue
            if (recipe.get('proxmox') or {}).get('custom_definition'):
                continue
            key = recipe.get('id')
            if isinstance(key, str) and key:
                if record['status'] in ('installing', 'assembling'):
                    pending.add(key)
                else:
                    templates.setdefault(key, []).append(vmid)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue  # Gone, another node's, unreadable or not a valid installation.
    return templates, pending


@contextmanager
def installing(key):
    """Serialize this recipe across Monitor terminals, without holding the
    instance registry lock that the installer itself will need."""
    private_directory(LOCKS)
    path = LOCKS / hashlib.sha256(key.encode()).hexdigest()
    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600), 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(translate('An OCI application operation is in progress. Wait for it to finish and try again.')) from None

        def check():
            if key in installed():
                raise ValueError(translate('This application is already installed on this node.'))

        check()
        yield check


if __name__ == '__main__':
    if sys.argv[1:] == ['--guests']:
        print(json.dumps({key: sorted(vmids) for key, vmids in sorted(installed_guests()[0].items())}))
    else:
        print(json.dumps(sorted(installed())))
