"""What the user changes in Proxmox on the disks, mounts and devices of a
container is kept by updates, Modify and stacks: a disk grown by part of a
GiB, the options of a mount or of the root disk, the fixed nodes of the
kernel, USB lines written by hand and an optional disk taken off its path."""

import copy
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'tests')]

import oci_instance_reconcile as reconcile  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_runtime_settings as runtime_settings  # noqa: E402
import oci_stack_modify as stack_modify  # noqa: E402
import oci_stack_replay  # noqa: E402
import oci_usb_passthrough as usb_passthrough  # noqa: E402
from oci_installation_state import disk_size_gb, existing_disk_size, sha  # noqa: E402
from test_modify_review import installation  # noqa: E402

INSTALLER = ROOT / 'remote' / 'install_oci.sh'
MARKER = '11111111-1111-1111-1111-111111111111'
SAVED = (f'description: proxmenux-instance={MARKER}\n'
         'rootfs: local-lvm:vm-106-disk-0,size=8G\n'
         'mp0: local-lvm:vm-106-disk-1,mp=/data,backup=1,size=16G\n'
         'mp1: local-lvm:vm-106-disk-2,mp=/cache,backup=1,size=4G\n'
         'unprivileged: 1\n').encode()


def record(config=SAVED):
    return {
        'vmid': 106, 'status': 'installed', 'installation_id': MARKER,
        'template': {'container_contract': {'volumes': [{'container_path': '/data', 'required': True},
                                                        {'container_path': '/cache', 'required': False}]}},
        'deployment': {'rootfs': {'storage': 'local-lvm', 'size_gb': 8}, 'devices': [],
                       'mounts': [{'type': 'managed-volume', 'container_path': '/data', 'source': 'local-lvm',
                                   'size_gb': 16, 'backup': True, 'read_only': False},
                                  {'type': 'managed-volume', 'container_path': '/cache', 'source': 'local-lvm',
                                   'size_gb': 4, 'backup': True, 'read_only': False}]},
        'observed': {'config': config.decode(), 'config_sha256': sha(config), 'archive_path': '/unused.tar',
                     'resolved_registry_digest': 'sha256:test', 'image': {'manifest_digest': 'sha256:test'}},
    }


def propose(saved, config):
    with (patch.object(reconcile.instances, 'identity', return_value=MARKER),
          patch.object(reconcile.instances, 'location', return_value=Path(__file__)),
          patch.object(reconcile.accelerators, 'capture', return_value={}),
          patch.object(reconcile.host_mounts, 'capture_sources', return_value={}),
          patch.object(reconcile.transaction, 'preflight')):
        return reconcile.propose(saved, config)


def node(gid=0):
    return {'path': '/dev/x', 'major': 10, 'minor': 200, 'uid': 0, 'gid': gid, 'mode': 0o666}


