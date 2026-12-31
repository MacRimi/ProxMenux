"""Conservative recreation editor: preserve saved state and add data routes."""
import copy
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath

from .i18n import N_, translate
from .ui import BacktrackUI, RestartWizard, UserCancelled


def positive_integer(ui, prompt, value, minimum=1):
    result = int(ui.ask(prompt, str(value)))
    if result < minimum:
        raise ValueError(f"{prompt}: {translate('minimum')} {minimum}")
    return result


def absolute_path(value):
    if (not value.startswith('/') or value == '/' or str(PurePosixPath(value)) != value
            or '..' in PurePosixPath(value).parts or any(c.isspace() or c == ',' for c in value)):
        raise ValueError(translate('The path must be absolute and normalized'))
    return value


def edit_network(deployment, ui):
    from . import network as access
    from .installer import ask_bridge
    network = deployment['network']
    bridge = ask_bridge(ui, translate('Access bridge'), network['bridge'])
    ipv4, gateway = access.ask_ipv4(ui, bridge, network.get('ipv4'), network.get('gateway'))
    vlan_tag = access.ask_vlan_tag(ui, network.get('vlan_tag'))
    network.update(bridge=bridge, ipv4=ipv4, gateway=gateway)
    network.pop('vlan_tag', None)
    if vlan_tag:
        network['vlan_tag'] = vlan_tag


def add_soc_gpu_profile(template):
    """A Selkies application recorded before its recipe had the profile for
    the GPU of a SoC gets it on a host with one, also in the images that allow
    VA-API, the other profile that renders through Mesa."""
    installer = template.get('proxmox', {}).get('installer_profile', {})
    hardware = installer.get('hardware_acceleration')
    if (not installer.get('selkies') or not hardware
            or any(item.get('id') == 'render' for item in hardware.get('profiles', []))):
        return
    from . import host
    if not host.soc_gpus():
        return
    from .gpu import add_selkies_soc_profile
    add_selkies_soc_profile(hardware)
    for choice in (installer.get('image_choices') or {}).get('choices', []):
        allowed = choice.get('hardware_profiles')
        if isinstance(allowed, list) and 'vaapi' in allowed and 'render' not in allowed:
            allowed.append('render')


RENDER_NODE = re.compile(r'/dev/dri/renderD[0-9]+')


def _keep_added_settings(devices, added):
    """A node added in Proxmox keeps the permissions it was given there."""
    before = {d['host_path']: d for d in added if d.get('host_path')}
    for device in devices:
        old = before.get(device.get('host_path'), {})
        device.update({key: old[key] for key in ('uid', 'mode', 'deny_write', 'container_gid')
                       if old.get(key) and (key, old[key]) != ('mode', '0660')})


