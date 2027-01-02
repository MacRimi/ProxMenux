"""Local PVE instance selection and explicit recovery UI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from . import images
from .i18n import N_, source_text, translate
from .ui import UserCancelled, menu_size

STATUS_LABELS = {'installed': N_('installed'), 'failed': N_('failed'), 'updating': N_('updating'),
                 'recovering': N_('recovering'), 'installing': N_('installing'),
                 'assembling': N_('assembling')}


class CancelledOperation:
    """An explicit user decline; remains false for menu and batch callers."""

    def __bool__(self):
        return False


CANCELLED = CancelledOperation()
# One directory per running container.
LXC_CGROUPS = Path('/sys/fs/cgroup/lxc')


def public_row(record, decision):
    return {'vmid': record['vmid'], 'hostname': record.get('deployment', {}).get('hostname',
            f'OCI {record["vmid"]}'),
            'title': source_text(record.get('template', {}).get('catalog_ui', {}).get('title')),
            'image': str(record.get('template', {}).get('container_contract', {}).get('image', {})
                         .get('reference', '')).split('@', 1)[0].rsplit('/', 1)[-1],
            'status': record['status'], 'reason': decision.get('reason'),
            'pending': bool(record.get('pending_transaction')),
            'stack_pending': bool(record.get('pending_stack_transaction')),
            'stack': bool(record.get('stack') or record.get('stack_member')
                          or record.get('native_stack_intent'))}


def inventory(project, progress=None):
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    with instances.locked(instances.ROOT):
        resources = json.loads(instances.command('pvesh', 'get', '/cluster/resources',
            '--type', 'vm', '--output-format', 'json'))
        registered = set()
        for directory in instances.ROOT.iterdir():
            if directory.name.isdecimal() and instances.has_contract(instances.ROOT, int(directory.name)):
                vmid = int(directory.name)
                registered.add(vmid)
                record = instances.read(instances.ROOT, vmid)
                registered.update(member['vmid'] for member in record.get('stack', {}).get('members', []))
        configs = {}
        selected = [row for row in resources if row.get('type') == 'lxc'
                    and int(row['vmid']) in registered]
        for index, row in enumerate(selected, 1):
            if progress:
                progress(f"{translate('Checking OCI')} {index}/{len(selected)}: CT {row['vmid']}...")
            if row.get('type') == 'lxc':
                configs[int(row['vmid'])] = instances.command('pvesh', 'get',
                    f'/nodes/{row["node"]}/lxc/{row["vmid"]}/config', '--output-format', 'json')
        decisions = instances.reconcile(instances.ROOT, resources, configs)
        rows = []
        for decision in decisions:
            if decision['action'] != 'keep' or not on_this_node(decision['vmid']):
                continue
            record = instances.read(instances.ROOT, decision['vmid'])
            row = public_row(record, decision)
            row['title'] = _row_title(instances, record, row)
            rows.append(row)
        return rows


def on_this_node(vmid, configs=Path('/etc/pve/lxc')):
    """A container migrated to another node of the cluster is that node's
    application; its record stays here as history and shows again if the
    container comes back."""
    return (configs / f'{int(vmid)}.conf').is_file()


def saved_inventory(project, wait=True):
    """Open the selector without invoking Proxmox or changing saved contracts.
    Without `wait`, a registry held by anything else is not waited for."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    with instances.locked(instances.ROOT, timeout=instances.OPERATION_WAIT if wait else 0):
        rows = []
        for directory in sorted(instances.ROOT.iterdir(), key=lambda path: path.name.zfill(10)):
            if not (directory.name.isdecimal() and instances.has_contract(instances.ROOT, int(directory.name))
                    and on_this_node(int(directory.name))):
                continue
            record = instances.read(instances.ROOT, int(directory.name))
            row = public_row(record, {'reason': 'not-yet-checked'})
            primary = instances.stack_primary(instances.ROOT, record)
            if primary and instances.updates_blocked(primary):
                row['updates_blocked'] = True
            row['title'] = _row_title(instances, record, row)
            if row['hostname'] == f"OCI {record['vmid']}":
                row['hostname'] = _config_hostname(record['vmid']) or row['hostname']
            rows.append(row)
        return rows


def _row_title(instances, record, row):
    """The name of a container in the lists: a member of a stack is named after
    its stack and its role, since its own template only carries the name of
    its Compose service ("app", "postgres")."""
    if row.get('stack'):
        return _stack_title(instances, record) or row['title']
    return row['title'] or _stack_title(instances, record)


def _stack_title(instances, record):
    """Members of a dedicated stack keep a minimal template: name them after the stack."""
    member = record.get('stack_member') or {}
    primary_id = member.get('primary_vmid', record['vmid'])
    try:
        primary = record if primary_id == record['vmid'] else instances.read(instances.ROOT, primary_id)
    except (OSError, ValueError, KeyError):
        return ''
    # Another installation that took the VMID of the main container is not its stack.
    if primary is not record and primary.get('installation_id') != member.get('stack_id'):
        return ''
    for source in (primary.get('stack', {}), primary.get('native_stack_intent', {})):
        title = source_text(source.get('template', {}).get('catalog_ui', {}).get('title'))
        if title:
            role = record.get('deployment', {}).get('role') or record.get('stack_member', {}).get('name')
            return f"{title} · {role}" if role and primary_id != record['vmid'] else title
    return ''


def _config_hostname(vmid):
    for path in Path('/etc/pve/nodes').glob(f'*/lxc/{vmid}.conf'):
        try:
            for line in path.read_text().splitlines():
                if line.startswith('hostname:'):
                    return line.split(':', 1)[1].strip()
                if line.startswith('['):
                    break
        except OSError:
            continue
    return ''


