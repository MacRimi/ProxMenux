"""What a script run from the Monitor receives, what it needs, and what a
read-only account sees of a guest.

The functions are read from the modules as written and run in a small scope,
so these tests need neither a Proxmox host nor the whole Monitor."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import types
from unittest import mock
import unittest

from flask import Flask, jsonify

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import permissions  # noqa: E402
from test_access_modes import functions  # noqa: E402

TERMINAL = SCRIPTS / "flask_terminal_routes.py"
SERVER = SCRIPTS / "flask_server.py"


def terminal(**scope):
    return functions(TERMINAL, "_SCRIPT_PARAMS", "_SCRIPT_NEEDS", "_SCRIPT_COMMON_PARAMS", "_SCRIPT_PARAM_NAME_RE",
                     "_SCRIPT_PARAM_MAX_LEN", "_OCI_ACTION_NEEDS", "_UNSAFE_ENV_NAMES", "_script_params",
                     "_script_need", "_script_env", "_ws_granted",
                     re=re, os=os, permissions=permissions, **scope)


class ScriptParameters(unittest.TestCase):
    def setUp(self):
        self.t = terminal()

    def test_queue_only_allows_ordinary_oci_recipes(self):
        def need(value):
            return self.t["_script_need"]("catalog/run_item.sh", {"KIND": "oci-queue", "ITEM": value})
        self.assertEqual(need("custom:two,unattended:one"), "execute")
        for value in ("", "custom:a,unattended:TAILSCALE-Gateway", "custom:bad path",
                      "custom:a,", "custom:-bad", "cs:one", ",".join(["custom:x"] * 51)):
            with self.assertRaises(ValueError):
                need(value)

    def test_queue_replacement_between_review_and_socket_open(self):
        import catalog_collections as collections

        # Stop just before opening a log or a terminal, without touching host scripts.
        files = mock.Mock()
        files.mkstemp.side_effect = StopIteration
        route = functions(TERMINAL, "script_websocket", json=json, tempfile=files, **self.t)
        route["_ws_granted"] = lambda account: ({"execute"}, "local:alice")
        paths = mock.Mock(wraps=os.path)
        paths.realpath.side_effect = lambda path: path
        paths.exists.return_value = True
        route["os"] = types.SimpleNamespace(path=paths)
        ws = mock.Mock()
        message = {"script_path": "/usr/local/share/proxmenux/scripts/catalog/run_item.sh",
                   "params": {"KIND": "oci-queue", "ITEM": "custom:first,unattended:next"}}

        def accepted():
            ws.receive.return_value = json.dumps(message)
            with self.assertRaises(StopIteration):
                route["script_websocket"](ws, "test")

        with tempfile.TemporaryDirectory() as root, mock.patch.object(collections, "DB_PATH", root + "/db"):
            with collections._connection() as db:
                add = "INSERT INTO catalog_install_later(owner, item_key, mode) VALUES ('local:alice', ?, ?)"
                db.executemany(add, [("oci:first", "custom"), ("oci:next", "unattended")])
            accepted()  # A browser from before queue_ids.
            message["queue_ids"] = [1, 2]
            accepted()
            collections.update_install_queue("local:alice", {"remove": 2})
            with collections._connection() as db:
                db.execute(add, ("oci:next", "unattended"))
            files.reset_mock()
            files.mkstemp.side_effect = AssertionError("A stale queue reached terminal setup")
            for stale in ([1, 2], [3, 1], [1], [1, 3, 4], [True, 3], [1, 3.0], None, "1,3"):
                message["queue_ids"] = stale
                ws.receive.return_value = json.dumps(message)
                ws.send.reset_mock()
                route["script_websocket"](ws, "test")
                ws.send.assert_called_once()
                self.assertEqual(json.loads(ws.send.call_args.args[0])["code"], "queue_changed")
                files.mkstemp.assert_not_called()
            files.mkstemp.side_effect = StopIteration
            message["queue_ids"] = [1, 3]
            accepted()

    def test_each_script_takes_only_its_own_parameters(self):
        clean = self.t["_script_params"]("oci/manage_instance.sh",
                                         {"VMID": 105, "ACTION": "update", "KEEP_BACKUP": "", "EXECUTION_MODE": "web"})
        self.assertEqual(clean, {"VMID": "105", "ACTION": "update", "KEEP_BACKUP": "", "EXECUTION_MODE": "web"})
        self.assertEqual(self.t["_script_params"]("gpu_tpu/nvidia_installer.sh", {"EXECUTION_MODE": "web"}),
                         {"EXECUTION_MODE": "web"})
        self.assertEqual(self.t["_script_params"]("catalog/run_item.sh", None), {})
        sriov = {"SRIOV_ACTION": "assign", "SRIOV_VFS": "2", "SRIOV_VF": "0000:00:02.1", "SRIOV_VMID": 105}
        self.assertEqual(self.t["_script_params"]("gpu_tpu/intel_igpu_sriov.sh", sriov),
                         {**sriov, "SRIOV_VMID": "105"})
        with self.assertRaises(ValueError):
            self.t["_script_params"]("gpu_tpu/intel_igpu_sriov.sh", {"PMX_SRIOV_STATE_FILE": "/tmp/x"})

    def test_names_that_change_how_bash_starts_are_refused(self):
        for name in ("BASH_FUNC_source%%", "BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "PS4", "LD_PRELOAD",
                     "PYTHONPATH", "PATH", "WEB_LOG", "vmid", "STAGING"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.t["_script_params"]("oci/manage_instance.sh", {name: "() { id; }"})

    def test_only_the_scripts_of_the_monitor_pages_are_run(self):
        for script in ("oci/oci_manager_apps.sh", "menus/main_menu.sh", "menus/config_menu.sh",
                       "menus/search_menu.py", "storage/format-disk.sh", "help_info_menu.sh"):
            with self.subTest(script=script), self.assertRaises(ValueError):
                self.t["_script_params"](script, {})
        self.assertEqual(self.t["_script_params"]("utilities/proxmox_update.sh", {"EXECUTION_MODE": "web"}),
                         {"EXECUTION_MODE": "web"})

    def test_values_must_be_plain(self):
        for value in ({"a": 1}, ["x"], None, True, "a\x00b", "x" * 70000):
            with self.subTest(value=repr(value)[:20]), self.assertRaises(ValueError):
                self.t["_script_params"]("oci/manage_instance.sh", {"VMID": value})
        with self.assertRaises(ValueError):
            self.t["_script_params"]("oci/manage_instance.sh", ["VMID"])

    def test_only_the_queue_watcher_sets_checkpoint_variables(self):
        names = ("PROXMENUX_QUEUE_FD", "PROXMENUX_QUEUE_EXIT_CODES", "PROXMENUX_QUEUE_PROMPTS")
        with mock.patch.dict(os.environ, dict.fromkeys(names, "1")):
            env = self.t["_script_env"]({"KIND": "oci-queue"}, "/tmp/web.log")
            for name in names:
                self.assertNotIn(name, env)
                with self.assertRaises(ValueError):
                    self.t["_script_params"]("catalog/run_item.sh", {name: "1"})

    def test_the_environment_keeps_web_mode_and_drops_what_bash_would_run(self):
        with mock.patch.dict(os.environ, {"BASH_ENV": "/tmp/x", "BASH_FUNC_ls%%": "() { id; }",
                                                   "LANG": "C.UTF-8"}):
            env = self.t["_script_env"]({"VMID": "105", "EXECUTION_MODE": "cli"}, "/tmp/web.log")
        self.assertNotIn("BASH_ENV", env)
        self.assertNotIn("BASH_FUNC_ls%%", env)
        self.assertEqual((env["LANG"], env["VMID"], env["EXECUTION_MODE"], env["WEB_LOG"]),
                         ("C.UTF-8", "105", "web", "/tmp/web.log"))


    def test_a_menu_the_script_opens_knows_the_permissions_of_the_account(self):
        # Modify of an OCI application offers the firewall of its second
        # network device only to an account that administers.
        with mock.patch.dict(os.environ, {"PROXMENUX_MONITOR_PERMISSIONS": "admin execute"}):
            env = self.t["_script_env"]({"VMID": "105"}, "/tmp/web.log",
                                        permissions.permissions_of("operator_no_terminal"))
            self.assertEqual(env["PROXMENUX_MONITOR_PERMISSIONS"].split(),
                             sorted(permissions.permissions_of("operator_no_terminal")))
            self.assertNotIn("admin", env["PROXMENUX_MONITOR_PERMISSIONS"].split())
            # Never the Monitor's own value, nor one the client sends.
            self.assertNotIn("PROXMENUX_MONITOR_PERMISSIONS", self.t["_script_env"]({}, "/tmp/web.log"))
        with self.assertRaises(ValueError):
            self.t["_script_params"]("oci/manage_instance.sh", {"PROXMENUX_MONITOR_PERMISSIONS": "admin"})
        self.assertIn("env = _script_env(params, web_log_path, granted)", TERMINAL.read_text())


class ScriptNeeds(unittest.TestCase):
    def setUp(self):
        self.need = terminal()["_script_need"]

    def test_an_oci_action_needs_what_the_same_action_needs_elsewhere(self):
        for action, need in (("remove", "admin"), ("update", "update"), ("recreate", "update"),
                             ("upgrade-database", "update"),
                             ("recover", "update"), ("modify", "guests"), ("other", "admin"), ("", "admin")):
            with self.subTest(action=action):
                self.assertEqual(self.need("oci/manage_instance.sh", {"ACTION": action}), need)
        self.assertEqual(self.need("oci/manage_instance.sh", {}), "admin")
        self.assertEqual(self.need("gpu_tpu/nvidia_installer.sh", {}), "execute")

    def test_a_plugin_app_needs_what_the_plugin_routes_need(self):
        for action in ("install", "update", "uninstall"):
            with self.subTest(action=action):
                self.assertEqual(self.need("catalog/run_item.sh", {"KIND": "plugin", "ITEM": "x", "ACTION": action}),
                                 permissions.required("/api/plugins", "POST"))
        self.assertEqual(self.need("catalog/run_item.sh", {"KIND": "plugin"}), "admin")
        for kind in ("oci", "cs"):
            with self.subTest(kind=kind):
                self.assertEqual(self.need("catalog/run_item.sh", {"KIND": kind, "ITEM": "x"}), "execute")

    def test_a_proxmenux_option_needs_administering(self):
        # Its menu reaches every option of ProxMenux, removing guests and
        # resetting the Monitor's password among them.
        for kind in ("pmx", "", "other"):
            with self.subTest(kind=kind):
                self.assertEqual(self.need("catalog/run_item.sh", {"KIND": kind, "ITEM": "x"}), "admin")
        self.assertEqual(self.need("catalog/run_item.sh", {}), "admin")
        operator = permissions.permissions_of("operator_no_terminal")
        self.assertNotIn(self.need("catalog/run_item.sh", {"KIND": "pmx", "ITEM": "x"}), operator)
        self.assertIn(self.need("catalog/run_item.sh", {"KIND": "oci", "ITEM": "x"}), operator)

    def test_installing_the_secure_gateway_needs_administering(self):
        # It joins the host's network to a tailnet; other OCI apps keep `execute`.
        for item in ("tailscale-gateway", "Tailscale-Gateway"):
            with self.subTest(item=item):
                self.assertEqual(self.need("catalog/run_item.sh", {"KIND": "oci", "ITEM": item}), "admin")
        self.assertEqual(self.need("catalog/run_item.sh", {"KIND": "oci", "ITEM": "tailscale"}), "execute")
        self.assertEqual(self.need("catalog/run_item.sh", {"KIND": "cs", "ITEM": "tailscale-gateway"}), "execute")
        operator = permissions.permissions_of("operator")
        self.assertNotIn(self.need("catalog/run_item.sh", {"KIND": "oci", "ITEM": "tailscale-gateway"}), operator)

    def test_each_script_needs_what_its_page_asks(self):
        for script, need in (("post_install/update_post_install_function.sh", "update"),
                             ("backup_restore/restore/monitor_apply.sh", "admin"),
                             ("utilities/proxmox_update.sh", "update"),
                             ("security/lynis_installer.sh", "execute"),
                             ("gpu_tpu/switch_gpu_mode_direct.sh", "execute"),
                             ("gpu_tpu/intel_igpu_sriov.sh", "admin")):
            with self.subTest(script=script):
                self.assertEqual(self.need(script, {}), need)

    def test_profiles_reach_only_their_own_actions(self):
        operator = permissions.permissions_of("operator_no_terminal")
        self.assertNotIn(self.need("oci/manage_instance.sh", {"ACTION": "remove"}), operator)
        self.assertIn(self.need("oci/manage_instance.sh", {"ACTION": "update"}), operator)
        updates = permissions.permissions_of(permissions.custom_profile(["guests"], ["update"]))
        self.assertIn(self.need("oci/manage_instance.sh", {"ACTION": "update"}), updates)
        self.assertNotIn(self.need("oci/manage_instance.sh", {"ACTION": "modify"}), updates)
        guests = permissions.permissions_of(permissions.custom_profile(["guests"], ["guests"]))
        self.assertTrue(permissions.allows(guests, permissions.TICKET))
        self.assertNotIn(self.need("gpu_tpu/nvidia_installer.sh", {}), guests)

    def test_the_handshake_carries_the_permissions_of_its_ticket(self):
        grants = frozenset({"view", "update"})

        def scope(mode, ticket):
            auth = types.ModuleType("auth_manager")
            auth.access_mode = lambda: mode
            return terminal(request=types.SimpleNamespace(args={"ticket": ticket}),
                            _take_terminal_ticket=lambda value: grants if value == "good" else None), auth

        for mode, ticket, expected in (("open", "", frozenset(permissions.PERMISSIONS)), ("password", "good", grants),
                                       ("password", "bad", None), ("undecided", "good", None)):
            t, auth = scope(mode, ticket)
            with self.subTest(mode=mode, ticket=ticket), \
                    mock.patch.dict(sys.modules, {"auth_manager": auth}):
                self.assertEqual(t["_ws_granted"](), expected)

    def test_removing_an_app_needs_administering(self):
        self.assertEqual(permissions.required("/api/oci/installed/<app_id>", "DELETE"), "admin")
        self.assertEqual(permissions.required("/api/oci/installed/<app_id>/start", "POST"), "guests")
        self.assertEqual(permissions.required("/api/oci/installed/<app_id>", "GET"), "view")


class ReaderDetails(unittest.TestCase):
    def details(self, full):
        return functions(SERVER, "_GUEST_SECRET_KEYS", "_MASKED", "_masked_variable", "_masked_lxc_line",
                         "_masked_env", "_guest_details_for_reader",
                         has_full_access=lambda: full)["_guest_details_for_reader"]

    def payload(self):
        return {"vmid": 120, "config": {
            "hostname": "nextcloud", "cipassword": "x", "sshkeys": "ssh-ed25519 AAAA",
            "env": "POSTGRES_PASSWORD=s3cret\\0POSTGRES_USER=nextcloud\\0TZ",
            "lxc": [["lxc.environment.runtime", "NEXTCLOUD_ADMIN_PASSWORD=hunter2"],
                    ["lxc.environment", "POSTGRES_PASSWORD=s3cret"], ["lxc.environment.runtime", "FLAG"],
                    ["lxc.cgroup2.devices.allow", "c 189:* rwm"]]}}

    def test_a_reader_sees_the_names_of_the_variables_never_their_values(self):
        shown = self.details(False)(self.payload())
        self.assertNotIn("cipassword", shown["config"])
        self.assertNotIn("sshkeys", shown["config"])
        self.assertEqual(shown["config"]["lxc"], [
            ["lxc.environment.runtime", "NEXTCLOUD_ADMIN_PASSWORD=********"],
            ["lxc.environment", "POSTGRES_PASSWORD=********"], ["lxc.environment.runtime", "********"],
            ["lxc.cgroup2.devices.allow", "c 189:* rwm"]])
        self.assertEqual(shown["config"]["env"], "POSTGRES_PASSWORD=********\\0POSTGRES_USER=********\\0********")

    def test_the_env_setting_with_real_nul_separators_is_masked_too(self):
        payload = self.payload()
        payload["config"]["env"] = "APP_KEY=secret\0MODE=prod"
        self.assertEqual(self.details(False)(payload)["config"]["env"], "APP_KEY=********\0MODE=********")
        payload["config"]["env"] = ""
        self.assertEqual(self.details(False)(payload)["config"]["env"], "")

    def test_an_administrator_and_an_empty_cache_are_left_as_they_are(self):
        self.assertEqual(self.details(True)(self.payload()), self.payload())
        self.assertIsNone(self.details(False)(None))

    def test_every_output_that_carries_guest_details_is_filtered(self):
        source = SERVER.read_text()
        bulk = source[source.index("def api_vms_modal_cache_all"):source.index("def _masked_lxc_line")]
        self.assertIn("'details': _guest_details_for_reader(", bulk)

    def test_the_console_log_needs_the_guests_action(self):
        self.assertEqual(permissions.required("/api/lxc/<int:vmid>/console-log", "GET"), "guests")
        observer = permissions.permissions_of("observer")
        self.assertFalse(permissions.allows(observer, permissions.required("/api/lxc/<int:vmid>/console-log", "GET")))

    def test_the_gateway_logs_need_the_guests_action(self):
        # Tailscale prints its login link there.
        need = permissions.required("/api/oci/installed/<app_id>/logs", "GET")
        self.assertEqual(need, "guests")
        self.assertFalse(permissions.allows(permissions.permissions_of("observer"), need))


class InternalEndpoints(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Flask(__name__)
        self.scope = functions(SERVER, "_UNDECIDED_ROUTES", "_PROXY_HEADERS", "_INTERNAL_TOKEN_HEADER",
                               "_INTERNAL_TOKEN_LOCK", "_internal_token", "_internal_request_allowed",
                               "require_access_decision", request=__import__("flask").request, jsonify=jsonify,
                               os=os, threading=threading,
                               _INTERNAL_TOKEN_FILE=str(Path(tmp.name) / "run" / "monitor-internal.token"))
        self.app.before_request(self.scope["require_access_decision"])
        self.app.add_url_rule("/api/internal/oci-event", "event", lambda: jsonify(ok=True), methods=["POST"])
        self.client = self.app.test_client()

    def token(self):
        return self.scope["_internal_token"]()

    def test_a_script_of_this_host_sends_the_token_only_root_reads(self):
        token = self.token()
        path = Path(self.scope["_INTERNAL_TOKEN_FILE"])
        self.assertEqual(path.read_text().strip(), token)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.token(), token)  # kept while it is private
        self.assertEqual(self.client.post("/api/internal/oci-event",
                                          headers={"X-ProxMenux-Internal-Token": token}).status_code, 200)

    def test_a_request_without_the_token_is_refused(self):
        token = self.token()
        self.assertEqual(self.client.post("/api/internal/oci-event").status_code, 403)
        self.assertEqual(self.client.post("/api/internal/oci-event",
                                          headers={"X-ProxMenux-Internal-Token": "x" * 64}).status_code, 403)
        self.assertEqual(self.token(), token)

    def test_a_request_through_a_proxy_is_refused(self):
        token = self.token()
        for header in ("X-Forwarded-For", "X-Real-IP", "Forwarded"):
            with self.subTest(header=header):
                self.assertEqual(self.client.post("/api/internal/oci-event", headers={
                    header: "203.0.113.9", "X-ProxMenux-Internal-Token": token}).status_code, 403)

    def test_a_token_others_can_read_is_replaced(self):
        token = self.token()
        path = Path(self.scope["_INTERNAL_TOKEN_FILE"])
        path.chmod(0o644)
        self.assertNotEqual(self.token(), token)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_every_script_that_reports_sends_it(self):
        repo = SERVER.parents[2]
        for script in ("scripts/shutdown-notify.sh", "scripts/backup_restore/apply_cluster_postboot.sh",
                       "oci/remote/oci_operation_notice.py"):
            with self.subTest(script=script):
                text = (repo / script).read_text()
                self.assertIn("/run/proxmenux/monitor-internal.token", text)
                self.assertIn("X-ProxMenux-Internal-Token", text)


if __name__ == "__main__":
    unittest.main()
