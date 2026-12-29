"""Secure Gateway examples in the Monitor API and Security documentation."""
import json
from pathlib import Path
import re
import unittest


WEB = Path(__file__).resolve().parents[3] / "web"


class GatewayExamples(unittest.TestCase):
    def test_gateway_objects_are_literals_not_icu_arguments(self):
        examples = {
            "/api/oci/oci-gateway": ["fields", "hostname, advertise_routes, exit_node, accept_routes"],
            "/api/oci/oci-gateway/<vmid>/apply-settings": ["success, message, state"],
        }
        catalogs = sorted((WEB / "messages").glob("*/docs/monitor/api-reference.json"))
        self.assertTrue(catalogs, "Missing API reference catalogs")
        for path in catalogs:
            rows = json.loads(path.read_text(encoding="utf-8"))["security"]["rows"]
            for endpoint, objects in examples.items():
                with self.subTest(locale=path.parents[2].name, endpoint=endpoint):
                    message = next(row["use"] for row in rows if row["endpoint"] == endpoint)
                    for fields in objects:
                        self.assertIn("<code>'{'" + fields + "'}'</code>", message)

    def test_endpoint_table_handles_the_gateway_wizard_label(self):
        page = WEB / "app/[locale]/docs/monitor/api/page.tsx"
        source = page.read_text(encoding="utf-8")
        # A missing tag handler makes next-intl drop the entire description.
        handlers = re.search(r't\.rich\(`[^`]+\.use`,\s*\{([^}]+)\}', source)
        self.assertIsNotNone(handlers)
        self.assertRegex(handlers[1], r"\bem\b")

    def test_gateway_card_renders_the_tags_used_by_each_locale(self):
        page = WEB / "app/[locale]/docs/monitor/dashboard/security/page.tsx"
        source = page.read_text(encoding="utf-8")
        handlers = re.search(r't\.rich\(\s*"gateway\.ociCardBody",\s*\{([^}]+)\}', source)
        self.assertIsNotNone(handlers)
        available = set(re.findall(r"(?:^|,)\s*(\w+)", handlers[1]))
        catalogs = sorted((WEB / "messages").glob("*/docs/monitor/dashboard/security.json"))
        self.assertTrue(catalogs, "Missing Security catalogs")
        for path in catalogs:
            with self.subTest(locale=path.parents[3].name):
                message = json.loads(path.read_text(encoding="utf-8"))["gateway"]["ociCardBody"]
                self.assertIn("<code>tailscale down</code>", message)
                self.assertLessEqual(set(re.findall(r"<(\w+)>", message)), available)
