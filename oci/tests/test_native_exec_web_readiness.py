"""A passing exec check cannot commit an update whose published web service fails."""
import http.server
from pathlib import Path
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
import oci_stack_native as native


class Reply(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(self.server.reply_status)
        self.end_headers()
    def log_message(self, *args):
        pass


class NativeExecWebReadinessTests(unittest.TestCase):
    def adapter(self, url=None, frontend=True):
        check = {'type': 'exec', 'argv': ['true'], 'timeout_seconds': 1}
        if url:
            check.update(url=url, endpoint={'port': 80})
        member = {'vmid': 4800, 'deployment': {}, 'stack': {'deployment': {'services': [
            {'vmid': 4800, 'name': 'service', 'frontend': frontend, 'healthcheck': check}]}}}
        return native.NativeAdapter(Path('/registry'), Path('/journal'),
                                    {'members': [member], 'primary_vmid': 4800})

    def check_web(self, status):
        server = http.server.HTTPServer(('127.0.0.1', 0), Reply)
        server.reply_status = status
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        adapter = self.adapter(f'http://127.0.0.1:{server.server_port}/')
        probes = []
        # Only the adapter uses this clock. subprocess waits for real curl with time.sleep.
        elapsed = []
        clock = SimpleNamespace(monotonic=lambda: sum(elapsed), sleep=elapsed.append)
        def execute(*args):
            probes.append(args[0])
            self.assertIn(args[0], ('pct', 'lxc-info'))
            return b''
        real_probe = native.member_tx.probe_http
        def probe(args):
            probes.append(args[0])
            return real_probe(args)
        try:
            with patch.object(adapter, 'is_running', return_value=True), \
                 patch.object(native.member_tx.gpu_devices, 'validate_runtime'), \
                 patch.object(native.member_tx, 'run', side_effect=execute), \
                 patch.object(native.member_tx, 'probe_http', side_effect=probe), \
                 patch.object(adapter, 'exec_ready', side_effect=lambda *_: probes.append('exec') or True), \
                 patch.object(native, 'time', clock):
                if status >= 400:
                    with self.assertRaisesRegex(ValueError, 'service check'):
                        adapter.healthcheck(4800)
                else:
                    adapter.healthcheck(4800)
            # A failed check asks LXC whether the member is stopping, then
            # reads the disk usage of the stack to name a full volume.
            self.assertEqual(probes, ['exec', 'pct', 'curl'] + (['lxc-info', 'pct'] if status >= 400 else []))
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def test_http_failure_rejects_even_when_exec_succeeds(self):
        self.check_web(503)

    def test_web_and_exec_must_both_pass(self):
        self.check_web(200)

    def test_database_exec_without_frontend_keeps_its_existing_check(self):
        adapter = self.adapter(frontend=False)
        with patch.object(adapter, 'is_running', return_value=True), \
             patch.object(native.member_tx.gpu_devices, 'validate_runtime'), \
             patch.object(adapter, 'exec_ready', return_value=True) as ready, \
             patch.object(adapter, 'web_answers') as web:
            adapter.healthcheck(4800)
        ready.assert_called_once()
        self.assertEqual(ready.call_args.args[:2], (4800, ['true']))
        web.assert_not_called()


if __name__ == '__main__':
    unittest.main()
