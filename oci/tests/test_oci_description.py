import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))

import oci_description
import oci_ui
from oci_description import render, urls
from oci_instances import identity


CATALOG = Path(__file__).resolve().parents[1] / 'catalog' / 'apps'
INSTANCE = '978b58f3-d8b1-41a6-b7aa-a7ecac76b57f'


QBITTORRENT = {'id': 'image-qbittorrent',
               'first_run': {'endpoints': [{'label': 'Web UI', 'scheme': 'http', 'port': 8080, 'path': '/'}]},
               'container_contract': {'image': {'reference': 'lscr.io/linuxserver/qbittorrent:latest'},
                                      'environment': [{'name': 'WEBUI_PORT', 'example': '8080'}]}}


class PortVariableTests(unittest.TestCase):
    def test_the_links_follow_the_port_the_container_was_told_to_use(self):
        notes = render(QBITTORRENT, '', INSTANCE, '192.168.0.42', {'WEBUI_PORT': '8090'})
        self.assertIn('http://192.168.0.42:8090/', notes)
        self.assertNotIn(':8080/', notes)
        self.assertEqual(urls(QBITTORRENT, '192.168.0.42', {'WEBUI_PORT': '8090'}),
                         [{'label': 'Web UI', 'url': 'http://192.168.0.42:8090/'}])

    def test_without_the_variable_or_with_the_port_turned_off_the_recipe_port_stays(self):
        for environment in (None, {}, {'WEBUI_PORT': '8080'}, {'WEBUI_PORT': '0'}, {'WEBUI_PORT': 'x'}):
            with self.subTest(environment=environment):
                self.assertEqual(urls(QBITTORRENT, '192.168.0.42', environment),
                                 [{'label': 'Web UI', 'url': 'http://192.168.0.42:8080/'}])
        self.assertEqual(urls(QBITTORRENT, '', {'WEBUI_PORT': '8090'}), [])

    def test_the_installer_gives_both_the_variables_of_the_container(self):
        installer = (Path(__file__).resolve().parents[1] / 'remote/install_oci.sh').read_text()
        self.assertIn('oci_description.py" --template "$TEMPLATE_FILE" \\\n  --deployment "$DEPLOYMENT_FILE"', installer)
        self.assertIn('oci_description.py" --urls --template "$TEMPLATE_FILE" \\\n  --deployment "$DEPLOYMENT_FILE"', installer)


class DocsLinkTests(unittest.TestCase):
    def test_the_docs_badge_links_the_page_in_the_language_of_proxmenux(self):
        with patch.object(oci_description, 'docs_locale', return_value='es'):
            notes = render(QBITTORRENT, '', INSTANCE, '192.168.0.42')
        self.assertIn('href="https://macrimi.github.io/ProxMenux/es/docs/oci-manager"', notes)

    def test_the_language_is_one_of_the_website_or_english(self):
        for config, expected in (({'language': 'de'}, 'de'), ({'language': 'zh'}, 'en'), ({}, 'en'), (None, 'en')):
            with self.subTest(config=config), tempfile.TemporaryDirectory() as directory:
                if config is not None:
                    (Path(directory) / 'config.json').write_text(json.dumps(config))
                with patch.object(oci_ui, 'BASE_DIR', Path(directory)), patch.object(oci_ui, '_language', None):
                    self.assertEqual(oci_ui.docs_locale(), expected)


class DescriptionTests(unittest.TestCase):
    def test_adguard_notes_keep_identity_and_both_access_links(self):
        template = json.loads((CATALOG / 'adguard-home.json').read_text())
        notes = render(template, 'sha256:abc', INSTANCE, '192.168.0.42')
        self.assertEqual(identity(('description: ' + notes.replace('\n', '\\n') + '\n').encode()), INSTANCE)
        self.assertIn('/docs/oci-manager', notes)
        self.assertIn('hub.docker.com/r/adguard/adguardhome', notes)
        self.assertIn('http://192.168.0.42:3000/', notes)
        self.assertIn('http://192.168.0.42:80/', notes)
        self.assertNotIn('Digest:', notes)
        self.assertIn('img.shields.io/badge/%F0%9F%93%9A_Docs-blue', notes)
        self.assertIn('img.shields.io/badge/%F0%9F%92%BB_Code-green', notes)
        self.assertIn('img.shields.io/badge/%E2%98%95_Ko--fi-red', notes)
        self.assertIn('Image: <code>adguard/adguardhome:latest</code> ', notes)
        self.assertIn('>Image</a> &middot; ', notes)
        self.assertIn('>App</a>', notes)
        self.assertNotIn('>App docs</a>', notes)
        self.assertNotIn('>Repository</a>', notes)
        self.assertIn('href="http://192.168.0.42:3000/" target="_blank" rel="noopener noreferrer">Setup (first run)</a>', notes)
        self.assertIn('>http://192.168.0.42:3000/</a>', notes)
        self.assertIn('href="http://192.168.0.42:80/" target="_blank" rel="noopener noreferrer">Web UI (after setup)</a>', notes)
        self.assertIn('>http://192.168.0.42:80/</a>', notes)
        self.assertEqual(notes.count('&#127760; '), 2)

    def test_missing_ip_does_not_publish_placeholder_links(self):
        template = json.loads((CATALOG / 'adguard-home.json').read_text())
        notes = render(template, '', INSTANCE)
        self.assertNotIn('http://:3000', notes)
        self.assertIn('proxmenux-instance=' + INSTANCE, notes)

    def test_chromium_notes_keep_only_image_and_app_links(self):
        template = json.loads((CATALOG / 'chromium.json').read_text())
        notes = render(template, '', INSTANCE, '192.168.0.37')
        self.assertIn('>Image</a>', notes)
        self.assertIn('>App</a>', notes)
        self.assertNotIn('>App docs</a>', notes)
        self.assertNotIn('>Repository</a>', notes)

    def test_untrusted_title_is_escaped(self):
        template = {'id': 'example', 'catalog_ui': {'title': {'en_US': '<script>x</script>'}},
                    'container_contract': {'image': {'reference': 'example:latest'}}}
        notes = render(template, '', INSTANCE)
        self.assertNotIn('<script>', notes)
        self.assertIn('&lt;script&gt;', notes)


if __name__ == '__main__':
    unittest.main()
