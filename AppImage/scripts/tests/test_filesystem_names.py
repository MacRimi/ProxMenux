"""A full file system is named by what it is, not only by its mount point:
"/" alone says nothing in a notification."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from health_fixture_modules import load_health_modules  # noqa: E402

MOUNTS = ("rpool/ROOT/pve-1 / zfs rw,relatime,xattr,noacl 0 0\n"
          "/dev/sdb1 /mnt/data ext4 rw,relatime 0 0\n"
          "tmpfs /run tmpfs rw,nosuid 0 0\n")


def setUpModule():
    global health_monitor
    temporary = tempfile.TemporaryDirectory(prefix='filesystem-names-')
    unittest.addModuleCleanup(temporary.cleanup)
    health_monitor, _, _ = load_health_modules(temporary.name)


class FilesystemNames(unittest.TestCase):
    def name(self, mount_point):
        with mock.patch('builtins.open', mock.mock_open(read_data=MOUNTS)):
            return health_monitor.HealthMonitor._filesystem_name(mount_point)

    def test_the_root_of_the_host_and_what_it_is_mounted_from(self):
        self.assertEqual(self.name('/'), 'Host root filesystem (/) on rpool/ROOT/pve-1')
        self.assertEqual(self.name('/mnt/data'), 'Filesystem /mnt/data on /dev/sdb1')

    def test_a_source_that_is_not_a_device_is_left_out(self):
        self.assertEqual(self.name('/run'), 'Filesystem /run')
        self.assertEqual(self.name('/missing'), 'Filesystem /missing')


if __name__ == '__main__':
    unittest.main()