class DiskSizeTests(unittest.TestCase):
    def test_sizes_are_whole_gib_or_their_exact_fraction(self):
        for value, size in (('8G', 8), ('8704M', 8.5), ('8292M', 8.09765625), ('1T', 1024),
                            ('8388608K', 8), ('1000K', 1 / 1024), ('', None), ('8X', None)):
            with self.subTest(value=value):
                self.assertEqual(disk_size_gb(value), size)

    def test_an_existing_disk_takes_whole_mib_and_a_new_one_whole_gib(self):
        for value in (8, 8.5, 1 / 1024, 1024):
            self.assertTrue(existing_disk_size(value))
        for value in (0, -1, 8.0001, True, '8', None):
            self.assertFalse(existing_disk_size(value))

    def test_a_disk_grown_by_half_a_gib_is_adopted_with_its_size(self):
        grown = SAVED.replace(b'size=16G', b'size=16896M').replace(b'disk-0,size=8G', b'disk-0,size=8704M')
        proposal = propose(record(), grown)
        deployment = proposal['candidate']['deployment']
        self.assertEqual(deployment['mounts'][0]['size_gb'], 16.5)
        self.assertEqual(deployment['rootfs'], {'storage': 'local-lvm', 'size_gb': 8.5})

    def check(self, size, line, desired_size=None):
        saved, config = installation()
        saved['deployment']['mounts'] = [{'type': 'managed-volume', 'source': 'local-zfs', 'size_gb': size,
                                          'container_path': '/data', 'backup': True, 'read_only': False}]
        config += line
        saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config))
        candidate = copy.deepcopy(saved)
        if desired_size is not None:
            candidate['deployment']['mounts'].append({'type': 'managed-volume', 'source': 'local-zfs',
                                                      'size_gb': desired_size, 'container_path': '/extra',
                                                      'backup': True, 'read_only': False})
        return transaction.preflight(saved, candidate, config)

    def test_the_preflight_takes_the_exact_size_of_an_existing_disk(self):
        self.check(1.5, b'mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=1,size=1536M\n')

    def test_a_disk_created_new_still_takes_whole_gib(self):
        line = b'mp0: local-zfs:subvol-115-disk-1,mp=/data,backup=1,size=1536M\n'
        self.check(1.5, line, desired_size=2)
        with self.assertRaisesRegex(ValueError, 'valid backup setting and size'):
            self.check(1.5, line, desired_size=2.5)

    def test_the_installer_asks_for_whole_gib_only_when_it_creates_the_disk(self):
        text = INSTALLER.read_text()
        reuse = text.index('REUSE_KEY=$(jq -r --arg path "$TARGET"')
        check = text.index('[[ $SIZE =~ ^[0-9]+$ ]] || die "$(translate "Invalid volume size:") $TARGET"')
        create = text.index('MP_VALUE="${SOURCE}:${SIZE},mp=${TARGET}')
        self.assertLess(reuse, check)
        self.assertLess(check, create)
        self.assertEqual(text.count('Invalid volume size:") $TARGET"'), 1)

    def test_a_stack_member_keeps_the_exact_size_of_its_disks(self):
        member = StackReplayTests().member('mp0: local-lvm:vm-120-disk-1,mp=/data,backup=1,size=2560M\n',
                                           rootfs='local-lvm:vm-120-disk-0,size=4608M')
        plan = oci_stack_replay.normalize(member)['deployment']
        self.assertEqual(plan['mounts'][0]['size_gb'], 2.5)
        self.assertEqual(plan['rootfs']['size_gb'], 4.5)