def edit_acceleration(candidate, ui, confirm=True):
    from . import host
    from .installer import configure_acceleration, drm_nodes
    deployment = candidate['deployment']
    template = candidate.get('template', {})
    add_soc_gpu_profile(template)
    from .image_choice import restrict
    installer = restrict(template.get('proxmox', {}).get('installer_profile', {}), template)
    hardware = installer.get('hardware_acceleration')
    if not hardware or (confirm and not ui.confirm(translate('Change GPU acceleration?'), False)):
        return
    profiles = hardware.get('profiles', [])
    reference = template.get('container_contract', {}).get('image', {}).get('reference', '')
    linuxserver = reference.split(':')[0].startswith(('lscr.io/linuxserver/', 'linuxserver/', 'docker.io/linuxserver/'))
    if not linuxserver and any(e.get('name') == 'DOCKER_MODS' for p in profiles for e in p.get('environment', [])):
        raise ValueError(translate('Docker Mods are only offered for compatible LinuxServer images'))
    owned_ids = {d['id'] for p in profiles for d in p.get('device_requests', [])}
    multi_node_ids = {d['id'] for p in profiles for d in p.get('device_requests', [])
                      if d.get('select_render_nodes')}
    for device in deployment.get('devices', []):
        base, _, suffix = device.get('id', '').rpartition('-')
        if base in multi_node_ids and suffix.isdecimal():
            owned_ids.add(device['id'])
    owned_configs = {c['id'] for p in profiles for c in p.get('post_start_configurations', [])}
    old_profile = next((p for p in profiles if p['id'] == deployment.get('hardware_profile')), {})
    environment = copy.deepcopy(deployment.get('environment', []))
    for old in old_profile.get('environment', []):
        if old['name'] != 'DOCKER_MODS':
            environment = [e for e in environment if not (e['name'] == old['name'] and str(e['value']) == str(old['value']))]
    owned_names = set(old_profile.get('environment_from_devices', {}))
    owned_names.update(e['name'] for d in old_profile.get('device_requests', []) for e in d.get('environment', []))
    environment = [e for e in environment if e['name'] not in owned_names]
    mods = next((e for e in environment if e['name'] == 'DOCKER_MODS'), None)
    custom_mods = []
    if mods:
        official_mods = {str(e['value']) for p in profiles for e in p.get('environment', []) if e['name'] == 'DOCKER_MODS'}
        custom_mods = [m for m in str(mods['value']).split('|') if m and m not in official_mods]
        environment = [e for e in environment if e['name'] != 'DOCKER_MODS']
    profile = copy.deepcopy(installer)
    profile['optional_devices'] = []
    profile['device_requests'] = []
    profile['hardware_acceleration']['default'] = deployment.get('hardware_profile') or hardware.get('default')
    # The profile in use stays chosen; detecting the GPU is for installations.
    profile['hardware_acceleration'].pop('preselect_detected', None)
    found = host.gpus()
    current = deployment.get('devices', [])
    # The nodes of the recipe first: they are what a recipe with one GPU proposes.
    attached_nodes = [d['host_path'] for d in sorted(current, key=lambda d: d.get('id') not in owned_ids)
                      if RENDER_NODE.fullmatch(str(d.get('host_path') or ''))]
    devices, selected, configurations, environment = configure_acceleration(
        profile, environment, deployment.get('security', {}).get('unprivileged', True), ui,
        found=found, attached_nodes=attached_nodes)
    added = [d for d in current if d.get('id') not in owned_ids]
    _keep_added_settings(devices, added)
    # A GPU added in Proxmox or by hand is part of the list of GPUs: one left
    # out of it goes, and one that stays is not attached twice.
    new_profile = next((p for p in profiles if p['id'] == selected), {})
    replaced = {d['host_path'] for d in devices if d.get('host_path')}
    for request in (*old_profile.get('device_requests', []), *new_profile.get('device_requests', [])):
        if request.get('select_render_nodes'):
            replaced |= set(drm_nodes(request, found)) | {n for n in attached_nodes if not os.path.exists(n)}
    new_mods = next((e for e in environment if e['name'] == 'DOCKER_MODS'), None)
    if custom_mods:
        if new_mods:
            new_mods['value'] = '|'.join(dict.fromkeys(custom_mods + str(new_mods['value']).split('|')))
        else:
            environment.append(dict(mods, value='|'.join(custom_mods)))
    if any(d.get('kind') == 'nvidia-runtime' for d in devices):
        added = [d for d in added if d.get('kind') != 'nvidia-runtime']
        # The cards taken out in Proxmox stay out, unless none was left.
        removed = next((d['removed_cards'] for d in current if d.get('removed_cards')), None)
        if isinstance(removed, list):
            for device in devices:
                if device.get('kind') == 'nvidia-runtime':
                    device['removed_cards'] = removed
    deployment['devices'] = [d for d in added if d.get('host_path') not in replaced] + devices
    from .gpu import apply_profile_image
    apply_profile_image(template, selected)
    deployment['hardware_profile'] = selected
    deployment['environment'] = environment
    deployment['post_start_configurations'] = [c for c in deployment.get('post_start_configurations', []) if c.get('id') not in owned_configs] + configurations
    deployment['device_permissions'] = installer.get('device_permissions') if deployment['devices'] else None


VARIABLE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
# A secret is shown as this in the editor of variables; left as it is, the
# variable keeps its value.
KEPT_SECRET = '<unchanged>'


def _shown_value(value):
    """A value as one line of the editor: quoted when spaces around it or a
    quote at its start would otherwise be lost."""
    value = str(value)
    if value != value.strip() or value[:1] in ('"', "'"):
        return json.dumps(value, ensure_ascii=False)
    return value


