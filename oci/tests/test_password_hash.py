"""The installer makes the Argon2id hash of a login password with the OpenSSL
of the host, for an application that takes only the hash."""
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from proxmenux_oci import installer, password_hash  # noqa: E402


def argon2_available():
    try:
        password_hash.argon2id("probe")
    except RuntimeError:
        return False
    return True


class Argon2idHash(unittest.TestCase):
    @unittest.skipUnless(argon2_available(), "this OpenSSL has no Argon2id")
    def test_the_hash_matches_openssl_kdf(self):
        # openssl kdf -keylen 32 -kdfopt pass:"correct horse" -kdfopt hexsalt:000102...0f
        #   -kdfopt iter:2 -kdfopt memcost:19456 -kdfopt lanes:1 -kdfopt threads:1 ARGON2ID
        self.assertEqual(password_hash.argon2id("correct horse", bytes(range(16))),
                         "$argon2id$v=19$m=19456,t=2,p=1$AAECAwQFBgcICQoLDA0ODw"
                         "$0AuQxA+RjPiJeA19Op7DwrFxnfh9xeTU2T6mFj2wThc")

    @unittest.skipUnless(argon2_available(), "this OpenSSL has no Argon2id")
    def test_each_hash_has_its_own_salt(self):
        self.assertNotEqual(password_hash.argon2id("same"), password_hash.argon2id("same"))


class HashedPasswords(unittest.TestCase):
    def test_the_hash_is_made_of_the_password_set_before_it(self):
        environment = [{"name": "PROXMENUX_ADMIN_PASSWORD", "value": "s3cret", "sensitive": True}]
        with mock.patch.object(password_hash, "argon2id", return_value="$argon2id$x") as hashed:
            value = installer.hashed_password(
                "WF_AUTH_PASSWORD_HASH", {"algorithm": "argon2id", "of": "PROXMENUX_ADMIN_PASSWORD"}, environment)
        hashed.assert_called_once_with("s3cret")
        self.assertEqual(value, "$argon2id$x")

    def test_without_that_password_or_with_another_algorithm_the_installation_stops(self):
        environment = [{"name": "P", "value": "x", "sensitive": True}]
        for spec in ({"algorithm": "argon2id", "of": "MISSING"}, {"algorithm": "md5", "of": "P"}):
            with self.subTest(spec=spec), self.assertRaises(installer.InstallError):
                installer.hashed_password("HASH", spec, environment)

    def test_a_host_without_argon2_stops_with_its_reason(self):
        environment = [{"name": "P", "value": "x", "sensitive": True}]
        with mock.patch.object(password_hash, "argon2id", side_effect=RuntimeError("no Argon2id")), \
                self.assertRaisesRegex(installer.InstallError, "no Argon2id"):
            installer.hashed_password("HASH", {"algorithm": "argon2id", "of": "P"}, environment)



class RandomSecrets(unittest.TestCase):
    def test_hex_and_base64_keys_of_the_size_asked(self):
        import base64
        self.assertEqual(len(installer.generated_secret("T", {"strategy": "token-hex", "bytes": 8})), 16)
        key = installer.generated_secret("K", {"strategy": "token-base64", "bytes": 32})
        self.assertEqual(len(base64.b64decode(key)), 32)
        with self.assertRaises(installer.InstallError):
            installer.generated_secret("T", {"strategy": "other"})

if __name__ == "__main__":
    unittest.main()