class MountOptionTests(unittest.TestCase):
    def test_the_options_of_a_disk_changed_in_proxmox_are_adopted(self):
        changed = SAVED.replace(b'backup=1,size=16G', b'backup=1,size=16G,acl=1,mountoptions=noatime;discard')
        changed = changed.replace(b'disk-0,size=8G', b'disk-0,size=8G,mountoptions=lazytime')
        proposal = propose(record(), changed)
        deployment = proposal['candidate']['deployment']
        self.assertEqual(deployment['mounts'][0]['proxmox_options'], {'acl': '1', 'mountoptions': 'noatime;discard'})
        self.assertEqual(deployment['rootfs']['proxmox_options'], {'mountoptions': 'lazytime'})
        # The review says what was taken.
        self.assertIn('mp0: local-lvm:vm-106-disk-1 (16G, acl=1, mountoptions=noatime;discard)', proposal['details'])
        self.assertIn('rootfs: local-lvm:vm-106-disk-0 (8G, mountoptions=lazytime)', proposal['details'])

    def test_an_option_removed_in_proxmox_is_named(self):
        saved = SAVED.replace(b'backup=1,size=16G', b'backup=1,size=16G,acl=1')
        proposal = propose(record(saved), SAVED)
        self.assertIn('mp0: local-lvm:vm-106-disk-1 (16G, acl: removed in Proxmox)', proposal['details'])

    def test_a_quota_is_kept_on_a_privileged_container_only(self):
        quota = SAVED.replace(b'backup=1,size=16G', b'backup=1,size=16G,quota=1')
        with self.assertRaisesRegex(ValueError, 'Unsupported mount options'):
            propose(record(), quota)
        privileged = SAVED.replace(b'unprivileged: 1', b'unprivileged: 0')
        proposal = propose(record(privileged), privileged.replace(b'backup=1,size=16G', b'backup=1,size=16G,quota=1'))
        self.assertEqual(proposal['candidate']['deployment']['mounts'][0]['proxmox_options'], {'quota': '1'})

    def test_root_disk_options_an_earlier_version_did_not_record_come_from_the_container(self):
        live = SAVED.replace(b'disk-0,size=8G', b'disk-0,size=8G,acl=1,mountoptions=noatime')
        lost = record(live)
        transaction.with_root_disk_options(lost, live)
        self.assertEqual(lost['deployment']['rootfs']['proxmox_options'], {'acl': '1', 'mountoptions': 'noatime'})
        # What the record says is kept as it is.
        recorded = record(live)
        recorded['deployment']['rootfs']['proxmox_options'] = {'acl': '1'}
        transaction.with_root_disk_options(recorded, live)
        self.assertEqual(recorded['deployment']['rootfs']['proxmox_options'], {'acl': '1'})
        plain = record()
        transaction.with_root_disk_options(plain, SAVED)
        self.assertNotIn('proxmox_options', plain['deployment']['rootfs'])

    def runtime(self, deployment, config):
        with (patch.object(transaction.public_routes, 'check'), patch.object(transaction.runtime_settings, 'check'),
              patch.object(transaction, 'without_public_routes', side_effect=lambda config, vmid: config)):
            transaction.check_runtime_mounts(config, deployment)

    def test_the_new_container_must_have_the_options_of_the_record(self):
        deployment = {'vmid': 106, 'rootfs': {'storage': 'local-lvm', 'size_gb': 8,
                                              'proxmox_options': {'mountoptions': 'noatime'}},
                      'mounts': [{'type': 'managed-volume', 'container_path': '/data', 'source': 'local-lvm',
                                  'size_gb': 16, 'backup': True, 'read_only': False,
                                  'proxmox_options': {'acl': '1', 'replicate': '0'}}]}
        kept = (b'rootfs: local-lvm:vm-106-disk-0,size=8G,mountoptions=noatime\n'
                b'mp0: local-lvm:vm-106-disk-1,mp=/data,backup=1,size=16G,acl=1,replicate=0\n')
        self.runtime(deployment, kept)
        for lost in (kept.replace(b',acl=1', b''), kept.replace(b',mountoptions=noatime', b'')):
            with self.subTest(lost=lost), self.assertRaisesRegex(ValueError, 'source or options were not kept'):
                self.runtime(deployment, lost)

    def test_the_installer_applies_every_option_kept_for_proxmox(self):
        if not shutil.which('jq'):
            self.skipTest('jq is not installed')
        text = INSTALLER.read_text()
        start = text.index('proxmox_mount_options() {')
        function = text[start:text.index('\n}\n', start) + 3]
        for options, expected in (('{}', ''), ('{"shared":"1","replicate":"0"}', ',shared=1,replicate=0'),
                                  ('{"acl":"1","quota":"1","mountoptions":"noatime;nodev"}',
                                   ',acl=1,quota=1,mountoptions=noatime;nodev')):
            with self.subTest(options=options):
                result = subprocess.run(['bash', '-c', function + 'proxmox_mount_options "$1"', '_', options],
                                        capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stdout), (0, expected))
        for options in ('{"acl":"yes"}', '{"mountoptions":"sync"}', '{"size":"8G"}', '{"mountoptions":"noatime,x"}'):
            with self.subTest(options=options):
                result = subprocess.run(['bash', '-c', function + 'proxmox_mount_options "$1"', '_', options],
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)

    def test_the_root_disk_gets_its_options_after_it_becomes_privileged(self):
        text = INSTALLER.read_text()
        converted = text.index('msg_ok "$(translate "Container converted to privileged")"')
        applied = text.index('oci_quiet pct set "$VMID" --rootfs "${ROOTFS_VALUE}${ROOTFS_OPTIONS}"')
        self.assertLess(converted, applied)
        self.assertLess(applied, text.index('\ncapture_volume_seeds\n'))
        self.assertIn('.rootfs.proxmox_options // {}', text)

    def test_a_stack_member_keeps_the_options_of_its_disks(self):
        member = StackReplayTests().member('mp0: local-lvm:vm-120-disk-1,mp=/data,backup=1,size=2G,replicate=0,acl=1\n',
                                           rootfs='local-lvm:vm-120-disk-0,size=4G,mountoptions=noatime')
        plan = oci_stack_replay.normalize(member)['deployment']
        self.assertEqual(plan['mounts'][0]['proxmox_options'], {'replicate': '0', 'acl': '1'})
        self.assertEqual(plan['rootfs']['proxmox_options'], {'mountoptions': 'noatime'})
        plain = oci_stack_replay.normalize(StackReplayTests().member('mp0: local-lvm:vm-120-disk-1,mp=/data,size=2G\n'))
        self.assertNotIn('proxmox_options', plain['deployment']['mounts'][0])
        self.assertNotIn('proxmox_options', plain['deployment']['rootfs'])

    def test_a_projection_saved_before_the_options_were_kept_still_matches(self):
        member = StackReplayTests().member('mp0: local-lvm:vm-120-disk-1,mp=/data,backup=1,size=2G,replicate=0\n')
        projection = oci_stack_replay.normalize(member)
        self.assertEqual(oci_stack_replay.without_proxmox_options(projection)['deployment']['mounts'][0],
                         {k: v for k, v in projection['deployment']['mounts'][0].items() if k != 'proxmox_options'})


