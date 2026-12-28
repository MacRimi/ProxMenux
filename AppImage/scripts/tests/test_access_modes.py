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
    def test_local_shell_confirmation(self):
        import secrets
        from flask import g
        token = self.account()
        app = self.client.application
        tickets = functions(SCRIPTS / "flask_terminal_routes.py", "_TERMINAL_TICKETS",
                            "_TICKETS_LOCK", "_TICKET_TTL", "_TICKET_MAX_INFLIGHT",
                            "_issue_terminal_ticket", "_take_terminal_ticket",
                            "issue_terminal_ticket_route", g=g, request=request,
                            threading=threading, time=time, secrets=secrets, jsonify=jsonify, os=os,
                            permissions=auth_manager.permissions)
        app.add_url_rule("/api/terminal/ticket", "ticket",
                         require_admin_scope(tickets["issue_terminal_ticket_route"]), methods=["POST"])
        self.enterContext(mock.patch.dict(sys.modules, {"flask_auth_routes": self.routes}))
        self.enterContext(mock.patch.object(self.routes.access_log, "record"))

        def issue(data, bearer=token):
            return self.client.post("/api/terminal/ticket", json=data,
                                    headers={"Authorization": f"Bearer {bearer}"})

        def take(response):
            self.assertEqual(response.status_code, 200, response.data)
            ticket = response.json["ticket"]
            granted = tickets["_take_terminal_ticket"](ticket)
            self.assertIsNone(tickets["_take_terminal_ticket"](ticket))
            return granted

        self.assertIn("terminal", take(issue({"shell": True})))
        marker = self.root / "terminal-reauth"
        marker.touch()
        self.assertNotIn("terminal", take(issue({})))
        self.assertIn("backup", take(issue({})))
        self.assertEqual(issue({"shell": True}).json, {"confirm_terminal": True,
                                                      "username": "admin", "requires_totp": False})
        self.assertEqual(issue({"shell": True, "username": "admin", "password": "wrong"}).status_code, 403)
        proof = {"shell": True, "username": "admin", "password": PASSWORD}
        self.assertEqual(take(issue(proof)), {"terminal"})
        self.assertTrue(auth_manager.create_user("reader", "Other-Strong9!", "observer")[0])
        self.assertEqual(issue(proof, auth_manager.generate_token("reader")).status_code, 403)
        self.assertEqual(issue({**proof, "username": "reader", "password": "Other-Strong9!"}).status_code, 403)
        with mock.patch.object(auth_manager, "authenticate", return_value=(False, None, True, "")):
            self.assertEqual(issue(proof).json, {"requires_totp": True})
        with mock.patch.object(self.routes, "permission_error",
                               return_value=("changed", 403)):
            self.assertEqual(issue(proof).status_code, 403)
        self.assertEqual(take(issue(proof)), {"terminal"})
        for _ in range(2):
            self.assertEqual(issue({**proof, "password": "wrong"}).status_code, 403)
        self.assertEqual(issue(proof).status_code, 429)
        self.assertFalse(tickets["_TERMINAL_TICKETS"])
        import pyotp
        config = auth_manager.load_auth_config()
        secret = pyotp.random_base32()
        auth_manager.find_user("admin", config).update(totp_enabled=True, totp_secret=secret)
        auth_manager.save_auth_config(config)
        with mock.patch.object(self.routes, "_terminal_limiter", self.routes._LoginRateLimiter()):
            self.assertTrue(issue({"shell": True}).json["requires_totp"])
            self.assertEqual(issue(proof).json, {"requires_totp": True})
            self.assertEqual(issue({**proof, "totp_token": "invalid"}).status_code, 403)
            second_factor = {**proof, "totp_token": pyotp.TOTP(secret).now()}
            self.assertEqual(take(issue(second_factor)), {"terminal"})
            self.assertEqual(issue(second_factor).status_code, 403)
        marker.unlink()
        self.assertIn("terminal", take(issue({"shell": True})))
        self.assertEqual(issue(proof).status_code, 403)
        with app.test_request_context("/api/terminal/ticket"):
            self.assertEqual(tickets["issue_terminal_ticket_route"]()[1], 403)
        marker.touch()
        self.write_config(enabled=False, access_mode="read_only")
        self.assertEqual(issue({"shell": True}).status_code, 403)
        self.write_config(enabled=False, access_mode="open")
        self.assertIn("terminal", take(issue({"shell": True})))
        self.assertEqual(issue(proof).status_code, 403)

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
        self.assertFalse(anonymous["capabilities"]["self"])
        signed_in = self.client.get("/api/auth/status", headers={"Authorization": f"Bearer {token}"}).json
        self.assertEqual((signed_in["username"], signed_in["capabilities"]["terminal"]), ("admin", True))
        self.assertTrue(signed_in["capabilities"]["self"])

    def test_an_account_is_never_claimed_or_replaced_from_outside(self):
        self.account()
        self.assertEqual(self.client.post("/api/auth/setup",
                                          json={"username": "x", "password": PASSWORD}).status_code, 400)
        self.assertEqual(self.client.post("/api/auth/mode", json={"mode": "open"}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/enable").status_code, 401)
        self.assertEqual(auth_manager.access_mode(), "password")

    def test_an_unreadable_configuration_keeps_the_monitor_closed(self):
        # A damaged file is not a new installation: nobody may choose open
        # access or claim the account, and nothing overwrites it.
        token = self.account()
        damaged = '{"enabled": true, "users": ['
        (self.root / "auth.json").write_text(damaged)
        status = self.client.get("/api/auth/status").json
        self.assertEqual((status["access_mode"], status["auth_config_unreadable"]), ("password", True))
        self.assertEqual(self.statuses(token), (401, 401, 401))
        self.assertEqual(self.client.post("/api/auth/mode", json={"mode": "open"}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/setup",
                                          json={"username": "x", "password": PASSWORD}).status_code, 400)
        login = self.client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
        self.assertEqual((login.status_code, login.json["error"]), (503, "auth_config_unreadable"))
        self.assertEqual((self.root / "auth.json").read_text(), damaged)

    def test_removing_the_password_leaves_read_only_or_open_never_undecided(self):
        token = self.account()
        headers = {"Authorization": f"Bearer {token}"}
        removed = self.client.post("/api/auth/disable", headers=headers, json={})
        self.assertEqual((removed.status_code, auth_manager.access_mode()), (200, "read_only"))
        self.write_config()
        token = self.account()
        self.client.post("/api/auth/mode", headers={"Authorization": f"Bearer {token}"}, json={"mode": "open"})
        self.assertEqual(auth_manager.access_mode(), "open")


if __name__ == "__main__":
    unittest.main()
