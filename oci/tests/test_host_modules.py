"""The host kernel modules an application needs are loaded on every start of
its container, so they are back after a reboot of the host."""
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
import oci_host_modules


def record(root, vmid, modules):
    directory = root / str(vmid)
    directory.mkdir(parents=True)
    (directory / 'oci-compose.json').write_text(json.dumps(
        {'deployment': {'security': {'host_modules': modules}}}))


class RecordedModules(unittest.TestCase):
    def test_the_modules_of_the_record_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record(root, 120, ['ppp_generic', 'ppp_async', 'ppp_mppe'])
            self.assertEqual(oci_host_modules.modules(120, root), ['ppp_generic', 'ppp_async', 'ppp_mppe'])

    def test_a_name_that_is_not_a_module_is_left_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record(root, 121, ['wireguard', '-r ppp', 'a;b', '../x', 7])
            self.assertEqual(oci_host_modules.modules(121, root), ['wireguard'])

    def test_a_container_without_a_record_loads_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(oci_host_modules.modules(122, Path(tmp)), [])

    def test_each_module_is_loaded(self):
        with patch.object(oci_host_modules, 'modules', return_value=['ppp_generic', 'ppp_mppe']), \
                patch.object(oci_host_modules.subprocess, 'run') as run:
            self.assertEqual(oci_host_modules.main(['120']), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [['modprobe', 'ppp_generic'], ['modprobe', 'ppp_mppe']])

    def test_an_invalid_container_number_loads_nothing(self):
        with patch.object(oci_host_modules.subprocess, 'run') as run:
            self.assertEqual(oci_host_modules.main(['1;id']), 0)
        run.assert_not_called()


class PreStartHook(unittest.TestCase):
    def test_the_hook_loads_the_modules_before_marking_the_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = (ROOT / 'remote/oci_console_mark.sh').read_text()
            script = base / 'oci_console_mark.sh'
            script.write_text(source.replace('/var/log/proxmenux/oci/', str(base) + '/'))
            (base / 'oci_host_modules.py').touch()
            events = base / 'events'
            python = base / 'python3'
            python.write_text('#!/bin/sh\ntest -f "$MARKER" && exit 80\n'
                              'printf "%s %s\\n" "${1##*/}" "$2" >> "$EVENTS"\n')
            python.chmod(0o700)
            timeout = base / 'timeout'
            timeout.write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
            timeout.chmod(0o700)
            result = subprocess.run(['sh', str(script), '120'], capture_output=True, text=True, timeout=15,
                                    env=dict(os.environ, PATH=f'{base}:{os.environ["PATH"]}',
                                             MARKER=str(base / '120.console.log'), EVENTS=str(events)))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(events.read_text().splitlines(), ['oci_host_modules.py 120'])
            self.assertTrue((base / '120.console.log').exists())


if __name__ == '__main__':
    unittest.main()
