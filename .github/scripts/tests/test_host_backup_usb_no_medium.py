"""USB backup destinations leave out readers and bays with no medium."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
LIBRARY = ROOT / 'scripts/backup_restore/lib_host_backup_common.sh'


def function(name, path=LIBRARY):
    text = path.read_text()
    start = text.index(name + '() {')
    return text[start:text.index('\n}', start) + 2] + '\n'


# Two empty bays of a USB dock, a formatted USB disk and a blank one.
TREE = {'blockdevices': [
    {'name': 'sda', 'size': '0B', 'mountpoint': None, 'tran': 'usb', 'label': None,
     'fstype': None, 'uuid': None, 'type': 'disk'},
    {'name': 'sdb', 'size': '0B', 'mountpoint': None, 'tran': 'usb', 'label': None,
     'fstype': None, 'uuid': None, 'type': 'disk'},
    {'name': 'sdc', 'size': '59.6G', 'mountpoint': None, 'tran': 'usb', 'label': None,
     'fstype': None, 'uuid': None, 'type': 'disk', 'children': [
         {'name': 'sdc1', 'size': '59.6G', 'mountpoint': '/mnt/backup', 'tran': None,
          'label': 'BACKUP', 'fstype': 'ext4', 'uuid': 'u-1', 'type': 'part'}]},
    {'name': 'sdd', 'size': '1.8T', 'mountpoint': None, 'tran': 'usb', 'label': None,
     'fstype': None, 'uuid': None, 'type': 'disk'},
]}
SIZES = 'sda 0\nsdb 0\nsdc 64021856256\nsdd 2000398934016\n'


@unittest.skipUnless(shutil.which('jq'), 'jq is required')
class UsbDestinations(unittest.TestCase):
    def test_bays_without_medium_are_not_offered(self):
        with tempfile.TemporaryDirectory() as folder:
            bin_dir = Path(folder)
            (bin_dir / 'tree.json').write_text(json.dumps(TREE))
            (bin_dir / 'sizes.txt').write_text(SIZES)
            stub = bin_dir / 'lsblk'
            stub.write_text('#!/bin/bash\n'
                            'case " $* " in\n'
                            f'  *" -J "*) cat "{bin_dir}/tree.json" ;;\n'
                            f'  *) cat "{bin_dir}/sizes.txt" ;;\n'
                            'esac\n')
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}')
            result = subprocess.run(
                ['bash', '-c', function('hb_list_usb_partitions') + 'hb_list_usb_partitions'],
                capture_output=True, text=True, env=env, check=True)
        self.assertEqual(result.stdout.splitlines(), [
            'mounted\t/mnt/backup\tBACKUP\t59.6G\text4\tu-1',
            'empty\t/dev/sdd\t\t1.8T\t\t',
        ])


if __name__ == '__main__':
    unittest.main()
