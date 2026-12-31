"""The search of the main menu finds an option of ProxMenux, an OCI application
or a Helper-Script by its name or by related words, and opens it where it
lives: the scripts it launches are the ones the menus launch."""

import importlib.util
import io
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"


def load():
    spec = importlib.util.spec_from_file_location("search_menu", SCRIPTS / "menus/search_menu.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The repository in the place of the installed copy.
    module.BASE, module.SCRIPTS = ROOT, SCRIPTS
    module.OCI_INDEX = ROOT / "oci/catalog/index.json"
    module.HELPERS_CACHE = ROOT / "json/helpers_cache.json"
    module.MONITOR_SCRIPTS = ROOT / "missing-monitor-scripts.json"
    module._translations = {}
    # Every host runs the tests as an amd64 one; a test chooses ARM itself.
    module.ARM = False
    return module


class IndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((SCRIPTS / "menus/search_index.json").read_text(encoding="utf-8"))
        cls.spanish = json.loads((ROOT / "lang/es.json").read_text(encoding="utf-8"))

    def test_every_entry_opens_a_script_that_exists(self):
        missing = sorted({item["script"] for item in self.index if not (SCRIPTS / item["script"]).is_file()})
        self.assertEqual(missing, [])

    def test_every_title_is_a_text_the_menus_already_translate(self):
        # Product names, which the menus show as they are.
        names = {"ZimaOS", "Synology DSM", "TrueNAS SCALE", "TrueNAS CORE", "OpenMediaVault", "XigmaNAS",
                 "Rockstor", "FygoOS", "Umbrel OS", "Home Assistant OS", "Docker VM", "Nextcloud VM",
                 "Windows (UUP Dump)", "Windows (ISO)", "Ubuntu", "Debian", "Fedora", "Arch Linux", "Rocky Linux",
                 "Linux Mint", "openSUSE", "Alpine Linux", "Kali Linux", "Manjaro", "Linux (ISO)",
                 "AlmaLinux", "CentOS Stream", "Oracle Linux", "Pop!_OS", "Zorin OS", "CachyOS", "NixOS",
                 "PVE Host Backup", "proxmox_toolbox", "proxsave"}
        unknown = [item["title"] for item in self.index
                   if item["title"] not in self.spanish and item["title"] not in names]
        self.assertEqual(unknown, [])
        self.assertEqual([item["menu"] for item in self.index if item["menu"] not in self.spanish], [])

    def test_every_script_a_pve_menu_launches_can_be_found(self):
        indexed = {item["script"] for item in self.index}
        launched = set()
        for menu in sorted((SCRIPTS / "menus").glob("*.sh")):
            # PBS replaces the PVE main menu and does not use its search.
            # The exclusive platform dispatch is executed in the test below.
            if menu.name in ("main_menu.sh", "lxc_menu.sh", "pbs_menu.sh"):
                continue
            launched |= set(re.findall(r'bash "\$LOCAL_SCRIPTS/([A-Za-z0-9_./-]+\.sh)"', menu.read_text()))
        launched -= {"menus/main_menu.sh"}
        # Opened from their own menu, which is what the index points at.
        launched -= {"post_install/auto_post_install.sh", "utilities/proxmox_update.sh", "utilities/upgrade_pve8_to_pve9.sh"}
        self.assertEqual(sorted(launched - indexed), [])

    def test_pbs_replaces_the_searchable_pve_menu(self):
        menu = (SCRIPTS / "menus/main_menu.sh").read_text()
        dispatch = menu[menu.rindex('source "$LOCAL_SCRIPTS/global/platform-functions.sh"'):]
        with tempfile.TemporaryDirectory() as directory:
            scripts = Path(directory)
            (scripts / "global").mkdir()
            (scripts / "menus").mkdir()
            helper = scripts / "global/platform-functions.sh"
            helper.write_text(
                "source " + shlex.quote(str(SCRIPTS / "global/platform-functions.sh")) + "\n"
                'pmx_platform_field() { printf "%s" "$TEST_PROXMENUX_PRODUCT"; }\n')
            (scripts / "menus/pbs_menu.sh").write_text('printf "PBS menu\\n"\n')
            harness = 'show_menu() { printf "PVE search menu\\n"; }\n' + dispatch
            for product, expected in (("pve", "PVE search menu"), ("pbs", "PBS menu")):
                with self.subTest(product=product):
                    result = subprocess.run(["bash", "-e", "-c", harness], text=True, capture_output=True,
                                            env={**os.environ, "LOCAL_SCRIPTS": str(scripts),
                                                 "TEST_PROXMENUX_PRODUCT": product})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), expected)

    def test_the_main_menu_offers_the_search_and_opens_what_it_hands_back(self):
        menu = (SCRIPTS / "menus/main_menu.sh").read_text()
        self.assertIn('search "$(translate "Search options and applications")"', menu)
        self.assertIn('search_menu.py" --handoff "$handoff"', menu)
        self.assertIn('[[ "${target[0]:-}" == "$LOCAL_SCRIPTS"/* && -f "${target[0]}" ]]', menu)
        self.assertIn('exec bash "${target[@]}"', menu)

    def test_an_option_inside_a_menu_names_one_that_menu_has(self):
        for item in self.index:
            argument = item.get("argument")
            if not argument:
                continue
            script = (SCRIPTS / item["script"]).read_text()
            self.assertIn("PRESELECTED_OPTION", script, item["script"])
            if isinstance(argument, str) and not argument.isdigit():
                self.assertIn(argument, script, f"{item['script']}: {argument}")

    def test_a_system_named_after_its_type_is_one_its_selector_opens(self):
        selectors = {"1": "vm/select_nas_iso.sh", "2": "vm/select_windows_iso.sh",
                     "3": "vm/select_linux_iso.sh", "5": "vm/select_linux_iso.sh"}
        for item in self.index:
            argument = item.get("argument")
            if not isinstance(argument, list):
                continue
            self.assertEqual(item["script"], "menus/create_vm_menu.sh", item["title"])
            system_type, system = argument
            selector = (SCRIPTS / selectors[system_type]).read_text()
            self.assertRegex(selector, rf'(?m)(^\s*{re.escape(system)}\) |== "{re.escape(system)}")', item["title"])


