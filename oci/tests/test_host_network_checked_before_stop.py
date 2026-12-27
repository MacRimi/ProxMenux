"""What the installer needs of the host network is asked while the current
container still runs: a bridge without the address host-gateway needs, an
address setting the installer cannot use or a host monitor without its bridge
address stop an update or recreation before anything is stopped. A
host-monitor firewall rule is only added by the first installation, so a
changed subnet no longer stops a rebuild."""

import copy
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(Path(__file__).resolve().parent)]

import oci_instance_transaction as transaction  # noqa: E402
from oci_installation_state import sha  # noqa: E402
from test_external_tags import config, record  # noqa: E402

INSTALLER = (ROOT / "remote/install_oci.sh").read_text()
FUNCTIONS = ("json_value", "require_command", "validate_host_monitor", "validate_host_monitor_firewall",
             "validate_ipv4_setting", "validate_host_network", "host_gateway_address", "validate_extra_hosts")
STUBS = r'''
translate() { printf '%s' "$1"; }
die() { printf '[ERROR] %s\n' "$*"; exit 1; }
oci_log() { :; }
ip() { [[ -n ${BRIDGE_CIDR:-} ]] && printf '7: %s    inet %s brd 0.0.0.0 scope global %s\n' "$BRIDGE" "$BRIDGE_CIDR" "$BRIDGE"; return 0; }
ss() { echo "ss" >> "$CALLS"; }
'''


def shell_functions():
    return "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S).group(0)
                   for name in FUNCTIONS)


def monitor_template():
    return {"proxmox": {"installer_profile": {"host_monitor": "glances",
                                              "host_monitor_firewall": {"protocol": "tcp", "web_port": 61208}}},
            "container_contract": {"ports": [{"protocol": "tcp", "container_port": 61208}]}}