def _selected_configuration(vmid):
    """Reuse pct's output only while its complete native source is unchanged.

    The forced carried-record verification has just fetched a fresh config.
    Older installations without that source-keyed cache still query pct.
    The lifecycle backend independently validates again before any mutation.
    """
    import oci_instances as instances
    try:
        import oci_carried_record
        reader = getattr(oci_carried_record, 'configuration', None)
        config = reader(instances.ROOT, vmid) if reader else None
        if isinstance(config, str) and config:
            return config.encode()
    except (ImportError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass
    return instances.command('pct', 'config', str(vmid))


def check_selected(project, row):
    """Validate only the chosen container; lifecycle backends validate its stack."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    with instances.locked(instances.ROOT, timeout=instances.OPERATION_WAIT):
        record = instances.read(instances.ROOT, row['vmid'])
        config = _selected_configuration(row['vmid'])
        marker = instances.identity(config)
        if instances.unpublished_member(record):
            # There is no published stack contract yet. Never infer ownership
            # from a missing mark, a service name or an intended VMID.
            import oci_remove
            reason = 'matched' if marker == record['installation_id'] else 'identity-unconfirmed'
            return dict(public_row(record, {'reason': reason}),
                        incomplete=oci_remove.incomplete_token(record, config))
        if marker == record['installation_id']:
            reason = 'matched'
        elif marker is None:
            # Its configuration decides whether it is still the application's:
            # when it is, the mark goes back to its Notes.
            reason = 'unmarked'
            if instances.lost_mark(record, config):
                try:
                    instances.restore_mark(row['vmid'], record['installation_id'], config)
                    reason = 'matched'
                except (OSError, subprocess.SubprocessError):
                    pass
        else:
            reason = 'identity-unconfirmed'
        return public_row(record, {'reason': reason})


def forget_record(project, vmid):
    """Retire the record of an application whose container cannot be confirmed
    as its own. When the container there carries another installation, or
    none and differs from the one the record saw in its disks, mount points,
    network or image, what the record added to the host is released first,
    as the orphan sweep does; otherwise nothing but the record is touched.
    Returns 'forgotten', or why the record was kept: 'busy', 'marked',
    'unreadable' or 'unreleased'."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    with instances.locked(instances.ROOT, timeout=instances.OPERATION_WAIT):
        record = instances.read(instances.ROOT, vmid)
        if instances.operation_pending(record) or record.get('status') in instances.ACTIVE:
            return 'busy'
        try:
            config = instances.command('pct', 'config', str(vmid))
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return 'unreadable'
        live = instances.identity(config)
        if live == record['installation_id']:
            return 'marked'
        if live is not None or instances.other_guest(record, config):
            import oci_remove
            return 'forgotten' if oci_remove.retire_replaced(instances.ROOT, vmid) else 'unreleased'
        instances.retire(instances.ROOT, vmid, record)
        return 'forgotten'


FORGET_KEPT = {
    'busy': N_('The OCI record was kept: an operation of this application is under way.'),
    'marked': N_('The OCI record was kept: its container carries the mark again.'),
    'unreadable': N_('The OCI record was kept: the configuration of its container could not be read on this node.'),
    'unreleased': N_('The OCI record was kept: the host resources of this application could not be released. Try again later.'),
}


def _offer_forget(project, ui, vmid):
    """The container at the VMID of a record is never touched when it cannot
    be confirmed as the application's; the record alone can be forgotten."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    record = instances.read(instances.ROOT, vmid)
    try:
        config = instances.command('pct', 'config', str(vmid))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        config = None
    live = instances.identity(config) if config is not None else None
    text = translate('The selected CT does not match its OCI record. Its configuration will not be modified or deleted.')
    released = translate('Forget this OCI record? What this application added to the host for its own container, such as its host firewall rule, is released with it.')
    if live is not None and live != record['installation_id']:
        text += (f"\n\n{translate('The container at this VMID belongs to another OCI installation and is not touched.')}"
                 f"\n\n{released}")
    elif config is not None and instances.other_guest(record, config):
        text += (f"\n\n{translate('The container at this VMID lacks the ProxMenux mark and its disks, mount points, network or image differ from its record, so it is not confirmed as this application. It is not touched.')}"
                 f"\n\n{released}")
    else:
        text += (f"\n\n{translate('If this container is still the application and only its Notes were edited, add this mark back to its Notes instead:')}"
                 f"\n\n  proxmenux-instance={record['installation_id']}\n\n"
                 f"{translate('Forget this OCI record? Only the saved record is removed from this host; the container, its disks and the host are not touched.')}")
    if not ui.confirm(text, default=False):
        return CANCELLED
    result = forget_record(project, vmid)
    if result != 'forgotten':
        ui.message(translate(FORGET_KEPT[result]), translate('OCI management'))
        return False
    ui.message(translate('OCI record forgotten. The container was not touched.'), translate('OCI management'))
    return True


def _manage_unmarked(project, ui, row, action):
    """A container whose Notes lost the ProxMenux mark and that is not
    confirmed as the application's: the removal asks the user whether it
    still is. Updating or modifying waits for the mark."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    record = instances.read(instances.ROOT, row['vmid'])
    primary = instances.stack_primary(instances.ROOT, record) if row.get('stack') else None
    if action is None:
        options = [('remove', translate('Remove: delete the application and its containers'))]
        # A container of a stack is never forgotten alone: the other records
        # of the stack still name it.
        if not row.get('stack'):
            options.append(('forget', translate('Forget the OCI record: the container is not touched')))
        try:
            config = _selected_configuration(row['vmid'])
        except (OSError, RuntimeError, subprocess.SubprocessError):
            config = None
        mark = f"\n\n  proxmenux-instance={record['installation_id']}"
        if config is not None and instances.lost_mark(record, config):
            # Its mark could not be put back.
            text = translate('CT {vmid} lacks the ProxMenux mark in its Notes. To update or modify the application, add this mark back to its Notes:').format(vmid=row['vmid']) + mark
        elif config is not None and instances.other_guest(record, config):
            text = translate('CT {vmid} lacks the ProxMenux mark in its Notes and its disks, mount points, network or image differ from its record, so it is not confirmed as this application and cannot be updated or modified.').format(vmid=row['vmid'])
        else:
            text = translate('CT {vmid} lacks the ProxMenux mark in its Notes. If it is still the application and only its Notes were edited, add this mark back to its Notes to update or modify it:').format(vmid=row['vmid']) + mark
        action = ui.choose(text, options, 'remove', title=translate('OCI management'))
        if action is None:
            return CANCELLED
        if action == 'forget':
            return _offer_forget(project, ui, row['vmid'])
    return _remove(project, ui, primary['vmid'] if primary else row['vmid'])


def _run_lifecycle(command, title):
    """The lifecycle programs print their own steps: they run on a clean screen
    and their result stays readable until the user returns to the menu."""
    from . import console
    console.show_logo()
    console.msg_title(title)
    from . import detached
    environment = dict(os.environ, OCI_SPINNER='1' if sys.stdout.isatty() else '0')
    returncode = detached.run(command, environment)
    carry_records(images.PROJECT_ROOT, shown=True)
    if sys.stdin.isatty():
        console.wait_for_enter(translate('Press Enter to return to the menu...'))
    return returncode == 0


def carry_records(project, mount_stopped=True, vmids=None, verify=False, shown=False, heading=None, message=None,
                  note=None):
    """Leave inside each container the copy of its record that a restore on
    another host needs. It is refreshed after every operation. Returns what
    was found for each container. Every installed application is looked at,
    which takes a while with many of them: `shown` says so on the screen."""
    from . import console
    sys.path.insert(0, str(project / 'remote'))
    if shown:
        if heading:
            console.show_logo()
            console.msg_title(heading)
        if note:
            console.msg_note(note)
        console.msg_info(message or translate('Updating the copy of the record...'))
    try:
        import oci_carried_record
        return oci_carried_record.sync(oci_carried_record.instances.ROOT, vmids, mount_stopped, verify)
    except (ImportError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return dict.fromkeys(vmids or (), 'failed')
    finally:
        if shown:
            console.stop_spinner()


def recover_automatically(project):
    """Register, without asking, the containers whose record the cluster
    keeps: the ones that migrated to this node. Nothing is started."""
    if not restored_applications(project):
        return
    from . import detached
    try:
        # The menu stops waiting after a while; the registration, out of
        # reach of this terminal, still runs to its end.
        detached.start([sys.executable, str(project / 'remote/oci_restore_recovery.py'), 'recover', '--automatic'],
                       dict(os.environ)).wait(timeout=600)
    except (OSError, subprocess.SubprocessError):
        pass


def restored_applications(project):
    """Restored containers of this node that have no record on this host."""
    sys.path.insert(0, str(project / 'remote'))
    try:
        import oci_restore_recovery
        return oci_restore_recovery.pending(oci_restore_recovery.instances.ROOT)
    except (ImportError, OSError, ValueError, RuntimeError):
        return []


def _restored_firewall_rules(project):
    """The host firewall rules the restored host monitors had, as they would
    be on this host."""
    try:
        result = subprocess.run([sys.executable, str(project / 'remote/oci_restore_recovery.py'), 'plan'],
                                capture_output=True, text=True, timeout=300, check=False)
        plans = json.loads(result.stdout) if result.returncode == 0 else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [rule for plan in plans if not plan.get('blockers') for rule in plan.get('firewall', [])]


def offer_recovery(project, ui):
    """A restored application cannot be managed until this host knows it
    again: offer to register it before the list is shown."""
    found = restored_applications(project)
    if not found:
        return
    refused = [row for row in found if row.get('refused')]
    if refused:
        # They cannot be registered as they are: explained, not offered.
        lines = '\n\n'.join(f"  CT {row['vmid']} ({row['hostname']}): {row['refused']}" for row in refused)
        ui.message(f"{translate('ProxMenux will not register these restored containers as they are:')}\n\n{lines}\n\n"
                   f"{translate('Nothing was changed.')}", translate('Restored OCI applications'))
        found = [row for row in found if not row.get('refused')]
        if not found:
            return
    lines = '\n'.join(f"  CT {row['vmid']}  {row['hostname']}" for row in found)
    text = (f"{translate('These containers were restored from a backup and this host has no record of their OCI application:')}"
            f"\n\n{lines}\n\n"
            f"{translate('Until they are registered again they cannot be updated or managed from here. The recovery checks first what prevents their registration; an application with such a problem is not registered. A Rclone mount that has to be enabled again does not prevent it, but then the applications are not started automatically.')}"
            f"\n\n{translate('Recover them now?')}")
    if not ui.confirm(text, default=False):
        return CANCELLED
    command = [sys.executable, str(project / 'remote/oci_restore_recovery.py'), 'recover']
    for rule in _restored_firewall_rules(project):
        if ui.confirm(translate('CT {vmid} is a host monitor and had a rule in the host firewall. Allow TCP port {port} from {subnet} through the firewall of this host? Existing firewall rules are not changed.').format(
                vmid=rule['vmid'], port=rule['port'], subnet=rule['source']), default=False):
            command.extend(['--host-firewall', str(rule['vmid'])])
    if ui.confirm(translate('Start the applications once they are registered? Answer No if the original containers are still running on another host: both would use the same addresses.'),
                  default=False):
        command.append('--start')
    _run_lifecycle(command, translate('Recover restored OCI applications'))


def direct_recovery(project):
    """The recovery of restored applications without the list of the menu: the
    entry ProxMenux Monitor uses for its Recover button."""
    from .ui import interactive_ui
    ui = interactive_ui()
    if os.geteuid() != 0 or not shutil.which('pct'):
        ui.message(translate('This interface runs on the Proxmox node as root. Open OCI manager Apps from the ProxMenux menu on the Proxmox host.'), translate('OCI management'))
        return EXIT_FAILED
    # As on every visit to the menu: what can be registered without asking
    # is, and what cannot be registered is known before anything is offered.
    recover_automatically(project)
    if not restored_applications(project):
        ui.message(translate('No restored OCI application is waiting to be recovered.'), translate('Restored OCI applications'))
        return EXIT_DONE
    completed = offer_recovery(project, ui)
    if completed is CANCELLED:
        return EXIT_CANCELLED
    return EXIT_DONE if not restored_applications(project) else EXIT_FAILED


def interactive_management(project, ui):
    try:
        _interactive_management(project, ui)
    except BlockingIOError:
        ui.message(translate('Another OCI operation is using the instance registry. Wait for it to finish and open this menu again; no container is modified.'),
                   translate('OCI management'))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError):
        ui.message(translate('OCI management could not be completed. Check the backend status; no additional cleanup has been authorized.'), translate('OCI management'))


def _records_unread(project):
    """Whether an installed application has no cached configuration yet; only
    then does the first sync read every container and take a while."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_carried_record as carried
    return any(not (carried.instances.location(carried.instances.ROOT, row['vmid']).parent
                    / carried.CONFIG_CACHE).exists()
               for row in saved_inventory(project)
               if row.get('status') == 'installed' and not row.get('pending'))


def _clean_orphans(project, ui):
    """Report a blocked sweep after releasing the registry lock."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    import oci_remove
    warnings = []
    try:
        with instances.locked(instances.ROOT):
            oci_remove.sweep_orphans(instances.ROOT, warnings=warnings)
    except (BlockingIOError, OSError, ValueError):
        pass
    if warnings:
        ui.message('\n'.join(warnings), translate('OCI management'))


def _move_legacy_seccomp(project):
    """Containers installed before the shared seccomp folder take it, before
    any operation reads them; one in use is moved on a later visit."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    import oci_runtime_settings
    if not instances.ROOT.is_dir():
        return
    try:
        oci_runtime_settings.migrate_legacy_seccomp(instances.ROOT)
    except Exception:
        # Never in the way of the operation asked for.
        pass


def finish_registrations(project, wait=0):
    """Register the stacks whose installation was interrupted while their
    records were being saved. Their containers are not touched. Returns the
    VMIDs registered."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    if not instances.ROOT.is_dir() or not any(instances.ROOT.glob('*/stack-assembly.json')):
        return []
    with instances.locked(instances.ROOT, timeout=wait):
        return instances.resume_assemblies(instances.ROOT)


def _finish_registration(project, ui, vmid):
    """The registration ProxMenux Monitor asks for. True when it is done;
    None when no registration of this container was interrupted."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    if instances.interrupted_assembly(instances.ROOT, vmid) is None:
        return None
    try:
        with instances.locked(instances.ROOT, timeout=instances.OPERATION_WAIT):
            # It can have been finished while this waited for the registry.
            primary = instances.interrupted_assembly(instances.ROOT, vmid)
            if primary is not None:
                instances.resume_assembly(instances.ROOT, primary)
    except BlockingIOError:
        raise
    except (OSError, ValueError, KeyError, TypeError, StopIteration, RuntimeError, subprocess.SubprocessError) as error:
        ui.message(f"{translate('The registration of this application could not be finished; its containers were not modified.')}"
                   f"\n\n{error}", translate('OCI management'))
        return False
    carry_records(project, mount_stopped=False)
    ui.message(translate('Stack records saved; no container was reinstalled.'), translate('OCI management'))
    return True


def _interactive_management(project, ui):
    if os.geteuid() != 0 or not shutil.which('pct'):
        ui.message(translate('This interface runs on the Proxmox node as root. Open OCI manager Apps from the ProxMenux menu on the Proxmox host.'), translate('OCI management'))
        return
    _clean_orphans(project, ui)
    recover_automatically(project)
    try:
        finish_registrations(project)
    except (OSError, ValueError):
        pass
    _move_legacy_seccomp(project)
    offer_recovery(project, ui)
    carry_records(project, mount_stopped=False, shown=_records_unread(project),
                  heading=translate('Manage installed OCI applications'))
    # After each operation the list is shown again. Every operation leaves
    # the copies of the records up to date, so they are not all refreshed again.
    first = True
    while True:
        rows = saved_inventory(project)
        if not rows:
            if first:
                ui.message(translate('No registered OCI containers are available for selection on this host.'), translate('OCI management'))
            return
        first = False
        # Same layout as the catalog lists; only an unusual state is shown.
        tag_width = max(len(str(r['vmid'])) for r in rows)
        header = f" {'CT':<{tag_width + 2}}{translate('Application')[:32]:<32} {translate('Image')}"
        options = []
        for r in rows:
            line = f"{(r['title'] or r['hostname'])[:32]:<32} "
            if r['status'] == 'installed':
                line += r['image'][:30]
            else:
                line += f"\\Z1{translate(STATUS_LABELS.get(r['status'], r['status']))}\\Zn"
            options.append((str(r['vmid']), f"{line:<72}"))
        selection = ui.choose(header, options, size=menu_size(), colors=True,
                              title=translate('Manage installed OCI applications'))
        if selection is None:
            return
        row = next(r for r in rows if str(r['vmid']) == selection)
        manage_instance(project, ui, row)


def set_watchdog(project, vmids, enabled):
    """Turn the watchdog of the applications these containers belong to on or
    off. False when the registry is busy or a record cannot be read."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    import oci_watchdog
    done = set()
    for vmid in vmids:
        if vmid in done:
            continue
        try:
            done.update(oci_watchdog.set_watchdog(instances.ROOT, vmid, enabled))
        except (OSError, ValueError, KeyError):
            return False
    # The copy a restore on another host reads carries the watchdog as well.
    carry_records(project, mount_stopped=False, vmids=sorted(done))
    return True


def _work_backup_ready(project, ui, vmid, update=False):
    """Before an operation that backs the application up: when the backup
    does not fit on the system disk of the host, the user chooses the storage
    where it is made. False when there is nowhere to make it. An update
    counts what it carries from the rootfs next to the backup."""
    if getattr(ui, 'unattended', False):
        # The engine uses the storage chosen earlier, or says why it stops.
        return True
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    import oci_work_backup
    try:
        state = oci_work_backup.status(instances.ROOT, vmid, only_needed=True, update=update)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
        # What cannot be measured here is told by the engine when it stops.
        return True
    if state['fits'] or state['saved_fits']:
        return True
    lacking = (f"{translate('The backup made before changing the application does not fit on the system disk of the host.')} "
               f"{translate('Needed:')} {oci_work_backup.gib(state['needed'])}. {translate('Free:')} {oci_work_backup.gib(state['free'])}.")
    candidates = sorted(state['candidates'], key=lambda item: item['free'], reverse=True)
    if not candidates:
        ui.message(f"{lacking}\n\n{translate('No other storage of this host that accepts backups has that much free space. Free space and try again; the application was not modified.')}",
                   translate('OCI management'))
        return False
    ui.message(f"{lacking}\n\n{translate('It can be made on another storage of this host. This backup is temporary: it is deleted when the operation ends. The choice is remembered for the next operations of this application.')}",
               translate('OCI management'))
    options = [(item['storage'], f"{item['storage']} - {oci_work_backup.gib(item['free'])} {translate('free')}") for item in candidates]
    selected = ui.choose(translate('Storage for the backup of this operation'), options, options[0][0])
    if selected is None:
        return False
    try:
        oci_work_backup.choose(instances.ROOT, vmid, selected)
    except (OSError, ValueError, KeyError):
        ui.message(translate('Another OCI operation is using the instance registry. Wait for it to finish and open this menu again; no container is modified.'),
                   translate('OCI management'))
        return False
    return True


def _apply_recommended(project, ui, vmid, record, runner=None):
    """Before an interactive update, offer once the settings the current
    catalog recipe recommends. False only when applying them failed."""
    if getattr(ui, 'unattended', False):
        return True
    try:
        from . import host
        from .recommended import latest_template, recommendation
        latest = latest_template(project, record)
        deployment = record.get('deployment', {})
        gpu = host.gpu_memory(deployment.get('hardware_profile'), deployment.get('devices', []))
        offer = recommendation(record, latest, host.memory_total_mb(), host.cpu_count(), gpu) if latest else None
    except Exception:
        return True  # an offer never stands in the way of the update
    if not offer:
        return True
    text = (translate('The catalog now recommends these settings for this application:') + '\n\n'
            + '\n'.join(f'  {line}' for line in offer['details']) + '\n\n'
            + translate('They are applied without recreating the container. Settings you changed yourself are kept.'))
    if not ui.review(text, translate('Recommended settings'), question=translate('Apply them before updating?'),
                     default=True):
        return True
    proposal = {'operation': 'recreate', 'candidate': offer['candidate']}
    if record.get('observed', {}).get('config_sha256'):
        proposal['base_config_sha256'] = record['observed']['config_sha256']
    command = [sys.executable, str(project / 'remote/oci_update_current.py'), str(vmid), '--acknowledge-external-data']
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json') as file:
        json.dump(proposal, file)
        file.flush()
        return (runner or _run_lifecycle)(command + ['--proposal', file.name], translate('Modify OCI'))


def _replaces_container(project, vmid, proposal=None, config=None):
    """Whether the update, or the Modify with this proposal, replaces the
    container. When it cannot be told, it is said to replace it."""
    if proposal is None:
        return True
    sys.path.insert(0, str(project / 'remote'))
    try:
        import oci_update_current
        return oci_update_current.replaces_container(vmid, proposal, config)
    except ImportError:
        return True


def _snapshot_date(snapshot):
    import time
    if not snapshot.get('time'):
        return translate('date unknown')
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(snapshot['time']))


