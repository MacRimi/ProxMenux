"""What each profile can do, route by route.

Every protected route of the Monitor needs one permission (permissions.py).
The routes are read from the modules as written, so a new one that is not
listed fails here; profiles are then applied through the real decorators and
the single-use tickets of the WebSockets and downloads."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from flask import Flask, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import auth_manager  # noqa: E402
import permissions  # noqa: E402
from jwt_middleware import require_auth, require_admin_scope, require_admin_or_ticket  # noqa: E402
from test_access_modes import functions, PASSWORD  # noqa: E402

DECORATORS = {"require_auth", "require_admin_scope", "require_admin_or_ticket"}
ROUTE_CALLS = {"route": None, "get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH"}


def protected_routes():
    """(rule, method, decorator) of every route a decorator protects."""
    found = []
    for path in sorted(SCRIPTS.glob("flask_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prefix = ""
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Blueprint"):
                for keyword in node.keywords:
                    if keyword.arg == "url_prefix":
                        prefix = keyword.value.value
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            names = {d.id for d in node.decorator_list if isinstance(d, ast.Name)} & DECORATORS
            for decorator in node.decorator_list:
                if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                        and decorator.func.attr in ROUTE_CALLS and decorator.args):
                    continue
                if getattr(decorator.func.value, "id", "") == "sock":
                    continue
                methods = [ROUTE_CALLS[decorator.func.attr] or "GET"]
                for keyword in decorator.keywords:
                    if keyword.arg == "methods":
                        methods = [element.value for element in keyword.value.elts]
                for method in methods:
                    for name in names:
                        found.append((prefix + decorator.args[0].value, method, name))
    return found


class RouteClassification(unittest.TestCase):
    routes = protected_routes()

    def test_the_inventory_finds_the_routes(self):
        self.assertGreater(len(self.routes), 300)

    def test_every_protected_route_is_listed(self):
        unlisted = sorted({(method, rule) for rule, method, _ in self.routes
                           if permissions.classify(rule, method) is None})
        self.assertEqual(unlisted, [], "add these routes to permissions.py")

    def test_nothing_protected_today_is_left_to_observers(self):
        # Changing state, or reading behind require_admin_scope, was never
        # for read-only access: it never needs only `view`.
        loose = sorted({(method, rule) for rule, method, decorator in self.routes
                        if (method != "GET" or decorator != "require_auth")
                        and permissions.classify(rule, method) == "view"})
        self.assertEqual(loose, [])

    def test_every_reading_belongs_to_areas(self):
        unlisted = sorted({rule for rule, method, _ in self.routes
                           if method == "GET" and permissions.classify(rule, method) == "view"
                           and permissions.read_areas(rule) is None})
        self.assertEqual(unlisted, [], "add these readings to _AREA in permissions.py")
        for areas in permissions._AREA.values():
            self.assertTrue(set(areas) <= set(permissions.AREAS), areas)

    def test_some_readings_and_their_areas(self):
        for rule, areas in (("/api/vms", {"general", "guests", "apps"}),
                            ("/api/vms/<int:vmid>/backups", {"guests"}),
                            ("/api/oci/oci-gateway", {"apps", "menux"}),
                            ("/api/host-backups/jobs", {"backup"}),
                            ("/api/storage/summary", {"general"}),
                            ("/api/storage/smart/<disk_name>", {"node", "datastores"}),
                            ("/api/node/metrics", {"general", "node"}),
                            ("/api/catalog/collections", {"menux"}),
                            ("/api/health/details", set()),
                            ("/api/auth/profile", set())):
            with self.subTest(rule=rule):
                self.assertEqual(set(permissions.read_areas(rule)), areas)
        self.assertEqual(permissions.required("/api/audit/runs", "GET"), "admin")

    def test_a_backup_server_offers_only_its_own_pages(self):
        # A custom profile on a Proxmox Backup Server chooses among its pages
        # and the actions that do something there; Proxmox VE keeps its own.
        self.assertEqual(permissions.custom_choices(True),
                         (["general", "datastores", "tasks", "node", "logs"], ["execute", "update", "terminal"]))
        areas, actions = permissions.custom_choices(False)
        self.assertNotIn("datastores", areas)
        self.assertNotIn("tasks", areas)
        self.assertIn("guests", areas)
        self.assertIn("guests", actions)

    def test_backup_server_pages_follow_their_areas(self):
        # Datastores reads the status of the server and its disks; Tasks only
        # the status. A profile with one of them reads only what it shows.
        tasks_only = {"view", "area.tasks"}
        for rule, needed in (("/api/pbs/status", {"general", "backup", "datastores", "tasks"}),
                             ("/api/pbs/servers", {"backup", "datastores", "tasks"}),
                             ("/api/storage", {"node", "datastores"}),
                             ("/api/disk/<disk_name>/observations", {"node", "datastores"}),
                             ("/api/mounts", {"node", "datastores"})):
            with self.subTest(rule=rule):
                self.assertEqual(set(permissions.read_areas(rule)), needed)
        self.assertTrue(permissions.allows(tasks_only, "view", areas=permissions.read_areas("/api/pbs/status")))
        self.assertFalse(permissions.allows(tasks_only, "view", areas=permissions.read_areas("/api/storage")))

    def test_every_listed_rule_names_a_route(self):
        rules = {rule for rule, _, _ in self.routes}
        stale = [rule for rule in permissions._READING if rule not in rules]
        stale += [prefix for prefix in (*permissions._ACTION, *permissions._AREA)
                  if not any(rule == prefix or rule.startswith(prefix) for rule in rules)]
        self.assertEqual(stale, [])

    def test_some_routes_and_what_they_need(self):
        for rule, method, need in (
                ("/api/vms/<int:vmid>", "GET", "view"),
                ("/api/vms/<int:vmid>/control", "POST", "guests"),
                ("/api/vms/<int:vmid>/disable-removal-protection", "POST", "admin"),
                ("/api/vms/<int:vmid>/backup", "POST", "backup"),
                ("/api/vms/<int:vmid>/backups/delete", "POST", "backup"),
                ("/api/vms/<int:vmid>/bulk-update/plan", "POST", "update"),
                ("/api/lxc/<int:vmid>/oci-update-protection", "PUT", "update"),
                ("/api/oci/installed/<app_id>/update", "POST", "update"),
                ("/api/oci/installed/<app_id>/update-auth-key", "POST", "admin"),
                ("/api/oci/installed/<app_id>/adopt", "POST", "guests"),
                ("/api/oci/deploy", "POST", "execute"),
                ("/api/oci/oci-gateway", "GET", "view"),
                ("/api/oci/oci-gateway/<int:vmid>/connect", "POST", "admin"),
                ("/api/oci/oci-gateway/<int:vmid>/update-auth-key", "POST", "admin"),
                ("/api/oci/oci-gateway/<int:vmid>/apply-settings", "POST", "admin"),
                ("/api/host-backups/pbs-encryption/download-keyfile", "GET", "admin"),
                ("/api/host-backups/archives/<path:archive_id>/download", "GET", "admin"),
                ("/api/host-backups/remote-archives/export/<task_id>/download", "GET", "admin"),
                ("/api/host-backups/remote-archives/export", "POST", "admin"),
                ("/api/host-backups/remote-archives/export/<task_id>", "GET", "view"),
                ("/api/host-backups/archives/<path:archive_id>", "DELETE", "backup"),
                ("/api/host-backups/manual-run", "POST", "backup"),
                ("/api/host-backups/restore/prepare", "POST", "admin"),
                ("/api/host-backups/restore/cleanup", "POST", "admin"),
                ("/api/host-backups/archives/<path:archive_id>/preflight", "POST", "admin"),
                ("/api/host-backups/archives/<path:archive_id>/prepare-restore", "POST", "admin"),
                ("/api/host-backups/restore/status", "GET", "view"),
                ("/api/host-backups/restore/dismiss", "POST", "backup"),
                ("/api/notifications/settings", "GET", "admin"),
                ("/api/system/power/reboot", "POST", "admin"),
                ("/api/auth/profile", "PUT", permissions.SELF),
                ("/api/catalog/collections", "GET", "view"),
                ("/api/catalog/collections/install-later", "GET", "view"),
                ("/api/catalog/collections/install-later", "PUT", permissions.SELF),
                ("/api/catalog/collections", "POST", permissions.SELF),
                ("/api/catalog/collections/<int:collection_id>", "PATCH", permissions.SELF),
                ("/api/catalog/collections/<int:collection_id>", "DELETE", permissions.SELF),
                ("/api/catalog/collections/<int:collection_id>/items", "PUT", permissions.SELF),
                ("/api/terminal/ticket", "POST", permissions.TICKET),
                ("/api/not-a-route", "POST", "admin")):
            with self.subTest(rule=rule, method=method):
                self.assertEqual(permissions.required(rule, method), need)


class Profiles(unittest.TestCase):
    def test_the_fixed_profiles(self):
        actions = set(permissions.ACTIONS)
        seen = {"view"} | {"area." + area for area in permissions.AREAS}
        self.assertEqual(permissions.permissions_of("admin"), seen | actions)
        self.assertEqual(permissions.permissions_of("observer"), seen)
        self.assertEqual(permissions.permissions_of("operator"), seen | actions - {"admin"})
        self.assertEqual(permissions.permissions_of("operator_no_terminal"),
                         seen | actions - {"admin", "terminal"})
        self.assertEqual(permissions.permissions_of("unknown"), set())

    def test_a_custom_profile_is_its_areas_and_actions_never_administering(self):
        profile = permissions.custom_profile(["backup", "general", "nowhere"], ["backup", "admin", "terminal"])
        self.assertEqual(profile, "custom:general,backup:backup,terminal")
        self.assertEqual(permissions.permissions_of(profile),
                         {"view", "area.general", "area.backup", "backup", "terminal"})
        self.assertIsNone(permissions.custom_profile([], ["backup"]))  # nothing to see
        self.assertEqual(permissions.permissions_of("custom:nowhere:"), set())
        seen = permissions.permissions_of("custom:backup:")
        self.assertTrue(permissions.allows(seen, "view", areas=("backup", "logs")))
        self.assertFalse(permissions.allows(seen, "view", areas=("guests",)))
        self.assertTrue(permissions.allows(seen, "view", areas=permissions.BASE))

    def test_special_needs(self):
        operator = permissions.permissions_of("operator_no_terminal")
        observer = permissions.permissions_of("observer")
        self.assertTrue(permissions.allows(operator, permissions.TICKET))
        self.assertFalse(permissions.allows(observer, permissions.TICKET))
        self.assertTrue(permissions.allows(observer, permissions.SELF, signed_in=True))
        self.assertTrue(permissions.allows(observer, permissions.SELF, signed_in=True,
                                           scope="full_admin"))
        self.assertFalse(permissions.allows(observer, permissions.SELF, signed_in=True,
                                            scope="read_only"))
        self.assertFalse(permissions.allows(observer, permissions.SELF))  # read-only mode: no account
        admin = permissions.permissions_of("admin")
        self.assertTrue(permissions.allows(admin, permissions.SELF))
        self.assertFalse(permissions.allows(admin, permissions.SELF, scope="read_only"))


class Enforcement(unittest.TestCase):
    """A signed-in session with each profile, through the real decorators."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        patch = mock.patch.multiple(auth_manager, CONFIG_DIR=root, AUTH_CONFIG_FILE=root / "auth.json",
                                    SETUP_CODE_FILE=root / "monitor-setup-code")
        patch.start()
        self.addCleanup(patch.stop)
        auth_manager._invalidate_revoked_cache()
        self.assertTrue(auth_manager.setup_auth("admin", PASSWORD)[0])
        self.token = auth_manager.generate_token("admin")

        tickets = functions(SCRIPTS / "flask_terminal_routes.py", "_TERMINAL_TICKETS", "_TICKETS_LOCK",
                            "_TICKET_TTL", "_TICKET_MAX_INFLIGHT", "_issue_terminal_ticket",
                            "_take_terminal_ticket", "_consume_terminal_ticket", "_ws_auth_check", "_ws_granted",
                            permissions=permissions, secrets=__import__("secrets"),
                            threading=__import__("threading"), time=__import__("time"))
        self.tickets = tickets
        fake_module = types.ModuleType("flask_terminal_routes")
        fake_module._consume_terminal_ticket = tickets["_consume_terminal_ticket"]
        modules = mock.patch.dict(sys.modules, {"flask_terminal_routes": fake_module})
        modules.start()
        self.addCleanup(modules.stop)

        app = Flask(__name__)
        ok = lambda **_: jsonify(ok=True)
        for rule, method, decorator in (
                ("/api/vms/<int:vmid>", "GET", require_auth),
                ("/api/vms/<int:vmid>/control", "POST", require_auth),
                ("/api/system/power/reboot", "POST", require_admin_scope),
                ("/api/notifications/settings", "GET", require_admin_scope),
                ("/api/auth/profile", "PUT", require_auth),
                ("/api/host-backups/pbs-encryption/download-keyfile", "GET", require_admin_or_ticket),
                ("/api/host-backups/jobs", "GET", require_auth),
                ("/api/health", "GET", require_auth),
                ("/api/node/metrics", "GET", require_auth)):
            app.add_url_rule(rule, f"{method} {rule}", decorator(ok), methods=[method])

        from flask import g

        @app.route("/api/terminal/ticket", methods=["POST"])
        @require_admin_scope
        def ticket():
            return jsonify(ticket=tickets["_issue_terminal_ticket"](g.identity["permissions"]))

        self.client = app.test_client()

    def as_profile(self, profile):
        """The session of the account, as if its user had `profile`."""
        import jwt_middleware
        return mock.patch.object(jwt_middleware, "profile_for", lambda mode, username=None, scope=None: profile)

    def call(self, method, path, **kwargs):
        headers = {"Authorization": f"Bearer {self.token}"}
        return self.client.open(path, method=method, headers=headers, **kwargs).status_code

    def test_installed_recipes_need_both_menux_and_execute(self):
        import catalog_tab

        endpoint = "/api/catalog/installed-oci"
        name = "api_catalog_installed_oci"
        route = functions(SCRIPTS / "flask_server.py", name, jsonify=jsonify)[name]
        self.client.application.add_url_rule(endpoint, name, require_auth(route), methods=["GET"])
        headers = {"Authorization": f"Bearer {self.token}"}
        with mock.patch.object(catalog_tab, "installed_oci", return_value={"installed": ["gotify"]}) as read:
            self.assertEqual(self.client.get(endpoint).status_code, 401)
            for profile in ("observer", permissions.custom_profile(["menux"], []),
                            permissions.custom_profile(["general"], ["execute"])):
                with self.as_profile(profile):
                    self.assertEqual(self.call("GET", endpoint), 403)
            read.assert_not_called()
            with self.as_profile(permissions.custom_profile(["menux"], ["execute"])):
                response = self.client.get(endpoint, headers=headers)
                self.assertEqual(response.get_json(), {"installed": ["gotify"]})
                self.assertTrue(response.cache_control.no_store)
                read.side_effect = OSError("private path")
                response = self.client.get(endpoint, headers=headers)
                self.assertEqual(response.status_code, 503)
                self.assertNotIn(b"private path", response.data)
            read.side_effect = None
            full = {"installed": ["gotify"], "guests": {"gotify": [120]}}
            for areas, expected in ((["menux"], {"installed": ["gotify"]}), (["menux", "guests"], full)):
                read.return_value = dict(full)
                with self.as_profile(permissions.custom_profile(areas, ["execute"])):
                    self.assertEqual(self.client.get(endpoint, headers=headers).get_json(), expected)

    def test_oci_install_plan_is_read_only_and_needs_both_menux_and_execute(self):
        import catalog_tab

        endpoint = "/api/catalog/oci-install-plan"
        name = "api_catalog_oci_install_plan"
        route = functions(SCRIPTS / "flask_server.py", name, request=request, jsonify=jsonify)[name]
        self.client.application.add_url_rule(endpoint, name, require_auth(route), methods=["GET"])
        keys = ["oci:gotify", "oci:immich"]
        headers = {"Authorization": f"Bearer {self.token}"}
        with mock.patch.object(catalog_tab, "oci_install_plan", return_value={"interactive": keys}) as read:
            self.assertEqual(self.client.get(endpoint).status_code, 401)
            for profile in ("observer", permissions.custom_profile(["menux"], []),
                            permissions.custom_profile(["general"], ["execute"])):
                with self.as_profile(profile):
                    self.assertEqual(self.call("GET", endpoint, query_string={"item": keys}), 403)
            with self.as_profile(permissions.custom_profile(["menux"], ["execute"])):
                self.assertEqual(self.call("POST", endpoint), 405)
                for params in ({}, {"item": ["oci:gotify"] * 51}, {"item": ["oci:gotify", "cs:gotify"]},
                               {"item": "oci:../path"}, {"item": "oci:a\n"}, {"item": "oci:"},
                               {"item": "oci:gotify", "execute": "1"}):
                    self.assertEqual(self.call("GET", endpoint, query_string=params), 400)
                read.assert_not_called()
                response = self.client.get(endpoint, query_string={"item": keys}, headers=headers)
                self.assertEqual(response.get_json(), {"interactive": keys})
                read.assert_called_once_with(keys)
                self.assertTrue(response.cache_control.no_store)
                self.assertEqual(self.call("GET", endpoint, query_string={"item": keys * 25}), 200)
                read.side_effect = ValueError("private inventory data")
                response = self.client.get(endpoint, query_string={"item": keys}, headers=headers)
                self.assertEqual(response.status_code, 503)
                self.assertTrue(response.cache_control.no_store)
                self.assertNotIn(b"private", response.data)

    def test_only_update_permission_can_edit_the_current_oci_installation(self):
        import oci_instance_info

        root = auth_manager.CONFIG_DIR
        installation = "0f8fad5b-d9cb-469f-a165-70867728950e"
        script = root / "oci_update_protection.py"
        script.touch()
        (root / "120.conf").write_text(f"# proxmenux-instance={installation}\n")
        path = root / "120" / "oci-compose.json"
        path.parent.mkdir()
        record = {"schema_version": 1, "vmid": 120, "installation_id": installation,
                  "status": "installed", "deployment": {}}
        path.write_text(json.dumps(record))
        self.enterContext(mock.patch.multiple(oci_instance_info, ROOT=str(root), ENGINE_REMOTE=str(root),
                                              _conf_dir=lambda: root, _snapshots=lambda _: []))
        runner = mock.Mock(TimeoutExpired=subprocess.TimeoutExpired)
        routes = functions(SCRIPTS / "flask_server.py", "api_lxc_oci_instance", "api_lxc_oci_update_protection",
                           request=request, jsonify=jsonify, sys=sys, os=os, re=re, subprocess=runner)
        for suffix, name, method in (("oci-instance", "api_lxc_oci_instance", "GET"),
                                     ("oci-update-protection", "api_lxc_oci_update_protection", "PUT")):
            self.client.application.add_url_rule(f"/api/lxc/<int:vmid>/{suffix}", name,
                                                 require_auth(routes[name]), methods=[method])
        endpoint = "/api/lxc/120/oci-update-protection"
        body = {"installation_id": installation, "blocked": True, "expected_blocked": False}
        headers = {"Authorization": f"Bearer {self.token}"}
        with self.as_profile("observer"):
            info = self.client.get("/api/lxc/120/oci-instance", headers=headers).get_json()
            self.assertEqual(info["installation_id"], installation)
            self.assertIs(info["updates_blocked"], False)
            self.assertEqual(self.call("PUT", endpoint, json=body), 403)
        with self.as_profile(permissions.custom_profile(["guests"], ["guests"])):
            self.assertEqual(self.call("PUT", endpoint, json=body), 403)
        with self.as_profile(permissions.custom_profile(["guests"], ["update"])):
            for invalid in ([], {}, dict(body, blocked=1), dict(body, expected_blocked="false")):
                self.assertEqual(self.call("PUT", endpoint, json=invalid), 400)
            for stale in (dict(body, installation_id="1" * 36), dict(body, expected_blocked=True)):
                self.assertEqual(self.call("PUT", endpoint, json=stale), 409)
            runner.run.assert_not_called()
            for code, error in ((1, "changed"), (3, "busy"), (0, "changed")):
                # Even exit 0 is not a success if the saved record disagrees.
                runner.run.return_value = subprocess.CompletedProcess([], code, "", "private")
                response = self.client.put(endpoint, json=body, headers=headers)
                self.assertEqual((response.status_code, response.get_json()), (409, {"error": error}))

            def save(command, **kwargs):
                record["deployment"]["updates_blocked"] = True
                path.write_text(json.dumps(record))
                return subprocess.CompletedProcess(command, 0)

            runner.run.side_effect = save
            response = self.client.put(endpoint, json=body, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertIs(response.get_json()["updates_blocked"], True)
            self.assertEqual(runner.run.call_args.args[0], [sys.executable, str(script), "set", "120", "on",
                                                           "--installation-id", installation, "--expected", "off"])
            self.assertEqual(self.call("PUT", endpoint, json=body), 409)
            script.unlink()
            self.assertEqual(self.call("PUT", endpoint, json=body), 503)

    def test_only_an_administrator_sets_up_a_secure_gateway(self):
        # Deploying, logging in, changing the auth key and applying the
        # settings of a gateway join the host's network to a tailnet; other
        # apps keep their own need.
        import flask_oci_routes
        import oci_manager
        import secure_gateway_oci

        self.client.application.register_blueprint(flask_oci_routes.oci_bp)
        key = "tskey-" + "auth-" + "test-placeholder"
        gateway = (("/api/oci/deploy", {"app_id": "secure-gateway", "config": {}}),
                   ("/api/oci/installed/secure-gateway/update-auth-key", {"auth_key": key}),
                   ("/api/oci/oci-gateway/120/connect", {"auth_key": key}),
                   ("/api/oci/oci-gateway/120/update-auth-key", {"auth_key": key}),
                   ("/api/oci/oci-gateway/120/apply-settings", {}))
        done = {"success": True}
        with mock.patch.object(oci_manager, "deploy_app", return_value=done) as deploy, \
                mock.patch.object(oci_manager, "update_auth_key", return_value=done) as update, \
                mock.patch.object(secure_gateway_oci, "connect", return_value=done) as connect, \
                mock.patch.object(secure_gateway_oci, "update_auth_key", return_value=done) as oci_update, \
                mock.patch.object(secure_gateway_oci, "apply_settings", return_value=done) as apply_settings:
            for profile in ("operator", permissions.custom_profile(["apps", "menux"], list(permissions.CUSTOM_ACTIONS))):
                with self.subTest(profile=profile), self.as_profile(profile):
                    for path, body in gateway:
                        self.assertEqual(self.call("POST", path, json=body), 403, path)
                    self.assertEqual(self.call("POST", "/api/oci/deploy", json={"app_id": "other", "config": {}}), 200)
            for called in (update, connect, oci_update, apply_settings):
                called.assert_not_called()
            self.assertEqual([c.args[0] for c in deploy.call_args_list], ["other", "other"])
            with self.as_profile("admin"):
                for path, body in gateway:
                    self.assertEqual(self.call("POST", path, json=body), 200, path)
            for called in (update, connect, oci_update, apply_settings):
                called.assert_called_once()
            self.assertEqual(deploy.call_args.args[0], "secure-gateway")

    def test_each_profile_reaches_what_it_may(self):
        expected = {
            "admin": (200, 200, 200, 200, 200),
            "operator": (200, 200, 403, 403, 200),
            "operator_no_terminal": (200, 200, 403, 403, 200),
            "observer": (200, 403, 403, 403, 200),
        }
        for profile, statuses in expected.items():
            with self.subTest(profile=profile), self.as_profile(profile):
                self.assertEqual((self.call("GET", "/api/vms/100"),
                                  self.call("POST", "/api/vms/100/control"),
                                  self.call("POST", "/api/system/power/reboot"),
                                  self.call("GET", "/api/notifications/settings"),
                                  self.call("PUT", "/api/auth/profile")), statuses)

    def test_a_custom_profile_reads_only_its_areas(self):
        with self.as_profile(permissions.custom_profile(["backup", "node"], ["backup"])):
            self.assertEqual((self.call("GET", "/api/host-backups/jobs"),   # backup
                              self.call("GET", "/api/node/metrics"),         # general or node
                              self.call("GET", "/api/health"),               # every page
                              self.call("GET", "/api/vms/100"),              # guests, apps, menux
                              self.call("POST", "/api/vms/100/control"),
                              self.call("PUT", "/api/auth/profile"),         # its own account
                              self.call("POST", "/api/terminal/ticket")),
                             (200, 200, 200, 403, 403, 200, 200))
        with self.as_profile(permissions.custom_profile(["general"], [])):
            self.assertEqual((self.call("GET", "/api/host-backups/jobs"), self.call("GET", "/api/node/metrics"),
                              self.call("POST", "/api/terminal/ticket")), (403, 200, 403))

    def test_optional_guest_assessment_needs_administrator_access(self):
        import flask_audit_routes as audit

        inventory, run = "/api/audit/lxc-targets", "/api/audit/run"
        vm_tools = "/api/audit/vm-tools"
        self.client.application.add_url_rule(vm_tools, "vm_tools", audit.vm_tools, methods=["POST"])
        tools = "/api/audit/lxc-tools"
        self.client.application.add_url_rule(tools, "tools", audit.lxc_tools, methods=["POST"])
        vms = "/api/audit/vm-targets"
        self.client.application.add_url_rule(vms, "vms", audit.vm_targets, methods=["GET"])
        self.client.application.add_url_rule(inventory, "targets", audit.lxc_targets, methods=["GET"])
        self.client.application.add_url_rule(run, "run", audit.run, methods=["POST"])
        with mock.patch.object(audit.audit_checks, "AuditContext") as context, mock.patch.object(
                audit.audit_store, "start_run") as start:
            context.return_value._errors = {}
            context.return_value.lxc_configs = {}
            context.return_value.qemu_configs = {}
            self.assertEqual(self.client.get(vms).status_code, 401)
            self.assertEqual(self.client.get(inventory).status_code, 401)
            for role in ("observer", "operator", permissions.custom_profile(["guests"], ["execute"])):
                with self.as_profile(role):
                    self.assertEqual(self.call("GET", inventory), 403)
                    self.assertEqual(self.call("GET", vms), 403)
                    self.assertEqual(self.call("POST", tools, json={}), 403)
                    self.assertEqual(self.call("POST", vm_tools, json={}), 403)
                    self.assertEqual(self.call("POST", run, json={"vm_targets": []}), 403)
                    self.assertEqual(self.call("POST", run, json={"lxc_targets": []}), 403)
            context.assert_not_called()
            with self.as_profile("admin"):
                self.assertEqual(self.call("GET", inventory), 200)
                self.assertEqual(self.call("GET", vms), 200)
                self.assertEqual(self.call("POST", tools, json={}), 400)
                self.assertEqual(self.call("POST", vm_tools, json={}), 400)
                self.assertEqual(self.call("POST", run, json={"lxc_targets": []}), 400)
            start.assert_not_called()

    def test_a_ticket_carries_the_permissions_of_whoever_asked(self):
        with self.as_profile("operator_no_terminal"):
            ticket = lambda: self.client.post("/api/terminal/ticket",
                                              headers={"Authorization": f"Bearer {self.token}"}).json["ticket"]
            consume = self.tickets["_consume_terminal_ticket"]
            self.assertFalse(consume(ticket(), "terminal"))
            self.assertTrue(consume(ticket(), "execute"))
            download = self.client.get(f"/api/host-backups/pbs-encryption/download-keyfile?ticket={ticket()}")
            self.assertEqual(download.status_code, 401)
            once = ticket()
            self.assertTrue(consume(once, "update"))
            self.assertFalse(consume(once, "update"))  # single use
        with self.as_profile("observer"):
            self.assertEqual(self.call("POST", "/api/terminal/ticket"), 403)

    def test_only_an_administrator_downloads_what_carries_the_secrets(self):
        endpoint = "/api/host-backups/pbs-encryption/download-keyfile"
        ticket = lambda: self.client.post("/api/terminal/ticket",
                                          headers={"Authorization": f"Bearer {self.token}"}).json["ticket"]
        for profile, statuses in (("admin", (200, 200)), ("operator", (403, 401)),
                                  ("operator_no_terminal", (403, 401)),
                                  (permissions.custom_profile(["backup"], ["backup"]), (403, 401))):
            with self.subTest(profile=profile), self.as_profile(profile):
                self.assertEqual((self.call("GET", endpoint),
                                  self.client.get(f"{endpoint}?ticket={ticket()}").status_code), statuses)


if __name__ == "__main__":
    unittest.main()