class RegistryTests(unittest.TestCase):
    """Every VM the menu creates is an application of the Monitor's Catalog
    tab: its logo, category, summary and default settings."""

    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((SCRIPTS / "menus/search_index.json").read_text(encoding="utf-8"))
        cls.apps = [item for item in cls.index if item.get("group") == "app"]
        oci = json.loads((ROOT / "oci/catalog/index.json").read_text(encoding="utf-8"))
        helpers = json.loads((ROOT / "json/helpers_cache.json").read_text(encoding="utf-8"))
        cls.categories = {item.get("category_label") for item in oci.get("applications", [])}
        cls.categories |= {name for entry in helpers for name in entry.get("category_names") or []}

    def test_every_vm_the_menu_creates_is_an_application(self):
        creators = [item for item in self.index
                    if item["script"] in ("vm/synology.sh", "vm/zimaos.sh")
                    or isinstance(item.get("argument"), list)]
        self.assertGreater(len(creators), 20)
        self.assertEqual([item["title"] for item in creators if item.get("group") != "app"], [])

    def test_screenshots_are_secure_links_and_files_carry_their_credit(self):
        for item in self.index:
            if "screenshots" in item:
                with self.subTest(item["title"]):
                    self.assertIsInstance(item["screenshots"], list)
                    for shot in item["screenshots"]:
                        url = shot.get("url") if isinstance(shot, dict) else shot
                        self.assertTrue(str(url).startswith("https://"))
                        # A file taken from a library of free media names its
                        # author, its license and its page.
                        if "wikimedia.org" in str(url):
                            self.assertTrue(all(shot.get(key) for key in ("author", "license", "page")), url)

    def test_every_application_has_its_card(self):
        for item in self.apps:
            with self.subTest(item["title"]):
                self.assertEqual(item.get("type"), "vm")
                self.assertIn(item.get("category"), self.categories)
                self.assertTrue(item.get("summary", "").endswith("."))
                if not item.get("via"):
                    self.assertTrue(item.get("about", "").endswith("."), "a VM says what the system is")
                self.assertTrue(item.get("docs"))
                self.assertRegex(item.get("icon", ""), r"^(https://cdn\.jsdelivr\.net/gh/[^\s]+\.webp)?$")

    def test_a_system_is_not_found_by_the_name_of_another(self):
        # Searching "ubuntu" finds Ubuntu, not the systems based on it nor the
        # menus that list it: each system has an entry of its own.
        generic = {"linux", "os", "vm", "nas", "server", "desktop", "iso", "lts", "scale", "core",
                   "home", "assistant", "docker", "cloud"}
        def words(text):
            return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]
        names = {}
        for item in self.apps:
            for word in words(item.get("name") or item["title"]):
                if word not in generic and len(word) > 2:
                    names.setdefault(word, set()).add(item["title"])
        systems = [item for item in self.index if item.get("group") == "app"
                   or item["script"] == "menus/create_vm_menu.sh" and not item.get("argument")
                   or item.get("argument") in ("1", "2", "3", "5")]
        for item in systems:
            own = set(words(item.get("name") or item["title"]))
            with self.subTest(item["title"]):
                others = [word for word in item.get("keywords", "").lower().split()
                          if word in names and word not in own and item["title"] not in names[word]]
                self.assertEqual(others, [])

    def test_every_linux_distribution_is_found_as_linux(self):
        for item in self.index:
            argument = item.get("argument")
            if isinstance(argument, list) and argument[0] == "3":
                with self.subTest(item["title"]):
                    self.assertIn("linux", f"{item['title']} {item.get('keywords', '')}".lower().split())

    def test_every_system_links_to_its_own_pages(self):
        for item in self.apps:
            if item.get("via") or item["title"] == "Linux (ISO)":
                continue
            with self.subTest(item["title"]):
                links = item.get("links") or {}
                self.assertTrue(links.get("website", "").startswith("https://"))
                self.assertTrue(all(url.startswith("https://") for url in links.values()))

    def test_every_linux_distribution_lists_the_releases_of_its_selector(self):
        search = load()
        for item in search.own_entries():
            if item["action"][2:3] == ["3"] and len(item["action"]) > 3 and item["action"][3] != "iso":
                with self.subTest(item["title"]):
                    self.assertTrue(item["releases"])

    def test_a_vm_proxmenux_configures_shows_its_default_settings(self):
        for item in self.apps:
            if item.get("via") or item["title"].startswith("Create VM System macOS"):
                continue
            with self.subTest(item["title"]):
                resources = item.get("resources") or {}
                self.assertEqual(set(resources), {"cores", "memory_mb", "disk_gb"})


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.search = load()
        cls.items = cls.search.catalog(refresh=False)

    def found(self, query):
        return self.search.search(self.items, query)

    def test_the_three_sources_are_in_the_catalog(self):
        self.assertEqual({item["source"] for item in self.items}, set(self.search.SOURCES))

    def test_proxmenux_comes_first_then_oci_then_helper_scripts(self):
        sources = [item["source"] for item in self.found("samba")]
        self.assertEqual(sources, sorted(sources, key=self.search.SOURCES.index))
        self.assertEqual(sources[0], "ProxMenux")

    def test_a_name_is_found_by_the_start_of_any_of_its_words(self):
        self.assertIn("Jellyfin", [item["title"] for item in self.found("jelly")])
        self.assertTrue(any(item["source"] == "OCI Manager" for item in self.found("plex")))

    def test_each_word_of_a_name_joined_with_capitals_is_found(self):
        titles = [item["title"] for item in self.found("craft")]
        for name in ("CADCraft", "DeckCraft", "PdfCraft", "WordCraft"):
            self.assertIn(name, titles)
        self.assertIn("CADCraft", [item["title"] for item in self.found("cad")])

    def test_accents_and_case_do_not_matter(self):
        self.assertEqual([item["title"] for item in self.found("NVIDIA")],
                         [item["title"] for item in self.found("nvidia")])

    def test_related_words_find_an_option(self):
        self.assertTrue(any("NFS" in item["title"] for item in self.found("nfs storage")))
        self.assertTrue(any(item["action"][-1].endswith("fail2ban_installer.sh") for item in self.found("fail2ban")))

    def test_a_match_by_category_comes_after_the_names(self):
        matches = self.found("vpn")
        self.assertTrue(any(item["title"] == "Tailscale" for item in matches))
        by_category = False
        for item in matches:
            words = re.findall(r"[a-z0-9]+", self.search.fold(item["terms"]))
            in_name = any(word.startswith("vpn") for word in words)
            self.assertFalse(in_name and by_category)
            by_category = by_category or not in_name

    def test_an_application_is_not_found_by_what_its_description_mentions(self):
        titles = [item["title"] for item in self.found("plex")]
        self.assertNotIn("Jellyfin", titles)
        self.assertTrue(all("plex" in title.casefold() for title in titles))

    def test_nothing_matches_nothing(self):
        self.assertEqual(self.found("zzqqxx"), [])
        self.assertEqual(self.found("   "), [])

    def test_a_sub_menu_is_handed_back_to_the_main_menu(self):
        by_script = {item["action"][1]: item for item in self.items if item["source"] == "ProxMenux"}
        self.assertTrue(by_script[str(SCRIPTS / "menus/network_menu.sh")]["handoff"])
        self.assertFalse(by_script[str(SCRIPTS / "storage/format-disk.sh")]["handoff"])

    def test_an_option_inside_a_menu_is_given_to_that_menu(self):
        zfs = next(item for item in self.items if item["action"][1:] == [str(SCRIPTS / "help_info_menu.sh"), "7"])
        self.assertFalse(zfs["handoff"])
        language = next(item for item in self.items if item["action"][-1] == "change_language")
        self.assertEqual(language["action"][1], str(SCRIPTS / "menus/config_menu.sh"))
        self.assertTrue(language["handoff"])