def _snapshots_consent(project, ui, vmids, title, replaced=True):
    """Replacing a container deletes its snapshots in Proxmox. Before anything
    is stopped the user sees those that would be lost, with their dates, and
    agrees to lose them or nothing is done. Without `replaced`, an update
    replaces only the containers with a newer image, but its rollback
    restores every container from its backup: they may be lost. Returns the
    arguments that carry the consent, [] when there are none, or None when
    the user declines. A scheduled run never agrees: its update stops before
    changing anything and says why."""
    if getattr(ui, 'unattended', False):
        return []
    sys.path.insert(0, str(project / 'remote'))
    try:
        import oci_instance_transaction as transaction
    except ImportError:
        # The engine refuses to replace a container with snapshots of the user.
        return []
    found = {}
    for vmid in vmids:
        snapshots = transaction.user_snapshots(vmid)
        if snapshots:
            found[int(vmid)] = snapshots
    if not found:
        return []
    lines = [f"  CT {vmid} · {snapshot['name']} · {_snapshot_date(snapshot)}"
             for vmid, snapshots in found.items() for snapshot in snapshots]
    text = ((translate('Replacing the container deletes its snapshots in Proxmox. These snapshots will be lost:') if replaced
             else translate('Replacing a container deletes its snapshots in Proxmox. An update replaces only the containers '
                            'with a newer image, and if it fails, the containers of the application are restored from '
                            'their backup, which also deletes their snapshots. These snapshots may be lost:'))
            + '\n\n' + '\n'.join(lines) + '\n\n'
            + translate('The backup the operation makes before changing anything keeps the state before it, '
                        'and the previous installation is restored from it if the operation fails.'))
    if not ui.review(text, title, question=translate('Remove these snapshots and continue?'), default=False):
        return None
    return ['--acknowledge-snapshots', ','.join(f"{vmid}:{snapshot['name']}"
                                               for vmid, snapshots in found.items() for snapshot in snapshots)]


def _host_sources_consent(project, ui, vmids, action):
    """An application is not updated over a shared directory that is not the
    one recorded, as when its share moves from CIFS to NFS. Whoever made the
    change sees it and accepts it here. Without an answer the engine decides:
    a scheduled run stops before changing anything, and Modify goes on, since
    it is also how to leave that directory. Returns True to go on."""
    if getattr(ui, 'unattended', False):
        return True
    sys.path.insert(0, str(project / 'remote'))
    import oci_host_mounts as host_mounts
    import oci_instance_reconcile as reconcile
    import oci_instances as instances
    title, found, lines, warnings = translate('Review external OCI changes'), {}, [], []
    for vmid in map(int, vmids):
        try:
            changed = reconcile.changed_host_sources(instances.ROOT, vmid)
            if not changed:
                continue
            warnings += reconcile.host_source_warnings(instances.ROOT, vmid, changed)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
            continue  # the engine refuses it and says why
        found[vmid] = changed
        lines += [f'  CT {vmid} · {host_mounts.describe_change(source, *values)}' for source, values in changed.items()]
    if not found:
        return True
    text = '\n\n'.join([translate('These host directories are not the ones the application had when it was last saved:'),
                        '\n'.join(lines), *dict.fromkeys(warnings),
                        translate('Accept them only if you made this change and your files are there. '
                                  'No file is copied or modified.')])
    if not ui.review(text, title, question=translate('Use these directories from now on?'), default=False):
        return True if action == 'modify' else CANCELLED
    try:
        for vmid, changed in found.items():
            reconcile.accept_host_sources(instances.ROOT, vmid, changed)
    except BlockingIOError:
        raise
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        ui.message(str(error), title)
        return False
    return True


def _toggle_watchdog(project, ui, vmid, enabled):
    """Ask and change the watchdog of an application from its menu."""
    question = (translate('This application is under watchdog: it is restarted automatically when it crashes. Turn the watchdog off?')
                if enabled else
                translate('Put this application under watchdog? It is restarted automatically when it crashes. A stop or a shutdown you ask for is never undone.'))
    if not ui.confirm(question, not enabled):
        return False
    if not set_watchdog(project, [vmid], not enabled):
        ui.message(translate('Another OCI operation is using the instance registry. Wait for it to finish and open this menu again; no container is modified.'),
                   translate('OCI management'))
        return False
    ui.message(translate('Watchdog disabled.') if enabled else translate('Watchdog enabled: the application is restarted when it crashes.'),
               translate('OCI management'))
    return True