def environment_text(environment, contract=()):
    """The variables as NAME=value lines, secrets hidden, followed by the
    optional variables of the recipe that are not set, commented out."""
    lines = [f"# {translate('One variable per line: NAME=value. Lines that start with # are ignored.')}",
             f"# {translate('Delete a line to remove its variable. A secret shows as <unchanged>: leave it to keep its value.')}",
             '']
    visible = {item['name'] for item in contract if item.get('mask_input') is False}
    for item in environment:
        name = item['name']
        hidden = item.get('sensitive') and name not in visible
        value = KEPT_SECRET if hidden else _shown_value(item.get('value', ''))
        lines.append(f'{name}={value}')
    names = {item['name'] for item in environment}
    unset = [item for item in contract
             if item['name'] not in names and not item.get('container_address') and item.get('prompt_user', True)]
    if unset:
        lines += ['', f"# {translate('Other variables of the application, not set. Remove the # to set one:')}"]
        lines += [f"# {item['name']}={_shown_value(item.get('example') or '')}" for item in unset]
    return '\n'.join(lines) + '\n'


def parse_environment_text(text):
    """NAME=value lines, as in an .env file, into {name: value}. Values are
    taken literally: nothing is expanded or executed."""
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        raw = line.strip()
        if not raw or raw.startswith('#'):
            continue
        if raw.startswith('export '):
            raw = raw[7:].lstrip()
        name, separator, value = raw.partition('=')
        name, value = name.strip(), value.strip()
        if not separator or not VARIABLE_NAME.fullmatch(name):
            raise ValueError(translate('Line {number}: write each variable as NAME=value.').format(number=number))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            try:
                value = json.loads(value) if value[0] == '"' else value[1:-1]
            except ValueError:
                value = value[1:-1]
        if name in values:
            raise ValueError(translate('Line {number}: {name} is set twice.').format(number=number, name=name))
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError(translate('Line {number}: the value contains an unsupported character.').format(
                number=number))
        values[name] = value
    return values


def apply_environment_text(environment, values, required=(), contract=()):
    """The variables after the editor: changed and kept in their order, new
    ones added and the lines deleted removed."""
    old = {item['name']: item for item in environment}
    for name, value in values.items():
        if value == KEPT_SECRET and not old.get(name, {}).get('sensitive'):
            raise ValueError(translate('{name}: <unchanged> only keeps the value of a secret already set.').format(
                name=name))
    removed = [name for name in old if name not in values and name in required]
    if removed:
        raise ValueError(translate('The application needs these variables, they cannot be removed: {names}').format(
            names=', '.join(removed)))
    from .converter import SENSITIVE_NAME
    result = [item if values[item['name']] == KEPT_SECRET else dict(item, value=values[item['name']])
              for item in environment if item['name'] in values]
    declared_secrets = {item['name'] for item in contract if item.get('sensitive')}
    result += [{'name': name, 'value': value, 'sensitive': name in declared_secrets or bool(SENSITIVE_NAME.search(name))}
               for name, value in values.items() if name not in old]
    return result


def edit_environment_text(environment, ui, contract=()):
    """All the variables at once in an editor, where lines can be pasted. A
    mistake is shown and the editor opens again with the text as it was left."""
    required = {item['name'] for item in contract if item.get('required')}
    text = environment_text(environment, contract)
    while True:
        text = ui.edit_text(text, translate('Environment variables'))
        try:
            return apply_environment_text(environment, parse_environment_text(text), required, contract)
        except ValueError as error:
            ui.message(f"{error}\n\n{translate('Correct it in the editor.')}", translate('Environment variables'))


