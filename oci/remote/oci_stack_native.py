#!/usr/bin/env python3
"""Native, coordinated updates of portable generic OCI stacks on the local node."""
import argparse
import copy
import json
import ipaddress
import os
import re
from pathlib import Path
import socket
import signal
import stat
import subprocess
import sys
import time
import tempfile
import urllib.parse
import uuid

import oci_image_cache as image_cache
import oci_carried_record as carried
import oci_stack_public_routes as public_routes
import oci_compose_jobs as compose_jobs
import oci_database_upgrade as database_upgrade
import oci_halt_relay as halt_relay
import oci_instances as instances
import oci_native_reads as native_reads
import oci_instance_reconcile as reconcile
import oci_instance_transaction as member_tx
import oci_stack_plan
import oci_stack_modify as modify
import oci_stack_transaction as stack_tx
import oci_uncaught_log as uncaught_log
import oci_stack_adapters as adapters
import oci_stack_replay as replay
import oci_work_backup as work_backup
import oci_zfs_recovery as zfs_recovery
from oci_installation_state import (container_curl, container_namespace, image_from_archive, image_tag,
                                    installed_recipe, parse_config, private_directory, sha, transient_image_volumes,
                                    unmounted_image_volumes, update_reference, update_references,
                                    validate_database_transition)
from oci_update_current import installed_digest, resolve_archive
from oci_ui import translate, msg_info, msg_info2, msg_ok, msg_warn, msg_error
import oci_mount_lock


def tcp_target(check):
    """Saved dependency probes only connect to numeric addresses and real TCP ports."""
    host, port = check.get('host'), check.get('port')
    if not isinstance(host, str) or type(port) is not int or not 0 < port < 65536:
        raise ValueError(translate('Invalid service check arguments'))
    try:
        return str(ipaddress.IPv4Address(host)), port
    except ValueError as error:
        raise ValueError(translate('Invalid service check arguments')) from error


# A connection to a dependency from inside the network of its container.
TCP_PROBE = 'import socket, sys; socket.create_connection((sys.argv[2], int(sys.argv[3])), int(sys.argv[1])).close()'


def url_check(url, check):
    """A saved web address as the HTTP check of a single application, and the
    IPv4 address it names; None for an address that is not one."""
    parts = urllib.parse.urlsplit(url)
    try:
        host = str(ipaddress.IPv4Address(parts.hostname or ''))
        port = parts.port or (443 if parts.scheme == 'https' else 80)
    except ValueError:
        return None
    path = (parts.path or '/') + (f'?{parts.query}' if parts.query else '')
    base = {'type': 'http', 'scheme': parts.scheme, 'port': port, 'path': path,
            'timeout_seconds': check.get('timeout_seconds', 120)}
    if check.get('verify_tls'):
        base['verify_tls'] = True
    try:
        member_tx.http_check(base)
    except ValueError:
        return None
    return base, host


def learned_fits(own, learned):
    """A learned check only changes how the own check of a member asks its web
    address, or leaves it with the container running."""
    if not isinstance(learned, dict):
        return False
    if learned.get('type') == 'running':
        return set(learned) <= {'type', 'timeout_seconds', 'stability_seconds'}
    adaptable = ('url', 'accept_any_status', 'accept_non_http')
    url = learned.get('url')
    return ({k: v for k, v in learned.items() if k not in adaptable}
            == {k: v for k, v in own.items() if k not in adaptable}
            and (url is None or (isinstance(url, str) and url.startswith(('http://', 'https://')))))


def current_web_url(vmid, url):
    """The web address saved at install names the LAN address the member had
    then; DHCP may have given it another since. The check asks the address it
    has now. Private stack addresses are fixed and kept as saved."""
    import oci_native_stack
    parts = urllib.parse.urlsplit(url)
    try:
        saved = ipaddress.IPv4Address(parts.hostname or '')
    except ValueError:
        return url
    if saved in oci_native_stack.PRIVATE_STACK_NETWORK or saved.is_loopback or saved.is_link_local:
        return url
    try:
        now = oci_native_stack.access_address(vmid, wait=0)
        if not now or ipaddress.IPv4Address(now) in oci_native_stack.PRIVATE_STACK_NETWORK:
            return url
    except (OSError, ValueError, subprocess.SubprocessError):
        return url
    return urllib.parse.urlunsplit(parts._replace(netloc=now + (f':{parts.port}' if parts.port else '')))


def adapter_plan(script, primary, records, inventory, lifecycle, operation):
    """Translate the members of a stack its adapter installed and keep the
    contracts a rollback needs. What differs between adapters (its members, their
    start order and the readiness check of the application) is declared in
    oci_stack_adapters."""
    adapter = adapters.ADAPTERS[script]
    label = adapter['label']
    if primary.get('native_stack_intent', {}).get('adapter', {}).get('name') != script:
        raise ValueError(f"{translate('Unrecognized stack adapter:')} {label}")
    translated = {vmid: adapter['record'](record) for vmid, record in records.items()}
    roles = {r['deployment']['replay_profile']['role']: vmid for vmid, r in translated.items()}
    expected = {adapter['main_role'], *adapter['dependencies']}
    if len(translated) != len(expected) or set(roles) != expected or roles[adapter['main_role']] != primary['vmid']:
        raise ValueError(f"{translate('Unrecognized stack structure:')} {label}")
    dependencies = lifecycle.get('dependencies', [])
    if (lifecycle.get('schema') != 1
            or [d.get('vmid') for d in dependencies] != [roles[role] for role in adapter['dependencies']]):
        raise ValueError(f"{translate('Unrecognized dependency order of the stack:')} {label}")
    services = [{'vmid': d['vmid'], 'name': d['label'], 'healthcheck': copy.deepcopy(d['healthcheck'])}
                for d in dependencies]
    services.append({'vmid': primary['vmid'], 'name': label, 'healthcheck': {
        'type': 'exec', 'timeout_seconds': 600, 'argv': list(adapter['healthcheck'])}})
    parent = translated[primary['vmid']]
    parent['stack']['deployment']['services'] = services
    parent['stack']['members'] = []
    for service in services:
        snapshot = copy.deepcopy(translated[service['vmid']])
        snapshot.pop('stack', None)
        parent['stack']['members'].append(snapshot)
    plan = oci_stack_plan.build(parent, translated, inventory, operation)
    plan['original_members'] = copy.deepcopy(list(records.values()))
    plan[f"{adapter['name']}_replay"] = True
    return plan


def mixed_adapter_plan(primary, records, inventory, operation):
    """A stack its adapter installed whose earlier update replaced only the
    members with a new image: those are native now, and the others still keep
    the layout of the installer. The others are translated by the adapter and
    rebuilt with the next update; the native members are kept as they are."""
    found = adapters.legacy_members(records)
    if not found:
        return None
    adapter, legacy = found
    translated = dict(records)
    translated.update({vmid: adapter['record'](record) for vmid, record in legacy.items()})
    plan = oci_stack_plan.build(primary, translated, inventory, operation)
    plan['original_members'] = copy.deepcopy(list(records.values()))
    plan[f"{adapter['name']}_replay"] = True
    plan['replay_members'] = sorted(legacy)
    return plan


def hook_contract_path(primary_id):
    return Path('/etc/pve/priv/proxmenux-stack-%s.json' % primary_id)


def hook_dependencies(services, primary_id, identities):
    """The dependencies the start hook of a stack starts and checks, each with
    the installation its container must carry."""
    result = []
    for service in services:
        if service['vmid'] == primary_id or service.get('deferred_setup'):
            continue
        item = {'vmid': service['vmid'], 'label': service['name'], 'healthcheck': service['healthcheck']}
        if identities.get(service['vmid']):
            item['installation_id'] = identities[service['vmid']]
        result.append(item)
    return result


def without_identities(dependencies):
    return [{key: value for key, value in item.items() if key != 'installation_id'} for item in dependencies]


def hook_contract_matches(found, expected):
    """A saved contract matches with the installation of each dependency or,
    written before the hook checked them, without any."""
    return found == expected or found == without_identities(expected)