def _blocked_update(ui):
    if getattr(ui, 'unattended', False):
        ui.updates_blocked = True
    ui.message(translate('Image updates are blocked for this application.'), translate('OCI management'))
    return False


def _protection_option(blocked):
    return ('protection', translate('Unblock image updates') if blocked else translate('Block image updates'))


def _toggle_protection(ui, record, blocked):
    import oci_instances as instances
    import oci_update_protection
    question = (translate('Allow image updates again? Scheduled updates will resume.')
                if blocked else translate('Block manual and scheduled image updates for the entire application? You will still receive update notifications.'))
    if not ui.confirm(question, default=False):
        return False
    try:
        oci_update_protection.set_blocked(instances.ROOT, record['vmid'], not blocked,
                                          record['installation_id'], blocked)
    except BlockingIOError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        ui.message(str(error), translate('OCI management'))
        return False
    ui.message(translate('Image updates are allowed again.') if blocked else
               translate('Image updates are blocked for this application.'), translate('OCI management'))
    return True


def _manage_incomplete(project, ui, row, action=None, runner=None):
    """An installation that did not complete keeps its container, which still
    carries its mark: it can be removed, with the checks of any removal, and
    one kept when its start check ran out of time can be checked again. Only
    a person does either. A stack child cannot complete on its own, but the
    interrupted registration of its stack can be finished."""
    if runner is None and not getattr(ui, 'unattended', False) and action in (None, 'remove', 'check'):
        sys.path.insert(0, str(project / 'remote'))
        import oci_instances as instances
        token = row.get('incomplete')
        if token and action != 'remove':
            finished = _finish_registration(project, ui, row['vmid'])
            if finished is not None:
                return finished
        resumable = not token and instances.resume_state(instances.ROOT, row['vmid']) is not None
        if action is None:
            options = [('check', translate('Check again: whether the application answers now, and finish the installation'))] \
                if resumable else []
            options.append(('remove', translate('Remove only this container') if token else
                            translate('Remove: delete the application and its containers')))
            action = ui.choose(translate('The installation of this application did not complete; its container was kept.'),
                               options, options[0][0])
        if action == 'check':
            if not resumable:
                ui.message(translate('This installation can no longer be checked again; its container was not modified.'),
                           translate('OCI management'))
                return False
            return _check_again(project, ui, row['vmid'])
        if action == 'remove':
            if token:
                return _remove(project, ui, row['vmid'], incomplete=token)
            return _remove(project, ui, row['vmid'])
        return False
    _unmatched(ui)
    ui.message(translate('The instance identity or status must be reviewed before updating.'), translate('OCI management'))
    return False


def _check_again(project, ui, vmid):
    """Ask a kept installation whether its application answers now and, when
    it does, finish it as its installation would have: the same steps of the
    installer from its start check on. When it still does not answer, the
    container is kept and both choices stay."""
    import oci_instances as instances
    if not ui.review(translate('The installation stopped because the application did not answer in time, and its container was kept. '
                               'ProxMenux checks again whether it answers and, when it does, finishes the installation: '
                               'Notes, addresses, record and the copies of the record. The container is never removed by this check.'),
                     translate('Check again'), question=translate('Check now?'), default=True):
        return CANCELLED
    from . import console
    from .installer import InstallError, _stream_process
    console.show_logo()
    console.msg_title(translate('Check again'))
    directory = instances.resume_state(instances.ROOT, vmid)
    if directory is None:
        console.msg_warn(translate('This installation can no longer be checked again; its container was not modified.'))
        if sys.stdin.isatty():
            console.wait_for_enter(translate('Press Enter to return to the menu...'))
        return False
    state = json.loads((directory / 'state.json').read_text())
    previous = os.environ.get('PROXMENUX_OCI_RESUME')
    os.environ['PROXMENUX_OCI_RESUME'] = str(directory / 'state.json')
    try:
        result = _stream_process(['bash', str(project / 'remote/install_oci.sh'),
                                  str(directory / 'template.json'), str(directory / 'deployment.json'), '0'])
    except InstallError:
        result = None
    finally:
        if previous is None:
            os.environ.pop('PROXMENUX_OCI_RESUME', None)
        else:
            os.environ['PROXMENUX_OCI_RESUME'] = previous
    if not result:
        console.msg_warn(translate('The installation could not be finished; its container was kept. Check it again later, or remove it.'))
        if sys.stdin.isatty():
            console.wait_for_enter(translate('Press Enter to return to the menu...'))
        return False
    # What a completed installation does next: the copies of its record,
    # the images no container uses and the watchdog it was asked for.
    carry_records(project, shown=True)
    subprocess.run([sys.executable, str(project / 'remote/oci_image_cache.py')], capture_output=True, check=False)
    _, removed = images.offer_removal(ui, [int(vmid)])
    from .cli import _print_installation_summary
    _print_installation_summary(result, removed)
    if state.get('watchdog'):
        if set_watchdog(project, [int(vmid)], True):
            console.msg_ok(translate('Watchdog enabled: the application is restarted when it crashes.'))
        else:
            console.msg_warn(translate('The watchdog could not be enabled. Turn it on from Manage installed OCI applications.'))
    if sys.stdin.isatty():
        console.wait_for_enter(translate('Press Enter to return to the menu...'))
    return True


def _select_update_tag(ui, record, config):
    """Review a specific platform manifest without changing the saved image."""
    import oci_installation_state as state

    source = state.manual_tag_source(record)
    if not source:
        ui.message(translate('The application changed. Open it again and retry.'), translate('Manage OCI'))
        return False
    title = translate('Change image tag')
    try:
        tag = ui.ask(f"{title}\n\n{source}", state.image_tag(source))
    except UserCancelled:
        return CANCELLED
    if tag == state.image_tag(source):
        return CANCELLED
    try:
        target = state.manual_tag_reference(record, tag)
        architecture = state.parse_config(config)['arch']
        ui.info(translate('Checking the image in the registry...'))
        candidate = state.resolve_candidate(target, architecture)
        installed = record['observed']['image']
        state.validate_database_transition(installed, candidate)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError, KeyError) as error:
        ui.message(str(error), title)
        return False
    if state.same_image(candidate, installed):
        ui.message(translate('This tag points to the installed image. The saved tag has not changed.'), title)
        return CANCELLED
    digest = candidate['manifest_digest']
    summary = '\n'.join([
        f"CT {record['vmid']}   {translate('Architecture:')} {architecture}",
        source, '→ ' + target, digest, '',
        translate('Check that this version supports your data. ProxMenux will back up the container before replacing it. Future updates will follow the new tag.'),
        translate('Host directories are not included in the backup and are not reverted by a recovery.'),
    ])
    if not ui.review(summary, title, question=translate('Update now?'), default=False):
        return CANCELLED
    return ['--pinned-digest', digest, '--tag-selection', state.tag_selection_base(record, config), tag]