def edit_environment(deployment, ui, contract=()):
    environment = deployment.setdefault('environment', [])
    how = ui.choose(translate('How to change the variables'),
                    [('editor', translate('Edit all the variables as text (paste NAME=value lines)')),
                     ('one', translate('Change or add one variable'))], 'editor', show_tags=False)
    if how is None:
        raise UserCancelled(translate('Environment variables'))
    if how == 'editor':
        deployment['environment'] = edit_environment_text(environment, ui, contract)
        return
    declared = {item['name']: item for item in contract}
    while ui.confirm(translate('Change or add an environment variable?'), False):
        name = ui.ask(translate('Variable name'))
        if not VARIABLE_NAME.fullmatch(name):
            raise ValueError(translate('Invalid variable name'))
        matches = [e for e in environment if e['name'] == name]
        if len(matches) > 1:
            raise ValueError(translate('Duplicate variable in the contract; review it before editing'))
        old = matches[0] if matches else None
        definition = declared.get(name, {})
        sensitive = bool((old or {}).get('sensitive') or definition.get('sensitive'))
        if not sensitive:
            sensitive = ui.confirm(translate('Is the value a password or secret?'), True)
        masked = sensitive and definition.get('mask_input', True)
        value = ui.password(f"{translate('New value for')} {name}") if masked else ui.ask(
            f"{translate('Value for')} {name}", old.get('value', '') if old else '', required=False)
        if '\x00' in value:
            raise ValueError(translate('The value contains an unsupported character'))
        item = dict(old or {}, name=name, value=value, sensitive=sensitive)
        if old:
            environment[environment.index(old)] = item
        else:
            environment.append(item)


# Host paths a recipe mounts as they are, such as /dev or /proc for a host
# monitor, and single files are not offered for editing.
SYSTEM_PATHS = ('/dev/', '/proc/', '/sys/', '/run/', '/var/run/')


def editable_paths(deployment):
    """The mounts the editor of paths shows: volumes and host directories."""
    return [m for m in deployment.get('mounts', [])
            if m['type'] == 'managed-volume'
            or (m['type'] == 'host-bind' and not str(m.get('source', '')).startswith(SYSTEM_PATHS)
                and not os.path.isfile(m.get('source', '')))]


def apply_path_changes(deployment, changes):
    """Take the result of the editor of paths into the deployment. A new host
    directory of an existing path is created when it does not exist."""
    mounts = [m for m in deployment.get('mounts', []) if m['container_path'] not in changes['remove']]
    for mount in mounts:
        change = changes['change'].get(mount['container_path'], {})
        if 'source' in change:
            mount['source'] = change['source']
            mount['create_if_missing'] = True
            # An access rule belongs to the directory it was added to.
            mount.pop('grant_access', None)
        if 'read_only' in change:
            mount['read_only'] = change['read_only']
    deployment['mounts'] = mounts + changes['add']


def modification_options(candidate, config=None):
    """Only offer supported settings; never put environment values in the menu."""
    deployment = candidate['deployment']
    resources = deployment['resources']
    profile = candidate.get('template', {}).get('proxmox', {}).get('installer_profile', {})
    network = deployment.get('network', {})
    address = network.get('ipv4', 'dhcp')

    def row(label, value):
        return f"{label:<26} {value}"

    options = [
        ('cores', row(translate('CPU cores'), resources['cores'])),
        ('memory', row(translate('RAM in MiB'), resources['memory_mb'])),
        ('network', row(translate('Network'),
                        f"{network.get('bridge', '-')} · {'DHCP' if address == 'dhcp' else address}"
                        + (f" · VLAN {network['vlan_tag']}" if network.get('vlan_tag') else ''))),
    ]
    from . import extra_network
    if extra_network.offered(candidate):
        shown = config if config is not None else (candidate.get('observed') or {}).get('config')
        options.append(('network2', row(translate('Second network'), extra_network.summary(shown))))
    options.append(('paths', row(translate('Paths'), len(editable_paths(deployment)))))
    from . import mount_idmap
    if not candidate.get('stack') and mount_idmap.eligible(deployment) and mount_idmap.backend().supported():
        options.append(('idmap', translate('Mount user mapping (idmap)')))
    if profile.get('shared_directories'):
        options.append(('shares', translate('Shared directories')))
    if profile.get('hardware_acceleration'):
        hardware = profile['hardware_acceleration']
        selected = next((p for p in hardware.get('profiles', [])
                         if p['id'] == deployment.get('hardware_profile')), {})
        options.append(('acceleration', row(translate('Acceleration'),
                         translate(selected.get('label') or deployment.get('hardware_profile') or 'CPU'))))
    if profile.get('object_detector'):
        options.append(('detector', translate('Object detector')))
    options += [
        ('devices', row(translate('Devices'), len(deployment.get('devices', [])))),
        ('environment', row(translate('Variables'), len(deployment.get('environment', [])))),
        ('catalog', translate('Catalog options')),
        ('apply', translate('Review and apply')),
        ('discard', translate('Discard changes')),
    ]
    return options


