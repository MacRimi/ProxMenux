"""Pruebas de la caché de tokens revocados y sus instantáneas de configuración."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


MODULE_PATH = Path(__file__).resolve().parents[1] / "auth_manager.py"
sys.path.insert(0, str(MODULE_PATH.parent))
SPEC = importlib.util.spec_from_file_location("auth_manager_revoked_cache_under_test", MODULE_PATH)
auth_manager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(auth_manager)


class RevokedCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        config_dir = Path(self.temp_dir.name)
        self.config_patch = mock.patch.multiple(
            auth_manager,
            CONFIG_DIR=config_dir,
            AUTH_CONFIG_FILE=config_dir / "auth.json",
        )
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        auth_manager._invalidate_revoked_cache()
        self.addCleanup(auth_manager._invalidate_revoked_cache)

        self.token = auth_manager.jwt.encode({
            "username": "admin",
            "uid": "admin-uid",
            "sv": 0,
            "token_name": "script",
            "scope": "full_admin",
            "iss": auth_manager.JWT_ISSUER,
            "aud": auth_manager.JWT_AUDIENCE,
            "exp": 4102444800,
        }, "s" * 48, algorithm=auth_manager.JWT_ALGORITHM)
        self.token_hash = hashlib.sha256(self.token.encode()).hexdigest()

    def config(self, revoked_tokens=None):
        return {
            "enabled": True,
            "configured": True,
            "declined": False,
            "username": "admin",
            "password_hash": "not-used",
            "totp_enabled": False,
            "totp_secret": None,
            "backup_codes": [],
            "display_name": None,
            "users": [{
                "uid": "admin-uid",
                "username": "admin",
                "password_hash": "not-used",
                "display_name": None,
                "totp_enabled": False,
                "totp_secret": None,
                "backup_codes": [],
                "profile": "admin",
                "legacy": True,
                "session_version": 0,
            }],
            "jwt_secret": "s" * 48,
            "api_tokens": [{
                "id": "token-1",
                "name": "script",
                "token_hash": self.token_hash,
                "owner_uid": "admin-uid",
            }],
            "revoked_tokens": list(revoked_tokens or []),
        }

    def write_config(self, config, mtime):
        auth_manager.AUTH_CONFIG_FILE.write_text(json.dumps(config), encoding="utf-8")
        os.utime(auth_manager.AUTH_CONFIG_FILE, (mtime, mtime))

    def test_old_snapshot_cannot_hide_a_revocation_from_the_next_request(self):
        self.write_config(self.config(), 1000)
        old_config = auth_manager.load_auth_config()
        self.assertEqual(old_config["revoked_tokens"], [])

        # La petición B revoca, guarda C1 e invalida la caché.
        self.assertTrue(auth_manager.revoke_api_token("token-1")[0])
        os.utime(auth_manager.AUTH_CONFIG_FILE, (2000, 2000))

        # La petición A termina con la instantánea C0 que había cargado antes.
        self.assertEqual(auth_manager._get_revoked_tokens_cached(old_config), frozenset())

        # La petición C carga C1 y debe rechazar el token de inmediato.
        self.assertIsNone(auth_manager.verify_token(self.token))

    def test_valid_cache_reuses_matching_config_without_reloading(self):
        revoked = frozenset({self.token_hash})
        self.write_config(self.config(revoked_tokens=[self.token_hash]), 3000)
        self.assertEqual(auth_manager._get_revoked_tokens_cached(), revoked)
        snapshot = auth_manager.load_auth_config()

        with mock.patch.object(
            auth_manager, "load_auth_config",
            side_effect=AssertionError("La caché válida no debe recargar auth.json"),
        ) as load_config:
            self.assertEqual(auth_manager._get_revoked_tokens_cached(snapshot), revoked)
            self.assertEqual(auth_manager._get_revoked_tokens_cached(), revoked)

        load_config.assert_not_called()

    def test_file_change_from_another_process_replaces_valid_cache(self):
        self.write_config(self.config(), 4000)
        self.assertEqual(auth_manager._get_revoked_tokens_cached(), frozenset())

        # Otro proceso guarda la revocación sin invalidar esta caché local.
        self.write_config(self.config(revoked_tokens=[self.token_hash]), 5000)

        self.assertEqual(
            auth_manager._get_revoked_tokens_cached(), frozenset({self.token_hash})
        )


if __name__ == "__main__":
    unittest.main()