class StackReplayTests(unittest.TestCase):
    def member(self, line, rootfs='local-lvm:vm-120-disk-0,size=4G'):
        config = ('arch: amd64\ncores: 1\nhostname: broker\nmemory: 256\n'
                  'net0: name=eth0,bridge=vmbr0,ip=dhcp,hwaddr=AA:BB:CC:DD:EE:01\n'
                  f'rootfs: {rootfs}\nunprivileged: 1\n' + line)
        recipe = {'schema_version': 1, 'adapter': 'install_paperless_stack.sh', 'role': 'broker', 'files': []}
        return {'vmid': 120,
                'deployment': {'rootfs_replay': recipe,
                               'replay_profile': {'adapter': recipe['adapter'], 'role': recipe['role']}},
                'observed': {'config': config, 'config_sha256': hashlib.sha256(config.encode()).hexdigest()}}

    def test_fixed_kernel_nodes_of_a_member_are_translated(self):
        projection = {'native_devices': [{'key': 'dev0', 'value': '/dev/net/tun'},
                                         {'key': 'dev1', 'value': 'path=/dev/sr0,mode=0660,uid=1000'}]}
        devices = oci_stack_replay.translated_devices(projection)
        self.assertEqual([(d['host_path'], d['kind']) for d in devices],
                         [('/dev/net/tun', 'character-device'), ('/dev/sr0', 'block-device')])
        self.assertEqual(devices[1]['uid'], 1000)