class ArchitectureTests(unittest.TestCase):
    """On an ARM host the search finds only what declares ARM support."""

    def test_oci_search_matches_the_manager_on_both_architectures(self):
        with unittest.mock.patch.object(sys, "path", [str(ROOT / "oci/src"), *sys.path]):
            from proxmenux_oci import cli
            from proxmenux_oci.catalog import Catalog
        search = load()
        index = Catalog(ROOT / "oci").load_index()["applications"]
        for arch in ("amd64", "arm64"):
            with self.subTest(arch=arch), unittest.mock.patch.object(cli, "_host_architecture", return_value=arch):
                expected = [item["id"] for item in cli._installable(index)]
                search.ARM = arch == "arm64"
                self.assertEqual([item["action"][-1] for item in search.oci_entries()], expected)

    def test_an_arm_host_finds_only_arm_scripts(self):
        cache = json.loads((ROOT / "json/helpers_cache.json").read_text(encoding="utf-8"))
        arm_cs = {item["name"] for item in cache if item.get("has_arm")}
        search = load()
        search.ARM = True
        helpers = search.helper_entries(refresh=False)
        self.assertTrue({item["title"] for item in helpers} <= arm_cs)
        search.ARM = False
        everything_cs = search.helper_entries(refresh=False)
        self.assertGreater(len(everything_cs), len(helpers))


class ActiveOciCatalogTests(unittest.TestCase):
    def setUp(self):
        self.search = load()
        self.engine = Path(self.enterContext(tempfile.TemporaryDirectory())) / "oci/engine"
        self.search.OCI_INDEX = self.engine / "catalog/index.json"
        self.search.OCI_INDEX.parent.mkdir(parents=True)
        self.index(self.engine / "catalog", ["bundled", "local"])

    def index(self, folder, ids):
        folder.mkdir(parents=True, exist_ok=True)
        items = [dict(id=key, automatic_install_candidate=True, architectures=["amd64", "arm64"])
                 for key in ids]
        (folder / "index.json").write_text(json.dumps({"kind": "proxmenux.oci-catalog-index",
                                                       "applications": items}))

    def ids(self):
        return [row["action"][-1] for row in self.search.oci_entries()]

    def test_active_snapshot_local_additions_and_invalidated_snapshot(self):
        with unittest.mock.patch.object(sys, "path", [str(ROOT / "oci/src"), *sys.path]):
            from proxmenux_oci import catalog_refresh as refresh
            from proxmenux_oci.catalog import Catalog
        (self.engine / "src").symlink_to(ROOT / "oci/src")
        (self.engine / "schemas").symlink_to(ROOT / "oci/schemas")
        (self.engine.parent / "catalog-source.json").write_text('{"channel":"develop","local_apps":["local"]}')
        cache = refresh.cache_root(self.engine)
        revision = "a" * 40
        self.index(cache / "snapshots" / revision, ["fresh"])
        pointer = cache / "develop-current.json"
        pointer.write_text(json.dumps(dict(revision=revision, schema_hash=refresh.schema_hash(self.engine),
                                           engine_api=refresh.CATALOG_API, bundle_hash=refresh.bundle_hash(self.engine))))
        self.assertEqual(self.ids(), ["fresh", "local"])
        self.assertEqual(self.ids(), ["fresh", "local"])
        # A partial engine update can remove the bundle after the snapshot is pinned.
        catalog = Catalog(self.engine)
        self.search.OCI_INDEX.unlink()
        with unittest.mock.patch.object(Catalog, "sync_index", side_effect=AssertionError("network")):
            items = catalog.load_index(local_only=True)["applications"]
            self.assertEqual([item["id"] for item in items], ["fresh"])
        self.index(self.engine / "catalog", ["replacement"])
        self.assertEqual(self.ids(), ["replacement"])

    def test_overlays_can_add_or_remove_arm_support_without_oci_dependencies(self):
        (self.engine / "src").symlink_to(ROOT / "oci/src")
        catalog = self.engine / "catalog"
        (catalog / "apps").mkdir()
        (catalog / "overlays").mkdir()
        self.index(catalog, ["bundled", "local", "hidden", "blocked"])
        for key in ["bundled", "local", "hidden", "blocked"]:
            template = dict(status="generated-unvalidated", catalog_ui={"architectures": ["amd64"]},
                            compatibility=dict(automatic_install_candidate=key != "blocked", untranslated_blockers=[]))
            (catalog / "apps" / f"{key}.json").write_text(json.dumps(template))
        (catalog / "overlays/local.json").write_text('{"catalog_ui":{"architectures":["arm64"]}}')
        (catalog / "overlays/hidden.json").write_text('{"catalog_ui":{"hidden":true}}')
        # Before OCI Manager installs PyYAML the search has just the standard library.
        self.assertEqual(self.ids(), ["bundled", "local"])
        self.search.ARM = True
        self.assertEqual(self.ids(), ["local"])

    def test_bad_rows_do_not_break_a_search_or_create_unusable_actions(self):
        apps = [{"id": name, "automatic_install_candidate": True, "title": {"en_US": "Test"}}
                for name in ("healthy", "--help", "", " ", "broken\0name", 123)]
        apps.extend([None, {"id": "manual", "automatic_install_candidate": "false"}])
        self.search.OCI_INDEX.write_text(json.dumps({"applications": apps}))
        rows = self.search.oci_entries()
        self.assertEqual(self.ids(), ["healthy"])
        self.assertEqual(self.search.search(rows, "healthy")[0]["title"], "healthy")

    def test_index_only_installation_and_missing_index(self):
        self.assertEqual(self.ids(), ["bundled", "local"])
        self.search.OCI_INDEX.unlink()
        self.assertEqual(self.ids(), [])
        self.assertFalse(self.search.OCI_INDEX.exists())