def write_hook_contract(path, value):
    """Atomically replace a pmxcfs private file without changing its directory mode.

    pmxcfs assigns permissions from the path and rejects chmod on /etc/pve/priv.
    The registry writer manages ordinary private directories, so it is not used here.
    """
    for target, directory in ((path.parent, True), (path, False)):
        info = target.lstat()
        correct_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        if not correct_type or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(translate('Unsafe dependency hook contract'))
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.proxmenux-job-')
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(value, output, indent=2)
            output.write('\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def start_at_boot(config):
    """The start at boot of the current settings of a configuration."""
    return parse_config(config.split(b'\n[', 1)[0]).get('onboot', '0')


# From when a start with a longer limit says what it is waiting for.
SLOW_START = 60


class NotReady(ValueError):
    """A member that stopped or did not pass its service check."""


class NativeAdapter:
    def __init__(self, root, journal, plan, acknowledge_external_data=False, acknowledge_snapshots=None):
        self.root, self.journal, self.plan = root, Path(journal), plan
        self.records = {m['vmid']: copy.deepcopy(m) for m in plan['members']}
        self.original_records = {m['vmid']: copy.deepcopy(m)
                                 for m in plan.get('original_members', plan['members'])}
        primary = self.records[plan['primary_vmid']]
        self.services = {s['vmid']: s for s in primary['stack']['deployment']['services']}
        self.acknowledge = acknowledge_external_data
        # The snapshots of each member the user agreed to lose.
        self.snapshots = acknowledge_snapshots or {}
        # Storage where the verified backups of this update are kept.
        self.keep_backup = None
        self.zfs_backups = None
        self.zfs_checked = False
        # A recovery that keeps what each member is now: they were all
        # restored already, and one was changed in Proxmox afterwards.
        self.keep_current = False
        # The checks learned from the running applications before the
        # operation, by member; read from the journal when not known yet.
        self.learned = None
        # Members rebuilt even when their image is unchanged.
        self.forced = set()
        # The next release of each member whose image follows its versions.
        self.releases = None

    def state(self):
        return json.loads(self.journal.read_text())

    def database_upgrade(self):
        """The upgrade of the database this operation makes, or None."""
        return (getattr(self, 'plan', None) or {}).get('database_upgrade')

    def start_timeout(self, vmid):
        """The longer limit an adapter gives to the start of a new version of
        its application, or None. The stack a rollback restores was already
        working: it keeps its own."""
        if vmid != (getattr(self, 'plan', None) or {}).get('primary_vmid'):
            return None
        longer = adapters.declared(self.records[vmid], 'start_timeout')
        return longer if longer and self.state()['phase'] == 'starting' else None

    def describe(self, vmid):
        name = self.services.get(vmid, {}).get('name')
        return f'{name} (CT {vmid})' if name else f'CT {vmid}'

    def validate(self, plan, vmids=None, compare=True):
        """Each member is the guest of its record on this node. With
        `compare`, a member not replaced yet still has its recorded
        configuration too."""
        resources = json.loads(instances.command('pvesh', 'get', '/cluster/resources',
            '--type', 'vm', '--output-format', 'json'))
        if not isinstance(resources, list):
            raise ValueError(translate('Incomplete Proxmox inventory'))
        inventory = {}
        for row in resources:
            if (not isinstance(row, dict) or type(row.get('vmid')) is not int
                    or row.get('type') not in ('lxc', 'qemu')):
                raise ValueError(translate('Invalid Proxmox inventory'))
            if row['vmid'] in inventory:
                raise ValueError(translate('Duplicated VMID in the Proxmox inventory'))
            inventory[row['vmid']] = row
        state = self.state() if self.journal.exists() else {}
        checked_configs = {}
        for vmid in self.records if vmids is None else vmids:
            record = self.records[vmid]
            row = inventory.get(vmid)
            if row:
                if row['type'] != 'lxc' or row.get('node') != instances.local_node():
                    raise ValueError(translate('A member VMID is in use by another guest or is on another node'))
                config = instances.command('pct', 'config', str(vmid))
                checked_configs[vmid] = config
                if compare:
                    public_routes.check(config, record['deployment'], vmid, record['installation_id'])
                if instances.identity(config) != record['installation_id']:
                    raise ValueError(translate('The identity of a member was replaced'))
                if compare and not state.get('replacement_intent') and not self.as_recorded(vmid, record, config, state):
                    if not state.get('stop_intent'):
                        member_tx.refuse_locked(vmid)
                    changed = instances.changed_settings(record, config, ignore_tags=True)
                    raise ValueError('%s (CT %s: %s)' % (translate('A member configuration changed during the preparation'),
                                                        vmid, ', '.join(changed) or 'description'))
            else:
                if Path('/etc/pve/lxc/%s.conf' % vmid).exists():
                    raise ValueError(translate('The Proxmox inventory and the local configurations differ'))
                if not state.get('replacement_intent'):
                    raise ValueError(translate('A member is missing before the replacement'))
            current = instances.read(self.root, vmid)
            if current['installation_id'] != record['installation_id']:
                raise ValueError(translate('The record belongs to another container'))
            pending = current.get('pending_stack_transaction')
            if pending and pending != str(self.journal):
                raise ValueError(translate('Another stack operation is pending'))
        return checked_configs

    def check_untouched(self, plan):
        """An operation that stopped no member closes whatever was changed
        in Proxmox meanwhile: only who each member is is checked."""
        self.validate(plan, compare=False)

    def release_stale_locks(self, state):
        """The Proxmox locks, and the containers being created, that a step
        killed with a power loss left on the members of this operation."""
        self.release_database_upgrade()
        for vmid, record in self.records.items():
            if not Path('/etc/pve/lxc/%s.conf' % vmid).exists():
                continue
            _, child = self.member_journal(vmid, state['id']) if state.get('replacement_intent') else (None, None)
            steps = {child['phase'], *child.get('interrupted_phases', [])} if child else {state['phase']}
            if child and child['phase'] == 'rolled-back':
                # Its recovery mounts it again to prepare its volumes.
                steps.add('checking-recovery')
            dead = member_tx.dead_locks(steps) if child else frozenset()
            if dead and member_tx.discard_dead_creation(vmid, dead):
                continue
            member_tx.release_stale_lock(vmid, steps, record['installation_id'])

    def as_recorded(self, vmid, record, config, state=None):
        """Whether the configuration of a member is the one of its record, but
        for the start at boot this operation turned off."""
        if instances.same_config_except_notes(record, config, ignore_tags=True):
            return True
        if state is None:
            state = self.state() if self.journal.exists() else {}
        if vmid not in state.get('start_at_boot_held', []) or start_at_boot(config) != '0':
            return False
        plain = copy.deepcopy(record)
        plain['observed']['config'] = member_tx.without_start_at_boot(
            record['observed']['config'].encode()).decode()
        return instances.same_config_except_notes(plain, member_tx.without_start_at_boot(config), ignore_tags=True)

    def starts_at_boot(self):
        """The members Proxmox starts when the host boots."""
        return [vmid for vmid in self.plan['start_order']
                if start_at_boot(member_tx.owned(vmid, self.records[vmid]['installation_id'])) == '1']

    def hold_start_at_boot(self, vmids):
        for vmid in vmids:
            if start_at_boot(member_tx.owned(vmid, self.records[vmid]['installation_id'])) == '1':
                member_tx.run('pct', 'set', str(vmid), '--onboot', '0')

    def give_back_start_at_boot(self, vmids):
        for vmid in vmids:
            if (Path('/etc/pve/lxc/%s.conf' % vmid).exists()
                    and start_at_boot(member_tx.owned(vmid, self.records[vmid]['installation_id'])) != '1'):
                member_tx.run('pct', 'set', str(vmid), '--onboot', '1')

    def _migration_backups(self):
        if not any(self.is_job(vmid) for vmid in self.services):
            return
        database_kinds = {'postgres', 'mariadb', 'linuxserver/mariadb', 'mongo',
                          'getmeili/meilisearch', 'redis', 'valkey/valkey'}
        markers = ('PG_MAJOR=', 'MYSQL_MAJOR=', 'MYSQL_VERSION=', 'MARIADB_MAJOR=',
                   'MARIADB_VERSION=', 'MONGO_VERSION=', 'MONGODB_VERSION=')
        for vmid, record in self.records.items():
            service = self.services[vmid]
            if self.is_job(vmid):
                continue
            environment = record.get('observed', {}).get('image', {}).get('defaults', {}).get('Env') or []
            database = service.get('kind') in database_kinds or any(
                isinstance(value, str) and value.startswith(markers) for value in environment)
            unknown_backend = vmid != self.plan['primary_vmid'] and not service.get('frontend')
            external = any(mount.get('type') == 'host-bind' and not mount.get('read_only')
                           for mount in record['deployment'].get('mounts', []))
            if external and (database or unknown_backend):
                raise ValueError(translate('Migration jobs cannot safely restore database or unclassified backend data from host directories'))

    def check_job_monitor(self):
        """Refuses before any member is stopped when the end of a one-time job
        of the stack could not be read on this host."""
        if any(self.is_job(vmid) for vmid in self.services):
            try:
                compose_jobs.check_monitor_abi()
            except compose_jobs.JobError as error:
                raise ValueError(f"{translate('The end of a one-time job of this stack cannot be read with the LXC version of this host; nothing was changed:')} {error}") from error

    def preflight(self):
        # An update checks it once a new image is found: one that finds none
        # touches no member and needs no monitor.
        if self.plan.get('operation') != 'update':
            self.check_job_monitor()
        checked_configs = self.validate(self.plan) or {}
        self._migration_backups()
        ha = json.loads(instances.command('pvesh', 'get', '/cluster/ha/resources', '--output-format', 'json'))
        if not isinstance(ha, list) or any(r.get('sid') == 'ct:%s' % vmid for r in ha for vmid in self.records):
            raise ValueError(translate('High availability resources are not supported for stacks'))
        for vmid, record in self.records.items():
            if record.get('pending_transaction') or record.get('pending_stack_transaction'):
                raise ValueError(translate('A member has a pending operation'))
            if record['deployment'].get('post_start_configurations'):
                raise ValueError(translate('The recipe requires configuration at startup; its coordinated replay is not available'))
            # Reuse this read-only preflight snapshot, never destructive checks.
            config = checked_configs.get(vmid) or instances.command('pct', 'config', str(vmid))
            # Its snapshots matter once the members that are replaced are known.
            # The checks run on a copy: they fill in values such as the GID a
            # device has inside the container, and the plan must stay the
            # recipe each member is compared with before it is replaced.
            checked = copy.deepcopy(record)
            member_tx.preflight(checked, checked, config, coordinated=True, snapshots=None)
            member_tx.check_host_network(checked['template'], checked['deployment'])
            member_tx.freeze_host_sources(checked, checked, self.acknowledge)
            check = self.services[vmid].get('healthcheck', {})
            if check.get('type') not in ('exec', 'http', 'running', 'tcp', 'completed'):
                raise ValueError(translate('A member has no reproducible service check'))
            if check['type'] == 'exec' and not check.get('argv'):
                raise ValueError(translate('Empty exec service check'))
            if check['type'] == 'exec' and (not isinstance(check['argv'], list)
                    or any(not isinstance(arg, str) or not arg or '\0' in arg for arg in check['argv'])):
                raise ValueError(translate('Invalid service check arguments'))
            if check['type'] == 'http' and not check.get('url'):
                raise ValueError(translate('HTTP service check without a saved URL'))
            if check['type'] == 'http' and not check['url'].startswith(('http://', 'https://')):
                raise ValueError(translate('Invalid service check URL'))
            if check['type'] == 'tcp':
                tcp_target(check)
            if check['type'] == 'completed':
                oci_stack_plan.validate_job_check(check, record)
                expected = compose_jobs.job_spec_from_record(record, config.decode(), check['timeout_seconds'])
                if check['job'] != expected:
                    raise ValueError(f"{translate('The completed job is bound to another configuration of its container:')} "
                                     f"{self.describe(vmid)}")
                if (record['deployment'].get('onboot')
                        or record['deployment'].get('watchdog')
                        or record['deployment'].get('execution_mode') != 'one-shot'
                        or parse_config(config).get('onboot', '0') != '0' or self.is_running(vmid)):
                    raise ValueError(translate('Invalid service check arguments'))
            if not 0 < int(check.get('timeout_seconds', 120)) <= 3600:
                raise ValueError(translate('Invalid service check timeout'))
        primary_id = self.plan['primary_vmid']
        cfg = parse_config(instances.command('pct', 'config', str(primary_id)))
        volume = cfg.get('hookscript', '')
        if not volume.endswith(':snippets/proxmenux-stack-dependencies.sh'):
            raise ValueError(translate('The stack does not have the expected native hook'))
        hook = Path(instances.command('pvesm', 'path', volume).decode().strip())
        info = hook.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or hook.read_bytes() != Path(__file__).with_name('stack_dependency_hook.sh').read_bytes()):
            raise ValueError(translate('The dependency hook was modified; review it before updating'))
        lifecycle = hook_contract_path(primary_id)
        info = lifecycle.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise ValueError(translate('Unsafe dependency hook contract'))
        spec = json.loads(lifecycle.read_text())
        expected = hook_dependencies(self.services.values(), primary_id, self.identities())
        if spec.get('schema') != 1 or not hook_contract_matches(spec.get('dependencies'), expected):
            raise ValueError(translate('The dependency hook and the stack recipe differ'))
        self.work_base()
        member_tx.warn_nearly_full(list(self.records), self.describe)

    def identities(self):
        return {vmid: record.get('installation_id') for vmid, record in self.records.items()}

    def identify_hook_contract(self):
        """A contract written before the hook checked the installation of each
        dependency gets it, so the hook never starts another container that
        takes the VMID of a removed one."""
        primary_id = self.plan['primary_vmid']
        path = hook_contract_path(primary_id)
        try:
            current = json.loads(path.read_text())
            expected = hook_dependencies(self.services.values(), primary_id, self.identities())
            if (isinstance(current, dict) and current.get('dependencies') != expected
                    and current.get('dependencies') == without_identities(expected)):
                write_hook_contract(path, dict(current, dependencies=expected))
        except (OSError, ValueError) as error:
            member_tx.log(f'dependency hook contract kept as it is: {error}')

    def work_base(self):
        """Where the backups of this operation go. It is decided, and checked
        for room, until the first backup exists; afterwards it is read back,
        so the space the backups themselves take is not asked for again."""
        directory = self.journal.parent
        if (directory / work_backup.MARK).exists() or any(directory.glob('backup-*')):
            return work_backup.recall(directory)
        primary = self.plan['primary_vmid']
        return work_backup.locate(directory, list(self.records), self.records[primary], primary)

    def is_running(self, vmid):
        return instances.command('pct', 'status', str(vmid)).strip() == b'status: running'

    def next_release(self, vmid):
        """The release a member moves to when its image follows its versions:
        decided once for the whole stack, so the members that run the same
        image move to the same one."""
        if getattr(self, 'releases', None) is None:
            self.published = {}
            # The main container keeps the recipe of the stack.
            self.recipe = installed_recipe(next((record for record in self.records.values()
                                                 if isinstance(record.get('stack'), dict)), {}))
            self.releases = update_references({member: record.get('template') for member, record in self.records.items()},
                                              self.published, self.recipe)
            for member, reference in sorted(self.releases.items()):
                member_tx.log(f'next release of CT {member}: {reference}')
                msg_info2(f"{translate('New version:')} {image_tag(reference)} ({self.describe(member)})")
        return self.releases.get(int(vmid))

    def following_release(self, vmid, reference):
        """The release after one that serves the image a member runs: a newer
        tag of the installed image is no update. None when none follows."""
        member_tx.log(f'{reference} serves the image of CT {vmid}')
        following = update_reference(self.records[int(vmid)].get('template'), self.published, after=reference,
                                     recipe=self.recipe)
        if following:
            self.releases[int(vmid)] = following
            member_tx.log(f'next release of CT {vmid}: {following}')
            msg_info2(f"{translate('New version:')} {image_tag(following)} ({self.describe(vmid)})")
        return following

    def prepare(self, record, operation, force=False, required_digest=None):
        if not getattr(self, '_marked_pending', False):
            for vmid in self.records:
                current = instances.read(self.root, vmid)
                current['pending_stack_transaction'] = str(self.journal)
                instances.write(instances.location(self.root, vmid), current)
            self._marked_pending = True
        config = instances.command('pct', 'config', str(record['vmid']))
        local_archives = (record.get('observed', {}).get('archive_path'),)
        reference = transition = None
        upgrade = self.database_upgrade()
        if operation == 'recreate':
            digest = installed_digest(record)
            archive, digest = resolve_archive(record, config, required_digest=digest,
                                              local_archives=local_archives)
        elif upgrade and not force:
            # Only the database takes another image: the others keep theirs.
            self.releases = {}
            if record['vmid'] != upgrade['vmid']:
                return {'archive': None, 'digest': installed_digest(record), 'unchanged': True}
            reference, transition = upgrade['image'], database_upgrade.transition(upgrade)
            archive, digest = resolve_archive(record, config, reference=reference, transition=transition)
        else:
            # A scheduled run installs the image it checked, never what the
            # tag moved to since.
            pin = None if force else (getattr(self, 'pinned', None) or {}).get(int(record['vmid']))
            if pin:
                required_digest, reference = pin
                local_archives = ()
            else:
                reference = self.next_release(record['vmid'])
            kwargs = {'local_archives': local_archives,
                      'current': None if force else record['observed']['image']}
            if reference:
                kwargs['reference'] = reference
            if required_digest:
                kwargs['required_digest'] = required_digest
            archive, digest = resolve_archive(record, config, **kwargs)
            while archive is None and reference and kwargs['current'] is not None and not required_digest:
                reference = self.following_release(record['vmid'], reference)
                if not reference:
                    break
                kwargs['reference'] = reference
                archive, digest = resolve_archive(record, config, **kwargs)
            if archive is None:
                if int(record['vmid']) in self.forced:
                    # The same image, for a container that runs with
                    # variables its record no longer holds.
                    return self.prepare(record, operation, force=True, required_digest=digest)
                return {'archive': None, 'digest': digest, 'unchanged': True}
        image = image_from_archive(str(archive))
        member_tx.refuse_missing_member_start_file(record, archive)
        # A member is rebuilt without the rootfs of the one it replaces.
        if kept := member_tx.skipped_paths_with_data(record['vmid'], record):
            raise ValueError(f"{translate('The image declares data paths that are still stored in the rootfs')}: "
                             f"{', '.join(kept)} ({self.describe(record['vmid'])})")
        old = record['observed']['image']
        validate_database_transition(old, image, transition)
        if image['architecture'] != old['architecture'] or image['os'] != 'linux':
            raise ValueError(translate('Incompatible image platform'))
        paths = [m['container_path'] for m in record['deployment'].get('mounts', [])]
        transient = transient_image_volumes(record.get('template'))
        if unmounted_image_volumes(set(image['defaults'].get('Volumes') or {}) - transient, paths,
                                   record['deployment'].get('environment'), image['defaults'].get('Env')):
            raise ValueError(translate('The new image requires additional persistent paths'))
        import_image = member_tx.layer_paths.prepare(archive, self.journal.parent / 'image-imports' / f'pve-import-{record["vmid"]}.tar')
        profile = record['deployment'].get('replay_profile', {})
        if profile.get('adapter') in adapters.ADAPTERS:
            msg_info(f"{translate('Checking the new image without starting it:')} {self.describe(record['vmid'])}")
            self.probe_nextcloud_image(record, Path(import_image['path']) if import_image else archive, image)
            msg_ok(f"{translate('New image compatible:')} {self.describe(record['vmid'])}")
        proposal = None
        if operation == 'recreate':
            proposal = {'operation': 'recreate', 'candidate': copy.deepcopy(record)}
            config_hash = record.get('observed', {}).get('config_sha256')
            if config_hash:
                proposal['base_config_sha256'] = config_hash
        prepared = {'archive': str(archive), 'digest': digest, 'proposal': proposal, 'import_image': import_image}
        if reference:
            prepared['reference'] = reference
        if transition:
            prepared['database_upgrade'] = self.prepare_database_upgrade(record, config, transition)
        return prepared

    def prepare_database_upgrade(self, record, config, transition):
        """The temporary container that converts the data of the database,
        created before anything is stopped. It is found and removed as an
        image probe, whatever step the operation ends in."""
        tool, _ = resolve_archive(record, config, reference=self.database_upgrade()['tool'], transition=transition)
        msg_info(translate('Preparing the upgrade of the database...'))
        vmid, marker, _ = self.new_probe(database_upgrade=True)
        database_upgrade.create(self, vmid, marker, tool)
        msg_ok(translate('Upgrade of the database prepared'))
        return vmid

    def check_snapshots(self, state):
        """A member that is replaced loses its snapshots in Proxmox, and a
        rollback restores every member from its backup, which deletes the
        snapshots of those that kept their image too: every member has only
        those the user agreed to lose, before any member is stopped."""
        recreate = self.plan.get('operation') == 'recreate'
        for vmid in self.plan['start_order']:
            config = instances.command('pct', 'config', str(vmid))
            found = member_tx.refuse_snapshots(config, self.snapshots.get(vmid, ()), vmid)
            if not found:
                continue
            names = ', '.join(snapshot['name'] for snapshot in found)
            if not recreate and state['prepared'][str(vmid)].get('unchanged') is True:
                member_tx.log(f'snapshots lost only if the stack is rolled back: CT {vmid} {names}')
                continue
            msg_info2(f"{translate('Snapshots of the container that are removed after its backup:')} "
                      f"{names} ({self.describe(vmid)})")

    def replays(self, vmid):
        """Whether the stack adapter translates this member: every member of a
        stack its adapter installed, or only the members of a mixed stack that
        still keep the layout of the installer."""
        if not any(self.plan.get(flag) for flag in adapters.REPLAY_FLAGS):
            return False
        members = self.plan.get('replay_members')
        return members is None or int(vmid) in members

    def keeps_installer_layout(self, vmid):
        """A translated member still laid out by its installer. Once another
        member of the stack takes a new image, it is rebuilt with its own
        image too, so the whole stack is left in the native layout."""
        original = self.original_records.get(vmid) or {}
        return self.replays(vmid) and bool(original.get('deployment', {}).get('rootfs_adaptation_replay_required'))

    def prepare_changed_stack(self, state):
        self.check_job_monitor()
        for vmid in self.records:
            prepared = state['prepared'][str(vmid)]
            if prepared.get('unchanged') is True and (self.is_job(vmid) or self.keeps_installer_layout(vmid)):
                state['prepared'][str(vmid)] = self.prepare(self.records[vmid], 'update',
                    force=True, required_digest=prepared['digest'])

    def probes(self):
        """The temporary containers of this operation: descriptor and path."""
        found = []
        for path in sorted((self.journal.parent / 'image-probes').glob('*.json')):
            probe = json.loads(path.read_text())
            if type(probe['vmid']) is not int or not probe['marker'].startswith('proxmenux-image-probe='):
                raise ValueError(translate('Invalid image probe descriptor'))
            found.append((probe, path))
        return found

    def new_probe(self, **details):
        """A free VMID for a temporary container, noted before it is created."""
        vmid = instances.next_free(self.root)
        marker = 'proxmenux-image-probe=' + uuid.uuid4().hex
        directory = self.journal.parent / 'image-probes'
        private_directory(directory)
        descriptor = directory / ('%s.json' % vmid)
        instances.write(descriptor, {'vmid': vmid, 'marker': marker, **details})
        return vmid, marker, descriptor

    @staticmethod
    def import_container(vmid, archive, options):
        import oci_native_import
        with member_tx.creatable_archive(archive) as prepared:
            with oci_native_import.import_archive(prepared, str(prepared), 100000, 100000) as source:
                member_tx.run('pct', 'create', str(vmid), str(source), *options)

    def release_database_upgrade(self):
        """Stop the temporary container that was converting the database when
        the operation failed or was interrupted, and free the volume."""
        if not self.database_upgrade():
            return
        for probe, _ in self.probes():
            if probe.get('database_upgrade'):
                if self.own_probe(probe['vmid'], probe['marker']):
                    database_upgrade.release(self, probe['vmid'])
                else:
                    # Removed by hand: the database is still mounted for it.
                    database_upgrade.release_database(self)

    def probe_nextcloud_image(self, record, archive, image):
        """Import but never start a disposable rootfs before stopping the stack."""
        vmid, marker, descriptor = self.new_probe()
        mounted = False
        try:
            member_tx.log('image probe: CT %s' % record['vmid'])
            root = record['deployment']['rootfs']
            self.import_container(vmid, archive, [
                '--rootfs', '%s:%s' % (root['storage'], root['size_gb']), '--hostname', 'oci-image-probe',
                '--ostype', 'unmanaged', '--unprivileged', '1', '--memory', '128',
                '--cores', '1', '--onboot', '0', '--description', marker])
            member_tx.owned(vmid, marker)
            member_tx.run('pct', 'mount', str(vmid))
            mounted = True
            profile = record['deployment']['replay_profile']
            check = adapters.ADAPTERS[profile['adapter']]['prerequisites']
            check(Path('/var/lib/lxc') / str(vmid) / 'rootfs', profile['role'], image)
        finally:
            if mounted:
                oci_mount_lock.release(vmid, member_tx.run)
            if self.own_probe(vmid, marker):
                self.unmount_probe(vmid)
                member_tx.run('pct', 'destroy', str(vmid))
            descriptor.unlink()

    @staticmethod
    def own_probe(vmid, marker):
        """Whether the guest at the VMID of an image probe is still that
        probe. What a killed creation or removal of the probe left there is
        removed; another guest there is never touched."""
        if not Path('/etc/pve/lxc/%s.conf' % vmid).exists() or member_tx.discard_dead_creation(vmid):
            return False
        config = member_tx.run('pct', 'config', str(vmid))
        if marker in parse_config(config).get('description', ''):
            return True
        member_tx.log(f'image probe CT {vmid}: the guest there is without the probe mark; it is left as it is')
        msg_warn(f"{translate('The container at the VMID of an image probe does not carry the probe mark; it is left as it is:')} CT {vmid}")
        return False

    @staticmethod
    def unmount_probe(vmid):
        """A probe is never started: its `mounted` lock is the one of the
        prerequisites check, also when a power loss left nothing mounted."""
        lock = member_tx.main_settings(member_tx.run('pct', 'config', str(vmid))).get('lock')
        if os.path.ismount('/var/lib/lxc/%s/rootfs' % vmid) or (
                lock == 'mounted' and not member_tx.lock_holder_alive(vmid)):
            oci_mount_lock.release(vmid, member_tx.run)

    def check_restore_room(self):
        """Room on each storage for the restore of every member, added up,
        should the operation fail. A fast ZFS recovery restores clones, which
        take no room of their own. The upgrade of a database writes a second
        copy of its data, which is still there if the restore is needed."""
        keep = getattr(self, 'keep_backup', None) or getattr(self, 'keep_backup_requested', False)
        fast = not keep and zfs_recovery.plan(self.records)
        if self.database_upgrade():
            member_tx.check_restore_rooms(
                {} if fast else {vmid: instances.command('pct', 'config', str(vmid)) for vmid in self.records},
                database_upgrade.growth(self),
                translate('There is no room on this storage to upgrade the database and to restore the backup if the '
                          'operation fails; the application was not modified:'))
            return
        if fast:
            return
        member_tx.check_restore_rooms({vmid: instances.command('pct', 'config', str(vmid)) for vmid in self.records})

    def count_rows(self, vmid):
        """What the database holds once nothing writes to it any more, to
        compare it with the upgraded one."""
        upgrade = self.database_upgrade()
        if upgrade and vmid == upgrade['vmid'] and self.state()['phase'] == 'stopping':
            environment = member_tx.config_environment(member_tx.owned(vmid, self.records[vmid]['installation_id']))
            self.rows_before = database_upgrade.row_counts(vmid, environment.get('POSTGRES_USER', 'postgres'))

    def stop(self, vmid):
        self.validate(self.plan, [vmid])
        if Path('/etc/pve/lxc/%s.conf' % vmid).exists():
            timeout = self.records[vmid]['deployment'].get('shutdown_timeout_seconds', 60)
            self.count_rows(vmid)
            if self.is_job(vmid):
                # A one-shot job is never read: it keeps the shutdown of
                # Proxmox to finish its work.
                member_tx.stop(vmid, timeout, 'unknown')
                return
            found = None
            if not hasattr(self, 'halt_hints'):
                self.halt_hints = {}
            first = vmid not in self.halt_hints
            if self.is_running(vmid):
                # Read before the first stop: the rebuilt member starts behind
                # the init from its first second when its application needs it.
                found = halt_relay.probe(vmid)
                if first:
                    self.halt_hints[vmid] = halt_relay.running_hint(vmid, found)
            if member_tx.stop(vmid, timeout, found) == 'drops' and first:
                self.halt_hints[vmid] = True

    def backup(self, vmid, transaction_id):
        self.validate(self.plan, [vmid])
        if not getattr(self, 'zfs_checked', False):
            self.zfs_checked = True
            prepared_zfs = zfs_recovery.plan(self.records) if not getattr(self, 'keep_backup', None) and not getattr(self, 'keep_backup_requested', False) else None
            if prepared_zfs:
                for member_id, record in self.records.items():
                    carried.carry_backup(self.root, member_id, record, prepared_zfs['configs'][member_id])
                self.zfs_backups = zfs_recovery.create(self.records, self.journal.parent, prepared_zfs)
        if getattr(self, 'zfs_backups', None):
            archive = self.zfs_backups[vmid]
            return {'archive': str(archive), 'sha256': member_tx.filehash(archive)}
        base = self.work_base()
        if base != self.journal.parent and not (self.journal.parent / work_backup.MARK).exists():
            work_backup.prepare(base)
            work_backup.remember(self.journal.parent, base)
            msg_warn(f"{translate('This backup does not fit on the system disk of the host; it is made on the storage:')} "
                     f"{self.records[self.plan['primary_vmid']]['deployment'].get(work_backup.KEY)}")
        directory = base / ('backup-%s' % vmid)
        private_directory(directory)
        config = member_tx.owned(vmid, self.records[vmid]['installation_id']).decode()
        carried.carry_backup(self.root, vmid, self.records[vmid], config)
        archive = member_tx.verified_backup(vmid, directory, 'zstd',
                                            translate('The backup of a member could not be identified'))
        return {'archive': str(archive), 'sha256': member_tx.filehash(archive)}

    def verify_backups(self, backups):
        for backup in backups.values():
            if not Path(backup['archive']).is_file():
                raise ValueError(f"{translate('The backup of this operation cannot be read. If it is on another storage, make it available and recover the operation again:')} {backup['archive']}")
            if member_tx.filehash(backup['archive']) != backup['sha256']:
                raise ValueError(translate('A backup was modified'))
            member_tx.verify_recovery_archive(backup['archive'])

    def replace(self, vmid, prepared, identity):
        self.validate(self.plan)
        state = self.state()
        context = {'journal': str(self.journal), 'id': identity,
                   'backup': state['backups'][str(vmid)]}
        if 'import_image' in prepared:
            context['import_image'] = prepared['import_image']
        for flag in adapters.REPLAY_FLAGS:
            if self.plan.get(flag) and self.replays(vmid):
                context.update({flag: True, 'effective_record': self.records[vmid]})
        if vmid in state.get('start_at_boot_held', []):
            context['start_at_boot_held'] = True
        hint = getattr(self, 'halt_hints', {}).get(vmid)
        if hint is not None:
            context['halt_relay'] = hint
        operation = self.plan['operation']
        if prepared.get('database_upgrade'):
            database_upgrade.convert(self, prepared['database_upgrade'])
            msg_ok(f"{translate('Database upgraded to PostgreSQL')} {self.database_upgrade()['to']}")
        member_tx.apply(self.root, vmid, Path(prepared['archive']), operation,
            proposal=prepared.get('proposal'), registry_digest=prepared['digest'],
            **({'reference': prepared['reference']} if prepared.get('reference') else {}),
            acknowledge_external_data=self.acknowledge, coordinated=context,
            acknowledge_snapshots=self.snapshots.get(vmid, ()),
            progress=f"{translate('Recreating') if operation == 'recreate' else translate('Updating')} "
                     f"{self.describe(vmid)}:")

    def is_job(self, vmid):
        return self.services[vmid].get('healthcheck', {}).get('type') == 'completed'

    def _job_contract(self, rollback=False):
        """Rebind jobs to staged/restored images and journal the hook transition."""
        if not any(self.is_job(vmid) for vmid in self.services):
            return
        primary = self.plan['primary_vmid']
        path = hook_contract_path(primary)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise ValueError(translate('Unsafe dependency hook contract'))
        current = json.loads(path.read_text())
        operation = self.state()['id']
        marker = self.journal.with_name('completed-job-contract.json')
        if marker.is_symlink():
            raise ValueError(translate('Unsafe dependency hook contract'))
        state = {'schema': 1, 'operation_id': operation}
        if marker.exists():
            info = marker.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError(translate('Unsafe dependency hook contract'))
            state = json.loads(marker.read_text())
            if state.get('schema') != 1 or state.get('operation_id') != operation:
                raise ValueError(translate('The dependency hook and the stack recipe differ'))
        original = next(member for member in self.plan['members'] if member['vmid'] == primary)
        original_services = original['stack']['deployment']['services']
        expected = state.get('job_hook_contract')
        intent = state.get('job_hook_contract_intent')
        if expected is None:
            expected = {'schema': 1, 'stack': original['stack']['deployment'].get('stack_name', '')}
            expected['dependencies'] = hook_dependencies(original_services, primary, self.identities())
        accepted = [expected, dict(expected, dependencies=without_identities(expected['dependencies']))]
        if intent is not None:
            accepted.extend([intent['before'], intent['after']])
        if current not in accepted:
            raise ValueError(translate('The dependency hook and the stack recipe differ'))
        if rollback:
            self.services = {s['vmid']: copy.deepcopy(s) for s in original_services}
        for vmid, service in self.services.items():
            if not self.is_job(vmid):
                continue
            record = instances.read(self.root, vmid)
            config = member_tx.owned(vmid, record['installation_id']).decode()
            timeout = service['healthcheck'].get('timeout_seconds', 300)
            service['healthcheck'] = {'type': 'completed', 'timeout_seconds': timeout,
                                     'job': compose_jobs.job_spec_from_record(record, config, timeout)}
        rebuilt = copy.deepcopy(current)
        rebuilt['dependencies'] = hook_dependencies(self.services.values(), primary, self.identities())
        if current != rebuilt or intent is not None:
            state['job_hook_contract_intent'] = {'before': current, 'after': rebuilt}
            instances.write(marker, state)
            write_hook_contract(path, rebuilt)
            state['job_hook_contract'] = rebuilt
            state.pop('job_hook_contract_intent', None)
            instances.write(marker, state)

    def _ensure_job(self, vmid, force=False):
        self._job_contract()
        return compose_jobs.ensure_completed(vmid, self.services[vmid]['healthcheck']['job'], force=force)

    def start(self, vmid):
        self.validate(self.plan, [vmid])
        if self.is_job(vmid):
            self._ensure_job(vmid)
            return
        if vmid == self.plan['primary_vmid']:
            self._job_contract()
        if not self.is_running(vmid):
            try:
                member_tx.run('pct', 'start', str(vmid))
            except RuntimeError:
                if not self.leave_init(vmid):
                    raise

    def leave_init(self, vmid):
        """A member this operation started behind the stop signal init that
        does not come up that way starts again with its own command. Returns
        whether it did."""
        if (getattr(self, 'halt_hints', {}).get(vmid) is not True or self.is_job(vmid)
                or self.state().get('phase') != 'starting'):
            return False
        config = instances.command('pct', 'config', str(vmid)).decode(errors='replace')
        if not halt_relay.is_wrapped(halt_relay.config_value(config, 'entrypoint')):
            return False
        self.halt_hints[vmid] = False
        member_tx.log(f'{self.describe(vmid)} did not come up behind the stop signal init; '
                      'starting it with its own command')
        try:
            halt_relay.switch(vmid, False, self.records[vmid]['deployment'].get('shutdown_timeout_seconds', 60))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            member_tx.log(f'{self.describe(vmid)} could not start with its own command: {error}')
            raise ValueError(f"{translate('The container could not be started:')} {self.describe(vmid)}") from None
        # The configuration the stack checks is the one the member now has.
        journal = Path(instances.read(self.root, vmid)['pending_transaction'])
        child = json.loads(journal.read_text())
        child['staged_config_sha256'] = sha(instances.command('pct', 'config', str(vmid)))
        instances.write(journal, child)
        msg_warn(f"{translate('The application does not answer the stop request of Proxmox; stop it with Stop.')} "
                 f"({self.describe(vmid)})")
        return True

    def in_hook_contract(self, vmid):
        """A dependency the native hook starts and checks with its own saved
        check, which must stay as the contract of the hook says."""
        return vmid != self.plan['primary_vmid'] and not self.services[vmid].get('deferred_setup')

    def service_check(self, vmid):
        """The check of a member: the one learned from its running application
        before the operation, when it answered another way, or its own."""
        own = self.services[vmid]['healthcheck']
        # A dependency is checked by the native hook with its own check when
        # the main container starts, so it keeps that check here too.
        if self.in_hook_contract(vmid):
            return own
        if self.stopped_before(vmid):
            return dict(member_tx.RUNNING_CHECK)
        if self.learned is None:
            self.learned = {}
            if self.journal.exists():
                self.learned = self.state().get('learned_checks') or {}
        learned = self.learned.get(str(vmid))
        return learned if learned_fits(own, learned) else own

    def stopped_before(self, vmid):
        """A member stopped before the operation could not be asked how its
        application answers: after the operation, and after a rollback, it
        only has to keep running, as a single application does."""
        return self.journal.exists() and self.state().get('running', {}).get(str(vmid)) is False

    def learn_healthchecks(self, running):
        """How each web application of the stack answers while it still runs,
        before anything is stopped: what is in the container decides how it is
        checked after the operation and after a rollback. The checks of the
        dependencies belong to the contract of the native hook and stay as they
        are. Returns the checks that changed, by member."""
        learned = {}
        for vmid, service in self.services.items():
            if running.get(str(vmid)) is False and not self.is_job(vmid) and not self.in_hook_contract(vmid):
                member_tx.log(f'{self.describe(vmid)} stopped before the operation; it only has to keep running')
                msg_warn(f"{self.describe(vmid)}: {translate('The container is stopped and the application cannot be checked; when it starts again, the container only has to keep running')}")
            check = service.get('healthcheck') or {}
            web = check.get('type') == 'http' or (
                check.get('type') == 'exec' and (service.get('frontend') or check.get('endpoint')))
            if self.in_hook_contract(vmid) or not web or not check.get('url') or not running.get(str(vmid)):
                continue
            adapted = self.learn_check(vmid, check)
            if adapted is not None:
                learned[str(vmid)] = adapted
        self.learned = copy.deepcopy(learned)
        return learned

    def learn_check(self, vmid, check):
        """The check of one member, asked the way its application answers now;
        None when it answers as its own check asks."""
        target = url_check(current_web_url(vmid, check['url']), check)
        if target is None:
            return None
        base, host = target
        msg_info(translate('Checking how the application answers before stopping it...'))
        learned, url, how = member_tx.learn_healthcheck(
            vmid, base, None, address=lambda: (container_curl(vmid, member_tx.run), host))
        if how == 'answered':
            member_tx.log(f'{self.describe(vmid)} answering before the operation: {url}')
            msg_ok(f"{translate('The application answers; it is checked the same way when it starts again:')} {url}")
            adapted = copy.deepcopy(check)
            if learned['scheme'] != base['scheme']:
                parts = urllib.parse.urlsplit(check['url'])
                adapted['url'] = urllib.parse.urlunsplit(
                    parts._replace(scheme=learned['scheme'], netloc=f"{parts.hostname}:{base['port']}"))
            for key in ('accept_any_status', 'accept_non_http'):
                if learned.get(key):
                    adapted[key] = True
            return adapted if adapted != check else None
        if how == 'kept':
            member_tx.log(f'{self.describe(vmid)} not asked or started recently; it keeps its own check')
            msg_warn(translate('The application has not answered yet; when it starts again, it is checked with its own check'))
            return None
        member_tx.log(f'{self.describe(vmid)} not answering before the operation')
        if check['type'] == 'exec':
            msg_warn(translate('The application does not answer now; when it starts again, only its service check is run'))
            return {key: value for key, value in check.items() if key != 'url'}
        msg_warn(translate('The application does not answer now; when it starts again, the container only has to keep running'))
        return dict(member_tx.RUNNING_CHECK)

    def web_answers(self, vmid, check, left=None):
        """One request to the web address of a member, from inside its network
        when it can be entered, within the seconds left. A certificate the
        image generated is accepted unless the check asks to verify it."""
        url = current_web_url(vmid, check['url'])
        if not member_tx.probe_url(member_tx.within(check, left), container_curl(vmid, member_tx.run), url):
            raise RuntimeError(f'no answer: {url}')

    def tcp_answers(self, vmid, check, left=None):
        """A connection to a dependency, from inside the network of its
        container when it can be entered, within the seconds left."""
        host, port = tcp_target(check)
        limit = 5 if left is None else max(1, min(5, int(left)))
        namespace = container_namespace(vmid, member_tx.run)
        if namespace:
            member_tx.run(*namespace, sys.executable, '-I', '-c', TCP_PROBE, str(limit), host, str(port))
            return
        with socket.create_connection((host, port), timeout=limit):
            pass

    def healthcheck(self, vmid):
        try:
            self.service_ready(vmid)
        except NotReady:
            if not self.leave_init(vmid):
                raise
            self.service_ready(vmid)

    @staticmethod
    def exec_ready(vmid, argv, deadline):
        """Bound pct and the attached command together. Killing just pct
        can leave the probe running inside the member after rollback starts.
        Its own session is outside the operation's process group, so a
        cancelled operation stops it here too."""
        with subprocess.Popen(['pct', 'exec', str(vmid), '--', *argv],
                              start_new_session=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            status = None
            try:
                status = process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                member_tx.log(f'CT {vmid}: exec probe timed out')
                return False
            finally:
                if status is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if status:
                member_tx.log(f'CT {vmid}: exec probe exited with status {status}')
            return status == 0

    def service_ready(self, vmid):
        if self.is_job(vmid):
            self._ensure_job(vmid)
            return
        check = self.service_check(vmid)
        timeout = int(check.get('timeout_seconds', 120))
        if not 0 < timeout <= 3600:
            raise ValueError(translate('Invalid service check timeout'))
        notice, longer = None, self.start_timeout(vmid)
        if longer:
            timeout = max(timeout, longer)
            if self.database_upgrade():
                msg_info(translate('Starting the application; it rebuilds the indexes of its database, which can take several minutes...'))
            else:
                notice = time.monotonic() + SLOW_START
        def stopped():
            return NotReady(f"{translate('A member stopped:')} {self.describe(vmid)}"
                            + member_tx.space_note(list(self.records), self.describe))
        if check['type'] == 'running':
            settled = time.monotonic() + int(check.get('stability_seconds', 0))
            while time.monotonic() < settled:
                if not self.is_running(vmid) or member_tx.init_ended(vmid):
                    raise stopped()
                time.sleep(min(2, max(0, settled - time.monotonic())))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.is_running(vmid) or (check['type'] == 'running' and member_tx.init_ended(vmid)):
                raise stopped()
            if notice and time.monotonic() >= notice:
                notice = None
                msg_info(f"{translate('The application does not answer yet; a new version can rebuild the indexes of its database first. Maximum wait, in minutes:')} {timeout // 60}")
            try:
                if check['type'] == 'exec':
                    if time.monotonic() >= deadline:
                        break
                    if not self.exec_ready(vmid, check['argv'], deadline):
                        raise RuntimeError('exec check did not succeed')
                    if time.monotonic() >= deadline:
                        break
                    # Main/custom web services retain both contracts: an exec
                    # check never replaces the advertised HTTP readiness probe.
                    if check.get('url') and (self.services[vmid].get('frontend') or check.get('endpoint')):
                        self.web_answers(vmid, check, deadline - time.monotonic())
                        if time.monotonic() >= deadline:
                            break
                elif check['type'] == 'http':
                    self.web_answers(vmid, check, deadline - time.monotonic())
                elif check['type'] == 'tcp':
                    self.tcp_answers(vmid, check, deadline - time.monotonic())
                member_tx.gpu_devices.validate_runtime(vmid, self.records[vmid]['deployment'], rebuilt=False)
                deployment = self.records[vmid]['deployment']
                if deployment.get('replay_profile') == {'adapter': 'install_immich_stack.sh', 'role': 'machine-learning'}:
                    acceleration = deployment.get('machine_learning', {}).get('acceleration', 'cpu')
                    if acceleration == 'rocm':
                        member_tx.run('pct', 'exec', str(vmid), '--', 'python', '-c',
                            'import onnxruntime as ort; '
                            'assert "MIGraphXExecutionProvider" in ort.get_available_providers()')
                        import oci_rocm_check
                        oci_rocm_check.check(vmid)
                    nvidia = member_tx.gpu_devices.nvidia
                    if acceleration == 'openvino' or (
                            acceleration == 'cuda' and not nvidia.without_cards(vmid, deployment)):
                        member_tx.run('pct', 'exec', str(vmid), '--', 'python', '-c',
                            'import sys,ctypes,onnxruntime as ort; p=sys.argv[1]; '
                            'assert ("OpenVINOExecutionProvider" if p=="openvino" else "CUDAExecutionProvider") '
                            'in ort.get_available_providers(); '
                            'assert (any(d.startswith("GPU") for d in ort.capi._pybind_state.get_available_openvino_device_ids()) '
                            'if p=="openvino" else ctypes.CDLL("libcuda.so.1").cuInit(0)==0)', acceleration)
                return
            except (RuntimeError, OSError):
                if member_tx.init_ended(vmid):
                    raise stopped() from None
                delay = 2
                if check['type'] == 'exec':
                    delay = min(delay, max(0, deadline - time.monotonic()))
                time.sleep(delay)
        uncaught_log.report(vmid, member_tx.log)
        raise NotReady(f"{translate('A member did not pass its service check:')} {self.describe(vmid)}"
                       + member_tx.space_note(list(self.records), self.describe))

    def validate_candidates(self, state):
        self.validate(self.plan)
        if self.database_upgrade():
            database_upgrade.check_result(self)
        for vmid, original in self.records.items():
            if state['prepared'][str(vmid)].get('unchanged') is True:
                config = member_tx.owned(vmid, original['installation_id'])
                if not self.as_recorded(vmid, original, config, state):
                    raise ValueError(translate('A member configuration changed after the stack was checked'))
                rendered_ids = member_tx.runtime_settings.rendered_ids(config)
                member_tx.check_runtime_mounts(config, original['deployment'], *rendered_ids)
                member_tx.gpu_devices.check(config, original['deployment'], *rendered_ids, rebuilt=False,
                                             recorded=original['observed']['config'])
                continue
            current = instances.read(self.root, vmid)
            journal = Path(current['pending_transaction'])
            child = json.loads(journal.read_text())
            if child.get('coordinated', {}).get('id') != state['id']:
                raise ValueError(translate('A member operation does not belong to the stack'))
            config = instances.command('pct', 'config', str(vmid))
            if sha(config) != child.get('staged_config_sha256'):
                raise ValueError(translate('The configuration of a new member changed after it was created'))
            # A new member is what its candidate says, with the USB devices it
            # now gets by identity included.
            member_tx.check_runtime_mounts(config, child['candidate_contract']['deployment'])
            member_tx.gpu_devices.check(config, child['candidate_contract']['deployment'])
            child['candidate_host_sources'] = member_tx.candidate_host_sources(journal, child)
            child['validated_config_sha256'] = sha(config)
            instances.write(journal, child)

    def restored_healthcheck(self, vmid, recovering):
        """The check of a member started again. In a recovery the backup
        brought it back as it was: one that does not answer is reported and the
        recovery still closes."""
        try:
            self.healthcheck(vmid)
        except ValueError as error:
            if not recovering:
                raise
            member_tx.log(f'restored member not responding: {error}')
            msg_warn(f"{translate('The previous installation was restored as it was, but the application does not respond:')} "
                     f"{error}")

    def restore_running_state(self, running, order):
        recovering = self.state().get('phase') == 'recovering'
        order = list(order)
        has_jobs = any(self.is_job(vmid) for vmid in order)
        # Keeping an already restored stack must not force a migration to run again.
        jobs_run = recovering and not self.keep_current and running.get(str(self.plan['primary_vmid']))
        for index, vmid in enumerate(order):
            if self.is_job(vmid):
                if jobs_run:
                    self._ensure_job(vmid, force=True)
                continue
            if running[str(vmid)]:
                self.start(vmid)
                if has_jobs:
                    # A rollback migration may require the restored database to
                    # be ready: a member a job runs after must answer first.
                    job_follows = jobs_run and any(self.is_job(later) for later in order[index + 1:])
                    self.restored_healthcheck(vmid, recovering and not job_follows)
        if not has_jobs:
            for vmid in order:
                if running[str(vmid)]:
                    self.restored_healthcheck(vmid, recovering)
        # Only a normal rollback should stop dependencies started by the hook.
        # On keep-current the operator may have started them during repairs.
        if not self.keep_current:
            for vmid in reversed(order):
                if not running[str(vmid)]:
                    self.stop(vmid)
        if not self.state()['replacement_intent']:
            self.restore_contracts(self.plan, self.state()['id'])

    def publish(self, state):
        for vmid, original in self.records.items():
            if state['prepared'][str(vmid)].get('unchanged') is True:
                config = member_tx.owned(vmid, original['installation_id'])
                if not self.as_recorded(vmid, original, config, state):
                    raise ValueError(translate('A member configuration changed after the stack was checked'))
                rendered_ids = member_tx.runtime_settings.rendered_ids(config)
                member_tx.check_runtime_mounts(config, original['deployment'], *rendered_ids)
                member_tx.gpu_devices.check(config, original['deployment'], *rendered_ids, rebuilt=False,
                                             recorded=original['observed']['config'])
                if vmid in state.get('start_at_boot_held', []):
                    self.give_back_start_at_boot([vmid])
                    after = member_tx.owned(vmid, original['installation_id'])
                    if member_tx.without_start_at_boot(after) != member_tx.without_start_at_boot(config):
                        raise ValueError(translate('Concurrent change while restoring the start at boot setting'))
                continue
            current = instances.read(self.root, vmid)
            journal = Path(current['pending_transaction'])
            child = json.loads(journal.read_text())
            before = member_tx.owned(vmid, original['installation_id'])
            if sha(before) != child.get('validated_config_sha256'):
                raise ValueError(translate('A member configuration changed after the stack was checked'))
            # Keep child journals available even if publication is interrupted.
            links = self.journal.parent / ('member-%s.json' % vmid)
            instances.write(links, {'journal': str(journal)})
            member_tx.run('pct', 'set', str(vmid), '--onboot', '1' if original['deployment']['onboot'] and not self.is_job(vmid) else '0')
            after = member_tx.owned(vmid, original['installation_id'])
            if ([line for line in before.splitlines() if not line.startswith(b'onboot: ')]
                    != [line for line in after.splitlines() if not line.startswith(b'onboot: ')]):
                raise ValueError(translate('Concurrent change while restoring the start at boot setting'))
            child['validated_config_sha256'] = sha(after)
            member_tx.checkpoint(journal, child, 'health-passed')
            member_tx.commit(self.root, journal, child)
            member_tx.report_replication(child)
        primary_id = self.plan['primary_vmid']
        primary = instances.read(self.root, primary_id)
        primary['stack']['members'] = []
        primary['stack']['deployment']['services'] = copy.deepcopy(list(self.services.values()))
        for vmid in self.plan['start_order']:
            record = instances.read(self.root, vmid)
            record.pop('stack', None)
            record.pop('pending_stack_transaction', None)
            primary['stack']['members'].append(record)
        instances.write(instances.location(self.root, primary_id), primary)

    def member_journal(self, vmid, identity):
        """The journal of the operation on one member within this stack
        operation, and its content; (None, None) when it has none yet."""
        current = instances.read(self.root, vmid)
        link = self.journal.parent / ('member-%s.json' % vmid)
        child_path = current.get('pending_transaction')
        if not child_path and link.exists():
            child_path = json.loads(link.read_text())['journal']
        if not child_path:
            # A member this operation replaced is found by its own journal,
            # which its record stops naming once it is restored.
            for candidate in sorted((instances.location(self.root, vmid).parent / 'transactions').glob('*/transaction.json')):
                try:
                    coordinated = json.loads(candidate.read_text()).get('coordinated') or {}
                except (OSError, ValueError):
                    continue
                if coordinated.get('id') == identity and coordinated.get('journal') in (None, str(self.journal)):
                    child_path = str(candidate)
                    break
        if not child_path:
            return None, None
        journal = Path(child_path)
        synthetic = self.journal.parent / ('recovery-%s' % vmid) / 'transaction.json'
        if (not journal.resolve().is_relative_to(instances.location(self.root, vmid).parent.resolve())
                and journal.resolve() != synthetic.resolve()):
            raise ValueError(translate('The member journal is outside the registry'))
        child = json.loads(journal.read_text())
        if child.get('coordinated', {}).get('id') != identity:
            raise ValueError(translate('The member journal belongs to another stack operation'))
        if not link.exists() or json.loads(link.read_text()).get('journal') != str(journal):
            # Kept for a later run: a restored member must never be restored again.
            instances.write(link, {'journal': str(journal)})
        return journal, child

    def recovered_members(self):
        """Each member that its recovery already restored, and whether it was
        changed in Proxmox after that: {vmid: changed}."""
        identity = self.state()['id']
        found = {}
        for vmid, original in self.records.items():
            _, child = self.member_journal(vmid, identity)
            if child and child.get('phase') == 'rolled-back':
                found[vmid] = sha(member_tx.owned(vmid, original['installation_id'])) != child['restore_config_sha256']
        return found

    def restore(self, vmid, backup, identity):
        self.validate(self.plan)
        original = self.records[vmid]
        journal, child = self.member_journal(vmid, identity)
        if self.keep_current and (not journal or child['phase'] != 'rolled-back'):
            raise ValueError(translate('The current state can only be kept when every member was already recovered'))
        if journal:
            if child['phase'] == 'rolled-back':
                if sha(member_tx.owned(vmid, original['installation_id'])) != child['restore_config_sha256']:
                    if not self.keep_current:
                        raise ValueError(translate('A member was modified after it was recovered'))
                    member_tx.log(f'keeping the current state of CT {vmid}, changed after its recovery')
                if self.keep_current:
                    # These volumes are already in use. Preparing them again would
                    # reapply owners and modes from before the operator's repairs.
                    return
                member_tx.cleanup_restored_format_dirs(vmid, original['deployment'], original['installation_id'],
                                                       original.get('template'), child.get('backup'),
                                                       child.get('backup_compression', 'zstd'))
                return
        else:
            directory = self.journal.parent / ('recovery-%s' % vmid)
            private_directory(directory)
            journal = directory / 'transaction.json'
            if journal.exists():
                child = json.loads(journal.read_text())
            else:
                sources, _ = member_tx.freeze_host_sources(original, original, self.acknowledge)
                child = {'id': uuid.uuid4().hex, 'vmid': vmid, 'record': original,
                    'candidate_contract': original, 'before_config': original['observed']['config'],
                    'backup': backup['archive'], 'backup_sha256': backup['sha256'],
                    'backup_compression': 'zstd', 'was_running': False,
                    'original_host_sources': sources,
                    'original_gpu_devices': member_tx.gpu_devices.planned(original['deployment']),
                    'coordinated': {'id': identity}, 'phase': 'backup-ready'}
                instances.write(journal, child)
            instances.write(self.journal.parent / ('member-%s.json' % vmid), {'journal': str(journal)})
        if not child.get('stage'):
            child['stage'] = instances.next_free(self.root)
            instances.write(journal, child)
        stage = child['stage']
        if Path('/etc/pve/lxc/%s.conf' % stage).exists():
            member_tx.discard_dead_creation(stage)
        if not Path('/etc/pve/lxc/%s.conf' % stage).exists():
            member_tx.create_data_holder(stage, original['deployment']['rootfs']['storage'],
                child['id'], journal.parent, original['observed']['image']['architecture'])
        pending = copy.deepcopy(original)
        pending.update(status='updating', pending_transaction=str(journal), transaction_id=child['id'],
                       pending_stack_transaction=str(self.journal))
        instances.write(instances.location(self.root, vmid), pending)
        child['record'] = copy.deepcopy(child['record'])
        child['record']['pending_stack_transaction'] = str(self.journal)
        child.update(backup=backup['archive'], backup_sha256=backup['sha256'], backup_compression='zstd')
        # The step it was in still tells which Proxmox locks it can have left.
        child['interrupted_phases'] = sorted(set(child.get('interrupted_phases', [])) | {child['phase']})
        child['phase'] = 'backup-ready'
        upgrade = self.database_upgrade()
        if upgrade and vmid == upgrade['vmid']:
            child['volumes_in_use'] = database_upgrade.noted_use(self)
        instances.write(journal, child)
        member_tx.recover(self.root, journal)

    def restore_contracts(self, plan, identity):
        checked = self.validate(plan)
        if self.keep_current:
            # Every member is checked before any record takes a change.
            for vmid in self.original_records:
                reconcile.refuse_pending(vmid)
        recovered = {}
        for vmid, original in self.original_records.items():
            record = copy.deepcopy(original)
            config = member_tx.owned(vmid, record['installation_id'])
            adapter_member = self.keep_current and (
                record['deployment'].get('replay_profile') or {}).get('adapter') in modify.CONVERTERS
            if self.keep_current:
                if checked.get(vmid) != config:
                    raise ValueError(translate('The configuration evidence does not match'))
                nested = member_tx.nested_mounts
                if nested.idmapped_overlays(config):
                    raise ValueError(translate('An ID-mapped mount is shadowed by a recursive bind. Revert the manual mapping and apply it through OCI Modify.'))
                if nested.stale(config):
                    # A removed host folder leaves OCI's recursive bind behind.
                    # Only these generated lines may change during repair.
                    nested.follow(vmid)
                    config = member_tx.owned(vmid, record['installation_id'])
                    if nested.stale(config) or nested.without(config) != nested.without(checked[vmid]):
                        raise ValueError(translate('The configuration evidence does not match'))
                # Keep the original observation until Manage has compared the
                # live settings with it. Stage all members before any write.
                if 'rootfs' in record['deployment']:
                    root = parse_config(config).get('rootfs', '').split(',', 1)[0]
                    reconcile._managed_storage('rootfs', root, vmid)
                if adapter_member:
                    modify.adopt_member_settings(record, config)
                    modify.refresh_member(record, vmid)
                else:
                    proposal = reconcile.propose(record, config, member=True)
                    if proposal:
                        record = proposal['candidate']
                        member_tx.remember_application_ids(original, record)
            if not adapter_member:
                record['observed'] = instances.observe(vmid, record['installation_id'],
                    original['observed']['archive_path'], original['observed']['resolved_registry_digest'],
                    original['observed']['image'])
                member_tx.host_mounts.keep_recorded(original['observed'], record['observed'])
            if self.keep_current and record['observed']['config_sha256'] != sha(config):
                raise ValueError(translate('The configuration evidence does not match'))
            if self.replays(vmid):
                record['deployment']['native_config'] = record['observed']['config']
                record['deployment']['member_replay_projection'] = replay.normalize(record)
            if self.is_job(vmid) and self.state().get('replacement_intent'):
                # Restored database contents invalidate an earlier completion proof too.
                record['recovered_at'] = instances.now()
            record['pending_stack_transaction'] = str(self.journal)
            recovered[vmid] = record
        # Validate all members before publishing any recovered contract.
        for vmid, record in recovered.items():
            instances.write(instances.location(self.root, vmid), record)
        self._job_contract(rollback=True)
        primary_id = plan['primary_vmid']
        primary = instances.read(self.root, primary_id)
        snapshots = []
        for vmid in plan['start_order']:
            snapshot = instances.read(self.root, vmid)
            snapshot.pop('stack', None)
            snapshot.pop('pending_stack_transaction', None)
            snapshots.append(snapshot)
        primary['stack']['members'] = snapshots
        services = copy.deepcopy(list(self.services.values()))
        if self.keep_current:
            for service in services:
                if 'deployment' in service:
                    kept = recovered[service['vmid']]
                    service['deployment'] = copy.deepcopy(kept['deployment'])
                    if 'template' in service and 'template' in kept:
                        service['template'] = copy.deepcopy(kept['template'])
        primary['stack']['deployment']['services'] = services
        instances.write(instances.location(self.root, primary_id), primary)

    def finalize(self, state):
        if state['phase'] not in stack_tx.TERMINAL:
            raise ValueError(translate('The stack operation has not finished yet'))
        # Only members this operation stopped must be as it left them; the
        # others keep what was changed in Proxmox meanwhile.
        touched = bool(state.get('stop_intent'))
        self.validate(self.plan, compare=touched)
        self.release_database_upgrade()
        for probe, descriptor in self.probes():
            vmid = probe['vmid']
            if self.own_probe(vmid, probe['marker']):
                if self.is_running(vmid):
                    raise ValueError(translate('An image probe container was started externally'))
                self.unmount_probe(vmid)
                member_tx.run('pct', 'destroy', str(vmid))
            descriptor.unlink()
        # Clear the primary last so interrupted cleanup remains discoverable.
        order = [vmid for vmid in self.records if vmid != self.plan['primary_vmid']]
        order.append(self.plan['primary_vmid'])
        for vmid in order:
            record = instances.read(self.root, vmid)
            record.pop('pending_stack_transaction', None)
            instances.write(instances.location(self.root, vmid), record)
        if not touched:
            for vmid in order:
                try:
                    modify.adopt(self.root, vmid)
                except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
                    # The next operation on the stack adopts it or says why not.
                    member_tx.log(f'CT {vmid}: changes made in Proxmox not adopted yet: {error}')
        if state['phase'] == 'committed':
            for vmid in order:
                member_tx.carry_record(self.root, vmid)
        try:
            self.release_stages(recovered=state['phase'] == 'rolled-back')
            member_tx.release_local_recovery(self.journal.parent)
            if self.keep_backup and state['phase'] == 'committed':
                import oci_keep_backup
                for backup in sorted(work_backup.recall(self.journal.parent).glob('backup-*/vzdump-lxc-*.tar.zst')):
                    kept = oci_keep_backup.keep(backup, self.keep_backup)
                    if kept:
                        msg_ok(f"{translate('Backup kept in')} {self.keep_backup}: {Path(kept).name}")
            self.prune_backups(include_current=state['phase'] == 'committed')
            for path, _ in image_cache.prune(self.root, lock=False):
                member_tx.log(f'removed unused image archive: {path}')
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
            member_tx.log(f'cleanup: {exc}')

    def release_stages(self, recovered=False):
        """The temporary containers that held the data of each member. When
        the whole stack was recovered they are removed with the disks of the
        failed attempt; otherwise one that still has a disk attached is kept."""
        journals = [(path, True) for path in self.journal.parent.glob('recovery-*/transaction.json')]
        for vmid in self.records:
            folder = instances.location(self.root, vmid).parent / 'transactions'
            journals += [(path, False) for path in folder.glob('*/transaction.json')]
        for member_journal, own in journals:
            try:
                state = json.loads(member_journal.read_text())
            except (OSError, ValueError):
                continue
            if not own and (state.get('coordinated') or {}).get('journal') != str(self.journal):
                continue
            if recovered and state.get('phase') == 'rolled-back':
                member_tx.discard_stage(state)
            else:
                member_tx.release_stage(state)

    def prune_backups(self, include_current):
        """The backups of closed operations are removed, those of this one
        when the stack works with its new images; journals and logs stay."""
        for directory in self.journal.parent.parent.iterdir():
            if ((directory == self.journal.parent and not include_current)
                    or directory.is_symlink() or not directory.is_dir()):
                continue
            try:
                phase = json.loads((directory / 'transaction.json').read_text()).get('phase')
            except (OSError, ValueError):
                continue
            if phase in stack_tx.TERMINAL:
                work_backup.clear(directory)


# The stack journal of this run, for the summary after a failure.
_current = {'journal': None, 'primary': None}


def frontend_lan_address(vmid):
    """The fixed address of a frontend on the local network (its net1) as it
    is in Proxmox; None without one."""
    net1 = parse_config(instances.command('pct', 'config', str(vmid))).get('net1', '')
    fields = dict(part.split('=', 1) for part in net1.split(',') if '=' in part)
    return instances.fixed_address(fields.get('ip'))


def follow_frontend_addresses(root, primary_id):
    """A frontend given another fixed address on the local network: the
    variables of the other members built from it take the new one. Returns
    the members whose container still runs with another value, which the
    operation rebuilds even when their image is unchanged. The caller holds
    the registry lock."""
    import oci_stack_modify
    primary = instances.read(root, primary_id)
    services = primary.get('stack', {}).get('deployment', {}).get('services', [])
    if not any(service.get('public_environment_bindings') for service in services):
        return set()
    records = {int(member['vmid']): instances.read(root, int(member['vmid']))
               for member in primary['stack']['members']}
    before = copy.deepcopy(records)
    followed = instances.follow_stack_addresses(services, records, frontend_lan_address)
    for member_id, record in records.items():
        if record != before[member_id]:
            instances.write(instances.location(root, member_id), record)
            oci_stack_modify.snapshot(root, member_id)
    for member_id, names in followed.items():
        member_tx.log(f'CT {member_id}: variables following the address of a frontend: {", ".join(names)}')
        msg_info2(f"{translate('Variables built from the address of a frontend of the stack take its new address:')} "
                  f"{', '.join(names)} (CT {member_id})")
    stale = instances.stale_stack_addresses(
        services, records,
        lambda member_id: member_tx.config_environment(instances.command('pct', 'config', str(member_id))))
    for member_id in sorted(stale):
        member_tx.log(f'CT {member_id}: rebuilt to run with the address of its frontend')
    return stale


def run(vmid, recover=False, acknowledge_external_data=False, keep_backup=None, operation='update', keep_current=False,
        pinned=None, acknowledge_snapshots=None, upgrade_database=False):
    if operation not in ('update', 'recreate'):
        raise ValueError(translate('Invalid stack operation'))
    root = instances.ROOT
    msg_info(translate('Checking the interrupted stack operation...') if recover
             else (translate('Checking the stack before recreating...') if operation == 'recreate'
                   else translate('Checking the stack before the update...')))
    with native_reads.session(log=member_tx.log), instances.locked(root, timeout=instances.OPERATION_WAIT):
        selected = instances.read(root, vmid)
        if not recover and operation == 'update':
            instances.require_updates_allowed(root, selected)
        primary_id = selected.get('stack_member', {}).get('primary_vmid', vmid)
        primary = instances.read(root, primary_id)
        _current['primary'] = primary_id
        if recover:
            journal = Path(primary['pending_stack_transaction'])
            if not journal.resolve().is_relative_to(instances.location(root, primary_id).parent.resolve()):
                raise ValueError(translate('The stack journal is outside the registry'))
            member_tx.open_log(journal.parent)
            _current['journal'] = journal
            state = json.loads(journal.read_text())
            if state.get('plan', {}).get('primary_vmid') != primary_id:
                raise ValueError(translate('The journal belongs to another stack'))
            import oci_operation_notice
            with oci_operation_notice.resumed([member['vmid'] for member in state['plan']['members']]):
                if any(mount['type'] == 'host-bind' for member in state['plan']['members']
                       for mount in member.get('deployment', {}).get('mounts', [])) and not acknowledge_external_data:
                    raise ValueError(translate('Confirm that host data is not reverted'))
                adapter = NativeAdapter(root, journal, state['plan'], acknowledge_external_data)
                if state.get('phase') not in stack_tx.TERMINAL:
                    # A lock left on a recovered member is not a change of the user.
                    adapter.release_stale_locks(state)
                    recovered = adapter.recovered_members()
                    changed = [adapter.describe(m) for m, was_changed in recovered.items() if was_changed]
                    if keep_current:
                        if (state.get('phase') not in ('recovering', 'recovery-failed')
                                or set(recovered) != set(adapter.records)):
                            raise ValueError(translate('The current state can only be kept when every member was already recovered'))
                        adapter.keep_current = True
                    elif changed:
                        # Checked before anything is stopped: the stack stays as it is.
                        raise ValueError(f"{translate('Changed in Proxmox after the recovery:')} {', '.join(changed)}. "
                                         f"{translate('Recover the stack again from the OCI management menu and keep its current state, or undo those changes.')}")
                if state.get('phase') in stack_tx.TERMINAL:
                    msg_ok(translate('The stack operation had already finished'))
                    msg_info(translate('Completing its final cleanup...'))
                    result = stack_tx.execute(journal, adapter)
                    msg_ok(translate('Final cleanup of the stack operation completed'))
                    return result
                msg_ok(translate('Interrupted stack operation found'))
                result = stack_tx.execute(journal, adapter)
                if keep_current:
                    msg_ok(translate('Stack operation closed; every member keeps its current state.'))
                elif not result.get('stop_intent'):
                    msg_ok(translate('No container of the stack was modified.'))
                else:
                    msg_ok(translate('Stack recovery completed; every member is back to its previous installation.'))
                return result
        instances.await_watchdog_start([primary_id] + [member['vmid'] for member in primary['stack']['members']])
        import oci_instance_reconcile
        import oci_stack_modify
        # Every member is checked before any record takes a change.
        for member in primary['stack']['members']:
            oci_instance_reconcile.refuse_pending(member['vmid'])
        for member in primary['stack']['members']:
            oci_stack_modify.adopt(root, member['vmid'])
        followed = follow_frontend_addresses(root, primary_id)
        primary = instances.read(root, primary_id)
        records, inventory = {}, {}
        for snapshot in primary['stack']['members']:
            member_id = snapshot['vmid']
            records[member_id] = instances.read(root, member_id)
            inventory[member_id] = instances.identity(instances.command('pct', 'config', str(member_id)))
        adapter_name = primary.get('native_stack_intent', {}).get('adapter', {}).get('name')
        if adapter_name in adapters.ADAPTERS:
            lifecycle = hook_contract_path(primary_id)
            info = lifecycle.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
                raise ValueError(translate('Unsafe dependency contract'))
            plan = adapter_plan(adapter_name, primary, records, inventory, json.loads(lifecycle.read_text()), operation)
        else:
            plan = (mixed_adapter_plan(primary, records, inventory, operation)
                    or oci_stack_plan.build(primary, records, inventory, operation))
        stack_tx.validate_plan(plan)
        if upgrade_database:
            plan['database_upgrade'] = database_upgrade.plan(primary, plan['members'])
        directory = instances.location(root, primary_id).parent / 'stack-transactions' / uuid.uuid4().hex
        private_directory(directory)
        member_tx.open_log(directory)
        journal = directory / 'transaction.json'
        _current['journal'] = journal
        adapter = NativeAdapter(root, journal, plan, acknowledge_external_data, acknowledge_snapshots)
        adapter.keep_backup_requested = bool(keep_backup)
        adapter.forced = followed
        adapter.pinned = pinned if operation == 'update' else None
        adapter.preflight()
        if upgrade_database:
            database_upgrade.preflight(adapter)
        adapter.identify_hook_contract()
        msg_ok(f"{translate('Stack checked:')} {len(plan['members'])} {translate('containers')}")
        if keep_backup:
            import oci_keep_backup
            oci_keep_backup.validate(keep_backup)
            if oci_keep_backup.dump_dir(keep_backup) is None:
                for member in plan['members']:
                    msg_info(f"{translate('Creating a backup in')} {keep_backup}: CT {member['vmid']}...")
                    oci_keep_backup.before_update(member['vmid'], keep_backup)
                msg_ok(f"{translate('Backup created in')} {keep_backup}")
            else:
                adapter.keep_backup = keep_backup
        import oci_operation_notice
        import oci_update_current
        with oci_operation_notice.operation([member['vmid'] for member in plan['members']], operation,
                                            oci_update_current.application_name(primary, primary_id), primary_id):
            result = stack_tx.execute(journal, adapter, plan)
        if result.get('no_change'):
            msg_ok(translate('The image is already up to date; nothing was changed.'))
            return result
        if upgrade_database:
            msg_ok(f"{translate('The database now runs on PostgreSQL')} {plan['database_upgrade']['to']}. "
                   f"{translate('Data kept.')}")
            return result
        msg_ok(translate('Stack recreation completed. Data kept.') if operation == 'recreate'
               else translate('Stack update completed. Data kept.'))
        return result


def failure_summary(recovering):
    """What state the stack was left in after a failure, and what to do next.
    Returns the outcome it reported."""
    journal = _current['journal']
    if journal is None or not journal.exists():
        if not recovering:
            member_tx.report_result('not-modified')
            return 'not-modified'
        return None
    try:
        state = json.loads(journal.read_text())
    except (OSError, ValueError):
        state = {}
    phase = state.get('phase')
    try:
        pending = instances.read(instances.ROOT, _current['primary']).get('pending_stack_transaction') == str(journal)
    except (OSError, ValueError, KeyError):
        pending = True
    outcome = None
    if phase == 'rolled-back':
        if state.get('stop_intent'):
            msg_warn(translate('Every member of the stack is back to its previous installation.'))
            outcome = 'restored'
        else:
            msg_warn(translate('No container of the stack was modified.'))
            outcome = 'not-modified'
    elif phase == 'committed':
        msg_warn(translate('The stack update was saved.'))
    elif phase in ('prepared', 'preparing') and not state.get('stop_intent'):
        # Still preparing: no member was stopped or changed.
        msg_warn(translate('No container of the stack was modified.'))
        outcome = 'not-modified'
    else:
        msg_warn(translate('The stack operation stopped halfway. Select the stack again in the OCI management menu to recover it.'))
        return None
    if outcome:
        member_tx.report_result(outcome)
    if pending:
        msg_warn(translate('Its final cleanup did not complete. Select the stack again in the OCI management menu to complete it.'))
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int)
    parser.add_argument('--recover', action='store_true')
    parser.add_argument('--operation', choices=['update', 'recreate'], default='update')
    parser.add_argument('--acknowledge-external-data', action='store_true')
    parser.add_argument('--acknowledge-snapshots', action='append', default=[], metavar='VMID:NAME,...')
    parser.add_argument('--keep-backup', metavar='STORAGE')
    parser.add_argument('--recovery-backend', choices=['backup', 'auto'])
    parser.add_argument('--keep-current', action='store_true',
                        help='close a recovery whose members were all restored, keeping their current state')
    parser.add_argument('--pinned', nargs=2, action='append', default=[], metavar=('VMID', 'DIGEST'))
    parser.add_argument('--pinned-release', nargs=2, action='append', default=[], metavar=('VMID', 'REFERENCE'))
    parser.add_argument('--upgrade-database', action='store_true',
                        help='move the database of the application to the next PostgreSQL major version')
    args = parser.parse_args()
    if args.upgrade_database and (args.recover or args.operation != 'update' or args.pinned):
        parser.error('--upgrade-database is an operation of its own')
    if args.recovery_backend:
        os.environ['PROXMENUX_OCI_RECOVERY'] = args.recovery_backend
    if os.geteuid() != 0:
        parser.error(translate('Root privileges on the Proxmox node are required'))
    try:
        releases = {int(member): reference for member, reference in args.pinned_release}
        pinned = {}
        for member, digest in args.pinned:
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
                raise ValueError(translate('Invalid registry digest'))
            pinned[int(member)] = (digest, releases.get(int(member)))
        result = run(args.vmid, args.recover, args.acknowledge_external_data, args.keep_backup, args.operation,
                     keep_current=args.keep_current, pinned=pinned or None,
                     acknowledge_snapshots=member_tx.acknowledged_snapshots(args.acknowledge_snapshots),
                     upgrade_database=args.upgrade_database)
        if not args.recover and isinstance(result, dict) and result.get('no_change'):
            member_tx.report_result('up-to-date')
        return 0
    except instances.UpdatesBlocked as error:
        msg_error(str(error))
        member_tx.report_result('updates-blocked')
        return 1
    except BlockingIOError as error:
        msg_error(instances.busy_reason(
            error, translate('Another OCI operation is using the registry. This operation was not started.')))
        member_tx.report_result('busy')
        return 1
    except (ValueError, RuntimeError, OSError, KeyError, subprocess.SubprocessError) as error:
        # An error that started an automatic recovery was already shown before it.
        if not getattr(error, 'oci_reported', False):
            member_tx.report_error(error, f'stack-{args.vmid}')
        # Skipped for its snapshots, or for a shared directory a person has to
        # accept, only when no member was stopped or changed.
        if failure_summary(args.recover) == 'not-modified':
            member_tx.report_skipped(error)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
