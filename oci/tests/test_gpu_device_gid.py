"""Keep recorded LXC device-node GIDs distinct from host device ownership."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))

import oci_gpu_devices as devices
import oci_accelerators as accelerators


HOST = {
    'path': '/dev/dri/renderD128', 'major': 226, 'minor': 128,
    'uid': 0, 'gid': 993, 'mode': 0o660,
    'vendor': '0x8086', 'pci_path': '/sys/devices/pci0000:00/0000:00:02.0',
}
DEPLOYMENT = {'devices': [{
    'kind': 'character-device', 'host_path': '/dev/dri/renderD128',
    'container_path': '/dev/dri/renderD128', 'gid_strategy': 'host-device-gid',
    'mode': '0660', 'drm_vendor_ids': ['0x8086', '0x1002'],
}]}
SAVED_CONFIG = 'dev0: path=/dev/dri/renderD128,mode=0660,deny-write=0,gid=44\n'
CURRENT_CONFIG = SAVED_CONFIG.encode()


class ContainerDeviceGidTests(unittest.TestCase):
    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_recorded_guest_gid_is_carried_to_update_and_still_checks_host_identity(self, _snapshot):
        record = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]},
                  'observed': {'config': SAVED_CONFIG}}
        candidate = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]}}

        devices.preserve_recorded_container_gids(record, candidate, CURRENT_CONFIG)

        self.assertEqual(record['deployment']['devices'][0]['container_gid'], 44)
        self.assertEqual(candidate['deployment']['devices'][0]['container_gid'], 44)
        self.assertEqual(devices.check(CURRENT_CONFIG, record['deployment'])['/dev/dri/renderD128'], HOST)
        self.assertEqual(devices.check(CURRENT_CONFIG, candidate['deployment'])['/dev/dri/renderD128'], HOST)

    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_a_guest_gid_changed_in_proxmox_is_kept(self, _snapshot):
        record = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0], container_gid=44)]},
                  'observed': {'config': SAVED_CONFIG}}
        candidate = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]}}
        # Written from the Proxmox interface, without `path=`.
        changed = b'dev0: /dev/dri/renderD128,mode=0660,deny-write=0,gid=45\n'

        devices.preserve_recorded_container_gids(record, candidate, changed)

        self.assertEqual(record['deployment']['devices'][0]['container_gid'], 45)
        self.assertEqual(candidate['deployment']['devices'][0]['container_gid'], 45)
        self.assertEqual(devices.check(changed, candidate['deployment'])['/dev/dri/renderD128'], HOST)

    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_an_nvidia_application_keeps_its_device_gids_and_can_be_updated(self, _snapshot):
        nvidia = {'id': 'nvidia-runtime', 'kind': 'nvidia-runtime', 'purpose': 'nvidia-cuda'}
        record = {'deployment': {'devices': [dict(nvidia), dict(DEPLOYMENT['devices'][0])]},
                  'observed': {'config': SAVED_CONFIG}}
        candidate = {'deployment': {'devices': [dict(nvidia), dict(DEPLOYMENT['devices'][0])]}}

        accelerators.preserve_recorded_container_gids(record, candidate, CURRENT_CONFIG)

        self.assertEqual(candidate['deployment']['devices'][1]['container_gid'], 44)
        self.assertEqual(candidate['deployment']['devices'][0], nvidia)
        self.assertEqual([d['kind'] for d in record['deployment']['devices']], ['nvidia-runtime', 'character-device'])

    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_a_gid_equal_to_the_host_group_leaves_both_contracts_as_they_were(self, _snapshot):
        # Modify plans the edit twice; a GID written only into the candidate
        # made the second plan see a device change and refuse the edit.
        config = 'dev0: path=/dev/dri/renderD128,mode=0660,deny-write=0,gid=993\n'
        record = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]},
                  'observed': {'config': config}}
        candidate = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]}}

        for _ in range(2):
            devices.preserve_recorded_container_gids(record, candidate, config.encode())

        self.assertEqual(candidate['deployment']['devices'], DEPLOYMENT['devices'])
        self.assertEqual(record['deployment']['devices'], DEPLOYMENT['devices'])

    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_a_candidate_without_the_recorded_gid_still_receives_it(self, _snapshot):
        record = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0], container_gid=44)]},
                  'observed': {'config': SAVED_CONFIG}}
        candidate = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]}}

        for _ in range(2):
            devices.preserve_recorded_container_gids(record, candidate, CURRENT_CONFIG)

        self.assertEqual(candidate['deployment']['devices'], record['deployment']['devices'])
        self.assertEqual(candidate['deployment']['devices'][0]['container_gid'], 44)

    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_other_permission_changes_are_still_refused(self, _snapshot):
        record = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]},
                  'observed': {'config': SAVED_CONFIG}}
        candidate = {'deployment': {'devices': [dict(DEPLOYMENT['devices'][0])]}}
        changed = CURRENT_CONFIG.replace(b'mode=0660', b'mode=0666')

        with self.assertRaisesRegex(ValueError, 'device settings changed'):
            devices.preserve_recorded_container_gids(record, candidate, changed)

    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_host_gid_is_not_automatically_mapped_to_guest_gid_44(self, _snapshot):
        with self.assertRaisesRegex(ValueError, 'native GPU permissions were not kept'):
            devices.check(CURRENT_CONFIG, DEPLOYMENT)

        # Under Proxmox's default unprivileged map, guest GID 44 maps to host
        # GID 100044; host GID 993 is outside that map.
        self.assertEqual(100000 + 44, 100044)
        self.assertFalse(100000 <= 993 < 165536)

    @patch.object(devices, 'snapshot', return_value=HOST)
    def test_changed_host_device_identity_or_permissions_still_fail_baseline(self, snapshot):
        baseline = {'/dev/dri/renderD128': HOST}
        current = dict(HOST, gid=992)
        snapshot.return_value = current
        with self.assertRaisesRegex(ValueError, 'GPU identity or permissions changed'):
            accelerators.verify_baseline(baseline, DEPLOYMENT)

    def test_gpus_numbered_in_another_order_are_the_same_ones(self):
        paths = ['/dev/dri/renderD128', '/dev/dri/renderD129']
        amd = dict(HOST, path=paths[1], minor=129, vendor='0x1002', pci_path='/sys/devices/pci0000:00/0000:03:00.0')
        baseline = {paths[0]: HOST, paths[1]: amd}
        swapped = {paths[0]: dict(amd, path=paths[0], minor=128), paths[1]: dict(HOST, path=paths[1], minor=129)}
        with patch.object(devices, 'snapshot', side_effect=lambda path: swapped[path]):
            accelerators.verify_baseline(baseline, DEPLOYMENT)
            # Inside an operation the numbers cannot move.
            with self.assertRaisesRegex(ValueError, 'GPU identity or permissions changed'):
                accelerators.verify(baseline)
            for change in ({'pci_path': '/sys/devices/pci0000:00/0000:04:00.0'}, {'gid': 992}, {'mode': 0o666},
                           {'vendor': '0x8086'}):
                kept = dict(swapped[paths[0]])
                swapped[paths[0]].update(change)
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'GPU identity or permissions'):
                    accelerators.verify_baseline(baseline, DEPLOYMENT)
                swapped[paths[0]] = kept

    def test_a_gpu_added_in_proxmox_and_the_card_nodes_can_be_renumbered_too(self):
        gpus = {'0x8086': '0000:00:02.0', '0x1002': '0000:03:00.0'}

        def host(first, second):
            return {f'/dev/dri/{kind}{base + index}': dict(
                HOST, path=f'/dev/dri/{kind}{base + index}', minor=base + index, gid=gid, vendor=vendor,
                pci_path=f'/sys/devices/pci0000:00/{gpus[vendor]}')
                for kind, base, gid in (('renderD', 128, 993), ('card', 0, 44))
                for index, vendor in enumerate((first, second))}
        before, now = host('0x8086', '0x1002'), host('0x1002', '0x8086')
        deployment = {'devices': [dict(DEPLOYMENT['devices'][0], id=path, host_path=path, container_path=path,
                                       drm_vendor_ids=[value['vendor']]) for path, value in before.items()]}
        config = ''.join(f"dev{index}: path={path},mode=0660,gid={value['gid']}\n"
                         for index, (path, value) in enumerate(before.items())).encode()
        with patch.object(devices, 'snapshot', side_effect=lambda path: now[path]):
            accelerators.check(config, deployment)
            accelerators.verify_baseline(before, deployment)
            # One GPU of two: its node is the other GPU now.
            with self.assertRaisesRegex(ValueError, 'GPU vendor differs'):
                accelerators.planned({'devices': deployment['devices'][:1]})
            # The nodes of a GPU that are not of the same one any more.
            now.update({path: value for path, value in before.items() if 'card' in path})
            now['/dev/dri/card1'] = dict(now['/dev/dri/card0'], path='/dev/dri/card1')
            with self.assertRaisesRegex(ValueError, 'GPU vendor differs'):
                accelerators.planned(deployment)
            with self.assertRaisesRegex(ValueError, 'GPU identity or permissions'):
                accelerators.verify_baseline(before, deployment)

    def test_container_gid_must_be_a_bounded_integer(self):
        for invalid in (True, -1, 4294967295, '44'):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'Invalid container device GID'):
                devices.container_gid({'gid_strategy': 'host-device-gid', 'container_gid': invalid}, HOST)


if __name__ == '__main__':
    unittest.main()
