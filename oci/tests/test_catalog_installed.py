"""The Monitor checks this node, independently of the catalog snapshot."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]
from proxmenux_oci import cli


class InstalledTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root, self.configs = base / 'instances', base / 'lxc'
        self.configs.mkdir()
        self.locks = base / 'locks'
        self.enterContext(patch.dict(os.environ, PROXMENUX_CATALOG='1'))
        self.ui = self.enterContext(patch.object(cli, 'interactive_ui')).return_value

    def record(self, vmid, name='image-gotify', **changes):
        mark = changes.get('installation_id', str(uuid.uuid4()))
        record = dict(schema_version=1, vmid=vmid, installation_id=mark, status='installed',
                      template={'id': name})
        record.update(changes)
        path = self.root / str(vmid) / 'oci-compose.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record))
        (self.configs / f'{vmid}.conf').write_text(f'#proxmenux-instance={mark}\nhostname: renamed\n')
        return mark

    def engine(self):
        import oci_catalog_installed as catalog
        self.enterContext(patch.multiple(catalog, ROOT=self.root, CONFIGS=self.configs, LOCKS=self.locks))
        return catalog

    def test_both_modes_refuse_an_existing_application_before_the_wizard(self):
        self.engine()
        self.record(120)
        with patch.object(cli, 'install_template', return_value={'vmid': 121}) as install:
            for args in ([], ['--advanced']):
                self.assertEqual(cli.main(['install', 'gotify', '--menu', *args]), 1)
            install.assert_not_called()
            self.assertIn('already installed', self.ui.message.call_args.args[0])

    def test_local_identity_not_name_tag_snapshot_or_a_reused_vmid(self):
        engine = self.engine()
        self.assertEqual(engine.installed(), set())
        self.record(120)
        self.record(121)
        self.assertEqual(engine.installed(), {'image-gotify'})
        (self.configs / '120.conf').unlink()
        self.assertEqual(engine.installed(), {'image-gotify'})
        path = self.configs / '121.conf'
        path.write_text(f'hostname: gotify\ntags: gotify\n[PENDING]\n{path.read_text()}')
        self.assertEqual(engine.installed(), set())
        path.write_text(f'#proxmenux-instance={uuid.uuid4()}\n[snapshot]\n{path.read_text()}')
        self.assertEqual(engine.installed(), set())

    def test_only_the_installed_primary_counts_and_not_its_dependencies(self):
        engine = self.engine()
        self.record(123, 'image-postgres', stack_member={'primary_vmid': 122})
        self.assertEqual(engine.installed(), set())
        own = str(uuid.uuid4())
        self.record(122, 'image-web', installation_id=own,
                    stack_member={'primary_vmid': 122, 'stack_id': own},
                    stack={'id': own, 'template': {'id': 'image-example'}})
        self.assertEqual(engine.installed(), {'image-example'})
        (self.configs / '122.conf').unlink()
        self.assertEqual(engine.installed(), set())

    def test_each_application_comes_with_its_main_containers(self):
        engine = self.engine()
        self.record(121)
        self.record(120)
        own = str(uuid.uuid4())
        self.record(122, 'image-web', installation_id=own,
                    stack_member={'primary_vmid': 122, 'stack_id': own},
                    stack={'id': own, 'template': {'id': 'image-example'}})
        self.record(123, 'image-postgres', stack_member={'primary_vmid': 122, 'stack_id': own})
        guests, pending = engine.installed_guests()
        self.assertEqual({key: sorted(ids) for key, ids in guests.items()},
                         {'image-gotify': [120, 121], 'image-example': [122]})
        self.assertEqual((engine.installation_inventory(), pending), ((set(guests), set()), set()))

    def test_ignore_unconfirmed_custom_malformed_and_linked_records(self):
        engine = self.engine()
        self.record(120, status='installing')
        self.record(121, status='assembling')
        self.record(122, template={'id': 'image-gotify', 'proxmox': {'custom_definition': True}})
        self.record(123)
        (self.root / '123' / 'oci-compose.json').write_text('[]')
        self.record(124)
        path = self.root / '124'
        path.rename(self.root / 'aside')
        path.symlink_to(self.root / 'aside')
        self.record(125, 'image-other')
        # One unreadable entry must not hide the rest of the inventory.
        (self.root / '126').write_text('not a directory')
        (self.configs / '126.conf').write_text('hostname: plain-file\n')
        self.record(127)
        (self.root / '127' / 'oci-compose.json').unlink()
        (self.root / '127' / 'oci-compose.json').mkdir()
        self.assertEqual(engine.installed(), {'image-other'})

    def test_incomplete_or_foreign_stack_never_claims_an_application(self):
        engine = self.engine()
        foreign = str(uuid.uuid4())
        self.record(120, 'image-mysql', stack_member={'name': 'db', 'stack_id': foreign})
        self.record(121, 'image-web', stack_member={'primary_vmid': 121}, stack={})
        self.record(122, stack_member={'primary_vmid': 122, 'stack_id': foreign},
                    stack={'template': {'id': 'image-example'}})
        self.record(123, stack_member={'primary_vmid': 123},
                    stack={'id': foreign, 'template': {'id': 'image-example'}})
        self.record(124, 'image-redis', deployment={'stack_managed': True})
        self.assertEqual(engine.installed(), set())

    def test_preview_separates_unconfirmed_local_instances_from_installed(self):
        engine = self.engine()
        self.record(120, status='installing')
        for vmid, name in [(121, 'image-web'), (122, 'image-db')]:
            self.record(vmid, name, status='assembling', deployment={'stack_managed': True})
        self.record(123, 'image-other', status='failed')
        self.record(124, 'image-reused', status='installing')
        (self.configs / '124.conf').write_text(f'#proxmenux-instance={uuid.uuid4()}\n')
        self.assertEqual(engine.installed(), set())
        self.assertEqual(engine.installation_inventory(), (set(), {'image-gotify'}))
        engine.instances.save_assembly(self.root, 121, {'id': 'image-example'}, {},
                                       [{'vmid': 121}, {'vmid': 122}])
        self.assertEqual(engine.installation_inventory(), (set(), {'image-gotify', 'image-example'}))
        (self.configs / '122.conf').write_text(f'#proxmenux-instance={uuid.uuid4()}\n')
        self.assertEqual(engine.installation_inventory(), (set(), {'image-gotify'}))
        self.record(125)
        self.assertEqual(engine.installed(), {'image-gotify'})
        self.assertEqual(engine.installation_inventory()[0], {'image-gotify'})

    def test_existing_installations_survive_maintenance_and_unknown_inventory_is_not_empty(self):
        engine = self.engine()
        self.record(120, status='updating')
        self.record(121, 'image-example', status='recovering')
        self.assertEqual(engine.installed(), {'image-gotify', 'image-example'})
        self.configs.rename(self.configs.with_name('offline'))
        with self.assertRaises(FileNotFoundError):
            engine.installed()
        with patch.object(cli, 'install_template') as install:
            self.assertEqual(cli.main(['install', 'gotify', '--menu']), 1)
            install.assert_not_called()

    def test_recheck_after_confirmation_and_release_the_lock_on_cancel_or_failure(self):
        self.engine()
        wizard = Mock()
        def approve(*args, **kwargs):
            self.record(120)
            return True
        wizard.review.side_effect = approve
        with patch('proxmenux_oci.ui.BacktrackUI', return_value=wizard), \
                patch.object(cli, 'build_deployment', return_value={}), \
                patch.object(cli, '_deployment_summary_text', return_value='summary'), \
                patch.object(cli, 'console'), patch.object(cli, 'run_remote_install') as run:
            self.assertEqual(cli.main(['install', 'gotify', '--menu']), 1)
            run.assert_not_called()
            (self.configs / '120.conf').unlink()
            wizard.review.side_effect = None
            wizard.review.return_value = False
            self.assertEqual(cli.main(['install', 'gotify', '--menu']), 130)
            self.assertEqual(cli.main(['install', 'gotify', '--menu']), 130)

    def test_competing_launch_is_refused_only_for_this_recipe(self):
        self.engine()
        def wizard(*args, **kwargs):
            with patch.object(cli, 'install_template', return_value=None) as second:
                self.assertEqual(cli.main(['install', 'gotify', '--menu', '--advanced']), 1)
                second.assert_not_called()
                self.assertEqual(cli.main(['install', 'tandoor', '--menu']), 130)
            return None
        with patch.object(cli, 'install_template', side_effect=wizard):
            self.assertEqual(cli.main(['install', 'gotify', '--menu']), 130)

    def test_direct_menu_still_allows_an_intentional_second_instance(self):
        self.record(120)
        with patch.dict(os.environ, PROXMENUX_CATALOG=''), \
                patch.object(cli, 'install_template', return_value={'vmid': 121}):
            self.assertEqual(cli.main(['install', 'gotify', '--menu']), 0)
