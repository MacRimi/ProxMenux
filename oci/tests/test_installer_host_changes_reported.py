"""The installer reports host changes truthfully: an existing firewall rule
only counts when it actually lets the subnet in (also when a restored host
monitor gets its rule back), and a dry run checks the host kernel modules
without loading them."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))
import oci_restore_recovery as recovery  # noqa: E402

INSTALLER = (ROOT / "remote" / "install_oci.sh").read_text()

STUBS = """
oci_log() { :; }; msg_info() { :; }; msg_ok() { echo "OK $*"; }; msg_warn() { echo "WARN $*"; }
translate() { printf '%s' "$1"; }; oci_quiet() { "$@"; }; require_command() { :; }
die() { echo "DIE $*"; exit 1; }
"""


def function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S).group(0)


def module_block():
    start = INSTALLER.index("HOST_MODULE_COUNT=")
    return INSTALLER[start:INSTALLER.index("\nfi\n", start) + 4]


def run_bash(body):
    return subprocess.run(["bash", "-c", body], capture_output=True, text=True)


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class HostFirewallRuleMatch(unittest.TestCase):
    RULE = {"type": "in", "action": "ACCEPT", "proto": "tcp", "source": "192.0.2.0/24", "dport": "61208", "enable": 1}

    def apply(self, rules):
        body = STUBS + function("apply_host_monitor_firewall") + f"""
HOST_FIREWALL_ENABLED=1 HOST_FIREWALL_SOURCE=192.0.2.0/24 HOST_FIREWALL_PORT=61208 INSTANCE_ID=x
pvesh() {{ echo "pvesh $1" >&2; [[ $1 != get ]] || printf '%s' '{json.dumps(rules)}'; }}
apply_host_monitor_firewall; echo "status=$?"
"""
        return run_bash(body)

    def test_an_enabled_rule_without_restrictions_is_kept(self):
        result = self.apply([self.RULE])
        self.assertIn("OK Host firewall already allows:", result.stdout)
        self.assertNotIn("pvesh create", result.stderr)

    def test_a_disabled_or_narrower_rule_does_not_count_and_the_rule_is_added(self):
        for change in ({"enable": 0}, {"enable": None}, {"iface": "vmbr1"}, {"dest": "192.0.2.10"},
                       {"sport": "1024"}):
            rule = {key: value for key, value in {**self.RULE, **change}.items() if value is not None}
            with self.subTest(change=change):
                result = self.apply([rule])
                self.assertNotIn("already allows", result.stdout)
                self.assertIn("pvesh create", result.stderr)
                self.assertIn("OK Host firewall rule added:", result.stdout)
                self.assertIn("status=0", result.stdout)


class RestoredMonitorFirewallRule(unittest.TestCase):
    RULE = HostFirewallRuleMatch.RULE
    WANTED = {"vmid": 150, "port": 61208, "source": "192.0.2.0/24", "comment": "ProxMenux OCI firewall x"}

    def add(self, rules):
        calls = []

        def checked(*args):
            calls.append(args[:2])
            return json.dumps(rules) if args[1] == "get" else ""
        with patch.object(recovery, "checked", side_effect=checked), patch.object(recovery, "node", return_value="pve"):
            self.assertTrue(recovery.add_firewall_rule(self.WANTED))
        return ("pvesh", "create") in calls

    def test_only_an_enabled_rule_without_restrictions_counts(self):
        self.assertFalse(self.add([self.RULE]))
        for change in ({"enable": 0}, {"iface": "vmbr1"}, {"dest": "192.0.2.10"}, {"sport": "1024"}):
            with self.subTest(change=change):
                self.assertTrue(self.add([{**self.RULE, **change}]))
        self.assertTrue(self.add([{key: value for key, value in self.RULE.items() if key != "enable"}]))

    def test_the_installation_own_rule_is_never_added_twice(self):
        own = {**self.RULE, "comment": self.WANTED["comment"]}
        for change in ({}, {"enable": 0}, {"iface": "vmbr1"}, {"dest": "192.0.2.10"}, {"sport": "1024"}):
            with self.subTest(change=change):
                self.assertFalse(self.add([{**own, **change}]))
        self.assertTrue(self.add([{**self.RULE, "enable": 0, "comment": "ProxMenux OCI firewall y"}]))


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class DryRunLoadsNoModule(unittest.TestCase):
    def run_block(self, dry_run, found=True):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as plan:
            json.dump({"security": {"host_modules": ["ppp_generic"]}}, plan)
            plan.flush()
            body = STUBS + f"""
DEPLOYMENT_FILE={plan.name} DRY_RUN={dry_run}
modprobe() {{ echo "modprobe $*" >&2; {'return 0' if found else 'return 1'}; }}
""" + module_block() + 'echo "status=$?"\n'
            return run_bash(body)

    def test_a_dry_run_only_checks_that_the_module_exists(self):
        result = self.run_block(1)
        self.assertIn("modprobe --dry-run ppp_generic", result.stderr)
        self.assertNotIn("modprobe ppp_generic", result.stderr)
        self.assertNotIn("Host kernel module loaded", result.stdout)
        self.assertIn("status=0", result.stdout)

    def test_a_dry_run_still_reports_a_missing_module(self):
        result = self.run_block(1, found=False)
        self.assertIn("DIE Could not load the host kernel module: ppp_generic", result.stdout)

    def test_a_real_installation_loads_the_module(self):
        result = self.run_block(0)
        self.assertIn("modprobe ppp_generic", result.stderr)
        self.assertNotIn("--dry-run", result.stderr)


if __name__ == "__main__":
    unittest.main()
