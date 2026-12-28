"""The official Tailscale gateway recipe and the Tailscale OCI app of the
catalog are recognised as the Secure Gateway, report only what the page
shows, and are logged in without touching an existing login, a command line
or the container itself. The LXC gateway never takes them for its own
container."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import lxc_apps  # noqa: E402
import oci_instance_info  # noqa: E402
import oci_manager  # noqa: E402
import secure_gateway_oci as gw  # noqa: E402

INSTALLATION = "3c1f7a2e-5b6d-4e8f-9a0b-1c2d3e4f5a6b"
OFFICIAL = "image-tailscale-gateway"
OTHER = "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"
# Built in parts so it never looks like a real auth key to secret scanners.
KEY = "tskey-" + "auth-" + "test-placeholder"
SECRET_VALUES = ("https://login.tailscale.com/a/secret-link", "user@example.com",
                 "nodekey:" + "ab" * 32, "peer-host", "cap-secret")


def record(vmid, installation=INSTALLATION, status="installed", template_id="image-tailscale", **extra):
    template = {"id": template_id, "proxmox": {},
                "container_contract": {"image": {"repository": "tailscale/tailscale", "tag": "latest"}}}
    data = {"schema_version": 1, "vmid": vmid, "installation_id": installation, "status": status,
            "template": template, "deployment": {"hostname": "tailscale"}}
    data.update(extra)
    return data


def config_text(installation=INSTALLATION, hostname="tailscale", onboot=False, notes=""):
    lines = [f"#{line}" for line in notes.splitlines()]
    if installation:
        lines.append(f"#<!-- proxmenux-instance={installation} -->")
    lines += ["arch: amd64", f"hostname: {hostname}", "ostype: alpine", "dev0: path=/dev/net/tun",
              "lxc.environment.runtime: PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"]
    if onboot:
        lines.append("onboot: 1")
    return "\n".join(lines) + "\n"


def status_json(state="Running", online=True, health=(), with_secrets=True,
                primary=("192.168.0.0/24",), approved=("192.168.0.0/24",)):
    node = {"HostName": "proxmox-gateway", "DNSName": "proxmox-gateway.tail1234.ts.net.",
            "TailscaleIPs": ["100.64.0.5", "fd7a:115c:a1e0::5"], "Online": online,
            "AllowedIPs": ["100.64.0.5/32", "fd7a:115c:a1e0::5/128", *approved],
            "PrimaryRoutes": list(primary), "ExitNodeOption": False, "KeyExpiry": "2027-06-01T00:00:00Z"}
    data = {"BackendState": state, "Version": "1.104.7-t1234abcd-g5678", "Health": list(health), "Self": node}
    if with_secrets:
        node["PublicKey"] = SECRET_VALUES[2]
        node["UserID"] = 123
        node["CapMap"] = {"cap-secret": None}
        data["AuthURL"] = SECRET_VALUES[0]
        data["User"] = {"123": {"LoginName": SECRET_VALUES[1]}}
        data["Peer"] = {"nodekey:peer": {"HostName": SECRET_VALUES[3]}}
    return json.dumps(data)


PREFS = json.dumps({"Hostname": "proxmox-gateway", "AdvertiseRoutes": ["192.168.0.0/24", "0.0.0.0/0", "::/0"],
                    "RouteAll": True, "WantRunning": True, "LoggedOut": False})


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.conf_dir = self.root / "lxc"
        self.conf_dir.mkdir()
        self.instances = self.root / "instances"
        self.instances.mkdir()
        base = self.root / "oci"
        base.mkdir()
        for target, name, value in (
                (lxc_apps, "_OCI_INSTANCE_ROOT", str(self.instances)),
                (oci_manager, "LXC_CONF_DIR", str(self.conf_dir)),
                (oci_manager, "OCI_BASE_DIR", str(base)),
                (oci_manager, "INSTALLED_FILE", str(base / "installed.json")),
                (oci_manager, "INSTANCES_DIR", str(base / "instances")),
                (oci_manager, "CATALOG_FILE", str(base / "catalog.json")),
                (gw, "SETTINGS_DIR", str(self.root / "secure-gateway-oci"))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, name, kwargs in (
                (oci_instance_info, "_conf_dir", {"return_value": self.conf_dir}),
                (oci_instance_info, "info", {"return_value": {"updates_blocked": False}}),
                (oci_instance_info, "operation_in_progress", {"return_value": False}),
                (lxc_apps, "load_sidecar", {"return_value": None}),
                (lxc_apps, "ensure_oci_registration", {"return_value": False}),
                (gw.time, "sleep", {}),
                (oci_manager.time, "sleep", {})):
            patcher = patch.object(target, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.calls = []
        self.answers = {}
        self.ct_state = "running"
        patcher = patch.object(oci_manager, "_run_pve_cmd", side_effect=self.pct)
        patcher.start()
        self.addCleanup(patcher.stop)

    def install(self, vmid=120, data=None, config=None):
        folder = self.instances / str(vmid)
        folder.mkdir(exist_ok=True)
        (folder / "oci-compose.json").write_text(json.dumps(data if data is not None else record(vmid)))
        (self.conf_dir / f"{vmid}.conf").write_text(config if config is not None else config_text())

    def pct(self, cmd, timeout=60, input_text=None):
        self.calls.append((list(cmd), input_text))
        line = " ".join(cmd)
        for key, answer in self.answers.items():
            if key in line:
                return answer() if callable(answer) else answer
        if cmd[:2] == ["pct", "status"]:
            return 0, f"status: {self.ct_state}", ""
        return 0, "", ""

    def commands(self):
        return [" ".join(cmd) for cmd, _ in self.calls]


class Detection(Fixture):
    def test_the_catalog_tailscale_is_found(self):
        self.install(120)
        self.assertEqual(gw.find_vmid(), 120)

    def test_an_update_or_a_recovery_in_progress_still_counts(self):
        for status in ("updating", "recovering"):
            with self.subTest(status=status):
                self.install(120, record(120, status=status))
                self.assertEqual(gw.find_vmid(), 120)

    def test_what_is_not_the_catalog_tailscale_is_ignored(self):
        cases = {
            "another recipe": (record(121, template_id="image-headscale"), config_text()),
            "a failed install": (record(122, status="failed"), config_text()),
            "a stack member": (record(123, stack_member={"primary_vmid": 99, "name": "ts"}), config_text()),
            "a stack": (record(124, stack={"template": {"id": "image-tailscale"}}), config_text()),
            "a stack-managed container": (record(125, deployment={"stack_managed": True}), config_text()),
            "another installation's mark": (record(126), config_text(installation=OTHER)),
            "no mark": (record(127), config_text(installation=None)),
        }
        custom = record(128)
        custom["template"]["proxmox"]["custom_definition"] = True
        cases["a custom definition"] = (custom, config_text())
        for name, (data, config) in cases.items():
            with self.subTest(name):
                self.install(data["vmid"], data, config)
        # The registry folder of the LXC gateway is not a VMID.
        (self.instances / "secure-gateway").mkdir()
        (self.instances / "secure-gateway" / "config.json").write_text("{}")
        self.assertIsNone(gw.find_vmid())

    def test_the_lowest_of_two_is_reported(self):
        self.install(140)
        self.install(130, record(130, installation=OTHER), config_text(installation=OTHER))
        self.assertEqual(gw.find_vmid(), 130)

    def test_no_registry_means_no_gateway(self):
        self.instances.rmdir()
        self.assertIsNone(gw.find_vmid())
        self.assertIsNone(gw.gateway())
        self.assertEqual(gw.gateways(), [])

    def test_the_official_recipe_is_found(self):
        self.install(120, record(120, template_id=OFFICIAL))
        self.assertEqual(gw.find_vmid(), 120)
        self.assertEqual(gw.gateway()["variant"], "official")

    def test_both_recipes_are_gateways_and_the_official_one_comes_first(self):
        self.install(110)
        self.install(150, record(150, installation=OTHER, template_id=OFFICIAL), config_text(installation=OTHER))
        self.assertEqual(gw.find_vmid(), 150)
        listed = gw.gateways()
        self.assertEqual([(item["vmid"], item["variant"]) for item in listed], [(150, "official"), (110, "catalog")])
        self.assertEqual(gw.gateway(), listed[0])

    def test_the_variant_comes_from_the_template_id_not_the_entrypoint(self):
        data = record(120, template_id=OFFICIAL)
        data["template"]["runtime"] = {"compose_entrypoint": ["/bin/sh", "-c", "tailscaled"]}
        self.install(120, data)
        self.assertEqual(gw.gateway()["variant"], "official")
        self.install(120, record(120))
        self.assertEqual(gw.gateway()["variant"], "catalog")


class Projection(Fixture):
    def setUp(self):
        super().setUp()
        self.install(120)
        self.answers["tailscale status --json"] = (0, status_json(), "")
        self.answers["tailscale debug prefs"] = (0, PREFS, "")

    def test_login_links_accounts_peers_and_keys_never_leave(self):
        text = json.dumps(gw.gateway())
        for secret in (*SECRET_VALUES, "AuthURL", "PublicKey", "CapMap", "Peer", "UserID"):
            self.assertNotIn(secret, text)

    def test_the_exit_node_is_split_from_the_routes(self):
        tailscale = gw.gateway()["tailscale"]
        self.assertEqual(tailscale["advertised_routes"], ["192.168.0.0/24"])
        self.assertEqual(tailscale["approved_routes"], ["192.168.0.0/24"])
        self.assertEqual(tailscale["exit_node"], {"advertised": True, "approved": False})
        self.assertTrue(tailscale["accept_routes"])

    def test_a_standby_router_still_shows_its_approved_route(self):
        # Another router is primary for the same LAN: the route is approved
        # here too, only not active.
        self.answers["tailscale status --json"] = (0, status_json(primary=()), "")
        self.assertEqual(gw.gateway()["tailscale"]["approved_routes"], ["192.168.0.0/24"])

    def test_a_route_not_approved_yet_is_pending(self):
        self.answers["tailscale status --json"] = (0, status_json(primary=(), approved=()), "")
        tailscale = gw.gateway()["tailscale"]
        self.assertEqual(tailscale["advertised_routes"], ["192.168.0.0/24"])
        self.assertEqual(tailscale["approved_routes"], [])

    def test_an_approved_exit_node(self):
        self.answers["tailscale status --json"] = (
            0, status_json(approved=("192.168.0.0/24", "0.0.0.0/0", "::/0")), "")
        tailscale = gw.gateway()["tailscale"]
        self.assertEqual(tailscale["exit_node"], {"advertised": True, "approved": True})
        self.assertEqual(tailscale["approved_routes"], ["192.168.0.0/24"])

    def test_the_card_fields(self):
        result = gw.gateway()
        self.assertEqual(result["kind"], "oci")
        self.assertEqual(result["variant"], "catalog")
        self.assertEqual(result["vmid"], 120)
        self.assertEqual(result["image"], "tailscale/tailscale:latest")
        self.assertEqual(result["hostname"], "tailscale")
        self.assertEqual(result["state"], "running")
        self.assertFalse(result["onboot"])
        self.assertFalse(result["updates_blocked"])
        tailscale = result["tailscale"]
        self.assertTrue(tailscale["logged_in"])
        self.assertTrue(tailscale["online"])
        self.assertFalse(tailscale["needs_approval"])
        self.assertEqual(tailscale["version"], "1.104.7")
        self.assertEqual(tailscale["dns_name"], "proxmox-gateway.tail1234.ts.net")
        self.assertEqual(tailscale["ips"], ["100.64.0.5", "fd7a:115c:a1e0::5"])

    def test_a_stopped_container_is_not_asked(self):
        self.ct_state = "stopped"
        self.install(120, config=config_text(onboot=True))
        result = gw.gateway()
        self.assertEqual(result["state"], "stopped")
        self.assertTrue(result["onboot"])
        self.assertIsNone(result["tailscale"])
        self.assertFalse(any("pct exec" in command for command in self.commands()))

    def test_a_logged_out_node(self):
        self.answers["tailscale status --json"] = (0, status_json("NeedsLogin", online=False), "")
        tailscale = gw.gateway()["tailscale"]
        self.assertFalse(tailscale["logged_in"])

    def test_the_update_comes_from_the_app_registration(self):
        app = {"id": "tailscale", "installed_via": "oci_image", "helper_slug": "image-tailscale",
               "state": {"update_available": True, "installed_version": "latest", "latest_version": "latest",
                         "checked_at": "2026-12-23T10:00:00", "error": None, "latest_digest": "sha256:x"}}
        with patch.object(lxc_apps, "load_sidecar", return_value={"apps": [app]}), \
                patch.object(lxc_apps, "check_app") as check:
            update = gw.gateway()["update"]
            check.assert_not_called()
            gw.gateway(force=True)
            check.assert_called_once_with(120, "tailscale", force=True)
        self.assertEqual(update, {"app_id": "tailscale", "available": True, "installed_version": "latest",
                                  "latest_version": "latest", "checked_at": "2026-12-23T10:00:00", "error": None})

    def test_a_removed_registration_reports_no_update(self):
        self.assertIsNone(gw.gateway()["update"])
        lxc_apps.ensure_oci_registration.assert_called_once_with(120)

    def test_the_update_is_matched_by_the_template_id_of_the_record(self):
        self.install(120, record(120, template_id=OFFICIAL))
        apps = [{"id": "tailscale", "installed_via": "oci_image", "helper_slug": "image-tailscale",
                 "state": {"update_available": False}},
                {"id": "tailscale-gateway", "installed_via": "oci_image", "helper_slug": OFFICIAL,
                 "state": {"update_available": True}}]
        with patch.object(lxc_apps, "load_sidecar", return_value={"apps": apps}):
            update = gw.gateway()["update"]
        self.assertEqual(update["app_id"], "tailscale-gateway")
        self.assertTrue(update["available"])


class Connect(Fixture):
    CONFIG = {"auth_key": KEY, "hostname": "proxmox-gateway", "advertise_routes": ["192.168.0.0/24"],
              "exit_node": True, "accept_routes": False}

    def setUp(self):
        super().setUp()
        self.install(120)
        self.logged_in = False

        def status():
            if self.logged_in:
                return 0, status_json(with_secrets=False), ""
            return 0, json.dumps({"BackendState": "NeedsLogin", "Health": []}), ""

        def up():
            self.logged_in = True
            return 0, "", ""

        self.answers["tailscale status --json"] = status
        self.answers["tailscale up"] = up

    def ups(self):
        return [command for command in self.commands() if "tailscale up" in command]

    def test_a_login_with_the_gateway_settings_and_onboot(self):
        result = gw.connect(120, dict(self.CONFIG))
        self.assertTrue(result["success"])
        self.assertFalse(result["needs_approval"])
        self.assertTrue(result["onboot"])
        [up] = self.ups()
        self.assertIn("--hostname=proxmox-gateway", up)
        self.assertIn("--advertise-routes=192.168.0.0/24", up)
        self.assertIn("--advertise-exit-node", up)
        self.assertNotIn("--accept-routes", up)
        self.assertIn("pct set 120 --onboot 1", self.commands())

    def test_onboot_already_set_is_left_alone(self):
        self.install(120, config=config_text(onboot=True))
        result = gw.connect(120, dict(self.CONFIG))
        self.assertTrue(result["onboot"])
        self.assertFalse(any(command.startswith("pct set") for command in self.commands()))

    def test_a_failed_onboot_is_reported(self):
        self.answers["pct set 120 --onboot 1"] = (1, "", "locked")
        result = gw.connect(120, dict(self.CONFIG))
        self.assertTrue(result["success"])
        self.assertFalse(result["onboot"])

    def test_the_auth_key_never_reaches_a_command_line(self):
        gw.connect(120, dict(self.CONFIG))
        for cmd, input_text in self.calls:
            self.assertFalse(any(KEY in part for part in cmd), cmd)
        self.assertIn(KEY, [input_text for _, input_text in self.calls])

    def test_a_logged_in_node_is_refused(self):
        self.logged_in = True
        with self.assertRaises(gw.GatewayError) as caught:
            gw.connect(120, dict(self.CONFIG))
        self.assertEqual(caught.exception.code, "already_logged_in")
        self.assertIn("Use the auth key option", str(caught.exception))
        self.assertEqual(self.ups(), [])
        self.assertFalse(any("pct set" in command for command in self.commands()))

    def test_a_logged_in_official_node_points_to_the_admin_console(self):
        self.install(120, record(120, template_id=OFFICIAL))
        self.logged_in = True
        with self.assertRaises(gw.GatewayError) as caught:
            gw.connect(120, dict(self.CONFIG))
        self.assertEqual(caught.exception.code, "already_logged_in")
        self.assertEqual(str(caught.exception),
                         "Tailscale is already logged in. To log it in with another account, remove "
                         "the device in the Tailscale admin console, then use Connect.")
        self.assertEqual(self.ups(), [])

    def test_a_node_waiting_for_approval_counts_as_logged_in(self):
        self.answers["tailscale status --json"] = (0, status_json("NeedsMachineAuth", online=False), "")
        with self.assertRaises(gw.GatewayError) as caught:
            gw.connect(120, dict(self.CONFIG))
        self.assertEqual(caught.exception.code, "already_logged_in")

    def test_invalid_input_is_refused_before_anything_runs(self):
        cases = {
            "key": {"auth_key": "not-a-key"},
            "key with spaces": {"auth_key": KEY + " --reset"},
            "hostname": {"hostname": "bad host;rm"},
            "route": {"advertise_routes": ["192.168.0.0/33"]},
            "route text": {"advertise_routes": ["--accept-dns=false"]},
            "route list": {"advertise_routes": "192.168.0.0/24"},
            "all traffic": {"advertise_routes": ["0.0.0.0/0"]},
            "flag": {"exit_node": "yes"},
        }
        for name, change in cases.items():
            with self.subTest(name):
                with self.assertRaises(gw.GatewayError) as caught:
                    gw.connect(120, {**self.CONFIG, **change})
                self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(self.calls, [])

    def test_an_api_access_token_is_refused_before_anything_runs(self):
        token = "tskey-" + "api-" + "test-placeholder"
        with self.assertRaises(gw.GatewayError) as caught:
            gw.connect(120, {**self.CONFIG, "auth_key": token})
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(str(caught.exception), oci_manager.TAILSCALE_API_TOKEN_REFUSAL)
        self.assertIn("API access token", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_auth_keys_and_oauth_client_secrets_are_accepted(self):
        for key in (KEY, "tskey-" + "client-" + "test-placeholder"):
            with self.subTest(key=key[:12]):
                self.assertEqual(gw.validate_config({**self.CONFIG, "auth_key": key})["auth_key"], key)

    def test_routes_are_normalised(self):
        settings = gw.validate_config({**self.CONFIG, "advertise_routes": ["192.168.0.7/24", "192.168.0.0/24"]})
        self.assertEqual(settings["advertise_routes"], ["192.168.0.0/24"])

    def test_another_container_is_refused(self):
        self.install(121, record(121, template_id="image-headscale"),
                     config_text(installation=INSTALLATION))
        for vmid in (121, 9000, "x"):
            with self.subTest(vmid=vmid):
                with self.assertRaises(gw.GatewayError) as caught:
                    gw.connect(vmid, dict(self.CONFIG))
                self.assertEqual(caught.exception.code, "not_a_gateway")
        self.assertEqual(self.ups(), [])

    def test_a_stopped_or_busy_container_is_refused(self):
        self.ct_state = "stopped"
        with self.assertRaises(gw.GatewayError) as caught:
            gw.connect(120, dict(self.CONFIG))
        self.assertEqual(caught.exception.code, "not_running")
        self.ct_state = "running"
        for status in ("updating", "recovering"):
            with self.subTest(status=status):
                self.install(120, record(120, status=status))
                with self.assertRaises(gw.GatewayError) as caught:
                    gw.connect(120, dict(self.CONFIG))
                self.assertEqual(caught.exception.code, "busy")
        self.install(120)
        with patch.object(oci_instance_info, "operation_in_progress", return_value=True):
            with self.assertRaises(gw.GatewayError) as caught:
                gw.connect(120, dict(self.CONFIG))
        self.assertEqual(caught.exception.code, "busy")
        self.assertEqual(self.ups(), [])

    def test_a_failed_login_keeps_the_container(self):
        self.answers["tailscale up"] = (1, "", "backend error: invalid key: API key does not exist")
        result = gw.connect(120, dict(self.CONFIG))
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "tailscale_login_failed")
        self.assertNotIn(KEY, json.dumps(result))
        for command in self.commands():
            self.assertNotIn("pct destroy", command)
            self.assertNotIn("pct stop", command)
            self.assertNotIn("pct set", command)

    def test_a_daemon_that_never_answers(self):
        self.answers["tailscale status --json"] = (1, "", "failed to connect to local tailscaled")
        with self.assertRaises(gw.GatewayError) as caught:
            gw.connect(120, dict(self.CONFIG))
        self.assertEqual(caught.exception.code, "tailscale_not_answering")
        self.assertEqual(self.ups(), [])

    def test_a_daemon_still_loading_its_state_is_waited_for(self):
        answers = [(0, json.dumps({"BackendState": "NoState", "Health": []}), ""),
                   (0, status_json(with_secrets=False), "")]
        self.answers["tailscale status --json"] = lambda: answers.pop(0) if len(answers) > 1 else answers[0]
        with self.assertRaises(gw.GatewayError) as caught:
            gw.connect(120, dict(self.CONFIG))
        self.assertEqual(caught.exception.code, "already_logged_in")
        self.assertEqual(self.ups(), [])

    def test_the_official_recipe_logs_in_the_same_way(self):
        self.install(120, record(120, template_id=OFFICIAL))
        result = gw.connect(120, dict(self.CONFIG))
        self.assertTrue(result["success"], result)
        [up] = self.ups()
        self.assertIn("--authkey=file:", up)
        self.assertIn("--advertise-routes=192.168.0.0/24", up)
        for cmd, _ in self.calls:
            self.assertFalse(any(KEY in part for part in cmd), cmd)

    def test_approval_is_reported(self):
        def up():
            self.answers["tailscale status --json"] = (0, status_json("NeedsMachineAuth", online=False), "")
            return 0, "", ""
        self.answers["tailscale up"] = up
        result = gw.connect(120, dict(self.CONFIG))
        self.assertTrue(result["success"])
        self.assertTrue(result["needs_approval"])


class UpdateAuthKey(Fixture):
    def setUp(self):
        super().setUp()
        self.install(120)
        self.answers["tailscale status --json"] = (0, status_json(with_secrets=False), "")

    def test_the_gateway_logs_in_again_through_the_shared_body(self):
        with patch.object(oci_manager, "_reauth_node",
                          return_value={"success": True, "needs_approval": False, "message": "ok"}) as reauth:
            result = gw.update_auth_key(120, KEY)
        self.assertTrue(result["success"])
        reauth.assert_called_once()
        self.assertEqual(reauth.call_args.args[:2], (120, KEY))

    def test_an_api_access_token_is_refused(self):
        with patch.object(oci_manager, "_reauth_node") as reauth:
            with self.assertRaises(gw.GatewayError) as caught:
                gw.update_auth_key(120, "tskey-" + "api-" + "test-placeholder")
            reauth.assert_not_called()
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(str(caught.exception), oci_manager.TAILSCALE_API_TOKEN_REFUSAL)
        self.assertEqual(self.calls, [])

    def test_the_container_restart_is_passed_to_the_shared_body(self):
        with patch.object(oci_manager, "_reauth_node", return_value={"success": True}) as reauth:
            gw.update_auth_key(120, KEY)
        self.assertIs(reauth.call_args.args[3], gw._restart_tailscaled)

    def test_another_container_or_a_bad_key_is_refused(self):
        with patch.object(oci_manager, "_reauth_node") as reauth:
            with self.assertRaises(gw.GatewayError) as caught:
                gw.update_auth_key(9000, KEY)
            self.assertEqual(caught.exception.code, "not_a_gateway")
            with self.assertRaises(gw.GatewayError) as caught:
                gw.update_auth_key(120, "nope")
            self.assertEqual(caught.exception.code, "invalid_input")
            reauth.assert_not_called()

    def test_a_node_that_never_logged_in_is_refused(self):
        # The first login sets the gateway up and needs Connect.
        self.answers["tailscale status --json"] = (0, json.dumps({"BackendState": "NeedsLogin", "Health": []}), "")
        with patch.object(oci_manager, "_reauth_node") as reauth:
            with self.assertRaises(gw.GatewayError) as caught:
                gw.update_auth_key(120, KEY)
            reauth.assert_not_called()
        self.assertEqual(caught.exception.code, "not_logged_in")
        self.assertFalse(any("tailscale up" in command for command in self.commands()))

    def test_a_daemon_that_never_answers(self):
        self.answers["tailscale status --json"] = (1, "", "failed to connect to local tailscaled")
        with patch.object(oci_manager, "_reauth_node") as reauth:
            with self.assertRaises(gw.GatewayError) as caught:
                gw.update_auth_key(120, KEY)
            reauth.assert_not_called()
        self.assertEqual(caught.exception.code, "tailscale_not_answering")

    def test_a_busy_container_is_refused(self):
        self.install(120, record(120, status="updating"))
        with patch.object(oci_manager, "_reauth_node") as reauth:
            with self.assertRaises(gw.GatewayError) as caught:
                gw.update_auth_key(120, KEY)
            reauth.assert_not_called()
        self.assertEqual(caught.exception.code, "busy")

    def test_the_key_never_reaches_a_command_line(self):
        gw.update_auth_key(120, KEY)
        for cmd, _ in self.calls:
            self.assertFalse(any(KEY in part for part in cmd), cmd)

    def test_the_official_recipe_logs_in_once(self):
        # A forced login would end containerboot and stop the container.
        self.install(120, record(120, template_id=OFFICIAL))
        with patch.object(oci_manager, "_reauth_node") as reauth:
            with self.assertRaises(gw.GatewayError) as caught:
                gw.update_auth_key(120, KEY)
            reauth.assert_not_called()
        self.assertEqual(caught.exception.code, "login_once")
        for command in self.commands():
            self.assertNotIn("tailscale up", command)
            self.assertFalse(command.startswith(("pct reboot", "pct start", "pct stop")), command)
            self.assertNotIn(KEY, command)

    def test_an_official_node_without_a_login_is_sent_to_connect(self):
        self.install(120, record(120, template_id=OFFICIAL))
        self.answers["tailscale status --json"] = (0, json.dumps({"BackendState": "NeedsLogin", "Health": []}), "")
        with self.assertRaises(gw.GatewayError) as caught:
            gw.update_auth_key(120, KEY)
        self.assertEqual(caught.exception.code, "not_logged_in")


LOGGED_OUT = "You are logged out. The last login error was: invalid key"


class Resume(Fixture):
    """The image has no service manager: tailscaled comes back up only when
    the container restarts, through its entrypoint."""

    def setUp(self):
        super().setUp()
        self.install(120)
        self.node = {"BackendState": "Running", "Self": {"PublicKey": "nodekey:old", "Online": True}}
        self.reboot_reconnects = True
        self.answers["tailscale status --json"] = lambda: (0, json.dumps(self.node), "")
        self.answers["pct reboot"] = self.reboot
        self.answers["tailscale up"] = self.up

    def reboot(self):
        if self.reboot_reconnects:
            self.node["Self"]["Online"] = True
            self.node.pop("Health", None)
        return 0, "", ""

    def up(self):
        # A refused key leaves the node logged out and offline.
        self.node["Self"]["Online"] = False
        self.node["Health"] = [LOGGED_OUT]
        return 1, "", "backend error: invalid key"

    def restarts(self):
        commands = self.commands()
        self.assertFalse(any("rc-service" in command for command in commands))
        return [command for command in commands if command.startswith("pct reboot")]

    def test_a_refused_key_keeps_the_previous_login_when_the_restart_brings_it_back(self):
        result = gw.update_auth_key(120, KEY)
        self.assertFalse(result["success"])
        self.assertTrue(result["previous_login_kept"], result)
        self.assertIn("keeps its previous login", result["message"])
        self.assertEqual(self.restarts(), [f"pct reboot 120 --timeout {gw.REBOOT_TIMEOUT}"])
        self.assertEqual(self.node["Self"], {"PublicKey": "nodekey:old", "Online": True})

    def test_a_refused_key_whose_login_does_not_come_back_is_reported(self):
        self.reboot_reconnects = False
        result = gw.update_auth_key(120, KEY)
        self.assertFalse(result["success"])
        self.assertFalse(result["previous_login_kept"])
        self.assertIn("could not be brought back", result["message"])
        self.assertNotIn("keeps its previous login", result["message"])
        self.assertEqual(len(self.restarts()), 1)

    def test_a_failed_restart_is_reported(self):
        self.answers["pct reboot"] = (1, "", "CT is locked (backup)")
        result = gw.update_auth_key(120, KEY)
        self.assertFalse(result["previous_login_kept"])
        self.assertIn("could not be brought back", result["message"])
        self.assertEqual(len(self.restarts()), 1)

    def test_an_accepted_key_left_offline_connects_after_the_restart(self):
        self.node = {"BackendState": "NeedsLogin", "Health": []}

        def accepted():
            self.node = {"BackendState": "Running", "Self": {"PublicKey": "nodekey:new", "Online": False}}
            return 0, "", ""

        self.answers["tailscale up"] = accepted
        result = gw.connect(120, dict(Connect.CONFIG))
        self.assertTrue(result["success"], result)
        self.assertEqual(len(self.restarts()), 1)

    def test_an_accepted_key_that_stays_offline_after_the_restart(self):
        self.node = {"BackendState": "NeedsLogin", "Health": []}
        self.reboot_reconnects = False

        def accepted():
            self.node = {"BackendState": "Running", "Self": {"PublicKey": "nodekey:new", "Online": False}}
            return 0, "", ""

        self.answers["tailscale up"] = accepted
        result = gw.connect(120, dict(Connect.CONFIG))
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "tailscale_not_connected")
        self.assertEqual(len(self.restarts()), 1)

    def test_a_container_containerboot_left_stopped_is_started(self):
        self.ct_state = "stopped"
        gw._restart_tailscaled(120)
        commands = self.commands()
        self.assertIn("pct start 120", commands)
        self.assertEqual(self.restarts(), [])

    def test_the_lxc_gateway_still_restarts_its_service(self):
        self.node["Self"]["Online"] = False
        oci_manager._tailscale_resume(120)
        commands = self.commands()
        self.assertIn("pct exec 120 -- rc-service tailscale restart", commands)
        self.assertFalse(any(command.startswith("pct reboot") for command in commands))


STORED = {"hostname": "proxmox-gateway", "advertise_routes": ["192.168.0.0/24"], "exit_node": True,
          "accept_routes": False}
UP_FLAGS = ["--hostname=proxmox-gateway", "--advertise-routes=192.168.0.0/24", "--advertise-exit-node=true",
            "--accept-routes=false"]


class Node(Fixture):
    """A tailscale that takes the flags of "tailscale set" and "tailscale up"
    into its prefs."""

    def setUp(self):
        super().setUp()
        self.install(120)
        self.backend = "Running"
        self.up_backend = "Running"
        self.prefs = {"Hostname": "proxmox-gateway", "AdvertiseRoutes": ["192.168.0.0/24", "0.0.0.0/0", "::/0"],
                      "RouteAll": False, "WantRunning": True, "LoggedOut": False}
        self.answers["tailscale status --json"] = lambda: (0, self.status(), "")
        self.answers["tailscale debug prefs"] = lambda: (0, json.dumps(self.prefs), "")
        self.answers["tailscale set"] = self.set_prefs
        self.answers["tailscale up"] = self.up

    def status(self):
        if self.backend == "Running":
            return status_json(with_secrets=False)
        return json.dumps({"BackendState": self.backend, "Health": []})

    def take(self):
        cmd = self.calls[-1][0]
        flags = dict(arg[2:].split("=", 1) for arg in cmd if arg.startswith("--") and "=" in arg)
        routes = [route for route in flags.get("advertise-routes", "").split(",") if route]
        if flags.get("advertise-exit-node") == "true":
            routes += ["0.0.0.0/0", "::/0"]
        self.prefs.update({"Hostname": flags.get("hostname", ""), "AdvertiseRoutes": routes,
                           "RouteAll": flags.get("accept-routes") == "true"})

    def set_prefs(self):
        self.take()
        return 0, "", ""

    def up(self):
        self.take()
        self.backend = self.up_backend
        if self.up_backend == "NeedsLogin":
            return 1, "", f"To authenticate, visit:\n\n\t{SECRET_VALUES[0]}\n\ntimeout waiting for login"
        self.prefs["WantRunning"] = True
        return 0, "", ""

    def stop(self):
        """What "tailscale down", or a logout containerboot cut short, leaves."""
        self.backend = "Stopped"
        self.prefs["WantRunning"] = False

    def clear(self):
        """What "up --reset" without the gateway flags leaves."""
        self.prefs.update({"Hostname": "", "AdvertiseRoutes": [], "RouteAll": False})

    def store(self, vmid=120, installation=INSTALLATION, **settings):
        folder = Path(gw.SETTINGS_DIR)
        folder.mkdir(exist_ok=True)
        (folder / f"{vmid}.json").write_text(json.dumps({"installation_id": installation, **STORED, **settings}))

    def settings_file(self, vmid=120):
        return Path(gw.SETTINGS_DIR) / f"{vmid}.json"

    def tailscale_commands(self, verb):
        return [cmd for cmd, _ in self.calls if cmd[4:6] == ["tailscale", verb]]

    def assert_no_secret_on_a_command_line(self):
        for cmd, input_text in self.calls:
            self.assertIsNone(input_text, cmd)
            self.assertFalse(any("tskey" in part for part in cmd), cmd)


class StoredSettings(Node):
    def setUp(self):
        super().setUp()
        self.backend = "NeedsLogin"

    def test_a_login_stores_its_settings_but_never_the_key(self):
        self.assertTrue(gw.connect(120, dict(Connect.CONFIG))["success"])
        path = self.settings_file()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text()), {"installation_id": INSTALLATION, **STORED})
        self.assertNotIn(KEY, path.read_text())
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["120.json"])

    def test_a_failed_or_refused_login_stores_nothing(self):
        self.answers["tailscale up"] = (1, "", "backend error: invalid key")
        self.assertFalse(gw.connect(120, dict(Connect.CONFIG))["success"])
        self.assertFalse(self.settings_file().exists())
        self.backend = "Running"
        with self.assertRaises(gw.GatewayError):
            gw.connect(120, dict(Connect.CONFIG))
        self.assertFalse(self.settings_file().exists())

    def test_a_record_without_an_installation_stores_nothing(self):
        data = record(120)
        self.assertFalse(gw.save_settings(120, {**data, "installation_id": ""}, STORED))
        self.assertFalse(self.settings_file().exists())

    def test_a_new_login_replaces_the_stored_settings(self):
        self.store(hostname="old-name", advertise_routes=["10.0.0.0/8"])
        gw.connect(120, dict(Connect.CONFIG))
        self.assertEqual(gw.stored_settings(120, record(120)), STORED)

    def test_settings_of_another_installation_are_never_used_and_are_removed(self):
        # The VMID now holds another installation of the gateway.
        self.store(installation=OTHER, hostname="other-ct")
        self.backend = "Running"
        self.clear()
        self.assertIsNone(gw.gateway()["settings_drift"])
        self.assertFalse(self.settings_file().exists())

    def test_settings_of_a_gateway_that_is_gone_are_removed(self):
        self.store(130)
        self.store(140)
        self.store(150, installation=OTHER)
        self.install(140, record(140, installation=OTHER, template_id="image-headscale"),
                     config_text(installation=OTHER))
        self.install(150, record(150, installation=OTHER), config_text(installation=OTHER))
        self.store(120)
        gw.gateways()
        self.assertFalse(self.settings_file(130).exists())
        self.assertFalse(self.settings_file(140).exists())
        self.assertTrue(self.settings_file(150).exists())
        self.assertTrue(self.settings_file(120).exists())

    def test_an_unreadable_record_keeps_the_settings(self):
        self.store(120)
        (self.instances / "120" / "oci-compose.json").write_text("{")
        gw.gateways()
        self.assertTrue(self.settings_file(120).exists())

    def test_the_reading_carries_the_saved_settings_without_secrets(self):
        self.assertTrue(gw.connect(120, dict(Connect.CONFIG))["success"])
        for state in ("running", "stopped"):
            with self.subTest(state=state):
                self.ct_state = state
                saved = gw.gateway()["saved_settings"]
                self.assertEqual(saved, STORED)
                self.assertEqual(sorted(saved), sorted(gw.SETTINGS_FIELDS))
                text = json.dumps(gw.gateways())
                self.assertNotIn(KEY, text)
                self.assertNotIn(INSTALLATION, text)

    def test_the_reading_without_saved_settings(self):
        self.backend = "Running"
        self.assertIsNone(gw.gateway()["saved_settings"])

    def test_saved_settings_of_another_installation_are_not_offered(self):
        self.store(installation=OTHER, hostname="other-ct")
        self.backend = "Running"
        self.assertIsNone(gw.gateway()["saved_settings"])
        self.assertFalse(self.settings_file().exists())

    def test_a_damaged_settings_file_is_ignored(self):
        for text in ("{", json.dumps({"installation_id": INSTALLATION, **STORED, "hostname": "bad host"}),
                     json.dumps({"installation_id": INSTALLATION, **STORED, "advertise_routes": ["0.0.0.0/0"]}),
                     json.dumps({"installation_id": INSTALLATION, **STORED, "exit_node": "yes"})):
            with self.subTest(text=text[:40]):
                Path(gw.SETTINGS_DIR).mkdir(exist_ok=True)
                self.settings_file().write_text(text)
                self.assertIsNone(gw.stored_settings(120, record(120)))


class Drift(Node):
    def test_a_node_with_its_settings(self):
        self.store()
        result = gw.gateway()
        self.assertIs(result["stopped"], False)
        self.assertIsNone(result["settings_drift"])

    def test_settings_cleared_by_a_reset_are_named(self):
        self.store(accept_routes=True)
        self.prefs["RouteAll"] = True
        self.clear()
        self.assertEqual(gw.gateway()["settings_drift"],
                         {"fields": ["hostname", "routes", "exit_node", "accept_routes"]})

    def test_only_the_settings_that_differ_are_named(self):
        self.store(accept_routes=True)
        self.prefs["AdvertiseRoutes"] = ["192.168.0.5/24", "::/0", "0.0.0.0/0"]
        self.assertEqual(gw.gateway()["settings_drift"], {"fields": ["accept_routes"]})

    def test_nothing_stored_means_no_drift(self):
        self.clear()
        self.assertIsNone(gw.gateway()["settings_drift"])

    def test_a_stopped_node(self):
        self.store()
        self.stop()
        self.clear()
        result = gw.gateway()
        self.assertIs(result["stopped"], True)
        self.assertIsNone(result["settings_drift"])
        self.assertTrue(result["tailscale"]["logged_in"])

    def test_a_node_without_a_login_is_neither_stopped_nor_drifted(self):
        self.store()
        self.clear()
        for backend in ("NeedsLogin", "NoState"):
            with self.subTest(backend=backend):
                self.backend = backend
                result = gw.gateway()
                self.assertIs(result["stopped"], False)
                self.assertIsNone(result["settings_drift"])

    def test_a_stopped_node_whose_logout_finished_is_not_stopped(self):
        self.stop()
        self.status = lambda: json.dumps({"BackendState": "Stopped", "Health": [LOGGED_OUT]})
        self.assertIs(gw.gateway()["stopped"], False)

    def test_a_stopped_container(self):
        self.store()
        self.ct_state = "stopped"
        result = gw.gateway()
        self.assertIs(result["stopped"], False)
        self.assertIsNone(result["settings_drift"])

    def test_no_secret_in_the_reading(self):
        self.store()
        self.clear()
        text = json.dumps(gw.gateways())
        self.assertNotIn(KEY, text)
        self.assertNotIn(INSTALLATION, text)


class ApplySettings(Node):
    def test_a_running_node_gets_its_settings_with_set(self):
        self.store()
        self.clear()
        result = gw.apply_settings(120)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.tailscale_commands("set"),
                         [["pct", "exec", "120", "--", "tailscale", "set", *UP_FLAGS]])
        self.assertEqual(self.tailscale_commands("up"), [])
        self.assertIsNone(result["state"]["settings_drift"])
        self.assertEqual(result["state"]["vmid"], 120)
        self.assertFalse(any(cmd[:2] in (["pct", "reboot"], ["pct", "start"], ["pct", "stop"])
                             for cmd, _ in self.calls))
        self.assert_no_secret_on_a_command_line()

    def test_settings_without_routes_are_cleared_too(self):
        self.store(hostname="", advertise_routes=[], exit_node=False, accept_routes=True)
        gw.apply_settings(120)
        self.assertEqual(self.tailscale_commands("set")[0][6:],
                         ["--hostname=", "--advertise-routes=", "--advertise-exit-node=false",
                          "--accept-routes=true"])

    def test_a_stopped_node_is_brought_up_without_an_auth_key(self):
        self.store()
        self.stop()
        self.clear()
        result = gw.apply_settings(120)
        self.assertTrue(result["success"], result)
        [up] = self.tailscale_commands("up")
        self.assertEqual(up, ["pct", "exec", "120", "--", "tailscale", "up", "--reset",
                              f"--timeout={gw.UP_TIMEOUT}s", *UP_FLAGS])
        self.assertFalse(any("authkey" in part or "auth-key" in part for part in up))
        self.assertEqual(self.tailscale_commands("set"), [])
        self.assertIs(result["state"]["stopped"], False)
        self.assert_no_secret_on_a_command_line()

    def test_a_stopped_node_without_stored_settings_keeps_its_own(self):
        self.stop()
        self.prefs.update({"Hostname": "kept-name", "AdvertiseRoutes": ["10.1.0.0/16"], "RouteAll": True})
        self.assertTrue(gw.apply_settings(120)["success"])
        [up] = self.tailscale_commands("up")
        self.assertEqual(up[8:], ["--hostname=kept-name", "--advertise-routes=10.1.0.0/16",
                                  "--advertise-exit-node=false", "--accept-routes=true"])

    def test_a_node_that_needs_a_login_after_coming_up_is_sent_to_connect(self):
        self.store()
        self.stop()
        self.up_backend = "NeedsLogin"
        result = gw.apply_settings(120)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "not_logged_in")
        self.assertNotIn(SECRET_VALUES[0], json.dumps(result))

    def test_a_node_that_needs_a_login_is_refused(self):
        self.store()
        self.backend = "NeedsLogin"
        with self.assertRaises(gw.GatewayError) as caught:
            gw.apply_settings(120)
        self.assertEqual(caught.exception.code, "not_logged_in")
        self.assertEqual(self.tailscale_commands("set") + self.tailscale_commands("up"), [])

    def test_refusals_before_anything_runs(self):
        self.store()
        with self.assertRaises(gw.GatewayError) as caught:
            gw.apply_settings(9000)
        self.assertEqual(caught.exception.code, "not_a_gateway")
        self.ct_state = "stopped"
        with self.assertRaises(gw.GatewayError) as caught:
            gw.apply_settings(120)
        self.assertEqual(caught.exception.code, "not_running")
        self.ct_state = "running"
        self.install(120, record(120, status="updating"))
        with self.assertRaises(gw.GatewayError) as caught:
            gw.apply_settings(120)
        self.assertEqual(caught.exception.code, "busy")
        self.install(120)
        self.answers["tailscale debug prefs"] = (1, "", "")
        self.settings_file().unlink()
        with self.assertRaises(gw.GatewayError) as caught:
            gw.apply_settings(120)
        self.assertEqual(caught.exception.code, "no_settings")
        self.assertEqual(self.tailscale_commands("set") + self.tailscale_commands("up"), [])

    def test_one_operation_at_a_time(self):
        self.store()
        gw._OPERATION_LOCK.acquire()
        try:
            with self.assertRaises(gw.GatewayError) as caught:
                gw.apply_settings(120)
        finally:
            gw._OPERATION_LOCK.release()
        self.assertEqual(caught.exception.code, "busy")

    def test_a_failed_set_is_reported_without_links(self):
        self.store()
        self.clear()
        self.answers["tailscale set"] = (1, "", f"see {SECRET_VALUES[0]}")
        result = gw.apply_settings(120)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "apply_failed")
        self.assertNotIn(SECRET_VALUES[0], json.dumps(result))
        self.answers["tailscale set"] = (1, "", "invalid value for --advertise-routes")
        self.assertIn("invalid value", gw.apply_settings(120)["message"])

    def test_settings_the_node_did_not_take_are_reported(self):
        self.store()
        self.clear()
        self.answers["tailscale set"] = (0, "", "")
        result = gw.apply_settings(120)
        self.assertEqual(result["code"], "apply_failed")
        self.assertIn("hostname", result["message"])

    def test_the_official_recipe_gets_its_settings_the_same_way(self):
        self.install(120, record(120, template_id=OFFICIAL))
        self.store()
        self.clear()
        self.assertTrue(gw.apply_settings(120)["success"])
        self.assertEqual(self.tailscale_commands("set"),
                         [["pct", "exec", "120", "--", "tailscale", "set", *UP_FLAGS]])


class Coexistence(Fixture):
    """The LXC gateway and the OCI app never take each other's container."""

    def test_the_lxc_gateway_never_adopts_an_oci_container(self):
        # A legacy entry without identity, whose VMID now holds the OCI app
        # with the same hostname and even the tun lines.
        tun = ("lxc.cgroup2.devices.allow: c 10:200 rwm\n"
               "lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file\n")
        entry = {"app_id": "secure-gateway", "vmid": 120, "instance_name": "tailscale"}
        app = {"container": {"lxc_config": tun.strip().splitlines()}}
        with patch.object(oci_manager, "get_app_definition", return_value=app):
            verdict = oci_manager.identity_verdict(entry, config_text() + tun)
        self.assertEqual(verdict, oci_manager.IDENTITY_OTHER)

    def test_the_lxc_gateway_keeps_its_own_verdict(self):
        identity = "0b5d4a52-6a58-4bd6-9d0e-1f9b8a0f7c11"
        entry = {"app_id": "secure-gateway", "vmid": 9000, "instance_name": "gateway", "identity": identity}
        text = f"#<!-- proxmenux-managed-app={identity} -->\nhostname: gateway\n"
        self.assertEqual(oci_manager.identity_verdict(entry, text), oci_manager.IDENTITY_OK)

    def test_an_oci_container_at_the_lxc_entry_is_stale_for_the_lxc_side(self):
        self.install(120)
        oci_manager._save_installed({"version": "1.0.0", "instances": {"secure-gateway": {
            "app_id": "secure-gateway", "vmid": 120, "instance_name": "tailscale"}}})
        with patch.object(oci_manager, "get_app_definition", return_value={"container": {}}):
            status = oci_manager.get_app_status("secure-gateway")
            [listed] = oci_manager.list_installed_apps()
        self.assertTrue(status.get("stale"))
        self.assertTrue(listed["status"].get("stale"))
        self.assertFalse(any(command.startswith("pct set") for command in self.commands()))

    def test_the_lxc_gateway_is_never_the_oci_app(self):
        # The LXC gateway has no engine record nor engine mark, even if a
        # stale record is left under its VMID.
        (self.conf_dir / "9000.conf").write_text(
            "#<!-- proxmenux-managed-app=0b5d4a52-6a58-4bd6-9d0e-1f9b8a0f7c11 -->\nhostname: gateway\n")
        folder = self.instances / "9000"
        folder.mkdir()
        (folder / "oci-compose.json").write_text(json.dumps(record(9000)))
        self.assertIsNone(gw.find_vmid())
        with self.assertRaises(gw.GatewayError):
            gw.connect(9000, {"auth_key": KEY})


