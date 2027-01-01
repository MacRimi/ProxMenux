"""The Monitor catalog refresh route enforces authentication and the execute
permission, and passes the forced refresh through the existing tab helper."""
import ast
import datetime
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import jwt
from flask import Flask, jsonify

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import auth_manager  # noqa: E402
import catalog_tab  # noqa: E402
import jwt_middleware  # noqa: E402
from jwt_middleware import require_auth  # noqa: E402
from test_access_modes import PASSWORD  # noqa: E402

OTHER = "Another-Passw0rd!"


def register_route(app):
    source = SCRIPTS / "flask_server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                and node.name == "api_catalog_refresh")
    namespace = {"app": app, "require_auth": require_auth, "jsonify": jsonify,
                 "logger": mock.MagicMock(), "request": mock.MagicMock(path="/api/catalog/refresh")}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), namespace)


class CatalogRefreshRouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        patches = (
            mock.patch.multiple(auth_manager, CONFIG_DIR=root,
                                AUTH_CONFIG_FILE=root / "auth.json",
                                SETUP_CODE_FILE=root / "monitor-setup-code"),
            mock.patch.object(catalog_tab, "refresh_catalog_now",
                              return_value={"started": True, "refreshing": True}),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        auth_manager._invalidate_revoked_cache()
        self.assertTrue(auth_manager.setup_auth("admin", PASSWORD)[0])
        self.app = Flask(__name__)
        register_route(self.app)
        self.client = self.app.test_client()

    def user_token(self, username, profile):
        self.assertTrue(auth_manager.create_user(username, OTHER, profile)[0])
        return auth_manager.generate_token(username)

    def readonly_api_token(self, username):
        user = auth_manager.find_user(username)
        now = datetime.datetime.now(datetime.timezone.utc)
        token = jwt.encode({
            "username": username, "uid": user["uid"], "token_name": "read only",
            "exp": now + datetime.timedelta(days=1), "iat": now,
            "iss": auth_manager.JWT_ISSUER, "aud": auth_manager.JWT_AUDIENCE,
            "scope": "read_only",
        }, auth_manager._get_jwt_secret(), algorithm=auth_manager.JWT_ALGORITHM)
        self.assertEqual(auth_manager.verify_token_full(token), (username, "read_only"))
        return token

    def post(self, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.post("/api/catalog/refresh", headers=headers)

    def test_the_route_requires_authentication_and_keeps_its_guard(self):
        rule = next(rule for rule in self.app.url_map.iter_rules()
                    if rule.rule == "/api/catalog/refresh")
        self.assertEqual(rule.methods - {"HEAD", "OPTIONS"}, {"POST"})
        view = self.app.view_functions[rule.endpoint]
        self.assertIsNotNone(getattr(view, "__wrapped__", None))
        self.assertEqual(self.post().status_code, 401)
        catalog_tab.refresh_catalog_now.assert_not_called()

    def test_observer_and_read_only_tokens_are_refused(self):
        observer = self.user_token("viewer", "observer")
        admin = self.user_token("admin2", "admin")
        for token in (observer, self.readonly_api_token("admin2")):
            with self.subTest(token=token[:20]):
                response = self.post(token)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json["permission"], "execute")
        self.assertEqual(self.post(admin).status_code, 202)
        catalog_tab.refresh_catalog_now.assert_called_once_with()

    def test_operator_can_force_and_an_already_running_refresh_answers_200(self):
        operator = self.user_token("operator", "operator")
        response = self.post(operator)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json, {"started": True, "refreshing": True})
        catalog_tab.refresh_catalog_now.return_value = {"started": False, "refreshing": True}
        response = self.post(operator)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"started": False, "refreshing": True})
        catalog_tab.refresh_catalog_now.return_value = {"started": False, "refreshing": False,
                                                        "unavailable": True}
        response = self.post(operator)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json["error"], "catalog_unavailable")
        catalog_tab.refresh_catalog_now.return_value = {"started": False, "refreshing": False,
                                                        "error": "spawn_failed"}
        response = self.post(operator)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json["error"], "spawn_failed")
        catalog_tab.refresh_catalog_now.side_effect = RuntimeError("secret path")
        response = self.post(operator)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json["error"], "catalog_refresh_failed")
        self.assertNotIn("secret", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
