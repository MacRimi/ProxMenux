"""Intel GPUs under xe are first-class: intel_gpu_top output of every version
is parsed, xe telemetry comes from fdinfo and sysfs (intel_gpu_top refuses
xe), and the SR-IOV state of the iGPU follows the state file of the menu."""
import ast
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gpu_shared_memory  # noqa: E402
import hardware_sysfs  # noqa: E402
import igpu_sriov_status  # noqa: E402
import intel_gpu_stats  # noqa: E402

SOURCE = Path(__file__).resolve().parents[1] / 'flask_server.py'
MENU_SCRIPT = Path(__file__).resolve().parents[3] / 'scripts' / 'gpu_tpu' / 'intel_igpu_sriov.sh'

# intel_gpu_top 2.0 -J on i915 (Alder Lake-P): numbers for the engines,
# strings in the clients; the first object covers only a few ms.
I915_FIRST = {
    "period": {"duration": 16.8, "unit": "ms"},
    "frequency": {"requested": 713.9, "actual": 0.0, "unit": "MHz"},
    "power": {"GPU": 0.04, "Package": 12.97, "unit": "W"},
    "engines": {"Render/3D": {"busy": 90.0, "sema": 0.0, "wait": 0.0, "unit": "%"}},
    "clients": {},
}
I915_SAMPLE = {
    "period": {"duration": 500.2, "unit": "ms"},
    "frequency": {"requested": 1200.0, "actual": 1150.0, "unit": "MHz"},
    "power": {"GPU": 0.0, "Package": 14.5, "unit": "W"},
    "engines": {
        "Render/3D": {"busy": 12.5, "sema": 0.0, "wait": 0.0, "unit": "%"},
        "Blitter": {"busy": 0.0, "sema": 0.0, "wait": 0.0, "unit": "%"},
        "Video": {"busy": 30.25, "sema": 0.0, "wait": 0.0, "unit": "%"},
        "VideoEnhance": {"busy": 4.0, "sema": 0.0, "wait": 0.0, "unit": "%"},
    },
    "clients": {
        "4294955923": {
            "name": "ffmpeg", "pid": "11373",
            "memory": {"system": {"total": "99557376", "shared": "0", "resident": "55468032"}},
            "engine-classes": {
                "Render/3D": {"busy": "2.000000", "unit": "%"},
                "Video": {"busy": "30.250000", "unit": "%"},
            },
        },
        "4294956634": {
            "name": "frigate.embeddi", "pid": "10662",
            "memory": {"system": {"total": "315801600", "shared": "0", "resident": "311885824"}},
            "engine-classes": {"Render/3D": {"busy": "10.500000", "unit": "%"}},
        },
    },
}
# Older intel_gpu_top: engines per instance, Compute engines, a client list.
LEGACY_SAMPLE = {
    "period": {"duration": 1000.0},
    "frequency": {"requested": 300, "actual": 300},
    "engines": {
        "Render/3D/0": {"busy": 5.0},
        "Video/0": {"busy": 10.0},
        "Video/1": {"busy": 40.0},
        "Compute/0": {"busy": 7.0},
        "[unknown]/0": {"busy": "n/a"},
    },
}