def monitor_deployment(**firewall):
    return {"host_monitor": "glances", "network": {"bridge": "vmbr0", "ipv4": "host", "firewall": False},
            "security": {"unprivileged": False, "privileged_acknowledged": True},
            "host_firewall": dict({"confirmed": True, "bridge": "vmbr0", "source": "192.0.2.0/24",
                                   "protocol": "tcp", "port": 61208}, **firewall)}


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
class InstallerHostNetworkCheck(unittest.TestCase):
    def check(self, deployment, template=None, mode="check", bridge_cidr="192.0.2.10/24", transaction_journal=""):
        with tempfile.TemporaryDirectory() as name:
            files = {"TEMPLATE_FILE": Path(name, "template.json"), "DEPLOYMENT_FILE": Path(name, "deployment.json")}
            files["TEMPLATE_FILE"].write_text(json.dumps(template or {}))
            files["DEPLOYMENT_FILE"].write_text(json.dumps(deployment))
            calls = Path(name, "calls")
            calls.touch()
            done = subprocess.run(
                ["bash", "-euc", STUBS + shell_functions() + 'validate_host_network\necho "STATIC=$STATIC_IPV4"'],
                env=dict(os.environ, **{key: str(value) for key, value in files.items()}, DRY_RUN=mode,
                         BRIDGE_CIDR=bridge_cidr or "", CALLS=str(calls), APP_ID="image-glances",
                         IMAGE_REF="nicolargo/glances:latest", PROXMENUX_OCI_TRANSACTION=transaction_journal),
                capture_output=True, text=True)
            return done, calls.read_text()

    def network(self, ipv4="dhcp", **extra):
        return dict({"network": {"bridge": "vmbr9", "ipv4": ipv4, "firewall": False}}, **extra)

    def test_host_gateway_needs_an_address_on_the_bridge(self):
        deployment = self.network(extra_hosts=[{"hostname": "host.docker.internal", "address": "host-gateway"}])
        done, _ = self.check(deployment, bridge_cidr=None)
        self.assertEqual(done.returncode, 1)
        self.assertIn("The bridge has no IPv4 address for the host-gateway entry of the Compose extra hosts: vmbr9",
                      done.stdout)
        self.assertEqual(self.check(deployment)[0].returncode, 0)
        other = self.network(extra_hosts=[{"hostname": "db", "address": "10.77.8.2"}])
        self.assertEqual(self.check(other, bridge_cidr=None)[0].returncode, 0)

    def test_only_an_address_the_installer_can_use_is_accepted(self):
        for ipv4, static in (("dhcp", ""), ("manual", ""), ("192.168.1.50/24", "192.168.1.50"),
                             ("10.0.0.08/8", "10.0.0.08")):
            with self.subTest(ipv4=ipv4):
                done, _ = self.check(self.network(ipv4))
                self.assertEqual(done.returncode, 0, done.stdout)
                self.assertIn(f"STATIC={static}\n", done.stdout)
        for ipv4 in (None, "", "host", "192.168.1.50", "300.1.1.1/24", "1.2.3.4/33", "auto", "manual;id"):
            with self.subTest(ipv4=ipv4):
                done, _ = self.check(self.network(ipv4))
                self.assertEqual(done.returncode, 1)
                self.assertIn("The IPv4 setting of the container network cannot be used:", done.stdout)

    def test_the_probe_and_the_certificate_use_only_a_fixed_address(self):
        self.assertNotIn("$IPV4 != dhcp", INSTALLER)
        self.assertNotIn("${IPV4%%/*}", INSTALLER.split("validate_ipv4_setting() {", 1)[1].split("\n}\n", 1)[1])
        self.assertIn('san="${san},IP:${STATIC_IPV4}"', INSTALLER)
        self.assertIn("IP=$STATIC_IPV4", INSTALLER)

    def test_a_rebuild_keeps_the_firewall_rule_of_the_installation(self):
        changed = monitor_deployment(source="198.51.100.0/24", bridge="vmbr1")
        done, calls = self.check(changed, monitor_template())
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(calls, "")
        done, _ = self.check(changed, monitor_template(), mode="0", transaction_journal="/tmp/journal")
        self.assertEqual(done.returncode, 0, done.stdout)
        done, _ = self.check(changed, monitor_template(), mode="0")
        self.assertEqual(done.returncode, 1)
        self.assertIn("The host-monitor firewall bridge does not match the selected bridge", done.stdout)
        done, _ = self.check(monitor_deployment(source="198.51.100.0/24"), monitor_template(), mode="0")
        self.assertIn("The host-monitor firewall subnet changed; no firewall rule was added", done.stdout)
        done, calls = self.check(monitor_deployment(), monitor_template(), mode="0")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(calls, "ss\n")

    def test_a_port_declared_by_another_recipe_still_stops_before_anything_is_stopped(self):
        template = monitor_template()
        template["proxmox"]["installer_profile"]["host_monitor_firewall"]["web_port"] = 61209
        done, _ = self.check(monitor_deployment(), template)
        self.assertEqual(done.returncode, 1)
        self.assertIn("The host-monitor firewall port is not declared by this profile", done.stdout)

    def test_a_host_monitor_needs_the_address_of_its_bridge(self):
        done, _ = self.check(monitor_deployment(), monitor_template(), bridge_cidr=None)
        self.assertEqual(done.returncode, 1)
        self.assertIn("The host has no IPv4 address on the selected bridge", done.stdout)

    def test_the_check_mode_ends_before_anything_is_created_or_logged(self):
        branch = INSTALLER.index("if [[ $DRY_RUN == check ]]; then\n  trap - EXIT\n  validate_host_network\n  exit 0\nfi")
        for later in ('oci_log_init "${LOG_NAME#linuxserver-}"', 'oci_quiet modprobe "$HOST_MODULE"',
                      'vmid_taken "$VMID" && die', "CT_CREATED=1"):
            self.assertLess(branch, INSTALLER.index(later), later)