def manage_instance(project, ui, row, action=None, lifecycle_args=(), heading=None, runner=None):
    """What the menu does with one instance once it is selected. `action`
    skips the choice of operation, as ProxMenux Monitor does; the extra
    `lifecycle_args` are passed to the program that performs it. A `heading`
    shows the check of the container on screen, as one of several updates."""
    shown = {'shown': True, 'heading': heading, 'message': translate('Checking the container...')} if heading else {}
    if not getattr(ui, 'unattended', False) and not (LXC_CGROUPS / str(row['vmid'])).is_dir():
        # Its disks are mounted to be read.
        shown = {'shown': True, 'heading': heading or translate('OCI management'),
                 'message': translate('Checking the container...'),
                 'note': translate('After an unclean shutdown, each of its disks can take about a minute.')}
    # A container that came back from another node or from an older backup
    # carries the record that describes it; the one of this host is not used.
    checked = carry_records(project, vmids=[row['vmid']], verify=True, **shown).get(row['vmid'])
    if checked == 'stale':
        _unmatched(ui)
        ui.message(translate('This container was restored or came back from another host after its record on this host was written. Open this menu again to recover it; the container was not modified.'),
                   translate('OCI management'))
        return False
    # Without the check, a container that came back would be overwritten.
    if checked == 'unchecked':
        raise BlockingIOError(translate('Another OCI operation is using the instance registry. Wait for it to finish and open this menu again; no container is modified.'))
    if checked not in ('carried', 'current', 'skipped'):
        ui.message(translate('The container could not be checked against its record. Try again later; the container was not modified.'),
                   translate('OCI management'))
        return False
    row = check_selected(project, row)
    if row['reason'] != 'matched':
        if (action in (None, 'remove') and runner is None and not getattr(ui, 'unattended', False)
                and not (row.get('pending') or row.get('stack_pending') or row.get('incomplete'))):
            if row['reason'] == 'unmarked':
                return _manage_unmarked(project, ui, row, action)
            # A container of a stack is never forgotten alone: the other
            # records of the stack still name it.
            if not row.get('stack'):
                return _offer_forget(project, ui, row['vmid'])
        _unmatched(ui)
        ui.message(translate('The selected CT does not match its OCI record. Its configuration will not be modified or deleted.'), translate('OCI management'))
        return False
    import oci_work_backup
    import oci_instances as instances
    if action == 'tag' and (runner is not None or lifecycle_args or getattr(ui, 'unattended', False)
                            or row['stack'] or row['pending'] or row.get('incomplete') or row['status'] != 'installed'):
        return False
    retained = oci_work_backup.unreleased(instances.ROOT, row['vmid'])
    if retained:
        ui.message(translate('The final cleanup did not complete:') + '\n' + '\n'.join(retained), translate('OCI management'))
    if runner is not None and (row.get('pending') or row.get('stack_pending')):
        ui.message(translate('Finish or recover pending OCI operations before preparing a batch.'), translate('OCI management'))
        return False
    if row.get('incomplete'):
        return _manage_incomplete(project, ui, row, action, runner)
    # Checking again is for an installation kept when its start check ran out of time.
    if action == 'check' and (row['stack'] or row['pending'] or row['status'] not in ('failed', 'installing')):
        ui.message(translate('Only an installation that did not complete can be checked again.'), translate('OCI management'))
        return False
    if row['stack']:
        if runner is not None:
            return _manage_stack(project, ui, row, action, lifecycle_args, runner=runner)
        return _manage_stack(project, ui, row, action, lifecycle_args)
    # Rebuilding as it is, and moving its database to another version, exist
    # only for a multi-container application.
    if action in ('recreate', 'upgrade-database'):
        return False
    if not row['pending']:
        if row['status'] in ('failed', 'installing') and row['reason'] == 'matched':
            return _manage_incomplete(project, ui, row, action, runner)
        if row['status'] != 'installed' or row['reason'] != 'matched':
            _unmatched(ui)
            ui.message(translate('The instance identity or status must be reviewed before updating.'), translate('OCI management'))
            return False
        sys.path.insert(0, str(project / 'remote'))
        import oci_instances as instances
        record = instances.read(instances.ROOT, row['vmid'])
        watched = record.get('deployment', {}).get('watchdog') is True
        blocked = instances.updates_blocked(record)
        watchdog_label = (translate('Watchdog (on): restart the application when it crashes') if watched
                          else translate('Watchdog (off): restart the application when it crashes'))
        if action is None:
            options = [] if blocked else [('update', translate('Update the image with the saved configuration'))]
            import oci_installation_state as state
            if not blocked and state.manual_tag_source(record):
                options.append(('tag', translate('Change image tag')))
            options.extend([('modify', translate('Modify: edit resources, network, paths and GPU')),
                            _protection_option(blocked), ('watchdog', watchdog_label),
                            ('remove', translate('Remove: delete the application and its containers'))])
            action = ui.choose(translate('Manage OCI'), options, options[0][0])
        if action is None:
            return False
        if action == 'protection':
            return _toggle_protection(ui, record, blocked)
        if action == 'watchdog':
            return _toggle_watchdog(project, ui, row['vmid'], watched)
        if action == 'remove':
            return _remove(project, ui, row['vmid'])
        record = instances.read(instances.ROOT, row['vmid'])
        if action in ('update', 'tag') and instances.updates_blocked(record):
            return _blocked_update(ui)
        import oci_instance_reconcile as reconcile
        try:
            current_config = _selected_configuration(row['vmid'])
            adoption = reconcile.propose(record, current_config)
        except (OSError, ValueError, RuntimeError) as error:
            ui.message(str(error), translate('OCI management'))
            return False
        if adoption:
            summary = '\n'.join(adoption['details'])
            if adoption['review'] and not ui.review(
                    f"{translate('These changes were made in Proxmox outside ProxMenux:')}\n\n{summary}\n\n"
                    + translate('They will be saved in oci-compose before continuing.'),
                    translate('Review external OCI changes'),
                    question=translate('Include these changes in oci-compose?'), default=True):
                return False
            try:
                record = reconcile.commit(instances.ROOT, row['vmid'], adoption)
            except (OSError, ValueError, RuntimeError) as error:
                ui.message(str(error), translate('Review external OCI changes'))
                return False
            # Accepted without a person: the log of the run says what was kept.
            if getattr(ui, 'unattended', False):
                ui.message('\n'.join([translate('Changes made in Proxmox kept in the application record'),
                                      *adoption['details']]))
            # Adopting a path also rewrites the line that mounts it.
            current_config = _selected_configuration(row['vmid'])
        agreed = _host_sources_consent(project, ui, [row['vmid']], action)
        if agreed is not True:
            return agreed
        record = instances.read(instances.ROOT, row['vmid'])
        proposal = None
        if action == 'modify':
            from .recreation import edit_recreation
            proposal = edit_recreation(record, ui, cancelled_result=CANCELLED, config=current_config)
            if proposal is CANCELLED:
                return CANCELLED
            from .recreation import APPLIED
            if proposal is APPLIED:
                # Only the second network device changed, and it is applied.
                return True
            if proposal is None:
                return False
        elif action == 'tag':
            lifecycle_args = _select_update_tag(ui, record, current_config)
            if not lifecycle_args:
                return lifecycle_args
        else:
            recommended = (_apply_recommended(project, ui, row['vmid'], record, runner=runner)
                           if runner is not None else _apply_recommended(project, ui, row['vmid'], record))
            if not recommended:
                return False
        update_title = translate('Update OCI')
        application = (row.get('title') or row.get('hostname') or '').strip()
        if application:
            update_title = f"{update_title} - {application}"
        if action != 'tag' and proposal is None and not ui.review(translate('If a newer application image is available, the container is stopped and backed up, and the backup integrity is verified. The container is then updated using the new image.\n\nIf the update fails after the container was changed, ProxMenux attempts to restore the previous installation from the backup. If the operation remains incomplete, select the application in OCI management and choose "Recover the previous installation".\n\nHost directories mounted in the container are not restored by the container backup.'),
                           update_title, question=translate('Update now?'), default=True):
            return CANCELLED
        title = translate('Modify OCI') if proposal else update_title
        # A change Proxmox applies in place keeps the container and its snapshots.
        consent = (_snapshots_consent(project, ui, [row['vmid']], title, replaced=proposal is not None)
                   if _replaces_container(project, row['vmid'], proposal, current_config) else [])
        if consent is None:
            return CANCELLED
        # Opening/cancelling a confirmation needs no disk or storage probes.
        # Both accepted operations retain this check before the backend starts.
        if not _work_backup_ready(project, ui, row['vmid'], proposal is None):
            return False
        command = [sys.executable, str(project / 'remote/oci_update_current.py'), str(row['vmid']),
                   *lifecycle_args, *consent]
        # Host directories are configured by the user, who knows they are
        # outside the container and its backup.
        if '--acknowledge-external-data' not in command:
            command.append('--acknowledge-external-data')
        # The downloaded image is only worth mentioning when a new container
        # was created from it, not after a change applied to the running one.
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / 'recreated'
            os.environ['OCI_RECREATED_MARKER'] = str(marker)
            try:
                if proposal is None:
                    completed = (runner or _run_lifecycle)(command, title)
                else:
                    # Saved environment/secrets must never be passed on the command line.
                    with tempfile.NamedTemporaryFile(mode='w', suffix='.json') as file:
                        json.dump(proposal, file)
                        file.flush()
                        completed = (runner or _run_lifecycle)(command + ['--proposal', file.name], title)
            finally:
                os.environ.pop('OCI_RECREATED_MARKER', None)
            recreated = marker.exists()
        if completed and recreated and runner is None and not getattr(ui, 'unattended', False):
            images.offer_removal(ui, [row['vmid']])
        return completed
    action = ui.choose(translate('Interrupted operation'), [('status', translate('View status')),
                                                        ('recover', translate('Recover the previous installation'))], 'status')
    if action is None:
        return CANCELLED
    if action == 'recover' and not ui.review(
            translate('If the container had already been changed, its previous native backup is restored. Shared host directories are not reverted. The disks of the failed attempt are removed when the cleanup succeeds.'),
            translate('Recover OCI'), question=translate('Recover now?'), default=True):
        return CANCELLED
    return _run_lifecycle([sys.executable, str(project / 'remote/oci_instance_transaction.py'),
                           action, str(row['vmid'])],
                          translate('Recover OCI') if action == 'recover' else translate('OCI management'))


