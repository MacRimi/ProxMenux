"""The OCI menu shares the Monitor's checker and cache, with no fallback."""
import datetime
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote'), str(ROOT.parent / 'AppImage/scripts')]
import oci_update_check as check
import oci_menu_bridge as bridge
import oci_instance_info
import lxc_apps
from proxmenux_oci import management

OLD = 'sha256:' + 'a' * 64
NEW = 'sha256:' + 'b' * 64


class UpdateCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root, self.configs, self.apps = [self.folder / name for name in ('instances', 'lxc', 'apps')]
        self.enterContext(patch.object(check.instances, 'PVE', self.folder))
        for path in (self.root, self.configs, self.apps): path.mkdir()
        self.now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)

    def record(self, vmid=110, reference='example/app:latest', **changes):
        identifier = str(uuid.uuid4())
        record = {'schema_version': 1, 'vmid': vmid, 'installation_id': identifier,
                  'status': 'installed', 'deployment': {'hostname': f'app-{vmid}'},
                  'template': {'container_contract': {'image': {'reference': reference}}},
                  'observed': {'image': {'manifest_digest': OLD}}}
        record.update(changes)
        directory = self.root / str(vmid); directory.mkdir(exist_ok=True)
        (directory / 'oci-compose.json').write_text(json.dumps(record))
        (self.configs / f'{vmid}.conf').write_text(f'#proxmenux-instance={identifier}\narch: amd64\n')
        return record

    def sidecar(self, vmid=110, **changes):
        state = {'checked_at': self.now.strftime('%Y-%m-%dT%H:%M:%SZ'),
                 'installed_digest': OLD, 'latest_digest': NEW,
                 'image_reference': 'example/app:latest', 'update_available': True}
        state.update(changes)
        data = {'vmid': vmid, 'apps': [{'id': f'app-{vmid}', 'installed_via': 'oci_image', 'state': state}]}
        (self.apps / f'{vmid}.json').write_text(json.dumps(data))
        return data

    def status(self, **kwargs):
        return check.cached(self.root, self.configs, apps=self.apps, now=self.now.timestamp(), **kwargs)

    def test_menu_reads_only_native_cache_without_subprocess_or_socket(self):
        self.record(); self.sidecar()
        before = {str(p): p.read_bytes() for p in self.folder.rglob('*') if p.is_file()}
        with patch.object(subprocess, 'run') as run, patch.object(socket, 'socket') as connection:
            state = self.status()
        self.assertEqual([r['vmid'] for r in state['available']], [110])
        run.assert_not_called(); connection.assert_not_called()
        after = {str(p): p.read_bytes() for p in self.folder.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertNotIn('resolve_candidate', check.__dict__)
        self.assertNotIn('query', check.__dict__)

    def test_missing_native_cache_is_unknown_even_with_old_separate_cache(self):
        self.record()
        (self.root / '.update-check.json').write_text(json.dumps({'applications': [{'vmid': 110, 'status': 'available'}]}))
        state = self.status()
        self.assertFalse(state['checked']); self.assertEqual(state['unknown'], 1)
        self.assertFalse(state['available'])

    def test_an_image_that_follows_its_versions_names_its_next_release(self):
        self.record(); self.sidecar(latest_tag='2026.8.7')
        self.assertEqual(self.status()['available'], [{'vmid': 110, 'title': 'app-110', 'version': '2026.8.7'}])
        self.sidecar(latest_tag='not a tag')
        self.assertEqual(self.status()['available'], [{'vmid': 110, 'title': 'app-110'}])

    def test_native_false_is_current_without_recomputing_digests(self):
        self.record(); self.sidecar(update_available=False)
        state = self.status()
        self.assertTrue(state['checked']); self.assertEqual(state['unknown'], 0)
        self.assertFalse(state['available'])

    def test_native_retry_retains_available_result_and_unknown_state(self):
        self.record(); self.sidecar(registry_retry=True)
        self.assertEqual(len(self.status()['available']), 1)
        self.assertEqual(self.status()['unknown'], 1)

    def test_native_error_or_missing_result_never_means_up_to_date(self):
        self.record()
        for changes in ({'error': 'registry unreachable'}, {'update_available': None}, {'latest_digest': None}):
            self.sidecar(**changes)
            state = self.status()
            self.assertFalse(state['available']); self.assertEqual(state['unknown'], 1)

    def test_stale_future_or_different_image_cache_is_not_available(self):
        self.record()
        for changes in ({'checked_at': (self.now - datetime.timedelta(days=2)).strftime('%Y-%m-%dT%H:%M:%SZ')},
                        {'checked_at': (self.now + datetime.timedelta(days=2)).strftime('%Y-%m-%dT%H:%M:%SZ')},
                        {'installed_digest': NEW}, {'image_reference': 'other/image:latest'}):
            self.sidecar(**changes)
            self.assertFalse(self.status()['available'])
            self.assertEqual(self.status()['unknown'], 1)

    def test_invalid_identity_or_pending_native_edit_invalidates_cached_update(self):
        self.record(); self.sidecar()
        (self.configs / '110.conf').write_text('arch: amd64\n')
        self.assertFalse(self.status()['available'])
        self.record(pending_transaction={'operation': 'update'})
        self.assertFalse(self.status()['available'])

    def test_snapshot_identity_cannot_replace_current_identity(self):
        record = self.record(); self.sidecar()
        (self.configs / '110.conf').write_text(
            f"arch: amd64\n\n[previous]\n#proxmenux-instance={record['installation_id']}\n")
        self.assertFalse(self.status()['available'])

    def local_monitor(self):
        self.enterContext(patch.object(lxc_apps, '_APPS_DIR', str(self.apps)))
        self.enterContext(patch.object(lxc_apps, '_OCI_INSTANCE_ROOT', str(self.root)))
        self.enterContext(patch.object(oci_instance_info, '_conf_dir', return_value=self.configs))
        self.enterContext(patch.object(lxc_apps, '_oci_app_verification', return_value=None))

    def test_interrupted_operation_hides_pending_image_until_the_whole_stack_is_ready(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        self.record(111, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']})
        self.sidecar(changed_members=[{'vmid': 111}])
        before = (self.apps / '110.json').read_bytes()
        self.local_monitor()
        with patch.object(lxc_apps, '_emit_app_update_event') as event, \
                patch.object(lxc_apps, '_recheck_after_oci_operation'), \
                patch.object(lxc_apps, '_oci_image_versions', return_value={'busy': True}) as registry:
            for vmid in (110, 111):
                path = self.root / str(vmid) / 'oci-compose.json'
                record = json.loads(path.read_text())
                for change in ({'status': 'updating'}, {'status': 'recovering'},
                               {'pending_transaction': 'tx'}, {'pending_stack_transaction': 'stack-tx'}):
                    with self.subTest(vmid=vmid, change=change):
                        path.write_text(json.dumps({**record, **change}))
                        self.assertFalse(self.status()['available'])
                        self.assertTrue(lxc_apps._oci_operation_running(110))
                        for result in (lxc_apps.load_sidecar(110), lxc_apps.check_app(110, 'app-110'),
                                       lxc_apps.check_all(110, force=True)):
                            state = result['apps'][0]['state']
                            self.assertIsNone(state['update_available'])
                            self.assertFalse(state['changed_members'])
                        self.assertEqual(lxc_apps.emit_all_pending_updates(), 0)
                        self.assertEqual((self.apps / '110.json').read_bytes(), before)
                path.write_text(json.dumps(record))
            registry.assert_not_called()
            event.assert_not_called()
            self.assertEqual(len(self.status()['available']), 1)
            self.assertTrue(lxc_apps.check_app(110, 'app-110')['apps'][0]['state']['update_available'])
            self.assertEqual(lxc_apps.emit_all_pending_updates(), 1)

    def test_missing_or_reused_dependency_cannot_announce_an_update(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        primary['stack']['members'][1]['installation_id'] = str(uuid.uuid4())
        (self.root / '110/oci-compose.json').write_text(json.dumps(primary))
        self.sidecar()
        self.local_monitor()
        with patch.object(lxc_apps, '_emit_app_update_event') as event, \
                patch.object(lxc_apps, '_recheck_after_oci_operation'), \
                patch.object(lxc_apps, '_oci_image_versions', return_value={'busy': True}) as registry:
            for link in (None, {}, {'primary_vmid': 122, 'stack_id': primary['installation_id']},
                         {'primary_vmid': 110, 'stack_id': str(uuid.uuid4())},
                         {'primary_vmid': 110, 'stack_id': primary['installation_id']}):
                with self.subTest(link=link):
                    if link is not None:
                        self.record(111, stack_member=link)
                    self.assertFalse(self.status()['available'])
                    self.assertIsNone(lxc_apps.get_active_apps()['110'][0]['update_available'])
                    self.assertIsNone(lxc_apps.check_app(110, 'app-110', force=True)['apps'][0]['state']['update_available'])
                    self.assertEqual(lxc_apps.emit_all_pending_updates(), 0)
            registry.assert_not_called()
            event.assert_not_called()

    def test_numeric_links_and_an_orphan_from_an_older_stack(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]},
                              stack_member={'primary_vmid': '110'})
        link = {'primary_vmid': '110', 'stack_id': primary['installation_id']}
        child = self.record(111, stack_member=link)
        self.record(112, stack_member={**link, 'stack_id': str(uuid.uuid4())}, status='recovering')
        self.sidecar()
        self.local_monitor()
        with patch.object(check.instances, 'ROOT', self.root), patch.object(lxc_apps, '_recheck_after_oci_operation'):
            app, = check.snapshot(self.root, self.configs)
            self.assertEqual([m['vmid'] for m in app['members']], [110, 111])
            self.assertEqual(len(self.status()['available']), 1)
            self.assertTrue(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])
            self.assertIs(management._interrupted_operation(ROOT, 111), False)
            self.assertIsNone(management._interrupted_operation(ROOT, 112))
            primary['stack']['members'][1]['installation_id'] = child['installation_id']
            (self.root / '110/oci-compose.json').write_text(json.dumps(primary))
            self.record(111, stack_member=link, pending_transaction='another installation')
            self.assertIsNone(management._interrupted_operation(ROOT, 111))
            self.assertIsNone(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])

    def test_startup_summary_waits_for_the_dependency_and_rechecks_once(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        child = self.record(111, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']},
                            pending_transaction='tx')
        self.sidecar()
        self.local_monitor()
        with patch.object(lxc_apps, '_oci_rechecks', set()), patch.object(threading, 'Thread') as worker, \
                patch.object(lxc_apps, '_emit_app_update_event') as event, patch.object(lxc_apps, 'check_app') as check_app:
            self.assertEqual(lxc_apps.emit_all_pending_updates(), 0)
            self.assertIsNone(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])
            worker.assert_called_once()
            event.assert_not_called()

            def poll(_):
                check_app.assert_not_called()
                if wait.call_count == 2:
                    child.pop('pending_transaction')
                    (self.root / '111/oci-compose.json').write_text(json.dumps(child))

            with patch.object(lxc_apps.time, 'sleep', side_effect=poll) as wait:
                worker.call_args.kwargs['target']()
            self.assertEqual(wait.call_count, 2)
            check_app.assert_called_once_with(110, 'app-110', force=True)
            self.assertFalse(lxc_apps._oci_rechecks)

    def test_a_dependency_enters_recovery_while_the_registry_is_answering(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        child = self.record(111, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']})
        self.sidecar()
        before = (self.apps / '110.json').read_bytes()

        def registry(vmid, **kwargs):
            if vmid == 111:
                (self.root / '111/oci-compose.json').write_text(json.dumps({**child, 'status': 'recovering'}))
            return {'installed_digest': OLD, 'latest_digest': NEW, 'update_available': vmid == 110}

        self.local_monitor()
        with patch.object(lxc_apps, '_fire_update_notification') as event, \
                patch.object(lxc_apps, '_recheck_after_oci_operation'), \
                patch.object(lxc_apps, '_oci_image_versions', side_effect=registry):
            result = lxc_apps.check_app(110, 'app-110', force=True)
            self.assertIsNone(result['apps'][0]['state']['update_available'])
            self.assertEqual((self.apps / '110.json').read_bytes(), before)
            event.assert_not_called()

    def test_schedule_defers_before_resolving_an_image_for_an_interrupted_stack(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        self.record(111, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']})
        with patch.object(check.instances, 'ROOT', self.root), \
                patch.object(management.os, 'geteuid', return_value=0), \
                patch.object(management.shutil, 'which', return_value='/usr/sbin/pct'), \
                patch.object(management, 'recover_automatically'), patch.object(management, '_move_legacy_seccomp'), \
                patch.object(management, 'saved_inventory', return_value=[{'vmid': 110, 'stack': True}]), \
                patch.object(management, '_image_too_recent', return_value=True) as registry, \
                patch.object(management, 'manage_instance') as manage:
            for vmid in (110, 111):
                path = self.root / str(vmid) / 'oci-compose.json'
                record = json.loads(path.read_text())
                for change in ({'status': 'recovering'}, {'pending_transaction': 'tx'},
                               {'pending_stack_transaction': 'stack-tx'}):
                    with self.subTest(vmid=vmid, change=change):
                        path.write_text(json.dumps({**record, **change}))
                        self.assertEqual(management.direct_management(
                            ROOT, 110, 'update', unattended=True, min_image_age_days=1), management.EXIT_PENDING)
                path.write_text(json.dumps(record))
            registry.assert_not_called()
            manage.assert_not_called()
            self.assertFalse(management._interrupted_operation(ROOT, 110))
            (self.root / '111/oci-compose.json').unlink()
            for missing in (True, False):
                if not missing:
                    self.record(111, pending_transaction='unrelated', stack_member={
                        'primary_vmid': 122, 'stack_id': str(uuid.uuid4())})
                self.assertEqual(management.direct_management(
                    ROOT, 110, 'update', unattended=True, min_image_age_days=1), management.EXIT_NOT_MATCHED)
            registry.assert_not_called()
            manage.assert_not_called()

    def test_schedule_checks_local_ownership_after_pending_markers_and_before_registry_queries(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        self.record(111, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']})
        self.sidecar()
        self.local_monitor()

        def run():
            return management.direct_management(ROOT, 110, 'update', unattended=True, min_image_age_days=1)

        with patch.object(check.instances, 'ROOT', self.root), \
                patch.object(management.os, 'geteuid', return_value=0), \
                patch.object(management.shutil, 'which', return_value='/usr/sbin/pct'), \
                patch.object(management, 'recover_automatically'), patch.object(management, '_move_legacy_seccomp'), \
                patch.object(check.instances, 'locked'), \
                patch.object(management, 'on_this_node', side_effect=lambda i: (self.configs / f'{i}.conf').is_file()), \
                patch.object(management, '_image_too_recent', return_value=True) as registry, \
                patch.object(management, 'manage_instance') as manage, \
                patch.object(lxc_apps, '_recheck_after_oci_operation'):
            for vmid in (110, 111):
                path = self.root / str(vmid) / 'oci-compose.json'
                conf = self.configs / f'{vmid}.conf'
                original = conf.read_text()
                record = json.loads(path.read_text())
                with self.subTest(vmid=vmid):
                    conf.write_text(f'#proxmenux-instance={uuid.uuid4()}\n[old]\n{original}')
                    self.assertEqual(run(), management.EXIT_NOT_MATCHED)
                    # A truncated file can begin at the snapshot itself.
                    conf.write_text(f'[old]\n{original}')
                    self.assertEqual(run(), management.EXIT_NOT_MATCHED)
                    self.assertFalse(self.status()['available'])
                    self.assertIsNone(lxc_apps._read_oci_record(vmid))
                    conf.unlink()
                    self.assertEqual(run(), management.EXIT_NOT_MATCHED)
                    path.write_text(json.dumps({**record, 'pending_transaction': 'tx'}))
                    self.assertEqual(run(), management.EXIT_PENDING)
                    # Notes edited in Proxmox lose the mark. The disks tell
                    # whether it is still the container of the record.
                    settings = 'arch: amd64\nrootfs: local-lvm:vm-{}-disk-0,size=8G\n'
                    seen = f"description: proxmenux-instance={record['installation_id']}\n" + settings.format(vmid)
                    path.write_text(json.dumps({**record, 'observed': {**record['observed'], 'config': seen}}))
                    conf.write_text('#my notes\n' + settings.format(vmid))
                    with patch.object(management, '_image_too_recent', return_value=True) as reached:
                        # The update cannot put back the mark of another member.
                        self.assertEqual(run(), management.EXIT_TOO_RECENT if vmid == 110 else management.EXIT_NOT_MATCHED)
                    self.assertEqual(reached.called, vmid == 110)
                    conf.write_text('#my notes\n' + settings.format(999))
                    self.assertEqual(run(), management.EXIT_NOT_MATCHED)
                    conf.write_text(original)
                    for status in ('installing', 'assembling', 'failed'):
                        path.write_text(json.dumps({**record, 'status': status}))
                        self.assertFalse(self.status()['available'])
                        self.assertIsNone(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])
                        self.assertEqual(run(), management.EXIT_BUSY if status != 'failed' else management.EXIT_NOT_MATCHED)
                    path.write_text(json.dumps(record))
            with patch.object(Path, 'read_bytes', side_effect=PermissionError()):
                self.assertEqual(run(), management.EXIT_FAILED)
            registry.assert_not_called()
            manage.assert_not_called()
            self.assertEqual(run(), management.EXIT_TOO_RECENT)
            registry.assert_called_once()

    def test_a_restored_stack_with_a_renumbered_dependency_discards_the_old_answer(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 112}]})
        self.record(112, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']})
        self.record(111)  # Its old VMID now belongs to another installation.
        self.local_monitor()
        with patch.object(lxc_apps, '_recheck_after_oci_operation') as recheck, \
                patch.object(lxc_apps, '_emit_app_update_event') as event:
            for stale in ({'members': {'111': {'installed_digest': OLD}}}, {'changed_members': [{'vmid': 111}]}):
                self.sidecar(**stale)
                self.assertFalse(self.status()['available'])
                self.assertIsNone(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])
                self.assertEqual(lxc_apps.emit_all_pending_updates(), 0)
            self.assertTrue(recheck.called)
            event.assert_not_called()
            self.sidecar(members={'112': {'installed_digest': OLD}}, changed_members=[{'vmid': 112}])
            self.assertEqual(len(self.status()['available']), 1)
            self.assertEqual(lxc_apps.emit_all_pending_updates(), 1)

    def test_a_dependency_with_edited_notes_keeps_the_update_of_its_stack(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        settings = 'arch: amd64\nrootfs: local-lvm:vm-{}-disk-0,size=8G\n'
        member = self.record(111, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']})
        member['observed']['config'] = (f"description: proxmenux-instance={member['installation_id']}\n"
                                        + settings.format(111))
        (self.root / '111/oci-compose.json').write_text(json.dumps(member))
        self.sidecar(members={}, changed_members=[])
        self.local_monitor()
        conf = self.configs / '111.conf'
        with patch.object(lxc_apps, '_recheck_after_oci_operation') as recheck, \
                patch.object(oci_instance_info, '_engine', return_value=check.instances), \
                patch.object(lxc_apps, '_emit_app_update_event'):
            conf.write_text('#my notes\n' + settings.format(111))
            self.assertTrue(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])
            self.assertEqual(lxc_apps.emit_all_pending_updates(), 1)
            recheck.assert_not_called()
            # The disks still identify this member, but the last check may
            # describe a different image or a tag it no longer follows.
            for saved in ({'installed_digest': NEW},
                          {'installed_digest': OLD, 'image_reference': 'example/app:previous'}):
                with self.subTest(saved=saved):
                    self.sidecar(members={'111': saved}, changed_members=[{'vmid': 111}])
                    recheck.reset_mock()
                    self.assertIsNone(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])
                    self.assertEqual(lxc_apps.emit_all_pending_updates(), 0)
                    recheck.assert_called()
            self.sidecar(members={'111': {'installed_digest': OLD, 'image_reference': 'example/app:latest'}},
                         changed_members=[{'vmid': 111}])
            recheck.reset_mock()
            self.assertEqual(lxc_apps.emit_all_pending_updates(), 1)
            recheck.assert_not_called()
            for other in ('#my notes\n' + settings.format(999),
                          f'#proxmenux-instance={uuid.uuid4()}\n' + settings.format(111)):
                conf.write_text(other)
                self.assertIsNone(lxc_apps.load_sidecar(110)['apps'][0]['state']['update_available'])
                self.assertEqual(lxc_apps.emit_all_pending_updates(), 0)

    def test_a_stack_image_changed_during_a_check_with_edited_member_notes(self):
        primary = self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        member = self.record(111, stack_member={'primary_vmid': 110, 'stack_id': primary['installation_id']})
        disk = 'arch: amd64\nrootfs: local-lvm:vm-111-disk-0,size=8G\n'
        member['observed']['config'] = f"description: proxmenux-instance={member['installation_id']}\n" + disk
        (self.configs / '111.conf').write_text('#edited notes\n' + disk)
        self.sidecar(members={'111': {'installed_digest': OLD}}, changed_members=[{'vmid': 111}])
        before = (self.apps / '110.json').read_bytes()
        self.local_monitor()

        def registry(vmid, **kwargs):
            if vmid == 111:
                return {'error': 'no OCI installation record for this container'}
            current = json.loads(path.read_text())
            current['observed']['image']['manifest_digest'] = NEW
            path.write_text(json.dumps(current))
            return {'installed_digest': OLD, 'latest_digest': NEW, 'update_available': True}

        for record in (primary, member):
            for original in (primary, member):
                (self.root / str(original['vmid']) / 'oci-compose.json').write_text(json.dumps(original))
            path = self.root / str(record['vmid']) / 'oci-compose.json'
            with self.subTest(vmid=record['vmid']), \
                    patch.object(oci_instance_info, '_engine', return_value=check.instances), \
                    patch.object(lxc_apps, '_oci_image_versions', side_effect=registry), \
                    patch.object(lxc_apps, '_fire_update_notification') as event, \
                    patch.object(lxc_apps, '_recheck_after_oci_operation') as recheck:
                result = lxc_apps.check_app(110, 'app-110', force=True)
                event.assert_not_called()
                self.assertEqual((self.apps / '110.json').read_bytes(), before)
                self.assertIsNone(result['apps'][0]['state']['update_available'])
                recheck.assert_called()

    def test_replaced_container_cannot_receive_a_late_answer_even_on_a_single_check(self):
        self.record(); self.sidecar()
        self.local_monitor()

        def registry(*args, **kwargs):
            (self.configs / '110.conf').write_text(f'#proxmenux-instance={uuid.uuid4()}\n')
            return {'installed_digest': OLD, 'latest_digest': NEW, 'update_available': True}

        with patch.object(lxc_apps, '_oci_image_versions', side_effect=registry), \
                patch.object(lxc_apps, '_fire_update_notification') as event:
            self.assertEqual(lxc_apps.check_app(110, 'app-110', force=True)['apps'], [])
            event.assert_not_called()

    def test_remote_or_deleted_guest_is_excluded(self):
        self.record(); self.sidecar(); (self.configs / '110.conf').unlink()
        self.assertEqual(self.status()['applications'], 0)
        self.assertFalse(self.status()['available'])

    def test_corrupt_ambiguous_or_symlinked_sidecars_are_unknown(self):
        self.record(); path = self.apps / '110.json'
        path.write_text('{broken')
        self.assertEqual(self.status()['unknown'], 1)
        data = self.sidecar(); data['apps'] *= 2; path.write_text(json.dumps(data))
        self.assertEqual(self.status()['unknown'], 1)
        path.unlink(); path.symlink_to(self.root / '110/oci-compose.json')
        self.assertEqual(self.status()['unknown'], 1)

    def test_stack_counts_once_and_follows_monitors_primary_tracking_rule(self):
        self.record(110, stack_member={'primary_vmid': 110}, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        self.record(111, stack_member={'primary_vmid': 110})
        self.sidecar(110, update_available=False); self.sidecar(111, update_available=True)
        self.assertEqual(self.status()['applications'], 1)
        self.assertFalse(self.status()['available'])
        self.sidecar(110)
        self.assertEqual([r['vmid'] for r in self.status()['available']], [110])

    def test_changed_member_tag_invalidates_the_result_even_with_the_same_digest(self):
        self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]})
        self.record(111, reference='example/db:2', stack_member={'primary_vmid': 110})
        member = {'installed_digest': OLD, 'image_reference': 'example/db:latest'}
        self.sidecar(members={'111': member})
        self.assertEqual(self.status()['unknown'], 1)
        self.assertFalse(self.status()['available'])
        member['image_reference'] = 'example/db:2'
        self.sidecar(members={'111': member})
        self.assertEqual(len(self.status()['available']), 1)

    def test_block_is_live_even_for_an_already_cached_stack_update(self):
        stack = {'members': [{'vmid': 110}, {'vmid': 111}]}
        self.record(110, stack=stack, deployment={'updates_blocked': True})
        self.record(111, stack_member={'primary_vmid': 110})
        self.sidecar(110, latest_tag='2.0')
        before = (self.apps / '110.json').read_bytes()
        status = self.status()
        self.assertEqual((status['applications'], status['unknown']), (1, 0))
        item, = status['available']
        self.assertTrue(item['updates_blocked'])
        self.assertEqual(item['version'], '2.0')
        path = self.root / '110/oci-compose.json'
        record = json.loads(path.read_text())
        record['deployment']['updates_blocked'] = False
        path.write_text(json.dumps(record))
        self.assertNotIn('updates_blocked', self.status()['available'][0])
        self.assertEqual(before, (self.apps / '110.json').read_bytes())

    def test_incomplete_stack_is_not_offered_for_update(self):
        self.record(110, stack={'members': [{'vmid': 110}, {'vmid': 111}]}); self.sidecar()
        self.assertFalse(self.status()['available'])
        self.assertEqual(self.status()['unknown'], 1)

    def test_real_bridge_calls_native_checker_and_publishes_its_sidecar(self):
        record = self.record(); self.sidecar(update_available=False)
        path = self.folder / 'check.sock'
        server = bridge._Server(str(path), bridge._Handler); server.apps = lxc_apps
        worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        result = {'installed_digest': OLD, 'installed_registry_digest': OLD,
                  'image_reference': 'example/app:latest', 'installed_version': '1.0',
                  'latest_version': '2.0', 'latest_digest': NEW, 'update_available': True}
        events = []
        with patch.object(bridge, '_root_peer', return_value=True), \
                patch.object(check, 'monitor_available', return_value=True), \
                patch.object(lxc_apps, '_APPS_DIR', str(self.apps)), \
                patch.object(lxc_apps, '_read_oci_record', return_value=record), \
                patch.object(lxc_apps, 'ensure_oci_registration'), \
                patch.object(lxc_apps, '_oci_image_versions', return_value=result) as native, \
                patch.object(lxc_apps, '_fire_update_notification') as notify, \
                patch.object(subprocess, 'run') as external:
            check.check(self.root, self.configs, path=path, progress=lambda *event: events.append(event))
        native.assert_called_once(); notify.assert_not_called(); external.assert_not_called()
        self.assertEqual(events[0], (0, 1)); self.assertEqual(events[-1], (1, 1))
        # The bridge stamps its result with the real clock, so read it at the real time too.
        available = check.cached(self.root, self.configs, apps=self.apps)['available']
        self.assertEqual([r['vmid'] for r in available], [110])
        self.assertFalse((self.root / '.update-check.json').exists())

    def test_missing_monitor_never_falls_back_to_registry_commands(self):
        self.record()
        with patch.object(check, 'monitor_available', return_value=False), patch.object(subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'Monitor'):
                check.check(self.root, self.configs)
        run.assert_not_called()

    def test_readonly_monitor_availability_rejects_non_private_endpoints(self):
        path = Mock(); path.parent.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)
        path.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=0)
        with patch.object(check.socket, 'socket'):
            self.assertTrue(check.monitor_available(path))
        path.lstat.return_value.st_mode |= 0o066
        self.assertFalse(check.monitor_available(path))
        path.lstat.return_value.st_mode = stat.S_IFREG | 0o600
        self.assertFalse(check.monitor_available(path))
        path.lstat.return_value.st_mode = stat.S_IFSOCK | 0o600
        path.parent.lstat.return_value.st_uid = 1000
        self.assertFalse(check.monitor_available(path))

    def test_socket_left_by_a_stopped_monitor_is_not_available(self):
        folder = Path(tempfile.mkdtemp(dir='/tmp')); self.addCleanup(lambda: __import__('shutil').rmtree(folder))
        folder.chmod(0o700); path = folder / 'check.sock'
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); listener.bind(str(path)); path.chmod(0o600)
        listener.listen(1)
        owner = SimpleNamespace(st_uid=0)
        real_lstat = Path.lstat
        def lstat(self):
            value = real_lstat(self)
            return SimpleNamespace(st_mode=value.st_mode, st_uid=owner.st_uid)
        with patch.object(Path, 'lstat', lstat):
            self.assertTrue(check.monitor_available(path))
            listener.close()  # The socket file stays, nothing listens.
            self.assertTrue(path.exists())
            self.assertFalse(check.monitor_available(path))

    def test_failed_application_keeps_no_older_result(self):
        self.record(); self.sidecar(update_available=True)
        self.assertEqual([r['vmid'] for r in self.status()['available']], [110])
        state = self.status(failed={110})
        self.assertEqual(state['available'], [])
        self.assertEqual(state['unknown'], 1)
        self.assertTrue(state['checked'])

    def test_full_or_closed_progress_pipe_does_not_abort_client(self):
        for error in (BlockingIOError(), BrokenPipeError()):
            with patch.object(check.os, 'write', side_effect=error), patch.object(check.sys, 'stdout'):
                check.emit_progress(1, 2)


