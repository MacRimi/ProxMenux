"""The Secure Gateway acts only on the container it deployed, never on
another guest that later holds the same VMID, and leaves nothing behind
when a deployment or a new auth key fails."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import managed_installs  # noqa: E402
import oci_manager  # noqa: E402

IDENTITY = "0b5d4a52-6a58-4bd6-9d0e-1f9b8a0f7c11"
OTHER_IDENTITY = "7f3e2c11-0a4b-4c5d-8e9f-a1b2c3d4e5f6"
TUN = ["lxc.cgroup2.devices.allow: c 10:200 rwm",
       "lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file"]
APP = {
    "name": "Secure Gateway",
    "config_schema": {"auth_key": {"sensitive": True}},
    "container": {"type": "lxc", "packages": ["tailscale"], "services": ["tailscale"],
                  "install_method": "apk", "lxc_config": TUN},
}
# Built in parts so it never looks like a real auth key to secret scanners.
KEY = "tskey-" + "auth-" + "test-placeholder"
LOGGED_OUT = ("You are logged out. The last login error was: "
              "handling register with auth key: AuthKey not found")
UNRELATED = "Some peers are advertising routes but --accept-routes is false"
NO_CONTROL = "Unable to connect to the Tailscale coordination server to synchronize the state of your tailnet."


def config_text(hostname="gateway", notes="", extra=(), snapshot=""):
    lines = [f"#{line}" for line in notes.splitlines()]
    lines += ["arch: amd64", f"hostname: {hostname}", "ostype: alpine", *extra]
    text = "\n".join(lines) + "\n"
    if snapshot:
        text += f"\n[snap]\n{snapshot}\n"
    return text


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.conf_dir = self.root / "lxc"
        self.conf_dir.mkdir()
        base = self.root / "oci"
        base.mkdir()
        for name, value in (("OCI_BASE_DIR", str(base)), ("INSTALLED_FILE", str(base / "installed.json")),
                            ("INSTANCES_DIR", str(base / "instances")), ("CATALOG_FILE", str(base / "catalog.json")),
                            ("ENCRYPTION_KEY_FILE", str(base / ".encryption_key")),
                            ("LXC_CONF_DIR", str(self.conf_dir))):
            patcher = patch.object(oci_manager, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(oci_manager, "get_app_definition",
                               side_effect=lambda app_id: APP if app_id == "secure-gateway" else None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(oci_manager.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)
        oci_manager._app_update_cache.clear()
        self.calls = []
        self.answers = {}

    def register(self, identity=IDENTITY, vmid=9000):
        entry = {"app_id": "secure-gateway", "vmid": vmid, "instance_name": "gateway"}
        if identity:
            entry["identity"] = identity
        oci_manager._save_installed({"version": "1.0.0", "instances": {"secure-gateway": entry}})

    def container(self, text, vmid=9000):
        (self.conf_dir / f"{vmid}.conf").write_text(text)

    def entry(self):
        return oci_manager._load_installed()["instances"].get("secure-gateway")

    def pct(self, cmd, timeout=60, input_text=None):
        self.calls.append((cmd, input_text))
        for key, answer in self.answers.items():
            if " ".join(cmd).find(key) != -1:
                return answer() if callable(answer) else answer
        if cmd[:2] == ["pct", "status"]:
            return 0, "status: running", ""
        return 0, "", ""

    def run_pct(self):
        return patch.object(oci_manager, "_run_pve_cmd", side_effect=self.pct)

    def commands(self):
        return [" ".join(cmd) for cmd, _ in self.calls]


class Verdict(Fixture):
    def verdict(self, text, identity=IDENTITY):
        entry = {"app_id": "secure-gateway", "vmid": 9000, "instance_name": "gateway"}
        if identity:
            entry["identity"] = identity
        return oci_manager.identity_verdict(entry, text)

    def test_the_identity_in_the_notes_proves_the_container(self):
        notes = f"<h1>Secure Gateway</h1>\n<!-- proxmenux-managed-app={IDENTITY} -->"
        self.assertEqual(self.verdict(config_text("renamed", notes)), oci_manager.IDENTITY_OK)

    def test_an_encoded_notes_line_is_read(self):
        notes = f"%3C!-- proxmenux-managed-app={IDENTITY} --%3E"
        self.assertEqual(self.verdict(config_text(notes=notes)), oci_manager.IDENTITY_OK)

    def test_another_deployment_is_another_guest(self):
        notes = f"<!-- proxmenux-managed-app={OTHER_IDENTITY} -->"
        self.assertEqual(self.verdict(config_text(notes=notes, extra=TUN)), oci_manager.IDENTITY_OTHER)

    def test_an_identity_kept_only_in_a_snapshot_does_not_count(self):
        snapshot = f"#<!-- proxmenux-managed-app={IDENTITY} -->\nhostname: gateway"
        self.assertEqual(self.verdict(config_text("web", snapshot=snapshot)), oci_manager.IDENTITY_OTHER)

    def test_without_identity_hostname_and_app_settings_must_match(self):
        self.assertEqual(self.verdict(config_text(extra=TUN), identity=None), oci_manager.IDENTITY_ADOPT)
        self.assertEqual(self.verdict(config_text(extra=TUN)), oci_manager.IDENTITY_ADOPT)
        self.assertEqual(self.verdict(config_text("web"), identity=None), oci_manager.IDENTITY_OTHER)

    def test_a_partial_match_is_left_to_the_user(self):
        # A hostname renamed in Proxmox, or the tun device given another way.
        self.assertEqual(self.verdict(config_text(), identity=None), oci_manager.IDENTITY_UNVERIFIED)
        self.assertEqual(self.verdict(config_text("web", extra=TUN), identity=None),
                         oci_manager.IDENTITY_UNVERIFIED)
        notes = f"<!-- proxmenux-managed-app={OTHER_IDENTITY} -->"
        self.assertEqual(self.verdict(config_text("web", notes, extra=TUN), identity=None),
                         oci_manager.IDENTITY_OTHER)

    def test_no_config_is_no_container(self):
        self.assertEqual(self.verdict(None), oci_manager.IDENTITY_GONE)


class ReusedVmid(Fixture):
    """Another guest holds the VMID of the gateway."""

    def setUp(self):
        super().setUp()
        self.register()
        self.container(config_text("restored-web"))

    def test_start_stop_restart_logs_and_update_never_reach_it(self):
        with self.run_pct():
            results = [oci_manager.start_app("secure-gateway"), oci_manager.stop_app("secure-gateway"),
                       oci_manager.restart_app("secure-gateway"), oci_manager.get_app_logs("secure-gateway"),
                       oci_manager.update_app("secure-gateway"),
                       oci_manager.update_auth_key("secure-gateway", KEY),
                       oci_manager.check_app_update_available("secure-gateway", force=True)]
        self.assertEqual(self.calls, [])
        for result in results:
            self.assertFalse(result.get("success"))
            self.assertIn("is no longer Secure Gateway", result.get("message") or result.get("error"))

    def test_remove_drops_the_entry_and_leaves_the_guest(self):
        with self.run_pct():
            result = oci_manager.remove_app("secure-gateway", remove_data=False)
        self.assertTrue(result["success"])
        self.assertFalse(result["container_removed"])
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.entry())

    def test_the_status_reports_a_stale_entry(self):
        with self.run_pct():
            status = oci_manager.get_app_status("secure-gateway")
        self.assertEqual((status["state"], status.get("stale")), ("error", True))
        self.assertEqual(self.calls, [])

    def test_the_lxc_rows_no_longer_route_it_to_the_gateway(self):
        with self.run_pct():
            listing = oci_manager.list_installed_apps()
        with patch.object(oci_manager, "list_installed_apps", return_value=listing):
            self.assertEqual(managed_installs._get_oci_managed_vmids(), {})
            self.assertIsNone(managed_installs._detect_oci_apps()[0]["_vmid"])


class MissingContainer(Fixture):
    def test_remove_of_a_deleted_gateway_only_drops_the_entry(self):
        self.register()
        with self.run_pct():
            result = oci_manager.remove_app("secure-gateway", remove_data=False)
        self.assertTrue(result["success"])
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.entry())

    def test_an_unreadable_proxmox_config_refuses_and_keeps_the_entry(self):
        self.register()
        self.conf_dir.rmdir()
        with self.run_pct():
            result = oci_manager.remove_app("secure-gateway")
        self.assertFalse(result["success"])
        self.assertEqual(self.calls, [])
        self.assertIsNotNone(self.entry())

    def test_the_destroy_event_drops_the_entry(self):
        self.register()
        self.assertEqual(oci_manager.forget_destroyed_container(9000), ["secure-gateway"])
        self.assertIsNone(self.entry())

    def test_the_destroy_event_keeps_an_entry_whose_container_exists(self):
        self.register()
        self.container(config_text(extra=TUN))
        self.assertEqual(oci_manager.forget_destroyed_container(9000), [])
        self.assertIsNotNone(self.entry())

    def test_the_monitor_forwards_destroy_events(self):
        source = (SCRIPTS_DIR / "flask_server.py").read_text()
        hook = source.index("if action == 'destroy' and not _oci_operation_running(guest_id):")
        self.assertLess(hook, source.index("oci_manager.forget_destroyed_container(guest_id)"))


class UnverifiedContainer(Fixture):
    """An older gateway whose hostname was renamed in Proxmox."""

    def setUp(self):
        super().setUp()
        self.register(identity=None)
        self.container(config_text("renamed", notes="my own note", extra=TUN))

    def test_the_status_shows_it_without_acting_on_it(self):
        with self.run_pct():
            status = oci_manager.get_app_status("secure-gateway")
        self.assertEqual(status["state"], "running")
        self.assertTrue(status["unverified"])
        self.assertFalse(status.get("stale"))
        self.assertEqual((status["code"], status["hostname"]), ("identity_unverified", "renamed"))
        self.assertEqual(self.commands(), ["pct status 9000"])
        self.assertNotIn("identity", self.entry())

    def test_actions_wait_for_the_user_to_confirm_it(self):
        with self.run_pct():
            results = [oci_manager.start_app("secure-gateway"), oci_manager.stop_app("secure-gateway"),
                       oci_manager.update_auth_key("secure-gateway", KEY)]
        self.assertEqual(self.calls, [])
        for result in results:
            self.assertFalse(result["success"])
            self.assertEqual(result["code"], "identity_unverified")

    def test_confirming_it_records_its_identity_and_hostname(self):
        with self.run_pct():
            result = oci_manager.adopt_app("secure-gateway")
        self.assertTrue(result["success"], result)
        entry = self.entry()
        self.assertEqual(entry["instance_name"], "renamed")
        notes = [cmd[-1] for cmd, _ in self.calls if cmd[:2] == ["pct", "set"]]
        self.assertEqual(notes, [f"my own note\n<!-- proxmenux-managed-app={entry['identity']} -->"])
        self.container(config_text("renamed", notes=notes[0], extra=TUN))
        with self.run_pct():
            self.assertTrue(oci_manager.start_app("secure-gateway")["success"])

    def test_remove_forgets_it_and_leaves_the_container(self):
        with self.run_pct():
            result = oci_manager.remove_app("secure-gateway", remove_data=False)
        self.assertTrue(result["success"])
        self.assertEqual((result["container_removed"], result["code"]), (False, "identity_unverified"))
        self.assertEqual(self.calls, [])
        self.assertIsNone(self.entry())

    def test_a_guest_of_another_deployment_cannot_be_confirmed(self):
        self.container(config_text("gateway", notes=f"<!-- proxmenux-managed-app={OTHER_IDENTITY} -->"))
        with self.run_pct():
            result = oci_manager.adopt_app("secure-gateway")
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "identity_other")
        self.assertEqual(self.calls, [])


class OwnContainer(Fixture):
    def test_an_older_gateway_gets_its_identity_on_the_first_status_read(self):
        self.register(identity=None)
        self.container(config_text(extra=TUN))
        with self.run_pct():
            status = oci_manager.get_app_status("secure-gateway")
        self.assertEqual(status["state"], "running")
        identity = self.entry()["identity"]
        notes = [cmd[-1] for cmd, _ in self.calls if cmd[:2] == ["pct", "set"]]
        self.assertEqual(notes, [f"<!-- proxmenux-managed-app={identity} -->"])

    def test_an_older_gateway_gets_its_identity_written_on_the_first_action(self):
        self.register(identity=None)
        self.container(config_text(notes="<h1>Gateway</h1>\nmy own note", extra=TUN))
        with self.run_pct():
            self.assertTrue(oci_manager.start_app("secure-gateway")["success"])
        identity = self.entry()["identity"]
        described = [(cmd, inp) for cmd, inp in self.calls if cmd[:2] == ["pct", "set"]]
        self.assertEqual(len(described), 1)
        notes = described[0][0][-1]
        self.assertTrue(notes.startswith("<h1>Gateway</h1>\nmy own note\n"))
        self.assertIn(f"proxmenux-managed-app={identity}", notes)
        self.assertIn(["pct", "start", "9000"], [cmd for cmd, _ in self.calls])

    def test_remove_reports_a_failed_stop_and_does_not_destroy(self):
        self.register()
        self.container(config_text(notes=f"<!-- proxmenux-managed-app={IDENTITY} -->"))
        self.answers["pct stop"] = (1, "", "CT is locked (backup)")
        with self.run_pct():
            result = oci_manager.remove_app("secure-gateway")
        self.assertFalse(result["success"])
        self.assertIn("CT is locked", result["message"])
        self.assertFalse(any(c.startswith("pct destroy") for c in self.commands()))
        self.assertIsNotNone(self.entry())

    def test_remove_destroys_its_own_container(self):
        self.register()
        self.container(config_text(notes=f"<!-- proxmenux-managed-app={IDENTITY} -->"))
        with self.run_pct():
            result = oci_manager.remove_app("secure-gateway", remove_data=False)
        self.assertTrue(result["success"])
        self.assertIn("pct destroy 9000 --purge", self.commands())
        self.assertIsNone(self.entry())


class Deploy(Fixture):
    def setUp(self):
        super().setUp()
        patches = [patch.object(oci_manager, "_get_next_vmid", return_value=9001),
                   patch.object(oci_manager, "_find_alpine_template", return_value="local:vztmpl/alpine.tar.xz"),
                   patch.object(oci_manager, "_host_arch", return_value="amd64"),
                   patch.object(oci_manager, "_generate_html_description", return_value="<h1>Secure Gateway</h1>"),
                   patch.object(oci_manager, "_install_packages_in_lxc", return_value=""),
                   patch.object(oci_manager, "_enable_services_in_lxc", return_value=True)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tailscale_state = "Running"
        self.online = [True]
        self.health = [LOGGED_OUT]
        self.answers["tailscale status --json"] = self.status

    def status(self):
        online = self.online.pop(0) if len(self.online) > 1 else self.online[0]
        node = {"BackendState": self.tailscale_state, "Self": {"PublicKey": "nodekey:a", "Online": online}}
        if not online:
            node["Health"] = self.health
        return 0, json.dumps(node), ""

    def pct(self, cmd, timeout=60, input_text=None):
        if cmd[:2] == ["pct", "create"]:
            self.container(config_text("gateway"), vmid=9001)
        return super().pct(cmd, timeout, input_text)

    def deploy(self):
        with self.run_pct():
            return oci_manager.deploy_app("secure-gateway", {"auth_key": KEY, "hostname": "gateway",
                                                             "storage": "local-lvm"})

    def test_a_deployment_records_the_identity_in_the_notes_and_the_registry(self):
        result = self.deploy()
        self.assertTrue(result["success"], result)
        identity = self.entry()["identity"]
        notes = [cmd[-1] for cmd, _ in self.calls if cmd[:2] == ["pct", "set"]]
        self.assertIn(f"<!-- proxmenux-managed-app={identity} -->", notes[0])
        text = (self.conf_dir / "9001.conf").read_text()
        self.assertEqual(oci_manager.identity_verdict(self.entry(), text + f"#{notes[0].splitlines()[-1]}\n"),
                         oci_manager.IDENTITY_OK)

    def test_the_auth_key_never_reaches_a_command_line(self):
        self.deploy()
        self.assertFalse(any(KEY in part for cmd, _ in self.calls for part in cmd))
        self.assertIn(KEY, [inp for _, inp in self.calls])

    def test_a_failed_login_removes_the_new_container(self):
        self.answers["tailscale up"] = (1, "", "invalid key: unable to validate API key")
        self.tailscale_state = "NeedsLogin"
        result = self.deploy()
        self.assertFalse(result["success"])
        self.assertEqual((result["code"], result["removed"]), ("tailscale_login_failed", True))
        self.assertIn("pct destroy 9001 --purge", self.commands())
        self.assertIsNone(self.entry())

    def test_a_device_waiting_for_approval_is_deployed(self):
        self.answers["tailscale up"] = (1, "", "timeout waiting for Tailscale service to enter a Running state")
        self.tailscale_state = "NeedsMachineAuth"
        result = self.deploy()
        self.assertTrue(result["success"], result)
        self.assertTrue(result["needs_approval"])
        self.assertIn("admin console", result["message"])
        self.assertFalse(any(c.startswith("pct destroy") for c in self.commands()))
        self.assertIsNotNone(self.entry())

    def test_a_login_that_never_reaches_running_fails(self):
        self.tailscale_state = "NeedsLogin"
        result = self.deploy()
        self.assertEqual(result.get("code"), "tailscale_login_failed")
        self.assertIsNone(self.entry())

    def test_a_login_that_stays_offline_removes_the_new_container(self):
        self.online = [False]
        result = self.deploy()
        self.assertEqual((result["code"], result["removed"]), ("tailscale_login_failed", True))
        self.assertIn("logged out", result["message"])
        self.assertIn("pct destroy 9001 --purge", self.commands())
        self.assertIsNone(self.entry())

    def test_an_accepted_key_that_never_connects_says_so(self):
        self.online, self.health = [False], [UNRELATED]
        result = self.deploy()
        self.assertEqual((result["code"], result["removed"]), ("tailscale_not_connected", True))
        self.assertIn("pct exec 9001 -- rc-service tailscale restart", self.commands())
        self.assertEqual(result["message"],
                         "The auth key was accepted and the machine was registered in the tailnet, but the "
                         "gateway did not connect to the Tailscale control server. The container was removed. "
                         "If the key is single-use, it is now used up. Remove the offline machine from the "
                         "Machines list of the Tailscale admin console before deploying again.")
        self.assertIn("pct destroy 9001 --purge", self.commands())
        self.assertIsNone(self.entry())

    def test_an_accepted_key_is_deployed_once_tailscale_reconnects(self):
        self.online, self.health = [False], [NO_CONTROL]

        def restart():
            self.online = [True]
            return 0, "", ""

        self.answers["rc-service tailscale restart"] = restart
        result = self.deploy()
        self.assertTrue(result["success"], result)
        self.assertFalse(any(c.startswith("pct destroy") for c in self.commands()))

    def test_a_node_that_connects_after_a_moment_is_deployed(self):
        self.online = [False, False, True]
        result = self.deploy()
        self.assertTrue(result["success"], result)
        self.assertFalse(any(c.startswith("pct destroy") for c in self.commands()))

    def test_a_failed_start_removes_the_new_container(self):
        self.answers["pct start"] = (1, "", "startup for container '9001' failed")
        result = self.deploy()
        self.assertEqual((result["code"], result["removed"]), ("start_failed", True))
        self.assertIn("pct destroy 9001 --purge", self.commands())
        self.assertIsNone(self.entry())

    def test_unwritten_lxc_settings_remove_the_new_container(self):
        real_open = open

        def refuse(path, *args, **kwargs):
            if str(path).endswith("9001.conf") and args and args[0] == "a":
                raise PermissionError("read-only file system")
            return real_open(path, *args, **kwargs)

        with patch("builtins.open", side_effect=refuse):
            result = self.deploy()
        self.assertEqual((result["code"], result["removed"]), ("lxc_config_failed", True))
        self.assertIn("pct destroy 9001 --purge", self.commands())
        self.assertFalse(any(c.startswith("pct start") for c in self.commands()))
        self.assertIsNone(self.entry())


class Disconnection(unittest.TestCase):
    def reason(self, health, online=False):
        return oci_manager._tailscale_disconnection(
            {"BackendState": "Running", "Self": {"Online": online}, "Health": health})

    def test_only_a_login_or_control_warning_is_a_reason(self):
        self.assertEqual(self.reason([UNRELATED]), oci_manager.TAILSCALE_OFFLINE)
        self.assertEqual(self.reason([UNRELATED, NO_CONTROL]), NO_CONTROL)
        self.assertEqual(self.reason([NO_CONTROL, LOGGED_OUT]), LOGGED_OUT)
        self.assertEqual(self.reason([UNRELATED], online=True), "")
        self.assertEqual(oci_manager._disconnection_detail(self.reason([UNRELATED])), "")


class AuthKey(Fixture):
    """tailscale up of a node with settings changed in the container."""
    SETTINGS = ["--advertise-routes=192.168.0.0/24", "--hostname=my gateway", "--ssh"]

    def setUp(self):
        super().setUp()
        self.register()
        self.container(config_text(notes=f"<!-- proxmenux-managed-app={IDENTITY} -->", extra=TUN))
        self.node = {"BackendState": "Running", "Self": {"PublicKey": "nodekey:old", "Online": True}}
        self.accepted, self.resumable, self.after = True, True, "Running"
        self.rejected_offline, self.restart_reconnects, self.new_online = False, False, True
        self.answers["tailscale status --json"] = lambda: (0, json.dumps(self.node), "")
        patcher = patch.object(oci_manager, "_gateway_forwarding", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def pct(self, cmd, timeout=60, input_text=None):
        if cmd[4:6] == ["tailscale", "up"]:
            self.calls.append((cmd, input_text))
            return self.tailscale_up(cmd[6:])
        if cmd[4:] == ["rc-service", "tailscale", "restart"] and self.restart_reconnects:
            self.reconnect()
        return super().pct(cmd, timeout, input_text)

    def reconnect(self):
        self.node["BackendState"] = "Running"
        self.node["Self"]["Online"] = True
        self.node.pop("Health", None)

    def tailscale_up(self, args):
        if not args:
            if self.resumable:
                self.reconnect()
            return 0, "", ""
        settings = [arg for arg in args if arg.split("=")[0] not in ("--authkey", "--force-reauth", "--timeout")]
        if sorted(settings) != sorted(self.SETTINGS):
            return 1, "", ("Error: changing settings via 'tailscale up' requires mentioning all\n"
                           "non-default flags. To proceed, either re-run your command with --reset or\n"
                           "use the command below to explicitly mention the current value of\n"
                           "all non-default settings:\n\n\ttailscale up --auth-key=file:/run/key "
                           "--force-reauth --timeout=1m0s --advertise-routes=192.168.0.0/24 "
                           "--hostname='my gateway' --ssh\n\n")
        if not self.accepted:
            if self.rejected_offline:
                self.node["Self"]["Online"] = False
                self.node["Health"] = [LOGGED_OUT]
            else:
                self.node["BackendState"] = "NeedsLogin"
            return 1, "", "backend error: invalid key"
        self.node = {"BackendState": self.after, "Self": {"PublicKey": "nodekey:new", "Online": self.new_online}}
        return (0, "", "") if self.after == "Running" else (1, "", "timeout waiting")

    def update(self):
        with self.run_pct():
            return oci_manager.update_auth_key("secure-gateway", KEY)

    def ups(self):
        return [cmd[6:] for cmd, _ in self.calls if cmd[4:6] == ["tailscale", "up"]]

    def test_every_current_setting_is_kept(self):
        result = self.update()
        self.assertTrue(result["success"], result)
        self.assertFalse(any("logout" in c or "--reset" in c for c in self.commands()))
        self.assertEqual(len(self.ups()), 2)
        self.assertIn("--force-reauth", self.ups()[1])
        self.assertTrue(set(self.SETTINGS) <= set(self.ups()[1]))
        self.assertFalse(any(KEY in part for cmd, _ in self.calls for part in cmd))

    def test_a_rejected_key_brings_the_previous_login_back(self):
        self.accepted = False
        result = self.update()
        self.assertFalse(result["success"])
        self.assertTrue(result["previous_login_kept"])
        self.assertIn("keeps its previous login", result["message"])
        self.assertEqual(self.ups()[-1], [])

    def test_a_login_that_cannot_come_back_is_reported(self):
        self.accepted, self.resumable = False, False
        result = self.update()
        self.assertFalse(result["previous_login_kept"])
        self.assertIn("could not be brought back", result["message"])

    def test_a_rejected_key_that_leaves_the_node_offline_restarts_tailscale(self):
        self.accepted, self.rejected_offline, self.restart_reconnects = False, True, True
        result = self.update()
        self.assertFalse(result["success"])
        self.assertTrue(result["previous_login_kept"], result)
        self.assertIn("pct exec 9000 -- rc-service tailscale restart", self.commands())
        self.assertIn("--force-reauth", self.ups()[-1])
        self.assertEqual(self.node["Self"], {"PublicKey": "nodekey:old", "Online": True})

    def test_an_offline_node_that_does_not_reconnect_is_reported(self):
        self.accepted, self.rejected_offline = False, True
        result = self.update()
        self.assertFalse(result["success"])
        self.assertFalse(result["previous_login_kept"])
        self.assertIn("not connected to Tailscale", result["message"])
        self.assertNotIn("keeps its previous login", result["message"])

    def test_an_unreachable_control_server_changes_nothing(self):
        self.resumable = False

        def unreachable(args):
            self.node = {"BackendState": "NoState", "Health": ["You are logged out."],
                         "Self": {"PublicKey": "nodekey:" + "0" * 64, "Online": False}}
            return 1, "", "timeout waiting for Tailscale service to enter a Running state"

        self.tailscale_up = lambda args: unreachable(args) if args else (0, "", "")
        result = self.update()
        self.assertFalse(result["success"])
        self.assertTrue(result["previous_login_kept"], result)
        self.assertIn("control server could not be reached", result["message"])
        self.assertIn("nothing was changed", result["message"])
        self.assertNotIn("accepted", result["message"])

    def test_an_all_zero_node_key_is_no_login(self):
        zero = {"BackendState": "NoState", "Self": {"PublicKey": "nodekey:" + "0" * 64}}
        self.assertEqual(oci_manager._tailscale_node_key(zero), "")
        self.assertEqual(oci_manager._tailscale_node_key(self.node), "nodekey:old")

    def test_a_new_key_left_offline_counts_once_tailscale_reconnects(self):
        self.new_online, self.restart_reconnects = False, True
        result = self.update()
        self.assertTrue(result["success"], result)
        self.assertIn("pct exec 9000 -- rc-service tailscale restart", self.commands())

    def test_a_new_key_that_never_connects_is_not_reported_as_updated(self):
        self.new_online = False
        result = self.update()
        self.assertFalse(result["success"])
        self.assertFalse(result["previous_login_kept"])
        self.assertEqual(result["message"],
                         "The new auth key was accepted and replaced the previous login, but the gateway "
                         "did not connect to the Tailscale control server.")
        self.assertEqual(self.node["Self"], {"PublicKey": "nodekey:new", "Online": False})

    def test_an_unrelated_warning_is_not_given_as_the_reason(self):
        self.new_online = False
        real_up = self.tailscale_up

        def up(args):
            answer = real_up(args)
            if self.node["Self"]["PublicKey"] == "nodekey:new":
                self.node["Health"] = [UNRELATED]
            return answer

        self.tailscale_up = up
        result = self.update()
        self.assertFalse(result["success"])
        self.assertNotIn("accept-routes", result["message"])
        self.assertTrue(result["message"].endswith("did not connect to the Tailscale control server."))

    def test_a_key_that_cannot_be_passed_changes_nothing(self):
        self.answers["umask 077"] = (1, "", "read-only file system")
        result = self.update()
        self.assertFalse(result["success"])
        self.assertTrue(result["previous_login_kept"])
        self.assertIn("keeps its previous login", result["message"])
        self.assertEqual(self.ups(), [])

    def test_an_offline_node_is_not_said_to_keep_its_login_when_nothing_changed(self):
        self.node["Self"]["Online"] = False
        self.node["Health"] = [LOGGED_OUT]
        self.answers["umask 077"] = (1, "", "read-only file system")
        result = self.update()
        self.assertFalse(result["success"])
        self.assertFalse(result["previous_login_kept"])
        self.assertIn("Nothing was changed; the gateway is still not connected to Tailscale",
                      result["message"])
        self.assertEqual(self.ups(), [])
        self.assertNotIn("pct exec 9000 -- rc-service tailscale restart", self.commands())

    def test_a_stopped_node_logs_in_with_the_new_key(self):
        self.node["BackendState"] = "Stopped"
        result = self.update()
        self.assertTrue(result["success"], result)
        self.assertIn("--force-reauth", self.ups()[-1])
        self.assertEqual(self.node["Self"]["PublicKey"], "nodekey:new")

    def test_the_old_login_coming_back_is_not_a_new_key(self):
        self.tailscale_up = lambda args: (0, "", "")
        result = self.update()
        self.assertFalse(result["success"])
        self.assertIn("new auth key was not used", result["message"])

    def test_a_key_waiting_for_approval_is_reported(self):
        self.after = "NeedsMachineAuth"
        result = self.update()
        self.assertTrue(result["success"], result)
        self.assertTrue(result["needs_approval"])


if __name__ == "__main__":
    unittest.main()
