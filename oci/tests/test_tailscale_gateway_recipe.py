"""The Tailscale Secure Gateway recipe: the official image with its own
containerboot command, fixed settings only (the auth key, routes and hostname
are applied later by the Monitor and never stored), kernel networking with
forwarding, and hidden from every listing while still installable by id."""
import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote'), str(Path(__file__).resolve().parent)]

import oci_instance_transaction as transaction  # noqa: E402
from proxmenux_oci import catalog_news, cli  # noqa: E402
from proxmenux_oci.catalog import Catalog  # noqa: E402
from proxmenux_oci.installer import ADVANCED_MODE, DEFAULT_MODE, build_deployment  # noqa: E402
from test_advanced_flow_order import RecordingUI, storages  # noqa: E402

APP = 'tailscale-gateway'
STATE = '/var/lib/tailscale'
FIXED_ENVIRONMENT = {
    'TS_STATE_DIR': STATE,
    'TS_SOCKET': '/var/run/tailscale/tailscaled.sock',
    'TS_USERSPACE': 'false',
    'TS_AUTH_ONCE': 'true',
    'TS_BOOT_TIMEOUT': '8760h',
    'TS_ENABLE_HEALTH_CHECK': 'true',
    'TS_LOCAL_ADDR_PORT': '127.0.0.1:9002',
    # Only 'tailscale up' reads it, and containerboot runs it only on a node
    # without a login: the settings left by the Monitor do not block a new login.
    'TS_EXTRA_ARGS': '--reset',
}
NEVER_SET = ('TS_AUTHKEY', 'TS_AUTH_KEY', 'TS_ROUTES', 'TS_HOSTNAME', 'TS_KUBE_SECRET', 'TS_ACCEPT_DNS',
             'TS_DEST_IP', 'TS_SERVE_CONFIG')
LANGUAGES = ('de', 'es', 'fr', 'it', 'pt', 'ru', 'sk', 'sv')


def read(name):
    return json.loads((ROOT / 'catalog' / name).read_text(encoding='utf-8'))


def index_entry():
    return next(item for item in read('index.json')['applications'] if item['id'] == APP)


class RecipeFiles(unittest.TestCase):
    def test_the_generated_recipe_is_the_curated_profile_with_its_overlay(self):
        curated, generated, overlay = (read(f'{folder}/{APP}.json') for folder in ('curated', 'apps', 'overlays'))
        expected = copy.deepcopy(curated)
        expected['catalog_ui'].update(overlay['catalog_ui'])
        self.assertEqual(generated, expected)
        self.assertEqual(curated['id'], 'image-tailscale-gateway')

    def test_the_index_lists_it_hidden_as_a_curated_profile(self):
        entry = index_entry()
        self.assertTrue(entry['hidden'])
        self.assertTrue(entry['automatic_install_candidate'])
        self.assertEqual((entry['template_family'], entry['curated_path'], entry['template'], entry['template_id']),
                         ('curated-profile', f'catalog/curated/{APP}.json', f'apps/{APP}.json',
                          'image-tailscale-gateway'))
        self.assertEqual(entry['replaces_discovered_ids'], [])
        self.assertEqual(entry['category'], read('categories.json')['applications'][APP])
        self.assertEqual(read('volume-policy.json')['sizes'][APP], {STATE: 1})

    def test_the_catalog_tailscale_is_still_listed(self):
        tailscale = next(item for item in read('index.json')['applications'] if item['id'] == 'tailscale')
        self.assertFalse(tailscale['hidden'])
        self.assertEqual(tailscale['template_id'], 'image-tailscale')


