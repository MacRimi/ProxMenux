"""In HTTP mode the Monitor is served by gevent, as in HTTPS mode (#782).

Werkzeug's development server writes an HTTP response onto the stream after a
WebSocket closes, which Chromium browsers read as "Invalid frame header".
"""
from pathlib import Path
import unittest

SERVER = Path(__file__).resolve().parents[1] / "flask_server.py"


class HttpServer(unittest.TestCase):
    def test_http_mode_uses_gevent_and_keeps_werkzeug_only_as_fallback(self):
        source = SERVER.read_text()
        branch = source[source.index("# HTTP mode: gevent as well."):]
        branch = branch[:branch.index("except Exception as e:")]
        self.assertIn("pywsgi.WSGIServer(('::', 8008), app, log=None)", branch)
        self.assertLess(branch.index("pywsgi.WSGIServer"), branch.index("except ImportError"))
        self.assertGreater(branch.index("app.run("), branch.index("except ImportError"))


if __name__ == "__main__":
    unittest.main()
