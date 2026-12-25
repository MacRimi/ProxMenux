"""What the user changes in Proxmox on the disks, mounts and devices of a
container is kept by updates, Modify and stacks: a disk grown by part of a
GiB, the options of a mount or of the root disk, the fixed nodes of the
kernel, USB lines written by hand and an optional disk taken off its path."""

import copy
import hashlib
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'remote'), str(ROOT / 'tests')]

import lxc_hardware  # noqa: E402
import oci_instance_reconcile as reconcile  # noqa: E402
import oci_native_modify  # noqa: E402
import oci_resource_modify  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_runtime_settings as runtime_settings  # noqa: E402
import oci_stack_modify as stack_modify  # noqa: E402
import oci_stack_replay  # noqa: E402
import oci_update_current  # noqa: E402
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

    SOUND = ('/dev/snd/controlC0', '/dev/snd/hwC0D0', '/dev/snd/hwC0D3', '/dev/snd/pcmC0D0c',
             '/dev/snd/pcmC0D0p', '/dev/snd/pcmC0D3p', '/dev/snd/seq', '/dev/snd/timer',
             '/dev/snd/midiC1D0', '/dev/snd/comprC0D2', '/dev/snd/umpC2D0', '/dev/snd/controlC12')

    def sound_lines(self):
        return ''.join(f'dev{index}: path={path},mode=0660,deny-write=0,gid=29\n'
                       for index, path in enumerate(self.SOUND[:8])).encode()

    def test_alsa_nodes_are_known_and_their_directory_is_not(self):
        for path in self.SOUND:
            with self.subTest(path=path):
                self.assertTrue(lxc_hardware.known_path(path))
                self.assertTrue(reconcile.gpu_devices.known_path(path))
        for path in ('/dev/snd', '/dev/snd/', '/dev/snd/../sda', '/dev/snd/pcmC0D0p/../../sda',
                     '/dev/snd/by-id/usb-Audio-00', '/dev/snd/by-path', '/dev/snd/controlC',
                     '/dev/snd/pcmC0D0', '/dev/snd/pcmC0D0x', '/dev/snd/hwC0', '/dev/snd/seq2'):
            with self.subTest(path=path):
                self.assertFalse(lxc_hardware.known_path(path))
                self.assertFalse(reconcile.gpu_devices.known_path(path))
        with patch.object(lxc_hardware, 'Path') as stat:
            with self.assertRaisesRegex(ValueError, 'outside the supported profiles'):
                lxc_hardware.device_snapshot('/dev/snd/../sda')
            stat.assert_not_called()

    def test_an_alsa_line_with_the_audio_group_is_adopted(self):
        audio = {**node(gid=29), 'mode': 0o660}
        with patch.object(reconcile.gpu_devices, 'snapshot', return_value=audio):
            device = reconcile._device('dev0', 'path=/dev/snd/controlC0,mode=0660,deny-write=0,gid=29')
            self.assertEqual((device['kind'], device['mode'], device['gid_strategy'], device['deny_write']),
                             ('character-device', '0660', 'host-device-gid', False))
            with self.assertRaisesRegex(ValueError, 'Device GID does not match the host'):
                reconcile._device('dev0', 'path=/dev/snd/controlC0,mode=0660,gid=5')

    def test_an_update_keeps_the_alsa_lines_as_they_are(self):
        config = SAVED + self.sound_lines()
        audio = {**node(gid=29), 'mode': 0o660}
        with patch.object(reconcile.gpu_devices, 'snapshot', return_value=audio):
            proposal = propose(record(), config)
            deployment = proposal['candidate']['deployment']
            self.assertEqual([d['host_path'] for d in deployment['devices']], list(self.SOUND[:8]))
            # The lines the update writes are the ones the container has.
            self.assertEqual(set(reconcile.gpu_devices.check(config, deployment)), set(self.SOUND[:8]))
            changed = config.replace(b'path=/dev/snd/seq,mode=0660', b'path=/dev/snd/seq,mode=0666')
            with self.assertRaisesRegex(ValueError, 'permissions were not kept'):
                reconcile.gpu_devices.check(changed, deployment)

    def test_a_stack_member_keeps_its_alsa_lines(self):
        projection = {'native_devices': [{'key': key, 'value': value} for key, value in
                                         (line.split(': ', 1) for line in self.sound_lines().decode().splitlines())]}
        devices = oci_stack_replay.translated_devices(projection)
        self.assertEqual([(d['host_path'], d['kind'], d['mode'], d['gid_strategy']) for d in devices],
                         [(path, 'character-device', '0660', 'host-device-gid') for path in self.SOUND[:8]])

    # What the converter records for `devices: - /dev/snd:/dev/snd`.
    SOUND_TREE = {'id': 'device-snd', 'kind': 'character-device-tree', 'purpose': 'audio',
                  'host_path': '/dev/snd', 'container_path': '/dev/snd', 'mode': 'preserve-host',
                  'deny_write': False, 'gid_strategy': 'host-device-gid'}

    def sound_tree_record(self, lines=None):
        saved, config = installation()
        config += self.sound_lines() if lines is None else lines
        saved['deployment']['devices'] = [dict(self.SOUND_TREE)]
        saved['observed'].update(config=config.decode(), config_sha256=transaction.sha(config))
        return saved, config

    def sound_host(self):
        audio = {**node(gid=29), 'mode': 0o660}
        return (patch.object(reconcile.gpu_devices, 'snapshot', return_value=audio),
                patch.object(reconcile.gpu_devices, 'sound_paths', return_value=list(self.SOUND[:8])))

    def test_a_compose_sound_tree_is_rebuilt_with_one_entry_per_node(self):
        saved, config = self.sound_tree_record()
        snapshot, paths = self.sound_host()
        with snapshot, paths:
            candidate = transaction.candidate_contract(saved, 'update')
            devices = candidate['deployment']['devices']
            self.assertEqual([(d['kind'], d['host_path'], d['container_path'], d['mode'], d['gid_strategy'],
                               d['deny_write']) for d in devices],
                             [('character-device', path, path, 'preserve-host', 'host-device-gid', False)
                              for path in self.SOUND[:8]])
            self.assertEqual(len({d['id'] for d in devices}), 8)
            # The saved record and the rebuilt one both match the container.
            for deployment in (saved['deployment'], candidate['deployment']):
                self.assertEqual(set(transaction.gpu_devices.planned(deployment)), set(self.SOUND[:8]))
                self.assertEqual(set(transaction.gpu_devices.check(config, deployment)), set(self.SOUND[:8]))
            with (patch.object(transaction, 'external_changes', return_value={}),
                  patch.object(transaction, 'refuse_high_availability')):
                transaction.preflight(saved, candidate, config)
            # Running it again changes nothing.
            again = transaction.with_sound_nodes(copy.deepcopy(candidate))
            self.assertEqual(again['deployment']['devices'], devices)
            self.assertEqual(reconcile.gpu_devices.sound_nodes(devices), devices)

    def test_a_modify_and_an_adoption_keep_the_sound_nodes(self):
        saved, config = self.sound_tree_record()
        snapshot, paths = self.sound_host()
        with snapshot, paths:
            proposal = {'operation': 'recreate', 'candidate': copy.deepcopy(saved)}
            candidate = transaction.candidate_contract(saved, 'recreate', proposal)
            self.assertEqual([d['host_path'] for d in candidate['deployment']['devices']], list(self.SOUND[:8]))
            # A device added in Proxmox is adopted, checked against the tree.
            changed = config + b'dev8: /dev/net/tun\n'
            with (patch.object(reconcile.instances, 'identity', return_value=saved['installation_id']),
                  patch.object(reconcile.instances, 'location', return_value=Path(__file__)),
                  patch.object(reconcile.host_mounts, 'capture_sources', return_value={}),
                  patch.object(reconcile, 'refuse_pending'),
                  patch.object(transaction, 'external_changes', return_value={}),
                  patch.object(transaction, 'refuse_high_availability')):
                adopted = reconcile.propose(saved, changed)['candidate']['deployment']['devices']
            self.assertEqual([d['host_path'] for d in adopted], ['/dev/snd', '/dev/net/tun'])

    def test_only_the_alsa_nodes_of_the_host_are_taken(self):
        def lstat(path):
            kind = stat.S_IFLNK if path == '/dev/snd/controlC1' else stat.S_IFDIR if '/by-' in path else stat.S_IFCHR
            return SimpleNamespace(st_mode=kind | 0o660)
        names = ['by-id', 'by-path', 'controlC0', 'controlC1', 'pcmC0D0p', 'seq', 'timer', 'README']
        with (patch.object(reconcile.gpu_devices.os, 'listdir', return_value=names),
              patch.object(reconcile.gpu_devices.os, 'lstat', side_effect=lstat)):
            self.assertEqual(reconcile.gpu_devices.sound_paths(),
                             ['/dev/snd/controlC0', '/dev/snd/pcmC0D0p', '/dev/snd/seq', '/dev/snd/timer'])
        with patch.object(reconcile.gpu_devices.os, 'listdir', side_effect=FileNotFoundError):
            self.assertEqual(reconcile.gpu_devices.sound_paths(), [])

    # The by-path and by-id links of the host, as earlier installs passed
    # them beside the nodes: stat without -L gave each the mode and owner of
    # the link itself.
    LINKS = {'/dev/snd/by-path/pci-0000:00:1f.3': '/dev/snd/controlC0',
             '/dev/snd/by-id/usb-Audio-00': '/dev/snd/pcmC0D0p'}

    def link_lines(self, links, first=8):
        return ''.join(f'dev{first + index}: path={path},mode=0777,deny-write=0,gid=0\n'
                       for index, path in enumerate(links)).encode()

    def sound_links(self, targets):
        """The host resolving the given links; any other path as it is."""
        realpath, lstat = reconcile.gpu_devices.os.path.realpath, reconcile.gpu_devices.os.stat

        def resolve(path, *args, **kwargs):
            return targets.get(path) or realpath(path, *args, **kwargs)

        def node_stat(path, *args, **kwargs):
            if isinstance(path, str) and path.startswith('/dev/snd/'):
                return SimpleNamespace(st_mode=(stat.S_IFDIR if path.endswith('/dir') else stat.S_IFCHR) | 0o660)
            return lstat(path, *args, **kwargs)
        return (patch.object(reconcile.gpu_devices.os.path, 'realpath', side_effect=resolve),
                patch.object(reconcile.gpu_devices.os, 'stat', side_effect=node_stat))

    def test_sound_links_to_passed_nodes_are_left_out(self):
        saved, config = self.sound_tree_record(self.sound_lines() + self.link_lines(self.LINKS))
        snapshot, paths = self.sound_host()
        realpath, node_stat = self.sound_links(self.LINKS)
        with snapshot, paths, realpath, node_stat:
            candidate = transaction.candidate_contract(saved, 'update')
            self.assertEqual([d['host_path'] for d in candidate['deployment']['devices']], list(self.SOUND[:8]))
            for deployment in (saved['deployment'], candidate['deployment']):
                self.assertEqual(set(transaction.gpu_devices.planned(deployment)), set(self.SOUND[:8]))
                self.assertEqual(set(transaction.gpu_devices.check(config, deployment)), set(self.SOUND[:8]))
            with (patch.object(transaction, 'external_changes', return_value={}),
                  patch.object(transaction, 'refuse_high_availability')):
                transaction.preflight(saved, candidate, config)
            # A stack member translates the nodes and leaves the links out.
            projection = {'native_devices': [{'key': key, 'value': value} for key, value in
                                             (line.split(': ', 1) for line in config.decode().splitlines()
                                              if line.startswith('dev'))]}
            self.assertEqual([d['host_path'] for d in oci_stack_replay.translated_devices(projection)],
                             list(self.SOUND[:8]))

    def test_a_sound_link_outside_the_passed_nodes_is_refused_by_name(self):
        links = {'/dev/snd/by-path/pci-0000:01:00.1': '/dev/snd/controlC1',
                 '/dev/snd/by-id/usb-Other-00': '/dev/sda',
                 '/dev/snd/by-id/usb-Folder-00': '/dev/snd/dir',
                 '/dev/snd/by-path/platform-gone': None}
        targets = {**self.LINKS, **links}
        snapshot, paths = self.sound_host()
        realpath, node_stat = self.sound_links(targets)
        with snapshot, paths, realpath, node_stat:
            for link in links:
                with self.subTest(link=link):
                    saved, config = self.sound_tree_record(
                        self.sound_lines() + self.link_lines(self.LINKS) + self.link_lines([link], first=10))
                    with self.assertRaisesRegex(ValueError, f'do not match the saved record: {re.escape(link)}$'):
                        transaction.gpu_devices.check(config, saved['deployment'])
            # A link not under by-path or by-id is no alias either.
            saved, config = self.sound_tree_record(self.sound_lines() + b'dev8: path=/dev/snd/audio,mode=0660\n')
            with patch.dict(targets, {'/dev/snd/audio': '/dev/snd/controlC0'}):
                with self.assertRaisesRegex(ValueError, 'do not match the saved record: /dev/snd/audio$'):
                    transaction.gpu_devices.check(config, saved['deployment'])

    def test_a_cpu_or_ram_edit_of_a_sound_tree_record_stays_in_place(self):
        saved, config = self.sound_tree_record(self.sound_lines() + self.link_lines(self.LINKS))
        proposal = copy.deepcopy(saved)
        proposal['deployment']['resources']['memory_mb'] = 768
        snapshot, paths = self.sound_host()
        realpath, node_stat = self.sound_links(self.LINKS)
        with snapshot, paths, realpath, node_stat:
            desired = transaction.candidate_contract(saved, 'recreate', {'operation': 'recreate', 'candidate': proposal})
            self.assertEqual([d['host_path'] for d in desired['deployment']['devices']], list(self.SOUND[:8]))
            self.assertEqual(oci_resource_modify.changes(saved, desired, config), {'memory': '768'})
            self.assertEqual(oci_native_modify.changes(saved, desired, config), {'resources'})
            self.assertEqual(oci_update_current.in_place_changes(saved, desired, config, 'recreate'),
                             ('resources', {'memory': '768'}))
            with (patch.object(transaction, 'external_changes', return_value={}),
                  patch.object(transaction, 'refuse_high_availability')):
                operation = oci_native_modify.plan(saved, desired, config)
                self.assertEqual((operation['values'], operation['delete'], operation['restart']),
                                 ({'memory': '768'}, [], False))
                # A device added as well rewrites the device lines without the links.
                proposal['deployment']['devices'].append(
                    {'id': 'tun', 'kind': 'character-device', 'host_path': '/dev/net/tun',
                     'container_path': '/dev/net/tun', 'mode': '0666', 'gid_strategy': 'none'})
                desired = transaction.candidate_contract(saved, 'recreate', {'operation': 'recreate', 'candidate': proposal})
                operation = oci_native_modify.plan(saved, desired, config)
                self.assertEqual(sorted(operation['delete']), ['dev8', 'dev9'])
                self.assertEqual(sorted(operation['values']), ['dev0', 'dev1', 'dev10', 'dev2', 'dev3', 'dev4',
                                                               'dev5', 'dev6', 'dev7', 'memory'])

    def test_other_device_trees_are_not_migrated(self):
        snapshot, paths = self.sound_host()
        trees = [dict(self.SOUND_TREE, id='dvb', host_path='/dev/dvb', container_path='/dev/dvb'),
                 dict(self.SOUND_TREE, container_path='/dev/snd2')]
        with snapshot, paths:
            for tree in trees:
                with self.subTest(tree=tree['host_path'] + ':' + tree['container_path']):
                    self.assertEqual(reconcile.gpu_devices.sound_nodes([tree]), [tree])
                    with self.assertRaisesRegex(ValueError, 'outside the supported profiles'):
                        transaction.gpu_devices.planned({'devices': [tree]})
        # A host without ALSA nodes keeps the tree, refused as before.
        with patch.object(reconcile.gpu_devices, 'sound_paths', return_value=[]):
            self.assertEqual(reconcile.gpu_devices.sound_nodes([self.SOUND_TREE]), [self.SOUND_TREE])
            with self.assertRaisesRegex(ValueError, 'outside the supported profiles'):
                transaction.gpu_devices.planned({'devices': [self.SOUND_TREE]})

    def test_the_installer_passes_the_nodes_of_a_tree_without_its_links(self):
        text = INSTALLER.read_text()
        tree = text[text.index('    character-device-tree)\n'):]
        tree = tree[:tree.index('      ;;\n')]
        self.assertIn("[[ -c $path && ! -L $path ]] && printf '%s\\n' \"$path\"", tree)
        listing = tree[tree.index('find "$HOST_PATH"'):tree.index('done | sort') + len('done | sort')]
        temporary = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, temporary)
        (temporary / 'by-id').mkdir()
        (temporary / 'by-id' / 'link').symlink_to('/dev/null')
        (temporary / 'null-link').symlink_to('/dev/null')
        for host_path, expected in ((str(temporary), ''), ('/dev/null', '/dev/null\n')):
            with self.subTest(host_path=host_path):
                result = subprocess.run(['bash', '-c', listing], env={'HOST_PATH': host_path, 'PATH': '/usr/bin:/bin'},
                                        capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout, expected)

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
