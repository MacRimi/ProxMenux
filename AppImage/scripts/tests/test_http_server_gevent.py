"""In HTTP mode the Monitor is served by gevent, as in HTTPS mode (#782).

Werkzeug's development server writes an HTTP response onto the stream after a
WebSocket closes, which Chromium browsers read as "Invalid frame header".
"""
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
import unittest

SERVER = Path(__file__).resolve().parents[1] / "flask_server.py"


class HttpServer(unittest.TestCase):
    def test_http_mode_uses_gevent_and_keeps_werkzeug_only_as_fallback(self):
        source = SERVER.read_text()
        branch = source[source.index("# HTTP mode: gevent as well."):]
        branch = branch[:branch.index("except Exception as e:")]
        self.assertIn("pywsgi.WSGIServer(", branch)
        self.assertIn("('::', 8008), app, handler_class=gevent_websocket_handler(), log=None", branch)
        self.assertLess(branch.index("pywsgi.WSGIServer"), branch.index("except ImportError"))
        self.assertGreater(branch.index("app.run("), branch.index("except ImportError"))

    @unittest.skipUnless(all(find_spec(module) for module in ('gevent', 'flask_sock', 'wsproto')),
                         'The bundled WebSocket dependencies are required')
    def test_update_viewer_closes_the_transport_and_can_resume(self):
        fixture = SERVER.parents[2] / 'tests/monitor_websocket_transport_fixture.py'
        subprocess.run([sys.executable, '-W', 'always::ResourceWarning', '-B', str(fixture)],
                       check=True, timeout=45)


if __name__ == "__main__":
    unittest.main()
