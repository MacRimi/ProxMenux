"""Real self-signed image HTTPS readiness, without weakening strict probes."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
import install_generic_stack as installer
import oci_stack_native as native


def stack_adapter(check):
    member = {'vmid': 9070, 'deployment': {}, 'stack': {'deployment': {'services': [
        {'vmid': 9070, 'name': 'test', 'frontend': True, 'healthcheck': check}]}}}
    return native.NativeAdapter(Path('/registry'), Path('/journal'), {'members': [member], 'primary_vmid': 9070})


@unittest.skipUnless(shutil.which('openssl'), 'openssl needed for local TLS fixture')
class HTTPSReadiness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cert, key = (Path(cls.directory.name) / name for name in ('cert.pem', 'key.pem'))
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(key), '-out', str(cert), '-days', '1',
                        '-subj', '/CN=localhost'], check=True, capture_output=True)
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(503 if self.path == '/unhealthy' else 200)
                # Delimit the empty response even when TLS closes without close_notify.
                self.send_header("Content-Length", "0")
                self.end_headers()
            def log_message(self, *args):
                pass
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f'https://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.directory.cleanup()

    def probe(self, *, verify_tls=False, path='/'):
        service = {'vmid': 9070, 'name': 'test', 'healthcheck': {
            'type': 'http', 'timeout_seconds': 1, 'verify_tls': verify_tls}}
        # Only Proxmox command discovery is mocked; TLS and HTTP are real.
        with patch.object(installer, 'run', return_value='status: running'), \
             patch('oci_installation_state.container_curl', return_value=['curl']):
            installer.wait_web(service, self.url + path)

    def test_image_generated_certificate_passes_readiness(self):
        self.probe()

    def test_explicit_strict_tls_still_rejects_self_signed_certificate(self):
        with self.assertRaisesRegex(RuntimeError, 'HTTP check'):
            self.probe(verify_tls=True)

    def test_tls_tolerance_does_not_accept_http_failure(self):
        with self.assertRaisesRegex(RuntimeError, 'HTTP check'):
            self.probe(path='/unhealthy')

    def stack_probe(self, check):
        # The update and the recovery of a stack ask the same image certificate.
        adapter = stack_adapter(dict(check, timeout_seconds=1))
        # Only the adapter uses this clock. subprocess waits for real curl with time.sleep.
        elapsed = []
        clock = SimpleNamespace(monotonic=lambda: sum(elapsed), sleep=elapsed.append)
        with patch.object(adapter, 'is_running', return_value=True), \
             patch.object(native, 'container_curl', return_value=['curl']), \
             patch.object(native.member_tx.gpu_devices, 'validate_runtime'), \
             patch.object(native.member_tx, 'space_note', return_value=''), \
             patch.object(native.member_tx, 'run', return_value=b''), \
             patch.object(adapter, 'exec_ready', return_value=True), \
             patch.object(native, 'time', clock):
            adapter.healthcheck(9070)

    def test_stack_update_accepts_the_image_certificate(self):
        self.stack_probe({'type': 'http', 'url': self.url + '/'})
        self.stack_probe({'type': 'exec', 'argv': ['true'], 'url': self.url + '/'})

    def test_stack_update_with_strict_tls_still_rejects_the_image_certificate(self):
        with self.assertRaisesRegex(ValueError, 'service check'):
            self.stack_probe({'type': 'http', 'url': self.url + '/', 'verify_tls': True})

    def test_stack_update_tls_tolerance_does_not_accept_a_server_error(self):
        with self.assertRaisesRegex(ValueError, 'service check'):
            self.stack_probe({'type': 'http', 'url': self.url + '/unhealthy'})
        with self.assertRaisesRegex(ValueError, 'service check'):
            self.stack_probe({'type': 'http', 'url': self.url + '/unhealthy', 'accept_any_status': True})


class NamespaceTLSReadiness(unittest.TestCase):
    def test_vlan_curl_obeys_the_same_verification_policy(self):
        for strict in (False, True):
            with self.subTest(strict=strict), \
                 patch('oci_installation_state.container_curl', return_value=['nsenter', '--net=/proc/123/ns/net', 'curl']), \
                 patch.object(installer, 'run') as run:
                installer.web_answers(9070, 'https://192.0.2.7/', None, verify_tls=strict)
                args = run.call_args.args
                self.assertEqual('--insecure' in args, not strict)
                self.assertIn('-fsS', args)
                self.assertIn('--noproxy', args)

    def test_stack_member_curl_runs_inside_its_network_with_the_same_policy(self):
        for strict in (False, True):
            check = {'type': 'http', 'url': 'https://10.77.20.31:8443/', 'timeout_seconds': 1, 'verify_tls': strict}
            adapter = stack_adapter(check)
            with self.subTest(strict=strict), \
                 patch.object(adapter, 'is_running', return_value=True), \
                 patch.object(native.member_tx.gpu_devices, 'validate_runtime'), \
                 patch.object(native.member_tx, 'run', side_effect=lambda *args: b'net0: name=eth0,bridge=vmbr1\n'
                              if args[:2] == ('pct', 'config') else b'123\n'), \
                 patch.object(native.member_tx, 'probe_http', return_value=(b'', 0)) as probe:
                adapter.healthcheck(9070)
                args = probe.call_args.args[0]
                self.assertEqual(args[:3], ['nsenter', '--net=/proc/123/ns/net', 'curl'])
                self.assertEqual('-k' in args, not strict)
                self.assertIn('-fsS', args)
                self.assertEqual(args[-1], 'https://10.77.20.31:8443/')


if __name__ == '__main__':
    unittest.main()
