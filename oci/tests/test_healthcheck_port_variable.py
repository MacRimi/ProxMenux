"""AdGuard Home Sync serves its API on the port API_PORT names, or not at all
when it is 0. The check after an update or a recovery follows it, so a turned
off API does not leave the operation waiting for a port that never opens."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

TEMPLATE = {
    "id": "linuxserver-adguardhome-sync",
    "first_run": {"endpoints": [{"label": "Web UI", "scheme": "http", "port": 8080, "path": "/"}]},
    "proxmox": {"installer_profile": {}},
}


class PortVariableTests(unittest.TestCase):
    def test_the_web_port_is_checked_by_default(self):
        self.assertEqual(transaction.effective_healthcheck(TEMPLATE)["port"], 8080)
        self.assertEqual(transaction.effective_healthcheck(TEMPLATE, {"TZ": "Etc/UTC"})["port"], 8080)

    def test_a_turned_off_api_only_needs_the_container_running(self):
        check = transaction.effective_healthcheck(TEMPLATE, {"API_PORT": "0"})
        self.assertEqual(check["type"], "running")

    def test_another_port_is_checked_there(self):
        self.assertEqual(transaction.effective_healthcheck(TEMPLATE, {"API_PORT": "9090"})["port"], 9090)
        self.assertEqual(transaction.effective_healthcheck(TEMPLATE, {"API_PORT": "abc"})["port"], 8080)

    def test_other_applications_ignore_the_variable(self):
        other = dict(TEMPLATE, id="image-something-else")
        self.assertEqual(transaction.effective_healthcheck(other, {"API_PORT": "0"})["port"], 8080)

    def test_the_variables_come_from_the_plan_and_from_the_container(self):
        contract = {"template": {**TEMPLATE, "proxmox": {"installer_profile": {}}},
                    "deployment": {"environment": [{"name": "API_PORT", "value": "0"}]}}
        injected = transaction.with_default_healthcheck(contract)["template"]["proxmox"]["installer_profile"]
        self.assertEqual(injected["startup_healthcheck"]["type"], "running")
        config = b"arch: amd64\nlxc.environment.runtime: API_PORT=0\nlxc.environment.runtime: TZ=Etc/UTC\n"
        self.assertEqual(transaction.config_environment(config), {"API_PORT": "0", "TZ": "Etc/UTC"})

    def test_the_env_property_of_proxmox_is_read_too(self):
        # Proxmox writes the variables as one env line separated by NUL; a
        # variable set twice takes its last value.
        config = (b"arch: amd64\nenv: TZ=UTC\0API_PORT=9000\0BROKEN\n"
                  b"lxc.environment.runtime: OTHER=1\n")
        environment = transaction.config_environment(config)
        self.assertEqual(environment, {"TZ": "UTC", "API_PORT": "9000", "OTHER": "1"})
        self.assertEqual(transaction.effective_healthcheck(TEMPLATE, environment)["port"], 9000)
        config += b"lxc.environment.runtime: API_PORT=0\n"
        self.assertEqual(transaction.config_environment(config)["API_PORT"], "0")

    def test_a_check_saved_by_an_earlier_update_still_follows_the_variable(self):
        # The check derived on 8080 was saved in the record by an update.
        contract = {"template": {**TEMPLATE, "proxmox": {"installer_profile": {}}}, "deployment": {}}
        saved = transaction.with_default_healthcheck(contract)["template"]
        legacy = {key: value for key, value in saved["proxmox"]["installer_profile"]["startup_healthcheck"].items()
                  if key != "derived"}
        saved["proxmox"]["installer_profile"]["startup_healthcheck"] = legacy
        for template in (contract["template"], saved):
            with self.subTest(marked=template is not saved):
                self.assertEqual(transaction.effective_healthcheck(template, {"API_PORT": "0"})["type"], "running")
                self.assertEqual(transaction.effective_healthcheck(template, {"API_PORT": "9090"})["port"], 9090)


if __name__ == "__main__":
    unittest.main()
