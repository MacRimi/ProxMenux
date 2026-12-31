"""Flask API contracts with stubbed authentication, temporary DB, no probes."""
import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from flask import Flask
except ImportError:
    Flask = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import audit_store as store


@unittest.skipIf(Flask is None, "Flask runtime required")
class AuditApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dbpatch = patch.object(store, "DB_PATH", Path(self.temp.name) / "audit.db")
        self.dbpatch.start()
        self.addCleanup(self.dbpatch.stop)
        store._schema_ready = False
        self.addCleanup(lambda: setattr(store, "_schema_ready", False))
        auth = types.ModuleType("auth_manager")
        auth.load_auth_config = lambda: {"enabled": True}
        auth.verify_token = lambda token: "verified-operator"
        middleware = types.ModuleType("jwt_middleware")
        middleware.require_auth = lambda f: f
        middleware.require_admin_scope = lambda f: f
        middleware.has_full_access = lambda: True
        with patch.dict(sys.modules, auth_manager=auth, jwt_middleware=middleware):
            sys.modules.pop("flask_audit_routes", None)
            self.routes = importlib.import_module("flask_audit_routes")
        self.addCleanup(lambda: sys.modules.pop("flask_audit_routes", None))
        self.app = Flask(__name__)
        self.app.register_blueprint(self.routes.audit_bp)
        self.client = self.app.test_client()
        self.headers = {"Authorization": "Bearer fixture"}
        self.finding = {"check_id": "guests.privileged_containers", "area": "guests",
                        "severity": "WARNING", "state": "warn", "raw_state": "warn",
                        "classification": "warning", "raw_classification": "warning",
                        "affected": [{"vmid": 101}], "scope": "fixture-scope"}
        self.run = store.start_run("full")
        store.record_findings(self.run, [self.finding])
        store.finish_run(self.run, checks_total=1)

    def accept(self, **extra):
        return self.client.post("/api/audit/exceptions", headers=self.headers, json={
            "check_id": self.finding["check_id"], "reason": "intentional lab", "run_id": self.run,
            "accepted_by": "forged-author", **extra})

    def test_vm_fingerprints_are_private_to_comparison(self):
        def sample(keys):
            run = store.start_run("full", metadata={"host": "node", "boot_id": "boot",
                "vm_targets": {"200": "a" * 64},
                "vm_activity": {"200": {"session": "e" * 64, "keys": keys}}})
            store.finish_run(run, checks_total=0)
            return run

        base = sample({"memory": "b" * 64})
        store.set_baseline(base)
        other = sample({"memory": "d" * 64})
        for path in ("status", "runs", "runs/" + base, "runs/" + other, "compare"):
            result = self.client.get("/api/audit/" + path)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn("vm_activity", result.text)
            self.assertNotIn("e" * 64, result.text)
        self.assertEqual(result.json["vm_keys"], {"200": {"modified": ["memory"]}})
        for invalid in ({}, {"args": "d" * 64}, {"memory": "invalid"}):
            a, b = sample(invalid), sample(invalid)
            result = self.client.get(f"/api/audit/compare?from={a}&to={b}")
            self.assertEqual(result.json["vm_keys"], {"200": None})

    def test_actor_is_from_authentication_and_live_view_updates(self):
        self.assertEqual(self.accept().status_code, 200)
        row = self.client.get(f"/api/audit/runs/{self.run}?effective=1").json["findings"][0]
        self.assertEqual(row["state"], "accepted")
        self.assertEqual(row["exception"]["accepted_by"], "verified-operator")
        self.assertEqual(row["classification"], "warning")
        self.assertEqual(row["raw_classification"], "warning")
        historical = self.client.get(f"/api/audit/runs/{self.run}").json["findings"][0]
        self.assertEqual(historical["state"], "warn")
        status = self.client.get("/api/audit/status").json
        self.assertEqual(status["summary"], {"accepted": 1})

    def test_revoke_is_immediate(self):
        self.accept()
        self.client.delete(f"/api/audit/exceptions/{self.finding['check_id']}", headers=self.headers)
        self.assertEqual(self.client.get("/api/audit/status").json["summary"], {"warning": 1})
        self.assertEqual(len(self.client.get("/api/audit/exceptions").json["history"]), 2)

    def test_expiry_must_be_positive_integer(self):
        for days in (0, False, -1, 1.5, True, 999999, "invalid"):
            with self.subTest(days=days):
                self.assertEqual(self.accept(expires_in_days=days).status_code, 400)

    def test_stale_run_cannot_accept_new_results(self):
        self.assertEqual(self.accept(run_id="old-run").status_code, 409)

    def test_observation_cannot_be_accepted_as_a_risk(self):
        finding = {**self.finding, 'classification':'observation', 'raw_classification':'observation'}
        self.run = store.start_run('full')
        store.record_findings(self.run, [finding])
        store.finish_run(self.run, checks_total=1)
        self.assertEqual(self.accept().status_code, 400)
        self.assertFalse(store.active_exceptions())

    def test_invalid_profile_or_area_never_starts_worker(self):
        with patch.object(self.routes.threading, "Thread") as worker:
            for body in ({"profile": "invented"}, {"areas": ["invented"]}, {"areas": []}, {"areas": "system"}):
                self.assertEqual(self.client.post("/api/audit/run", json=body).status_code, 400)
            worker.assert_not_called()

    def test_guest_selection_is_strict_and_admin_only(self):
        target = {"vmid": 101, "identity": "a" * 64}
        with patch.object(self.routes.threading, "Thread") as worker:
            for selection in (None, [], "all", [target, target],
                              [dict(target, vmid=i) for i in range(101, 110)],
                              [dict(target, identity="invalid")], [dict(target, vmid="101")],
                              [dict(target, vmid=False)], [dict(target, vmid=0)],
                              [dict(target, command="id")], [dict(target, path="/tmp")]):
                response = self.client.post("/api/audit/run", json={"lxc_targets": selection})
                self.assertEqual(response.status_code, 400, selection)
            for extra in ({"profile": "inventory"}, {"profile": "security"}, {"areas": ["backup"]},
                          {"command": "ignored"}, {"run_lynis": "false"}):
                response = self.client.post("/api/audit/run", json={"lxc_targets": [target], **extra})
                self.assertEqual(response.status_code, 400, extra)
            with patch.object(self.routes.jwt_middleware, "has_full_access", return_value=False):
                response = self.client.post("/api/audit/run", json={"lxc_targets": [target]})
                self.assertEqual(response.status_code, 403)
            worker.assert_not_called()

    def test_guest_tools_require_admin_identity_and_confirmed_fixed_actions(self):
        from flask import g, request
        path = "/api/audit/lxc-tools"
        target = {"vmid": 101, "identity": "a" * 64}
        body = {"action": "install", "confirm": True, "target": target}

        @self.app.before_request
        def sign():
            if "Authorization" in request.headers:
                g.identity = {"username": "fixture"}

        self.assertEqual(self.client.post(path, json=body).status_code, 403)
        self.client.environ_base["HTTP_AUTHORIZATION"] = "Bearer fixture"

        with patch.object(self.routes.audit_lxc_tools, "run") as run, patch.object(
                self.routes.access_log, "record") as log, patch.object(self.routes.audit_checks, "AuditContext") as ctx:
            ctx.return_value.node = "fixture"
            for bad in (None, {}, dict(body, confirm=1), dict(body, confirm=False),
                        dict(body, action="exec"), dict(body, action="inspect"), dict(body, command="bad"),
                        dict(body, target=dict(target, tls=True)), dict(body, target=dict(target, vmid="101"))):
                self.assertEqual(self.client.post(path, json=bad).status_code, 400)
            run.assert_not_called()
            log.assert_not_called()
            run.return_value = {"result": "submitted"}
            reply = self.client.post(path, json=body)
            self.assertEqual(reply.headers["Cache-Control"], "no-store")
            self.assertEqual(reply.json["result"], "submitted")
            log.assert_called_once_with("lxc.tools", "fixture", "LXC 101",
                                        {"action": "install", "result": "submitted"}, ok=True)
            run.assert_called_once_with("fixture", 101, "a" * 64, "install")
            run.return_value = {"bans": ["192.0.2.1"]}
            self.client.post(path, json=dict(body, action="inspect", confirm=False))
            self.assertEqual(log.call_count, 1)
            scan = dict(body, action="scan")
            for bad in (dict(scan, confirm=False), dict(scan, unit="other.service")):
                self.assertEqual(self.client.post(path, json=bad).status_code, 400)
            run.return_value = {"result": "submitted"}
            self.assertEqual(self.client.post(path, json=scan).json["result"], "submitted")
            log.assert_called_with("lxc.tools", "fixture", "LXC 101",
                                   {"action": "scan", "result": "submitted"}, ok=True)
            run.assert_called_with("fixture", 101, "a" * 64, "scan")
            for result in ("busy", "noService"):
                run.return_value = {"result": result}
                self.assertEqual(self.client.post(path, json=scan).json["result"], result)
                log.assert_called_with("lxc.tools", "fixture", "LXC 101",
                                       {"action": "scan", "result": result}, ok=False)

    def test_vm_tools_require_a_signed_in_admin_and_fixed_actions(self):
        from flask import g, request
        path = "/api/audit/vm-tools"
        body = {"action": "install", "confirm": True, "target": {"vmid": 101, "identity": "a" * 64}}

        @self.app.before_request
        def sign():
            if "Authorization" in request.headers:
                g.identity = {"username": "fixture"}

        self.assertEqual(self.client.post(path, json=body).status_code, 403)
        self.client.environ_base["HTTP_AUTHORIZATION"] = "Bearer fixture"
        with patch.object(self.routes.audit_lxc_tools, "run_vm") as run, patch.object(
                self.routes.access_log, "record") as log, patch.object(self.routes.audit_checks, "AuditContext") as ctx:
            ctx.return_value.node = "fixture"
            for bad in (dict(body, confirm=1), dict(body, confirm=False), dict(body, command="no"),
                        dict(body, action="exec"), dict(body, action="inspect")):
                self.assertEqual(self.client.post(path, json=bad).status_code, 400)
            run.assert_not_called()
            run.return_value = {"bans": []}
            self.assertEqual(self.client.post(path, json=dict(body, action="inspect", confirm=False)).headers[
                "Cache-Control"], "no-store")
            log.assert_not_called()
            run.return_value = {"result": "submitted"}
            self.assertEqual(self.client.post(path, json=body).json["result"], "submitted")
            log.assert_called_once_with("vm.tools", "fixture", "VM 101",
                                        {"action": "install", "result": "submitted"}, ok=True)
            run.assert_called_with("fixture", 101, "a" * 64, "install")

    def test_vm_tools_recheck_identity_and_never_repeat_an_uncertain_action(self):
        import json
        tools = self.routes.audit_lxc_tools
        vm = tools.audit_vm

        def reply(data):
            return json.dumps({"exited": 1, "exitcode": 0, "out-data": data})

        release = reply("ID=debian\n")
        absent = reply("LoadState=not-found\n")
        for identities, responses, count, result in (
                ([False], [], 0, "unknown"),
                ([True] * 2, [reply("ID=other\n")], 1, "unknown"),
                ([True] * 6 + [False], [release, absent, absent], 3, "unknown"),
                ([True] * 7 + [False], [release, absent, absent, reply("")], 4, "unknown"),
                ([True] * 9, [release, absent, absent, '{"pid":5}'], 4, "unknown"),
                ([True] * 9, [release, absent, absent, reply("")], 4, "submitted")):
            with patch.object(vm, "_matches", side_effect=identities), patch.object(
                    vm.native, "bounded_run", side_effect=responses) as run:
                self.assertEqual(tools.run_vm("local", 101, "a" * 64, "install"), {"result": result})
                self.assertEqual(run.call_count, count)
                if count == 4:
                    self.assertEqual(run.call_args.kwargs["max_seconds"], 6)
                    self.assertEqual(len({call.args[1] for call in run.call_args_list}), 1)
                    self.assertEqual(tuple(run.call_args.args[0][7:]), tools._ACTIONS["install"])

    def test_active_fail2ban_requires_a_reply_without_restarting_it(self):
        from unittest.mock import Mock
        tools = self.routes.audit_lxc_tools
        for response, result in (("Server replied: pong\n", "unchanged"), ("error", "noReply")):
            read = Mock(return_value=response)
            with patch.object(tools, "_state", side_effect=["missing", "active", "active"]):
                self.assertEqual(tools._execute(read, "install"), {"result": result})
                read.assert_called_once_with(("/usr/bin/fail2ban-client", "ping"))

    def test_lxc_tools_lynis_scan_is_explicit_and_independent_of_timer(self):
        tools = self.routes.audit_lxc_tools
        writes = []

        def read(argv):
            if argv[1] != "show":
                writes.append(argv)
                return ""
            if argv[-1] == "lynis.service":
                return f"LoadState={load}\nActiveState={active}\nUnitFileState=static\n"
            return "LoadState=not-found\nActiveState=inactive\n"

        for load, active, status, result in (
                ("not-found", "inactive", "missing", "noService"),
                ("masked", "inactive", "unknown", "noService"),
                ("loaded", "<unknown>", "unknown", "noService"),
                ("loaded", "active", "scanning", "busy"),
                ("loaded", "activating", "scanning", "busy"),
                ("loaded", "deactivating", "scanning", "busy"),
                ("loaded", "inactive", "idle", "submitted"),
                ("loaded", "failed", "failed", "submitted")):
            with self.subTest(load=load, active=active):
                writes.clear()
                row = tools._execute(read, "inspect")
                self.assertEqual(row["lynis"], status)
                self.assertEqual(row["timer"], "missing")
                self.assertEqual(writes, [])
                self.assertEqual(tools._execute(read, "scan"), {"result": result})
                self.assertEqual(writes, [("/usr/bin/systemctl", "start", "--no-block", "lynis.service")]
                                 if result == "submitted" else [])

    def test_lxc_tools_validate_bans_and_never_repeat_install(self):
        tools = self.routes.audit_lxc_tools
        parse = tools.audit_lxc.banned_addresses
        self.assertEqual(parse("[{'ssh': ['192.0.2.1']}, {'other': ['192.0.2.1', '2001:db8::1']}]\n"),
                         ["192.0.2.1", "2001:db8::1"])
        for bad in ("", "[]", "[{'ssh': ['<invalid>']}]\n", "[{'ssh': ['192.0.2.1', 'bad']}]\n"):
            self.assertIsNone(parse(bad))
        from unittest.mock import Mock
        for state, action, result in (
                (["pending"], "scan", "busy"),
                (["unknown"], "scan", "busy"),

                (["pending", "missing", "inactive"], "install", "busy"),
                (["missing", "inactive", "active"], "enable", "unchanged"),
                (["missing", "inactive", "inactive"], "disable", "unchanged"),
                (["missing", "inactive", "missing"], "enable", "noTimer")):
            with patch.object(tools, "_state", side_effect=state):
                read = Mock()
                self.assertEqual(tools._execute(read, action), {"result": result})
                read.assert_not_called()
        for action in ("enable", "disable"):
            target = "active" if action == "enable" else "inactive"
            with patch.object(tools, "_state", side_effect=["missing", "active", "partial", target]):
                read = Mock()
                self.assertEqual(tools._execute(read, action), {"result": "done"})
                read.assert_called_once_with(tools._ACTIONS[action])
        read = Mock(return_value="LoadState=loaded\nActiveState=failed\n")
        self.assertEqual(tools._state(read, tools._JOB), "failed")
        read = Mock()
        with patch.object(tools, "_state", side_effect=["failed", "missing", "missing"]):
            self.assertEqual(tools._execute(read, "install"), {"result": "submitted"})
            self.assertEqual(read.call_count, 2)
            self.assertIn("--no-block", read.call_args.args[0])
            self.assertIn("--property=TimeoutStartSec=15min", read.call_args.args[0])

    def test_lxc_tools_live_bans_grouped_by_jail_from_one_sample(self):
        tools = self.routes.audit_lxc_tools
        sample = "[{'ssh': ['192.0.2.1/32']}, {'other': ['2001:db8::1', '192.0.2.1']}, {'empty': []}]\n"
        self.assertEqual(tools.audit_lxc._jail_counts(sample), (3, 3))
        with patch.object(tools.native, "_scan_reservation"), patch.object(tools.native, "_guard"), \
                patch.object(tools.audit_lxc, "_verify", return_value=("debian", "unprivileged: 1")), \
                patch.object(tools.guest_exec, "status", return_value=(True, "2")), \
                patch.object(tools, "_state", return_value="active") as state, \
                patch.object(tools.audit_lxc, "_read") as read:
            def inspect(text):
                read.reset_mock()
                read.side_effect = ["ID=debian\n", text]
                result = tools.run("node", 101, "a" * 64, "inspect")
                self.assertEqual([call.args[1] for call in read.call_args_list],
                                 [tools.audit_lxc._RELEASE, ("/usr/bin/fail2ban-client", "banned")])
                return result

            row = inspect(sample)
            self.assertEqual(row["bans"], ["192.0.2.1", "2001:db8::1"])
            self.assertEqual(row["jails"], [
                {"name": "ssh", "bans": ["192.0.2.1"]},
                {"name": "other", "bans": ["192.0.2.1", "2001:db8::1"]},
                {"name": "empty", "bans": []}])
            self.assertEqual(inspect("[]\n")["jails"], [])
            for invalid in ("[{'a': ['192.0.2.1']}, {'b': ['bad']}]\n", "[{'a': []}, {'a': []}]\n",
                            "[{'<bad>': []}]\n", sample.rstrip(), tools.native.ProbeError("timeout")):
                row = inspect(invalid)
                self.assertIsNone(row["jails"])
                self.assertIsNone(row["bans"])
            state.return_value = "inactive"
            read.reset_mock()
            read.side_effect = ["ID=debian\n"]
            self.assertIsNone(tools.run("node", 101, "a" * 64, "inspect")["jails"])
            self.assertEqual(read.call_count, 1)

    def test_lxc_tools_refuse_privileged_changed_busy_or_stopped_container(self):
        tools = self.routes.audit_lxc_tools
        with patch.object(tools.native, "_scan_reservation"), patch.object(tools.native, "_guard") as guard, \
                patch.object(tools.audit_lxc, "_verify") as verify, patch.object(tools.guest_exec, "status") as status, \
                patch.object(tools.audit_lxc, "_read") as read:
            def refused():
                self.assertEqual(tools.run("node", 101, "a" * 64, "install"), {"result": "unknown"})
                read.assert_not_called()
            for config in ("", "unprivileged: 0", "unprivileged: invalid"):
                verify.return_value = "debian", config
                refused()
            verify.return_value = "debian", "unprivileged: 1"
            status.return_value = False, ""
            refused()
            status.side_effect = [(True, "2"), (True, "3")]
            refused()
            guard.side_effect = tools.native.ProbeError("guest_busy")
            refused()
            verify.side_effect = tools.native.ProbeError("changed")
            refused()

    def test_vm_targets_are_explicit_and_never_merged_with_lxc(self):
        target = {"vmid": 200, "identity": "a" * 64}
        body = {"vm_targets": [target]}
        with patch.object(self.routes.threading, "Thread") as worker, patch.object(
                self.routes.audit_checks, "run_assessment") as assess:
            for bad in (None, [], [target, target], [dict(target, tls=1)],
                        [dict(target, lynis_report=1)], [dict(target, lynis_report="yes")],
                        [dict(target, ssh_failures=1)], [dict(target, ssh_failures="true")],
                        [dict(target, ssh_root=1)], [dict(target, ssh_root="true")],
                        [dict(target, command="id")], [dict(target, path="/etc/passwd")]):
                self.assertEqual(self.client.post("/api/audit/run", json={"vm_targets": bad}).status_code, 400)
            for extra in ({"lxc_targets": [target]}, {"profile": "inventory"}, {"areas": ["backup"]}):
                self.assertEqual(self.client.post("/api/audit/run", json={**body, **extra}).status_code, 400)
            worker.assert_not_called()
            self.assertEqual(self.client.post("/api/audit/run", json=body).status_code, 200)
            worker.call_args.kwargs["target"]()
            self.assertEqual(assess.call_args.kwargs["vm_targets"], [target])
            self.assertIsNone(assess.call_args.kwargs["lxc_targets"])

    def test_optional_access_files_only_accept_explicit_admin_booleans(self):
        target = {"vmid": 200, "identity": "a" * 64, "access": True}
        for key in ("vm_targets", "lxc_targets"):
            with patch.object(self.routes.threading, "Thread") as worker, patch.object(
                    self.routes.audit_checks, "run_assessment") as assess:
                body = {key: [target]}
                with patch.object(self.routes.jwt_middleware, "has_full_access", return_value=False):
                    self.assertEqual(self.client.post("/api/audit/run", json=body).status_code, 403)
                for invalid in ("yes", 1, None, {"path": "/test"}):
                    reply = self.client.post("/api/audit/run", json={key: [dict(target, access=invalid)]})
                    self.assertEqual(reply.status_code, 400)
                worker.assert_not_called()
                self.assertEqual(self.client.post("/api/audit/run", json=body).status_code, 200)
                worker.call_args.kwargs["target"]()
                self.assertEqual(assess.call_args.kwargs[key], [target])

    def test_vm_ssh_checks_require_explicit_admin_selection(self):
        target = {"vmid": 200, "identity": "a" * 64, "ssh_failures": True, "ssh_root": True}
        body = {"vm_targets": [target], "profile": "diagnostic", "areas": ["guests"]}
        with patch.object(self.routes.threading, "Thread") as worker, patch.object(
                self.routes.audit_checks, "run_assessment") as assess:
            with patch.object(self.routes.jwt_middleware, "has_full_access", return_value=False):
                self.assertEqual(self.client.post("/api/audit/run", json=body).status_code, 403)
            self.assertEqual(self.client.post("/api/audit/run", json={"lxc_targets": [target]}).status_code, 400)
            worker.assert_not_called()
            self.assertEqual(self.client.post("/api/audit/run", json=body).status_code, 200)
            worker.call_args.kwargs["target"]()
            self.assertEqual(assess.call_args.kwargs["vm_targets"], [target])

    def test_vm_lynis_consent_is_separate_from_running_lynis_on_the_host(self):
        target = {"vmid": 200, "identity": "a" * 64, "lynis_report": True, "tls": True}
        with patch.object(self.routes.threading, "Thread") as worker, patch.object(
                self.routes.audit_checks, "run_assessment") as assess:
            self.assertEqual(self.client.post("/api/audit/run", json={"lxc_targets": [target]}).status_code, 400)
            worker.assert_not_called()
            self.assertEqual(self.client.post("/api/audit/run", json={"vm_targets": [target]}).status_code, 200)
            worker.call_args.kwargs["target"]()
            self.assertEqual(assess.call_args.kwargs["vm_targets"], [target])
            self.assertFalse(assess.call_args.kwargs["run_lynis"])

    def test_local_inventory_is_reduced_and_selection_is_single_use(self):
        with patch.object(self.routes.audit_checks, "AuditContext") as context:
            context.return_value.node = "test"
            context.return_value._errors = {}
            context.return_value.lxc_configs = {101: "ostype: debian\nhostname: fixture\n# secret\n"}
            body = self.client.get("/api/audit/lxc-targets").json
            row, = body["targets"]
            self.assertEqual(set(row), {"vmid", "identity", "os", "name"})
            self.assertEqual(body["limit"], 8)
            context.return_value._errors = {"lxc_configs": "offline"}
            self.assertEqual(self.client.get("/api/audit/lxc-targets").status_code, 503)
        targets = [{"vmid": row["vmid"], "identity": row["identity"]}]
        with patch.object(self.routes.threading, "Thread") as worker, patch.object(
                self.routes.audit_checks, "run_assessment") as assess:
            for selected in (targets, None):
                body = {"lxc_targets": selected} if selected else {}
                self.assertEqual(self.client.post("/api/audit/run", json=body).status_code, 200)
                worker.call_args.kwargs["target"]()
                self.assertEqual(assess.call_args.kwargs["lxc_targets"], selected)

    def test_run_returns_id_before_worker_finishes(self):
        with patch.object(self.routes.threading, "Thread"):
            response = self.client.post("/api/audit/run", json={"profile": "full"})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json["run_id"])
            self.assertEqual(self.client.post("/api/audit/run", json={}).status_code, 409)

    def test_audit_database_failure_does_not_prevent_monitor_startup(self):
        with patch.object(store, "recover_interrupted_runs", side_effect=OSError("read-only filesystem")):
            another_app = Flask("audit-startup-failure")
            another_app.register_blueprint(self.routes.audit_bp)
        self.assertEqual(self.client.get("/api/audit/status").status_code, 500)
        self.assertEqual(self.client.post("/api/audit/run", json={}).status_code, 500)


if __name__ == "__main__":
    unittest.main()