class IntelGpuTopParsing(unittest.TestCase):
    def test_the_first_short_sample_is_skipped(self):
        self.assertIs(intel_gpu_stats.pick_intel_gpu_top_sample([I915_FIRST, I915_SAMPLE]), I915_SAMPLE)
        self.assertIs(intel_gpu_stats.pick_intel_gpu_top_sample([I915_FIRST]), I915_FIRST)
        self.assertIsNone(intel_gpu_stats.pick_intel_gpu_top_sample([]))

    def test_i915_sample(self):
        parsed = intel_gpu_stats.parse_intel_gpu_top(I915_SAMPLE)
        self.assertEqual(parsed['clock_mhz'], 1150.0)
        self.assertEqual(parsed['power_w'], 14.5)
        self.assertEqual(parsed['engines']['Video'], 30.25)
        names = [p['name'] for p in parsed['processes']]
        self.assertEqual(names, ['ffmpeg', 'frigate.embeddi'])
        self.assertEqual(parsed['processes'][0]['memory']['resident'], 55468032)
        self.assertEqual(parsed['processes'][0]['engines']['Video'], '30.2%')

        info = {}
        intel_gpu_stats.apply_engine_data(info, parsed['engines'], parsed['processes'])
        # The engine load of the processes adds up: 2 + 10.5 on Render/3D.
        self.assertEqual(info['engine_render'], '12.5%')
        self.assertEqual(info['engine_video'], '30.2%')
        self.assertEqual(info['utilization_gpu'], '30.2%')
        self.assertTrue(all('_busy' not in p for p in info['processes']))

    def test_engine_names_of_older_versions(self):
        parsed = intel_gpu_stats.parse_intel_gpu_top(LEGACY_SAMPLE)
        self.assertEqual(parsed['engines']['Render/3D'], 5.0)
        self.assertEqual(parsed['engines']['Video'], 40.0)
        self.assertEqual(parsed['engines']['Compute'], 7.0)
        self.assertNotIn('[unknown]', parsed['engines'])
        self.assertEqual(parsed['processes'], [])
        self.assertIsNone(parsed['power_w'])

    def test_an_idle_gpu_is_still_monitored(self):
        # Engines alone, at 0 %: the tool works, so the panel is shown.
        source = SOURCE.read_text(encoding='utf-8')
        block = source[source.index("    # Intel GPU monitoring: intel_gpu_top for i915"):]
        block = block[:block.index("    # NVIDIA GPU monitoring with nvidia-smi")]
        self.assertIn("if parsed['engines'] or parsed['clock_mhz'] is not None", block)
        self.assertIn("intel_driver == 'xe'", block)
        self.assertIn("intel_gpu_stats.xe_realtime(", block)


def xe_client(client_id, pdev, rcs, vcs, total, resident='100 MiB', driver='xe'):
    return (f"pos:\t0\nflags:\t02100002\ndrm-driver:\t{driver}\ndrm-client-id:\t{client_id}\n"
            f"drm-pdev:\t{pdev}\ndrm-total-system:\t{resident}\ndrm-resident-system:\t{resident}\n"
            f"drm-resident-gtt:\t4 MiB\n"
            f"drm-cycles-rcs:\t{rcs}\ndrm-total-cycles-rcs:\t{total}\n"
            f"drm-cycles-bcs:\t0\ndrm-total-cycles-bcs:\t{total}\n"
            f"drm-cycles-vcs:\t{vcs}\ndrm-total-cycles-vcs:\t{total}\n"
            f"drm-engine-capacity-vcs:\t2\n"
            f"drm-cycles-vecs:\t0\ndrm-total-cycles-vecs:\t{total}\n")