def _removal_summary(project, vmid, answers=None, targeted=None, incomplete=None):
    """What the removal deletes and what it keeps, read from the containers
    themselves. A container of a multi-container application is never removed
    on its own, unless the main container of its application is gone.
    `answers` says, for a container whose Notes lost the mark and whose
    configuration changed, whether it is still part of the application.
    The containers targeted for removal are added to `targeted`."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    import oci_remove

    def reader(member):
        try:
            return _selected_configuration(member)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return None
    primary_id, primary, plan = oci_remove.removal_plan(instances.ROOT, vmid, reader, answers, incomplete)
    members = [member for member, *_ in plan]
    # In a stack the main container's own template is that of its service.
    titles = [((primary.get(key) or {}).get('template') or {}).get('catalog_ui', {}).get('title')
              for key in ('stack', 'native_stack_intent')]
    titles.append((primary.get('template') or {}).get('catalog_ui', {}).get('title'))
    application = next((source_text(title) for title in titles if source_text(title)), f'CT {primary_id}')
    lines, volumes, unused, kept, others, chosen = [], [], [], [], [], []
    for member, record, config, state in plan:
        if state in ('other', 'kept'):
            (others if state == 'other' else chosen).append(f'  CT {member}')
            continue
        record = record or {}
        cfg = oci_remove.current_settings(config) if config else {}
        name = (cfg.get('hostname') or (record.get('stack_member') or {}).get('name')
                or record.get('deployment', {}).get('hostname') or '')
        lines.append(f'  CT {member}  {name}')
        size = re.search(r'size=(\S+)', cfg.get('rootfs', ''))
        volumes.append(f"  CT {member}: rootfs {size.group(1) if size else '-'}")
        for key, value in cfg.items():
            if re.fullmatch(r'unused[0-9]+', key):
                unused.append(f'  CT {member}: {value}')
                continue
            if not re.fullmatch(r'mp[0-9]+', key):
                continue
            source, *rest = value.split(',')
            options = dict(item.split('=', 1) for item in rest if '=' in item)
            target = options.get('mp', '')
            if source.startswith('/'):
                kept.append(source)
            else:
                volumes.append(f"  CT {member}: {target} ({options.get('size', '-')})")
    for path in oci_remove.host_directories_of([record for _, record, _, _ in plan if record]):
        if path not in kept:
            kept.append(path)
    network = oci_remove.private_network(primary, plan[0][2] if incomplete else None)
    bridge = network[0] if network else None
    removed = {member for member, _, _, state in plan if state not in ('other', 'kept')}
    if targeted is not None:
        targeted[:] = sorted(removed)
    partial = len(removed) < len(members)
    text = []
    if incomplete:
        text += [translate('This installation did not finish. Only the selected container will be removed. Review the other containers separately.'), '']
    elif oci_remove.leftover_member(primary) and not partial:
        text += [translate('The main container of the application this container belonged to no longer exists: '
                           'only this container is targeted for removal.'), '']
    elif len(members) > 1 and partial:
        text += [translate('{application} runs in {count} containers; {removed} of them are targeted for removal '
                           'and the others stay as they are.').format(
            application=application, count=len(members), removed=len(removed)), '']
    elif len(members) > 1 and vmid == primary_id:
        sentence = translate('{application} runs in {count} containers.').format(
            application=application, count=len(members))
        text += [f"{sentence} {translate('All of them are targeted for removal.')}", '']
    elif len(members) > 1:
        alone = translate('It cannot be removed on its own, because the application would stop '
                          'working: continuing targets the whole application for removal.')
        sentence = translate('CT {vmid} is one of the {count} containers of {application}.').format(
            vmid=vmid, count=len(members), application=application)
        text += [f"{sentence} {alone}", '']
    if lines:
        text += [translate('Containers targeted for removal:'), *lines, '',
                 translate('Container data targeted for deletion:'), *volumes]
    else:
        text += [translate('No container is deleted.')]
    if unused:
        text += ['', translate('Unused disks targeted for deletion (backups do not include them):'), *unused]
    if others:
        text += ['', translate('The VMID belongs to another container now and is not touched:'), *others]
    if chosen:
        text += ['', translate('Kept as you chose, with their configuration unchanged; they are no longer part of the application:'), *chosen]
    if bridge and not oci_remove.bridge_in_use(bridge, removed):
        text += ['', f"{translate('Private network targeted for release if no other guest uses it:')} {bridge}"]
    elif bridge:
        text += ['', f"{translate('Private network kept, because other guests still use it:')} {bridge}"]
    if (primary.get('deployment') or {}).get('host_firewall'):
        text += ['', translate('A matching managed host firewall rule may also be removed.')]
    if kept:
        text += ['', translate('Host paths found in container configs or saved records (not targeted for removal):'),
                 *[f'  {path}' for path in kept]]
    else:
        text += ['', translate('No host directories found in the available container configs or saved records.')]
    return '\n'.join(text)


def _ask_unconfirmed(ui, members, answers, alone=False):
    """Whether each container whose Notes lost the mark and whose configuration
    changed is still part of the application, as the user answers. False when
    the user cancels. Not destroying it is the default. When it is the only
    container of the application, keeping it leaves only the record to forget."""
    for member, role in members:
        text = (f"{translate('CT {vmid} lacks the ProxMenux mark in its Notes and its configuration changed since it was recorded.').format(vmid=member)}"
                f"\n\n{translate('Is it still the {role} of this application?').format(role=role)}")
        keep = (translate('No: leave it as it is and forget the OCI record of the application') if alone
                else translate('No: leave it as it is and remove the rest of the application without it'))
        choice = ui.choose(text, [
            ('yes', translate('Yes: remove it with the application')),
            ('no', keep)], 'no', title=translate('Remove OCI'))
        if choice not in ('yes', 'no'):
            return False
        answers[member] = choice == 'yes'
    return True


def _unmatched(ui):
    """A scheduled run reports that the container no longer matches its record."""
    if getattr(ui, 'unattended', False):
        ui.unmatched = True


def _remove(project, ui, vmid, incomplete=None):
    answers, targeted = {}, []
    while True:
        try:
            summary = _removal_summary(project, vmid, answers, targeted, incomplete)
            break
        except (OSError, ValueError, KeyError) as error:
            unconfirmed = getattr(error, 'members', None)
            if not unconfirmed:
                ui.message(f"{translate('The removal could not be prepared:')} {error}", translate('Remove OCI'))
                return False
            # oci_remove.Unconfirmed: only a person can say whether such a
            # container is still the application's; nobody answering destroys nothing.
            if getattr(ui, 'unattended', False):
                ui.message(str(error), translate('Remove OCI'))
                return False
            import oci_remove
            _, primary, members = oci_remove.members_of(oci_remove.instances.ROOT, vmid)
            alone = members == [vmid] and not (primary.get('stack') or primary.get('stack_member')
                                                or primary.get('native_stack_intent'))
            if not _ask_unconfirmed(ui, unconfirmed, answers, alone):
                return False
            if alone and answers.get(vmid) is False:
                return _offer_forget(project, ui, vmid)
    if not targeted:
        question = translate('Release the application? No container is deleted: its saved records and '
                             'what it added to the host, such as its private network and host firewall rule, are released.')
    elif incomplete:
        question = translate('Remove the container? Its disks are deleted, and only a backup can bring them back.')
    else:
        question = translate('Remove the application? Its container disks are deleted, '
                             'and only a backup can bring them back.')
    if not ui.review(summary, translate('Remove OCI'), question=question, default=False):
        return False
    choices = [argument for member, answer in sorted(answers.items())
               for argument in ('--confirmed' if answer else '--kept', str(member))]
    if incomplete:
        choices.extend(['--incomplete', incomplete])
    return _run_lifecycle([sys.executable, str(project / 'remote/oci_remove.py'), str(vmid), *choices],
                          translate('Remove OCI'))


def _keep_backup_choice(ui, title):
    """Where the backup of the whole application is kept once the operation
    ends well: a storage, '' to delete it, or None when the user leaves."""
    import oci_work_backup
    storages = sorted(oci_work_backup.file_storages(), key=lambda item: item['free'], reverse=True)
    if not storages:
        return '' if ui.review(translate('No storage of this host keeps backups as files, so the backup of this operation is deleted when it ends well. Without it, the previous version of the database cannot be recovered afterwards.'),
                               title, question=translate('Continue without keeping the backup?'), default=False) else None
    options = [(item['storage'], f"{translate('Keep it in')} {item['storage']} ({oci_work_backup.gib(item['free'])} {translate('free')})")
               for item in storages]
    options.append(('-', translate('Delete it when the operation ends well')))
    chosen = ui.choose(translate('Backup of the whole application made before the upgrade'), options, options[0][0])
    return '' if chosen == '-' else chosen


def _delete_database_copy(project, ui, primary_id, found):
    import oci_work_backup
    vmid, path, size = found
    title = translate('Previous copy of the database')
    if not ui.review(translate('The upgrade of the database left its previous version in the volume. The application does not use it, and it is included in the backups of the container.')
                     + f"\n\n  CT {vmid} · {path} · {oci_work_backup.gib(size)}\n\n"
                     + translate('Delete it once you have checked that the application works.'),
                     title, question=translate('Delete the previous copy of the database?'), default=False):
        return CANCELLED
    return _run_lifecycle([sys.executable, str(project / 'remote/oci_database_upgrade.py'), str(primary_id),
                           '--delete-previous'], title)


def _manage_stack(project, ui, row, action=None, lifecycle_args=(), runner=None):
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    record = instances.read(instances.ROOT, row['vmid'])
    primary = instances.stack_primary(instances.ROOT, record)
    if primary is None:
        # The main container of its application is gone, or another
        # installation holds its VMID now: this container can only be removed,
        # and the summary of the removal says so.
        if action in (None, 'remove') and runner is None and not getattr(ui, 'unattended', False):
            return _remove(project, ui, row['vmid'])
        _unmatched(ui)
        ui.message(translate('The main container of the application this container belonged to no longer exists. '
                             'This container can only be removed.'), translate('OCI stack management'))
        return False
    primary_id = record.get('stack_member', {}).get('primary_vmid', row['vmid'])
    pending = primary.get('pending_stack_transaction')
    changed = []
    # The reviews name the host directories the containers write to: no
    # backup restores them.
    from .stack_recreation import host_directories_notice
    notice = host_directories_notice(primary, lambda vmid: instances.read(instances.ROOT, vmid))
    if pending and runner is not None:
        ui.message(translate('Finish or recover pending OCI operations before preparing a batch.'), translate('OCI management'))
        return False
    if not pending:
        members = primary.get('stack', {}).get('members', [])
        import oci_stack_adapters
        needs_replay = any(m.get('native_stack_intent') or
                m.get('deployment', {}).get('rootfs_adaptation_replay_required') for m in members)
        if not members:
            ui.message(translate('This stack has no saved members to update.'), translate('OCI stack management'))
            return False
        updatable = not needs_replay or oci_stack_adapters.menu_ready(primary)
        blocked = instances.updates_blocked(primary)
        upgrade = previous = None
        if updatable and action in (None, 'upgrade-database'):
            try:
                upgrade = oci_stack_adapters.offered_database_upgrade(
                    primary, [instances.read(instances.ROOT, member['vmid']) for member in members])
            except (OSError, ValueError):
                pass  # A member deleted in Proxmox has no record any more.
        if updatable and action is None:
            import oci_database_upgrade
            previous = oci_database_upgrade.previous_copy(instances.ROOT, primary_id)
        if not updatable and action in (None, 'update'):
            ui.message(translate('This stack needs rootfs adaptations that coordinated updates cannot replay yet.'), translate('OCI stack management'))
            if action == 'update':
                return False
        if action is None:
            # A stack that cannot be updated can still be removed.
            options = [('update', translate('Update every container of the application'))] if updatable and not blocked else []
            options.append(('modify', translate('Modify: resources, variables, paths and devices of a container')))
            if updatable:
                options.append(('recreate', translate('Recreate every container with its saved configuration')))
            if upgrade and not blocked:
                options.append(('upgrade-database', translate('Upgrade the database from PostgreSQL {old} to {new}')
                                .format(old=upgrade[0], new=upgrade[1])))
            if previous:
                import oci_work_backup
                options.append(('delete-database-copy', translate('Delete the previous copy of the database ({size})')
                                .format(size=oci_work_backup.gib(previous[2]))))
            options.append(_protection_option(blocked))
            watched = primary.get('deployment', {}).get('watchdog') is True
            options.append(('watchdog', translate('Watchdog (on): restart the application when it crashes') if watched
                            else translate('Watchdog (off): restart the application when it crashes')))
            options.append(('remove', translate('Remove: delete the application and its containers')))
            action = ui.choose(translate('Manage OCI stack'), options, options[0][0])
        if action is None:
            return False
        if action == 'protection':
            return _toggle_protection(ui, record, blocked)
        if action in ('update', 'upgrade-database') and blocked:
            return _blocked_update(ui)
        if action == 'upgrade-database' and not upgrade:
            ui.message(translate('This application has no database upgrade available.'), translate('OCI stack management'))
            return False
        if action == 'delete-database-copy':
            return _delete_database_copy(project, ui, primary_id, previous)
        if action == 'watchdog':
            return _toggle_watchdog(project, ui, primary_id, primary.get('deployment', {}).get('watchdog') is True)
        if action == 'remove':
            return _remove(project, ui, primary_id)
        agreed = _host_sources_consent(project, ui, [member['vmid'] for member in members], action)
        if agreed is not True:
            return agreed
        primary = instances.read(instances.ROOT, primary_id)
        if action == 'modify':
            from .stack_recreation import modify_stack
            return modify_stack(project, ui, primary, _run_lifecycle,
                                member_vmid=row['vmid'] if row['vmid'] != primary_id else None)
        update_title = translate('Update OCI stack')
        # The template of a container of a stack only names its Compose
        # service ("web", "db"): the stack carries the application's name.
        application = (_stack_title(instances, primary)
                       or primary.get('deployment', {}).get('hostname') or '').strip()
        if application:
            update_title = f"{update_title} - {application}"
        if action == 'upgrade-database':
            update_title = translate('Upgrade the database') + (f' - {application}' if application else '')
            if not ui.review(translate('The database of the application moves from PostgreSQL {old} to PostgreSQL {new}. The application is stopped, '
                                       'its {count} containers are backed up, the data is converted and compared with the previous one, and the '
                                       'application is started and checked. The first start rebuilds its search indexes and can take several '
                                       'minutes. If the operation fails after a container was changed, the backups of the entire application are restored.\n\n'
                                       'Once it ends well, the only way back to PostgreSQL {old} is to restore the backup of all the containers, '
                                       'which does not have what was added since. The previous database stays in the volume until you delete it '
                                       'in the OCI management menu.').format(old=upgrade[0], new=upgrade[1], count=len(members)) + notice,
                             update_title, question=translate('Upgrade the database now?'), default=False):
                return CANCELLED
            if '--keep-backup' not in lifecycle_args:
                kept = _keep_backup_choice(ui, update_title)
                if kept is None:
                    return CANCELLED
                if kept:
                    lifecycle_args = [*lifecycle_args, '--keep-backup', kept]
        elif action == 'recreate':
            if not ui.review(translate('All {count} containers of the application will be recreated from their saved '
                                       'image digests (main CT: {vmid}). The stack is stopped, every container is '
                                       'backed up and replaced, then checked. If the operation fails after a container was '
                                       'changed, the backups are restored. An operation that stops halfway is recovered from '
                                       'the OCI management menu.')
                             .format(count=len(members), vmid=primary_id) + notice, translate('Recreate OCI stack'),
                             question=translate('Recreate the whole stack?'), default=False):
                return CANCELLED
        else:
            if not ui.review(translate('All {count} containers of the application are checked together (main CT: {vmid}). If no images changed, '
                                       'nothing is stopped or recreated. Otherwise the required images are prepared, the application is stopped '
                                       'and every container is backed up. Only changed members and any required setup jobs are recreated. If '
                                       "the operation fails after a container was changed, the whole application's backups are restored. "
                                       'Interrupted operations can be recovered from the OCI management menu.').format(count=len(members), vmid=primary_id)
                             + notice,
                    update_title, question=translate('Update the whole stack?'), default=True):
                return CANCELLED
    else:
        if not ui.review(translate('A coordinated operation has a saved journal. Continuing attempts to recover the previous stack where needed, or finish cleanup for a completed operation. Recovery or cleanup can fail.')
                         + notice, translate('Recover OCI stack'),
                question=translate('Recover or complete the operation?'), default=True):
            return CANCELLED
        import json
        state = json.loads(Path(pending).read_text())
        members = state['plan']['members']
        if state.get('phase') in ('recovering', 'recovery-failed'):
            # Recovery was interrupted or failed after restoring all members. Some
            # were changed in Proxmox afterwards: restoring them again would
            # undo that work, so their current state can be kept instead.
            try:
                import oci_stack_native
                adapter = oci_stack_native.NativeAdapter(instances.ROOT, Path(pending), state['plan'])
                recovered = adapter.recovered_members()
                if set(recovered) == set(adapter.records):
                    changed = [adapter.describe(vmid) for vmid, was_changed in recovered.items() if was_changed]
            except (ImportError, OSError, ValueError, KeyError, RuntimeError):
                changed = []
        if changed and not ui.review(
                translate('The recovery restored every container of the application, and these were changed in '
                          'Proxmox afterwards: {members}. The operation can be closed keeping the current state of '
                          'every container, without restoring any backup. The containers that should be running are '
                          'started and checked.').format(members=', '.join(changed)),
                translate('Recover OCI stack'),
                question=translate('Keep the current state and close the operation?'), default=False):
            return CANCELLED
    consent = []
    if not pending:
        # The containers that are replaced lose their snapshots in Proxmox,
        # and a rollback restores every member from its backup.
        consent = _snapshots_consent(project, ui, [member['vmid'] for member in members],
                                     translate('Recreate OCI stack') if action == 'recreate'
                                     else update_title, replaced=action == 'recreate')
        if consent is None:
            return CANCELLED
    if not pending and not _work_backup_ready(project, ui, primary_id):
        return False
    command = [sys.executable, str(project / 'remote/oci_stack_native.py'), str(primary_id)]
    if pending:
        command.append('--recover')
        if changed:
            command.append('--keep-current')
    else:
        command.extend(lifecycle_args)
        command.extend(consent)
        if action == 'recreate':
            command.extend(['--operation', 'recreate'])
        if action == 'upgrade-database':
            command.append('--upgrade-database')
    if '--acknowledge-external-data' not in command:
        command.append('--acknowledge-external-data')
    title = (translate('Recover OCI stack') if pending else translate('Recreate OCI stack')
             if action == 'recreate' else update_title)
    completed = (runner or _run_lifecycle)(command, title)
    if completed and not pending and runner is None and not getattr(ui, 'unattended', False):
        images.offer_removal(ui, [int(member['vmid']) for member in members])
    return completed


class UnattendedUI:
    """The answers of a scheduled run: a step with a positive default goes on,
    and one that needs a person stops the run."""
    unattended = True

    def __init__(self):
        self.declined = None
        self.unmatched = False
        self.updates_blocked = False

    def message(self, text, title=None):
        print(f"{title}: {text}" if title else text, flush=True)

    def review(self, text, title=None, question=None, default=False, **_):
        if not default:
            self.declined = title or question
            self.message(text, title)
        return default

    def confirm(self, text, default=False, **_):
        if not default:
            self.declined = text
        return default

    def choose(self, *_, **__):
        return None

    def ask(self, text, *_, **__):
        raise RuntimeError(f"{translate('A scheduled run cannot answer:')} {text}")


# Exit codes of `manage`, read by ProxMenux Monitor.
EXIT_DONE, EXIT_FAILED, EXIT_NOT_OCI, EXIT_BUSY, EXIT_NEEDS_REVIEW, EXIT_TOO_RECENT = 0, 1, 2, 3, 4, 5
EXIT_CANCELLED = 6  # Explicit interactive cancellation; never a successful update.
EXIT_PENDING = 7  # An interrupted operation waits for its recovery; nothing was changed.
# Only for scheduled runs:
EXIT_REGISTRY_UNREACHABLE = 8  # The age of the new image could not be checked; nothing was changed.
EXIT_FAILED_PENDING = 9  # The update failed and left an operation that needs recovery.
EXIT_NOT_MATCHED = 10  # The container does not match its record; nothing was changed.
EXIT_UP_TO_DATE = 11  # No newer image; nothing was changed.
EXIT_RESTORED = 12  # The update failed and the previous installation was restored.
EXIT_TAG_CHANGING = 13  # The tag moved again before any new image reached the minimum age.
EXIT_SNAPSHOTS = 14  # The container has snapshots in Proxmox, which only a person agrees to lose; nothing was changed.
EXIT_UPDATES_BLOCKED = 15  # Still report the available image; leave the schedule intact.
RELEASE_DELAY_FILE = 'release-delay.json'


def _interrupted_operation(project, vmid, *, check_local=False):
    """Whether an update or recovery of the instance, or of its stack, was
    left halfway: its journal waits for a person to recover it. Return None
    for an incomplete or replaced stack, before resolving any images."""
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    record = instances.read(instances.ROOT, vmid)
    primary = instances.stack_primary(instances.ROOT, record)
    if primary is None:
        return None
    try:
        members = instances.stack_members_by_vmid(primary)
        if vmid != primary['vmid'] and not instances.stack_member_matches(primary, members[vmid], record):
            return None
        if instances.operation_pending(record) or instances.operation_pending(primary):
            return True
        records = {vmid: record, primary['vmid']: primary}
        for child, member in members.items():
            if child in records:
                continue
            current = instances.read(instances.ROOT, child)
            if not instances.stack_member_matches(primary, member, current):
                return None
            if instances.operation_pending(current):
                return True
            records[child] = current
        # A pending replacement can legitimately have no local config yet.
        # Check ownership only after reading every member's recovery state.
        if check_local:
            for member, item in records.items():
                if item.get('status') in instances.ACTIVE:
                    raise BlockingIOError
                if item.get('status') != 'installed':
                    return None
                config = (instances.PVE / 'lxc' / f'{member}.conf').read_bytes()
                mark = instances.native_identity(config)
                # Edited Notes lose the mark. The update puts it back on the
                # container it manages when its configuration confirms it.
                if mark != item['installation_id'] and not (
                        mark is None and member == vmid and instances.lost_mark(item, config)):
                    return None
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return False


def _first_seen(instances, vmid, record):
    """When each new image of an instance was first seen by a scheduled run,
    since its installed image was installed."""
    path = instances.location(instances.ROOT, vmid).parent / RELEASE_DELAY_FILE
    installed = ((record.get('observed') or {}).get('image') or {}).get('manifest_digest')
    # A tag change can return to the same installed digest between runs.
    # Bind the delay to the installed reference, not the next release it follows.
    reference = record['template']['container_contract']['image'].get('reference')
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = None
    if (not isinstance(saved, dict) or not isinstance(saved.get('seen'), dict)
            or saved.get('installation_id') != record.get('installation_id') or saved.get('installed') != installed
            or not reference or saved.get('reference') != reference
            or any(not isinstance(item, dict) for item in saved['seen'].values())):
        saved = {'installation_id': record.get('installation_id'), 'installed': installed,
                 'reference': reference, 'seen': {}}
    return path, saved


def _seen_at(entry, now):
    import datetime
    try:
        value = datetime.datetime.fromisoformat(str(entry.get('first_seen')))
    except ValueError:
        return now
    return value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)


def _save_first_seen(path, saved, now, limit, current=None):
    """Keep at most 20 images: the newest ones that reached the age, the one
    seen now, and the oldest still waiting, which reach the age first even
    when the tag moves more often than the age allows."""
    entries = sorted(saved['seen'].items(), key=lambda item: _seen_at(item[1], now))
    matured = [item for item in entries if _seen_at(item[1], now) <= limit][-5:]
    waiting = [item for item in entries if _seen_at(item[1], now) > limit and item[0] != current]
    kept = dict(matured + waiting[:19 - len(matured)])
    if current in saved['seen']:
        kept[current] = saved['seen'][current]
    saved = dict(saved, seen=kept)
    try:
        fd, name = tempfile.mkstemp(dir=path.parent, prefix='.release-delay-')
        with os.fdopen(fd, 'w') as stream:
            json.dump(saved, stream, indent=2)
        os.replace(name, path)
    except OSError:
        pass


def _image_too_recent(project, vmid, min_age_days, pins=None):
    """Whether the update must wait for the minimum age of scheduled updates,
    for the instance or any member of its stack: False when it can go on,
    'tag-changing' when the tag moved to another image before any reached the
    age, and True when the new image is younger. The age counts from when a
    scheduled run first saw the image, not from its build date, which a tag
    rebuilt or a fixed date would make meaningless. `pins` receives, for each
    member, the registry digest and release the update installs: the newest
    image that reached the age, even when the tag moved again since."""
    import datetime
    sys.path.insert(0, str(project / 'remote'))
    import oci_instances as instances
    from oci_installation_state import (image_repository, installed_recipe, parse_config, postgres_major,
                                        resolve_candidate, same_image, same_major_reference, update_reference,
                                        update_references)
    pins = {} if pins is None else pins
    record = instances.read(instances.ROOT, vmid)
    primary = instances.stack_primary(instances.ROOT, record) or record
    members = [m['vmid'] for m in primary.get('stack', {}).get('members', [])] or [vmid]
    now = datetime.datetime.now(datetime.timezone.utc)
    limit = now - datetime.timedelta(days=min_age_days)
    records = {member: instances.read(instances.ROOT, member) for member in members}
    # An image that follows its versions is updated to its next release.
    published = {}
    recipe = installed_recipe(record, primary)
    releases = update_references({member: item['template'] for member, item in records.items()}, published, recipe)
    verdict = False

    def first_seen(entry):
        return _seen_at(entry, now)

    for member in members:
        member_record = records[member]
        reference = (releases.get(member)
                     or member_record['template']['container_contract']['image']['reference'])
        arch = parse_config(instances.command('pct', 'config', str(member)))['arch']
        candidate = resolve_candidate(reference, arch)
        installed_image = member_record.get('observed', {}).get('image') or {}
        # A newer release that serves the installed image is passed over for
        # the one after it, as the update does.
        while member in releases and installed_image and same_image(candidate, installed_image):
            following = update_reference(member_record['template'], published, after=reference, recipe=recipe)
            if not following:
                break
            reference = following
            candidate = resolve_candidate(reference, arch)
        release = reference if member in releases else None
        # What the update installs: the major version of the data, when the
        # tag followed moved to the next one.
        kept = same_major_reference(reference, installed_image, candidate)
        if kept:
            try:
                same = resolve_candidate(kept, arch)
            except (RuntimeError, ValueError, OSError):
                same = None
            if same and postgres_major(same) == postgres_major(installed_image):
                candidate = same
        path, saved = _first_seen(instances, member, member_record)
        registry_digest = candidate.get('registry_digest') or candidate['manifest_digest']
        # Archives of images published in the Docker format have another
        # manifest digest than the registry: the image is compared, not the digest.
        if installed_image and same_image(candidate, installed_image):
            pins[member] = (registry_digest, release)
            _save_first_seen(path, saved, now, limit)
            continue
        seen = saved['seen']
        current = candidate['manifest_digest']
        entry = seen.setdefault(current, {'first_seen': now.isoformat()})
        entry.update(registry_digest=registry_digest, release=release)
        pin = (registry_digest, release) if first_seen(entry) <= limit else None
        # Otherwise the newest image that reached the age, while the registry
        # still serves it: publishers delete the images their tag left.
        matured = sorted(((key, item) for key, item in seen.items()
                          if key != current and first_seen(item) <= limit and item.get('registry_digest')),
                         key=lambda pair: first_seen(pair[1]), reverse=True)
        for key, item in matured if pin is None else ():
            lookup = f"{image_repository(item.get('release') or reference)}@{item['registry_digest']}"
            try:
                resolve_candidate(lookup, arch)
            except (RuntimeError, ValueError):
                del seen[key]
                continue
            pin = (item['registry_digest'], item.get('release'))
            break
        _save_first_seen(path, saved, now, limit, current)
        if pin:
            pins[member] = pin
        elif len(seen) > 1:
            verdict = verdict or 'tag-changing'
        else:
            verdict = True
    return verdict


def _pinned_arguments(row, pins):
    """The arguments that make the update install the images checked."""
    arguments = []
    for member, (digest, release) in sorted(pins.items()):
        if row['stack']:
            arguments += ['--pinned', str(member), digest]
            if release:
                arguments += ['--pinned-release', str(member), release]
        elif member == row['vmid']:
            arguments += ['--pinned-digest', digest]
            if release:
                arguments += ['--pinned-release', release]
    return arguments


def _unattended_result(project, vmid, ui, completed, outcome):
    """The exit code of a scheduled run, from how the operation ended."""
    if ui.declined:
        return EXIT_NEEDS_REVIEW
    if ui.unmatched:
        return EXIT_NOT_MATCHED
    if outcome == 'busy':
        return EXIT_BUSY
    if ui.updates_blocked or outcome == 'updates-blocked':
        return EXIT_UPDATES_BLOCKED
    if completed:
        return EXIT_UP_TO_DATE if outcome == 'up-to-date' else EXIT_DONE
    try:
        if _interrupted_operation(project, vmid):
            return EXIT_FAILED_PENDING
    except (OSError, ValueError, KeyError):
        pass
    if outcome == 'snapshots':
        return EXIT_SNAPSHOTS
    if outcome == 'host-sources':
        return EXIT_NEEDS_REVIEW
    return EXIT_RESTORED if outcome == 'restored' else EXIT_FAILED


def direct_management(project, vmid, action, lifecycle_args=(), unattended=False, min_image_age_days=0):
    """One operation on one instance, without the list of the menu: the entry
    ProxMenux Monitor uses for its Update and Modify buttons and for
    scheduled updates."""
    from .ui import interactive_ui
    ui = UnattendedUI() if unattended else interactive_ui()
    if os.geteuid() != 0 or not shutil.which('pct'):
        ui.message(translate('This interface runs on the Proxmox node as root. Open OCI manager Apps from the ProxMenux menu on the Proxmox host.'), translate('OCI management'))
        return EXIT_FAILED
    if unattended and action != 'update':
        ui.message(translate('Only the update of the image runs unattended.'), translate('OCI management'))
        return EXIT_FAILED
    try:
        if action in ('block-updates', 'unblock-updates'):
            sys.path.insert(0, str(project / 'remote'))
            import oci_instances as instances
            import oci_update_protection
            try:
                oci_update_protection.set_blocked(instances.ROOT, vmid, action == 'block-updates')
            except BlockingIOError:
                raise
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
                print(str(error), file=sys.stderr)
                return EXIT_FAILED
            print(translate('Image updates are blocked for this application.') if action == 'block-updates'
                  else translate('Image updates are allowed again.'))
            return EXIT_DONE
        recover_automatically(project)
        if action == 'check':
            finished = _finish_registration(project, ui, vmid)
            if finished is not None:
                return EXIT_DONE if finished else EXIT_FAILED
        _move_legacy_seccomp(project)
        # A scheduled run never recovers: restoring the backups would undo
        # what the user did with the containers since the interruption.
        try:
            row = next((r for r in saved_inventory(project) if r['vmid'] == vmid), None)
            interrupted = _interrupted_operation(project, vmid, check_local=True) if unattended else False
        except BlockingIOError:
            raise
        except FileNotFoundError:
            if not unattended:
                raise
            row, interrupted = None, False
        except OSError:
            if not unattended:
                raise
            ui.message(translate('The container could not be checked against its record. Try again later; the container was not modified.'),
                       translate('OCI management'))
            return EXIT_FAILED
        if interrupted is None:
            ui.message(translate('The selected CT does not match its OCI record. Its configuration will not be modified or deleted.'),
                       translate('OCI management'))
            return EXIT_NOT_MATCHED
        if interrupted:
            ui.message(translate('An interrupted operation of this application needs recovery. Open it in OCI management and recover it; a scheduled update does not recover it, and nothing was changed.'),
                       translate('OCI management'))
            return EXIT_PENDING
        if row is None:
            ui.message(translate('This container is not a registered OCI instance.'), translate('OCI management'))
            return EXIT_NOT_OCI
        if (action == 'update' and row.get('updates_blocked')
                and not (row.get('pending') or row.get('stack_pending'))):
            ui.message(translate('Image updates are blocked for this application.'), translate('OCI management'))
            return EXIT_UPDATES_BLOCKED
        if min_image_age_days > 0 and action == 'update':
            pins = {}
            try:
                verdict = _image_too_recent(project, vmid, min_image_age_days, pins)
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                ui.message(f"{translate('The new image could not be checked in the registry; it is not installed yet.')} {error}",
                           translate('Update OCI'))
                return EXIT_REGISTRY_UNREACHABLE
            except (ValueError, KeyError) as error:
                # Not a registry that failed for a moment: an image or a
                # record the update cannot use.
                ui.message(f"{translate('The new image could not be installed:')} {error}",
                           translate('Update OCI'))
                return EXIT_FAILED
            if verdict == 'tag-changing':
                ui.message(translate('The tag of the image moved to another image before any new image reached the minimum age set for scheduled updates; it is not installed yet.'),
                           translate('Update OCI'))
                return EXIT_TAG_CHANGING
            if verdict:
                ui.message(translate('The new image is more recent than the minimum age set for scheduled updates; it is not installed yet.'), translate('Update OCI'))
                return EXIT_TOO_RECENT
            lifecycle_args = [*lifecycle_args, *_pinned_arguments(row, pins)]
        if not unattended:
            completed = manage_instance(project, ui, row, action, lifecycle_args)
        else:
            with tempfile.TemporaryDirectory() as folder:
                result = Path(folder) / 'result'
                os.environ['OCI_RESULT_FILE'] = str(result)
                try:
                    completed = manage_instance(project, ui, row, action, lifecycle_args)
                finally:
                    os.environ.pop('OCI_RESULT_FILE', None)
                outcome = result.read_text().strip() if result.is_file() else None
            return _unattended_result(project, vmid, ui, completed, outcome)
    except BlockingIOError:
        ui.message(translate('Another OCI operation is using the instance registry. Wait for it to finish and open this menu again; no container is modified.'), translate('OCI management'))
        return EXIT_BUSY
    if completed is CANCELLED:
        return EXIT_CANCELLED
    return EXIT_DONE if completed else EXIT_FAILED
