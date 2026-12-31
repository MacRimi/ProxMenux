"""Real collection routes and the stable owner of the session.

Loads the handlers and their decorators of flask_server by AST, without
importing the whole server. Uses the real auth_manager and database in
temporary files: the owner always comes from the verified session, never
from the request body or query parameters.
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
    "api_catalog_install_later",
    "api_catalog_queue_history",
    "api_catalog_queue_startup",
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
    """Run the original helpers and handlers while keeping their decorators."""
    source = SCRIPTS / "flask_server.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    names = ROUTE_HELPERS + ROUTE_HANDLERS
    nodes = {node.name: node for node in tree.body
             if isinstance(node, ast.FunctionDef) and node.name in names}
    missing = set(names) - set(nodes)
    if missing:
        raise AssertionError(f"Missing real collection functions: {sorted(missing)}")
    namespace = {
        "app": app,
        "require_auth": require_auth,
        "g": g,
        "jsonify": jsonify,
        "request": request,
        "logger": logger,
        "catalog_collections": collections,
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

    def local_owner(self, username):
        user = auth_manager.find_user(username)
        self.assertIsNotNone(user)
        return "local:" + user["uid"]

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

    def saved_id(self, token):
        listed = self.call("GET", "/api/catalog/collections", token)
        self.assertEqual(listed.status_code, 200, listed.json)
        return next(c["id"] for c in listed.json["collections"] if c["is_default"])

    def test_real_routes_keep_their_methods_and_auth_guard(self):
        app = self.client.application
        rules = {rule.endpoint: rule for rule in app.url_map.iter_rules()}
        expected = {endpoint for endpoint, _path, _method in ROUTE_CONTRACT}
        self.assertFalse(expected - set(rules), "Missing real collection routes")
        for endpoint, path, method in ROUTE_CONTRACT:
            with self.subTest(endpoint=endpoint):
                rule = rules[endpoint]
                self.assertEqual(rule.rule, path)
                self.assertEqual(rule.methods - {"HEAD", "OPTIONS"}, {method})
                view = app.view_functions[rule.endpoint]
                self.assertIsNotNone(getattr(view, "__wrapped__", None),
                                     f"{endpoint} lost @require_auth")
                # Without a token, the real guard must answer before the handler.
                sample = path.replace("<int:collection_id>", "1")
                self.assertEqual(self.call(method, sample).status_code, 401)

    def test_startup_preferences_are_explicit_private_and_reversible(self):
        import catalog_queue_history as log
        alice, bob = self.add_user("alice"), self.add_user("bob")
        path = "/api/catalog/collections/queue-startup"
        default = {"onboot": None, "watchdog": None}
        saved = {"onboot": False, "watchdog": True}
        body = {"startup": saved, "previous": default}
        def put(token, payload):
            return self.call("PUT", path, token, json=payload)

        self.assertEqual(self.call("GET", path).status_code, 401)
        self.assertEqual(put(self.add_user("reader", "observer"), body).status_code, 403)
        self.assertEqual(put(self.api_token("admin", "read_only"), body).status_code, 403)
        for invalid in [dict(body, owner="other"), dict(body, previous={}), {"startup": saved},
                        dict(body, startup=dict(saved, password="private")),
                        dict(body, startup=dict(saved, onboot=0)), dict(body, startup={"watchdog": True}),
                        dict(body, previous=dict(saved, watchdog="false"))]:
            response = put(alice, invalid)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("private", response.get_data(as_text=True))
        self.assertEqual(self.call("GET", path, alice).json["startup"], default)
        for _ in range(2):
            response = put(alice, body)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json["startup"], saved)
        self.assertEqual(self.call("GET", path, bob).json["startup"], default)
        self.assertEqual(self.call("GET", path, alice).json["startup"], saved)
        self.assertEqual(put(alice, {"previous": default, "startup": default}).status_code, 409)
        batch = "custom:a,unattended:b"
        owner = self.local_owner("alice")
        self.assertEqual(log.startup_batch(owner, batch), "startup:01," + batch)
        self.assertEqual(log.startup_batch(owner, "custom:b"), "custom:b")
        self.assertEqual(log.startup_batch(self.local_owner("bob"), batch), batch)
        self.assertEqual(log.startup_batch(collections.LOCAL_OWNER, batch), batch)
        with self.assertRaises(collections.CollectionError):
            log.startup(collections.LOCAL_OWNER, body)
        self.assertEqual(put(alice, {"previous": saved, "startup": default}).status_code, 200)
        self.assertEqual(log.startup_batch(owner, batch), batch)
        with collections._connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_queue_startup").fetchone()[0], 0)

    def test_profiles_are_bound_to_live_unattended_rows_and_reused_by_app(self):
        import catalog_queue_history as log
        alice, bob = self.add_user("alice"), self.add_user("bob")
        owner = self.local_owner("alice")
        path = "/api/catalog/collections/queue-startup?entry="
        clear = dict.fromkeys(("onboot", "watchdog", "cores", "memory_mb"))
        saved = dict(clear, onboot=False, memory_mb=768, cores=2)
        payload = {"startup": saved, "previous": clear}
        batch = "unattended:a,custom:b,unattended:c"

        def add(mode, key):
            with collections._connection() as db:
                return str(db.execute("INSERT INTO catalog_install_later(owner, mode, item_key) VALUES (?, ?, ?)",
                                      (owner, mode, key)).lastrowid)

        entry = add("unattended", "oci:a")
        custom = add("custom", "oci:b")
        self.assertEqual(self.call("GET", path + entry, bob).status_code, 409)
        self.assertEqual(self.call("PUT", path + custom, alice, json=payload).status_code, 409)
        for key in ("", "0", "1&entry=2", "-1", "1&owner=alice", "9" * 24):
            self.assertEqual(self.call("GET", path + key, alice).status_code, 400)
        for bad in (dict(saved, cores=True), dict(saved, memory_mb=0), dict(saved, password="private"),
                    dict(saved, watchdog=0), dict(saved, cores=1.5), dict(saved, memory_mb=1048577)):
            self.assertEqual(self.call("PUT", path + entry, alice, json=dict(payload, startup=bad)).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.call("PUT", path + entry, alice, json=payload).json["startup"], saved)
        self.assertEqual(self.call("PUT", path + entry, alice, json=dict(payload, startup=clear)).status_code, 409)
        self.assertEqual(log.startup_batch(owner, batch), "unattended:a:0:-:2:768,custom:b,unattended:c")
        self.assertEqual(log.startup_batch(owner, "custom:a"), "custom:a")
        self.assertEqual(log.startup_batch(self.local_owner("bob"), batch), batch)
        collections.update_install_queue(owner, {"remove": int(entry)})
        new = add("unattended", "oci:a")
        reset = {"startup": clear, "previous": saved}
        self.assertEqual(self.call("PUT", path + entry, alice, json=reset).status_code, 409)
        self.assertEqual(self.call("GET", path + new, alice).json["startup"], saved)
        self.assertEqual(self.call("PUT", path + new, alice, json=reset).json["startup"], clear)
        self.assertEqual(log.startup_batch(owner, batch), batch)
        self.assertEqual(self.call("PUT", path + new, alice, json=payload).status_code, 200)
        self.assertTrue(auth_manager.delete_user("alice")[0])
        replacement = self.add_user("alice")
        self.assertNotEqual(owner, self.local_owner("alice"))
        self.assertEqual(self.call("GET", path + new, replacement).status_code, 409)
        self.assertEqual(log.startup_batch(self.local_owner("alice"), batch), batch)

    def test_terminal_ticket_keeps_the_account_key_only_on_the_server(self):
        import secrets
        import threading
        import time
        from test_access_modes import functions
        tickets = functions(SCRIPTS / "flask_terminal_routes.py", "_TERMINAL_TICKETS",
                            "_TICKETS_LOCK", "_TICKET_TTL", "_TICKET_MAX_INFLIGHT",
                            "_issue_terminal_ticket", "_take_terminal_ticket", "_ws_granted",
                            "issue_terminal_ticket_route", g=g, request=request,
                            threading=threading, time=time, secrets=secrets, jsonify=jsonify, os=os,
                            permissions=auth_manager.permissions)
        self.add_user("alice")
        with self.client.application.test_request_context("/ticket", method="POST",
                                                          json={"owner": "bob"}):
            g.identity = {"permissions": {"execute"}, "username": "alice"}
            payload = tickets["issue_terminal_ticket_route"]().json
            self.assertNotIn("owner", payload)
        with self.client.application.test_request_context("/ws?ticket=" + payload["ticket"]):
            self.assertEqual(tickets["_ws_granted"](account=True), ({"execute"}, self.local_owner("alice")))
            self.assertIsNone(tickets["_ws_granted"](account=True))

    def test_history_pause_requires_current_owner_and_running_item(self):
        import catalog_queue_history as log
        alice, bob = self.add_user("alice"), self.add_user("bob")
        path = "/api/catalog/collections/queue-history"
        owner = self.local_owner("alice")
        with collections._connection() as db:
            db.execute("INSERT INTO catalog_install_later(owner, item_key) VALUES (?, 'oci:test')", (owner,))
        entries = log.queue_snapshot(owner, "custom:test")
        step = log._begin(owner, entries)
        pause = {"id": step, "paused": True}
        self.assertEqual(self.call("GET", path).status_code, 401)
        self.assertEqual(self.call("GET", path, self.add_user("reader", "observer")).status_code, 403)
        self.assertEqual(self.call("PUT", path, self.api_token("admin", "read_only"), json=pause).status_code, 403)
        self.assertEqual(self.call("GET", path, bob).json["history"], [])
        self.assertEqual(self.call("PUT", path, bob, json=pause).status_code, 409)
        for invalid in [dict(pause, owner=owner), dict(pause, paused=1), dict(pause, id=True)]:
            self.assertEqual(self.call("PUT", path, alice, json=invalid).status_code, 400)
        for _ in range(2):
            response = self.call("PUT", path, alice, json=pause)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json["history"][0]["paused"], 1)
        resume = dict(pause, paused=False)
        self.assertEqual(self.call("PUT", path, alice, json=resume).status_code, 409)
        with mock.patch.object(log, "_INSTANCE", "next-process"):
            row = self.call("GET", path, alice).json["history"][0]
            self.assertEqual(row["result"], "interrupted")
            self.assertNotIn("owner", row)
            self.assertNotIn("instance", row)
            self.assertIsNone(log._begin(owner, entries))
            self.assertEqual(self.call("PUT", path, alice, json=resume).status_code, 200)
            self.assertIsNotNone(log._begin(owner, entries))
            self.assertEqual(self.call("PUT", path, alice, json=pause).status_code, 409)

    def test_install_later_belongs_to_the_account_and_only_removes_confirmed_installs(self):
        alice = self.add_user("alice")
        bob = self.add_user("bob")
        path = "/api/catalog/collections/install-later"
        states = {}

        def plan(keys):
            return {"items": [{"key": key, "status": states.get(key, "needs_input"),
                               "queue_modes": ["custom"]} for key in keys]}

        def put(token, **payload):
            return self.call("PUT", path, token, json=payload)

        with mock.patch("catalog_tab.oci_install_plan", side_effect=plan) as inspect:
            self.assertEqual(self.call("GET", path).status_code, 401)
            self.assertEqual(put(self.add_user("watcher", "observer"), check=True).status_code, 403)
            self.assertEqual(put(self.api_token("admin", "read_only"), add="oci:test").status_code, 403)
            for invalid in [{"add": "cs:foo"}, {"add": ["oci:foo"]}, {"remove": True},
                            {"add": "oci:test", "owner": "local:attacker"}, {"check": 1}]:
                self.assertEqual(put(alice, **invalid).status_code, 400)
            inspect.assert_not_called()
            first = put(alice, add="oci:a").json["entries"]
            self.assertEqual(first, put(alice, add="oci:a").json["entries"])
            self.assertEqual(put(bob, remove=first[0]["id"]).json["entries"], [])
            queued = put(alice, add="oci:b").json["entries"]
            self.assertEqual([x["item_key"] for x in queued], ["oci:a", "oci:b"])
            self.assertEqual(self.call("GET", path, bob).json["entries"], [])
            states.update({"oci:c": "installed", "oci:d": "unavailable", "oci:e": "duplicate"})
            for key in states:
                self.assertEqual(put(alice, add=key).status_code, 409)
            states.update({"oci:a": "unavailable", "oci:b": "installed"})
            remaining = put(alice, check=True).json["entries"]
            self.assertEqual(remaining, [dict(first[0], status="unavailable")])
            states.clear()
            self.assertEqual(first, put(alice, check=True).json["entries"])
            inspect.side_effect = TimeoutError("private registry")
            failure = put(alice, check=True)
            self.assertEqual(failure.status_code, 503)
            self.assertNotIn("private registry", failure.get_data(as_text=True))
            self.assertEqual(self.call("GET", path, alice).json["entries"][0]["id"], first[0]["id"])
            self.assertEqual(put(alice, remove=first[0]["id"]).json["entries"], [])

    def test_queue_collection_selection_is_ordered_and_atomic(self):
        alice = self.add_user("alice")
        path = "/api/catalog/collections/install-later"
        states = {}

        def plan(keys):
            return {"items": [{"key": key, "status": states.get(key, "needs_input"),
                               "queue_modes": ["custom", "unattended"]} for key in keys]}

        def put(**payload):
            return self.call("PUT", path, alice, json=payload)

        with mock.patch("catalog_tab.oci_install_plan", side_effect=plan) as inspect:
            for invalid in [[], None, "oci:b", ["oci:b", "cs:a"], ["oci:b", {}],
                            ["oci:b", "oci:b"], ["oci:x"] * 51]:
                self.assertEqual(put(add_many=invalid).status_code, 400)
            inspect.assert_not_called()
            original = put(add="oci:a", mode="unattended").json["entries"]
            selection = ["oci:c", "oci:b"]
            for state in ("installed", "unavailable", "duplicate"):
                states["oci:b"] = state
                self.assertEqual(put(add_many=selection).status_code, 409)
                self.assertEqual(put(check=True).json["entries"], original)
            states.clear()
            self.assertEqual(put(add_many=["oci:x" + str(i) for i in range(50)]).json["error"],
                             "too_many_items")
            inspect.reset_mock()
            rows = put(add_many=selection).json["entries"]
            inspect.assert_called_once_with(["oci:a", "oci:c", "oci:b"])
            self.assertEqual(rows[:1], original)
            self.assertEqual([(r["item_key"], r["mode"]) for r in rows[1:]],
                             [("oci:c", "custom"), ("oci:b", "custom")])
            self.assertEqual(put(add_many=selection).json["entries"], rows)
            self.assertEqual(put(add_many=["oci:a", "oci:d"]).status_code, 409)
            self.assertEqual(put(check=True).json["entries"], rows)

    def test_unattended_collection_requires_support_for_the_whole_selection(self):
        alice = self.add_user("alice")
        path = "/api/catalog/collections/install-later"
        supported = {"oci:a": ["custom"], "oci:b": ["custom"], "oci:c": ["custom", "unattended"]}

        def put(**payload):
            return self.call("PUT", path, alice, json=payload)

        def plan(keys):
            return {"items": [{"key": key, "status": "needs_input", "queue_modes": supported[key]}
                              for key in keys]}

        batch = {"add_many": ["oci:c", "oci:b"], "mode": "unattended"}
        with mock.patch("catalog_tab.oci_install_plan", side_effect=plan) as inspect:
            for mode in ("", "auto", True, None, ["custom"]):
                self.assertEqual(put(add_many=["oci:a"], mode=mode).status_code, 400)
            inspect.assert_not_called()
            first = put(add_many=["oci:a"]).json["entries"]
            self.assertEqual(put(**batch).json["error"], "not_installable")
            self.assertEqual(put(check=True).json["entries"], first)
            supported["oci:b"].append("unattended")
            rows = put(**batch).json["entries"]
            self.assertEqual([(r["item_key"], r["mode"]) for r in rows],
                             [("oci:a", "custom"), ("oci:c", "unattended"), ("oci:b", "unattended")])
            self.assertEqual(put(**batch).json["entries"], rows)
            self.assertEqual(put(add_many=["oci:c"], mode="custom").json["error"], "queue_changed")
            self.assertEqual(put(check=True).json["entries"], rows)
            # Another tab queued only b. Its recipe no longer allows unattended installs.
            put(remove=rows[1]["id"])
            supported["oci:b"].remove("unattended")
            self.assertEqual(put(**batch).json["error"], "not_installable")
            self.assertEqual([r["item_key"] for r in put(check=True).json["entries"]], ["oci:a", "oci:b"])

    def test_queue_modes_persist_in_insertion_order_and_require_current_support(self):
        alice = self.add_user("alice")
        bob = self.add_user("bob")
        path = "/api/catalog/collections/install-later"
        supported = ["custom", "unattended"]

        def plan(keys):
            return {"items": [{"key": key, "status": "needs_input", "queue_modes": supported}
                              for key in keys]}

        def put(**payload):
            return self.call("PUT", path, alice, json=payload)

        with mock.patch("catalog_tab.oci_install_plan", side_effect=plan) as inspect:
            for mode in ("", "automatic", True, None, [], {}):
                self.assertEqual(put(add="oci:a", mode=mode).status_code, 400)
            self.assertEqual(put(check=True, mode="custom").status_code, 400)
            inspect.assert_not_called()
            for item, mode in zip("abcd", ["unattended", "custom"] * 2):
                response = put(add="oci:" + item, mode=mode)
                self.assertEqual(response.status_code, 200)
            rows = response.json["entries"]
            self.assertEqual([x["mode"] for x in rows], ["unattended", "custom"] * 2)
            # Another tab queued the app after this sheet showed both choices.
            for key, chosen in (("oci:a", "custom"), ("oci:b", "unattended")):
                with self.subTest(key=key):
                    inspect.reset_mock()
                    conflict = put(add=key, mode=chosen)
                    self.assertEqual(conflict.status_code, 409)
                    self.assertEqual(conflict.json["error"], "queue_changed")
                    inspect.assert_not_called()
            self.assertEqual(put(add="oci:a", mode="unattended").json["entries"], rows)
            self.assertEqual(put(add="oci:b", mode="custom").json["entries"], rows)
            self.assertEqual(put(add="oci:a").json["entries"], rows)
            self.assertEqual(self.call("GET", path, alice).json["entries"],
                             [{k: row[k] for k in ("id", "item_key", "mode")} for row in rows])
            self.assertEqual(self.call("PUT", path, bob, json={"add": "oci:a"}).json["entries"][0]["mode"],
                             "custom")
            other = self.call("PUT", path, bob, json={"add": "oci:c", "mode": "custom"})
            self.assertEqual([x["mode"] for x in other.json["entries"]], ["custom", "custom"])
            supported.remove("unattended")
            self.assertEqual(put(add="oci:e", mode="unattended").status_code, 409)
            checked = put(check=True).json["entries"]
            self.assertEqual([row["status"] for row in checked], ["unavailable", "needs_input"] * 2)
            supported.append("unattended")
            self.assertEqual(put(check=True).json["entries"], rows)
            supported.clear()
            self.assertEqual(put(add="oci:e").status_code, 409)
            inspect.side_effect = lambda keys: {"items": [{"key": key, "status": "needs_input"} for key in keys]}
            self.assertEqual(put(add="oci:e").status_code, 409)
            self.assertEqual([row["status"] for row in put(check=True).json["entries"]], ["unavailable"] * 4)

    def test_swap_only_current_neighbors_of_one_owner_and_mode(self):
        alice, bob = self.add_user("alice"), self.add_user("bob")
        path = "/api/catalog/collections/install-later"

        def put(**payload):
            return self.call("PUT", path, alice, json=payload)

        def plan(keys):
            return {"items": [{"key": k, "status": "needs_input",
                               "queue_modes": ["custom", "unattended"]} for k in keys]}

        with mock.patch("catalog_tab.oci_install_plan", side_effect=plan) as inspect:
            put(add="oci:a")
            put(add="oci:b", mode="unattended")
            rows = put(add_many=["oci:c", "oci:d"]).json["entries"]
            a, b, c, d = [row["id"] for row in rows]
            inspect.reset_mock()
            for pair in ([True, c], [c, c], [], "ac", [a], [a, b, c]):
                self.assertEqual(put(swap=pair).status_code, 400)
            for pair in ([a, b], [a, d], [c, a]):
                self.assertEqual(put(swap=pair).status_code, 409)
            self.assertEqual(self.call("PUT", path, bob, json={"swap": [a, c]}).status_code, 409)
            self.assertEqual(put(swap=[a, c]).status_code, 200)
            self.assertEqual(put(swap=[a, c]).status_code, 409)
            inspect.assert_not_called()
            self.assertEqual(put(check=True).json["entries"], [rows[i] for i in (2, 1, 0, 3)])
            put(remove=c)
            updated = put(add="oci:c").json["entries"]
            self.assertEqual([r["id"] for r in updated[:-1]], [b, a, d])
            self.assertGreater(updated[-1]["id"], d)
            self.assertEqual(put(swap=[c, a]).status_code, 409)

    def test_install_later_rejects_stale_refresh_and_preserves_a_re_added_entry(self):
        alice = self.add_user("alice")
        path = "/api/catalog/collections/install-later"
        owner = self.local_owner("alice")
        with mock.patch("catalog_tab.oci_install_plan") as inspect:
            ready = {"items": [{"key": "oci:demo", "status": "needs_input", "queue_modes": ["custom"]}]}
            inspect.return_value = ready
            old = collections.update_install_queue(owner, {"add": "oci:demo"})[0]

            def competing_request(keys):
                collections.update_install_queue(owner, {"remove": old["id"]})
                inspect.side_effect = None
                collections.update_install_queue(owner, {"add": "oci:demo"})
                return {"items": [{"key": "oci:demo", "status": "installed"}]}

            inspect.side_effect = competing_request
            result = self.call("PUT", path, alice, json={"check": True})
            self.assertEqual(result.status_code, 409)
            current = collections.install_queue(owner)
            self.assertNotEqual(current[0]["id"], old["id"])
            self.assertEqual(collections.update_install_queue(owner, {"remove": old["id"]}), current)

    def test_owner_comes_from_the_session_not_the_request(self):
        token = self.add_user("alice")
        alice_owner = self.local_owner("alice")
        self.assertEqual(auth_manager.account_owner_key("alice"), alice_owner)
        self.assertEqual(collections.owner_for("alice"), alice_owner)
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
        old_owner = self.local_owner("alice")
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
        new_owner = self.local_owner("alice")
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

    def test_reset_and_setup_with_another_username_keeps_the_uid_owner(self):
        token = auth_manager.generate_token("admin")
        admin = auth_manager.find_user("admin")
        owner = self.local_owner("admin")
        api = self.api_token("admin", "full_admin")
        work = self.call("POST", "/api/catalog/collections", token,
                         json={"name": "Work", "item_key": "cs:plex"})
        self.assertEqual(work.status_code, 201, work.json)
        work_id = work.json["collection"]["id"]
        saved_id = self.saved_id(token)
        added = self.call("PUT", f"/api/catalog/collections/{saved_id}/items", token,
                          json={"item_key": "oci:jellyfin", "present": True})
        self.assertEqual(added.status_code, 200, added.json)

        self.assertTrue(auth_manager.choose_access_mode("read_only")[0])
        previous = auth_manager.load_auth_config()[auth_manager.PREVIOUS_ADMIN]
        self.assertEqual(previous["uid"], admin["uid"])
        self.assertTrue(auth_manager.setup_auth("bob", OTHER)[0])
        bob = auth_manager.find_user("bob")
        bob_token = auth_manager.generate_token("bob")
        # The uid is kept for API tokens and owns the collections by uid.
        self.assertEqual(bob["uid"], admin["uid"])
        self.assertEqual(self.local_owner("bob"), owner)
        self.assertEqual(collections.owner_for("bob"), owner)
        self.assertEqual(auth_manager.verify_token_full(api), ("bob", "full_admin"))

        for label, active in (("bob", bob_token), ("api", api)):
            with self.subTest(account=label):
                listed = self.call("GET", "/api/catalog/collections", active)
                self.assertEqual(listed.status_code, 200, listed.json)
                self.assertEqual(
                    [(c["name"], c["item_keys"]) for c in listed.json["collections"]],
                    [("Saved", ["oci:jellyfin"]), ("Work", ["cs:plex"])])
        renamed = self.call("PATCH", f"/api/catalog/collections/{work_id}", bob_token,
                            json={"name": "Office"})
        self.assertEqual(renamed.status_code, 200, renamed.json)
        self.assertEqual(renamed.json["collection"]["name"], "Office")

    def test_reset_with_same_username_keeps_collections(self):
        token = auth_manager.generate_token("admin")
        admin = auth_manager.find_user("admin")
        owner = self.local_owner("admin")
        created = self.call("POST", "/api/catalog/collections", token,
                            json={"name": "Work", "item_key": "cs:plex"})
        self.assertEqual(created.status_code, 201, created.json)
        work_id = created.json["collection"]["id"]
        self.assertTrue(auth_manager.choose_access_mode("read_only")[0])
        previous = auth_manager.load_auth_config()[auth_manager.PREVIOUS_ADMIN]
        self.assertEqual(previous["uid"], admin["uid"])

        self.assertTrue(auth_manager.setup_auth("admin", OTHER)[0])
        recreated = auth_manager.find_user("admin")
        self.assertEqual(recreated["uid"], admin["uid"])
        self.assertEqual(self.local_owner("admin"), owner)
        token = auth_manager.generate_token("admin")
        listed = self.call("GET", "/api/catalog/collections", token)
        self.assertEqual(listed.status_code, 200, listed.json)
        self.assertEqual([(c["name"], c["item_keys"]) for c in listed.json["collections"]],
                         [("Saved", []), ("Work", ["cs:plex"])])
        renamed = self.call("PATCH", f"/api/catalog/collections/{work_id}",
                            token, json={"name": "Office"})
        self.assertEqual(renamed.status_code, 200, renamed.json)

    def test_monitors_without_accounts_share_the_local_owner(self):
        auth_manager.choose_access_mode("open")
        self.assertEqual(collections.owner_for(None), "local")
        created = self.call("POST", "/api/catalog/collections",
                            json={"name": "Shared", "owner": "local:other"})
        self.assertEqual(created.status_code, 201, created.json)
        self.assertEqual([c["name"] for c in collections.list_collections("local")],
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
        self.assertEqual([c["name"] for c in collections.list_collections("local")],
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
        owner = self.local_owner("observer")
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
        token = jwt.encode({
            # This name does not exist: only the uid can identify the account.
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
                mock.patch.object(jwt_middleware, "load_auth_config", return_value=config):
            with self.client.application.test_request_context(
                    headers={"Authorization": f"Bearer {token}"}):
                mode, identity, error = jwt_middleware.request_identity()
            self.assertIsNone(error)
            self.assertEqual((mode, identity["username"], identity["profile"],
                              identity["scope"]),
                             ("password", "bob", "admin", "full_admin"))
            self.assertEqual(collections.owner_for(identity), "local:uid-verified")


if __name__ == "__main__":
    unittest.main()
