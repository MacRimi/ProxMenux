"""In HTTP mode the Monitor is served by gevent, as in HTTPS mode (#782).

Werkzeug's development server writes an HTTP response onto the stream after a
WebSocket closes, which Chromium browsers read as "Invalid frame header".
"""
import ast
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, call, patch, sentinel

SERVER = Path(__file__).resolve().parents[1] / "flask_server.py"


class HttpServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Run the actual choice of server without starting the Monitor or binding ports.
        tree = ast.parse(SERVER.read_text())
        mode = next(node for node in ast.walk(tree) if isinstance(node, ast.If)
                    and ast.unparse(node.test) == 'ssl_ctx and ssl_loaded')
        cls.startup = compile(ast.Module(body=[mode], type_ignores=[]), str(SERVER), 'exec')

    def start_http(self, gevent):
        self.app, self.extra = Mock(), Mock()
        with patch.dict(sys.modules, {'gevent': gevent}):
            exec(self.startup, dict(ssl_ctx=False, ssl_loaded=False, app=self.app, print=Mock(),
                                    listen=['192.0.2.1', '127.0.0.1'], _extra_listeners_werkzeug=self.extra,
                                    gevent_websocket_handler=lambda: sentinel.handler))

    def test_http_uses_gevent_on_the_selected_address_and_loopback(self):
        gevent, primary, loopback = Mock(), Mock(), Mock()
        server = gevent.pywsgi.WSGIServer
        server.side_effect = [primary, loopback]
        self.start_http(gevent)
        self.assertEqual(server.call_args_list, [
            call(('192.0.2.1', 8008), self.app, handler_class=sentinel.handler, log=None),
            call(('127.0.0.1', 8008), self.app, handler_class=sentinel.handler, log=None),
        ])
        loopback.start.assert_called_once_with()
        primary.serve_forever.assert_called_once_with()
        self.extra.assert_not_called()
        self.app.run.assert_not_called()

    def test_http_falls_back_to_werkzeug_without_gevent(self):
        self.start_http(None)
        self.extra.assert_called_once_with()
        self.app.run.assert_called_once_with(host='192.0.2.1', port=8008, debug=False, threaded=True)

    def test_listener_error_does_not_switch_servers(self):
        gevent = Mock()
        gevent.pywsgi.WSGIServer.return_value.start.side_effect = OSError('address in use')
        with self.assertRaisesRegex(OSError, 'address in use'):
            self.start_http(gevent)
        self.extra.assert_not_called()
        self.app.run.assert_not_called()

    @unittest.skipUnless(all(find_spec(module) for module in ('gevent', 'flask_sock', 'wsproto')),
                         'The bundled WebSocket dependencies are required')
    def test_update_viewer_closes_the_transport_and_can_resume(self):
        fixture = SERVER.parents[2] / 'tests/monitor_websocket_transport_fixture.py'
        subprocess.run([sys.executable, '-W', 'always::ResourceWarning', '-B', str(fixture)],
                       check=True, timeout=45)


if __name__ == "__main__":
    unittest.main()
