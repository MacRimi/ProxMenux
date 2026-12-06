"""The host packages with an update are listed behind the count of the
overview: name, installed version, new version and where it comes from."""
from pathlib import Path
import re
import unittest

SOURCE = (Path(__file__).resolve().parents[1] / "flask_server.py").read_text()


def parser():
    start = SOURCE.index("_UPGRADABLE = re.compile")
    end = SOURCE.index("# Parse intel_gpu_top process output")
    namespace = {"re": re}
    exec(SOURCE[start:end], namespace)
    return namespace["parse_upgradable"]


OUTPUT = """Listing...
libssl3t64/stable-security 3.5.10-1~deb13u1 amd64 [upgradable from: 3.5.9-1~deb13u1]
libpve-access-control/stable 9.2.4 all [upgradable from: 9.2.3]
"""


class AvailableUpdates(unittest.TestCase):
    def test_each_package_is_listed_sorted_by_name(self):
        self.assertEqual(parser()(OUTPUT), [
            {"name": "libpve-access-control", "installed": "9.2.3", "version": "9.2.4", "origin": "stable"},
            {"name": "libssl3t64", "installed": "3.5.9-1~deb13u1", "version": "3.5.10-1~deb13u1",
             "origin": "stable-security"},
        ])

    def test_header_and_warnings_are_not_packages(self):
        noise = "Listing... Done\nWARNING: apt does not have a stable CLI interface.\n\n"
        self.assertEqual(parser()(noise), [])

    def test_the_count_is_the_list(self):
        self.assertIn("available_updates = len(packages)", SOURCE)
        self.assertIn("@app.route('/api/system/updates', methods=['GET'])", SOURCE)


if __name__ == "__main__":
    unittest.main()
