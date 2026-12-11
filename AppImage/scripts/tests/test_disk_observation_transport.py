"""An error seen through a USB enclosure stays with the enclosure it came
through: after the disk is moved to another enclosure, the old observations
are listed apart and no longer counted for the disk."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from health_fixture_modules import load_health_persistence  # noqa: E402
import disk_transport  # noqa: E402


def usb_disk(sys_root, name, vendor, product, label):
    """A /sys with the block device `name` under a USB device."""
    # Each enclosure on its own USB port.
    usb = Path(sys_root, f'devices/pci0000:00/0000:00:14.0/usb2/2-{vendor}')
    block = usb / f'2-{vendor}:1.0/host6/target6:0:0/6:0:0:0/block' / name
    block.mkdir(parents=True)
    (usb / 'idVendor').write_text(vendor + '\n')
    (usb / 'idProduct').write_text(product + '\n')
    (usb / 'manufacturer').write_text(label.split()[0] + '\n')
    (usb / 'product').write_text(' '.join(label.split()[1:]) + '\n')
    links = Path(sys_root, 'class/block')
    links.mkdir(parents=True, exist_ok=True)
    link = links / name
    if link.is_symlink():
        link.unlink()
    os.symlink(block, link)


class Bridge(unittest.TestCase):
    def test_the_bridge_of_a_usb_disk_and_none_for_a_direct_one(self):
        with tempfile.TemporaryDirectory() as root:
            usb_disk(root, 'sdb', '152d', '0583', 'JMicron JMS583')
            self.assertEqual(disk_transport.usb_bridge('/dev/sdb', root),
                             {'id': 'usb:152d:0583', 'name': 'JMicron JMS583'})
            nvme = Path(root, 'devices/pci0000:00/0000:00:1d.0/nvme/nvme0/nvme0n1')
            nvme.mkdir(parents=True)
            os.symlink(nvme, Path(root, 'class/block/nvme0n1'))
            self.assertIsNone(disk_transport.usb_bridge('nvme0n1', root))
            self.assertIsNone(disk_transport.usb_bridge('sdz', root))


class History(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = load_health_persistence(tmp.name).health_persistence
        self.sys = tempfile.TemporaryDirectory()
        self.addCleanup(self.sys.cleanup)
        patcher = patch.object(disk_transport, 'SYS', self.sys.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, signature):
        self.store.register_disk('sdb', 'NVME-1')
        self.store.record_disk_observation('sdb', 'NVME-1', 'smart_error', signature, signature)

    def test_errors_of_an_earlier_enclosure_are_kept_but_not_counted(self):
        usb_disk(self.sys.name, 'sdb', '152d', '0583', 'JMicron JMS583')
        self.record('FailedReadSmartData')
        self.record('FailedReadSmartData')
        self.assertEqual(self.store.count_disk_observations('sdb', 'NVME-1'), 1)
        # The same disk in a Realtek enclosure.
        usb_disk(self.sys.name, 'sdb', '0bda', '9210', 'Realtek RTL9210')
        observations = self.store.get_disk_observations('sdb', 'NVME-1')
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0]['transport_name'], 'JMicron JMS583')
        self.assertEqual(observations[0]['occurrence_count'], 2)
        self.assertTrue(observations[0]['previous_connection'])
        self.assertEqual(self.store.count_disk_observations('sdb', 'NVME-1'), 0)
        # The same error through the new enclosure is a new observation.
        self.record('FailedReadSmartData')
        self.assertEqual(self.store.count_disk_observations('sdb', 'NVME-1'), 1)
        self.assertEqual(len(self.store.get_disk_observations('sdb', 'NVME-1')), 2)

    def test_older_observations_without_a_connection_still_count(self):
        conn = self.store._get_conn()
        self.store.register_disk('sdb', 'NVME-1')
        disk_id = conn.execute("SELECT id FROM disk_registry WHERE serial = 'NVME-1'").fetchone()[0]
        conn.execute("INSERT INTO disk_observations (disk_registry_id, error_type, error_signature, "
                     "first_occurrence, last_occurrence, raw_message) VALUES (?, 'io_error', 'old', 'x', 'x', '')",
                     (disk_id,))
        conn.commit()
        conn.close()
        usb_disk(self.sys.name, 'sdb', '0bda', '9210', 'Realtek RTL9210')
        self.assertEqual(self.store.count_disk_observations('sdb', 'NVME-1'), 1)

    def test_an_older_observation_that_names_another_bridge_is_of_that_connection(self):
        conn = self.store._get_conn()
        self.store.register_disk('sda', 'S64DNU0WA29225Y')
        disk_id = conn.execute("SELECT id FROM disk_registry WHERE serial = 'S64DNU0WA29225Y'").fetchone()[0]
        for signature, message in (
                ('smart_journal_sda', '/dev/sda: /dev/sda [USB NVMe JMicron], Self-Test Log error count increased from 0 to 1'),
                ('io_sda', '/dev/sda: 13 I/O event(s) in 5 min (SMART: PASSED) [SAT]')):
            conn.execute("INSERT INTO disk_observations (disk_registry_id, error_type, error_signature, "
                         "first_occurrence, last_occurrence, raw_message) VALUES (?, 'smart_error', ?, 'x', 'x', ?)",
                         (disk_id, signature, message))
        conn.commit()
        conn.close()
        # Now in a Realtek enclosure: the JMicron one is of the earlier
        # connection, the one that names no bridge still counts.
        usb_disk(self.sys.name, 'sda', '0bda', '9210', 'Realtek RTL9210')
        observations = {o['error_signature']: o for o in self.store.get_disk_observations('sda', 'S64DNU0WA29225Y')}
        self.assertTrue(observations['smart_journal_sda']['previous_connection'])
        self.assertEqual(observations['smart_journal_sda']['transport_name'], 'JMicron')
        self.assertFalse(observations['io_sda']['previous_connection'])
        self.assertEqual(self.store.count_disk_observations('sda', 'S64DNU0WA29225Y'), 1)
        # Back in a JMicron enclosure, both count again.
        usb_disk(self.sys.name, 'sda', '152d', '0583', 'JMicron JMS583')
        self.assertEqual(self.store.count_disk_observations('sda', 'S64DNU0WA29225Y'), 2)

    def test_the_bridge_named_in_a_smartd_message(self):
        self.assertEqual(disk_transport.bridge_in_message('/dev/sdb [USB NVMe JMicron], error'), ('152d', 'JMicron'))
        self.assertEqual(disk_transport.bridge_in_message('Device: /dev/sdc [USB JMicron], failed'), ('152d', 'JMicron'))
        self.assertEqual(disk_transport.bridge_in_message('/dev/sda [USB NVMe Realtek]'), ('0bda', 'Realtek'))
        self.assertIsNone(disk_transport.bridge_in_message('/dev/sda [SAT], no ATA CHECK POWER STATUS support'))
        self.assertIsNone(disk_transport.bridge_in_message(''))


if __name__ == '__main__':
    unittest.main()
