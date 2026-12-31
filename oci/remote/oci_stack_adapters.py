"""The dedicated adapters of multi-container applications, declared once.

An adapter installs a stack with its own script and translates its members for
a coordinated update. The rest of the engine asks this table instead of keeping
its own list, so a new adapter is one entry here. Everything an adapter does
not declare (resources, variables, network, the changes the user makes in
Proxmox) is handled the same way as for any other container."""
from __future__ import annotations

import oci_stack_replay as replay
from oci_installation_state import postgres_major

# A web application that answers at all is running. Any answer below 500 counts,
# as for single containers: settings a user added, such as the hosts it allows,
# may turn the plain request of this probe away with a 4xx, and that is theirs.
ANSWERS = ('import sys, urllib.error, urllib.request\n'
           'try:\n'
           '    urllib.request.urlopen("{url}", timeout=10).read(1)\n'
           'except urllib.error.HTTPError as error:\n'
           '    sys.exit(0 if error.code < 500 else 1)\n')

ADAPTERS = {
    'install_nextcloud_stack.sh': {
        'name': 'nextcloud', 'label': 'Nextcloud', 'record': replay.nextcloud_record,
        # The member the stack is opened from, the others in their start order,
        # and how the application tells it is ready after an update.
        'main_role': 'application', 'dependencies': ('database', 'cache'),
        'healthcheck': ['php', '-r',
                        '$s=json_decode(file_get_contents("http://127.0.0.1/status.php"),true);'
                        'exit(is_array($s)&&!empty($s["installed"])&&empty($s["maintenance"])'
                        '&&empty($s["needsDbUpgrade"])?0:1);'],
        'menu_ready': replay.nextcloud_menu_ready, 'prerequisites': replay.nextcloud_prerequisites,
        # The paths its application container keeps its own data in.
        'application_paths': ('/var/www/html',),
    },
    'install_paperless_stack.sh': {
        'name': 'paperless', 'label': 'Paperless', 'record': replay.paperless_record,
        'main_role': 'application', 'dependencies': ('database', 'broker'),
        'healthcheck': ['python3', '-c', ANSWERS.format(url='http://127.0.0.1:8000/')],
        'menu_ready': replay.paperless_menu_ready, 'prerequisites': replay.paperless_prerequisites,
        'application_paths': ('/usr/src/paperless/data', '/usr/src/paperless/media',
                              '/usr/src/paperless/consume', '/usr/src/paperless/export'),
    },
    'install_tandoor_stack.sh': {
        'name': 'tandoor', 'label': 'Tandoor', 'record': replay.tandoor_record,
        'main_role': 'application', 'dependencies': ('database',),
        'healthcheck': ['python3', '-c', ANSWERS.format(url='http://127.0.0.1/')],
        'menu_ready': replay.tandoor_menu_ready, 'prerequisites': replay.tandoor_prerequisites,
        'application_paths': ('/opt/recipes/mediafiles', '/opt/recipes/staticfiles'),
    },
    'install_immich_stack.sh': {
        'name': 'immich', 'label': 'Immich', 'record': replay.immich_record,
        'main_role': 'server', 'dependencies': ('database', 'valkey', 'machine-learning'),
        'healthcheck': ['node', '-e',
                        'fetch("http://127.0.0.1:2283/api/server/ping").then(r=>{if(!r.ok)process.exit(1)})'
                        '.catch(()=>process.exit(1))'],
        'menu_ready': replay.immich_menu_ready, 'prerequisites': replay.immich_prerequisites,
        'application_paths': ('/data',),
        # Values kept in step with a resource of the same container, by role:
        # the server sizes its workers with CPU_CORES.
        'derived': {'server': {'CPU_CORES': 'cores'}},
        # A new version can rebuild the indexes of its database before it
        # answers, for longer than any other start in a large library.
        'start_timeout': 3600,
        # The move of its database to a newer PostgreSQL, a separate action:
        # the image that converts the data and the one that runs it, the
        # oldest release of the application that supports the new version and
        # how it tells its own, and the extensions that cannot be carried or
        # that the application creates again when it starts.
        'database_upgrade': {
            'role': 'database', 'from': '14', 'to': '19',
            'image': 'ghcr.io/immich-app/postgres:19-vectorchord1.5.0',
            'tool': 'ghcr.io/immich-app/postgres:19-vectorchord1.5.0-upgrade',
            'mount': '/var/lib/postgresql/data', 'data': '/var/lib/postgresql/data/pgdata',
            'application_minimum': [4, 0, 1],
            'application_version': ['node', '-e',
                                    'fetch("http://127.0.0.1:2283/api/server/version").then(r=>r.json())'
                                    '.then(v=>console.log(JSON.stringify([v.major,v.minor,v.patch])))'
                                    '.catch(()=>process.exit(1))'],
            'unsupported_extensions': ['vectors'], 'recreated_extensions': ['vchord']},
    },
}

