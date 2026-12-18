"""Rutas reales de colecciones y propietario estable de la sesión.

Carga por AST los handlers y sus decoradores de flask_server, sin importar el
servidor completo. Usa auth_manager y la base de datos real en archivos
temporales: el propietario siempre sale de la sesión verificada, nunca del
cuerpo o de los parámetros de la petición.
"""

import ast
import datetime
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import jwt
from flask import Flask, g, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import auth_manager  # noqa: E402
import catalog_collections as collections  # noqa: E402
import jwt_middleware  # noqa: E402
import plugin_access  # noqa: E402
import pve_auth  # noqa: E402
from jwt_middleware import require_auth  # noqa: E402
from test_access_modes import PASSWORD  # noqa: E402

OTHER = "Another-Passw0rd!"
ROUTE_HELPERS = (
    "_catalog_collections_owner",
    "_catalog_collections_error",
    "_catalog_collections_internal_error",
    "_catalog_collections_payload",
)
ROUTE_HANDLERS = (
    "api_catalog_collections",
    "api_catalog_collections_create",
    "api_catalog_collections_rename",
    "api_catalog_collections_delete",
    "api_catalog_collections_item",
)
ROUTE_CONTRACT = (
    ("api_catalog_collections", "/api/catalog/collections", "GET"),
    ("api_catalog_collections_create", "/api/catalog/collections", "POST"),
    ("api_catalog_collections_rename", "/api/catalog/collections/<int:collection_id>", "PATCH"),
    ("api_catalog_collections_delete", "/api/catalog/collections/<int:collection_id>", "DELETE"),
    ("api_catalog_collections_item", "/api/catalog/collections/<int:collection_id>/items", "PUT"),
)


def register_real_routes(app, logger):
    """Ejecuta los helpers y handlers originales conservando sus decoradores."""
    source = SCRIPTS / "flask_server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    names = ROUTE_HELPERS + ROUTE_HANDLERS
    nodes = {node.name: node for node in tree.body
             if isinstance(node, ast.FunctionDef) and node.name in names}
    missing = set(names) - set(nodes)
    if missing:
        raise AssertionError(f"Faltan funciones reales de colecciones: {sorted(missing)}")
    namespace = {
        "app": app,
        "require_auth": require_auth,
        "g": g,
        "jsonify": jsonify,
        "request": request,
        "logger": logger,
    }
    module = ast.Module(body=[nodes[name] for name in names], type_ignores=[])
    exec(compile(module, str(source), "exec"), namespace)


