import base64
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oci_manager  # noqa: E402

GATEWAY = {"container": {"type": "lxc", "requires_ip_forward": True}}


class ForwardingService(unittest.TestCase):
    """The gateway turns on forwarding in its own network, not in the host."""

    def run_start(self, accept_ra):
        # Run start() of the service against a copy of /proc/sys/net.
        with tempfile.TemporaryDirectory() as root:
            net = Path(root)
            (net / "ipv4").mkdir()
            (net / "ipv4" / "ip_forward").write_text("0\n")
            for name, value in {"all": "0", **accept_ra}.items():
                conf = net / "ipv6" / "conf" / name
                conf.mkdir(parents=True)
                (conf / "accept_ra").write_text(value + "\n")
                (conf / "forwarding").write_text("0\n")
            body = oci_manager.FORWARDING_SCRIPT.split("start() {", 1)[1]
            script = ("ebegin() { :; }\neend() { return $1; }\nstart() {" + body
                      .replace("/proc/sys/net", str(net)) + "\nstart\n")
            subprocess.run(["sh", "-c", script], check=True)
            return ((net / "ipv4" / "ip_forward").read_text().strip(),
                    (net / "ipv6" / "conf" / "all" / "forwarding").read_text().strip(),
                    {name: (net / "ipv6" / "conf" / name / "accept_ra").read_text().strip()
                     for name in accept_ra})

    def test_start_turns_on_both_families_and_keeps_router_advertisements(self):
        ipv4, ipv6, accept_ra = self.run_start({"default": "1", "eth0": "1", "eth1": "0"})
        self.assertEqual((ipv4, ipv6), ("1", "1"))
        # An interface set not to take advertisements keeps that.
        self.assertEqual(accept_ra, {"default": "2", "eth0": "2", "eth1": "0"})

    def test_the_service_runs_before_tailscale(self):
        self.assertIn("before tailscale", oci_manager.FORWARDING_SCRIPT)

    def ensure(self, rc, out):
        with patch.object(oci_manager, "_run_pve_cmd", return_value=(rc, out, "")) as run:
            changed = oci_manager._ensure_forwarding_in_lxc(9000)
        command = run.call_args[0][0]
        return changed, command

    def test_the_installed_service_is_the_script(self):
        _, command = self.ensure(0, "")
        self.assertEqual(command[:5], ["pct", "exec", "9000", "--", "sh"])
        encoded = re.search(r"echo ([A-Za-z0-9+/=]+) \| base64 -d", command[-1]).group(1)
        self.assertEqual(base64.b64decode(encoded).decode(), oci_manager.FORWARDING_SCRIPT)
        self.assertIn("rc-update add proxmenux-forwarding boot", command[-1])

    def test_changed_only_when_the_service_was_written(self):
        self.assertTrue(self.ensure(0, "changed")[0])
        self.assertFalse(self.ensure(0, "")[0])
        self.assertFalse(self.ensure(1, "changed")[0])

    def test_the_host_is_not_touched(self):
        self.assertFalse(hasattr(oci_manager, "_enable_host_ip_forwarding"))
        source = (SCRIPTS_DIR / "oci_manager.py").read_text()
        self.assertNotIn("/etc/sysctl.d", source)


class ExistingGateways(unittest.TestCase):
    """Installs from earlier versions get the service from the Monitor."""

    def test_other_apps_are_left_alone(self):
        with patch.object(oci_manager, "get_app_definition", return_value={"container": {"type": "lxc"}}), \
                patch.object(oci_manager, "_ensure_forwarding_in_lxc") as ensure:
            self.assertFalse(oci_manager._gateway_forwarding("other", 9000))
        ensure.assert_not_called()

    def test_tailscale_restarts_once_when_the_service_is_new(self):
        with patch.object(oci_manager, "get_app_definition", return_value=GATEWAY), \
                patch.object(oci_manager, "_ensure_forwarding_in_lxc", return_value=True), \
                patch.object(oci_manager, "_run_pve_cmd", return_value=(0, "", "")) as run:
            self.assertTrue(oci_manager._gateway_forwarding("secure-gateway", 9000))
        run.assert_called_once_with(["pct", "exec", "9000", "--", "rc-service", "tailscale", "restart"], timeout=60)

    def update(self, packages, changed):
        with patch.object(oci_manager, "_check_running", return_value=(True, 9000, "")), \
                patch.object(oci_manager, "get_app_definition", return_value=GATEWAY), \
                patch.object(oci_manager, "_ensure_forwarding_in_lxc", return_value=changed), \
                patch.object(oci_manager, "check_app_update_available", return_value={"packages": packages}), \
                patch.object(oci_manager, "_run_pve_cmd", return_value=(0, "", "")) as run:
            result = oci_manager.update_app("secure-gateway")
        restarts = [c for c in run.call_args_list if c[0][0][-2:] == ["tailscale", "restart"]]
        return result, len(restarts)

    def test_an_update_without_packages_still_brings_the_service(self):
        result, restarts = self.update([], changed=True)
        self.assertTrue(result["success"])
        self.assertEqual(restarts, 1)
        self.assertTrue(result["tailscale_restarted"])

    def test_tailscale_restarts_once_when_it_also_was_updated(self):
        _, restarts = self.update([{"name": "tailscale"}], changed=True)
        self.assertEqual(restarts, 1)

    def test_nothing_restarts_when_nothing_changed(self):
        _, restarts = self.update([{"name": "musl"}], changed=False)
        self.assertEqual(restarts, 0)


if __name__ == "__main__":
    unittest.main()
