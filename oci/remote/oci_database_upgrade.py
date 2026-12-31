#!/usr/bin/env python3
"""Move the PostgreSQL database of an application to a newer major version.

The data of one major version does not start on another, so an update never
changes it: it is a separate action a person starts. It runs as an update of
the application, with its backups and its recovery: once every container is
stopped and backed up, a temporary container made from the upgrade image the
project publishes converts the data in its own volume, and the database
container is then rebuilt with the normal image of the new version.

The upgrade leaves the previous data next to the new one. It is deleted with
another action, once the application was checked."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import oci_instances as instances
import oci_instance_transaction as member_tx
import oci_mount_lock
import oci_work_backup as work_backup
from oci_installation_state import parse_config, postgres_major
from oci_stack_adapters import database_member, declared_database_upgrade
from oci_ui import msg_error, msg_info, msg_ok, msg_progress, translate

GIB = 1024 ** 3
# The new cluster is written next to the previous one.
ROOM_FACTOR, ROOM_MARGIN = 1.2, 2 * GIB
# Starting the application on the new version rebuilds its search indexes.
START_TIMEOUT = 3600
UPGRADE_TIMEOUT = 6 * 3600
READY_TIMEOUT = 600
STOP_TIMEOUT = 300
USE = 'database-upgrade-use.json'
FILESYSTEMS = {'ext2/ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs'}
DATABASES = 'select datname from pg_database where datallowconn order by 1'
# The exact rows of every table that does not belong to an extension.
COUNTS = ("select n.nspname||'.'||c.relname||' '||(xpath('/row/c/text()',query_to_xml("
          "format('select count(*) as c from %I.%I',n.nspname,c.relname),false,true,'')))[1]::text "
          "from pg_class c join pg_namespace n on n.oid=c.relnamespace "
          "where c.relkind='r' and n.nspname not in ('pg_catalog','information_schema') "
          "and not exists (select 1 from pg_depend d where d.classid='pg_class'::regclass "
          "and d.objid=c.oid and d.deptype='e') order by 1")
# Columns whose type belongs to an extension the upgrade cannot carry.
COLUMNS_OF = ("select count(*) from pg_attribute a join pg_class c on c.oid=a.attrelid "
              "join pg_depend d on d.classid='pg_type'::regclass and d.objid=a.atttypid and d.deptype='e' "
              "join pg_extension e on e.oid=d.refobjid where e.extname='{}' and a.attnum>0 "
              "and not a.attisdropped and c.relkind in ('r','m','p')")


def old_copy(upgrade):
    return f"{upgrade['data']}/{upgrade['from']}.bak"


def plan(primary, members):
    """What an operation needs to know about the upgrade it makes."""
    upgrade, database = database_member(primary, members)
    if not upgrade or postgres_major(database['observed'].get('image')) != upgrade['from']:
        raise ValueError(translate('This application has no database upgrade available.'))
    return dict(copy.deepcopy(upgrade), vmid=database['vmid'])


def transition(upgrade):
    return upgrade['from'], upgrade['to']


def inside(vmid, *command):
    return member_tx.run('pct', 'exec', str(vmid), '--', *command).decode(errors='replace').strip()


def sql(vmid, user, database, query):
    return inside(vmid, 'psql', '-X', '-At', '-v', 'ON_ERROR_STOP=1', '-U', user, '-d', database, '-c', query)


def row_counts(vmid, user):
    """The rows of every table, by database."""
    return {name: sql(vmid, user, name, COUNTS).splitlines()
            for name in sql(vmid, user, 'postgres', DATABASES).splitlines()}


def fail(message, detail=''):
    raise ValueError(f"{message} {detail}".strip())


def preflight(adapter):
    """Every condition of the upgrade, read while the application runs and
    before anything is prepared."""
    upgrade = adapter.database_upgrade()
    vmid, primary = upgrade['vmid'], adapter.plan['primary_vmid']
    if not all(adapter.is_running(member) for member in adapter.records):
        fail(translate('Start the application before upgrading its database; it is checked first while it runs.'))
    config = member_tx.owned(vmid, adapter.records[vmid]['installation_id'])
    settings = parse_config(config)
    environment = member_tx.config_environment(config)
    if settings.get('unprivileged') != '1':
        fail(translate('The database container is privileged; the upgrade is not available.'))
    if environment.get('PGDATA') != upgrade['data']:
        fail(translate('The database is not in the directory the application was installed with; the upgrade is not available.'))
    mount = member_tx.mounts(config).get(upgrade['mount'])
    if not mount or mount['volume'].startswith('/') or mount.get('backup') != '1' or mount.get('ro') == '1':
        fail(translate('The volume of the database must be managed by Proxmox and included in its backups.'))
    user, database = environment.get('POSTGRES_USER', 'postgres'), environment.get('POSTGRES_DB', 'postgres')
    try:
        version = json.loads(inside(primary, *upgrade['application_version']))
        version = [int(part) for part in version]
    except (RuntimeError, ValueError, TypeError) as error:
        raise ValueError(translate('The version of the application could not be read; check that it works before upgrading its database.')) from error
    if version < list(upgrade['application_minimum']):
        fail(translate('Update the application first and check that it works. The upgrade of its database needs at least version'),
             '.'.join(map(str, upgrade['application_minimum'])) + f" ({translate('installed:')} {'.'.join(map(str, version))})")
    if inside(vmid, 'cat', f"{upgrade['data']}/PG_VERSION") != upgrade['from']:
        fail(translate('The data of the database is not of the version its image has; the upgrade is not available.'))
    entries = set(inside(vmid, 'ls', '-A', upgrade['data']).splitlines())
    for name in (upgrade['to'], f"{upgrade['from']}.bak"):
        if name in entries:
            fail(translate('The volume of the database already holds the result of another upgrade; review it before trying again:'),
                 f"CT {vmid} {upgrade['data']}/{name}")
    kind = inside(vmid, 'stat', '-f', '-c', '%T', upgrade['data'])
    if kind not in FILESYSTEMS and environment.get('IGNORE_DATABASE_FSTYPE', '').lower() != 'true':
        fail(translate('The new version of the database does not accept the file system of its volume:'), kind)
    for name in sql(vmid, user, 'postgres', DATABASES).splitlines():
        for extension in upgrade['unsupported_extensions']:
            if sql(vmid, user, name, COLUMNS_OF.format(extension)) != '0':
                fail(translate('The database still uses an extension the new version does not have:'), f'{extension} ({name})')
    needed, free = room(vmid, upgrade)
    if free < needed:
        fail(translate('There is not enough free space in the volume of the database for the upgrade. Enlarge it in Proxmox and try again; the application was not modified.'),
             f"CT {vmid} {mount['key']}. {translate('Needed:')} {work_backup.gib(needed)}. {translate('Free:')} {work_backup.gib(free)}.")
    return user, database


def room(vmid, upgrade):
    """The free space the upgrade needs in the volume, and what it has."""
    used = int(inside(vmid, 'du', '-sxB1', upgrade['data']).split()[0])
    free = int(inside(vmid, 'df', '-B1', '--output=avail', upgrade['data']).splitlines()[-1])
    return int(used * ROOM_FACTOR) + ROOM_MARGIN, free


def growth(adapter):
    """What the upgrade writes, by storage: {storage: bytes}."""
    upgrade = adapter.database_upgrade()
    config = member_tx.run('pct', 'config', str(upgrade['vmid']))
    needed, _ = room(upgrade['vmid'], upgrade)
    return {member_tx.mounts(config)[upgrade['mount']]['volume'].split(':', 1)[0]: needed}


def note_use(adapter, vmid):
    """The data in use in the volumes before the upgrade writes its copy: it
    is what the backup holds and what a restore writes."""
    try:
        used = member_tx.volumes_in_use(vmid)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        member_tx.log(f'database upgrade: data in use not read: {error}')
        return
    instances.write(adapter.journal.parent / USE, used)


def noted_use(adapter):
    try:
        return json.loads((adapter.journal.parent / USE).read_text())
    except (OSError, ValueError):
        return None


def variables(config, upgrade):
    """The variables of the temporary container: those of the database, with
    where its data is and where the upgraded data goes."""
    values = {name: value for name, value in member_tx.config_environment(config).items()
              if name.startswith('POSTGRES_') or name in ('DB_STORAGE_TYPE', 'IGNORE_DATABASE_FSTYPE')}
    values.update(PGDATAOLD=upgrade['data'], PGDATA=f"{upgrade['data']}/{upgrade['to']}")
    return values


def directives(config, upgrade, log):
    lines = [f'lxc.environment.runtime: {name}={value}' for name, value in variables(config, upgrade).items()]
    return [*lines, 'lxc.signal.halt: SIGINT', f'lxc.console.logfile: {log}']


def create(adapter, vmid, marker, archive):
    """The temporary container, created and never started while the
    application still runs. It has no network."""
    upgrade = adapter.database_upgrade()
    record = adapter.records[upgrade['vmid']]
    config = member_tx.owned(upgrade['vmid'], record['installation_id'])
    settings, root = parse_config(config), record['deployment']['rootfs']
    options = ['--rootfs', f"{root['storage']}:{max(int(root['size_gb']), 8)}", '--hostname', 'oci-database-upgrade',
               '--ostype', 'unmanaged', '--unprivileged', '1', '--features', 'nesting=1', '--onboot', '0',
               '--memory', settings.get('memory', '2048'), '--swap', settings.get('swap', '512'),
               '--description', marker]
    if settings.get('cores'):
        options += ['--cores', settings['cores']]
    adapter.import_container(vmid, archive, options)
    member_tx.owned(vmid, marker)
    path = Path(f'/etc/pve/lxc/{int(vmid)}.conf')
    path.write_text(path.read_text().rstrip('\n') + '\n'
                    + '\n'.join(directives(config, upgrade, adapter.journal.parent / 'database-upgrade.log')) + '\n')


def tail(log, lines=15):
    try:
        text = Path(log).read_text(errors='replace')
    except OSError:
        return []
    return [re.sub(r'\x1b\[[0-9;]*m', '', line).strip() for line in text.splitlines() if line.strip()][-lines:]


def convert(adapter, vmid):
    """Run the temporary container on the volume of the stopped database until
    the new version answers with the same data. The volume always belongs to
    the database container, so its backup restores it as any other."""
    upgrade = adapter.database_upgrade()
    database, log = upgrade['vmid'], adapter.journal.parent / 'database-upgrade.log'
    config = member_tx.owned(database, adapter.records[database]['installation_id'])
    user = member_tx.config_environment(config).get('POSTGRES_USER', 'postgres')
    done = f"Major upgrade {upgrade['from']} -> {upgrade['to']} complete"
    source = f"{oci_mount_lock.rootfs(database)}{upgrade['mount']}"
    note_use(adapter, database)
    member_tx.run('pct', 'mount', str(database))
    try:
        if not os.path.ismount(source):
            fail(translate('The volume of the database could not be mounted.'))
        member_tx.run('pct', 'set', str(vmid), '--mp0', f"{source},mp={upgrade['mount']}")
        started = time.monotonic()
        member_tx.run('pct', 'start', str(vmid))
        while True:
            running, lines = adapter.is_running(vmid), tail(log, 400)
            if any(done in line for line in lines):
                break
            elapsed = int(time.monotonic() - started)
            # A server that answers without having converted anything never will.
            if (not running or elapsed > UPGRADE_TIMEOUT
                    or any('ready to accept connections' in line for line in lines)):
                report(log)
                fail(translate('The upgrade of the database did not finish:'), ' '.join(tail(log, 1)))
            msg_progress(f"{translate('Upgrading the database to PostgreSQL')} {upgrade['to']}... {elapsed}s")
            time.sleep(1)
        deadline = time.monotonic() + READY_TIMEOUT
        while not adapter.exec_ready(vmid, ['pg_isready', '-q', '-U', user], min(deadline, time.monotonic() + 20)):
            if not adapter.is_running(vmid) or time.monotonic() > deadline:
                report(log)
                fail(translate('The upgraded database does not start.'), ' '.join(tail(log, 1)))
            time.sleep(2)
        report(log)
        check_data(adapter, vmid, user)
        member_tx.stop(vmid, STOP_TIMEOUT, 'handles')
    finally:
        release(adapter, vmid)


def report(log):
    for line in tail(log, 60):
        member_tx.log(f'database upgrade: {line}')


def check_data(adapter, vmid, user):
    """The upgraded data has every table with the rows it had."""
    upgrade = adapter.database_upgrade()
    if inside(vmid, 'cat', f"{upgrade['data']}/{upgrade['to']}/PG_VERSION") != upgrade['to']:
        fail(translate('The upgraded database is not of the expected version.'))
    before, after = adapter.rows_before, row_counts(vmid, user)
    if not before or before != after:
        for name in sorted(set(before or {}) | set(after)):
            changed = set((before or {}).get(name, [])) ^ set(after.get(name, []))
            member_tx.log(f"database upgrade: {name}: {', '.join(sorted(changed)[:20]) or 'same rows'}")
        fail(translate('The upgraded database does not have the same data as the previous one.'))
    member_tx.log('database upgrade: same rows in ' + ', '.join(f'{name} ({len(rows)} tables)' for name, rows in after.items()))


def release(adapter, vmid):
    """Leave the volume free: the temporary container stopped and without it,
    and the database container unmounted."""
    if adapter.is_running(vmid):
        member_tx.run('pct', 'stop', str(vmid))
    if 'mp0' in parse_config(member_tx.run('pct', 'config', str(vmid))):
        member_tx.run('pct', 'set', str(vmid), '--delete', 'mp0')
    release_database(adapter)


def release_database(adapter):
    database = adapter.database_upgrade()['vmid']
    if oci_mount_lock.lock_of(database) == 'mounted':
        oci_mount_lock.release(database, member_tx.run)


def check_result(adapter):
    """The application works on the new version: its database runs it and has
    again the extensions the upgrade had to take away."""
    upgrade = adapter.database_upgrade()
    vmid = upgrade['vmid']
    environment = member_tx.config_environment(member_tx.owned(vmid, adapter.records[vmid]['installation_id']))
    user, database = environment.get('POSTGRES_USER', 'postgres'), environment.get('POSTGRES_DB', 'postgres')
    if sql(vmid, user, database, 'show server_version_num')[:-4] != upgrade['to']:
        fail(translate('The upgraded database is not of the expected version.'))
    present = sql(vmid, user, database, 'select extname from pg_extension').splitlines()
    missing = [name for name in upgrade['recreated_extensions'] if name not in present]
    if missing:
        fail(translate('The application did not create again the extensions of its database:'), ', '.join(missing))


def previous_copy(root, primary_id):
    """The data the upgrade left aside: (container, path, bytes), or None.
    Only a running database can tell."""
    primary = instances.read(root, primary_id)
    if not declared_database_upgrade(primary):
        return None
    try:
        # A member deleted in Proxmox has no record any more.
        records = [instances.read(root, member['vmid']) for member in (primary.get('stack') or {}).get('members') or []]
        upgrade, database = database_member(primary, records)
        if not upgrade or postgres_major((database.get('observed') or {}).get('image')) != upgrade['to']:
            return None
        vmid, path = database['vmid'], old_copy(upgrade)
        member_tx.owned(vmid, database['installation_id'])
        if inside(vmid, 'cat', f"{upgrade['data']}/{upgrade['to']}/PG_VERSION") != upgrade['to']:
            return None
        return vmid, path, int(inside(vmid, 'du', '-sxB1', path).split()[0])
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        return None


def delete_previous(root, primary_id):
    with instances.locked(root):
        primary = instances.read(root, primary_id)
        for member in primary['stack']['members']:
            record = instances.read(root, member['vmid'])
            if (record.get('status') != 'installed' or record.get('pending_transaction')
                    or record.get('pending_stack_transaction')):
                raise ValueError(translate('The container has an operation pending; finish or recover it first'))
        found = previous_copy(root, primary_id)
        if not found:
            fail(translate('There is no previous copy of the database, or its container is stopped.'))
        vmid, path, size = found
        msg_info(translate('Deleting the previous copy of the database...'))
        inside(vmid, 'rm', '-rf', '--', path)
        msg_ok(f"{translate('Previous copy of the database deleted:')} {work_backup.gib(size)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vmid', type=int, help=translate('main container of the application'))
    parser.add_argument('--delete-previous', action='store_true', required=True)
    parser.add_argument('--root', type=Path, default=instances.ROOT)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error(translate('Root privileges are required'))
    try:
        delete_previous(args.root, args.vmid)
    except BlockingIOError as error:
        msg_error(instances.busy_reason(
            error, translate('Another OCI operation is using the instance registry. Wait for it to finish.')))
        return 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        msg_error(str(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
