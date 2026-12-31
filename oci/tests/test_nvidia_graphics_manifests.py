"""An application that asks for the graphics of the NVIDIA driver receives the
files that tell the Vulkan and EGL loaders to use it, in both modes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))

import oci_accelerators as accelerators
import oci_nvidia_refresh as refresh
import oci_nvidia_runtime as runtime

HOOK = ROOT / 'remote' / 'nvidia_lxc_mount_lab.sh'
VULKAN, EGL = '/etc/vulkan/icd.d/nvidia_icd.json', '/usr/share/glvnd/egl_vendor.d/10_nvidia.json'
TOOLS = {
    'awk': 'exit 0', 'uname': 'echo x86_64',
    'readlink': f'exec {sys.executable} -c "import os,sys; print(os.path.realpath(sys.argv[1]))" "$2"',
    'nvidia-container-cli': 'echo "cli $*" >>"$CALLS"',
    'mount': 'echo "mount $*" >>"$CALLS"; [ -z "$MOUNT_FAILS" ]',
}


class DynamicHook(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.host, self.rootfs, self.calls = base / 'host', base / 'rootfs', base / 'calls'
        for path in (self.host, self.rootfs, base / 'bin'):
            path.mkdir()
        for name, body in TOOLS.items():
            (base / 'bin' / name).write_text(f'#!/bin/bash\n{body}\n')
            (base / 'bin' / name).chmod(0o755)
        text = HOOK.read_text()
        self.assertEqual(text.count("local host=''"), 1)
        self.hook = base / 'hook.sh'
        self.hook.write_text(text.replace("local host=''", f"local host='{self.host}'")
                             .replace('/sys/kernel/security/apparmor', '/nonexistent'))
        self.path = f'{base / "bin"}:{os.environ["PATH"]}'

    def file(self, root, path, text='{}'):
        target = root / path.lstrip('/')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return target

    def start(self, capabilities='compute,video,utility,graphics', **extra):
        self.calls.write_text('')
        result = subprocess.run(['/bin/bash', str(self.hook), '101', 'lxc', 'mount'], capture_output=True, text=True,
                                timeout=30, env={
            'PATH': self.path, 'CALLS': str(self.calls), 'LXC_ROOTFS_MOUNT': str(self.rootfs), 'LXC_HOOK_TYPE': 'mount',
            'LXC_HOOK_SECTION': 'lxc', 'NVIDIA_VISIBLE_DEVICES': 'all', 'NVIDIA_DRIVER_CAPABILITIES': capabilities, **extra})
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text().splitlines()
        self.assertTrue(calls and calls[-1].startswith('cli --user configure'))
        self.assertIn('--device=all', calls[-1])
        return calls[:-1]

    def mounts(self, *paths):
        return [line for path in paths for line in (
            f'mount --bind {self.host}{path} {self.rootfs}{path}', f'mount -o remount,bind,ro {self.rootfs}{path}')]

    def test_the_manifests_of_the_host_are_mounted_read_only(self):
        self.file(self.host, VULKAN)
        self.file(self.host, EGL)
        for capabilities in ('graphics', 'all'):
            self.assertEqual(self.start(capabilities), self.mounts(VULKAN, EGL))
        self.assertEqual((self.rootfs / VULKAN.lstrip('/')).read_text(), '')

    def test_other_places_and_names(self):
        path = '/usr/share/vulkan/icd.d/nvidia_icd.x86_64.json'
        self.file(self.host, path)
        self.assertEqual(self.start(), self.mounts(path))

    def test_only_one_manifest_of_each_loader(self):
        self.file(self.host, VULKAN)
        self.file(self.host, VULKAN.replace('/etc', '/usr/share'))
        self.assertEqual(self.start(), self.mounts(VULKAN))

    def test_nothing_without_graphics_or_without_the_files(self):
        self.assertEqual(self.start(), [])
        self.file(self.host, VULKAN)
        self.assertEqual(self.start('compute,utility'), [])
        self.assertEqual(list(self.rootfs.iterdir()), [])

    def test_the_manifest_of_the_image_stays(self):
        self.file(self.host, VULKAN)
        own = self.file(self.rootfs, '/usr/share/vulkan/icd.d/nvidia_icd.json', '{"image": 1}')
        self.assertEqual(self.start(), [])
        self.assertEqual(own.read_text(), '{"image": 1}')

    def test_nothing_is_written_outside_the_container(self):
        self.file(self.host, VULKAN)
        outside = self.host / 'elsewhere'
        outside.mkdir()
        (self.rootfs / 'etc').mkdir()
        (self.rootfs / 'etc/vulkan').symlink_to(outside)
        self.assertEqual(self.start(), [])
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_failed_mount_never_stops_the_container(self):
        self.file(self.host, VULKAN)
        self.assertEqual(self.start(MOUNT_FAILS='1'), self.mounts(VULKAN)[:1])


def deployment(capabilities):
    return {'devices': [{'kind': 'nvidia-runtime', 'runtime_mode': 'static'}],
            'environment': [{'name': 'NVIDIA_DRIVER_CAPABILITIES', 'value': capabilities}]}


LIBRARY = '/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.550.1'
INVENTORY = {'gpus': ['GPU-a, 00000000:01:00.0, 550.1'], 'toolkit_version': [], 'links': {},
             'devices': {'/dev/nvidia0': {'mode': 0o666, 'gid': 0}},
             'files': {LIBRARY: {'source': LIBRARY}}}
CONFIG = ('arch: amd64\ndev0: path=/dev/nvidia0,mode=0666,gid=0,deny-write=0\n'
          f'lxc.mount.entry: {LIBRARY} {LIBRARY[1:]} none ro,bind,create=file 0 0\n')
LINE = f'lxc.mount.entry: {VULKAN} {VULKAN[1:]} none ro,bind,create=file,optional 0 0'


class StaticMode(unittest.TestCase):
    def lines(self, capabilities, *paths):
        with tempfile.TemporaryDirectory() as folder:
            for path in paths:
                target = Path(folder) / path.lstrip('/')
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('{}')
            return runtime.manifest_lines(deployment(capabilities), Path(folder))

    def test_the_lines_are_optional_and_only_for_graphics(self):
        self.assertEqual(self.lines('compute,graphics', VULKAN), [LINE])
        self.assertEqual(self.lines('all', VULKAN, EGL), [LINE, runtime.manifest_line(EGL)])
        self.assertEqual(self.lines('compute,utility', VULKAN, EGL), [])
        self.assertEqual(self.lines('graphics'), [])

    def test_the_installer_reads_them_from_the_deployment_file(self):
        with tempfile.NamedTemporaryFile('w', suffix='.json') as file:
            json.dump(deployment('compute'), file)
            file.flush()
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'remote/oci_nvidia_runtime.py'), file.name],
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, ''), result.stderr)
        setup = (ROOT / 'remote/oci_nvidia_setup.sh').read_text()
        self.assertIn('oci_nvidia_runtime.py" "$DEPLOYMENT_FILE"', setup)

    def test_a_container_with_or_without_them_is_the_recorded_one(self):
        with patch.object(runtime, 'snapshot', return_value=INVENTORY):
            for config in (CONFIG, CONFIG + LINE + '\n'):
                self.assertEqual(accelerators.check(config.encode(), deployment('graphics')), {runtime.KEY: INVENTORY})
            with self.assertRaises(ValueError):
                accelerators.check((CONFIG + LINE.replace('nvidia_icd', 'other') + '\n').encode(),
                                   deployment('graphics'))

    def test_a_refresh_brings_them_once(self):
        first = runtime.refresh_plan(CONFIG.encode(), INVENTORY, INVENTORY, manifests=[LINE])
        self.assertTrue(first['changed'])
        self.assertEqual(first['config'].decode().count(LINE), 1)
        again = runtime.refresh_plan(first['config'], INVENTORY, INVENTORY, manifests=[LINE])
        self.assertFalse(again['changed'])
        self.assertEqual(again['config'], first['config'])

    def test_a_running_container_is_only_stopped_for_the_driver(self):
        library = '/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.560.1'
        added = dict(INVENTORY, gpus=[*INVENTORY['gpus'], 'GPU-b, 00000000:02:00.0, 550.1'],
                     devices={**INVENTORY['devices'], '/dev/nvidia1': {'mode': 0o666, 'gid': 0}})
        driver = dict(INVENTORY, files={library: {'source': library}})
        record = {'deployment': deployment('graphics'), 'observed': {'gpu_devices': {runtime.KEY: INVENTORY}}}
        answers = {'config': CONFIG.encode(), 'status': b'status: running\n'}
        for host, stops in ((INVENTORY, False), (added, False), (driver, True)):
            with self.subTest(host=host), patch.object(runtime, 'snapshot', return_value=host), \
                    patch.object(runtime, 'manifest_lines', return_value=[LINE]), \
                    patch.object(refresh.instances, 'read', return_value=record), \
                    patch.object(refresh.instances, 'same_config_except_notes', return_value=True), \
                    patch.object(refresh.instances, 'command', side_effect=lambda *args: answers[args[1]]):
                if stops:
                    with self.assertRaisesRegex(ValueError, 'Stop the container'):
                        refresh.rebuild(Path('/x'), 101)
                else:
                    self.assertFalse(refresh.rebuild(Path('/x'), 101))

    def test_a_refresh_leaves_the_manifest_lines_to_lxc(self):
        plan = runtime.refresh_plan(CONFIG.encode(), INVENTORY, INVENTORY, manifests=[LINE])
        with tempfile.TemporaryDirectory() as folder, patch.object(refresh.os, 'chown'):
            prepared = refresh.prepare(Path(folder), plan).decode()
            self.assertFalse((Path(folder) / 'etc').exists())
        self.assertIn(LINE, prepared)


if __name__ == '__main__':
    unittest.main()
