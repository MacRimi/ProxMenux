"""Translations keep the blank between the sentences the provider translated
apart, and after a semicolon, in every script."""
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from build_translation_cache import restore_sentence_spacing

SOURCE = "Stack operation closed; every member keeps its state: {members}. The operation ends."


class SentenceSpacing(unittest.TestCase):
    def test_glued_sentences_and_semicolons_get_their_blank(self):
        cases = {
            "Operación de pila cerrada;cada miembro.": "Operación de pila cerrada; cada miembro.",
            "Stapelvorgang geschlossen;Jedes Mitglied": "Stapelvorgang geschlossen; Jedes Mitglied",
            "Opération de pile fermée ;chaque membre": "Opération de pile fermée ; chaque membre",
            "Операция стека закрыта;каждый член": "Операция стека закрыта; каждый член",
            "{members}.La operación termina.": "{members}. La operación termina.",
            "Тома.Операция": "Тома. Операция",
        }
        for glued, spaced in cases.items():
            with self.subTest(glued=glued):
                self.assertEqual(restore_sentence_spacing(glued, SOURCE), spaced)

    def test_names_versions_and_code_stay_as_they_are(self):
        for text in ("Ver storage.cfg y proxmox.com/docs, versión 8.0.", "README.md", ".Net"):
            self.assertEqual(restore_sentence_spacing(text, SOURCE), text)
        self.assertEqual(restore_sentence_spacing("Aceleración para CodeProject.AI", "Acceleration for CodeProject.AI"),
                         "Aceleración para CodeProject.AI")
        # A semicolon without a blank in the source is code, such as a command.
        self.assertEqual(restore_sentence_spacing("Ejecuta cd /x;ls", "Run cd /x;ls"), "Ejecuta cd /x;ls")


if __name__ == "__main__":
    unittest.main()
