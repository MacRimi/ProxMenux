"""Documentation links carry a website locale: the website only serves
/<locale>/docs/... pages."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
LOCALELESS = re.compile(r"(?:https?://(?:proxmenux\.com|macrimi\.github\.io/ProxMenux)|\$\{(?:siteUrl|SITE_URL|baseUrl|BASE_URL)\})/(?:docs|guides|changelog)\b")
SKIPPED_DIRS = {".git", "node_modules", ".next", "out", "pagefind"}
TEXT_SUFFIXES = {".py", ".sh", ".pl", ".pm", ".json", ".md", ".ts", ".tsx", ".js", ".mjs", ".txt", ".yml",
                 ".yaml", ".html", ".func"}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def site_locales():
    routing = (ROOT / "web/i18n/routing.ts").read_text(encoding="utf-8")
    return tuple(re.findall(r'"([a-z]{2})"', re.search(r"locales:\s*\[([^\]]*)\]", routing).group(1)))


def utils_docs_locale(language):
    utils = (ROOT / "scripts/utils.sh").read_text(encoding="utf-8")
    function = re.search(r"^docs_locale\(\) \{.*?^\}", utils, re.S | re.M).group(0)
    result = subprocess.run(["bash", "-c", function + '\ndocs_locale'], env={**os.environ, "LANGUAGE": language},
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


class LocaleListTests(unittest.TestCase):
    def test_every_copy_of_the_website_locales_matches_the_website(self):
        locales = site_locales()
        self.assertIn("en", locales)
        self.assertEqual(load("docs_locale_global", ROOT / "scripts/global/docs_locale.py").SITE_LOCALES, locales)
        sys.path.insert(0, str(ROOT / "oci/remote"))
        try:
            self.assertEqual(load("oci_ui_docs", ROOT / "oci/remote/oci_ui.py").SITE_LOCALES, locales)
        finally:
            sys.path.remove(str(ROOT / "oci/remote"))
        utils = (ROOT / "scripts/utils.sh").read_text(encoding="utf-8")
        case = re.search(r"^docs_locale\(\) \{.*?^\s*([a-z|]+)\) echo", utils, re.S | re.M).group(1)
        self.assertEqual(tuple(case.split("|")), locales)


class DocsLocaleTests(unittest.TestCase):
    def setUp(self):
        self.module = load("docs_locale_global", ROOT / "scripts/global/docs_locale.py")
        self.directory = tempfile.TemporaryDirectory()
        self.config = Path(self.directory.name) / "config.json"

    def tearDown(self):
        self.directory.cleanup()

    def test_the_menu_language_when_the_website_has_it(self):
        for language in ("es", "de", "ru", "en"):
            with self.subTest(language=language):
                self.config.write_text(json.dumps({"language": language}))
                self.assertEqual(self.module.docs_locale(self.config), language)

    def test_english_for_anything_else(self):
        for content in ('{"language": "zh"}', '{"language": "ES"}', '{"language": 3}', '{}', "not json", "[]"):
            with self.subTest(content=content):
                self.config.write_text(content)
                self.assertEqual(self.module.docs_locale(self.config), "en")
        self.assertEqual(self.module.docs_locale(Path(self.directory.name) / "missing.json"), "en")

    def test_the_shell_helper_follows_the_same_rule(self):
        self.assertEqual(utils_docs_locale("es"), "es")
        self.assertEqual(utils_docs_locale("sv"), "sv")
        self.assertEqual(utils_docs_locale("zh"), "en")
        self.assertEqual(utils_docs_locale(""), "en")


class NotesTests(unittest.TestCase):
    def test_plain_lxc_notes_link_the_docs_in_the_menu_language(self):
        sys.path.insert(0, str(ROOT / "scripts/lxc"))
        try:
            import plain_lxc_spec
        finally:
            sys.path.remove(str(ROOT / "scripts/lxc"))
        spec = {"hostname": "web", "template": {"volume_id": "local:vztmpl/debian-13.tar.zst"},
                "cpu": {"cores": 2}, "memory": {"ram_mib": 1024, "swap_mib": 512},
                "rootfs": {"storage": "local-lvm", "size_gib": 8}, "nesting": False, "mounts": [], "network": None}
        with patch.object(plain_lxc_spec, "docs_locale", return_value="de"):
            notes = plain_lxc_spec.notes_html(spec, [], "0" * 32)
        self.assertIn('href="https://macrimi.github.io/ProxMenux/de/docs/create-vm/lxc"', notes)
        self.assertIsNone(LOCALELESS.search(notes))

    def test_cloud_vm_notes_link_the_docs_in_the_menu_language(self):
        sys.path.insert(0, str(ROOT / "scripts/vm"))
        try:
            import cloud_vm
        finally:
            sys.path.remove(str(ROOT / "scripts/vm"))
        plan = {"spec": {"access": "ssh_key", "agent": False, "mode": "vm", "user": "debian", "name": "web"},
                "snippet_storage": None, "image": {"name": "Debian 13", "file": "debian-13.qcow2"}}
        with patch.object(cloud_vm, "docs_locale", return_value="fr"):
            notes = cloud_vm.notes_html(plan)
        self.assertIn('href="https://macrimi.github.io/ProxMenux/fr/docs/create-vm/cloud-image"', notes)
        self.assertIsNone(LOCALELESS.search(notes))

    def test_the_vm_scripts_take_the_locale_from_the_shell_helper(self):
        for script, page in (("scripts/vm/vm_creator.sh", "create-vm'"),
                             ("scripts/vm/synology.sh", "create-vm/system-nas/synology'")):
            with self.subTest(script=script):
                text = (ROOT / script).read_text(encoding="utf-8")
                self.assertIn("https://macrimi.github.io/ProxMenux/$(docs_locale)/docs/" + page, text)


class NoLocalelessLinksTests(unittest.TestCase):
    def test_no_documentation_link_without_a_locale_remains(self):
        found = []
        for directory, subdirectories, files in os.walk(ROOT):
            subdirectories[:] = [name for name in subdirectories if name not in SKIPPED_DIRS]
            for name in files:
                path = Path(directory) / name
                if path.suffix not in TEXT_SUFFIXES or path == Path(__file__):
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for number, line in enumerate(text.splitlines(), 1):
                    if LOCALELESS.search(line):
                        found.append(f"{path.relative_to(ROOT)}:{number}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
