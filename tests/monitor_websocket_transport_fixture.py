"""Exercise the real LXC update viewer over loopback HTTP and TLS.

Run with the Monitor's bundled Python dependencies. The updater is a temporary
shell fixture. Inventory and authentication are simulated inside this app.
"""

from gevent import monkey

monkey.patch_all()

from contextlib import contextmanager
import gc
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch
import warnings

import gevent
from gevent import pywsgi
from flask import Flask, jsonify
from wsproto import ConnectionType, WSConnection
from wsproto.events import AcceptConnection, CloseConnection, Request, TextMessage


SCRIPTS = Path(__file__).resolve().parents[1] / 'AppImage/scripts'
sys.path.insert(0, str(SCRIPTS))
import flask_terminal_routes as terminal
import lxc_update_jobs as jobs


@contextmanager
def test_tls(folder):
    # Keep the throwaway TLS private key in memory; only the certificate is on disk.
    key_fd = os.memfd_create('monitor-test-tls')
    cert = str(folder / 'certificate.pem')
    key = f'/proc/self/fd/{key_fd}'
    try:
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', key, '-out', cert, '-days', '1', '-subj', '/CN=localhost',
                        '-addext', 'subjectAltName=DNS:localhost'],
                       pass_fds=(key_fd,), check=True, capture_output=True, timeout=10)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(cert, key)
        yield server, ssl.create_default_context(cafile=cert)
    finally:
        os.close(key_fd)


class Viewer:
    def __init__(self, port, context):
        self.socket = socket.create_connection(('127.0.0.1', port), timeout=3)
        if context:
            self.socket = context.wrap_socket(self.socket, server_hostname='localhost')
        self.protocol = WSConnection(ConnectionType.CLIENT)
        self.events = self._events()
        self.send(Request(host=f'localhost:{port}', target='/ws/lxc-update/ws-lifecycle'))
        assert isinstance(next(self.events), AcceptConnection)

    def _events(self):
        while data := self.socket.recv(4096):
            self.protocol.receive_data(data)
            yield from self.protocol.events()

    def send(self, event):
        self.socket.sendall(self.protocol.send(event))

    def send_json(self, payload):
        self.send(TextMessage(data=json.dumps(payload)))

    def close(self):
        self.socket.close()

    def read_until(self, predicate):
        text = ''
        for event in self.events:
            assert isinstance(event, TextMessage), repr(event)
            text += event.data
            if event.message_finished:
                payload = json.loads(text)
                if predicate(payload):
                    return payload
                text = ''
        raise AssertionError('The terminal closed before delivering its output')


class MonitorWebSocketTransport(unittest.TestCase):
    def test_completion_and_resume(self):
        with tempfile.TemporaryDirectory() as temporary, test_tls(Path(temporary)) as tls:
            for name, contexts in [('HTTP', (None, None)), ('HTTPS', tls)]:
                with self.subTest(protocol=name):
                    with warnings.catch_warnings(record=True) as captured:
                        warnings.simplefilter('always', ResourceWarning)
                        self.check_transport(Path(temporary), *contexts)
                        gc.collect()
                    sockets = [warning for warning in captured
                               if issubclass(warning.category, ResourceWarning) and 'unclosed' in str(warning.message)]
                    self.assertEqual(sockets, [], [str(warning.message) for warning in sockets])

    def check_transport(self, folder, server_context, client_context):
        script = folder / 'simulate-update.sh'
        gate = folder / 'continue-update'
        gate.unlink(missing_ok=True)
        script.write_text('echo update-started\n'
                          'while [ ! -e "$TEST_UPDATE_GATE" ]; do sleep .02; done\n'
                          'echo update-finished\n')
        app = Flask(__name__)
        terminal.init_terminal_routes(app)
        app.add_url_rule('/api/vms', view_func=lambda: jsonify([{'vmid': 100, 'type': 'lxc'}]))
        auth = ModuleType('auth_manager')
        auth.access_mode = lambda: 'open'
        auth.account_owner_key = lambda username, config=None: None
        options = {'ssl_context': server_context} if server_context else {}
        options['handler_class'] = terminal.gevent_websocket_handler()
        server = pywsgi.WSGIServer(('127.0.0.1', 0), app, log=None, **options)
        errors = []
        hub = gevent.get_hub()

        def capture_error(_context, kind, value, _traceback):
            errors.append((kind.__name__, str(value)))

        def inventory():
            # Keep polling during WebSocket handover, including after the close frame.
            for _ in range(20):
                connection = (http.client.HTTPSConnection('localhost', server.server_port, timeout=3, context=client_context)
                              if client_context else http.client.HTTPConnection('localhost', server.server_port, timeout=3))
                try:
                    for call in range(2):
                        connection.request('GET', '/api/vms')
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.loads(response.read()), [{'vmid': 100, 'type': 'lxc'}])
                        if call == 0:
                            connected_socket = connection.sock
                        else:
                            self.assertIsNotNone(connected_socket)
                            self.assertIs(connection.sock, connected_socket)
                    gevent.sleep(0.01)
                finally:
                    connection.close()

        server.start()
        jobs._jobs.clear()
        first = second = poll = None
        try:
            with patch.dict(sys.modules, {'auth_manager': auth}), patch.object(jobs, 'SCRIPTS', {str(script)}), \
                    patch.dict(os.environ, {'TEST_UPDATE_GATE': str(gate)}), patch.object(hub, 'handle_error', capture_error):
                poll = gevent.spawn(inventory)
                first = Viewer(server.server_port, client_context)
                first.send_json({'resume': False, 'script_path': str(script),
                                 'params': {'VMID': '100', 'RUN_ID': 'ws-lifecycle', 'TARGET': 'os'}})
                output = first.read_until(lambda payload: 'update-started' in payload.get('text', ''))
                job = jobs.get('ws-lifecycle', 100)
                first.send(CloseConnection(code=1000))
                self.assertIsInstance(next(first.events), CloseConnection)
                first.close()
                self.assertEqual(job.state, 'running')
                self.assertIsNone(job.process.poll())
                second = Viewer(server.server_port, client_context)
                second.send_json({'resume': True, 'vmid': 100, 'offset': output['offset']})
                second.read_until(lambda payload: payload.get('type') == 'web_interaction')
                self.assertEqual(job.state, 'running')
                gate.touch()
                replay = second.read_until(lambda payload: 'update-finished' in payload.get('text', ''))
                self.assertNotIn('update-started', replay['text'])
                result = second.read_until(lambda payload: payload.get('type') == 'script_complete')
                self.assertEqual(result['exit_code'], 0)
                self.assertIsInstance(next(second.events), CloseConnection)
                # A peer that never acknowledges the close cannot keep the socket open.
                self.assertIsNone(next(second.events, None))
                second.close()
                poll.get(timeout=5)
                self.assertIs(jobs.get('ws-lifecycle', 100), job)
                self.assertEqual(errors, [], errors)
        finally:
            gate.touch()
            for viewer in (first, second):
                if viewer:
                    viewer.close()
            if poll:
                poll.kill()
            server.stop(timeout=2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
