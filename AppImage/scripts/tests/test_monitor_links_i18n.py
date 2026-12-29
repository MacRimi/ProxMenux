"""Exercise the shipped routes and persistence; localization is additive."""
import importlib.util
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

from flask import Flask

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "AppImage/scripts"))
import monitor_links as links
import monitor_peers as peers


class MonitorLinksI18nTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "links.json"
        self.patch_config = mock.patch.object(peers, "CONFIG", self.path.parent / "missing")
        self.patch_config.start()
        self.addCleanup(self.patch_config.stop)
        self.previous = {"manual": [{"id": "saved", "name": "Saved", "url": "https://saved.test", "product": "pve"}], "overrides": {}}
        self.path.write_text(json.dumps(self.previous))
        for patch in [mock.patch.object(links, "LINKS_FILE", self.path),
                      mock.patch.object(links, "refresh"), mock.patch.object(links, "_probe")]:
            patch.start()
            self.addCleanup(patch.stop)
        auth_provider = types.SimpleNamespace(
            PLUGIN_PREFIX="plugin:",
            load_auth_config=lambda: {"enabled": True},
            access_mode=lambda config=None: "password",
            verify_token=lambda token: "fixture" if token in ("admin", "reader") else None,
            verify_token_full=lambda token: ("fixture", "full_admin" if token == "admin" else "read_only")
            if token in ("admin", "reader") else (None, None),
            profile_for=lambda mode, username=None, scope=None: {"full_admin": "admin", "read_only": "observer"}.get(scope))
        middleware_spec = importlib.util.spec_from_file_location("fixture_jwt_middleware", ROOT / "AppImage/scripts/jwt_middleware.py")
        middleware = importlib.util.module_from_spec(middleware_spec)
        # Execute the shipped decorators; only credential verification is faked.
        with mock.patch.dict(sys.modules, {"auth_manager": auth_provider}):
            middleware_spec.loader.exec_module(middleware)
        spec = importlib.util.spec_from_file_location("fixture_monitor_links_routes", ROOT / "AppImage/scripts/flask_monitor_links_routes.py")
        routes = importlib.util.module_from_spec(spec)
        # Import isolation keeps the real JWT module and other suites untouched.
        with mock.patch.dict(sys.modules, {"jwt_middleware": middleware, "auth_manager": auth_provider}):
            spec.loader.exec_module(routes)
        self.record = self.enterContext(mock.patch.object(routes.access_log, "record"))
        self.provider = auth_provider
        self.middleware = middleware
        app = Flask(__name__)
        app.register_blueprint(routes.monitor_links_bp)
        self.client = app.test_client()

    def send(self, method, path="", payload=None, role="admin"):
        return self.client.open("/api/monitor-links" + path, method=method,
                                json=payload, headers={"Authorization": "Bearer " + role} if role else {})

    def rejected(self, method, path, payload, message, code, params=None):
        before = self.path.read_bytes()
        with mock.patch.object(links, "_save") as save:
            response = self.send(method, path, payload)
        self.assertEqual(response.status_code, 400)
        expected = {"error": message, "code": code}
        if params:
            expected["params"] = params
        self.assertEqual(response.json, expected)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        save.assert_not_called()
        links.refresh.assert_not_called()
        links._probe.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)

    def enable_pairing(self):
        self.enterContext(mock.patch.object(peers, "_OWNER", peers.os.geteuid()))
        self.enterContext(mock.patch.object(links.pbs_manager, "is_pbs_host", return_value=False))
        self.enterContext(mock.patch.dict(sys.modules, {"auth_manager": self.provider}))
        config = {"id": "1" * 64, "allowPairing": True,
                  "targets": {"west": {"id": "2" * 64, "host": "west.test", "port": 8008}}}
        peers.CONFIG.write_text(json.dumps(config))
        peers.CONFIG.chmod(0o600)
        return config

    def test_scoped_pairing_and_revocation(self):
        config = self.enable_pairing()
        members = self.enterContext(mock.patch.object(links.pve_mirror, "read_members", return_value={"nodename": "a"}))
        def post(data, role="admin", secure=True, path="pairing"):
            return self.client.post("/api/monitor-links/" + path, json=data,
                                    base_url="https://lab.test" if secure else "http://lab.test",
                                    headers={"Authorization": "Bearer " + role} if role else {})
        request = dict(action="issue", name="east", scope="metrics")
        self.assertEqual(post(request, "reader").status_code, 403)
        self.assertEqual(post(request, secure=False).status_code, 403)
        self.assertEqual(post(dict(request, scope="write")).status_code, 409)
        members.return_value = {"nodelist": ["a"]}
        self.assertEqual(post(request).status_code, 409)
        members.return_value = {"nodename": "a"}
        response = post(request)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        code = response.json["code"]
        self.assertIsNone(peers.grant("Bearer " + code))
        pending = peers.pairing()["incoming"][0]
        self.assertTrue(pending["pending"])
        self.assertNotIn(code, json.dumps(pending))
        self.assertNotIn(code.encode(), peers.CONFIG.with_name("monitor-pairings.sqlite").read_bytes())
        redeem = dict(code=code, destination=config["id"])
        self.assertEqual(post(dict(redeem, destination="0" * 64), None, path="redeem").status_code, 409)
        result = post(redeem, None, path="redeem")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(post(redeem, None, path="redeem").status_code, 409)
        header = "Bearer " + result.json["token"]
        self.assertEqual(peers.grant(header), (config["id"], "metrics"))
        members.return_value = {"nodelist": ["a"]}
        self.assertEqual(self.client.get("/api/monitor-links/export", base_url="https://lab.test",
                                         headers={"Authorization": header}).status_code, 409)
        self.assertTrue(peers.pairing()["incoming"][0]["pending"])
        self.assertEqual(peers.grant(header, activate=True), (config["id"], "metrics"))
        revoke = dict(action="revoke", name="east", revision=pending["revision"])
        self.assertEqual(post(revoke).status_code, 409)
        current = peers.pairing()["incoming"][0]
        self.assertFalse(current["pending"])
        self.assertEqual(post(dict(revoke, revision=current["revision"])).status_code, 200)
        self.assertIsNone(peers.grant(header))
        self.assertEqual(json.loads(peers.CONFIG.read_text()), config)
        # Only completed changes are recorded, without the code or the token.
        self.assertEqual([call.args for call in self.record.call_args_list if call.args[0] != "access.refused"], [
            ("monitor.issue", "fixture", "east", {"scope": "metrics"}),
            ("monitor.redeem",),
            ("monitor.revoke", "fixture", "east", None),
        ])

    def test_entry_is_offered_only_when_there_is_infrastructure_to_show(self):
        self.enterContext(mock.patch.object(peers, "_OWNER", peers.os.geteuid()))
        members = self.enterContext(mock.patch.object(links.pve_mirror, "read_members"))
        self.enterContext(mock.patch.object(links, "cached_links", return_value={"links": []}))
        def offered(role="admin"):
            return self.send("GET", role=role).json.get("infrastructure", False)
        for value in (None, {"nodename": "a", "nodelist": None}, {"nodename": "a", "nodelist": {"a": {}}}):
            members.return_value = value
            self.assertFalse(offered())
        members.return_value = {"nodename": "a", "nodelist": {"a": {}, "b": {}}}
        self.assertTrue(offered())
        self.assertFalse(offered("reader"))
        members.return_value = {"nodename": "a", "nodelist": None}
        for config, expected in (({"id": "wrong"}, False), ({"id": "1" * 64}, True)):
            peers.CONFIG.write_text(json.dumps(config))
            peers.CONFIG.chmod(0o600)
            self.assertEqual(offered(), expected)
        self.assertFalse(offered("reader"))

    def test_first_failed_pairing_keeps_manual_access_and_allows_a_retry(self):
        config = self.enable_pairing()
        config["peers"] = {"manual": {"id": "5" * 64, "host": "manual.test", "port": 8008, "token": "6" * 64}}
        config["grants"] = {"north": {"scope": "both", "token": "7" * 64}}
        peers.CONFIG.write_text(json.dumps(config))
        request = dict(action="pair", name="west", code="3" * 64)

        def usable():
            self.assertEqual(peers.pairing()["targets"], ["west"])
            self.assertEqual(peers.pairing()["outgoing"], [])
            self.assertEqual(list(peers.peers()), ["manual"])
            self.assertEqual(peers.grant("Bearer " + "7" * 64), ("1" * 64, "both"))
        for error in (OSError, ValueError, peers.http.client.HTTPException):
            with mock.patch.object(peers, "_exchange", side_effect=error), self.assertRaises(error):
                peers.change(request)
            usable()
        # An empty file, as an interrupted first write leaves it, is no table yet.
        store = peers.CONFIG.with_name("monitor-pairings.sqlite")
        store.write_bytes(b"")
        usable()
        with mock.patch.object(peers, "_exchange", return_value="4" * 64):
            self.assertEqual(peers.change(request), {})
        self.assertEqual(sorted(peers.peers()), ["manual", "west"])

    def test_pairing_does_not_block_other_changes_during_the_exchange(self):
        config = self.enable_pairing()
        request = dict(action="pair", name="west", code="3" * 64)

        def exchange(*args):
            self.assertNotIn("west", peers.peers())
            peers.change(dict(action="issue", name="east", scope="metrics"))
            return "4" * 64
        with mock.patch.object(peers, "_exchange", side_effect=exchange):
            peers.change(request)
        self.assertEqual(peers.peers()["west"]["token"], "4" * 64)
        self.assertEqual(peers.pairing()["incoming"][0]["name"], "east")
        peers.change(dict(peers.pairing()["outgoing"][0], action="unlink"))

        def withdrawn(*args):
            # Root removes the approval while the other host answers.
            peers.CONFIG.write_text(json.dumps(dict(config, targets={})))
            return "4" * 64
        with mock.patch.object(peers, "_exchange", side_effect=withdrawn), self.assertRaises(ValueError):
            peers.change(request)
        self.assertEqual(peers.peers(), {})
        peers.CONFIG.write_text(json.dumps(config))
        self.assertEqual(peers.peers(), {})

    @unittest.skipUnless(shutil.which("openssl"), "openssl is required for TLS fixture generation")
    def test_private_ca_without_key_usage_is_accepted_and_names_are_still_checked(self):
        folder = self.path.parent
        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)
        # The CA that older Proxmox VE releases created: basicConstraints only.
        (folder / "ca.cnf").write_text("[req]\ndistinguished_name=dn\nx509_extensions=ca\nprompt=no\n[dn]\nCN=PVE\n"
                                       "[ca]\nbasicConstraints=critical,CA:TRUE\nsubjectKeyIdentifier=hash\n"
                                       "authorityKeyIdentifier=keyid:always\n")
        (folder / "leaf.ext").write_text("basicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1\n"
                                         "authorityKeyIdentifier=keyid\n")
        for ca in ("ca", "other"):
            openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-config", "ca.cnf",
                    "-keyout", ca + ".key", "-out", ca + ".pem")
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=node", "-keyout", "leaf.key", "-out", "leaf.csr")
        openssl("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-set_serial", "7",
                "-days", "2", "-extfile", "leaf.ext", "-out", "leaf.pem")
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(folder / "leaf.pem", folder / "leaf.key")
        listener = peers.socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def accept():
            while True:
                try:
                    client = listener.accept()[0]
                except OSError:
                    return
                try:
                    server.wrap_socket(client, server_side=True).close()
                except OSError:
                    client.close()
        threading.Thread(target=accept, daemon=True).start()

        def connect(ca, name="127.0.0.1"):
            context = peers._tls_context({"ca": str(folder / ca)})
            with peers.socket.create_connection(listener.getsockname(), timeout=5) as raw, \
                    context.wrap_socket(raw, server_hostname=name):
                return True
        self.assertTrue(connect("ca.pem"))
        for ca, name in (("ca.pem", "west.test"), ("ca.pem", "127.0.0.2"), ("other.pem", "127.0.0.1")):
            with self.assertRaises(ssl.SSLCertVerificationError):
                connect(ca, name)

    def test_pairing_deadline_and_simultaneous_redeem(self):
        from concurrent.futures import ThreadPoolExecutor
        config = self.enable_pairing()
        def issue():
            return dict(peers.change(dict(action="issue", name="east", scope="both")), destination=config["id"])
        with mock.patch.object(peers.time, "time", return_value=100):
            expired = issue()
        with mock.patch.object(peers.time, "time", return_value=400), self.assertRaises(ValueError):
            peers.redeem(expired)
        payload = issue()
        def attempt(_):
            try:
                return peers.redeem(payload)["token"]
            except ValueError:
                return None
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(attempt, range(4))), 1)

    def test_interrupted_pairing_expires_and_revocation_survives_missing_inventory(self):
        config = self.enable_pairing()
        with mock.patch.object(peers.time, "time", return_value=100):
            code = peers.change(dict(action="issue", name="east", scope="metrics"))
            result = peers.redeem(dict(code, destination=config["id"]))
            with mock.patch.object(links.pve_mirror, "read_members", return_value={"nodelist": ["a"]}), \
                    mock.patch.object(links, "infrastructure", return_value=dict(nodes=None, guests=None)):
                response = self.client.get("/api/monitor-links/infrastructure", base_url="https://lab.test",
                                           headers={"Authorization": "Bearer admin"})
                self.assertFalse(response.json["pairing"]["canIssue"])
                self.assertTrue(response.json["pairing"]["incoming"][0]["pending"])
        with mock.patch.object(peers.time, "time", return_value=401):
            self.assertIsNone(peers.grant("Bearer " + result["token"]))
            self.assertFalse(peers.pairing()["incoming"])

    def test_concurrent_pairing_reserves_destination_before_exchange(self):
        from concurrent.futures import ThreadPoolExecutor
        self.enable_pairing()
        def pair(digit):
            try:
                peers.change(dict(action="pair", name="west", code=digit * 64))
                return True
            except peers.sqlite3.Error:
                return False
        with mock.patch.object(peers, "_exchange", return_value="4" * 64) as exchange, ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(pair, "56")), 1)
            exchange.assert_called_once()

    def test_pairing_is_bound_to_root_target_and_identity(self):
        config = self.enable_pairing()
        request = dict(action="pair", name="west", code="3" * 64)
        with mock.patch.object(peers.http.client, "HTTPSConnection") as conn:
            for bad in (dict(request, name="saved"), dict(request, host="other")):
                with self.assertRaises(ValueError):
                    peers.change(bad)
            conn.assert_not_called()
            response = conn.return_value.getresponse.return_value
            response.status = 302
            with self.assertRaises(ValueError):
                peers.change(request)
            response.status = 200
            response.read.return_value = json.dumps(dict(id="0" * 64, token="4" * 64))
            with self.assertRaises(ValueError):
                peers.change(request)
            response.read.return_value = json.dumps(dict(id="2" * 64, token="4" * 64))
            valid = response.read.return_value
            response.read.return_value = valid + " " * 1025
            with self.assertRaises(ValueError):
                peers.change(request)
            response.read.return_value = valid
            self.assertEqual(peers.change(request), {})
            self.assertEqual(peers.peers()["west"]["token"], "4" * 64)
            self.assertNotIn("4" * 64, json.dumps(peers.pairing()))
            config["targets"]["west"]["host"] = "elsewhere.test"
            peers.CONFIG.write_text(json.dumps(config))
            self.assertEqual(peers.peers(), {})
            outgoing = peers.pairing()["outgoing"][0]
            peers.change(dict(outgoing, action="unlink"))
            self.assertEqual(peers.pairing()["outgoing"], [])

    def test_signed_in_readers_require_explicit_scopes_and_never_see_pairing(self):
        config = self.enable_pairing()
        static = {"id": "2" * 64, "host": "west.test", "port": 8008, "token": "3" * 64}
        config.update(peers={"west": static}, targets={})
        self.enterContext(mock.patch.object(peers, "_config", return_value=config))
        self.enterContext(mock.patch.object(links, "infrastructure",
            side_effect=lambda: dict(nodes=[{"name": "a"}], guests=[{"vmid": 100}], truncated=True)))
        cache = {"self": {}, "links": []}
        self.enterContext(mock.patch.object(links, "cached_links", return_value=cache))
        def get(suffix="/infrastructure"):
            return self.client.get("/api/monitor-links" + suffix, base_url="https://lab.test",
                                   headers={"Authorization": "Bearer reader"})
        self.assertEqual(get().status_code, 403)
        config["readerScopes"] = {"local": "both", static["id"]: "metrics"}
        self.assertTrue(get("").json["infrastructure"])
        self.assertNotIn("infrastructure", cache)
        with mock.patch.object(self.middleware, "verify_token_full", return_value=("plugin:test", "read_only")):
            self.assertEqual(get().status_code, 403)
            self.assertNotIn("infrastructure", get("").json)
        with mock.patch.object(peers, "reader_scopes", side_effect=[{"local": "both"}, {}]):
            self.assertEqual(get().status_code, 403)
        self.assertEqual(self.send("GET", "/infrastructure", role="reader").status_code, 403)
        for profile, allowed in [("custom:guests:", "inventory"), ("custom:node:", "metrics"),
                                 ("observer", "both"), ("custom:logs:", None)]:
            with mock.patch.object(self.middleware, "profile_for", return_value=profile):
                reply = get()
                if not allowed:
                    self.assertEqual(reply.status_code, 403)
                    continue
                self.assertEqual(reply.status_code, 200)
                self.assertNotIn("pairing", reply.json)
                self.assertEqual(reply.json["scope"], allowed)
                self.assertEqual(bool(reply.json["nodes"]), allowed != "inventory")
                self.assertEqual(bool(reply.json["guests"]), allowed != "metrics")
                self.assertEqual(reply.json["truncated"], allowed != "metrics")
                self.assertEqual(reply.json.get("peers", []), [] if allowed == "inventory" else ["west"])
        with mock.patch.object(peers, "read") as read:
            self.assertEqual(get("/infrastructure/other").status_code, 403)
            read.assert_not_called()
            read.return_value = dict(scope="both", guests=[{"name": "private"}], nodes=[{}], truncated=True)
            result = get("/infrastructure/west")
            self.assertEqual(result.status_code, 200)
            self.assertNotIn("private", result.get_data(as_text=True))
            self.assertFalse(result.json["truncated"])
            read.assert_called_once_with("west", reader_id=static["id"])
            read.return_value = dict(scope="inventory", guests=[], nodes=None)
            self.assertEqual(get("/infrastructure/west").status_code, 403)
            def revoke(*args, **kwargs):
                config.pop("readerScopes")
                return dict(scope="metrics", nodes=[{}])
            read.side_effect = revoke
            self.assertEqual(get("/infrastructure/west").status_code, 403)
            self.assertNotIn("infrastructure", get("").json)

    def test_sharing_requires_source_consent_for_each_grant(self):
        config = self.enable_pairing()
        for readers in (False, True):
            payload = peers.change(dict(action="issue", name="hub", scope="metrics", readers=readers))
            token = peers.redeem(dict(payload, destination=config["id"]))["token"]
            header = "Bearer " + token
            self.assertEqual(bool(peers.grant(header, reader=True)), readers)
            self.assertEqual(peers.grant(header), (config["id"], "metrics"))
            row = peers.pairing()["incoming"][0]
            self.assertEqual(row["readers"], readers)
            peers.change(dict(action="revoke", name="hub", revision=row["revision"]))
            self.assertIsNone(peers.grant(header, reader=True))
        with self.assertRaises(ValueError):
            peers.change(dict(action="issue", name="hub", scope="metrics", readers="true"))

    def test_monitor_origin_comes_only_from_local_configuration(self):
        source = dict(id="2" * 64, host="west.test", port=8008, token="3" * 64)
        config = {"id": "1" * 64, "peers": {"west": source}}
        body = dict(version=1, sampledAt=int(peers.time.time()), id=source["id"], scope="inventory",
                    nodes=None, guests=[], monitorUrl="https://remote.test/?token=private")
        with mock.patch.object(peers, "_config", return_value=config), \
                mock.patch.object(peers.http.client, "HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(body)
            self.assertEqual(peers.read("west")["monitorUrl"], "https://west.test:8008/")
            self.assertIsNone(peers.read("west", reader_id=source["id"]))
            response.read.return_value = json.dumps(dict(body, audience="readers"))
            self.assertIsNone(peers.read("west", reader_id="4" * 64))
            self.assertEqual(peers.read("west", reader_id=source["id"])["guests"], [])
            self.assertEqual(conn.return_value.request.call_args.args[1], "/api/monitor-links/export?audience=readers")

    def test_inventory_peers_are_explicit_and_never_come_from_saved_links(self):
        path = "/infrastructure/west"
        with mock.patch.object(links.pbs_manager, "is_pbs_host", return_value=False), \
                mock.patch.object(peers, "read", return_value=None) as collect:
            for role, status in [(None, 401), ("reader", 403)]:
                self.assertEqual(self.send("GET", path, role=role).status_code, status)
            with mock.patch.object(self.middleware, "access_mode", return_value="open"), \
                    mock.patch.object(self.middleware, "profile_for", return_value="admin"):
                self.assertEqual(self.send("GET", path).status_code, 403)
            self.assertEqual(self.send("GET", path + "?url=host").status_code, 400)
            collect.assert_not_called()
            self.assertEqual(self.send("GET", path).status_code, 503)
        self.assertIsNone(peers.read("saved"))

    def test_export_requires_secure_machine_grant_and_never_forwards(self):
        settings = {"id": "1" * 64, "grants": {"a": {"token": "2" * 64, "scope": "metrics"}}}
        def fetch(token="2" * 64, origin="https://lab.test"):
            return self.client.get("/api/monitor-links/export", base_url=origin,
                                   headers={"Authorization": "Bearer " + token})

        with mock.patch.object(peers, "_config", return_value=settings), \
                mock.patch.object(links.pbs_manager, "is_pbs_host", return_value=False), \
                mock.patch.object(links.pve_mirror, "read_members", return_value={"nodename": "a"}) as members, \
                mock.patch.dict(sys.modules, {"auth_manager": self.provider}), \
                mock.patch.object(links, "infrastructure") as collect, mock.patch.object(peers, "read") as read:
            self.assertEqual(fetch(origin="http://lab.test").status_code, 403)
            self.assertEqual(fetch("admin").status_code, 403)
            self.assertEqual(fetch("3" * 64).status_code, 403)
            with mock.patch.object(self.provider, "access_mode", return_value="open"):
                self.assertEqual(fetch().status_code, 403)
            with mock.patch.object(links.pve_mirror, "read_members", return_value={"nodelist": {"a": {}}}):
                self.assertEqual(fetch().status_code, 409)
            collect.assert_not_called()
            collect.side_effect = lambda: dict(nodes=[{"name": "a"}], guests=[{"vmid": 100, "node": "a"}], truncated=True)
            data = fetch().json
            self.assertIsNone(data["guests"])
            self.assertNotIn("token", data)
            self.assertEqual(data["nodes"], [{"name": "a"}])
            settings["grants"]["a"]["scope"] = "inventory"
            self.assertIsNone(fetch().json["nodes"])
            settings["grants"]["copy"] = dict(settings["grants"]["a"], scope="both")
            self.assertEqual(fetch().status_code, 403)
            del settings["grants"]["copy"]
            with mock.patch.object(self.provider, "access_mode", side_effect=["password", "open"]):
                self.assertEqual(fetch().status_code, 403)
            with mock.patch.object(links, "infrastructure", return_value={"nodes": None, "guests": [{"node": "b"}, {"node": "a"}]}):
                self.assertEqual(fetch().json["guests"], [{"node": "a"}])
            with mock.patch.object(links, "infrastructure", return_value={"nodes": [{"name": "b"}], "guests": None}):
                self.assertEqual(fetch().status_code, 409)
            members.side_effect = [{"nodename": "a"}, {"nodename": "b"}]
            self.assertEqual(fetch().status_code, 403)
            settings["grants"].clear()
            self.assertEqual(fetch().status_code, 403)
            read.assert_not_called()

    def test_remote_summary_checks_identity_age_shape_and_revocation(self):
        remote = dict(host="west.test", port=8008, id="2" * 64, token="3" * 64)
        config = {"id": "1" * 64, "peers": {"west": remote}}
        data = dict(id=remote["id"], sampledAt=100, version=1, scope="inventory", nodes=None, private="secret",
                    guests=[dict(vmid=100, type="lxc", name="demo", node="west", password="secret")])
        with mock.patch.object(peers, "_config", return_value=config), \
                mock.patch.object(peers.time, "time", return_value=100), \
                mock.patch.object(peers.http.client, "HTTPSConnection") as conn, \
                mock.patch.object(peers.ssl, "create_default_context"):
            response = conn.return_value.getresponse.return_value
            response.status = 302
            self.assertIsNone(peers.read("west"))
            response.status = 200
            for invalid in [dict(id="4" * 64), dict(sampledAt=500), dict(version=2), dict(scope="metrics"),
                            dict(guests=data["guests"] * 2), dict(guests=[{}])]:
                response.read.return_value = json.dumps(dict(data, **invalid)).encode()
                self.assertIsNone(peers.read("west"))
            response.read.return_value = json.dumps(data).encode()
            result = peers.read("west")
            self.assertEqual(result["guests"][0]["vmid"], 100)
            self.assertNotIn("secret", json.dumps(result))
            with mock.patch.object(peers, "_config", side_effect=[config, {}]):
                self.assertIsNone(peers.read("west"))
            conn.return_value.request.side_effect = TimeoutError
            self.assertIsNone(peers.read("west"))
            config["peers"]["duplicate"] = remote
            self.assertEqual(peers.peers(), {})

    def test_infrastructure_only_reads_local_inventory_as_signed_in_admin(self):
        path = "/infrastructure"
        with mock.patch.object(links.pbs_manager, "is_pbs_host", return_value=False) as pbs, \
                mock.patch.object(links, "infrastructure") as collect:
            for role, status in [(None, 401), ("reader", 403)]:
                self.assertEqual(self.send("GET", path, role=role).status_code, status)
            with mock.patch.object(self.middleware, "access_mode", return_value="open"), \
                    mock.patch.object(self.middleware, "profile_for", return_value="admin"):
                self.assertEqual(self.send("GET", path).status_code, 403)
            self.assertEqual(self.send("GET", path + "?url=other").status_code, 400)
            self.assertEqual(self.send("GET", path, {"node": "other"}).status_code, 400)
            pbs.return_value = True
            self.assertEqual(self.send("GET", path).status_code, 404)
            collect.assert_not_called()

    def test_infrastructure_minimal_projection_and_missing_metrics(self):
        nodes = [{"type": "node", "node": "one", "status": "online", "cpu": .25,
                  "mem": 0, "maxmem": 8192, "ip": "private", "level": "secret"},
                 {"type": "node", "node": "two", "status": "offline"}]
        guests = [{"type": "lxc", "vmid": 100, "node": "one", "name": "a\nb",
                   "status": "running", "tags": "private;OCI;app", "lock": "backup"},
                  {"type": "qemu", "vmid": 101, "node": "two", "tags": "oci"},
                  {"type": "lxc", "vmid": 102, "node": "one", "tags": "not-oci"},
                  {"type": "qemu", "vmid": 103, "node": "two", "template": 1}]
        with mock.patch.object(links.pbs_manager, "is_pbs_host", return_value=False), \
                mock.patch.object(links.pve_mirror, "cluster_resources_node", return_value=nodes), \
                mock.patch.object(links.pve_mirror, "cluster_resources_vm", return_value=guests), \
                mock.patch.object(links, "_load") as saved, mock.patch.object(links.time, "time", return_value=123.4):
            response = self.send("GET", "/infrastructure")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json, {
                "version": 1, "sampledAt": 123, "truncated": False,
                "nodes": [{"name": "one", "status": "online", "cpu": .25, "mem": 0, "maxmem": 8192},
                          {"name": "two", "status": "offline", "cpu": None, "mem": None, "maxmem": None}],
                "guests": [
                    {"type": "lxc", "vmid": 100, "node": "one", "name": "ab", "status": "running", "oci": True},
                    {"type": "qemu", "vmid": 101, "node": "two", "name": "", "status": "unknown", "oci": False},
                    {"type": "lxc", "vmid": 102, "node": "one", "name": "", "status": "unknown", "oci": False},
                ]})
            self.assertEqual(self.send("GET", "/infrastructure").json, response.json)
            saved.assert_not_called()
            links._probe.assert_not_called()
            links.refresh.assert_not_called()

    def test_infrastructure_uses_active_guest_names_and_templates_between_samples(self):
        root = self.path.parent
        ids = {str(vmid): {"node": "one", "type": "lxc" if vmid in (100, 103) else "qemu"}
               for vmid in range(100, 105)}
        (root / ".members").write_text(json.dumps({"nodename": "one"}))
        (root / ".vmlist").write_text(json.dumps({"ids": ids}))
        (root / ".rrd").write_text("pve-vm-9.0/101:0:former:stopped:0\n"
                                   "pve-vm-9.0/104:0:fallback:stopped:0\n")
        ct, vm = root / "nodes/one/lxc", root / "nodes/one/qemu-server"
        ct.mkdir(parents=True)
        vm.mkdir()
        (ct / "100.conf").write_text("hostname: files\ntags: oci\n[snapshot]\ntemplate: 1\n")
        (vm / "101.conf").write_text("name: current\n[PENDING]\nname: later\ntemplate: 1\n")
        (vm / "102.conf").write_text("name: base-vm\ntemplate: 1\n")
        (ct / "103.conf").write_text("hostname: base-ct\ntemplate: 1\n")

        with mock.patch.object(links.pbs_manager, "is_pbs_host", return_value=False), \
                mock.patch.object(links.pve_mirror, "PVE_DIR", str(root)):
            def inventory():
                return {row["vmid"]: row["name"] for row in self.send("GET", "/infrastructure").json["guests"]}

            self.assertEqual(inventory(), {100: "files", 101: "current", 104: "fallback"})
            (ct / "100.conf").write_text("hostname: archive\ntemplate: 0\n")
            (vm / "101.conf").write_text("name: current\ntemplate: 1\n")
            self.assertEqual(inventory(), {100: "archive", 104: "fallback"})
            # The VM name was cleared and the CT template's VMID was reused.
            (root / ".rrd").write_text("pve-vm-9.0/101:0:former:stopped:0\n"
                                       "pve-vm-9.0/103:0:base-ct:stopped:1\n"
                                       "pve-vm-9.0/104:0:fallback:stopped:0\n")
            (vm / "101.conf").write_text("memory: 512\n[PENDING]\nname: later\ntemplate: 1\n")
            (ct / "103.conf").write_text("hostname: replacement\n[old]\ntemplate: 1\n")
            self.assertEqual(inventory(), {100: "archive", 101: "VM 101", 103: "replacement", 104: "fallback"})
            (ct / "103.conf").write_text("memory: 512\n[old]\nhostname: replacement\n")
            self.assertEqual(inventory()[103], "CT103")
            for enabled, disabled in (("On", "off"), ("yes", "No"), ("TRUE", "False")):
                with self.subTest(template=enabled):
                    (vm / "101.conf").write_text(f"name: test-vm\ntemplate: {enabled}\n")
                    (ct / "103.conf").write_text(f"hostname: test-ct\ntemplate: {enabled}\n")
                    self.assertEqual(inventory(), {100: "archive", 104: "fallback"})
                    (vm / "101.conf").write_text(f"name: test-vm\ntemplate: {disabled}\n")
                    (ct / "103.conf").write_text(f"hostname: test-ct\ntemplate: {disabled}\n")
                    self.assertEqual(inventory(), {100: "archive", 101: "test-vm", 103: "test-ct", 104: "fallback"})
            # The normal pvesh mirror still reports the sample as it was.
            rows = {row["vmid"]: row for row in links.pve_mirror.cluster_resources_vm()}
            self.assertNotIn("name", rows[100])
            self.assertEqual((rows[101]["name"], rows[101]["template"]), ("former", 0))
            self.assertEqual((rows[103]["name"], rows[103]["template"]), ("base-ct", 1))

    def test_infrastructure_keeps_empty_partial_and_unavailable_distinct(self):
        with mock.patch.object(links.pbs_manager, "is_pbs_host", return_value=False), \
                mock.patch.object(links.pve_mirror, "cluster_resources_node", return_value=None) as nodes, \
                mock.patch.object(links.pve_mirror, "cluster_resources_vm", return_value=[]) as guests:
            def read():
                return self.send("GET", "/infrastructure")

            partial = read()
            self.assertIsNone(partial.json["nodes"])
            self.assertEqual(partial.json["guests"], [])
            guests.side_effect = OSError("private")
            failed = read()
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(failed.json, {"error": "infrastructure_unavailable"})
            self.assertEqual(failed.headers["Cache-Control"], "no-store")
            nodes.return_value = [{"type": "node", "node": "one"}]
            self.assertIsNone(read().json["guests"])
            guests.side_effect = None
            guests.return_value = [{"type": "lxc", "node": "one", "vmid": n} for n in range(100, 2101)]
            guests.return_value[0]["template"] = 1
            self.assertFalse(read().json["truncated"])
            guests.return_value[0]["template"] = 0
            restored = read()
            self.assertTrue(restored.json["truncated"])
            self.assertEqual(len(restored.json["guests"]), 2000)

    def test_validation_errors_preserve_english_status_and_have_stable_codes_without_effects(self):
        cases = [
            ("POST", "", None, "Invalid request.", "monitor_link_invalid_request"),
            ("PATCH", "/manual:saved", [], "Invalid request.", "monitor_link_invalid_request"),
            ("POST", "", {"url": " "}, "Enter the address of the Monitor.", "monitor_link_address_required"),
            ("POST", "", {"url": "ftp://example.test"}, "The address must start with http:// or https:// and name a host.", "monitor_link_invalid_address"),
            ("POST", "", {"url": "https://user:pass@example.test"}, "The address must not contain a user or password.", "monitor_link_address_credentials"),
            ("PATCH", "/manual:saved", {"name": "Unsaved", "url": "https://example.test:99999"}, "The port of the address is not valid.", "monitor_link_invalid_port"),
            ("PATCH", "/cluster:node", {"url": "ftp://example.test"}, "The address must start with http:// or https:// and name a host.", "monitor_link_invalid_address"),
            ("POST", "", {"url": "https://saved.test/path"}, "This address is already in the list.", "monitor_link_duplicate"),
            ("PATCH", "/manual:absent", {"url": "https://new.test"}, "Node not found.", "monitor_link_not_found"),
            ("PATCH", "/other:node", {}, "Node not found.", "monitor_link_not_found"),
            ("DELETE", "/cluster:node", None, "Only nodes added by hand can be removed; detected ones can be hidden.", "monitor_link_detected_remove"),
        ]
        for case in cases:
            with self.subTest(case=case):
                self.rejected(*case)

    def test_host_whitespace_rejects_the_whole_change_and_allows_retry(self):
        for method, path, address in [
            ("POST", "", "bad host"),
            ("POST", "", "https://[bad host]"),
            ("PATCH", "/manual:saved", "https://bad host:8008"),
            ("PATCH", "/cluster:node", "http://bad\thost.lan"),
            ("PATCH", "/pbs:backup", "https://bad\u00a0host"),
        ]:
            with self.subTest(path=path):
                self.rejected(method, path, {"url": address, "name": "Office node"},
                              "The address must start with http:// or https:// and name a host.",
                              "monitor_link_invalid_address")
        response = self.send("PATCH", "/manual:saved", {"url": "office.lan:8008", "name": "Office node"})
        self.assertEqual(response.json, {"success": True})
        row = links._load()["manual"][0]
        self.assertEqual((row["url"], row["name"]), ("https://office.lan:8008", "Office node"))
        links.refresh.assert_called_once_with()

    def test_limit_uses_actual_count_and_preserves_previous_file(self):
        with mock.patch.object(links, "MAX_MANUAL", 1):
            self.rejected("POST", "", {"url": "https://new.test"}, "At most 1 nodes can be added.",
                          "monitor_link_limit", {"count": 1})

    def test_write_failure_is_localizable_without_leaking_filesystem_details(self):
        for method, path, payload in [("POST", "", {"url": "https://new.test"}),
                                      ("PATCH", "/manual:saved", {"name": "Unsaved"}),
                                      ("DELETE", "/manual:saved", None)]:
            with self.subTest(method=method), mock.patch.object(links.os, "replace", side_effect=OSError("private path details")):
                before = self.path.read_bytes()
                response = self.send(method, path, payload)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(response.json, {"error": "Could not save the node list.", "code": "monitor_links_save_failed"})
                self.assertEqual(self.path.read_bytes(), before)
                links.refresh.assert_not_called()
                links._probe.assert_not_called()

    def test_successful_crud_and_detected_hide_reset_keep_existing_contract(self):
        response = self.send("POST", payload={"name": "New", "url": "new.test:8008/path", "product": "pbs"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json), {"success", "key"})
        key = response.json["key"]
        self.assertTrue(key.startswith("manual:"))
        row = links._load()["manual"][-1]
        self.assertEqual((row["url"], row["product"]), ("https://new.test:8008", "pbs"))
        self.assertEqual(self.send("PATCH", "/" + key, {"url": "http://changed.test"}).json, {"success": True})
        self.assertEqual(links._load()["manual"][-1]["url"], "http://changed.test")
        self.assertEqual(self.send("PATCH", "/cluster:node", {"url": "https://override.test", "hidden": True}).json, {"success": True})
        self.assertEqual(self.send("PATCH", "/cluster:node", {"url": "", "hidden": False}).json, {"success": True})
        self.assertEqual(links._load()["overrides"], {"cluster:node": {"hidden": False}})
        self.assertEqual(self.send("DELETE", "/" + key).json, {"success": True})
        self.assertEqual(links._load()["manual"], self.previous["manual"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(links.refresh.call_count, 5)
        links._probe.assert_not_called()

    def test_existing_read_and_admin_decorators_still_guard_routes_before_effects(self):
        with mock.patch.object(links, "cached_links", return_value={"self": {}, "links": []}) as cached, \
                mock.patch.object(links, "_save") as save:
            for method, path in [("POST", ""), ("PATCH", "/manual:saved"), ("DELETE", "/manual:saved")]:
                for role, status in [(None, 401), ("reader", 403)]:
                    self.assertEqual(self.send(method, path, {"url": "https://new.test"}, role).status_code, status)
            self.assertEqual(self.send("GET", role=None).status_code, 401)
            self.assertEqual(self.send("GET", "?all=1", role="reader").status_code, 200)
            cached.assert_called_once_with(include_hidden=True)
            save.assert_not_called()
            links.refresh.assert_not_called()
            links._probe.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text()), self.previous)


if __name__ == "__main__":
    unittest.main()