def offer_new_host_access(candidate, ui, mounts):
    """The write check and ACL offer for host directories a Modify adds or
    points elsewhere. Only the installer of a standalone container grants it."""
    deployment = candidate['deployment']
    if candidate.get('stack') or candidate.get('stack_member') or deployment.get('stack_managed') or not mounts:
        return
    from .host_paths import offer_host_access
    template = candidate.get('template', {})
    offer_host_access(ui, template, deployment, template.get('proxmox', {}).get('installer_profile', {}), mounts,
                      config=candidate.get('observed', {}).get('config') or None)


def edit_setting(candidate, ui, setting):
    deployment = candidate['deployment']
    template = candidate.get('template', {})
    profile = template.get('proxmox', {}).get('installer_profile', {})
    if setting == 'cores':
        resources = deployment['resources']
        resources['cores'] = positive_integer(ui, translate('Cores'), resources['cores'])
    elif setting == 'memory':
        resources = deployment['resources']
        resources['memory_mb'] = positive_integer(ui, translate('RAM in MiB'), resources['memory_mb'], 128)
    elif setting == 'network':
        edit_network(deployment, ui)
    elif setting == 'idmap':
        from . import mount_idmap
        if candidate.get('stack') or not mount_idmap.eligible(deployment):
            raise ValueError(translate('Mount user mapping is only available for standalone unprivileged containers'))
        mount_idmap.backend().ensure_supported()
        mount_idmap.configure(ui, deployment, profile,
                              config=candidate.get('observed', {}).get('config', '').encode())
    elif setting == 'shares':
        from .installer import ask_shared_directories
        added = ask_shared_directories(
            ui, template, deployment['mounts'], deployment['rootfs']['storage'], True, optional=True,
            unprivileged=deployment.get('security', {}).get('unprivileged', True))
        deployment['mounts'] += added
        offer_new_host_access(candidate, ui, added)
    elif setting == 'paths':
        from .custom_mounts import edit_paths
        shown = editable_paths(deployment)
        changes = edit_paths(ui, [{'container_path': m['container_path'], 'type': m['type'], 'source': m['source'],
                                   'size': f"{m['size_gb']} GB" if m.get('size_gb') else None,
                                   'read_only': bool(m.get('read_only')), 'extra': bool(m.get('custom'))}
                                  for m in shown], deployment['rootfs']['storage'])
        apply_path_changes(deployment, changes)
        touched = {path for path, change in changes['change'].items() if 'source' in change or
                   change.get('read_only') is False} | {mount['container_path'] for mount in changes['add']}
        offer_new_host_access(candidate, ui, [m for m in deployment['mounts'] if m['container_path'] in touched])
    elif setting == 'acceleration':
        edit_acceleration(candidate, ui, confirm=False)
    elif setting == 'detector':
        from .installer import configure_detector
        deployment['devices'], notes = configure_detector(profile, deployment.get('devices', []), ui)
        if notes:
            deployment['completion_notes'] = notes
    elif setting == 'devices':
        from .extra_devices import ask_extra_devices, by_identity
        reference = template.get('container_contract', {}).get('image', {}).get('reference', '')
        repository = reference.split('@')[0].rsplit(':', 1)[0]
        chosen = ask_extra_devices(
            ui, deployment.get('devices', []), deployment.get('security', {}).get('unprivileged', True),
            allow_coral=repository in ('ghcr.io/blakeblackshear/frigate', 'codeproject/ai-server', 'docker.io/codeproject/ai-server'))
        # A USB device already in the container that is unplugged now keeps
        # its entry; the ones present are recorded by what they are.
        deployment['devices'] = [by_identity(device, keep_missing=True) for device in chosen]
    elif setting == 'environment':
        edit_environment(deployment, ui, template.get('container_contract', {}).get('environment', []))
    elif setting == 'catalog':
        refresh_template(candidate, ui)
    else:
        raise ValueError(setting)
    if setting in ('acceleration', 'detector', 'devices'):
        from .extra_devices import device_permissions
        reference = candidate.get('template', {}).get('container_contract', {}).get('image', {}).get('reference', '')
        permissions = device_permissions(reference, deployment.get('devices', []), deployment.get('device_permissions'))
        if permissions is not None or 'device_permissions' in deployment:
            deployment['device_permissions'] = permissions


