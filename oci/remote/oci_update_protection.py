#!/usr/bin/env python3
"""Block or allow image updates without changing the image, schedule or checks."""
import argparse
import copy
import json
import subprocess
import sys

import oci_carried_record
import oci_instances as instances
from oci_ui import translate


def _validate(root, selected, primary):
    """Refuse an incomplete application, a reused VMID or a pending recovery."""
    members = (primary.get('stack') or {}).get('members', [])
    if not members and (primary.get('stack') or selected.get('stack_member')):
        raise ValueError(translate('This stack has no saved members to update.'))
    ids = {member['vmid'] for member in members}
    if members and (len(ids) != len(members) or not {primary['vmid'], selected['vmid']} <= ids):
        raise ValueError(translate('A stack member has a different identity'))
    for member in members or [primary]:
        vmid = member['vmid']
        record = primary if vmid == primary['vmid'] else instances.read(root, vmid)
        if record.get('status') != 'installed' or instances.operation_pending(record):
            raise ValueError(translate('The instance is not ready to be updated'))
        link = record.get('stack_member') or {}
        if members and (link.get('stack_id') != primary['installation_id']
                        or link.get('primary_vmid') != primary['vmid']
                        or record['installation_id'] != member['installation_id']):
            raise ValueError(translate('A stack member has a different identity'))
        if (not (instances.PVE / 'lxc' / f'{vmid}.conf').is_file()
                or instances.identity(instances.command('pct', 'config', str(vmid))) != record['installation_id']):
            raise ValueError(translate('The selected CT does not match its OCI record. Its configuration will not be modified or deleted.'))


def set_blocked(root, vmid, blocked, installation_id=None, expected=None):
    """One atomic write on the main record, including its own recovery copy.
    Menu and Monitor also name the installation and setting they displayed."""
    with instances.locked(root):
        selected = instances.read(root, vmid)
        primary = instances.stack_primary(root, selected)
        if (primary is None or (installation_id is not None and selected['installation_id'] != installation_id)
                or (expected is not None and instances.updates_blocked(primary) != expected)):
            raise ValueError(translate('The application changed. Open it again and retry.'))
        _validate(root, selected, primary)
        main = primary['vmid']
        path = instances.location(root, main)
        # A migration may have brought back newer settings. Refuse even
        # a no-op before carry can retire the local record or a write can
        # change its mtime and hide the newer copy from another node.
        if oci_carried_record.replaced_elsewhere(
                primary, path, oci_carried_record.read_cluster(main), instances.local_node()):
            raise ValueError(translate('The application changed. Open it again and retry.'))
        if instances.updates_blocked(primary) == blocked:
            return main
        if oci_carried_record.carry(root, main, verify=True) not in ('current', 'carried'):
            raise ValueError(translate('The application changed. Open it again and retry.'))
        previous = copy.deepcopy(primary)
        primary['deployment']['updates_blocked'] = blocked
        for member in (primary.get('stack') or {}).get('members', []):
            if member['vmid'] == main:
                member['deployment']['updates_blocked'] = blocked
        try:
            instances.write(path, primary)
            if oci_carried_record.carry(root, main) not in ('current', 'carried'):
                raise ValueError(translate('The application changed. Open it again and retry.'))
        except Exception:
            # A failed save must not silently unblock updates. A superseded
            # record can have been retired by carry: never bring it back.
            if instances.has_contract(root, main) and instances.read(root, main) == primary:
                instances.write(path, previous)
            raise
        return main


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['set'])
    parser.add_argument('vmid', type=int)
    parser.add_argument('state', choices=['on', 'off'])
    parser.add_argument('--installation-id', required=True)
    parser.add_argument('--expected', required=True, choices=['on', 'off'])
    args = parser.parse_args()
    try:
        vmid = set_blocked(instances.ROOT, args.vmid, args.state == 'on',
                           args.installation_id, args.expected == 'on')
    except BlockingIOError:
        print(translate('Another OCI operation is using the instance registry.'), file=sys.stderr)
        return 3
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps({'vmid': vmid, 'updates_blocked': args.state == 'on'}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
