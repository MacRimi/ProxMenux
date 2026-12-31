"""The installer and the checks before Update and Modify stop a container
accept and refuse the same GPUs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))

import lxc_hardware
import oci_accelerators as accelerators
import oci_gpu_devices as devices
import oci_instance_reconcile as reconcile

INTEL, AMD, NVIDIA = '0x8086', '0x1002', '0x10de'
RENDER, SECOND, CARD, CARD_1 = '/dev/dri/renderD128', '/dev/dri/renderD129', '/dev/dri/card0', '/dev/dri/card1'
# Runs a helper of the engine with /dev/dri and /sys of the folder in argv[1].
RUNNER = '''
import pathlib, runpy, sys
root, real = sys.argv[1], pathlib.Path
def fake(value='.', *rest):
    return real(root + str(value) if str(value).startswith(('/dev/dri/', '/sys/')) else value, *rest)
pathlib.Path = fake
sys.argv = sys.argv[2:]
sys.path.insert(0, str(real(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name='__main__')
'''


def device(path, vendors=None, **extra):
    return {'id': path, 'kind': 'character-device', 'host_path': path, 'container_path': path, 'mode': '0660',
            'gid_strategy': 'host-device-gid', **({'drm_vendor_ids': vendors} if vendors else {}), **extra}


class SameRule(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        (self.work / 'runner.py').write_text(RUNNER)
        self.number = 0

    def host(self, nodes):
        """A host whose nodes are these GPUs: a PCI vendor, or the driver of a SoC."""
        self.number += 1
        self.root = self.work / str(self.number)
        for folder in ('dev/dri', 'sys/class/drm'):
            (self.root / folder).mkdir(parents=True)
        for path, gpu in nodes.items():
            name = Path(path).name
            if gpu.startswith('0x'):
                bus = self.root / f'sys/devices/pci0000:00/0000:{gpu[2:4]}:00.0'
                bus.mkdir(parents=True, exist_ok=True)
                (bus / 'vendor').write_text(gpu + '\n')
            else:
                bus = self.root / f'sys/devices/platform/{gpu}'
                driver = self.root / f'sys/bus/platform/drivers/{gpu}'
                driver.mkdir(parents=True, exist_ok=True)
                if not bus.exists():
                    bus.mkdir(parents=True)
                    (bus / 'driver').symlink_to(driver)
            (self.root / 'sys/class/drm' / name).mkdir()
            (self.root / 'sys/class/drm' / name / 'device').symlink_to(bus)
            (self.root / 'dev/dri' / name).symlink_to('/dev/null')

    def path(self, value='.', *rest):
        value = str(value)
        return Path(str(self.root) + value if value.startswith(('/dev/dri/', '/sys/')) else value, *rest)

    def engine(self, deployment):
        """What Update and Modify do before they stop the container."""
        with patch.object(devices, 'Path', self.path), patch.object(lxc_hardware, 'Path', self.path):
            try:
                accelerators.planned(deployment)
            except ValueError as error:
                return str(error)
        return None

    def installer(self, deployment):
        script = (ROOT / 'remote/install_oci.sh').read_text()
        function = script[script.index('validate_gpu_vendors() {'):script.index('show_gpu_inventory() {')]
        (self.work / 'deployment.json').write_text(json.dumps(deployment))
        result = subprocess.run(['bash', '-c', f'''
set -Eeuo pipefail
translate() {{ printf '%s' "$1"; }}
msg_ok() {{ echo "OK $1"; }}
die() {{ echo "DIE $*"; exit 1; }}
python3() {{ "$REAL_PYTHON" -B "$WORK/runner.py" "$HOST_ROOT" "$@"; }}
{function}
validate_gpu_vendors
'''], capture_output=True, text=True, timeout=60, check=False, env={
            'PATH': '/usr/bin:/bin', 'REAL_PYTHON': sys.executable, 'WORK': str(self.work), 'HOST_ROOT': str(self.root),
            'SCRIPT_DIR': str(ROOT / 'remote'), 'DEPLOYMENT_FILE': str(self.work / 'deployment.json'),
            'PMX_BASE_DIR': str(self.work)})
        self.assertEqual(result.stderr, '')
        lines = result.stdout.splitlines()
        self.assertEqual(result.returncode, 1 if lines and lines[-1].startswith('DIE ') else 0)
        return lines

    def both(self, deployment):
        """Whether the GPUs are accepted, by the two of them."""
        refused, lines = self.engine(deployment), self.installer(deployment)
        self.assertEqual(refused is None, not any(line.startswith('DIE') for line in lines), (refused, lines))
        return refused is None

    def test_gpus_numbered_in_another_order_are_accepted_by_both(self):
        deployment = {'devices': [device(RENDER, [INTEL]), device(SECOND, [AMD])]}
        for first, second in ((INTEL, AMD), (AMD, INTEL)):
            with self.subTest(first=first):
                self.host({RENDER: first, SECOND: second})
                self.assertTrue(self.both(deployment))
        # The nodes without a vendor of their own count too.
        self.assertTrue(self.both({'devices': [device(RENDER), device(SECOND, [AMD])]}))

    def test_a_gpu_that_is_not_of_the_profile_is_refused_by_both(self):
        self.host({RENDER: AMD, SECOND: INTEL})
        for wanted in ([device(RENDER, [INTEL])], [device(SECOND, [AMD])],
                       [device(RENDER, [INTEL]), device(SECOND, [INTEL])],
                       [device(RENDER, [INTEL]), device(SECOND, [AMD]), device('/dev/dri/renderD130', [AMD])]):
            with self.subTest(wanted=wanted):
                if len(wanted) < 3:
                    self.assertFalse(self.both({'devices': wanted}))
                else:
                    self.assertEqual(self.installer({'devices': wanted}),
                                     ['DIE The selected render device does not exist: /dev/dri/renderD130'])
        self.assertEqual(self.installer({'devices': [device(RENDER, [INTEL])]}),
                         [f'DIE The GPU vendor does not match the selected GPU profile: {RENDER} ({AMD})'])

    def test_the_card_nodes_added_in_proxmox_are_accepted_by_both(self):
        self.host({RENDER: INTEL, SECOND: AMD, CARD: INTEL, CARD_1: AMD})
        with patch.object(devices, 'Path', self.path), patch.object(lxc_hardware, 'Path', self.path):
            adopted = [reconcile._device(f'dev{index}', path) for index, path in enumerate((CARD, CARD_1))]
        self.assertEqual([item['drm_vendor_ids'] for item in adopted], [[INTEL], [AMD]])
        deployment = {'devices': [device(RENDER, [INTEL]), *adopted]}
        self.assertTrue(self.both(deployment))
        lines = self.installer(deployment)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[1].startswith(f'OK GPU verified: {CARD} (Intel, GID '), lines)
        self.host({RENDER: INTEL, SECOND: AMD, CARD: AMD, CARD_1: INTEL})
        self.assertTrue(self.both(deployment))
        # A card node never stands for a render node.
        self.host({RENDER: AMD, SECOND: AMD, CARD: AMD, CARD_1: INTEL})
        self.assertFalse(self.both(deployment))

    def test_the_gpu_of_a_soc_is_checked_by_its_driver_in_both(self):
        self.host({RENDER: 'v3d'})
        self.assertTrue(self.both({'devices': [device(RENDER, drm_drivers=['v3d'])]}))
        for drivers in (['panfrost'], []):
            self.assertFalse(self.both({'devices': [device(RENDER, drm_drivers=drivers)]}))
        self.assertFalse(self.both({'devices': [device(RENDER, [INTEL, AMD])]}))
        self.host({RENDER: INTEL})
        self.assertFalse(self.both({'devices': [device(RENDER, drm_drivers=['v3d'])]}))

    def test_an_installation_that_names_no_gpu_is_not_stopped(self):
        self.host({RENDER: NVIDIA, SECOND: INTEL})
        for wanted in ([], [device(RENDER)], [device(RENDER), {'id': 'usb', 'kind': 'usb', 'usb': {}}],
                       [{'id': 'dri', 'kind': 'character-device-tree', 'host_path': '/dev/dri'}]):
            self.assertEqual(self.installer({'devices': wanted}), [])
        self.assertEqual(len(self.installer({'devices': [device(RENDER), device(SECOND, [INTEL])]})), 1)
        self.assertEqual(self.installer({}), [])


if __name__ == '__main__':
    unittest.main()
