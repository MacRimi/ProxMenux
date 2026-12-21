"""The CPU temperature only comes from a CPU sensor, and the module that gives
it is named when it is missing; a GPU shows the memory it shares with the
system (the GTT on AMD, what an Intel GPU holds in system memory)."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cpu_sensors  # noqa: E402
import gpu_shared_memory  # noqa: E402

AMD = "vendor_id\t: AuthenticAMD\nflags\t\t: fpu sse\n"
INTEL = "vendor_id\t: GenuineIntel\nflags\t\t: fpu sse\n"
VM = "vendor_id\t: AuthenticAMD\nflags\t\t: fpu hypervisor sse\n"


class CpuSensors(unittest.TestCase):
    def test_only_cpu_sensors_rank(self):
        self.assertLess(cpu_sensors.rank('k10temp'), cpu_sensors.rank('acpitz'))
        self.assertLess(cpu_sensors.rank('coretemp'), cpu_sensors.rank('x86_pkg_temp'))
        self.assertIsNotNone(cpu_sensors.rank('cpu0-thermal'))
        for other in ('mlx5', 'r8169_0_100:00', 'nvme', 'amdgpu', 'iwlwifi_1', ''):
            self.assertIsNone(cpu_sensors.rank(other), other)

    def test_the_acpi_zone_does_not_measure_the_cpu(self):
        for chip in ('coretemp', 'k10temp', 'cpu_thermal', 'soc_thermal'):
            self.assertTrue(cpu_sensors.measures_cpu(chip), chip)
        for chip in ('acpitz', 'nvme', 'rp1_adc', ''):
            self.assertFalse(cpu_sensors.measures_cpu(chip), chip)

    def test_the_missing_driver_is_named(self):
        self.assertEqual(cpu_sensors.driver_to_load(AMD, ['mlx5', 'nvme']), 'k10temp')
        self.assertIsNone(cpu_sensors.driver_to_load(AMD, ['k10temp']))
        self.assertIsNone(cpu_sensors.driver_to_load(AMD, ['zenpower']))
        self.assertEqual(cpu_sensors.driver_to_load(INTEL, ['acpitz']), 'coretemp')
        self.assertIsNone(cpu_sensors.driver_to_load(INTEL, ['coretemp']))
        self.assertIsNone(cpu_sensors.driver_to_load(VM, []))
        self.assertIsNone(cpu_sensors.driver_to_load("CPU implementer\t: 0x41\n", []))


class SharedMemory(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_amd_gtt_from_amdgpu_top_or_sysfs(self):
        info = {}
        gpu_shared_memory.apply(info, 'AMD', '35:00.0', (4815, 14906))
        self.assertEqual(info, {'shared_memory_total': '14906 MB', 'shared_memory_used': '4815 MB',
                                'shared_memory_free': '10091 MB', 'utilization_shared_memory': 32.3})
        device = self.root / '0000:35:00.0'
        device.mkdir()
        (device / 'mem_info_gtt_total').write_text(str(2048 * 1024 ** 2))
        (device / 'mem_info_gtt_used').write_text(str(512 * 1024 ** 2))
        with mock.patch.object(gpu_shared_memory, 'PCI_DEVICES', str(self.root)):
            info = {}
            gpu_shared_memory.apply(info, 'AMD', '35:00.0')
            self.assertEqual(info['shared_memory_used'], '512 MB')
            info = {}
            gpu_shared_memory.apply(info, 'AMD', '36:00.0')
            self.assertEqual(info, {})

    def fdinfo(self, pid, fd, target, text):
        (self.root / pid / 'fd').mkdir(parents=True, exist_ok=True)
        (self.root / pid / 'fdinfo').mkdir(exist_ok=True)
        os.symlink(target, self.root / pid / 'fd' / fd)
        (self.root / pid / 'fdinfo' / fd).write_text(text)

    def test_intel_counts_each_client_of_its_gpu_once(self):
        client = "drm-driver:\ti915\ndrm-client-id:\t{id}\ndrm-pdev:\t{pdev}\ndrm-resident-system0:\t{size}\n"
        self.fdinfo('10', '4', '/dev/dri/renderD128', client.format(id=1, pdev='0000:00:02.0', size='300 MiB'))
        self.fdinfo('10', '5', '/dev/dri/renderD128', client.format(id=1, pdev='0000:00:02.0', size='300 MiB'))
        self.fdinfo('11', '3', '/dev/dri/card0', client.format(id=2, pdev='0000:00:02.0', size='76800 KiB'))
        self.fdinfo('12', '3', '/dev/dri/renderD129', client.format(id=3, pdev='0000:01:00.0', size='1 GiB'))
        self.fdinfo('13', '3', '/tmp/not-a-gpu', client.format(id=4, pdev='0000:00:02.0', size='1 GiB'))
        self.assertEqual(gpu_shared_memory.intel_system_memory_mb('00:02.0', proc=str(self.root)), 375)
        self.assertIsNone(gpu_shared_memory.intel_system_memory_mb('00:03.0', proc=str(self.root)))


class RealtimeEndpoint(unittest.TestCase):
    def test_the_realtime_view_passes_the_shared_memory_on(self):
        source = (Path(__file__).resolve().parents[1] / 'flask_server.py').read_text()
        endpoint = source[source.index('def api_gpu_realtime('):]
        endpoint = endpoint[:endpoint.index('return jsonify(realtime_data)')]
        for key in ('shared_memory_total', 'shared_memory_used', 'shared_memory_free', 'utilization_shared_memory'):
            self.assertIn(f"'{key}': gpu.get('{key}')", endpoint)


if __name__ == '__main__':
    unittest.main()