class Routes(Fixture):
    def setUp(self):
        super().setUp()
        try:
            from flask import Flask
            import flask_oci_routes
        except ImportError as e:  # pragma: no cover - the CI venv has Flask
            self.skipTest(f"Flask is not available: {e}")
        self.routes = flask_oci_routes
        self.app = Flask(__name__)
        self.install(120)
        # The caller administers the Monitor unless a test says otherwise.
        patcher = patch.object(flask_oci_routes, "permission_error", return_value=None)
        self.permission_error = patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, view, *args, json_body=None, query=""):
        with self.app.test_request_context(f"/x{query}", method="POST" if json_body is not None else "GET",
                                           json=json_body):
            response = view.__wrapped__(*args)
        body, code = (response if isinstance(response, tuple) else (response, 200))
        return code, body.get_json()

    def test_already_logged_in_is_a_conflict(self):
        self.answers["tailscale status --json"] = (0, status_json(with_secrets=False), "")
        code, body = self.call(self.routes.oci_gateway_connect, 120, json_body={"auth_key": KEY})
        self.assertEqual(code, 409)
        self.assertEqual(body["code"], "already_logged_in")

    def test_a_first_login_through_the_auth_key_route_is_a_conflict(self):
        self.answers["tailscale status --json"] = (0, json.dumps({"BackendState": "NeedsLogin", "Health": []}), "")
        code, body = self.call(self.routes.oci_gateway_update_auth_key, 120, json_body={"auth_key": KEY})
        self.assertEqual(code, 409)
        self.assertEqual(body["code"], "not_logged_in")

    def test_a_busy_container_is_a_conflict(self):
        self.install(120, record(120, status="recovering"))
        code, body = self.call(self.routes.oci_gateway_connect, 120, json_body={"auth_key": KEY})
        self.assertEqual(code, 409)
        self.assertEqual(body["code"], "busy")

    def test_invalid_input_is_a_bad_request(self):
        code, body = self.call(self.routes.oci_gateway_connect, 120,
                               json_body={"auth_key": KEY, "advertise_routes": ["nope"]})
        self.assertEqual(code, 400)
        self.assertEqual(body["code"], "invalid_input")
        code, body = self.call(self.routes.oci_gateway_update_auth_key, 120, json_body={})
        self.assertEqual(code, 400)
        self.assertEqual(body["code"], "invalid_input")

    def test_the_lxc_gateway_refuses_an_api_token_before_running_anything(self):
        token = "tskey-api-" + "x" * 20
        with patch.object(oci_manager, "deploy_app") as deploy, \
                patch.object(oci_manager, "update_auth_key") as update:
            code, body = self.call(self.routes.deploy_app,
                                   json_body={"app_id": "secure-gateway", "config": {"auth_key": token}})
            self.assertEqual(code, 400)
            self.assertEqual(body["message"], oci_manager.TAILSCALE_API_TOKEN_REFUSAL)
            code, body = self.call(self.routes.update_auth_key, "secure-gateway", json_body={"auth_key": token})
            self.assertEqual(code, 400)
            self.assertEqual(body["message"], oci_manager.TAILSCALE_API_TOKEN_REFUSAL)
        deploy.assert_not_called()
        update.assert_not_called()

    def test_the_reading(self):
        self.answers["tailscale status --json"] = (0, status_json(), "")
        with patch.object(oci_manager, "detect_runtime", return_value={"available": True}):
            code, body = self.call(self.routes.oci_gateway, query="?force=1")
        self.assertEqual(code, 200)
        self.assertTrue(body["available"])
        self.assertEqual(body["gateway"]["vmid"], 120)
        self.assertEqual([item["vmid"] for item in body["gateways"]], [120])
        self.assertNotIn(SECRET_VALUES[0], json.dumps(body))
        self.assertIn("saved_settings", body["gateway"])
        self.assertIsNone(body["gateway"]["saved_settings"])

    def test_the_reading_lists_every_gateway_and_keeps_the_preferred_one(self):
        self.install(130, record(130, installation=OTHER, template_id=OFFICIAL), config_text(installation=OTHER))
        with patch.object(oci_manager, "detect_runtime", return_value={"available": True}):
            code, body = self.call(self.routes.oci_gateway)
        self.assertEqual(code, 200)
        self.assertEqual([(item["vmid"], item["variant"]) for item in body["gateways"]],
                         [(130, "official"), (120, "catalog")])
        self.assertEqual(body["gateway"], body["gateways"][0])

    def test_the_reading_without_a_gateway(self):
        self.install(120, record(120, status="failed"))
        with patch.object(oci_manager, "detect_runtime", return_value={"available": False}):
            code, body = self.call(self.routes.oci_gateway)
        self.assertEqual(code, 200)
        self.assertIsNone(body["gateway"])
        self.assertEqual(body["gateways"], [])

    def test_logging_the_official_recipe_in_again_is_a_conflict(self):
        self.install(120, record(120, template_id=OFFICIAL))
        self.answers["tailscale status --json"] = (0, status_json(with_secrets=False), "")
        code, body = self.call(self.routes.oci_gateway_update_auth_key, 120, json_body={"auth_key": KEY})
        self.assertEqual(code, 409)
        self.assertEqual(body["code"], "login_once")

    def test_deploying_the_lxc_gateway_needs_administering(self):
        refusal = ({"error": "Insufficient scope", "permission": "admin"}, 403)
        self.permission_error.return_value = refusal
        with patch.object(oci_manager, "deploy_app") as deploy:
            with self.app.test_request_context("/x", method="POST",
                                               json={"app_id": "secure-gateway", "config": {"auth_key": KEY}}):
                response = self.routes.deploy_app.__wrapped__()
        self.assertIs(response, refusal)
        self.permission_error.assert_called_once_with("admin")
        deploy.assert_not_called()

    def test_deploying_another_app_keeps_the_need_of_its_route(self):
        with patch.object(oci_manager, "deploy_app", return_value={"success": True}) as deploy:
            code, _ = self.call(self.routes.deploy_app, json_body={"app_id": "other-app", "config": {}})
        self.assertEqual(code, 200)
        self.permission_error.assert_not_called()
        deploy.assert_called_once()


    def test_applying_the_settings(self):
        Path(gw.SETTINGS_DIR).mkdir()
        Path(gw.SETTINGS_DIR, "120.json").write_text(json.dumps({"installation_id": INSTALLATION, **STORED}))
        prefs = json.dumps({"Hostname": "proxmox-gateway", "AdvertiseRoutes": ["192.168.0.0/24", "0.0.0.0/0", "::/0"],
                            "RouteAll": False, "WantRunning": True})
        self.answers["tailscale status --json"] = (0, status_json(with_secrets=False), "")
        self.answers["tailscale debug prefs"] = (0, prefs, "")
        code, body = self.call(self.routes.oci_gateway_apply_settings, 120, json_body={})
        self.assertEqual(code, 200, body)
        self.assertTrue(body["success"])
        self.assertEqual(body["state"]["vmid"], 120)
        self.assertIn("settings_drift", body["state"])

    def test_applying_the_settings_refusals(self):
        self.answers["tailscale status --json"] = (0, json.dumps({"BackendState": "NeedsLogin", "Health": []}), "")
        code, body = self.call(self.routes.oci_gateway_apply_settings, 120, json_body={})
        self.assertEqual((code, body["code"]), (409, "not_logged_in"))
        code, body = self.call(self.routes.oci_gateway_apply_settings, 9000, json_body={})
        self.assertEqual((code, body["code"]), (400, "not_a_gateway"))
        self.answers["tailscale status --json"] = (0, status_json(with_secrets=False), "")
        self.answers["tailscale debug prefs"] = (1, "", "")
        code, body = self.call(self.routes.oci_gateway_apply_settings, 120, json_body={})
        self.assertEqual((code, body["code"]), (400, "no_settings"))
        self.ct_state = "stopped"
        code, body = self.call(self.routes.oci_gateway_apply_settings, 120, json_body={})
        self.assertEqual((code, body["code"]), (400, "not_running"))
        self.ct_state = "running"
        self.install(120, record(120, status="recovering"))
        code, body = self.call(self.routes.oci_gateway_apply_settings, 120, json_body={})
        self.assertEqual((code, body["code"]), (409, "busy"))

    def test_a_node_that_needs_a_login_after_coming_up_is_a_conflict(self):
        with patch.object(gw, "apply_settings", return_value={"success": False, "code": "not_logged_in",
                                                               "message": gw.NOT_LOGGED_IN}):
            code, body = self.call(self.routes.oci_gateway_apply_settings, 120, json_body={})
        self.assertEqual((code, body["code"]), (409, "not_logged_in"))
        with patch.object(gw, "apply_settings", return_value={"success": False, "code": "apply_failed",
                                                               "message": "x"}):
            code, body = self.call(self.routes.oci_gateway_apply_settings, 120, json_body={})
        self.assertEqual((code, body["code"]), (400, "apply_failed"))

if __name__ == "__main__":
    unittest.main()