class XeTelemetry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proc = self.root / 'proc'
        intel_gpu_stats._samples.clear()

    def tearDown(self):
        self.tmp.cleanup()
        intel_gpu_stats._samples.clear()

    def fd(self, pid, fd, target, text, comm='ffmpeg'):
        (self.proc / pid / 'fd').mkdir(parents=True, exist_ok=True)
        (self.proc / pid / 'fdinfo').mkdir(exist_ok=True)
        (self.proc / pid / 'comm').write_text(comm + '\n')
        link = self.proc / pid / 'fd' / fd
        if not link.is_symlink():
            os.symlink(target, link)
        (self.proc / pid / 'fdinfo' / fd).write_text(text)

    def test_engine_and_process_load_from_cycles(self):
        self.fd('100', '5', '/dev/dri/renderD129', xe_client(7, '0000:00:02.0', 1000, 0, 10000))
        self.fd('100', '6', '/dev/dri/card1', xe_client(7, '0000:00:02.0', 1000, 0, 10000))
        self.fd('200', '3', '/dev/dri/renderD128', xe_client(9, '0000:01:00.0', 0, 0, 10000))
        self.fd('300', '3', '/dev/dri/renderD129', xe_client(11, '0000:00:02.0', 0, 0, 10000), comm='jellyfin')

        def sleep(_seconds):
            # Between the two samples (both fds of a client show the same
            # counters): client 7 renders 25 % of the window,
            # client 11 keeps one of the two video engines busy.
            for fd, node in (('5', 'renderD129'), ('6', 'card1')):
                self.fd('100', fd, f'/dev/dri/{node}', xe_client(7, '0000:00:02.0', 3500, 0, 20000))
            self.fd('300', '3', '/dev/dri/renderD129', xe_client(11, '0000:00:02.0', 0, 10000, 20000),
                    comm='jellyfin')

        usage = intel_gpu_stats.fdinfo_usage('00:02.0', str(self.proc), sleep)
        self.assertAlmostEqual(usage['engines']['Render/3D'], 25.0)
        self.assertAlmostEqual(usage['engines']['Video'], 50.0)
        self.assertEqual(usage['engines']['Blitter'], 0.0)
        by_pid = {p['pid']: p for p in usage['processes']}
        self.assertEqual(set(by_pid), {'100', '300'})  # one client once; the other GPU is out
        self.assertEqual(by_pid['100']['engines']['Render/3D'], '25.0%')
        self.assertEqual(by_pid['300']['name'], 'jellyfin')
        self.assertEqual(by_pid['300']['memory']['resident'], 104 * 1024 * 1024)

    def test_i915_engine_time_is_read_as_well(self):
        text = ("drm-driver:\ti915\ndrm-client-id:\t24\ndrm-pdev:\t0000:00:02.0\n"
                "drm-resident-system0:\t304576 KiB\ndrm-engine-render:\t14636863072 ns\n"
                "drm-engine-copy:\t0 ns\ndrm-engine-video:\t0 ns\ndrm-engine-video-enhance:\t0 ns\n")
        counters = intel_gpu_stats.client_counters(dict(
            line.split(':\t', 1) for line in text.strip().splitlines()))
        self.assertEqual(counters['Render/3D'], ('ns', 14636863072, None, 1))
        self.assertEqual(set(counters), {'Render/3D', 'Blitter', 'Video', 'VideoEnhance'})

    def test_xe_realtime_fields(self):
        gt = self.root / 'sys' / '0000:00:02.0' / 'tile0' / 'gt0' / 'freq0'
        gt.mkdir(parents=True)
        (gt / 'act_freq').write_text('850\n')
        (gt / 'rp0_freq').write_text('1400\n')
        info = intel_gpu_stats.xe_realtime('0000:00:02.0', 9.5, str(self.proc), str(self.root / 'sys'),
                                           sleep=lambda _s: None)
        self.assertTrue(info['has_monitoring_tool'])
        self.assertEqual(info['clock_graphics'], '850 MHz')
        self.assertEqual(info['clock_graphics_max'], '1400 MHz')
        self.assertEqual(info['power_draw'], '9.50 W')
        self.assertEqual(info['engine_render'], '0.0%')
        self.assertEqual(info['processes'], [])

    def test_shared_memory_counts_the_xe_regions(self):
        self.fd('100', '5', '/dev/dri/renderD129', xe_client(7, '0000:00:02.0', 0, 0, 1, resident='96 MiB'))
        self.assertEqual(gpu_shared_memory.intel_system_memory_mb('00:02.0', proc=str(self.proc)), 100)


def _load_functions(*names):
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    wanted = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = {'re': re, 'hardware_sysfs': hardware_sysfs}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace


class SensorsAdapters(unittest.TestCase):
    def test_xe_chips_are_intel_gpus(self):
        vendor = hardware_sysfs.gpu_hwmon_vendor
        self.assertEqual(vendor('xe-pci-0300', 'PCI adapter'), 'Intel')
        self.assertEqual(vendor('i915-pci-0010'), 'Intel')
        self.assertEqual(vendor('amdgpu-pci-0400'), 'AMD')
        self.assertEqual(vendor('nouveau-pci-0100'), 'NVIDIA')
        for other in ('nvme-pci-0500', 'coretemp-isa-0000', 'acpitz-acpi-0', 'max6xxx-i2c-1-4c',
                      'nct6798-isa-0290', 'PCI adapter', ''):
            self.assertIsNone(vendor(other), other)

    def test_chip_suffix_is_the_libsensors_pci_address(self):
        address = hardware_sysfs.sensor_chip_pci_address
        self.assertEqual(address('i915-pci-0010'), '0000:00:02.0')
        self.assertEqual(address('xe-pci-0300'), '0000:03:00.0')
        self.assertEqual(address('amdgpu-pci-0c00'), '0000:0c:00.0')
        self.assertEqual(address('xe-pci-0011'), '0000:00:02.1')
        self.assertEqual(address('amdgpu-pci-10300'), '0001:03:00.0')
        self.assertEqual(address('nouveau-pci-100000a'), '0100:00:01.2')
        for other in ('coretemp-isa-0000', 'acpitz-acpi-0', 'xe-pci-03', '', None):
            self.assertEqual(address(other), '', other)

    def test_sensor_names_use_the_decoded_address(self):
        ns = _load_functions('identify_temperature_sensor', 'identify_fan')

        class Monitor:
            @staticmethod
            def get_pci_gpu_map():
                return {'00:02.0': {'vendor': 'Intel', 'name': 'Alder Lake-P GT2'},
                        '00:10.0': {'vendor': 'Other', 'name': 'Wrong device'},
                        '03:00.0': {'vendor': 'AMD', 'name': 'Navi 23'}}

        ns['hardware_monitor'] = Monitor
        self.assertEqual(ns['identify_temperature_sensor']('temp1', 'PCI adapter', 'xe-pci-0010'),
                         'GPU Intel Alder Lake-P GT2')
        self.assertEqual(ns['identify_fan']('fan1', 'PCI adapter', 'amdgpu-pci-0300'), 'GPU AMD Navi 23')
        # Not in the lspci map (another domain): the vendor is still named
        self.assertEqual(ns['identify_temperature_sensor']('edge', 'PCI adapter', 'amdgpu-pci-10300'), 'GPU AMD')

    def test_integrated_detection_accepts_xe(self):
        ns = _load_functions('identify_gpu_type')
        self.assertEqual(ns['identify_gpu_type']('Intel Corporation Device 46a3', 'Intel', '00:02.0', 'xe'),
                         'Integrated')


class IgpuSriovStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.pci = self.root / 'pci'
        self.drivers = self.root / 'drivers'
        self.pf = self.pci / '0000:00:02.0'
        self.pf.mkdir(parents=True)
        for name, value in (('vendor', '0x8086'), ('device', '0x46a3'), ('sriov_totalvfs', '7'),
                            ('sriov_numvfs', '0')):
            (self.pf / name).write_text(value + '\n')
        self.set_driver('i915')
        self.platforms = self.root / 'platforms.json'
        self.platforms.write_text(json.dumps({"source": "linux v7.0 drivers/gpu/drm/xe/xe_pci.c", "platforms": [
            {"name": "Alder Lake-P", "verified": True, "device_ids": ["46a3", "46a6"]},
            {"name": "Raptor Lake-P", "verified": False, "device_ids": ["a7a0"]}]}))
        self.state = self.root / 'igpu-sriov.conf'
        self.status_json = self.root / 'igpu-sriov-status.json'
        self.cmdline = self.root / 'cmdline'
        self.cmdline.write_text('BOOT_IMAGE=/vmlinuz quiet intel_iommu=on iommu=pt\n')
        self.stat = self.root / 'stat'
        self.stat.write_text('cpu 1 2 3\nbtime 1767000000\n')

    def tearDown(self):
        self.tmp.cleanup()

    def set_driver(self, name):
        link = self.pf / 'driver'
        if link.is_symlink():
            link.unlink()
        if name:
            (self.drivers / name).mkdir(parents=True, exist_ok=True)
            os.symlink(self.drivers / name, link)

    def status(self, bdf='0000:00:02.0', **kwargs):
        options = dict(pci_root=str(self.pci), state_path=str(self.state), status_path=str(self.status_json),
                       platform_files=[str(self.platforms)], cmdline_path=str(self.cmdline),
                       proc_stat=str(self.stat), machine='x86_64', xe_check=lambda: True,
                       release='7.0.14-1-pve', script=str(self.root / 'no-script.sh'))
        options.update(kwargs)
        return igpu_sriov_status.status(bdf, **options)

    def write_state(self, vfs=2):
        self.state.write_text(
            'PF=0000:00:02.0\nDEVICE_ID=46a3\nVFS=%d\n'
            'TOKENS="xe.force_probe=46a3 i915.force_probe=!46a3"\nPREEXISTING_TOKENS=""\n'
            'BOOTLOADER=grub\nENABLED_AT=2026-12-25T18:00:00+01:00\n' % vfs)

    def test_available_on_a_listed_platform(self):
        s = self.status()
        self.assertEqual((s['supported'], s['managed'], s['health']), (True, False, 'not_configured'))
        self.assertEqual((s['platform'], s['verified'], s['total_vfs']), ('Alder Lake-P', True, 7))

    def test_not_supported_reasons(self):
        self.assertEqual(self.status(machine='aarch64')['reason'], 'arch')
        self.assertEqual(self.status(is_pbs=True)['reason'], 'pbs')
        self.assertEqual(self.status(xe_check=lambda: False)['reason'], 'kernel')
        self.assertEqual(self.status(platform_files=[str(self.root / 'missing.json')])['reason'], 'platform')
        (self.pf / 'device').write_text('0x9bc8\n')
        self.assertEqual(self.status()['reason'], 'platform')
        self.assertFalse(self.status()['supported'])

    def test_kernel_below_the_minimum(self):
        def not_asked():
            raise AssertionError('xe is not asked on a kernel below the minimum')

        s = self.status(release='6.17.2-1-pve', xe_check=not_asked)
        self.assertEqual((s['supported'], s['reason'], s['kernel_too_old']), (False, 'kernel', True))
        self.assertEqual((s['kernel'], s['min_kernel']), ('6.17.2-1-pve', '7.0'))
        for release in ('7.0.14-26-pve', '7.1.0-1-pve', '10.0.1'):
            s = self.status(release=release)
            self.assertEqual((s['supported'], s['kernel_too_old']), (True, False), release)
        self.assertEqual(self.status(release='pve')['reason'], 'kernel')
        self.assertEqual(self.status(release='6.8.12-4-pve', platform_files=[str(self.root / 'x.json')])['reason'],
                         'platform')
        # Enabled, then booted into an older kernel: still flagged.
        self.write_state()
        s = self.status(release='6.8.12-4-pve')
        self.assertEqual((s['managed'], s['kernel_too_old']), (True, True))

    def test_minimum_comes_from_the_menu_script(self):
        script = self.root / 'intel_igpu_sriov.sh'
        script.write_text('#!/bin/bash\nSRIOV_PF_DEFAULT="0000:00:02.0"\nSRIOV_MIN_KERNEL="7.2"\n')
        self.assertEqual(igpu_sriov_status.min_kernel(str(script)), '7.2')
        s = self.status(release='7.1.5-1-pve', script=str(script))
        self.assertEqual((s['reason'], s['min_kernel']), ('kernel', '7.2'))
        script.write_text('#!/bin/bash\nSRIOV_MIN_KERNEL=$(other)\n')
        self.assertEqual(igpu_sriov_status.min_kernel(str(script)), '7.0')
        self.assertEqual(igpu_sriov_status.min_kernel(str(self.root / 'missing.sh')), '7.0')
        if MENU_SCRIPT.is_file():
            line = re.search(r'^SRIOV_MIN_KERNEL="([^"]*)"', MENU_SCRIPT.read_text(encoding='utf-8'), re.M)
            self.assertIsNotNone(line)
            self.assertEqual(igpu_sriov_status.min_kernel(str(MENU_SCRIPT)), line.group(1))

    def test_kernel_rule_matches_the_menu_script(self):
        cases = [('7.0.14-26-pve', '7.0'), ('7.0', '7.0'), ('6.17.2-1-pve', '7.0'), ('6.99.0', '7.0'),
                 ('8.0.1', '7.0'), ('7.1.0', '7.2'), ('7.10.0', '7.2'), ('07.00.1', '7.0'),
                 ('pve-7.0', '7.0'), ('', '7.0'), ('7.0.1', 'x'), ('7.0.1', '7')]
        expected = [igpu_sriov_status.kernel_at_least(release, minimum) for release, minimum in cases]
        self.assertEqual(expected, [True, True, False, False, True, False, True, True,
                                    False, False, False, False])
        bash = shutil.which('bash')
        if not bash or not MENU_SCRIPT.is_file():
            self.skipTest('bash or the menu script is not available')
        source = MENU_SCRIPT.read_text(encoding='utf-8')
        body = re.search(r'^_sriov_kernel_at_least\(\) \{\n.*?^\}\n', source, re.S | re.M)
        self.assertIsNotNone(body)
        checks = ''.join('_sriov_kernel_at_least %s %s && echo 1 || echo 0\n'
                         % (shlex.quote(release), shlex.quote(minimum)) for release, minimum in cases)
        result = subprocess.run([bash, '-c', 'SRIOV_MIN_KERNEL=7.0\n' + body.group(0) + checks],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual([line == '1' for line in result.stdout.split()], expected)

    def test_only_the_intel_igpu_pf(self):
        (self.pf / 'vendor').write_text('0x10de\n')
        self.assertIsNone(self.status())
        other = self.pci / '0000:03:00.0'
        other.mkdir()
        (other / 'vendor').write_text('0x8086\n')
        self.assertIsNone(self.status('0000:03:00.0'))

    def test_reboot_pending_then_active(self):
        self.write_state(3)
        s = self.status()
        self.assertEqual((s['managed'], s['health'], s['configured_vfs']), (True, 'pending_reboot', 3))
        self.cmdline.write_text('quiet intel_iommu=on xe.force_probe=46a3 i915.force_probe=!46a3\n')
        self.assertEqual(self.status()['health'], 'inactive_driver')
        self.set_driver('xe')
        (self.pf / 'sriov_numvfs').write_text('3\n')
        s = self.status()
        self.assertEqual((s['health'], s['active_vfs'], s['pf_driver']), ('active', 3, 'xe'))

    def test_required_tokens_win_over_tokens(self):
        self.write_state()
        with open(self.state, 'a') as handle:
            handle.write('REQUIRED_TOKENS="xe.force_probe=46a3"\n')
        self.cmdline.write_text('quiet xe.force_probe=46a3\n')
        self.set_driver('xe')
        (self.pf / 'sriov_numvfs').write_text('2\n')
        self.assertEqual(self.status()['health'], 'active')

    def test_on_xe_without_vfs_the_boot_helper_failed(self):
        self.write_state(3)
        self.cmdline.write_text('quiet xe.force_probe=46a3 i915.force_probe=!46a3\n')
        self.set_driver('xe')
        # Enabled after this boot: the VFs come with the next one.
        self.assertEqual(self.status()['health'], 'pending_reboot')
        self.stat.write_text('btime 1799000000\n')
        s = self.status()
        self.assertEqual((s['health'], s['active_vfs'], s['configured_vfs']), ('vf_failed', 0, 3))
        (self.pf / 'sriov_numvfs').write_text('2\n')
        self.assertEqual(self.status()['health'], 'active')

    def test_state_of_another_pf_is_not_managed(self):
        self.state.write_text('PF=0000:00:02.1\nVFS=2\n')
        self.assertFalse(self.status()['managed'])

    def test_disabled_awaiting_reboot(self):
        record = {"managed": False, "route": "xe", "pf": "0000:00:02.0", "health": "pending_reboot",
                  "updated": "2026-12-30T10:00:00+00:00"}
        self.status_json.write_text(json.dumps(record))
        self.assertEqual(self.status()['health'], 'pending_reboot')
        # Written before the last boot: that reboot already happened.
        self.stat.write_text('btime 1799000000\n')
        self.assertEqual(self.status()['health'], 'not_configured')
        # The menu script removes it; the Monitor only reads.
        self.assertTrue(self.status_json.exists())

    def test_state_file_is_data(self):
        self.state.write_text('PF=$(touch /tmp/x)\nVFS=`id`\n')
        state = igpu_sriov_status.read_state(str(self.state))
        self.assertEqual(state['PF'], '$(touch /tmp/x)')
        self.assertFalse(self.status()['managed'])

    def test_kernel_check_asks_modinfo_once(self):
        calls = []

        class Result:
            returncode = 0
            stdout = 'max_vfs:Limit number of Virtual Functions (uint)\nforce_probe:Force probe (charp)\n'

        def runner(cmd, **_kwargs):
            calls.append(cmd)
            return Result()

        igpu_sriov_status._xe_cache.clear()
        missing = str(self.root / 'no-param')
        self.assertTrue(igpu_sriov_status.xe_supports_vfs('7.0.14-test', missing, runner))
        self.assertTrue(igpu_sriov_status.xe_supports_vfs('7.0.14-test', missing, runner))
        self.assertEqual(len(calls), 1)
        Result.stdout = 'force_probe:Force probe (charp)\n'
        self.assertFalse(igpu_sriov_status.xe_supports_vfs('6.8.12-test', missing, runner))
        igpu_sriov_status._xe_cache.clear()

    def test_vm_using_the_pf(self):
        qemu = self.root / 'qemu-server'
        qemu.mkdir()
        (qemu / '105.conf').write_text('name: win\nhostpci0: 0000:00:02.1,pcie=1\n')
        self.assertIsNone(self.vm_using(qemu))
        (qemu / '106.conf').write_text('name: whole\nhostpci1: 0000:00:02.0,pcie=1\n')
        self.assertEqual(self.vm_using(qemu), '106')

    def vm_using(self, qemu, mappings='', node='pve1'):
        mapping = self.root / 'pci.cfg'
        mapping.write_text(mappings)
        return igpu_sriov_status.vm_using_bdf('0000:00:02.0', str(qemu), str(mapping), node)

    def test_whole_igpu_forms_follow_the_menu(self):
        qemu = self.root / 'qemu-server'
        qemu.mkdir()
        conf = qemu / '120.conf'
        for line in ('hostpci0: 0000:00:02,pcie=1', 'hostpci0: 00:02', 'hostpci0: 00:02.0,x-vga=1',
                     'hostpci2: host=00:02.0,pcie=1', 'hostpci0: 0000:01:00.0;0000:00:02.0,pcie=1',
                     'hostpci0: host=0000:01:00.0;00:02,rombar=0', 'hostpci3: 0000:00:02.0'):
            conf.write_text('name: vm\n%s\n' % line)
            self.assertEqual(self.vm_using(qemu), '120', line)
        for line in ('hostpci0: 0000:00:02.1', 'hostpci0: 0000:00:02.3,pcie=1', 'hostpci0: 0000:00:12.0',
                     'hostpci0: 0000:01:00.0,romfile=00:02.0', 'hostpci0: 0001:00:02.0',
                     'hostpci0: mapping=igpu-vf1,pcie=1', 'net0: virtio,bridge=vmbr0,tag=2'):
            conf.write_text('name: vm\n%s\n' % line)
            self.assertIsNone(self.vm_using(qemu), line)

    def test_snapshots_do_not_count_but_pending_does(self):
        qemu = self.root / 'qemu-server'
        qemu.mkdir()
        conf = qemu / '121.conf'
        conf.write_text('name: vm\nhostpci0: 0000:00:02.1\n\n[before-sriov]\nhostpci0: 0000:00:02.0\n')
        self.assertIsNone(self.vm_using(qemu))
        conf.write_text('name: vm\n\n[PENDING]\nhostpci0: 0000:00:02.0\n\n[snap]\nname: vm\n')
        self.assertEqual(self.vm_using(qemu), '121')

    def test_resource_mappings_of_this_node(self):
        qemu = self.root / 'qemu-server'
        qemu.mkdir()
        (qemu / '130.conf').write_text('name: vm\nhostpci0: mapping=igpu,pcie=1\n')
        mappings = ('igpu\n'
                    '\tmap id=8086:46a3,node=pve2,path=0000:01:00.0\n'
                    '\tmap id=8086:46a3,node=pve1,path=0000:00:02.0,subsystem-id=8086:3024\n'
                    'igpu-vf1\n'
                    '\tmap id=8086:46a3,node=pve1,path=0000:00:02.1\n')
        self.assertEqual(self.vm_using(qemu, mappings), '130')
        self.assertIsNone(self.vm_using(qemu, mappings, node='pve2'))
        self.assertIsNone(self.vm_using(qemu, mappings.replace('igpu\n', 'other\n', 1)))
        slot = 'igpu\n\tmap id=8086:46a3,node=pve1,path=00:02\n'
        self.assertEqual(self.vm_using(qemu, slot), '130')
        listed = 'igpu\n\tmap id=8086:46a3,node=pve1,path=0000:01:00.0;0000:00:02.0\n\tdescription x\n'
        self.assertEqual(self.vm_using(qemu, listed), '130')
        (qemu / '130.conf').write_text('name: vm\nhostpci0: mapping=igpu-vf1\n')
        self.assertIsNone(self.vm_using(qemu, mappings))

    def test_exact_mappings_leave_out_the_slot(self):
        mapping = self.root / 'pci.cfg'
        mapping.write_text('igpu\n\tmap id=8086:46a3,node=pve1,path=0000:00:02\n'
                           'vf1\n\tmap id=8086:46a3,node=pve1,path=0000:00:02.1\n'
                           'vf1-other\n\tmap id=8086:46a3,node=pve2,path=0000:00:02.1\n')
        self.assertEqual(igpu_sriov_status.mappings_of('0000:00:02.1', str(mapping), 'pve1'), ['igpu', 'vf1'])
        self.assertEqual(igpu_sriov_status.mappings_of('0000:00:02.1', str(mapping), 'pve1', exact=True), ['vf1'])

    def test_templates_are_listed_apart(self):
        qemu = self.root / 'qemu-server'
        qemu.mkdir()
        (qemu / '100.conf').write_text('name: tpl\ntemplate: 1\n')
        (qemu / '101.conf').write_text('name: vm\n\n[snap]\ntemplate: 1\n')
        (qemu / '102.conf').write_text('name: vm\ntemplate: 0\n')
        (qemu / '99.conf').write_text('template: 1\nname: old\n')
        self.assertEqual(igpu_sriov_status.template_vmids(str(qemu)), ['99', '100'])

    def test_the_realtime_view_passes_the_state_on(self):
        source = SOURCE.read_text(encoding='utf-8')
        endpoint = source[source.index('def api_gpu_realtime('):]
        endpoint = endpoint[:endpoint.index('return jsonify(realtime_data)')]
        self.assertIn("'sriov_intel': gpu.get('sriov_intel')", endpoint)
        self.assertNotIn('subprocess', source[source.index('def _with_igpu_sriov('):
                                              source.index('def _sriov_list_vfs_of_pf(')])


class SriovGuestConsumer(unittest.TestCase):
    """The VM row of a VF: by its id or by a resource mapping of this node,
    in the current config or pending changes, never in snapshots."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.qemu = self.root / 'qemu-server'
        self.qemu.mkdir()
        self.mapping = self.root / 'pci.cfg'
        self.mapping.write_text('igpu\n\tmap id=8086:46a3,node=pve1,path=0000:00:02\n'
                                'vf2\n\tmap id=8086:46a3,node=pve1,path=0000:00:02.2\n'
                                'vf2-elsewhere\n\tmap id=8086:46a3,node=pve2,path=0000:00:02.3\n')
        real = igpu_sriov_status
        root = str(self.root)
        self.ns = _load_functions('_sriov_find_guest_consumer')
        self.ns.update(
            os=os,
            glob=SimpleNamespace(glob=lambda pattern: __import__('glob').glob(
                pattern.replace('/etc/pve', root))),
            igpu_sriov_status=SimpleNamespace(
                hostpci_entries=real.hostpci_entries,
                mappings_of=lambda bdf, exact=False: real.mappings_of(bdf, str(self.mapping), 'pve1', exact)),
            _sriov_guest_running=lambda kind, gid: gid == '201',
            _sriov_pci_render_node=lambda bdf: '',
        )

    def tearDown(self):
        self.tmp.cleanup()

    def consumer(self, bdf):
        return self.ns['_sriov_find_guest_consumer'](bdf)

    def test_vf_by_id(self):
        (self.qemu / '201.conf').write_text('name: win11\nhostpci0: 0000:00:02.1,pcie=1\n')
        self.assertEqual(self.consumer('0000:00:02.1'), {'type': 'vm', 'id': '201', 'name': 'win11', 'running': True})
        self.assertEqual(self.consumer('00:02.1')['id'], '201')
        self.assertIsNone(self.consumer('0000:00:02.2'))

    def test_vf_by_resource_mapping(self):
        (self.qemu / '202.conf').write_text('name: plex\nhostpci0: mapping=vf2,pcie=1\n')
        self.assertEqual(self.consumer('0000:00:02.2'), {'type': 'vm', 'id': '202', 'name': 'plex', 'running': False})
        self.assertIsNone(self.consumer('0000:00:02.1'))
        # Another node's mapping, or one of the whole slot, is not this VF.
        (self.qemu / '202.conf').write_text('name: plex\nhostpci0: mapping=vf2-elsewhere\nhostpci1: mapping=igpu\n')
        self.assertIsNone(self.consumer('0000:00:02.3'))
        self.assertIsNone(self.consumer('0000:00:02.2'))

    def test_pending_counts_snapshots_do_not(self):
        conf = self.qemu / '203.conf'
        conf.write_text('name: vm\n\n[PENDING]\nhostpci0: mapping=vf2\n')
        self.assertEqual(self.consumer('0000:00:02.2')['id'], '203')
        conf.write_text('name: vm\n\n[before]\nhostpci0: mapping=vf2\nhostpci1: 0000:00:02.1\n')
        self.assertIsNone(self.consumer('0000:00:02.2'))
        self.assertIsNone(self.consumer('0000:00:02.1'))

    def test_other_options_and_ids_do_not_count(self):
        conf = self.qemu / '204.conf'
        for line in ('hostpci0: 0000:01:00.0,romfile=00:02.1', 'hostpci0: 0000:00:02', 'hostpci0: 0000:00:02.11'):
            conf.write_text('name: vm\n%s\n' % line)
            self.assertIsNone(self.consumer('0000:00:02.1'), line)
        conf.write_text('name: vm\nhostpci0: 0000:01:00.0;00:02.1,pcie=1\n')
        self.assertEqual(self.consumer('0000:00:02.1')['id'], '204')


if __name__ == '__main__':
    unittest.main()
