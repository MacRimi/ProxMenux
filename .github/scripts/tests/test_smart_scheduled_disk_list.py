"""Scheduled SMART tests on "all" disks only address disks that can answer."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts/storage/smart-scheduled-test.sh'


def function(name, path=SCRIPT):
    text = path.read_text()
    start = text.index(name + '() {')
    return text[start:text.index('\n}', start) + 2] + '\n'


# name, sysfs parent, sectors, removable, device/type, lsblk type
DEVICES = (
    ('sda', 'ata1/host0/block', 976773168, 0, '0', 'disk'),
    ('sdb', 'usb3/host1/block', 0, 1, '0', 'disk'),
    ('sdc', 'ata2/host2/block', 0, 0, '0', 'disk'),
    ('nvme0n1', 'pci0/nvme/nvme0', 2000409264, 0, None, 'disk'),
    ('mmcblk0', 'mmc0/block', 122142720, 0, 'MMC', 'disk'),
    ('mmcblk0boot0', 'mmc0/block/mmcblk0', 8192, 0, '', 'disk'),
    ('zram0', 'virtual/block', 4194304, 0, None, 'disk'),
    ('zd16', 'virtual/block', 67108864, 0, None, 'disk'),
    ('loop0', 'virtual/block', 4194304, 0, None, 'loop'),
)


class ScheduledSmartDiskList(unittest.TestCase):
    def test_all_skips_cards_boot_areas_empty_bays_and_virtual_disks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            block = root / 'sys/block'
            block.mkdir(parents=True)
            rows = []
            for name, parent, sectors, removable, kind, lsblk_type in DEVICES:
                path = root / 'sys/devices' / parent / name
                path.mkdir(parents=True)
                (path / 'size').write_text(f'{sectors}\n')
                (path / 'removable').write_text(f'{removable}\n')
                if kind is not None:
                    (path / 'device').mkdir()
                    (path / 'device/type').write_text(kind + '\n')
                (block / name).symlink_to(path)
                rows.append(f'/dev/{name} {lsblk_type} {sectors * 512}')
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            (bin_dir / 'rows.txt').write_text('\n'.join(rows) + '\n')
            stub = bin_dir / 'lsblk'
            stub.write_text(f'#!/bin/bash\ncat "{bin_dir}/rows.txt"\n')
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}')
            program = (f'SYS_BLOCK="{block}"\nDISKS="all"\n'
                       + function('is_smart_disk') + function('get_disk_list') + 'get_disk_list')
            result = subprocess.run(['bash', '-c', program],
                                    capture_output=True, text=True, env=env, check=True)
        # A fixed disk reporting no capacity is failing, not absent: it stays.
        self.assertEqual(result.stdout.splitlines(), ['/dev/sda', '/dev/sdc', '/dev/nvme0n1'])

    def test_listed_disks_are_kept_as_given(self):
        program = 'DISKS="sda,nvme0n1"\n' + function('get_disk_list') + 'get_disk_list'
        result = subprocess.run(['bash', '-c', program], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), ['sda', 'nvme0n1'])


if __name__ == '__main__':
    unittest.main()
