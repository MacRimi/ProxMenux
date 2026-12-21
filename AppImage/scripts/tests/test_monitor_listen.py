import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor_listen  # noqa: E402


class MonitorListenTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / 'config.json'
        self.logs = []

    def addresses(self, value=None, on_host=True, raw=None):
        if raw is not None:
            self.config.write_text(raw)
        elif value is not None:
            self.config.write_text(json.dumps({'language': 'en', 'monitor_listen': value}))
        return monitor_listen.addresses(self.config, on_host=lambda _: on_host, log=self.logs.append)

    def test_every_interface_without_a_choice(self):
        self.assertEqual(self.addresses(), ['::'])
        self.assertEqual(self.addresses(raw='{"language": "es"}'), ['::'])
        self.assertEqual(self.addresses(raw='{'), ['::'])
        self.assertEqual(self.addresses(raw='[]'), ['::'])
        self.assertEqual(self.addresses(''), ['::'])
        self.assertEqual(self.addresses(8008), ['::'])

    def test_a_chosen_address_keeps_loopback(self):
        self.assertEqual(self.addresses('192.168.0.50'), ['192.168.0.50', '127.0.0.1'])
        self.assertEqual(self.addresses(' fd00::50 '), ['fd00::50', '127.0.0.1'])

    def test_this_host_only(self):
        self.assertEqual(self.addresses('localhost'), ['127.0.0.1'])
        self.assertEqual(self.addresses('127.0.0.1'), ['127.0.0.1'])

    def test_wildcards_mean_every_interface(self):
        self.assertEqual(self.addresses('0.0.0.0'), ['::'])
        self.assertEqual(self.addresses('::'), ['::'])

    def test_not_an_address_listens_everywhere_and_says_so(self):
        self.assertEqual(self.addresses('eth0'), ['::'])
        self.assertTrue(self.logs)

    def test_an_address_gone_from_the_host_keeps_the_restriction(self):
        self.assertEqual(self.addresses('192.168.0.50', on_host=False), ['127.0.0.1'])
        self.assertTrue(self.logs)

    def test_loopback_is_an_address_of_any_host(self):
        self.assertTrue(monitor_listen._on_host('127.0.0.1'))
        self.assertFalse(monitor_listen._on_host('192.0.2.123'))


if __name__ == '__main__':
    unittest.main()