def edit_section(candidate, ui, setting):
    """A cancelled or invalid section cannot leave a half-edited draft."""
    wizard = BacktrackUI(ui)
    try:
        while True:
            edited = copy.deepcopy(candidate)
            try:
                edit_setting(edited, wizard, setting)
                return edited
            except RestartWizard:
                wizard.restart()
            except UserCancelled:
                return candidate
            except ValueError as error:
                if not wizard.retry_last(error):
                    ui.message(str(error), translate('Modify OCI'))
                    return candidate
    finally:
        wizard.close()


# Modify ended without a proposal after a change of the second network
# device was applied: the operation completed.
APPLIED = object()


def second_network(ui, record, action=None):
    """Apply a change of net1 at once. The record as it is afterwards and
    whether the change was applied, or (None, False) when nothing ran."""
    from . import extra_network
    try:
        result = extra_network.edit(ui, record, action)
    except UserCancelled:
        return None, False
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        ui.message(str(error), extra_network.title())
        return None, False
    if result is None:
        return None, False
    import oci_instances as instances
    return instances.read(instances.ROOT, record['vmid']), bool(result)


def offer_host_managed(ui, record, config):
    """A net1 that is not host-managed never gets its address in an
    application container: the fix is offered when Modify opens."""
    from . import extra_network
    if not config or not extra_network.offered(record) or not extra_network._engine().unmanaged(config):
        return None, False
    if not ui.confirm(translate('The second network device (net1) of this application is not host-managed, so '
                                'Proxmox does not give it its address and it stays down. Make it host-managed now?'), True):
        return None, False
    return second_network(ui, record, 'host-managed')


def edit_recreation(record, ui, *, cancelled_result=None, config=None):
    """Keep a draft; optionally distinguish cancellation from an unchanged review.
    A change of the second network device is applied at once, on its own;
    leaving Modify after it returns APPLIED."""
    from .cli import _deployment_summary_text
    changed, applied = offer_host_managed(ui, record, config)
    if changed is not None:
        record, config = changed, None
    candidate = copy.deepcopy(record)
    selected = 'cores'
    while True:
        pending = candidate != record
        status = translate('Unapplied changes') if pending else translate('No pending changes')
        text = (f"CT {record.get('vmid', '-')}: {candidate['deployment'].get('hostname', '')}\n"
                f"{status}\n\n"
                + translate('Choose a setting. Changes are applied only after the final review.'))
        selected = ui.choose(text, modification_options(candidate, config), selected,
                             title=translate('Modify OCI'), show_tags=False)
        if selected is None or selected == 'discard':
            if not pending or ui.confirm(translate('Discard unapplied changes?'), False):
                return APPLIED if applied else cancelled_result
            selected = 'apply'
        elif selected == 'apply':
            if not pending:
                if applied:
                    return APPLIED
                ui.message(translate('Nothing was changed.'), translate('Modify OCI'))
                return None
            if ui.review(_deployment_summary_text(candidate['template'], candidate['deployment']),
                         translate('Modify OCI'), question=translate('Apply these changes?'), default=True):
                proposal = {'operation': 'recreate', 'candidate': candidate}
                if record.get('observed', {}).get('config_sha256'):
                    proposal['base_config_sha256'] = record['observed']['config_sha256']
                return proposal
        elif selected == 'network2':
            if pending:
                ui.message(translate('Apply or discard the other changes first: the second network device is changed on its own.'),
                           translate('Modify OCI'))
                continue
            changed, done = second_network(ui, record)
            if changed is not None:
                record, config = changed, None
                candidate = copy.deepcopy(record)
                applied = applied or done
        else:
            candidate = edit_section(candidate, ui, selected)