# The mark a coordinated plan carries for the adapter that translates it.
REPLAY_FLAGS = tuple(f"{adapter['name']}_replay" for adapter in ADAPTERS.values())


def converters():
    """The translation of a member, by adapter script."""
    return {script: adapter['record'] for script, adapter in ADAPTERS.items()}


def legacy_members(records):
    """The members of a stack an earlier update left in the layout of its
    installer, with the adapter that translates them, or None. That update
    replaced only the members with a new image; the others are translated and
    rebuilt with the next one."""
    legacy = {vmid: record for vmid, record in records.items()
              if record.get('deployment', {}).get('rootfs_adaptation_replay_required')}
    scripts = {(record['deployment'].get('replay_profile') or {}).get('adapter') for record in legacy.values()}
    if not legacy or len(legacy) == len(records) or len(scripts) != 1:
        return None
    adapter = ADAPTERS.get(scripts.pop())
    return (adapter, legacy) if adapter else None


def mixed_ready(primary):
    """Whether the members an earlier update left behind can be translated."""
    found = legacy_members({member.get('vmid'): member for member in primary.get('stack', {}).get('members', [])})
    if not found:
        return False
    adapter, legacy = found
    try:
        for record in legacy.values():
            adapter['record'](record)
    except (ValueError, KeyError, TypeError, RuntimeError, OSError):
        return False
    return True


def menu_ready(primary):
    """Whether one of the adapters can update this stack from the menu."""
    return any(adapter['menu_ready'](primary) for adapter in ADAPTERS.values()) or mixed_ready(primary)


def flagged(plan):
    """The adapter whose mark a coordinated plan carries, or None."""
    return next((adapter for adapter in ADAPTERS.values() if plan.get(f"{adapter['name']}_replay")), None)


def derived(script, role):
    """The variables an adapter derives from the resources of a member."""
    return ADAPTERS.get(script, {}).get('derived', {}).get(role, {})


def application_paths(script):
    """The paths the application container of an adapter keeps its own data in."""
    return ADAPTERS.get(script, {}).get('application_paths')


def declared(primary, key):
    """What the adapter of an installed application declares, or None."""
    name = ((primary.get('native_stack_intent') or {}).get('adapter') or {}).get('name')
    if name is None:
        # A stack already rebuilt keeps its adapter in each member.
        for member in (primary.get('stack') or {}).get('members') or []:
            name = name or ((member.get('deployment') or {}).get('replay_profile') or {}).get('adapter')
    return (ADAPTERS.get(name) or {}).get(key)


def declared_database_upgrade(primary):
    """The database upgrade the adapter of an application declares, or None."""
    return declared(primary, 'database_upgrade')


def member_role(record):
    deployment = record.get('deployment') or {}
    return (deployment.get('replay_profile') or deployment.get('rootfs_replay') or {}).get('role')


def database_member(primary, records):
    """The declaration of an application and the record of its database."""
    upgrade = declared_database_upgrade(primary)
    if not upgrade:
        return None, None
    found = [record for record in records if member_role(record) == upgrade['role']]
    return (upgrade, found[0]) if len(found) == 1 else (None, None)


def offered_database_upgrade(primary, records):
    """The major versions (from, to) an application can move between, or
    None. It only reads the records: the full checks come before the start."""
    upgrade, database = database_member(primary, records)
    if not upgrade or postgres_major((database.get('observed') or {}).get('image')) != upgrade['from']:
        return None
    return upgrade['from'], upgrade['to']