class TransactionAsksBeforeStopping(unittest.TestCase):
    def test_the_installer_check_mode_is_run_and_its_error_refuses(self):
        def failed(args, **kwargs):
            self.assertEqual(args[0], "bash")
            self.assertTrue(args[1].endswith("install_oci.sh"))
            self.assertEqual(args[-1], "check")
            self.assertEqual(json.loads(Path(args[3]).read_text())["network"]["bridge"], "vmbr9")
            self.assertNotIn("PROXMENUX_OCI_TRANSACTION", kwargs["env"])
            return subprocess.CompletedProcess(args, 1, "\x1b[31m[ERROR] The IPv4 setting of the container "
                                               "network cannot be used: auto\x1b[0m\n", "")
        with patch.object(transaction.subprocess, "run", side_effect=failed), patch.object(transaction, "log"), \
                patch.dict(os.environ, {"PROXMENUX_OCI_TRANSACTION": "/journal"}):
            with self.assertRaises(ValueError) as refused:
                transaction.check_host_network({}, {"network": {"bridge": "vmbr9"}})
        self.assertEqual(str(refused.exception), "The IPv4 setting of the container network cannot be used: auto")
        with patch.object(transaction.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            transaction.check_host_network({}, {"network": {}})

    def test_a_check_that_does_not_end_refuses_without_a_traceback(self):
        timeout = subprocess.TimeoutExpired(["bash"], 120)
        with patch.object(transaction.subprocess, "run", side_effect=timeout), patch.object(transaction, "log"):
            with self.assertRaises(ValueError) as refused:
                transaction.check_host_network({}, {"network": {}})
        self.assertEqual(str(refused.exception), "The host network could not be checked")

    def apply(self, folder, current, check):
        saved = record()
        archive = folder / "image.tar"
        archive.write_bytes(b"fixture")
        commands = []

        def command(*args):
            commands.append(args)
            if args[:2] == ("pct", "config"):
                return current
            if args[:3] in (("pvesh", "get", "/cluster/ha/resources"), ("pvesh", "get", "/cluster/replication")):
                return b"[]"
            if args[:2] == ("pct", "status"):
                return b"status: running"
            self.fail(f"Unexpected host command: {args}")

        image = {"architecture": "amd64", "os": "linux", "manifest_digest": "sha256:new", "defaults": {}}
        with (patch.object(transaction.instances, "read", return_value=saved),
              patch.object(transaction, "run", side_effect=command),
              patch.object(transaction, "check_archive"),
              patch.object(transaction.layer_paths, "prepare", return_value=None),
              patch.object(transaction, "image_from_archive", return_value=image),
              patch.object(transaction.work_backup, "locate", side_effect=lambda directory, *_: directory),
              patch.object(transaction, "check_restore_room"),
              patch.object(transaction, "check_host_network", side_effect=check),
              patch.object(transaction, "open_log"),
              patch.object(transaction, "stop") as stop,
              patch.object(transaction, "checkpoint") as checkpoint,
              redirect_stdout(io.StringIO())):
            proposal = {"operation": "recreate", "candidate": copy.deepcopy(saved)}
            with self.assertRaises(ValueError) as refused:
                transaction.apply(folder, 200, archive, "recreate", proposal=proposal)
        stop.assert_not_called()
        checkpoint.assert_not_called()
        self.assertFalse(any(args[:2] in (("pct", "stop"), ("pct", "destroy")) or args[0] == "vzdump"
                             for args in commands))
        return str(refused.exception)

    def test_a_bridge_adopted_from_proxmox_is_checked_before_the_container_is_stopped(self):
        seen = []

        def check(template, deployment):
            seen.append(copy.deepcopy(deployment["network"]))
            raise ValueError("The bridge has no IPv4 address for the host-gateway entry of the Compose extra hosts: vmbr9")
        with tempfile.TemporaryDirectory() as name:
            message = self.apply(Path(name), config("oci;proxmenux").replace(b"bridge=vmbr0", b"bridge=vmbr9"), check)
        self.assertIn("vmbr9", message)
        self.assertEqual(seen, [{"bridge": "vmbr9", "mac_address": "02:00:00:00:00:01"}])

    def test_an_address_setting_without_ip_is_manual(self):
        saved = record()
        for current, expected in ((b"ip=dhcp\nnet1", b"ip=manual\nnet1"), (b",ip=dhcp\nnet1", b"\nnet1")):
            with self.subTest(expected=expected):
                changed = config("oci;proxmenux").replace(current, expected)
                self.assertEqual(transaction.external_changes(saved, changed), {"ipv4": "manual"})
        self.assertIsNone(transaction.network_fields(None)["ipv4"])

    def test_a_stack_asks_for_every_member_before_it_is_stopped(self):
        source = (ROOT / "remote/oci_stack_native.py").read_text()
        preflight = source.split("    def preflight(self):", 1)[1].split("\n    def ", 1)[0]
        self.assertLess(preflight.index("member_tx.preflight(checked, checked, config, coordinated=True, snapshots=None)"),
                        preflight.index("member_tx.check_host_network(checked['template'], checked['deployment'])"))
        execute = source.index("adapter.preflight()")
        self.assertLess(execute, source.index("stack_tx.execute(journal, adapter, plan)"))


if __name__ == "__main__":
    unittest.main()
