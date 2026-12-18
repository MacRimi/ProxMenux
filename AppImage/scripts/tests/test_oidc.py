"""OIDC protocol/Flask integration tests using real RSA/EC signatures, no external IdP."""

import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from cryptography.hazmat.primitives.asymmetric import rsa, ec
from flask import Flask
import jwt
import pyotp
import requests
import auth_manager
import catalog_collections as collections
import jwt_middleware
import oidc_manager as oidc
from flask_oidc_routes import oidc_bp


class AppImagePackagingTests(unittest.TestCase):
    def test_oidc_imports_load_from_the_packaged_modules(self):
        def local_imports(module):
            tree = ast.parse((SCRIPTS / f"{module}.py").read_text())
            names = set()
            for statement in tree.body:
                if isinstance(statement, ast.Import):
                    names.update(alias.name for alias in statement.names)
                elif isinstance(statement, ast.ImportFrom) and statement.module:
                    names.add(statement.module)
            return {name for name in names if (SCRIPTS / f"{name}.py").is_file()}

        self.assertIn("flask_oidc_routes", local_imports("flask_server"))
        pending, modules = {"flask_oidc_routes"}, set()
        while pending:
            module = pending.pop()
            modules.add(module)
            pending.update(local_imports(module) - modules)
        self.assertTrue({"oidc_manager", "auth_manager", "jwt_middleware"} <= modules)
        builder = (SCRIPTS / "build_appimage.sh").read_text()
        commands = []
        for module in sorted(modules):
            command = re.search(
                r'^cp "\$SCRIPT_DIR/' + re.escape(module) + r'\.py" "\$APP_DIR/usr/bin/".*$',
                builder, re.M)
            self.assertIsNotNone(command, f"AppImage does not ship imported module {module}")
            commands.append(command.group(0))
            if module in {"flask_oidc_routes", "oidc_manager"}:
                self.assertNotIn("||", command.group(0), f"Required OIDC module {module} must fail the build if missing")

        # Execute the shipped copy commands, then import in a fresh interpreter
        # outside the source tree so development paths cannot hide missing files.
        with tempfile.TemporaryDirectory() as directory:
            packaged = Path(directory) / "usr/bin"
            packaged.mkdir(parents=True)
            environment = {**os.environ, "SCRIPT_DIR": str(SCRIPTS), "APP_DIR": directory}
            subprocess.run(["bash", "-e", "-c", "\n".join(commands)], env=environment, check=True)
            subprocess.run([sys.executable, "-B", "-c", """
import importlib, pathlib, sys
packaged = pathlib.Path(sys.argv[1]).resolve()
sys.path.insert(0, str(packaged))
for name in sys.argv[2:]:
    module = importlib.import_module(name)
    assert pathlib.Path(module.__file__).resolve() == packaged / (name + '.py'), name
""", str(packaged), *sorted(modules)], cwd=directory, check=True)


class OIDCTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.ec_key = ec.generate_private_key(ec.SECP256R1())
        cls.password = "LocalRecoveryPassword42!"
        cls.password_hash = auth_manager.hash_password(cls.password)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patch = mock.patch.multiple(auth_manager, CONFIG_DIR=self.root,
                                    AUTH_CONFIG_FILE=self.root / "auth.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.local = {"enabled": True, "configured": True, "username": "local-admin",
                      "password_hash": self.password_hash, "jwt_secret": "s" * 48,
                      "api_tokens": [], "revoked_tokens": []}
        auth_manager.save_auth_config(self.local)
        auth_manager._invalidate_revoked_cache()
        oidc._flows.clear()
        oidc._exchanges.clear()
        oidc._documents.clear()
        self.config = {"enabled": True, "provider_name": "Test IdP",
                       "issuer": "https://identity.test/application/o/monitor/",
                       "public_url": "https://monitor.test", "client_id": "monitor-client",
                       "client_secret": "private-client-secret", "allowed_subjects": ["subject-1"],
                       "token_auth_method": "client_secret_basic"}
        self.claim_overrides = {}
        self.omit_claims = set()
        self.algorithm = "RS256"
        self.signing_key = self.rsa_key
        self.metadata_overrides = {}
        self.jwks_override = None
        self.token_response = None
        self.nonce = ""
        self.challenge = ""
        network = mock.patch.object(requests, "request", side_effect=self.provider_request)
        self.network = network.start()
        self.addCleanup(network.stop)
        oidc.save_config(self.config)
        self.app = Flask(__name__)
        self.app.register_blueprint(oidc_bp)
        self.client = self.app.test_client()

    def provider_request(self, method, url, **kwargs):
        self.assertEqual(kwargs["timeout"], 10)
        self.assertFalse(kwargs["allow_redirects"])
        if url.endswith("/.well-known/openid-configuration"):
            self.assertEqual(method, "GET")
            document = {
                "issuer": self.config["issuer"],
                "authorization_endpoint": "https://identity.test/authorize",
                "token_endpoint": "https://identity.test/token",
                "jwks_uri": "https://identity.test/jwks",
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "id_token_signing_alg_values_supported": ["RS256", "ES256"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post", "none"],
                **self.metadata_overrides,
            }
        elif url.endswith("/jwks"):
            self.assertEqual(method, "GET")
            rsa_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.rsa_key.public_key(), as_dict=True)
            ec_jwk = jwt.algorithms.ECAlgorithm.to_jwk(self.ec_key.public_key(), as_dict=True)
            document = self.jwks_override or {"keys": [
                {**rsa_jwk, "kid": "rsa-key", "alg": "RS256", "use": "sig"},
                {**ec_jwk, "kid": "ec-key", "alg": "ES256", "use": "sig"},
            ]}
        elif url.endswith("/token"):
            self.assertEqual(method, "POST")
            form = kwargs["data"]
            self.assertEqual(form["grant_type"], "authorization_code")
            self.assertEqual(form["code"], "provider-code")
            self.assertEqual(form["redirect_uri"], self.config["public_url"] + "/api/auth/oidc/callback")
            actual = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
            self.assertEqual(actual, self.challenge)
            method = self.config["token_auth_method"]
            if method == "client_secret_basic":
                self.assertEqual(kwargs["auth"], (self.config["client_id"], self.config["client_secret"]))
                self.assertNotIn("client_secret", form)
            else:
                self.assertNotIn("auth", kwargs)
                self.assertEqual(form["client_id"], self.config["client_id"])
                if method == "client_secret_post":
                    self.assertEqual(form["client_secret"], self.config["client_secret"])
                else:
                    self.assertNotIn("client_secret", form)
            payload = {"iss": self.config["issuer"], "aud": self.config["client_id"],
                       "sub": "subject-1", "exp": int(time.time()) + 300,
                       "iat": int(time.time()), "nonce": self.nonce, **self.claim_overrides}
            for name in self.omit_claims:
                payload.pop(name, None)
            key = self.signing_key if self.algorithm == "RS256" else self.ec_key
            document = self.token_response or {"id_token": jwt.encode(
                payload, key, algorithm=self.algorithm,
                headers={"kid": "rsa-key" if self.algorithm == "RS256" else "ec-key"})}
        else:
            raise AssertionError("Unexpected outbound request: " + url)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(document).encode()
        return response

    def begin(self):
        location, binding = oidc.begin_login()
        parameters = parse_qs(urlsplit(location).query)
        self.nonce = parameters["nonce"][0]
        self.challenge = parameters["code_challenge"][0]
        self.assertEqual(parameters["code_challenge_method"], ["S256"])
        self.assertEqual(parameters["response_type"], ["code"])
        return parameters["state"][0], binding

    def finish(self):
        state, binding = self.begin()
        location = oidc.finish_login(state, binding, "provider-code")
        return parse_qs(urlsplit(location).fragment)["oidc_code"][0], binding

    def request_identity(self, token):
        """Resuelve la identidad como lo hace una petición autenticada real."""
        with self.app.test_request_context(headers={"Authorization": "Bearer " + token}):
            mode, identity, error = jwt_middleware.request_identity()
        self.assertIsNone(error)
        self.assertEqual(mode, "password")
        return identity

    def test_signed_code_flow_creates_a_monitor_session(self):
        for method in ("client_secret_basic", "client_secret_post", "none"):
            with self.subTest(method=method):
                self.config["token_auth_method"] = method
                oidc.save_config(self.config)
                ticket, binding = self.finish()
                token = oidc.exchange(ticket, binding)
                # The subject is its own identity, not the local account.
                verified = auth_manager.verify_token(token)
                self.assertEqual(verified, "oidc:subject-1")
                self.assertEqual(auth_manager.verify_token_full(token), ("oidc:subject-1", "full_admin"))
                payload = jwt.decode(token, "s" * 48, algorithms=["HS256"],
                                     audience=auth_manager.JWT_AUDIENCE,
                                     issuer=auth_manager.JWT_ISSUER)
                self.assertEqual(payload["oidc_issuer"], self.config["issuer"])
                self.assertEqual(payload["oidc_sub"], "subject-1")
                self.assertEqual(auth_manager.account_owner_key(verified),
                                 auth_manager.oidc_owner_key(self.config["issuer"], "subject-1"))
                with self.assertRaises(oidc.OIDCError):
                    oidc.exchange(ticket, binding)

    def test_legacy_oidc_session_without_issuer_is_rejected(self):
        token = oidc.exchange(*self.finish())
        payload = jwt.decode(token, "s" * 48, algorithms=["HS256"],
                             audience=auth_manager.JWT_AUDIENCE,
                             issuer=auth_manager.JWT_ISSUER)
        payload.pop("oidc_issuer")
        legacy = jwt.encode(payload, "s" * 48, algorithm="HS256")

        # Sin emisor no hay una pareja (issuer, sub) segura: se pide otro login.
        self.assertEqual(auth_manager.verify_token_full(legacy), (None, None))
        local = auth_manager.generate_token("local-admin")
        self.assertEqual(auth_manager.verify_token(local), "local-admin")

    def test_existing_local_oidc_name_and_oidc_subject_are_isolated(self):
        config = auth_manager.load_auth_config()
        reserved = auth_manager._new_user("oidc:alice", self.password_hash, "operator",
                                         uid="api-oidc-alice",
                                         collection_owner="collections-oidc-alice")
        config["users"].append(reserved)
        self.assertTrue(auth_manager.save_auth_config(config))
        self.config["allowed_subjects"] = ["alice"]
        self.config["subject_profiles"] = {
            "alice": {"name": "Alice OIDC", "profile": "observer", "custom": None},
        }
        self.claim_overrides = {"sub": "alice"}
        oidc.save_config(self.config)
        local_token = auth_manager.generate_token("oidc:alice")
        oidc_token = oidc.exchange(*self.finish())
        local_name, local_scope = auth_manager.verify_token_full(local_token)
        oidc_name, oidc_scope = auth_manager.verify_token_full(oidc_token)

        # Ambos nombres visibles coinciden, pero sus identidades verificadas no.
        self.assertEqual((str(local_name), str(oidc_name)), ("oidc:alice", "oidc:alice"))
        self.assertEqual(auth_manager.profile_for("password", local_name, local_scope), "operator")
        self.assertEqual(auth_manager.profile_for("password", oidc_name, oidc_scope), "observer")
        local_owner = auth_manager.account_owner_key(local_name)
        oidc_owner = auth_manager.account_owner_key(oidc_name)
        # El owner de colecciones es independiente del uid usado por los tokens API.
        self.assertEqual(local_owner, "local:collections-oidc-alice")
        self.assertNotEqual(local_owner, "local:api-oidc-alice")
        self.assertEqual(oidc_owner, auth_manager.oidc_owner_key(self.config["issuer"], "alice"))
        self.assertNotEqual(local_owner, oidc_owner)
        # La cadena antigua sigue resolviendo la cuenta local ya existente.
        self.assertEqual(auth_manager.account_owner_key("oidc:alice"), local_owner)
        self.assertEqual(auth_manager.profile_for("password", "oidc:alice", "full_admin"), "operator")
        self.assertFalse(auth_manager.is_auth_config_invalid(auth_manager.load_auth_config()))

        local_identity = self.request_identity(local_token)
        oidc_identity = self.request_identity(oidc_token)
        self.assertEqual((local_identity["profile"], local_identity["owner"]),
                         ("operator", local_owner))
        self.assertEqual((oidc_identity["profile"], oidc_identity["owner"]),
                         ("observer", oidc_owner))

        with mock.patch.object(collections, "DB_PATH", str(self.root / "collections.db")):
            local_saved = collections.list_collections(local_owner)[0]
            collections.set_item(local_owner, local_saved["id"], "oci:local", True)
            oidc_saved = collections.list_collections(oidc_owner)[0]
            self.assertEqual(oidc_saved["item_keys"], [])
            collections.set_item(oidc_owner, oidc_saved["id"], "oci:oidc", True)
            self.assertEqual(collections.list_collections(local_owner)[0]["item_keys"], ["oci:local"])
            self.assertEqual(collections.list_collections(oidc_owner)[0]["item_keys"], ["oci:oidc"])
            with self.assertRaises(collections.CollectionError) as raised:
                collections.set_item(oidc_owner, local_saved["id"], "oci:stolen", True)
            self.assertEqual(raised.exception.code, "not_found")

    def test_same_subject_at_two_issuers_never_shares_owner_data(self):
        self.config["allowed_subjects"] = ["alice"]
        self.claim_overrides = {"sub": "alice"}
        oidc.save_config(self.config)
        with mock.patch.object(collections, "DB_PATH", str(self.root / "collections.db")):
            first_token = oidc.exchange(*self.finish())
            first_name = auth_manager.verify_token(first_token)
            first_owner = auth_manager.account_owner_key(first_name)
            first_saved = collections.list_collections(first_owner)[0]
            collections.set_item(first_owner, first_saved["id"], "oci:first", True)

            self.config["issuer"] = "https://other-identity.test/issuer"
            oidc.save_config(self.config)
            self.assertIsNone(auth_manager.verify_token(first_token))
            second_token = oidc.exchange(*self.finish())
            second_name = auth_manager.verify_token(second_token)
            second_owner = auth_manager.account_owner_key(second_name)
            self.assertNotEqual(first_owner, second_owner)
            second_saved = collections.list_collections(second_owner)[0]
            self.assertEqual(second_saved["item_keys"], [])
            collections.set_item(second_owner, second_saved["id"], "oci:second", True)
            self.assertEqual(collections.list_collections(first_owner)[0]["item_keys"], ["oci:first"])
            self.assertEqual(collections.list_collections(second_owner)[0]["item_keys"], ["oci:second"])

    def test_ec_provider_signature_is_supported(self):
        self.algorithm = "ES256"
        ticket, binding = self.finish()
        self.assertEqual(auth_manager.verify_token(oidc.exchange(ticket, binding)), "oidc:subject-1")

    def test_wrong_signature_is_rejected(self):
        self.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with self.assertRaises(oidc.OIDCError):
            self.finish()
        self.assertEqual(oidc._exchanges, {})

    def test_unsigned_and_symmetric_provider_tokens_are_rejected(self):
        for algorithm, key in (("none", None), ("HS256", "attacker-secret" * 4)):
            with self.subTest(algorithm=algorithm):
                self.token_response = {"id_token": jwt.encode(
                    {"sub": "subject-1"}, key, algorithm=algorithm, headers={"kid": "rsa-key"})}
                with self.assertRaises(oidc.OIDCError):
                    self.finish()
        self.assertEqual(oidc._exchanges, {})

    def test_callback_without_browser_cookie_cannot_complete_login(self):
        state, _ = self.begin()
        result = self.client.get("/api/auth/oidc/callback", base_url="https://monitor.test",
                                 query_string={"state": state, "code": "provider-code"})
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.location, "https://monitor.test/#oidc_error=login_failed")
        self.assertEqual(oidc._exchanges, {})

    def test_invalid_claims_are_rejected(self):
        for claims in ({"iss": "https://other.test"}, {"aud": "another-client"},
                       {"sub": "unlisted-subject"}, {"nonce": "wrong-nonce"},
                       {"exp": int(time.time()) - 60}, {"iat": int(time.time()) + 120},
                       {"aud": ["monitor-client", "other"]}, {"azp": "another-client"}):
            with self.subTest(claims=claims):
                self.claim_overrides = claims
                with self.assertRaises(oidc.OIDCError):
                    self.finish()
                self.assertEqual(oidc._exchanges, {})

    def test_missing_required_claims_are_rejected(self):
        for claim in ("iss", "aud", "sub", "nonce", "exp", "iat"):
            with self.subTest(claim=claim):
                self.omit_claims = {claim}
                with self.assertRaises(oidc.OIDCError):
                    self.finish()

    def test_missing_id_token_cannot_be_replaced_by_userinfo(self):
        self.token_response = {"access_token": "not-an-id-token", "sub": "subject-1"}
        with self.assertRaises(oidc.OIDCError):
            self.finish()

    def test_browser_binding_and_state_are_required(self):
        state, binding = self.begin()
        for bad_state, bad_binding in (("unknown-state", binding), (state, "wrong-browser"), (state, "ñ")):
            with self.subTest(state=bad_state, binding=bad_binding):
                with self.assertRaises(oidc.OIDCError):
                    oidc.finish_login(bad_state, bad_binding, "provider-code")
        oidc.finish_login(state, binding, "provider-code")
        with self.assertRaises(oidc.OIDCError):
            oidc.finish_login(state, binding, "provider-code")

    def test_expired_flow_and_exchange_are_rejected(self):
        state, binding = self.begin()
        oidc._flows[state]["expires"] = 0
        with self.assertRaises(oidc.OIDCError):
            oidc.finish_login(state, binding, "provider-code")
        ticket, binding = self.finish()
        with self.assertRaises(oidc.OIDCError):
            oidc.exchange(ticket, "wrong-browser")
        oidc._exchanges[ticket]["expires"] = 0
        with self.assertRaises(oidc.OIDCError):
            oidc.exchange(ticket, binding)

    def test_configuration_change_revokes_oidc_but_preserves_local_login(self):
        ticket, binding = self.finish()
        oidc_token = oidc.exchange(ticket, binding)
        local_token = auth_manager.generate_token("local-admin")
        oidc.save_config({**self.config, "allowed_subjects": ["different-subject"]})
        self.assertIsNone(auth_manager.verify_token(oidc_token))
        self.assertEqual(auth_manager.verify_token_full(oidc_token), (None, None))
        self.assertEqual(auth_manager.verify_token(local_token), "local-admin")
        oidc.save_config({"enabled": False})
        success, _, requires_totp, _ = auth_manager.authenticate("local-admin", self.password)
        self.assertTrue(success)
        self.assertFalse(requires_totp)

    def test_each_subject_has_its_profile_and_never_the_local_account(self):
        token = oidc.exchange(*self.finish())
        # Without a choice a subject administers, as every subject did before.
        self.assertEqual(auth_manager.profile_for("password", "oidc:subject-1", "full_admin"), "admin")
        oidc.save_config({**self.config, "subject_profiles": {
            "subject-1": {"name": "Ana", "profile": "custom",
                          "custom": {"areas": ["general", "backup"], "actions": ["backup"]}},
            "not-allowed": {"name": "x", "profile": "admin"}}})
        token = oidc.exchange(*self.finish())  # saving revokes earlier sessions
        self.assertEqual(auth_manager.profile_for("password", "oidc:subject-1", "full_admin"),
                         "custom:general,backup:backup")
        self.assertNotIn("not-allowed", oidc.public_config()["subject_profiles"])
        profile = auth_manager.get_user_profile("oidc:subject-1")
        self.assertEqual((profile["display_name"], profile["local"]), ("Ana", False))
        # Its own decorations are kept apart and never touch the local account.
        local_before = auth_manager.get_user_profile("local-admin")["display_name"]
        self.assertEqual(auth_manager.set_display_name("Mallory", "oidc:subject-1"),
                         (True, "Display name updated"))
        self.assertEqual(auth_manager.get_user_profile("oidc:subject-1")["display_name"], "Mallory")
        self.assertEqual(auth_manager.get_user_profile("local-admin")["display_name"], local_before)
        self.assertIsNone(auth_manager.find_user("oidc:subject-1"))
        with self.assertRaises(oidc.OIDCError):
            oidc.save_config({**self.config, "subject_profiles": {"subject-1": {"profile": "custom",
                              "custom": {"areas": ["general"], "actions": ["admin"]}}}})
        self.assertTrue(token)

    def test_existing_password_totp_still_applies_to_local_login(self):
        secret = pyotp.random_base32()
        auth_manager.save_auth_config({**self.local, "totp_enabled": True, "totp_secret": secret})
        success, _, requires_totp, _ = auth_manager.authenticate("local-admin", self.password)
        self.assertFalse(success)
        self.assertTrue(requires_totp)
        success, _, _, _ = auth_manager.authenticate("local-admin", self.password, pyotp.TOTP(secret).now())
        self.assertTrue(success)

    def test_config_validates_discovery_and_protects_secrets(self):
        self.assertEqual(stat.S_IMODE((self.root / "oidc.json").stat().st_mode), 0o600)
        self.assertNotIn("client_secret", oidc.public_config())
        self.assertTrue(oidc.public_config()["has_client_secret"])
        original = (self.root / "oidc.json").read_bytes()
        for changes in ({"issuer": "http://identity.test"}, {"allowed_subjects": []},
                        {"public_url": "https://user:pass@monitor.test"}, {"issuer": None}):
            with self.subTest(changes=changes), self.assertRaises(oidc.OIDCError):
                oidc.save_config({**self.config, **changes})
            self.assertEqual((self.root / "oidc.json").read_bytes(), original)
        self.metadata_overrides = {"issuer": "https://different.test"}
        with self.assertRaises(oidc.OIDCError):
            oidc.save_config(self.config)

    def test_a_provider_with_an_internal_ca_is_verified_against_the_host_store(self):
        with tempfile.TemporaryDirectory() as folder:
            store = os.path.join(folder, "ca-certificates.crt")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("REQUESTS_CA_BUNDLE", None)
                with mock.patch.object(oidc, "SYSTEM_CA_BUNDLE", store):
                    self.assertIs(oidc._ca_bundle(), True)  # no host store: the bundle of requests
                    Path(store).write_text("fixture")
                    self.assertEqual(oidc._ca_bundle(), store)
                    with mock.patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": "/explicit.pem"}):
                        self.assertEqual(oidc._ca_bundle(), "/explicit.pem")
                    seen = []
                    def request(method, url, **kwargs):
                        seen.append(kwargs["verify"])
                        raise requests.Timeout("fixture")
                    with mock.patch.object(requests, "request", side_effect=request):
                        with self.assertRaises(oidc.OIDCError):
                            oidc.save_config(self.config)
                    self.assertEqual(seen, [store])

    def test_provider_errors_do_not_reveal_credentials(self):
        with mock.patch.object(requests, "request", side_effect=requests.Timeout("private-client-secret")):
            with self.assertRaises(oidc.OIDCError) as caught:
                oidc.save_config(self.config)
        self.assertNotIn("private-client-secret", str(caught.exception))

    def test_flask_browser_redirect_and_single_use_exchange(self):
        start = self.client.get("/api/auth/oidc/start", base_url="https://monitor.test")
        self.assertEqual(start.status_code, 302)
        cookie = start.headers["Set-Cookie"]
        for attribute in ("Secure", "HttpOnly", "SameSite=Lax"):
            self.assertIn(attribute, cookie)
        parameters = parse_qs(urlsplit(start.location).query)
        self.nonce = parameters["nonce"][0]
        self.challenge = parameters["code_challenge"][0]
        callback = self.client.get("/api/auth/oidc/callback", base_url="https://monitor.test",
                                   query_string={"state": parameters["state"][0], "code": "provider-code"})
        self.assertEqual(callback.status_code, 303)
        self.assertTrue(callback.location.startswith("https://monitor.test/#oidc_code="))
        self.assertNotIn("eyJ", callback.location)
        ticket = parse_qs(urlsplit(callback.location).fragment)["oidc_code"][0]
        exchange = self.client.post("/api/auth/oidc/exchange", base_url="https://monitor.test", json={"code": ticket})
        self.assertEqual(exchange.status_code, 200)
        self.assertEqual(exchange.headers["Cache-Control"], "no-store")
        self.assertEqual(auth_manager.verify_token(exchange.json["token"]), "oidc:subject-1")
        self.assertEqual(self.client.post("/api/auth/oidc/exchange", base_url="https://monitor.test",
                                          json={"code": ticket}).status_code, 401)

    def test_config_api_requires_admin_and_never_returns_secret(self):
        self.assertEqual(self.client.get("/api/auth/oidc/config").status_code, 401)
        local_token = auth_manager.generate_token("local-admin")
        headers = {"Authorization": "Bearer " + local_token}
        response = self.client.get("/api/auth/oidc/config", headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("private-client-secret", response.text)
        payload = jwt.decode(local_token, "s" * 48, algorithms=["HS256"], audience=auth_manager.JWT_AUDIENCE)
        payload["scope"] = "read_only"
        read_only = jwt.encode(payload, "s" * 48, algorithm="HS256")
        response = self.client.put("/api/auth/oidc/config", headers={"Authorization": "Bearer " + read_only}, json={"enabled": False})
        self.assertEqual(response.status_code, 403)
        public = self.client.get("/api/auth/oidc/status").json
        self.assertEqual(set(public), {"enabled", "provider_name", "login_url"})
        # Without a local password (an open Monitor), OIDC is off and cannot be configured.
        auth_manager.save_auth_config({**self.local, "enabled": False, "declined": True})
        self.assertFalse(self.client.get("/api/auth/oidc/status").json["enabled"])
        self.assertEqual(self.client.put("/api/auth/oidc/config", json={"enabled": True}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
