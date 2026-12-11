"""An installation or update leaves the OCI catalog of its own version active
and starts the count of new applications since the last visit from it."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


class InstallerCatalogCache(unittest.TestCase):
    def test_both_installers_reset_the_catalog_pointer_and_the_last_visit(self):
        for name in ("install_proxmenux.sh", "install_proxmenux_beta.sh"):
            text = (ROOT / name).read_text()
            match = re.search(r'rm -f "\$BASE_DIR/oci/catalog-cache/"\*-current\.json.*?\n(?:.*\\\n)*.*\n', text)
            self.assertIsNotNone(match, name)
            self.assertIn('"$BASE_DIR/oci/catalog-cache/"*-seen.json', match.group(0), name)
            self.assertIn("monitor-refresh.stamp", match.group(0), name)


if __name__ == "__main__":
    unittest.main()