class DeviceTests(unittest.TestCase):
    def test_fixed_kernel_nodes_are_adopted_with_their_kind(self):
        with patch.object(reconcile.gpu_devices, 'snapshot', return_value=node(gid=36)):
            for value, kind in (('/dev/net/tun', 'character-device'), ('path=/dev/fuse,mode=0666', 'character-device'),
                                ('path=/dev/kvm,gid=36', 'character-device'), ('/dev/video0', 'character-device'),
                                ('/dev/sg1', 'character-device'), ('path=/dev/sr0,uid=1000', 'block-device')):
                with self.subTest(value=value):
                    device = reconcile._device('dev3', value)
                    self.assertEqual(device['kind'], kind)
                    self.assertNotIn('drm_vendor_ids', device)
            self.assertEqual(reconcile._device('dev3', 'path=/dev/kvm,gid=36')['gid_strategy'], 'host-device-gid')
            self.assertEqual(reconcile._device('dev3', 'path=/dev/sr0,uid=1000')['uid'], 1000)
            with self.assertRaisesRegex(ValueError, 'Device GID does not match the host'):
                reconcile._device('dev3', 'path=/dev/net/tun,gid=5')
            with self.assertRaisesRegex(ValueError, 'Device outside the supported profiles'):
                reconcile._device('dev3', '/dev/mem')

    def test_a_device_added_in_proxmox_is_adopted_before_an_update(self):
        added = SAVED + b'dev0: /dev/net/tun\n'
        with patch.object(reconcile.gpu_devices, 'snapshot', return_value=node()):
            proposal = propose(record(), added)
        device, = proposal['candidate']['deployment']['devices']
        self.assertEqual((device['host_path'], device['kind']), ('/dev/net/tun', 'character-device'))
        self.assertEqual(proposal['details'], ['dev0: /dev/net/tun'])

    def test_the_installer_passes_the_owner_of_a_block_device(self):
        text = INSTALLER.read_text()
        block = text[text.index('    block-device)\n'):text.index('    character-device-tree)\n')]
        self.assertIn("DEVICE_UID=$(jq -r '.uid // empty' <<<\"$DEVICE\")", block)
        self.assertIn('add_device "$HOST_PATH" block "$MODE" "$GID_STRATEGY" "$DENY_WRITE" "$DEVICE_UID"', block)

    def test_a_stack_member_records_its_fixed_kernel_nodes(self):
        saved = {'vmid': 130, 'installation_id': MARKER, 'template': {},
                 'observed': {'archive_path': '/a', 'resolved_registry_digest': 'sha256:x', 'image': {}},
                 'deployment': {'mounts': [], 'devices': [
                     {'kind': 'block-device', 'host_path': '/dev/sr1', 'container_path': '/dev/sr1'},
                     {'kind': 'usb', 'id': 'stick'}]}}
        written = {}
        entries = {'mp': {}, 'dev': {'dev0': '/dev/net/tun', 'dev1': 'path=/dev/sr0'}}
        with (patch.object(stack_modify.instances, 'read', return_value=saved),
              patch.object(stack_modify.instances, 'observe', return_value={}),
              patch.object(stack_modify.instances, 'write', side_effect=lambda path, data: written.update(data)),
              patch.object(stack_modify.instances, 'location', return_value=Path('/x')),
              patch.object(stack_modify, 'entries', side_effect=lambda vmid, kind: entries[kind]),
              patch.object(stack_modify, 'snapshot'),
              patch.object(reconcile.gpu_devices, 'snapshot', return_value=node())):
            stack_modify.register(Path('/root'), 130)
        self.assertEqual([(d.get('host_path'), d['kind']) for d in written['deployment']['devices']],
                         [(None, 'usb'), ('/dev/net/tun', 'character-device'), ('/dev/sr0', 'block-device')])


