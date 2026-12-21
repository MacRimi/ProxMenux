"""The main service of a stack is checked and shown at the path its recipe
declares, such as an interface served at /admin/."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from proxmenux_oci.stack import main_endpoint  # noqa: E402


def service(*ports):
    return {"name": "web", "compose": {"ports": list(ports)}}


class MainEndpointTests(unittest.TestCase):
    def test_the_declared_path_of_the_published_port_is_used(self):
        template = {"first_run": {"endpoints": [{"port": 3000, "path": "/admin/", "scheme": "http"}]}}
        self.assertEqual(main_endpoint(template, service("3000:3000")),
                         {"scheme": "http", "port": 3000, "path": "/admin/"})

    def test_another_port_or_no_declaration_keeps_the_root(self):
        other = {"first_run": {"endpoints": [{"port": 8080, "path": "/admin/"}]}}
        self.assertEqual(main_endpoint(other, service("3000:3000"))["path"], "/")
        self.assertEqual(main_endpoint({}, service("80:80"))["path"], "/")

    def test_a_service_without_a_published_port_has_no_endpoint(self):
        template = {"first_run": {"endpoints": [{"port": 3000, "path": "/admin/"}]}}
        self.assertIsNone(main_endpoint(template, service()))


if __name__ == "__main__":
    unittest.main()