class ArmOptionsTests(unittest.TestCase):
    """On an ARM host the menu's own options that cannot run there are left out
    of the search, of the Catalog tab and of the VM menus. An option that
    declares nothing stays on every host."""

    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((SCRIPTS / "menus/search_index.json").read_text(encoding="utf-8"))
        cache = json.loads((ROOT / "json/helpers_cache.json").read_text(encoding="utf-8"))
        cls.has_arm = {item["slug"]: bool(item.get("has_arm")) for item in cache}

    def titles(self, arm, cache=None):
        search = load()
        search.ARM = arm
        if cache is not None:
            search.HELPERS_CACHE = cache
        return {item["english"] for item in search.own_entries()}

    def printed(self, arm, *arguments, search=None):
        search = search or load()
        search.ARM = arm
        output = io.StringIO()
        with unittest.mock.patch("sys.argv", ["search_menu.py", *arguments]), \
                unittest.mock.patch("sys.stdout", output):
            search.main()
        return output.getvalue()

    def test_every_declared_architecture_is_a_known_one(self):
        for item in self.index:
            if "architectures" in item:
                with self.subTest(item["title"]):
                    self.assertTrue(item["architectures"])
                    self.assertLessEqual(set(item["architectures"]), {"amd64", "arm64"})

    def test_an_arm_host_leaves_out_what_cannot_run_there(self):
        hidden = self.titles(arm=False) - self.titles(arm=True)
        # x86 installers and the ProxMenux VM wizard, which builds q35 machines.
        for title in ("TrueNAS SCALE", "Windows (UUP Dump)", "Windows (ISO)", "Ubuntu", "Linux (ISO)",
                      "Synology DSM", "ZimaOS", "Create VM System macOS (OSX-PROXMOX)", "Create VM System NAS",
                      "Create VM System Windows", "Create VM System Others (based Linux)",
                      "Install/Update NVIDIA Drivers (Host + LXC)", "Add GPU to VM    (Intel | AMD | NVIDIA)",
                      "Add Controller or NVMe PCIe to VM"):
            self.assertIn(title, hidden)
        # Cloud images and templates follow the architecture of the host.
        for title in ("Create VM System Linux", "Create VM from cloud image", "Create VM from template",
                      "Create LXC from template", "Add GPU to LXC   (Intel | AMD | NVIDIA)"):
            self.assertNotIn(title, hidden)

    def test_an_option_that_declares_nothing_stays_on_every_host(self):
        arm = self.titles(arm=True)
        for item in self.index:
            if "architectures" not in item and not item.get("cs") and (SCRIPTS / item["script"]).is_file():
                self.assertIn(item["title"], arm)

    def test_an_option_that_runs_a_community_script_follows_its_catalog(self):
        arm = self.titles(arm=True)
        for item in self.index:
            if item.get("cs") and "architectures" not in item and item["cs"] in self.has_arm:
                with self.subTest(item["title"]):
                    self.assertEqual(item["title"] in arm, self.has_arm[item["cs"]])
        self.assertIn("PVE Host Backup", arm)

    def test_without_the_community_scripts_catalog_its_options_stay(self):
        arm = self.titles(arm=True, cache=ROOT / "missing-helpers-cache.json")
        self.assertTrue({"Umbrel OS", "Home Assistant OS"} <= arm)

    def test_without_its_own_copy_the_menu_reads_the_monitors(self):
        search = load()
        with tempfile.TemporaryDirectory() as directory:
            search.HELPERS_CACHE = Path(directory) / "helpers_cache.json"
            search.MONITOR_SCRIPTS = Path(directory) / "catalog_scripts.json"
            scripts = json.loads((ROOT / "json/helpers_cache.json").read_text(encoding="utf-8"))
            search.MONITOR_SCRIPTS.write_text(json.dumps({"ts": 0, "scripts": scripts}), encoding="utf-8")
            with unittest.mock.patch("urllib.request.urlopen") as download:
                lines = self.printed(True, "--unsupported", "debian-vm", search=search).splitlines()
                arm = {item["title"] for item in json.loads(self.printed(True, "--list", search=search))}
            download.assert_not_called()
        self.assertIn("cs:debian-vm", lines)
        self.assertIn("Umbrel OS", lines)
        self.assertNotIn("Umbrel OS", arm)

    def test_a_host_with_no_copy_downloads_it_for_the_menus(self):
        search = load()
        data = (ROOT / "json/helpers_cache.json").read_bytes()
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = data
        with tempfile.TemporaryDirectory() as directory:
            search.HELPERS_CACHE = Path(directory) / "helpers_cache.json"
            with unittest.mock.patch("urllib.request.urlopen", return_value=response):
                lines = self.printed(True, "--unsupported", "debian-vm", search=search).splitlines()
            self.assertTrue(search.HELPERS_CACHE.is_file())
        self.assertIn("cs:debian-vm", lines)

    def test_an_amd64_host_keeps_every_option(self):
        everything = {item["title"] for item in self.index if (SCRIPTS / item["script"]).is_file()}
        self.assertEqual(self.titles(arm=False), everything)
        self.assertEqual(self.printed(False, "--unsupported", "debian-vm"), "")

    def test_the_catalog_list_says_where_an_option_runs(self):
        listed = {item["title"]: item for item in json.loads(self.printed(False, "--list"))}
        self.assertEqual(listed["TrueNAS SCALE"]["architectures"], ["amd64"])
        self.assertEqual(listed["Create VM from cloud image"]["architectures"], [])
        arm = {item["title"] for item in json.loads(self.printed(True, "--list"))}
        self.assertNotIn("TrueNAS SCALE", arm)
        self.assertIn("Create VM from cloud image", arm)

    def test_post_install_search_and_catalog_match_the_arm_checklist(self):
        x86_only = {"post:AMDFIXES", "post:VFIO_IOMMU"}
        listed = {row["id"]: row for row in json.loads(self.printed(False, "--list"))}
        arm = {row["id"]: row for row in json.loads(self.printed(True, "--list"))}
        settings = {key for key in listed if key.startswith("post:")}
        self.assertTrue(x86_only < settings)
        self.assertEqual({key for key in arm if key.startswith("post:")}, settings - x86_only)
        for rows, expected in ((listed, settings), (arm, settings - x86_only)):
            groups = next(row["includes"] for row in rows.values() if row["docs"] == "post-install/customizable")
            self.assertEqual({title for group in groups for title in group["items"]},
                             {listed[key]["title"] for key in expected})

    def test_an_arm_host_rejects_stale_x86_post_install_links(self):
        search = load()
        with unittest.mock.patch.dict(os.environ), \
                unittest.mock.patch.object(search.os, "execvp", side_effect=AssertionError("unexpected launch")):
            for token in ("post:AMDFIXES", "post:VFIO_IOMMU"):
                with self.subTest(token=token), self.assertRaisesRegex(SystemExit, "No matches"):
                    self.printed(True, "--run", search.option_key(token), search=search)

    def run_bash(self, script, unsupported):
        with tempfile.TemporaryDirectory() as directory:
            listed = Path(directory) / "unsupported"
            listed.write_text(unsupported, encoding="utf-8")
            prelude = (f"UNSUPPORTED={shlex.quote(str(listed))}\n"
                       "translate() { printf '%s' \"$1\"; }\n"
                       "pmx_unsupported() { cat \"$UNSUPPORTED\"; }\n"
                       "mapfile -t PMX_UNSUPPORTED < \"$UNSUPPORTED\"\n"
                       + self.utils_function("pmx_option_supported"))
            result = subprocess.run(["bash", "--noprofile", "--norc", "-c", prelude + script],
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    @staticmethod
    def utils_function(name):
        utils = (SCRIPTS / "utils.sh").read_text(encoding="utf-8")
        return re.search(rf"(?ms)^{name}\(\) \{{.*?^\}}\n", utils).group()

    def system_tags(self, unsupported):
        menu = (SCRIPTS / "menus/create_vm_menu.sh").read_text(encoding="utf-8")
        parts = [re.search(r"(?ms)^declare -A VM_SYSTEM_TITLES=\(.*?^\)\n", menu).group(),
                 re.search(r"(?ms)^function vm_supported_rows\(\) \{.*?^\}\n", menu).group(),
                 re.search(r"(?ms)^    SYSTEM_OPTIONS=\(.*?^    \[\[ \$\{#EXTERNAL_OPTIONS\[@\]\} -gt 0 \]\][^\n]*\n", menu).group()]
        rows = self.run_bash("".join(parts) + 'printf "%s\\n" "${SYSTEM_OPTIONS[@]}"\n', unsupported).stdout.split("\n")
        return [tag for tag in rows[0:-1:2] if tag]

    def test_the_vm_menu_offers_only_the_systems_that_run_here(self):
        self.assertEqual(self.system_tags(""), ["1", "2", "3", "4", "5", "6"])
        self.assertEqual(self.system_tags(self.printed(True, "--unsupported")), ["3", "4"])

    def test_every_system_of_the_vm_menu_is_named_as_the_search_names_it(self):
        menu = (SCRIPTS / "menus/create_vm_menu.sh").read_text(encoding="utf-8")
        titles = re.findall(r'^  \[([0-9])\]="([^"]+)"$', menu, re.M)
        self.assertEqual(len(titles), 5)
        indexed = {item["title"] for item in self.index}
        for tag, title in titles:
            self.assertIn(title, indexed)
            self.assertRegex(menu, rf'(?m)^      {tag} "\$\(translate "{re.escape(title)}"\)"$')

    def linux_tags(self, unsupported):
        selector = (SCRIPTS / "vm/select_linux_iso.sh").read_text(encoding="utf-8")
        function = re.search(r"(?ms)^function select_linux_iso\(\) \{.*?^\}\n", selector).group()
        stubs = ("_cell_width() { printf '%s' \"${#1}\"; }\n"
                 "_pad_cell() { printf '%-*s' \"$2\" \"$1\"; }\n"
                 "dialog() { printf '%s\\n' \"$@\" >> \"$UNSUPPORTED.dialog\"; return 1; }\n")
        script = stubs + function + 'select_linux_iso || true\ncat "$UNSUPPORTED.dialog"\n'
        arguments = self.run_bash(script, unsupported).stdout.split("\n")
        rows = arguments[arguments.index("10") + 1:-1]
        return [tag for tag in rows[0::2] if tag]

    def test_the_linux_menu_offers_only_what_runs_here(self):
        self.assertEqual(self.linux_tags(""), ["1", "2", "3", "6", "4", "5"])
        unsupported = self.printed(True, "--unsupported", "archlinux-vm", "debian-vm", "ubuntu-vm")
        self.assertIn("menu:Create VM System Linux", unsupported.splitlines())
        self.assertIn("cs:debian-vm", unsupported.splitlines())
        self.assertEqual(self.linux_tags(unsupported), ["2", "6", "5"])

    def test_every_option_a_menu_filters_is_named_as_the_search_names_it(self):
        indexed = {item["title"] for item in self.index}
        named = []
        for script in ("hw_grafics_menu.sh", "storage_menu.sh"):
            menu = (SCRIPTS / "menus" / script).read_text(encoding="utf-8")
            named += re.findall(r'pmx_option_supported "([^"$]+)"', menu)
        network = (SCRIPTS / "menus/network_menu.sh").read_text(encoding="utf-8")
        community = re.search(r"(?ms)^declare -a COMMUNITY_SCRIPTS=\(.*?^\)", network).group()
        named += re.findall(r'^    "([^|"]+)\|', community, re.M)
        self.assertEqual(len(named), 5)
        for title in named:
            self.assertIn(title, indexed)

    def menu_tags(self, script, unsupported):
        menu = (SCRIPTS / "menus" / script).read_text(encoding="utf-8")
        block = re.search(r"(?ms)^# Only the options that run on this host.*?^(?=\n|# =+)", menu).group()
        block = block.replace("mapfile -t PMX_UNSUPPORTED < <(pmx_unsupported)\n", "")
        names = "HOST_OPTIONS VM_OPTIONS" if "HOST_OPTIONS" in block else "VM_OPTIONS"
        printed = "".join(f'printf "%s\\n" "${{{name}[@]}}"\n' for name in names.split())
        rows = self.run_bash(block + printed, unsupported).stdout.split("\n")
        return [tag for tag in rows[0:-1:2] if tag]

    def test_the_hardware_and_disk_menus_offer_only_what_runs_here(self):
        unsupported = self.printed(True, "--unsupported")
        self.assertEqual(self.menu_tags("hw_grafics_menu.sh", ""), ["1", "2", "5"])
        self.assertEqual(self.menu_tags("hw_grafics_menu.sh", unsupported), ["2"])
        self.assertEqual(self.menu_tags("storage_menu.sh", ""), ["1", "2", "3"])
        self.assertEqual(self.menu_tags("storage_menu.sh", unsupported), ["1", "2"])

    def test_intel_sriov_is_offered_only_with_an_intel_display_controller_on_amd64(self):
        menu = (SCRIPTS / "menus/hw_grafics_menu.sh").read_text(encoding="utf-8")
        block = re.search(r"(?ms)^# Only the options that run on this host.*?^(?=\n|# =+)", menu).group()
        block = block.replace("mapfile -t PMX_UNSUPPORTED < <(pmx_unsupported)\n", "")
        printed = 'printf "%s\\n" "${HOST_OPTIONS[@]}"\n'
        unsupported = self.printed(True, "--unsupported")
        for present, listed, expected in (("1", "", ["1", "2", "9"]), ("0", "", ["1", "2"]), ("1", unsupported, ["2"])):
            with self.subTest(present=present, arm=bool(listed)):
                rows = self.run_bash(f"INTEL_IGPU_PRESENT={present}\n" + block + printed, listed).stdout.split("\n")
                self.assertEqual([tag for tag in rows[0:-1:2] if tag], expected)
        self.assertIn('bash "$LOCAL_SCRIPTS/gpu_tpu/intel_igpu_sriov.sh"', menu)


class OpenedInPlaceTests(unittest.TestCase):
    def test_an_option_of_the_post_install_comes_selected(self):
        script = (SCRIPTS / "post_install/customizable_post_install.sh").read_text()
        self.assertIn('PRESELECTED_OPTION="${1:-}"', script)
        self.assertIn('--default-item "${preselected_item:-1}"', script)

    def test_a_utility_comes_selected(self):
        script = (SCRIPTS / "utilities/system_utils.sh").read_text()
        self.assertIn('PRESELECTED_UTILITY="${1:-}"', script)

    def test_a_helper_script_is_opened_on_its_own(self):
        script = (SCRIPTS / "menus/menu_Helper_Scripts.sh").read_text()
        self.assertIn('run_script_by_slug "$1"', script)

    def test_an_oci_application_opens_its_page(self):
        cli = (ROOT / "oci/src/proxmenux_oci/cli.py").read_text()
        self.assertIn('subparsers.add_parser("open"', cli)


class CatalogTabTests(unittest.TestCase):
    """The Monitor's Catalog tab lists the menu's own options and opens them."""

    @classmethod
    def setUpClass(cls):
        cls.search = load()
        cls.own = cls.search.own_entries() + cls.search.utility_entries() + cls.search.post_install_entries()
        cls.index = json.loads((SCRIPTS / "menus/search_index.json").read_text(encoding="utf-8"))

    def test_every_option_has_a_key_of_its_own(self):
        keys = [self.search.option_key(item["id"]) for item in self.own]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{16}", key) for key in keys))

    def test_create_route_with_cleanup_preserves_the_whole_vm_catalog_without_execution(self):
        main = SCRIPTS / "menus/main_menu.sh"
        current = main.read_text()
        legacy = current.replace('3) rm -f "$TEMP_FILE"; exec bash "$LOCAL_SCRIPTS/menus/create_vm_menu.sh"',
                                '3) exec bash "$LOCAL_SCRIPTS/menus/create_vm_menu.sh"')
        self.assertNotEqual(current, legacy)
        original_read = Path.read_text

        def snapshot(menu):
            def read(path, *args, **kwargs):
                return menu if path == main else original_read(path, *args, **kwargs)
            with unittest.mock.patch.object(Path, "read_text", read):
                placed = self.placed()
                public = {}
                for option in ("--sections", "--list"):
                    output = io.StringIO()
                    with unittest.mock.patch("sys.argv", ["search_menu.py", option]), \
                         unittest.mock.patch("sys.stdout", output):
                        self.search.main()
                    public[option] = json.loads(output.getvalue())
                return self.search.catalog_sections(placed), placed, public

        with unittest.mock.patch.object(self.search.subprocess, "run") as run, \
             unittest.mock.patch.object(self.search.subprocess, "Popen") as popen, \
             unittest.mock.patch.object(self.search.os, "execvp") as execute, \
             unittest.mock.patch.object(self.search.urllib.request, "urlopen") as download:
            expected = snapshot(legacy)
            actual = snapshot(current)
            self.assertEqual(actual, expected)
            vm = [item for item in actual[1] if item["section"] == "Create VM and LXC from template or script" and item["browse"]]
            listed = [item for item in vm if not item.get("catalog_after")]
            self.assertEqual(len(listed), 6)
            self.assertTrue(all(item["action"][1].endswith("/menus/create_vm_menu.sh") for item in listed))
            # The cloud images live in the Linux sub-menu and follow its option,
            # and the templates follow the cloud images.
            ordered = sorted(vm, key=lambda item: item["order"])
            cloud = [item for item in ordered if item.get("catalog_after")]
            self.assertEqual([item["english"] for item in cloud], ["Create VM from cloud image", "Create VM from template"])
            self.assertTrue(cloud[0]["action"][1].endswith("/vm/cloud_image_vm.sh"))
            self.assertTrue(cloud[1]["action"][1].endswith("/vm/cloud_template_vm.sh"))
            linux = next(item for item in vm if item["english"] == "Create VM System Linux")
            self.assertEqual(ordered.index(cloud[0]), ordered.index(linux) + 1)
            self.assertEqual(ordered.index(cloud[1]), ordered.index(linux) + 2)
            self.assertFalse(any("plain_lxc" in str(item["action"]) for item in actual[1]))
            for effect in (run, popen, execute, download):
                effect.assert_not_called()

    def test_catalog_vm_run_keeps_the_original_target_and_preset(self):
        class ProcessReplaced(Exception):
            pass

        entry = next(item for item in self.placed()
                     if item["english"] == "Create VM System NAS")
        self.assertEqual(entry["section"], "Create VM and LXC from template or script")
        self.assertTrue(entry["browse"])
        with unittest.mock.patch.dict(os.environ), \
             unittest.mock.patch("sys.argv", ["search_menu.py", "--run", self.search.option_key(entry["id"])]), \
             unittest.mock.patch.object(self.search.os, "execvp", side_effect=ProcessReplaced) as execute:
            with self.assertRaises(ProcessReplaced):
                self.search.main()
            execute.assert_called_once_with(entry["action"][0], entry["action"])
            self.assertEqual(os.environ["PROXMENUX_CATALOG_TARGET"], entry["action"][1])
        self.assertTrue(entry["action"][1].endswith("/menus/create_vm_menu.sh"))

    def test_section_reader_accepts_only_the_known_cleanup_and_never_executes_it(self):
        text = '\n'.join([
            '3 "$(translate "Create VM and LXC from template or script")"',
            '4 "$(translate "Disk Manager")"',
            '9 "$(translate "Unrecognized composite command")"',
            '3) rm -f "$TEMP_FILE"; exec bash "$LOCAL_SCRIPTS/menus/create_vm_menu.sh" ;;',
            '4) exec bash "$LOCAL_SCRIPTS/menus/storage_menu.sh" ;;',
            '9) touch /unexpected; exec bash "$LOCAL_SCRIPTS/menus/storage_menu.sh" ;;',
        ])
        with unittest.mock.patch.object(Path, "read_text", return_value=text), \
             unittest.mock.patch.object(self.search.subprocess, "run") as run, \
             unittest.mock.patch.object(self.search.os, "execvp") as execute:
            self.assertEqual(self.search.main_sections(), [
                ("Create VM and LXC from template or script", "menus/create_vm_menu.sh"),
                ("Disk Manager", "menus/storage_menu.sh"),
            ])
            run.assert_not_called()
            execute.assert_not_called()
        for error in (FileNotFoundError(), PermissionError()):
            with unittest.mock.patch.object(Path, "read_text", side_effect=error):
                self.assertEqual(self.search.main_sections(), [])
        with unittest.mock.patch.object(Path, "read_text", return_value=""):
            self.assertEqual(self.search.main_sections(), [])

    def test_the_page_every_option_links_to_is_in_the_docs_file(self):
        docs = json.loads((SCRIPTS / "menus/option_docs.json").read_text(encoding="utf-8"))
        missing = sorted({item["docs"] for item in self.own if item["docs"] and item["docs"] not in docs})
        self.assertEqual(missing, [])
        self.assertTrue(all("en" in texts for texts in docs.values()))

    def placed(self):
        return self.search.catalog_placement([dict(item) for item in self.own])

    def test_the_sections_are_the_main_menu_without_its_settings_and_catalogs(self):
        names = [section["name"] for section in self.search.catalog_sections()]
        self.assertEqual(names[:3], ["Settings post-install Proxmox", "Hardware: GPUs and Coral-TPU",
                                     "Create VM and LXC from template or script"])
        self.assertTrue({"Community Scripts", "OCI manager Apps (Technology Preview)", "Settings"}.isdisjoint(names))
        self.assertIn("Help and Info Commands", names)

    def test_every_section_lists_what_its_menu_lists(self):
        placed = self.placed()
        for section in self.search.catalog_sections():
            listed = [item for item in placed if item["section"] == section["name"] and item["browse"]]
            self.assertTrue(listed, section["name"])

    def test_options_come_in_the_order_of_their_menu(self):
        network = sorted((item for item in self.placed() if item["section"] == "Network Management" and item["browse"]),
                         key=lambda item: item["order"])
        self.assertEqual(network[0]["english"], "Real-time network usage (iftop)")
        create = [item["english"] for item in sorted((item for item in self.placed()
                  if item["section"] == "Create VM and LXC from template or script" and item["browse"]), key=lambda item: item["order"])]
        self.assertEqual(create[0], "Create VM System NAS")
        self.assertNotIn("ZimaOS", create)

    def test_an_option_below_a_section_is_only_found_by_a_search(self):
        placed = self.placed()
        for item in placed:
            if item["id"].startswith(("post:", "utility:")):
                self.assertTrue(item["section"] and not item["browse"], item["id"])

    def test_a_section_lists_the_community_scripts_its_menu_offers(self):
        external = {section["name"]: section["external"] for section in self.search.catalog_sections(self.placed())}
        # On a Backup Server the menu offers the PBS ones; the Monitor keeps
        # those of the product it runs on.
        self.assertEqual(external["Settings post-install Proxmox"],
                         ["cs:post-pve-install", "cs:microcode", "cs:post-pbs-install", "cs:pbs-microcode"])
        self.assertEqual(external["Network Management"], ["cs:nic-offloading-fix"])

    def test_a_menu_of_external_scripts_gives_way_to_its_scripts(self):
        placed = self.placed()
        external = {section["name"]: section["external"] for section in self.search.catalog_sections(placed)}
        macos = next(item for item in placed if item.get("english") == "Create VM System macOS (OSX-PROXMOX)")
        self.assertEqual(external["Create VM and LXC from template or script"],
                         [f"pmx:{self.search.option_key(macos['id'])}", "cs:haos-vm", "cs:docker-vm", "cs:nextcloud-vm"])
        others = next(item for item in placed if item.get("english") == "Create VM System Others (based Linux)")
        self.assertTrue(others["apart"])

    def test_every_community_scripts_option_names_a_script_the_menus_run(self):
        code = "\n".join(path.read_text(errors="ignore") for path in SCRIPTS.rglob("*.sh") if "tests" not in path.parts)
        for item in self.index:
            if item.get("via") == "community-scripts":
                self.assertTrue(item.get("cs"), item["title"])
                self.assertIn(f"/{item['cs']}.sh", code, item["title"])

    def test_every_third_party_script_the_menus_run_is_declared(self):
        # A script downloaded from outside the ProxMenux repository, to run it
        # or to keep its address for later, belongs to a known third party.
        declared = [prefix for entry in self.search.THIRD_PARTY.values() for prefix in entry["scripts"]]
        address = re.compile(r"https?://[A-Za-z0-9./_-]+\.sh\b|https://install\.[a-z.-]+")
        runs = re.compile(r"(curl|wget)[^\n]*(https?://\S+)[^\n]*\|\s*([A-Z_]+=\S+\s+)*(bash|sh)\b")
        unknown = set()
        for path in SCRIPTS.rglob("*.sh"):
            if "tests" in path.parts:
                continue
            for line in path.read_text(errors="ignore").splitlines():
                if line.lstrip().startswith("#"):
                    continue
                urls = set(address.findall(line)) | {m.group(2) for m in runs.finditer(line)}
                for url in urls:
                    if "MacRimi/ProxMenux" not in url and not any(url.startswith(prefix) for prefix in declared):
                        unknown.add(f"{path.relative_to(SCRIPTS)}: {url}")
        self.assertEqual(sorted(unknown), [])

    def test_every_third_party_is_named_by_the_option_that_runs_it(self):
        named = {item.get("third_party") for item in self.index} - {None}
        named |= {name for item in self.index for name in item.get("uses") or []}
        named |= {name for names in self.search.POST_INSTALL_USES.values() for name in names}
        self.assertTrue(named <= set(self.search.THIRD_PARTY), named - set(self.search.THIRD_PARTY))
        self.assertEqual(sorted(set(self.search.THIRD_PARTY) - named), [])

    def test_a_third_party_option_says_who_maintains_it(self):
        macos = next(item for item in self.own if item.get("english") == "Create VM System macOS (OSX-PROXMOX)")
        self.assertEqual(macos["third_party"]["name"], "OSX-PROXMOX")
        nvidia = next(item for item in self.own if item.get("english") == "Install/Update NVIDIA Drivers (Host + LXC)")
        self.assertEqual([m["name"] for m in nvidia["uses"]], ["keylase/nvidia-patch"])

    def test_the_backup_section_lists_its_menu_and_its_external_scripts_apart(self):
        backup = sorted((item for item in self.placed() if item["section"] == "Host Backup & Restore" and item["browse"]),
                        key=lambda item: item["order"])
        self.assertEqual(len([item for item in backup if not item["apart"]]), 6)
        self.assertEqual([item["english"] for item in backup if item["apart"]], ["proxmox_toolbox", "proxsave"])
        external = {section["name"]: section["external"] for section in self.search.catalog_sections(self.placed())}
        self.assertEqual(external["Host Backup & Restore"][0], "cs:host-backup")
        self.assertEqual(len(external["Host Backup & Restore"]), 3)
        menu = (SCRIPTS / "backup_restore/backup_host.sh").read_text()
        for item in self.index:
            if item["script"] == "backup_restore/backup_host.sh" and item.get("argument"):
                self.assertIn(f"        {item['argument']}) ", menu)

    def test_every_setting_of_the_post_install_is_explained_by_its_section(self):
        docs = json.loads((SCRIPTS / "menus/option_docs.json").read_text(encoding="utf-8"))
        tokens = {token for _, _, token in self.search.post_install_settings()}
        # The repositories have no section of their own in the documentation.
        self.assertEqual(sorted(tokens - set(self.search.POST_INSTALL_SECTIONS)), ["REPOS"])
        self.assertEqual(sorted(set(self.search.POST_INSTALL_SECTIONS) - tokens), [])
        self.assertEqual([s for s in self.search.POST_INSTALL_SECTIONS.values() if "en" not in docs.get(s, {})], [])

    def test_unrelated_options_do_not_parse_the_post_install_script(self):
        with unittest.mock.patch.object(self.search, "post_install_settings") as settings:
            self.assertEqual(self.search.post_install_includes(""), [])
            self.assertEqual(self.search.post_install_includes("storage/disks"), [])
            settings.assert_not_called()

    def test_the_automated_post_install_lists_every_setting_it_applies(self):
        auto = (SCRIPTS / "post_install/auto_post_install.sh").read_text()
        body = re.search(r"^run_complete_optimization\(\)\s*\{\n(.*?)^\}", auto, re.M | re.S).group(1)
        calls = re.findall(r"^\s*([a-z0-9_]+)\s*$", body, re.M)
        listed = self.search.automated_post_install_tokens()
        self.assertEqual(len(listed), len(set(listed)))
        not_settings = {"show_proxmenux_logo", "ensure_tools_json", "reboot", "else", "fi"}
        self.assertEqual(len(listed), len([call for call in calls if call not in not_settings]))
        automated = next(item for item in self.own if item["docs"] == "post-install/automated")
        self.assertEqual(len(automated["includes"][0]["items"]), len(listed))

    def test_the_customizable_post_install_lists_every_setting_by_category(self):
        custom = next(item for item in self.own if item["docs"] == "post-install/customizable")
        groups = custom["includes"]
        self.assertEqual(len(groups), len({g["group"] for g in groups}))
        self.assertEqual(sum(len(g["items"]) for g in groups), len(self.search.post_install_settings()))

    def test_the_docs_file_matches_the_documentation(self):
        result = subprocess.run(["python3", str(ROOT / ".github/scripts/build_option_docs.py"), "--check"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_only_an_option_of_the_list_is_opened(self):
        with self.assertRaises(SystemExit):
            with unittest.mock.patch("sys.argv", ["search_menu.py", "--run", "bash -c id"]), \
                    unittest.mock.patch.object(self.search, "own_entries", lambda: self.own[:1]), \
                    unittest.mock.patch.object(self.search, "utility_entries", lambda: []), \
                    unittest.mock.patch.object(self.search, "post_install_entries", lambda: []), \
                    unittest.mock.patch.object(self.search.os, "execvp") as execvp:
                self.search.main()
        execvp.assert_not_called()


class TranslationTests(unittest.TestCase):
    """What the search and the main menu say reaches the translation workflow,
    read with the folders the workflow itself passes."""

    @classmethod
    def setUpClass(cls):
        workflow = (ROOT / ".github/workflows/build-translation-cache.yml").read_text()
        extractor = runpy.run_path(str(ROOT / ".github/scripts/build_translation_cache.py"))
        folders = [ROOT / folder for folder in re.findall(r"--python-dir (\S+)", workflow)]
        cls.found = set(extractor["extract_python_texts"](folders))
        cls.found |= set(extractor["extract_translate_texts"](SCRIPTS))
        cls.triggers = workflow

    def test_every_text_of_the_search_is_found(self):
        source = (SCRIPTS / "menus/search_menu.py").read_text()
        said = set(re.findall(r"translate\('([^']+)'\)", source))
        self.assertIn("No results", said)
        self.assertEqual(sorted(said - self.found), [])

    def test_the_title_of_the_main_menu_is_found(self):
        self.assertIn("Main menu", self.found)

    def test_the_summary_of_every_application_is_found(self):
        extractor = runpy.run_path(str(ROOT / ".github/scripts/build_translation_cache.py"))
        found = set(extractor["extract_menu_index_texts"](SCRIPTS))
        index = json.loads((SCRIPTS / "menus/search_index.json").read_text(encoding="utf-8"))
        texts = {text for item in index for text in [item.get("summary"), item.get("about"), *(item.get("notes") or [])] if text}
        self.assertTrue(texts)
        self.assertEqual(sorted(texts - found), [])

    def test_a_change_in_the_search_runs_the_workflow(self):
        self.assertIn("'scripts/**/*.py'", self.triggers)


if __name__ == "__main__":
    unittest.main()
