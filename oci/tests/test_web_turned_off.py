"""JDownloader in headless mode serves no web interface on 5800: its update
only needs the container to keep running. The web check comes back when the
variable is removed, since that decision is never saved in the record."""
import copy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))
sys.path.insert(0, str(ROOT / 'src'))
import oci_instance_transaction as transaction
from proxmenux_oci.catalog import Catalog


def jdownloader():
    return Catalog(ROOT).compose('jdownloader')


class HeadlessJDownloader(unittest.TestCase):
    def test_headless_only_needs_the_container_running(self):
        for value in ('1', 'true'):
            with self.subTest(value=value):
                check = transaction.effective_healthcheck(jdownloader(), {'JDOWNLOADER_HEADLESS': value})
                self.assertEqual(check['type'], 'running')

    def test_with_its_web_interface_the_port_is_checked(self):
        for environment in ({}, {'JDOWNLOADER_HEADLESS': '0'}, None):
            with self.subTest(environment=environment):
                check = transaction.effective_healthcheck(jdownloader(), environment)
                self.assertEqual((check.get('scheme'), check.get('port')), ('https', 5800))

    def test_the_saved_recipe_keeps_its_web_check(self):
        template = jdownloader()
        saved = copy.deepcopy(template['proxmox']['installer_profile']['startup_healthcheck'])
        contract = {'template': template, 'deployment': {'environment': [
            {'name': 'JDOWNLOADER_HEADLESS', 'value': '1', 'sensitive': False}]}}
        transaction.with_default_healthcheck(contract)
        self.assertEqual(contract['template']['proxmox']['installer_profile']['startup_healthcheck'], saved)

    def test_other_applications_ignore_the_variable(self):
        template = Catalog(ROOT).compose('adguard-home')
        check = transaction.effective_healthcheck(template, {'JDOWNLOADER_HEADLESS': '1'})
        self.assertNotEqual(check.get('type'), 'running')


if __name__ == '__main__':
    unittest.main()
