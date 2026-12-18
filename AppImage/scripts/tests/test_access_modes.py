"""How the Monitor is reached: undecided, password, read-only or open.

A new installation serves nothing but its first-run screen until someone
chooses, with the setup code when the installer wrote one. Read-only access
sees and runs nothing else. Real auth_manager on temporary files; the global
gate and the WebSocket check are taken from their modules as written."""
import ast
import importlib.util
import json
import logging
import logging.handlers
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from flask import Flask, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import auth_manager  # noqa: E402
import jwt_middleware  # noqa: E402
from jwt_middleware import require_auth, require_admin_scope, has_full_access  # noqa: E402

PASSWORD = "Fixture-Passw0rd!"


class QuietHandler(logging.NullHandler):
    def __init__(self, *args, **kwargs):
        super().__init__()


def functions(path, *names, **scope):
    """Top-level statements of a module, by name, run in `scope`."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    nodes = [n for n in tree.body
             if (isinstance(n, ast.FunctionDef) and n.name in names)
             or (isinstance(n, ast.Assign) and any(getattr(t, "id", None) in names for t in n.targets))]
    for node in nodes:
        if isinstance(node, ast.FunctionDef):
            node.decorator_list = []  # registered by the test instead
    namespace = dict(scope)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


class AccessModes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.code_file = self.root / "monitor-setup-code"
        patch = mock.patch.multiple(auth_manager, CONFIG_DIR=self.root, AUTH_CONFIG_FILE=self.root / "auth.json",
                                    SETUP_CODE_FILE=self.code_file)
        patch.start()
        self.addCleanup(patch.stop)
        auth_manager._invalidate_revoked_cache()

        # The auth routes log failures to /var/log; here to nowhere.
        with mock.patch.object(logging, "FileHandler", QuietHandler), \
                mock.patch.object(logging.handlers, "SysLogHandler", QuietHandler):
            spec = importlib.util.spec_from_file_location("access_auth_routes", SCRIPTS / "flask_auth_routes.py")
            self.routes = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.routes)

        app = Flask(__name__)
        app.register_blueprint(self.routes.auth_bp)
        gate = functions(SCRIPTS / "flask_server.py", "_UNDECIDED_ROUTES", "_PROXY_HEADERS", "_INTERNAL_TOKEN_HEADER",
                         "_INTERNAL_TOKEN_LOCK", "_internal_token", "_internal_request_allowed",
                         "require_access_decision", request=request, jsonify=jsonify, os=os, threading=threading,
                         _INTERNAL_TOKEN_FILE=str(self.root / "monitor-internal.token"))
        self.internal_token = gate["_internal_token"]()
        app.before_request(gate["require_access_decision"])

        @app.route("/api/read")
        @require_auth
        def read():
            return jsonify(full=has_full_access())

        @app.route("/api/write", methods=["POST"])
        @require_auth
        def write():
            return jsonify(ok=True)

        @app.route("/api/admin")
        @require_admin_scope
        def admin():
            return jsonify(ok=True)

        @app.route("/api/internal/event", methods=["POST"])
        def internal():
            return jsonify(ok=True)

        @app.route("/_next/static/app.js")
        def static_file():
            return "static"

        self.client = app.test_client()

    # ── helpers ──────────────────────────────────────────────────────
    def write_config(self, **values):
        (self.root / "auth.json").write_text(json.dumps(values))

    def account(self):
        self.assertTrue(auth_manager.setup_auth("admin", PASSWORD)[0])
        return auth_manager.generate_token("admin")

    def statuses(self, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return (self.client.get("/api/read", headers=headers).status_code,
                self.client.post("/api/write", headers=headers).status_code,
                self.client.get("/api/admin", headers=headers).status_code)

    def ws_check(self, ticket_ok=False):
        terminal = functions(SCRIPTS / "flask_terminal_routes.py", "_ws_auth_check", "_ws_granted",
                             request=types.SimpleNamespace(args={"ticket": "t"}),
                             permissions=auth_manager.permissions,
                             _take_terminal_ticket=lambda ticket: frozenset({"terminal"}) if ticket_ok else None)
        return terminal["_ws_auth_check"]("terminal")

    # ── the mode a configuration describes ───────────────────────────
    def test_modes_from_existing_configurations(self):
        self.assertEqual(auth_manager.access_mode(), "undecided")  # no file: never opened
        for config, mode in (({"enabled": False, "configured": False}, "undecided"),
                             ({"enabled": False, "declined": True, "configured": True}, "open"),
                             ({"enabled": True, "username": "a", "password_hash": "h"}, "password"),
                             ({"enabled": False, "access_mode": "read_only"}, "read_only"),
                             ({"enabled": False, "access_mode": "open"}, "open")):
            with self.subTest(config=config):
                self.assertEqual(auth_manager.access_mode(config), mode)

    def test_capabilities_follow_the_mode_and_the_token(self):
        areas = dict.fromkeys(auth_manager.permissions.AREAS, True)
        everything = dict(dict.fromkeys(("view", "execute", "guests", "backup", "update", "terminal", "admin", "self"), True),
                          areas=areas)
        view = dict(dict.fromkeys(everything, False), view=True, areas=areas)
        nothing = dict(dict.fromkeys(everything, False), areas=dict.fromkeys(areas, False))
        self.assertEqual(auth_manager.capabilities("open"), everything)
        self.assertEqual(auth_manager.capabilities("password", "full_admin"), everything)
        self.assertEqual(auth_manager.capabilities("password", "read_only"), view)
        self.assertEqual(auth_manager.capabilities("read_only"), view)
        self.assertEqual(auth_manager.capabilities("undecided"), nothing)
        self.assertEqual(auth_manager.capabilities("password"), nothing)

    # ── undecided ────────────────────────────────────────────────────
    def test_an_undecided_monitor_serves_only_its_first_run_screen(self):
        self.assertEqual(self.statuses(), (403, 403, 403))
        self.assertEqual(self.client.get("/api/read").json["error"], "setup_required")
        self.assertEqual(self.client.get("/api/auth/status").status_code, 200)
        self.assertEqual(self.client.get("/_next/static/app.js").status_code, 200)
        self.assertEqual(self.client.post("/api/internal/event",
                                          headers={"X-ProxMenux-Internal-Token": self.internal_token}).status_code, 200)
        self.assertFalse(self.ws_check(ticket_ok=True))

    def test_a_new_installation_asks_for_its_setup_code(self):
        self.code_file.write_text("ABCD-EFGH-JKLM\n")
        status = self.client.get("/api/auth/status").json
        self.assertTrue(status["setup_code_required"])
        refused = self.client.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD})
        self.assertEqual((refused.status_code, refused.json["error"]), (403, "setup_code_invalid"))
        refused = self.client.post("/api/auth/mode", json={"mode": "open", "setup_code": "WRONG-CODE-0000"})
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(auth_manager.access_mode(), "undecided")
        # Case, spaces and dashes do not matter; the code is used once.
        created = self.client.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD,
                                                             "setup_code": "abcd efgh jklm"})
        self.assertEqual(created.status_code, 200)
        self.assertEqual(auth_manager.access_mode(), "password")
        self.assertFalse(self.code_file.exists())

    def test_wrong_codes_are_limited_like_logins(self):
        self.code_file.write_text("ABCD-EFGH-JKLM")
        codes = [self.client.post("/api/auth/mode", json={"mode": "open", "setup_code": "nope"}).status_code
                 for _ in range(6)]
        self.assertEqual(codes, [403] * 5 + [429])

    def test_an_existing_installation_without_code_chooses_freely(self):
        self.assertFalse(self.client.get("/api/auth/status").json["setup_code_required"])
        chosen = self.client.post("/api/auth/mode", json={"mode": "read_only"})
        self.assertEqual((chosen.status_code, auth_manager.access_mode()), (200, "read_only"))

    def test_skip_and_decline_still_mean_open_and_only_once(self):
        self.assertEqual(self.client.post("/api/auth/skip").status_code, 200)
        self.assertEqual(auth_manager.access_mode(), "open")
        self.assertEqual(self.client.post("/api/auth/skip").status_code, 403)
        self.assertEqual(self.client.post("/api/auth/decline").status_code, 403)

    # ── invalid auth.json ────────────────────────────────────────────
    def test_an_invalid_auth_config_closes_the_monitor_with_or_without_setup_code(self):
        cases = (
            ("corrupt json", "{not-json"),
            ("not an object", json.dumps(["not", "a", "config"])),
            ("invalid users", json.dumps({"enabled": False, "users": [{"bad": "record"}]})),
            ("duplicate username", json.dumps({"enabled": True, "users": [
                {"username": "alice", "uid": "uid-1"},
                {"username": "ALICE", "uid": "uid-2"}]})),
            ("duplicate uid", json.dumps({"enabled": True, "users": [
                {"username": "alice", "uid": "uid-1"},
                {"username": "bob", "uid": "uid-1"}]})),
            ("invalid field", json.dumps({"enabled": "yes"})),
        )
        for label, contents in cases:
            for with_code in (False, True):
                with self.subTest(case=label, setup_code=with_code):
                    auth_path = self.root / "auth.json"
                    auth_path.write_text(contents, encoding="utf-8")
                    if with_code:
                        self.code_file.write_text("ABCD-EFGH-JKLM\n")
                    elif self.code_file.exists():
                        self.code_file.unlink()
                    before = auth_path.read_bytes()

                    self.assertEqual(auth_manager.access_mode(), "invalid")
                    status = self.client.get("/api/auth/status")
                    self.assertEqual(status.status_code, 200)
                    body = status.json
                    self.assertEqual(body["access_mode"], "invalid")
                    self.assertNotEqual(body["access_mode"], "undecided")
                    self.assertTrue(body["auth_configured"])
                    self.assertTrue(body["auth_config_invalid"])
                    self.assertFalse(body["setup_code_required"])
                    self.assertFalse(any(v for k, v in body["capabilities"].items() if k != "areas"))
                    self.assertFalse(any(body["capabilities"]["areas"].values()))

                    for route, payload in (
                        ("/api/auth/setup", {"username": "admin", "password": PASSWORD,
                                             "setup_code": "ABCD-EFGH-JKLM"}),
                        ("/api/auth/mode", {"mode": "open", "setup_code": "ABCD-EFGH-JKLM"}),
                        ("/api/auth/mode", {"mode": "read_only"}),
                        ("/api/auth/skip", {"setup_code": "ABCD-EFGH-JKLM"}),
                        ("/api/auth/decline", {"setup_code": "ABCD-EFGH-JKLM"}),
                    ):
                        response = self.client.post(route, json=payload)
                        self.assertEqual(response.status_code, 403, (route, response.json))
                        self.assertEqual(response.json.get("error"), "auth_config_invalid")
                    self.assertEqual(self.statuses(), (403, 403, 403))
                    self.assertEqual(self.client.post("/api/internal/event").status_code, 403)
                    self.assertFalse(self.ws_check(ticket_ok=True))
                    self.assertEqual(auth_path.read_bytes(), before)
                    if with_code:
                        self.assertEqual(self.code_file.read_text(), "ABCD-EFGH-JKLM\n")
                    # Direct mutations also refuse to overwrite the file.
                    self.assertFalse(auth_manager.setup_auth("admin", PASSWORD)[0])
                    self.assertFalse(auth_manager.choose_access_mode("open")[0])
                    self.assertEqual(auth_path.read_bytes(), before)

    def test_an_unreadable_auth_config_fails_closed(self):
        auth_path = self.root / "auth.json"
        auth_path.mkdir()
        self.assertEqual(auth_manager.access_mode(), "invalid")
        self.assertEqual(self.client.post("/api/auth/setup",
                                          json={"username": "admin", "password": PASSWORD}).status_code, 403)
        self.assertTrue(auth_path.is_dir())

    # ── read-only ────────────────────────────────────────────────────
    def test_read_only_reads_and_nothing_else(self):
        auth_manager.choose_access_mode("read_only")
        self.assertEqual(self.statuses(), (200, 403, 403))
        self.assertFalse(self.client.get("/api/read").json["full"])
        self.assertFalse(self.ws_check(ticket_ok=True))
        status = self.client.get("/api/auth/status").json
        self.assertEqual((status["access_mode"], status["capabilities"]["terminal"]), ("read_only", False))
        self.assertFalse(status["capabilities"]["self"])
        # A token from an earlier account is not looked at.
        self.write_config(enabled=False, access_mode="read_only")
        self.assertEqual(self.statuses(auth_manager.generate_token("admin")), (200, 403, 403))

    def test_leaving_read_only_needs_a_setup_code(self):
        auth_manager.choose_access_mode("read_only")
        self.assertEqual(self.client.post("/api/auth/mode", json={"mode": "open"}).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/setup",
                                          json={"username": "x", "password": PASSWORD}).status_code, 403)
        self.code_file.write_text("ABCD-EFGH-JKLM")
        created = self.client.post("/api/auth/setup", json={"username": "x", "password": PASSWORD,
                                                             "setup_code": "ABCD-EFGH-JKLM"})
        self.assertEqual((created.status_code, auth_manager.access_mode()), (200, "password"))

    # ── open ─────────────────────────────────────────────────────────
    def test_open_lets_everything_through_as_chosen(self):
        auth_manager.choose_access_mode("open")
        self.assertEqual(self.statuses(), (200, 200, 200))
        self.assertTrue(self.ws_check())
        self.assertTrue(self.client.get("/api/read").json["full"])
        self.assertTrue(self.client.get("/api/auth/status").json["capabilities"]["self"])

    # ── password ─────────────────────────────────────────────────────
    def test_password_mode_needs_a_token_and_full_scope_to_act(self):
        token = self.account()
        self.assertEqual(self.statuses(), (401, 401, 401))
        self.assertEqual(self.statuses(token), (200, 200, 200))
        reader = auth_manager.generate_token("admin")
        with mock.patch.object(jwt_middleware, "verify_token_full", return_value=("admin", "read_only")):
            self.assertEqual(self.statuses(reader), (200, 403, 403))
        self.assertTrue(self.ws_check(ticket_ok=True))
        self.assertFalse(self.ws_check(ticket_ok=False))

    def test_a_plugin_token_reads_while_the_plugin_is_installed(self):
        import jwt
        import plugin_access
        self.account()
        with mock.patch.object(plugin_access, "monitor_url", lambda: "http://127.0.0.1:8008"):
            access = plugin_access.grant("proxdnx", "oidc:someone")
        token = access["monitor_token"]
        self.assertEqual(self.statuses(token), (200, 403, 403))
        [listed] = auth_manager.list_api_tokens()
        self.assertEqual((listed["plugin"], listed["owner"], listed["expires_at"]), ("proxdnx", None, None))
        self.assertNotIn("exp", jwt.decode(token, options={"verify_signature": False}))
        # One signed like it but never listed is refused.
        forged = jwt.encode({"plugin": "other", "iss": auth_manager.JWT_ISSUER, "aud": auth_manager.JWT_AUDIENCE,
                             "scope": "full_admin"}, auth_manager._get_jwt_secret(), algorithm="HS256")
        self.assertEqual(self.statuses(forged), (401, 401, 401))
        plugin_access.revoke(access["monitor_token_id"])
        auth_manager._invalidate_revoked_cache()
        self.assertEqual(self.statuses(token), (401, 401, 401))

    def test_status_names_the_account_only_to_its_session(self):
        token = self.account()
        anonymous = self.client.get("/api/auth/status").json
        self.assertIsNone(anonymous["username"])
        self.assertFalse(any(v for k, v in anonymous["capabilities"].items() if k != "areas"))
        self.assertFalse(any(anonymous["capabilities"]["areas"].values()))
        signed_in = self.client.get("/api/auth/status", headers={"Authorization": f"Bearer {token}"}).json
        self.assertEqual((signed_in["username"], signed_in["capabilities"]["terminal"]), ("admin", True))

    def test_an_account_is_never_claimed_or_replaced_from_outside(self):
        self.account()
        self.assertEqual(self.client.post("/api/auth/setup",
                                          json={"username": "x", "password": PASSWORD}).status_code, 400)
        self.assertEqual(self.client.post("/api/auth/mode", json={"mode": "open"}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/enable").status_code, 401)
        self.assertEqual(auth_manager.access_mode(), "password")

    def test_removing_the_password_leaves_read_only_or_open_never_undecided(self):
        token = self.account()
        headers = {"Authorization": f"Bearer {token}"}
        removed = self.client.post("/api/auth/disable", headers=headers, json={})
        self.assertEqual((removed.status_code, auth_manager.access_mode()), (200, "read_only"))
        self.write_config()
        token = self.account()
        self.client.post("/api/auth/mode", headers={"Authorization": f"Bearer {token}"}, json={"mode": "open"})
        self.assertEqual(auth_manager.access_mode(), "open")


class HandlerAccessGate(unittest.TestCase):
    """Comprueba el gate global con los handlers reales de scan y webhook."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patch = mock.patch.multiple(auth_manager, CONFIG_DIR=self.root,
                                    AUTH_CONFIG_FILE=self.root / "auth.json",
                                    SETUP_CODE_FILE=self.root / "monitor-setup-code")
        patch.start()
        self.addCleanup(patch.stop)
        auth_manager._invalidate_revoked_cache()

        # Se registran los blueprints originales, no copias de sus handlers.
        import flask_notification_routes as notification_routes
        import flask_proxmenux_routes as proxmenux_routes
        self.notification_routes = notification_routes
        self.proxmenux_routes = proxmenux_routes

        app = Flask(__name__)
        app.register_blueprint(proxmenux_routes.proxmenux_bp)
        app.register_blueprint(notification_routes.notification_bp)
        gate = functions(SCRIPTS / "flask_server.py", "_UNDECIDED_ROUTES", "_PROXY_HEADERS",
                         "_INTERNAL_TOKEN_HEADER", "_INTERNAL_TOKEN_LOCK", "_internal_token",
                         "_internal_request_allowed", "require_access_decision",
                         request=request, jsonify=jsonify, os=os, threading=threading,
                         _INTERNAL_TOKEN_FILE=str(self.root / "monitor-internal.token"))
        self.internal_token = gate["_internal_token"]()
        app.before_request(gate["require_access_decision"])

        @app.route("/api/internal/event", methods=["POST"])
        def internal():
            return jsonify(ok=True)

        self.client = app.test_client()

    def post(self, path, remote_addr, **kwargs):
        return self.client.post(path, environ_overrides={"REMOTE_ADDR": remote_addr}, **kwargs)

    def invalidate_auth(self):
        (self.root / "auth.json").write_text("{not-json", encoding="utf-8")
        self.assertEqual(auth_manager.access_mode(), "invalid")

    def test_invalid_auth_blocks_scan_before_the_real_handler(self):
        self.invalidate_auth()
        with mock.patch.object(self.proxmenux_routes.post_install_versions, "scan") as scan:
            for remote_addr in ("127.0.0.1", "::1", "203.0.113.10"):
                with self.subTest(remote_addr=remote_addr):
                    response = self.post("/api/updates/post-install/scan", remote_addr)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json["error"], "auth_config_invalid")
            scan.assert_not_called()

    def test_invalid_auth_blocks_webhook_before_its_own_checks(self):
        self.invalidate_auth()
        payload = {"title": "Aviso", "message": "Mensaje"}
        with mock.patch.object(self.notification_routes.notification_manager, "process_webhook") as process, \
                mock.patch.object(self.notification_routes._webhook_limiter, "allow", return_value=True) as allow, \
                mock.patch.object(self.notification_routes.notification_manager, "get_webhook_secret",
                                  return_value="secret") as secret:
            for remote_addr in ("127.0.0.1", "203.0.113.10"):
                with self.subTest(remote_addr=remote_addr):
                    response = self.post("/api/notifications/webhook", remote_addr, json=payload)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json["error"], "auth_config_invalid")
            allow.assert_not_called()
            secret.assert_not_called()
            process.assert_not_called()

    def test_undecided_scan_keeps_real_handler_controls(self):
        self.assertEqual(auth_manager.access_mode(), "undecided")
        snapshot = {"scanned_at": 123, "updates": []}
        with mock.patch.object(self.proxmenux_routes.post_install_versions, "scan",
                               return_value=snapshot) as scan:
            local = self.post("/api/updates/post-install/scan", "127.0.0.1")
            self.assertEqual(local.status_code, 200)
            self.assertTrue(local.json["success"])
            scan.assert_called_once_with(persist=True)

            # Desde fuera, el handler real sigue aplicando sus permisos.
            scan.reset_mock()
            with mock.patch.object(self.proxmenux_routes, "permission_error",
                                   wraps=self.proxmenux_routes.permission_error) as permission:
                remote = self.post("/api/updates/post-install/scan", "203.0.113.10")
                self.assertEqual(remote.status_code, 403)
                self.assertEqual(remote.json["error"], "setup_required")
                permission.assert_called_once_with("update")
                scan.assert_not_called()

    def test_undecided_webhook_keeps_its_own_authentication(self):
        self.assertEqual(auth_manager.access_mode(), "undecided")
        payload = {"title": "Aviso", "message": "Mensaje"}
        with mock.patch.object(self.notification_routes.notification_manager, "process_webhook",
                               return_value={"accepted": True}) as process, \
                mock.patch.object(self.notification_routes.notification_manager, "get_webhook_secret",
                                  return_value="secret"), \
                mock.patch.object(self.notification_routes._webhook_limiter, "allow", return_value=True) as allow:
            local = self.post("/api/notifications/webhook", "127.0.0.1", json=payload)
            self.assertEqual(local.status_code, 200)
            self.assertTrue(local.json["accepted"])
            self.assertEqual(process.call_count, 1)

            # La excepción de undecided no elimina los controles remotos.
            remote = self.post("/api/notifications/webhook", "203.0.113.10", json=payload)
            self.assertEqual(remote.status_code, 401)
            self.assertEqual(remote.json["error"], "missing_secret")
            self.assertEqual(process.call_count, 1)
            self.assertEqual(allow.call_count, 2)

    def test_internal_token_keeps_its_existing_invalid_auth_behavior(self):
        self.invalidate_auth()
        headers = {"X-ProxMenux-Internal-Token": self.internal_token}
        self.assertEqual(self.client.post("/api/internal/event", headers=headers).status_code, 200)
        self.assertEqual(self.client.post("/api/internal/event").status_code, 403)


if __name__ == "__main__":
    unittest.main()