class ComposedRecipe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = Catalog(ROOT).compose(APP)

    def test_the_official_image_starts_with_its_own_command(self):
        template = self.template
        self.assertEqual(template['catalog_ui']['title']['en_US'], 'Tailscale Secure Gateway')
        self.assertEqual(template['container_contract']['image']['reference'], 'docker.io/tailscale/tailscale:latest')
        profile = template['proxmox']['installer_profile']
        self.assertNotIn('compose_entrypoint', profile.get('runtime', {}))
        self.assertNotIn('command', profile.get('runtime', {}))
        compose = template['compose_stack']['services'][0]['compose']
        self.assertNotIn('entrypoint', compose)
        self.assertNotIn('command', compose)
        self.assertNotIn('healthcheck', compose)
        self.assertEqual(template['proxmox']['image_metadata_policy']['entrypoint'], 'import-from-oci-image')
        self.assertEqual(template['proxmox']['image_metadata_policy']['cmd'], 'import-from-oci-image')

    def test_only_fixed_settings_are_declared_and_none_is_asked(self):
        environment = self.template['container_contract']['environment']
        self.assertEqual({item['name']: item['example'] for item in environment}, FIXED_ENVIRONMENT)
        for item in environment:
            self.assertIs(item['prompt_user'], False, item['name'])
            self.assertFalse(item['sensitive'], item['name'])
            self.assertTrue(item['required'], item['name'])
        compose = self.template['compose_stack']['services'][0]['compose']
        self.assertEqual(compose['environment'], FIXED_ENVIRONMENT)
        text = json.dumps(self.template)
        for name in NEVER_SET:
            self.assertNotIn(name, text)

    def test_kernel_networking_with_forwarding(self):
        profile = self.template['proxmox']['installer_profile']
        self.assertEqual(profile['security']['required_capabilities'], ['NET_ADMIN', 'NET_RAW'])
        self.assertEqual(profile['security']['sysctls'],
                         [{'name': 'net.ipv4.ip_forward', 'value': '1'},
                          {'name': 'net.ipv6.conf.all.forwarding', 'value': '1'}])
        tun = [item for item in profile['device_requests'] if item['id'] == 'dev-net-tun']
        self.assertEqual(len(tun), 1)
        self.assertEqual((tun[0]['host_path_default'], tun[0]['container_path']), ('/dev/net/tun', '/dev/net/tun'))
        self.assertTrue(tun[0]['enabled_default'])

    def test_a_small_backed_up_state_volume_and_small_resources(self):
        volumes = self.template['container_contract']['volumes']
        self.assertEqual([volume['container_path'] for volume in volumes], [STATE])
        self.assertEqual(volumes[0]['installation_choice'], ['managed-volume'])
        self.assertEqual(volumes[0]['managed_volume'], {'backup': True, 'default_size_gb': 1})
        defaults = self.template['proxmox']['defaults']
        self.assertEqual((defaults['cores'], defaults['memory_mb'], defaults['rootfs_size_gb']), (1, 512, 2))
        self.assertTrue(defaults['onboot'])
        self.assertEqual(self.template['container_contract']['restart'], 'unless-stopped')

    def test_it_only_has_to_keep_running_and_has_no_web_address(self):
        self.assertEqual(transaction.effective_healthcheck(self.template),
                         {'type': 'running', 'timeout_seconds': 90, 'stability_seconds': 30})
        contract = transaction.with_default_healthcheck({'template': copy.deepcopy(self.template)})
        self.assertEqual(contract['template']['proxmox']['installer_profile']['startup_healthcheck'],
                         {'type': 'running', 'timeout_seconds': 90, 'stability_seconds': 30})
        self.assertEqual(self.template['first_run']['endpoints'], [])
        self.assertIsNone(self.template['catalog_ui']['launch']['port'])
        self.assertEqual(self.template['container_contract']['ports'], [])

    def test_its_texts_are_translated_in_every_language(self):
        ui = self.template['catalog_ui']
        texts = [ui['tagline']['en_US'], ui['description']['en_US'], *ui['tips'],
                 *self.template['proxmox']['installer_profile']['completion_notes']]
        for language in LANGUAGES:
            catalog = json.loads((REPO / 'lang' / f'{language}.json').read_text(encoding='utf-8'))
            for text in texts:
                self.assertTrue(str(catalog.get(text) or '').strip(), f'{language}: {text}')