class BridgeTests(unittest.TestCase):
    def module(self):
        module = Mock()
        module._read_oci_record.return_value = {'vmid': 110, 'installation_id': 'id-110', 'status': 'installed'}
        module._oci_secondary_member.return_value = False
        module.load_sidecar.return_value = {'apps': [{'id': 'native-app', 'installed_via': 'oci_image'},
                                                    {'id': 'other-app', 'installed_via': 'dpkg'}]}
        return module

    def test_only_native_oci_app_is_checked_without_unsolicited_notifications(self):
        module = self.module(); events = []
        bridge.check_applications(module, [{'vmid': 110, 'installation_id': 'id-110'}], events.append)
        module.check_app.assert_called_once_with(110, 'native-app', force=True, notify=False)
        self.assertEqual(events, [{'completed': 0, 'total': 1}, {'completed': 1, 'total': 1}, {'done': True, 'failed': []}])

    def test_replaced_guest_pending_operation_and_secondary_are_not_queried(self):
        for changes, secondary in (({'installation_id': 'replacement'}, False),
                                   ({'pending_transaction': {'operation': 'update'}}, False),
                                   ({'pending_stack_transaction': {'operation': 'update'}}, False),
                                   ({}, True)):
            module = self.module(); module._read_oci_record.return_value.update(changes)
            module._oci_secondary_member.return_value = secondary
            bridge.check_applications(module, [{'vmid': 110, 'installation_id': 'id-110'}], lambda _: None)
            module.check_app.assert_not_called()

    def test_dismissed_registration_is_not_reinvented(self):
        module = self.module(); module.load_sidecar.return_value = None
        bridge.check_applications(module, [{'vmid': 110, 'installation_id': 'id-110'}], lambda _: None)
        module.check_app.assert_not_called()

    def test_progress_advances_when_fast_app_finishes_before_first_slow_app(self):
        module = self.module(); release = threading.Event(); events = []
        module._read_oci_record.side_effect = lambda vmid: {
            'vmid': vmid, 'installation_id': f'id-{vmid}', 'status': 'installed'}
        def run(vmid, *args, **kwargs):
            if vmid == 110 and not release.wait(3):
                raise AssertionError('The fast app was blocked by the slow app')
        def report(event):
            events.append(event)
            if event.get('completed') == 1: release.set()
        module.check_app.side_effect = run
        bridge.check_applications(module, [{'vmid': 110, 'installation_id': 'id-110'},
                                          {'vmid': 111, 'installation_id': 'id-111'}], report)
        self.assertEqual(events, [{'completed': 0, 'total': 2}, {'completed': 1, 'total': 2},
                                  {'completed': 2, 'total': 2}, {'done': True, 'failed': []}])
        self.assertEqual(module.check_app.call_count, 2)

    def test_unexpected_failure_does_not_skip_other_apps_and_names_the_failed_app(self):
        module = self.module(); events = []
        module._read_oci_record.side_effect = lambda vmid: {
            'vmid': vmid, 'installation_id': f'id-{vmid}', 'status': 'installed'}
        module.check_app.side_effect = lambda vmid, *a, **kw: (_ for _ in ()).throw(RuntimeError()) if vmid == 110 else None
        bridge.check_applications(module, [{'vmid': 110, 'installation_id': 'id-110'},
                                          {'vmid': 111, 'installation_id': 'id-111'}], events.append)
        self.assertEqual(module.check_app.call_count, 2)
        self.assertEqual(events[-2], {'completed': 2, 'total': 2})
        self.assertEqual(events[-1], {'done': True, 'failed': [110]})

    def test_requests_cannot_specify_commands_images_paths_or_duplicate_guests(self):
        valid = {'vmid': 110, 'installation_id': 'id'}
        for request in ({'command': ['sh']}, {'applications': '110'}, {'applications': [valid, valid]},
                        {'applications': [{**valid, 'image': 'private:image'}]},
                        {'applications': [{**valid, 'vmid': '../110'}]},
                        {'applications': [{**valid, 'vmid': True}]}):
            with self.subTest(request=request), self.assertRaises(ValueError): bridge._applications(request)

    def test_client_disconnect_stops_before_next_application(self):
        module = self.module(); calls = []
        def report(event):
            calls.append(event)
            if event.get('completed') == 1: raise BrokenPipeError()
        with self.assertRaises(BrokenPipeError):
            bridge.check_applications(module, [{'vmid': 110, 'installation_id': 'id-110'},
                                               {'vmid': 111, 'installation_id': 'id-111'}], report)
        self.assertEqual(module.check_app.call_count, 1)

    def test_non_root_peers_are_rejected_before_reading_requests(self):
        handler = object.__new__(bridge._Handler); handler.request = Mock(); handler.rfile = Mock()
        with patch.object(bridge, '_root_peer', return_value=False): handler.handle()
        handler.rfile.readline.assert_not_called()

    def test_build_and_monitor_startup_include_bridge(self):
        scripts = ROOT.parent / 'AppImage/scripts'
        self.assertIn('oci_menu_bridge.py', (scripts / 'build_appimage.sh').read_text())
        self.assertIn('oci_menu_bridge.start(lxc_apps)', (scripts / 'flask_server.py').read_text())


if __name__ == '__main__':
    unittest.main()
