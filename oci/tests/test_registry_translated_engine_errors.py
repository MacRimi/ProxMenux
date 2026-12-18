"""Registry accounts classify the engine's errors also when the engine
already translated them for the user's language."""
from contextlib import nullcontext
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "remote"))
from proxmenux_oci import registry_auth as auth  # noqa: E402
from proxmenux_oci import registry_accounts as accounts  # noqa: E402

SPANISH = {
    "A single matching image platform cannot be resolved": "Una única plataforma de imagen que coincide no se puede resolver",
    "Incompatible image platform": "Plataforma de imagen incompatible",
    "The manifest does not match its digest": "El manifiesto no coincide con su digest",
    "OCI metadata integrity mismatch": "Desigualdad de la integridad de los metadatos de la OCI",
    "The new image does not fit on the storage where images are downloaded:":
        "La imagen nueva no cabe en el almacenamiento donde se descargan las imágenes:",
    "Unsafe OCI archive path": "Ruta de archivo OCI no segura",
    "The image did not pass the integrity check": "La imagen no pasó el control de integridad",
    "Could not obtain an intact image after two attempts": "No se pudo obtener una imagen íntegra tras dos intentos",
}


def spanish(text):
    return SPANISH.get(text, text)


class TranslatedEngineErrors(unittest.TestCase):
    def setUp(self):
        for target in (patch.object(accounts, "host_architecture", return_value="amd64"),
                       patch.object(accounts, "translate", side_effect=spanish),
                       patch.object(accounts, "registry_environment", nullcontext)):
            target.start()
            self.addCleanup(target.stop)

    def inspect(self, error):
        images = SimpleNamespace(command=lambda *args: b"", resolve_candidate=MagicMock(side_effect=error))
        with patch.object(accounts.importlib, "import_module", return_value=images), \
                self.assertRaises(auth.RegistryError) as raised:
            accounts.inspect_registry_image("registry.test/team/app:latest")
        return str(raised.exception)

    def download(self, error):
        native = SimpleNamespace(instances=SimpleNamespace(ROOT="/fixture", locked=lambda root: nullcontext()),
                                 resolve_archive=MagicMock(side_effect=error))
        with patch.object(accounts, "inspect_registry_image"), \
                patch.object(accounts.importlib, "import_module", return_value=native), \
                self.assertRaises(auth.RegistryError) as raised:
            accounts.download_registry_image("registry.test/team/app:latest", "local")
        return str(raised.exception)

    def test_inspection_errors(self):
        for source, expected in [("A single matching image platform cannot be resolved", "compatible Linux"),
                                 ("Incompatible image platform", "compatible Linux"),
                                 ("The manifest does not match its digest", "integrity verification"),
                                 ("OCI metadata integrity mismatch", "integrity verification")]:
            with self.subTest(source=source):
                self.assertIn(expected, self.inspect(ValueError(SPANISH[source])))

    def test_download_errors(self):
        for error, expected in [
                (ValueError(SPANISH["The new image does not fit on the storage where images are downloaded:"]
                            + " local. Needed: 2 GiB."), "Not enough free space"),
                (ValueError(SPANISH["Unsafe OCI archive path"]), "unsafe"),
                (RuntimeError(SPANISH["The image did not pass the integrity check"]), "Image integrity verification"),
                (RuntimeError(SPANISH["Could not obtain an intact image after two attempts"]),
                 "Image integrity verification")]:
            with self.subTest(error=str(error)):
                self.assertIn(expected, self.download(error))

    def test_an_unknown_error_keeps_the_general_message(self):
        self.assertIn("invalid or unsupported", self.inspect(ValueError("Otro error")))
        self.assertIn("could not be downloaded", self.download(RuntimeError("Otro error")))


if __name__ == "__main__":
    unittest.main()