class CollectionRoutes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.db = os.path.join(temp.name, "health_monitor.db")
        patches = (
            mock.patch.object(collections, "DB_PATH", self.db),
            mock.patch.multiple(auth_manager, CONFIG_DIR=root,
                                AUTH_CONFIG_FILE=root / "auth.json",
                                SETUP_CODE_FILE=root / "monitor-setup-code"),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        auth_manager._invalidate_revoked_cache()
        self.assertTrue(auth_manager.setup_auth("admin", PASSWORD)[0])

        self.logger = mock.MagicMock()
        app = Flask(__name__)
        register_real_routes(app, self.logger)
        self.client = app.test_client()

    def add_user(self, username, profile="operator"):
        self.assertTrue(auth_manager.create_user(username, OTHER, profile)[0])
        return auth_manager.generate_token(username)

    def api_token(self, username, scope):
        """A real API token of the account, with the same claims as the
        generate-api-token route of flask_auth_routes."""
        user = auth_manager.find_user(username)
        self.assertIsNotNone(user)
        now = datetime.datetime.now(datetime.timezone.utc)
        token = jwt.encode({
            "username": username,
            "uid": user["uid"],
            "token_name": f"{scope} api token",
            "exp": now + datetime.timedelta(days=365),
            "iat": now,
            "iss": auth_manager.JWT_ISSUER,
            "aud": auth_manager.JWT_AUDIENCE,
            "scope": scope,
        }, auth_manager._get_jwt_secret(), algorithm=auth_manager.JWT_ALGORITHM)
        self.assertEqual(auth_manager.verify_token_full(token), (username, scope))
        return token

    def call(self, method, path, token=None, **kwargs):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.client.open(path, method=method, headers=headers, **kwargs)

    def assert_single_auth_read(self, operation):
        """Ejecuta una operación y cuenta cualquier recarga de auth.json."""
        load_config = auth_manager.load_auth_config
        with mock.patch.object(auth_manager, "load_auth_config", wraps=load_config) as auth_load, \
                mock.patch.object(jwt_middleware, "load_auth_config", wraps=load_config) as request_load:
            result = operation()
        self.assertEqual(request_load.call_count, 1)
        self.assertEqual(auth_load.call_count, 0)
        return result

    def saved_id(self, token):
        listed = self.call("GET", "/api/catalog/collections", token)
        self.assertEqual(listed.status_code, 200, listed.json)
        return next(c["id"] for c in listed.json["collections"] if c["is_default"])

    def test_real_routes_keep_their_methods_and_auth_guard(self):
        app = self.client.application
        rules = {rule.endpoint: rule for rule in app.url_map.iter_rules()}
        expected = {endpoint for endpoint, _path, _method in ROUTE_CONTRACT}
        self.assertFalse(expected - set(rules), "Faltan rutas reales de colecciones")
        for endpoint, path, method in ROUTE_CONTRACT:
            with self.subTest(endpoint=endpoint):
                rule = rules[endpoint]
                self.assertEqual(rule.rule, path)
                self.assertEqual(rule.methods - {"HEAD", "OPTIONS"}, {method})
                view = app.view_functions[rule.endpoint]
                self.assertIsNotNone(getattr(view, "__wrapped__", None),
                                     f"{endpoint} ha perdido @require_auth")
                # Sin token, el guard real debe responder antes que el handler.
                sample = path.replace("<int:collection_id>", "1")
                self.assertEqual(self.call(method, sample).status_code, 401)

    def test_owner_comes_from_the_session_not_the_request(self):
        token = self.add_user("alice")
        alice_owner = auth_manager.account_owner_key("alice")
        created = self.call("POST", "/api/catalog/collections", token,
                            json={"name": "Work", "owner": "local:attacker",
                                  "user": "bob"})
        self.assertEqual(created.status_code, 201, created.json)
        self.assertEqual(collections.list_collections(alice_owner)[1]["name"], "Work")
        attacker = collections.list_collections("local:attacker")
        self.assertEqual([(c["name"], c["item_keys"]) for c in attacker], [("Saved", [])])
        # Query parameters do not change it either.
        listed = self.call("GET", "/api/catalog/collections?owner=local:attacker", token)
        self.assertEqual([c["name"] for c in listed.json["collections"]], ["Saved", "Work"])

    def test_a_recreated_account_cannot_see_or_change_the_previous_collections(self):
        first = self.add_user("alice")
        old_owner = auth_manager.account_owner_key("alice")
        work = self.call("POST", "/api/catalog/collections", first, json={"name": "Work"})
        self.assertEqual(work.status_code, 201, work.json)
        work_id = work.json["collection"]["id"]
        saved = self.call("GET", "/api/catalog/collections", first).json["collections"][0]
        added = self.call("PUT", f"/api/catalog/collections/{saved['id']}/items", first,
                          json={"item_key": "oci:jellyfin", "present": True})
        self.assertEqual(added.status_code, 200, added.json)
        self.assertEqual(collections.list_collections(old_owner)[0]["item_keys"],
                         ["oci:jellyfin"])

        self.assertTrue(auth_manager.delete_user("alice")[0])
        second = self.add_user("alice")
        new_owner = auth_manager.account_owner_key("alice")
        self.assertNotEqual(old_owner, new_owner)

        listed = self.call("GET", "/api/catalog/collections", second).json["collections"]
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed], [("Saved", [])])
        self.assertEqual(self.call("PATCH", f"/api/catalog/collections/{work_id}", second,
                                   json={"name": "Mine"}).status_code, 404)
        self.assertEqual(self.call("DELETE", f"/api/catalog/collections/{work_id}",
                                   second).status_code, 404)
        self.assertEqual(self.call("PUT", f"/api/catalog/collections/{work_id}/items", second,
                                   json={"item_key": "cs:plex", "present": True}).status_code, 404)
        # The old collection is still there for the old account key.
        self.assertEqual([c["name"] for c in collections.list_collections(old_owner)],
                         ["Saved", "Work"])

    def test_reset_with_another_username_isolates_collections_but_keeps_api_tokens(self):
        # A procede de la versión anterior: no tiene campo y su owner es local:<uid>.
        config = auth_manager.load_auth_config()
        config["users"][0].pop("collection_owner")
        self.assertTrue(auth_manager.save_auth_config(config))
        alice_token = auth_manager.generate_token("admin")
        alice = auth_manager.find_user("admin")
        self.assertNotIn("collection_owner", alice)
        alice_owner = auth_manager.account_owner_key("admin")
        self.assertEqual(alice_owner, collections.LOCAL_ACCOUNT_PREFIX + alice["uid"])
        api = self.api_token("admin", "full_admin")
        work = self.call("POST", "/api/catalog/collections", alice_token,
                         json={"name": "Work", "item_key": "cs:plex"})
        self.assertEqual(work.status_code, 201, work.json)
        work_id = work.json["collection"]["id"]
        saved_id = self.saved_id(alice_token)
        added = self.call("PUT", f"/api/catalog/collections/{saved_id}/items", alice_token,
                          json={"item_key": "oci:jellyfin", "present": True})
        self.assertEqual(added.status_code, 200, added.json)

        self.assertTrue(auth_manager.choose_access_mode("read_only")[0])
        previous = auth_manager.load_auth_config()[auth_manager.PREVIOUS_ADMIN]
        self.assertEqual(previous["username"], "admin")
        self.assertEqual(previous["collection_owner"], alice["uid"])
        self.assertTrue(auth_manager.setup_auth("bob", OTHER)[0])
        bob = auth_manager.find_user("bob")
        bob_token = auth_manager.generate_token("bob")
        bob_owner = auth_manager.account_owner_key("bob")
        # La continuidad del uid es solo para API; no comparte el owner.
        self.assertEqual(bob["uid"], alice["uid"])
        self.assertNotEqual(bob["collection_owner"], alice["uid"])
        self.assertNotEqual(bob_owner, alice_owner)
        self.assertEqual(auth_manager.verify_token_full(api), ("bob", "full_admin"))

        # Ni la sesión de B ni el token API transferido leen o modifican A.
        for label, token in (("bob", bob_token), ("api", api)):
            with self.subTest(account=label):
                listed = self.call("GET", "/api/catalog/collections", token)
                self.assertEqual(listed.status_code, 200, listed.json)
                self.assertEqual(
                    [(c["name"], c["item_keys"]) for c in listed.json["collections"]],
                    [("Saved", [])])
                for collection_id in (saved_id, work_id):
                    with self.subTest(account=label, collection_id=collection_id):
                        self.assertEqual(self.call(
                            "PATCH", f"/api/catalog/collections/{collection_id}", token,
                            json={"name": "Mine"}).status_code, 404)
                        self.assertEqual(self.call(
                            "DELETE", f"/api/catalog/collections/{collection_id}",
                            token).status_code, 404)
                        self.assertEqual(self.call(
                            "PUT", f"/api/catalog/collections/{collection_id}/items", token,
                            json={"item_key": "oci:stolen", "present": True}).status_code, 404)

        # Todos los intentos anteriores conservan íntegras las filas de A.
        preserved = collections.list_collections(alice_owner)
        self.assertEqual([(c["name"], c["item_keys"]) for c in preserved],
                         [("Saved", ["oci:jellyfin"]), ("Work", ["cs:plex"])])

    def test_reset_with_same_username_and_complete_snapshot_keeps_collections(self):
        token = auth_manager.generate_token("admin")
        owner = auth_manager.account_owner_key("admin")
        created = self.call("POST", "/api/catalog/collections", token,
                            json={"name": "Work", "item_key": "cs:plex"})
        self.assertEqual(created.status_code, 201, created.json)
        work_id = created.json["collection"]["id"]
        self.assertTrue(auth_manager.choose_access_mode("read_only")[0])
        previous = auth_manager.load_auth_config()[auth_manager.PREVIOUS_ADMIN]
        self.assertEqual(previous["username"], "admin")
        self.assertEqual(previous["collection_owner"], owner[len(collections.LOCAL_ACCOUNT_PREFIX):])

        self.assertTrue(auth_manager.setup_auth("admin", OTHER)[0])
        recreated = auth_manager.find_user("admin")
        self.assertEqual(recreated["collection_owner"], owner[len(collections.LOCAL_ACCOUNT_PREFIX):])
        listed = self.call("GET", "/api/catalog/collections",
                           auth_manager.generate_token("admin"))
        self.assertEqual(listed.status_code, 200, listed.json)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed.json["collections"]],
                         [("Saved", []), ("Work", ["cs:plex"])])
        renamed = self.call("PATCH", f"/api/catalog/collections/{work_id}",
                            auth_manager.generate_token("admin"), json={"name": "Office"})
        self.assertEqual(renamed.status_code, 200, renamed.json)

    def test_old_reset_snapshot_does_not_restore_the_collection_owner(self):
        token = auth_manager.generate_token("admin")
        old_owner = auth_manager.account_owner_key("admin")
        old_collection_owner = auth_manager.find_user("admin")["collection_owner"]
        created = self.call("POST", "/api/catalog/collections", token, json={"name": "Work"})
        self.assertEqual(created.status_code, 201, created.json)
        self.assertTrue(auth_manager.choose_access_mode("read_only")[0])
        config = auth_manager.load_auth_config()
        config[auth_manager.PREVIOUS_ADMIN].pop("username")
        config[auth_manager.PREVIOUS_ADMIN].pop("collection_owner")
        self.assertTrue(auth_manager.save_auth_config(config))

        # Un registro previo a esta corrección no acredita continuidad: fail closed.
        self.assertTrue(auth_manager.setup_auth("admin", OTHER)[0])
        recreated = auth_manager.find_user("admin")
        self.assertNotEqual(recreated["collection_owner"], old_collection_owner)
        listed = self.call("GET", "/api/catalog/collections",
                           auth_manager.generate_token("admin"))
        self.assertEqual(listed.status_code, 200, listed.json)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed.json["collections"]],
                         [("Saved", [])])
        self.assertEqual([c["name"] for c in collections.list_collections(old_owner)],
                         ["Saved", "Work"])

    def test_monitors_without_accounts_share_the_local_owner(self):
        auth_manager.choose_access_mode("open")
        created = self.call("POST", "/api/catalog/collections",
                            json={"name": "Shared", "owner": "local:other"})
        self.assertEqual(created.status_code, 201, created.json)
        self.assertEqual([c["name"] for c in collections.list_collections(collections.LOCAL_OWNER)],
                         ["Saved", "Shared"])
        listed = self.call("GET", "/api/catalog/collections").json["collections"]
        self.assertEqual([c["name"] for c in listed], ["Saved", "Shared"])

    def test_read_only_mode_reads_the_local_owner_but_cannot_change_it(self):
        auth_manager.choose_access_mode("read_only")
        listed = self.call("GET", "/api/catalog/collections")
        self.assertEqual(listed.status_code, 200)
        saved = next(c for c in listed.json["collections"] if c["is_default"])
        self.assertEqual(self.call("POST", "/api/catalog/collections",
                                   json={"name": "No"}).status_code, 403)
        self.assertEqual(self.call("PATCH", f"/api/catalog/collections/{saved['id']}",
                                   json={"name": "No"}).status_code, 403)
        self.assertEqual(self.call("DELETE", f"/api/catalog/collections/{saved['id']}").status_code, 403)
        self.assertEqual(self.call("PUT", f"/api/catalog/collections/{saved['id']}/items",
                                   json={"item_key": "oci:jellyfin", "present": True}).status_code, 403)
        self.assertEqual([c["name"] for c in collections.list_collections(collections.LOCAL_OWNER)],
                         ["Saved"])

    def test_observer_account_manages_its_own_collections(self):
        token = self.add_user("observer", "observer")
        saved = self.saved_id(token)
        created = self.call("POST", "/api/catalog/collections", token, json={"name": "Work"})
        self.assertEqual(created.status_code, 201, created.json)
        work_id = created.json["collection"]["id"]
        added = self.call("PUT", f"/api/catalog/collections/{work_id}/items", token,
                          json={"item_key": "oci:jellyfin", "present": True})
        self.assertEqual(added.status_code, 200, added.json)
        self.assertEqual(added.json["collection"]["item_keys"], ["oci:jellyfin"])
        renamed = self.call("PATCH", f"/api/catalog/collections/{work_id}", token,
                            json={"name": "Office"})
        self.assertEqual(renamed.status_code, 200, renamed.json)
        self.assertEqual(renamed.json["collection"]["name"], "Office")
        removed = self.call("DELETE", f"/api/catalog/collections/{work_id}", token)
        self.assertEqual(removed.status_code, 200, removed.json)
        remaining = self.call("GET", "/api/catalog/collections", token).json["collections"]
        self.assertEqual([c["id"] for c in remaining], [saved])

    def test_read_only_api_token_reads_its_collections_but_cannot_change_them(self):
        self.add_user("observer", "observer")
        owner = auth_manager.account_owner_key("observer")
        saved = collections.list_collections(owner)[0]
        work = collections.create_collection(owner, "Work")
        token = self.api_token("observer", "read_only")

        listed = self.call("GET", "/api/catalog/collections", token)
        self.assertEqual(listed.status_code, 200, listed.json)
        self.assertEqual([c["name"] for c in listed.json["collections"]], ["Saved", "Work"])
        self.assertEqual(self.call("POST", "/api/catalog/collections", token,
                                   json={"name": "No"}).status_code, 403)
        self.assertEqual(self.call("PATCH", f"/api/catalog/collections/{work['id']}", token,
                                   json={"name": "No"}).status_code, 403)
        self.assertEqual(self.call("DELETE", f"/api/catalog/collections/{work['id']}",
                                   token).status_code, 403)
        self.assertEqual(self.call("PUT", f"/api/catalog/collections/{saved['id']}/items", token,
                                   json={"item_key": "oci:jellyfin", "present": True}).status_code, 403)
        # Nothing changed: the collection keeps its name and the Saved stays empty.
        unchanged = collections.list_collections(owner)
        self.assertEqual([(c["name"], c["item_keys"]) for c in unchanged],
                         [("Saved", []), ("Work", [])])

    def test_full_admin_api_token_manages_the_collections_of_its_account(self):
        self.add_user("observer", "observer")
        token = self.api_token("observer", "full_admin")
        saved = self.saved_id(token)
        created = self.call("POST", "/api/catalog/collections", token, json={"name": "Work"})
        self.assertEqual(created.status_code, 201, created.json)
        work_id = created.json["collection"]["id"]
        added = self.call("PUT", f"/api/catalog/collections/{work_id}/items", token,
                          json={"item_key": "oci:jellyfin", "present": True})
        self.assertEqual(added.status_code, 200, added.json)
        renamed = self.call("PATCH", f"/api/catalog/collections/{work_id}", token,
                            json={"name": "Office"})
        self.assertEqual(renamed.status_code, 200, renamed.json)
        self.assertEqual(self.call("DELETE", f"/api/catalog/collections/{work_id}",
                                   token).status_code, 200)
        self.assertEqual([c["id"] for c in self.call("GET", "/api/catalog/collections",
                                                      token).json["collections"]], [saved])

    def test_creating_a_collection_with_an_item_is_atomic(self):
        token = self.add_user("alice")
        self.saved_id(token)
        with mock.patch.object(collections, "_insert_item",
                               side_effect=RuntimeError("disk I/O error")):
            failed = self.call("POST", "/api/catalog/collections", token,
                               json={"name": "Work", "item_key": "oci:jellyfin"})
        self.assertEqual(failed.status_code, 500)
        listed = self.call("GET", "/api/catalog/collections", token).json["collections"]
        self.assertEqual([c["name"] for c in listed], ["Saved"])
        # The same request succeeds once the failure is gone: no duplicate.
        created = self.call("POST", "/api/catalog/collections", token,
                            json={"name": "Work", "item_key": "oci:jellyfin"})
        self.assertEqual(created.status_code, 201, created.json)
        self.assertEqual(created.json["collection"]["item_keys"], ["oci:jellyfin"])
        listed = self.call("GET", "/api/catalog/collections", token).json["collections"]
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed],
                         [("Saved", []), ("Work", ["oci:jellyfin"])])

    def test_an_invalid_item_key_does_not_create_the_collection(self):
        token = self.add_user("alice")
        self.saved_id(token)
        refused = self.call("POST", "/api/catalog/collections", token,
                            json={"name": "Work", "item_key": "bad-key"})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json, {"error": "invalid_item"})
        listed = self.call("GET", "/api/catalog/collections", token).json["collections"]
        self.assertEqual([c["name"] for c in listed], ["Saved"])

    def test_collection_writes_require_a_json_object_body(self):
        token = self.add_user("alice")
        saved = self.saved_id(token)
        created = self.call("POST", "/api/catalog/collections", token, json={"name": "Work"})
        self.assertEqual(created.status_code, 201, created.json)
        work_id = created.json["collection"]["id"]
        endpoints = (
            ("POST", "/api/catalog/collections"),
            ("PATCH", f"/api/catalog/collections/{work_id}"),
            ("PUT", f"/api/catalog/collections/{saved}/items"),
        )
        invalid_bodies = (
            "[1, 2]", "[]", '"text"', "42", "true", "null", "{bad json", "",
        )
        for method, path in endpoints:
            for body in invalid_bodies:
                with self.subTest(method=method, path=path, body=body):
                    refused = self.call(method, path, token, data=body,
                                        content_type="application/json")
                    self.assertEqual(refused.status_code, 400, refused.get_data(as_text=True))
                    self.assertEqual(refused.json, {"error": "invalid_body"})
        listed = self.call("GET", "/api/catalog/collections", token).json["collections"]
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed],
                         [("Saved", []), ("Work", [])])

    def test_collection_writes_report_missing_fields(self):
        token = self.add_user("alice")
        saved = self.saved_id(token)
        created = self.call("POST", "/api/catalog/collections", token, json={"name": "Work"})
        self.assertEqual(created.status_code, 201, created.json)
        work_id = created.json["collection"]["id"]

        missing_name = self.call("POST", "/api/catalog/collections", token,
                                 json={"item_key": "oci:jellyfin"})
        self.assertEqual(missing_name.status_code, 400)
        self.assertEqual(missing_name.json, {"error": "invalid_name"})

        renamed = self.call("PATCH", f"/api/catalog/collections/{work_id}", token, json={})
        self.assertEqual(renamed.status_code, 400)
        self.assertEqual(renamed.json, {"error": "invalid_name"})

        missing_item = self.call("PUT", f"/api/catalog/collections/{saved}/items", token,
                                 json={"present": True})
        self.assertEqual(missing_item.status_code, 400)
        self.assertEqual(missing_item.json, {"error": "invalid_item"})

        # present is optional and defaults to true when omitted.
        added = self.call("PUT", f"/api/catalog/collections/{saved}/items", token,
                          json={"item_key": "oci:jellyfin"})
        self.assertEqual(added.status_code, 200, added.json)
        self.assertEqual(added.json["collection"]["item_keys"], ["oci:jellyfin"])

    def test_collection_limit_is_returned_as_an_error(self):
        token = self.add_user("alice")
        self.saved_id(token)
        with mock.patch.object(collections, "MAX_COLLECTIONS_PER_OWNER", 2):
            first = self.call("POST", "/api/catalog/collections", token, json={"name": "Work"})
            self.assertEqual(first.status_code, 201, first.json)
            refused = self.call("POST", "/api/catalog/collections", token, json={"name": "Home"})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json, {"error": "too_many_collections"})
        listed = self.call("GET", "/api/catalog/collections", token).json["collections"]
        self.assertEqual([c["name"] for c in listed], ["Saved", "Work"])

    def test_collection_item_limit_is_returned_as_an_error(self):
        token = self.add_user("alice")
        saved = self.saved_id(token)
        with mock.patch.object(collections, "MAX_ITEMS_PER_COLLECTION", 2):
            for key in ("oci:jellyfin", "cs:plex"):
                added = self.call("PUT", f"/api/catalog/collections/{saved}/items", token,
                                  json={"item_key": key, "present": True})
                self.assertEqual(added.status_code, 200, added.json)
            refused = self.call("PUT", f"/api/catalog/collections/{saved}/items", token,
                                json={"item_key": "pmx:one-more", "present": True})
            # Removing an entry is still allowed when the collection is full.
            removed = self.call("PUT", f"/api/catalog/collections/{saved}/items", token,
                                json={"item_key": "oci:jellyfin", "present": False})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json, {"error": "too_many_items"})
        self.assertEqual(removed.status_code, 200, removed.json)
        self.assertEqual(removed.json["collection"]["item_keys"], ["cs:plex"])
        listed = self.call("GET", "/api/catalog/collections", token).json["collections"]
        self.assertEqual(listed[0]["item_keys"], ["cs:plex"])

    def test_unexpected_errors_are_logged_and_not_exposed_in_the_response(self):
        token = self.add_user("alice")
        saved = self.saved_id(token)
        secret = "internal failure at /srv/private/health_monitor.db"
        endpoints = (
            ("GET", "/api/catalog/collections", None, "list_collections"),
            ("POST", "/api/catalog/collections", {"name": "Work"}, "create_collection"),
            ("PATCH", f"/api/catalog/collections/{saved}", {"name": "Work"}, "rename_collection"),
            ("DELETE", f"/api/catalog/collections/{saved}", None, "delete_collection"),
            ("PUT", f"/api/catalog/collections/{saved}/items",
             {"item_key": "oci:jellyfin", "present": True}, "set_item"),
        )
        for method, path, body, function in endpoints:
            with self.subTest(method=method, path=path), \
                    mock.patch.object(collections, function,
                                      side_effect=RuntimeError(secret)):
                self.logger.reset_mock()
                kwargs = {"json": body} if body is not None else {}
                response = self.call(method, path, token, **kwargs)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json, {"error": "internal_error"})
                self.assertNotIn(secret, response.get_data(as_text=True))
                self.logger.exception.assert_called_once()

    def test_identity_carries_the_verified_scope_of_the_token(self):
        self.add_user("observer", "observer")
        for scope in ("read_only", "full_admin"):
            token = self.api_token("observer", scope)
            with self.subTest(scope=scope), \
                    self.client.application.test_request_context(
                        headers={"Authorization": f"Bearer {token}"}):
                mode, identity, error = jwt_middleware.request_identity()
                self.assertIsNone(error)
                self.assertEqual((mode, identity["scope"]), ("password", scope))
        auth_manager.choose_access_mode("read_only")
        with self.client.application.test_request_context():
            mode, identity, error = jwt_middleware.request_identity()
            self.assertIsNone(error)
            self.assertEqual((mode, identity["username"], identity["scope"]),
                             ("read_only", None, None))

    def test_profile_and_owner_resolve_the_user_verified_by_uid(self):
        secret = "s" * 64
        config = {
            "enabled": True,
            "jwt_secret": secret,
            "users": [
                {"uid": "uid-first", "username": "alice", "profile": "observer"},
                {"uid": "uid-verified", "username": "bob", "profile": "admin"},
            ],
        }
        self.assertIs(auth_manager._validate_auth_config(config), config)
        token = jwt.encode({
            # Este nombre no existe: solo el uid puede identificar la cuenta.
            "username": "payload-ignored",
            "uid": "uid-verified",
            "token_name": "verified by uid",
            "scope": "full_admin",
            "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1),
            "iat": datetime.datetime.now(datetime.timezone.utc),
            "iss": auth_manager.JWT_ISSUER,
            "aud": auth_manager.JWT_AUDIENCE,
        }, secret, algorithm=auth_manager.JWT_ALGORITHM)
        with mock.patch.object(auth_manager, "load_auth_config", return_value=config), \
                mock.patch.object(jwt_middleware, "load_auth_config", return_value=config), \
                mock.patch.object(auth_manager, "find_user",
                                  side_effect=AssertionError("looked up the user by name")):
            with self.client.application.test_request_context(
                    headers={"Authorization": f"Bearer {token}"}):
                mode, identity, error = jwt_middleware.request_identity()
            self.assertIsNone(error)
            self.assertEqual((mode, identity["username"], identity["profile"]),
                             ("password", "bob", "admin"))
            self.assertEqual(identity["owner"], collections.LOCAL_ACCOUNT_PREFIX + "uid-verified")

    def test_local_jwt_reuses_auth_config_for_validation_profile_and_owner(self):
        token = self.add_user("alice")
        # La validación, el perfil y el owner reutilizan la instantánea inicial.
        response = self.assert_single_auth_read(
            lambda: self.call("GET", "/api/catalog/collections", token))

        self.assertEqual(response.status_code, 200)

    def test_pve_ticket_reuses_auth_config_for_validation_and_profile(self):
        self.assertTrue(auth_manager.set_pve_auth(True)[0])
        self.assertTrue(auth_manager.set_pve_rules([
            {"kind": "user", "name": "root@pam", "profile": "operator"},
        ])[0])
        ticket = "PVE:root@pam:6AF78F9D::c2lnbmF0dXJl"

        def identify():
            with self.client.application.test_request_context(
                    headers={"Authorization": f"Bearer {ticket}"}):
                return jwt_middleware.request_identity()

        with mock.patch.object(pve_auth, "is_ticket", return_value=True), \
                mock.patch.object(pve_auth, "validate", return_value=("root@pam", "full_admin")):
            mode, identity, error = self.assert_single_auth_read(identify)

        self.assertIsNone(error)
        self.assertEqual(mode, "password")
        self.assertEqual(identity["profile"], "operator")
        self.assertEqual(identity["owner"], collections.PROXMOX_ACCOUNT_PREFIX + "root@pam")

    def test_plugin_token_reuses_auth_config_for_token_listing(self):
        with mock.patch.object(plugin_access, "monitor_url", return_value="http://127.0.0.1:8008"):
            access = plugin_access.grant("proxdnx", "admin")
        response = self.assert_single_auth_read(
            lambda: self.call("GET", "/api/catalog/collections", access["monitor_token"]))

        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