class HandWrittenUsbLineTests(unittest.TestCase):
    LINES = (f'{usb_passthrough.USB_ALLOW}\n'
             f'{usb_passthrough.USB_MOUNT}\n'
             'lxc.mount.entry: /dev/ttyUSB0 dev/ttyUSB0 none bind,optional,create=file\n')

    def test_usb_lines_written_by_hand_are_kept_as_the_user_wrote_them(self):
        config = SAVED + self.LINES.encode()
        custom = transaction.custom_lxc(record(), config)
        self.assertEqual(custom, self.LINES.splitlines())
        proposal = propose(record(), config)
        deployment = proposal['candidate']['deployment']
        self.assertEqual(deployment['custom_lxc'], self.LINES.splitlines())
        # The engine checks only the lines of the devices it passes itself.
        usb_passthrough.check(runtime_settings.without_custom_lxc(config, deployment), deployment)

    def test_the_lines_of_a_recorded_usb_device_stay_the_engines(self):
        saved = record()
        saved['deployment']['devices'] = [{'kind': 'usb', 'id': 'stick', 'container_path': '/dev/bus/usb',
                                           'usb': {'vendor': '1a2b', 'product': '3c4d', 'port': '1-2'}}]
        engine = '\n'.join(usb_passthrough.lines(saved['deployment'])) + '\n'
        config = SAVED + engine.encode()
        saved['observed'].update(config=config.decode(), config_sha256=sha(config))
        self.assertEqual(transaction.custom_lxc(saved, config), [])
        hand = 'lxc.mount.entry: /dev/ttyUSB0 dev/ttyUSB0 none bind,optional,create=file'
        self.assertEqual(transaction.custom_lxc(saved, config + hand.encode() + b'\n'), [hand])

    def test_hand_lines_the_engine_writes_after_a_usb_device_is_added_are_the_engines(self):
        saved = record()
        saved['deployment']['custom_lxc'] = self.LINES.splitlines()
        stick = {'kind': 'usb', 'id': 'stick', 'container_path': '/dev/bus/usb',
                 'usb': {'vendor': '1a2b', 'product': '3c4d', 'port': '1-2'}}
        saved['deployment']['devices'] = [stick]
        candidate = transaction.without_engine_lxc(saved)
        hand = 'lxc.mount.entry: /dev/ttyUSB0 dev/ttyUSB0 none bind,optional,create=file'
        self.assertEqual(candidate['deployment']['custom_lxc'], [hand])
        # What the installer writes: the engine's lines, then the user's.
        written = SAVED + ('\n'.join([*usb_passthrough.lines(candidate['deployment']),
                                      *candidate['deployment']['custom_lxc']]) + '\n').encode()
        usb_passthrough.check(runtime_settings.without_custom_lxc(written, candidate['deployment']),
                              candidate['deployment'])

    def test_a_tmpfs_line_the_recipe_now_declares_is_the_engines(self):
        line = 'lxc.mount.entry: tmpfs tmp tmpfs rw,nosuid,size=64M,create=dir 0 0'
        saved = record()
        saved['deployment'].update(custom_lxc=[line], tmpfs_mounts=[
            {'container_path': '/tmp', 'size_mb': 64, 'mount_options': ['rw', 'nosuid']}])
        self.assertNotIn('custom_lxc', transaction.without_engine_lxc(saved)['deployment'])

    def test_a_custom_line_is_taken_out_once_for_each_copy_a_deployment_carries(self):
        engine, hand = usb_passthrough.USB_ALLOW, 'lxc.cap.drop: sys_time'
        config = f'arch: amd64\n{engine}\n{engine}\n{hand}\n'.encode()
        first, second = {'custom_lxc': [engine, hand]}, {'custom_lxc': [engine]}
        self.assertEqual(runtime_settings.without_custom_lxc(config, first, second),
                         f'arch: amd64\n{engine}\n'.encode())


class DetachedDiskTests(unittest.TestCase):
    def detached(self, key, volume):
        lines = [line for line in SAVED.splitlines(keepends=True) if not line.startswith(key.encode())]
        return b''.join(lines) + f'unused0: {volume}\n'.encode()

    def test_an_optional_disk_taken_off_its_path_leaves_the_record_and_stays_unused(self):
        proposal = propose(record(), self.detached('mp1', 'local-lvm:vm-106-disk-2'))
        candidate = proposal['candidate']
        self.assertEqual([m['container_path'] for m in candidate['deployment']['mounts']], ['/data'])
        self.assertEqual(proposal['details'], [
            'mp1: local-lvm:vm-106-disk-2 (removed from the container in Proxmox)',
            'unused0: local-lvm:vm-106-disk-2 (disk detached in Proxmox)'])

    def test_a_disk_taken_off_a_required_path_is_refused(self):
        # The refusal names the path.
        with self.assertRaisesRegex(ValueError, 'Required persistent paths cannot be removed: /data$'):
            propose(record(), self.detached('mp0', 'local-lvm:vm-106-disk-1'))

    def test_a_host_directory_taken_off_a_required_path_is_refused(self):
        saved = SAVED.replace(b'mp0: local-lvm:vm-106-disk-1,mp=/data,backup=1,size=16G',
                              b'mp0: /srv/data,mp=/data')
        bound = record(saved)
        bound['deployment']['mounts'][0] = {'type': 'host-bind', 'container_path': '/data', 'source': '/srv/data',
                                            'backup': False, 'read_only': False}
        removed = b''.join(line for line in saved.splitlines(keepends=True) if not line.startswith(b'mp0'))
        with self.assertRaisesRegex(ValueError, 'Required persistent paths cannot be removed'):
            propose(bound, removed)

    def test_a_disk_that_is_gone_is_still_refused(self):
        removed = b''.join(line for line in SAVED.splitlines(keepends=True) if not line.startswith(b'mp1'))
        with self.assertRaisesRegex(ValueError, 'mp1'):
            propose(record(), removed)


if __name__ == '__main__':
    unittest.main()