def _catalog_message(error):
    """Localize legacy catalog errors here, preserving the catalog API."""
    text = str(error)
    patterns = (
        (r"No template is available for '(.*)'", N_("No template is available for '{app_id}'")),
        (r"The application '(.*)' is not in the index", N_("The application '{app_id}' is not in the index")),
    )
    for pattern, source in patterns:
        match = re.fullmatch(pattern, text)
        if match:
            translated = translate(source)
            return text if translated == source else translated.format(app_id=match[1])
    prefix = 'La plantilla generada no cumple el esquema:'
    if text.startswith(prefix):
        source = N_('The generated template does not match the schema:')
        translated = translate(source)
        return text if translated == source else translated + text[len(prefix):]
    return text


def refresh_template(candidate, ui):
    from .catalog import Catalog
    from .converter import ConversionError
    old = candidate.get('template', {})
    template_id = old.get('id', '')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]+', template_id):
        return
    root = Path(__file__).resolve().parents[2]
    if not old.get('container_contract', {}).get('image'):
        return
    catalog = Catalog(root)
    matching = [item for item in catalog.load_index()['applications']
                if item.get('template_id') == template_id]
    if len(matching) != 1:
        return
    name = matching[0]['id']
    try:
        latest = catalog.compose(name)
    except ConversionError as error:
        raise ConversionError(_catalog_message(error)) from error
    # The image the installation uses stays: the one chosen at installation,
    # the release an image that follows its versions has reached, and the one
    # of its GPU profile.
    from .gpu import apply_profile_image
    from .image_choice import keep
    from .recommended import followed, keep_release
    current = followed(old)
    keep(current, latest)
    keep_release(current, latest)
    apply_profile_image(latest, candidate['deployment'].get('hardware_profile'))
    if latest == current:
        return
    if not ui.confirm(translate('Apply options from the current catalog template? New required paths and settings may be requested. Review the resulting configuration before recreating the CT.'), True):
        return
    if latest['id'] != current['id'] or latest['container_contract']['image']['repository'] != current['container_contract']['image']['repository']:
        raise ValueError(translate('The current template changes the template identity or image repository; an explicit migration is required'))
    deployment = candidate['deployment']
    mounted = {m['container_path'] for m in deployment.get('mounts', [])}
    # A volume of `volumes_from_rootfs` takes what the container keeps at its
    # path in the rootfs: it is added as an update adds it, and the rebuild
    # moves that content into it. A mount above or below the path keeps it.
    from_rootfs = {entry.get('container_path') for entry in
                   latest.get('proxmox', {}).get('installer_profile', {}).get('volumes_from_rootfs') or []
                   if isinstance(entry, dict)}
    held, holds = set(), None
    if from_rootfs:
        # What holds a path is decided as an update decides it: mounts, tmpfs
        # and raw mount lines, at the path, above it or below it.
        import sys
        remote = str(Path(__file__).resolve().parents[2] / 'remote')
        if remote not in sys.path:
            sys.path.insert(0, remote)
        import oci_instance_transaction as transaction
        held = transaction.mount_targets(deployment, (candidate.get('observed') or {}).get('config', ''))
        holds = transaction.mount_holds
    storage = next((m['source'] for m in deployment.get('mounts', []) if m.get('type') == 'managed-volume'
                    and isinstance(m.get('source'), str)), deployment.get('rootfs', {}).get('storage'))
    added, kept_in_place = [], set()
    for volume in latest['container_contract'].get('volumes', []):
        if not volume.get('required', True) or volume['container_path'] in mounted:
            continue
        target = absolute_path(volume['container_path'])
        choices = volume.get('installation_choice') or ['managed-volume', 'host-bind']
        size = volume.get('managed_volume', {}).get('default_size_gb')
        if target in from_rootfs and 'managed-volume' in choices and isinstance(size, int) and isinstance(storage, str):
            if holds(held, target):
                kept_in_place.add(target)
                continue
            ui.info(f"{translate('The current template keeps this path in a new volume; what the container holds there is moved into it:')} {target}")
            deployment.setdefault('mounts', []).append({
                'type': 'managed-volume', 'container_path': target, 'source': storage, 'size_gb': size,
                'backup': bool(volume['managed_volume'].get('backup', True)),
                'read_only': False, 'create_if_missing': True})
            mounted.add(target)
            held.add(target)
            continue
        ui.info(f"{translate('The current template requires a new persistent path:')} {target}. "
                f"{translate('It is created empty; existing data is not migrated automatically.')}")
        offered = [(mode, label) for mode, label in
                   (('managed-volume', translate('Container volume (included in backups)')),
                    ('host-bind', translate('Host directory (not included in Proxmox backups)')))
                   if mode in choices or not set(choices) & {'managed-volume', 'host-bind'}]
        mode = ui.choose(f"{translate('Persistence for')} {target}", offered,
                         volume.get('default', 'managed-volume'))
        if mode not in ('managed-volume', 'host-bind'):
            raise UserCancelled(translate('Required new path cancelled'))
        mount = {'container_path': target, 'type': mode, 'read_only': volume.get('read_only', False)}
        if mode == 'managed-volume':
            mount.update(source=ui.ask(translate('Proxmox storage for the volume'), deployment['rootfs']['storage']),
                         size_gb=positive_integer(ui, translate('Volume size in GB'), volume.get('managed_volume', {}).get('default_size_gb', 4)), backup=True)
        else:
            from .host_paths import ask_host_path
            source = ask_host_path(ui, translate('Host directory'), '/mnt/oci-shared/' + name + '/' + volume.get('id', 'data'))
            mount.update(source=absolute_path(source), backup=False, size_gb=None, create_if_missing=True)
            added.append(mount)
        deployment.setdefault('mounts', []).append(mount)
        mounted.add(target)
    for item in latest['container_contract'].get('environment', []):
        if not item.get('required') or any(e['name'] == item['name'] for e in deployment.get('environment', [])):
            continue
        prompt = translate(item.get('prompt', item['name']))
        masked = item['sensitive'] and item.get('mask_input', True)
        value = ui.password(prompt) if masked else ui.ask(prompt, item.get('example') or '')
        deployment.setdefault('environment', []).append({'name': item['name'], 'value': value, 'sensitive': item['sensitive']})
    profile = latest.get('proxmox', {}).get('installer_profile', {})
    tmpfs = deployment.get('tmpfs_mounts', [])
    for item in profile.get('tmpfs_mounts', []):
        if any(m['container_path'] == item['container_path'] for m in tmpfs):
            continue
        size = (max(1, int(deployment['resources']['memory_mb']) // 2)
                if item.get('size_from_memory') else item['default_size_mb'])
        if item.get('prompt_size', True):
            size = positive_integer(ui, f"{translate('Tmpfs size in MiB for')} {item['container_path']}", size, item.get('minimum_size_mb', 1))
        tmpfs_mount = {'container_path': item['container_path'], 'size_mb': size,
                       'mount_options': copy.deepcopy(item.get('mount_options', ['rw', 'nosuid', 'nodev']))}
        for key in ('owner_strategy', 'mode', 'uid', 'gid'):
            if item.get(key) is not None:
                tmpfs_mount[key] = copy.deepcopy(item[key])
        if item.get('owner_strategy') == 'mapped-application-user':
            for key in ('uid', 'gid'):
                if key not in tmpfs_mount and profile.get('volume_owner', {}).get(key) is not None:
                    tmpfs_mount[key] = copy.deepcopy(profile['volume_owner'][key])
        tmpfs.append(tmpfs_mount)
        deployment['tmpfs_mounts'] = tmpfs
    sysctls = deployment.get('security', {}).get('sysctls', [])
    for item in profile.get('security', {}).get('sysctls', []):
        if not any(s['name'] == item['name'] for s in sysctls):
            sysctls.append(copy.deepcopy(item))
            deployment.setdefault('security', {})['sysctls'] = sysctls
    if kept_in_place:
        # The mount of the installation keeps that content, as on an update.
        latest['container_contract']['volumes'] = [
            volume for volume in latest['container_contract']['volumes']
            if absolute_path(volume['container_path']) not in kept_in_place]
        for key in ('volumes_from_rootfs', 'volume_preparations', 'volume_seeds'):
            if isinstance(profile.get(key), list):
                profile[key] = [item for item in profile[key] if not isinstance(item, dict)
                                or item.get('container_path') not in kept_in_place]
    candidate['template'] = latest
    if added:
        offer_new_host_access(candidate, ui, added)