class HiddenEverywhere(unittest.TestCase):
    def setUp(self):
        self.applications = read('index.json')['applications']

    def test_not_in_the_menu_nor_in_the_news(self):
        for architecture in ('amd64', 'arm64'):
            with patch.object(cli, '_host_architecture', return_value=architecture):
                self.assertNotIn(APP, [item['id'] for item in cli._installable(self.applications)])
        self.assertNotIn(APP, [item['id'] for item in catalog_news._listed(self.applications)])

    def test_not_in_the_catalog_tab(self):
        sys.path.insert(0, str(REPO / 'AppImage/scripts'))
        try:
            import catalog_tab
        finally:
            sys.path.remove(str(REPO / 'AppImage/scripts'))
        with patch.object(catalog_tab, '_oci_index', return_value=self.applications):
            self.assertIsNone(catalog_tab._oci_detail(APP))
            self.assertIsNotNone(catalog_tab._oci_detail('tailscale'))

    def test_not_in_the_menu_search(self):
        spec = importlib.util.spec_from_file_location('search_menu_gateway', REPO / 'scripts/menus/search_menu.py')
        search = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(search)
        with tempfile.TemporaryDirectory() as temp:
            launcher = Path(temp) / 'oci' / 'oci_manager_apps.sh'
            launcher.parent.mkdir()
            launcher.write_text('#!/bin/sh\n')
            with patch.object(search, 'OCI_INDEX', ROOT / 'catalog/index.json'), \
                    patch.object(search, 'SCRIPTS', Path(temp)), \
                    patch.object(search, 'translate', side_effect=lambda text: text):
                ids = [entry['action'][-1] for entry in search.oci_entries()]
        self.assertIn('tailscale', ids)
        self.assertNotIn(APP, ids)

    def test_still_installable_by_id(self):
        self.assertEqual(Catalog(ROOT).compose(APP)['id'], 'image-tailscale-gateway')


@patch('proxmenux_oci.host.unmounted_mountpoint', new=lambda *args, **kwargs: None)
@patch('proxmenux_oci.installer.host.gpus', return_value={'intel': [], 'amd': [], 'nvidia': False})
@patch('proxmenux_oci.i18n.language', return_value='en')
@patch('proxmenux_oci.installer.host.storages', side_effect=storages)
@patch('proxmenux_oci.installer.host.bridges', return_value=[{'iface': 'vmbr0', 'cidr': '192.0.2.10/24'}])
@patch('proxmenux_oci.installer.host.timezone', return_value='Europe/Madrid')
@patch('proxmenux_oci.installer.host.memory_total_mb', return_value=32768)
@patch('proxmenux_oci.installer.host.cpu_count', return_value=16)
@patch('proxmenux_oci.installer.access.ask_ipv4', return_value=('dhcp', None))
class NewInstallation(unittest.TestCase):
    def build(self, mode):
        ui = RecordingUI()
        return build_deployment(Catalog(ROOT).compose(APP), ui, mode), ui.asked

    def test_the_default_installation_asks_no_setting_and_keeps_only_the_fixed_ones(self, *_):
        plan, asked = self.build(DEFAULT_MODE)
        self.assertEqual(asked, ['Storage for the container and its data', 'Start with Proxmox', 'Start when finished'])
        self.assertEqual({item['name']: item['value'] for item in plan['environment']}, FIXED_ENVIRONMENT)
        self.assertFalse([item for item in plan['environment'] if item['sensitive']])
        self.assertTrue(plan['onboot'])
        self.assertEqual((plan['resources']['cores'], plan['resources']['memory_mb'], plan['rootfs']['size_gb']),
                         (1, 512, 2))
        self.assertEqual([(m['container_path'], m['type'], m['size_gb'], m['backup']) for m in plan['mounts']],
                         [(STATE, 'managed-volume', 1, True)])
        self.assertEqual(plan['security']['sysctls'],
                         [{'name': 'net.ipv4.ip_forward', 'value': '1'},
                          {'name': 'net.ipv6.conf.all.forwarding', 'value': '1'}])
        self.assertEqual(plan['security']['required_capabilities'], ['NET_ADMIN', 'NET_RAW'])
        self.assertEqual([(d['host_path'], d['container_path']) for d in plan['devices']],
                         [('/dev/net/tun', '/dev/net/tun')])

    def test_the_advanced_installation_asks_no_variable_nor_secret(self, *_):
        plan, asked = self.build(ADVANCED_MODE)
        self.assertFalse([text for text in asked if text.startswith(('Value for', 'Password or secret',
                                                                     'Configure the optional variable'))])
        self.assertEqual({item['name']: item['value'] for item in plan['environment']}, FIXED_ENVIRONMENT)


if __name__ == '__main__':
    unittest.main()
