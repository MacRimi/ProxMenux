"""Render the two Home Assistant REST sensors copied from the integrations guide."""
import json
from pathlib import Path
import unittest

from jinja2 import StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment
import yaml


WEB = Path(__file__).resolve().parents[3] / "web"


class HomeAssistantUpdates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        page = WEB / "app/[locale]/docs/monitor/integrations/page.tsx"
        section = page.read_text(encoding="utf-8").split('id="home-assistant-lxc-updates"', 1)[1]
        block = section.split('code={`', 1)[1].split('`}', 1)[0]
        # Leave Home Assistant's !secret reference untouched.
        resource, = yaml.load(block, Loader=yaml.BaseLoader)
        env = ImmutableSandboxedEnvironment(undefined=StrictUndefined)
        cls.sensors = {s["unique_id"]: env.from_string(s["value_template"]) for s in resource["sensor"]}

    def counts(self, *rows):
        return tuple(int(self.sensors[key].render(value_json=rows)) for key in
                     ("proxmenux_lxc_app_updates", "proxmenux_lxc_os_updates"))

    def test_api_reference_example_matches_the_image_in_the_inventory(self):
        source = WEB / "messages/en/docs/monitor/api-reference.json"
        ct = json.loads(json.loads(source.read_text(encoding="utf-8"))["vms"]["lxcUpdatesCode"])
        app, = ct["app_watches"]
        image, = ct["docker_inventory"]["images"]
        self.assertIn(app["container_name"], image["used_by"])
        self.assertEqual(app["docker_image_reference"], image["reference"])
        self.assertEqual(app["docker_update_available"], image["update_available"])
        self.assertEqual(self.counts(ct), (1, 1))

    def test_delegated_images_respect_exclusions_and_are_unique_per_container(self):
        app = dict(id="a", update_via="docker", docker_image_reference="app:latest",
                   docker_update_available=True, exclude_from_badge=True)
        ct = dict(type="lxc", app_watches=[app], docker_inventory={"update_count": 1})
        self.assertEqual(self.counts(ct), (0, 0))
        included = dict(app, id="b", exclude_from_badge=False)
        ct["app_watches"] += [included, dict(included, id="c")]
        self.assertEqual(self.counts(ct, dict(ct, vmid=102)), (2, 0))
        ct["app_watches"].append(dict(included, id="d", docker_image_reference=None))
        self.assertEqual(self.counts(ct), (2, 0))

    def test_registered_docker_uses_inventory_once_and_counts_the_engine_separately(self):
        apps = [dict(id="a", update_via="docker", docker_update_available=True),
                dict(helper_slug="docker", update_available=True),
                dict(update_available=True, exclude_from_badge=True)]
        ct = dict(type="lxc", app_watches=apps, docker_inventory={"update_count": 3})
        self.assertEqual(self.counts(ct), (4, 0))
        self.assertEqual(self.counts(dict(ct, docker_inventory=None)), (1, 0))

    def test_missing_and_unknown_values_do_not_hide_other_updates(self):
        missing = dict(type="lxc", app_watches=None, update_check=None)
        apps = [dict(update_available=True), dict(update_available=None),
                dict(update_via="docker", update_available=True, docker_update_available=None)]
        ct = dict(type="lxc", app_watches=apps, update_check={"available": True, "count": 20})
        self.assertEqual(self.counts({"type": "lxc"}, missing, dict(ct, type="qemu"), ct), (1, 1))

    def test_os_sensor_counts_containers_with_pending_packages_not_packages(self):
        pending = dict(type="lxc", update_check={"count": 3, "available": False})
        clear = dict(type="lxc", update_check={"count": 0, "available": True})
        self.assertEqual(self.counts(pending), (0, 1))
        self.assertEqual(self.counts(clear), (0, 0))
