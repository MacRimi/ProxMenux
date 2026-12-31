from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "AppImage/scripts"))

import plugin_repos  # noqa: E402
import plugins  # noqa: E402

URL = "https://github.com/example/proxmenux-plugins"


def manifest(**changes):
    data = {
        "schema": 1, "id": "easyzfs", "name": "EasyZFS", "version": "1.0.0",
        "description": "ZFS pools, datasets and shares.",
        "monitor_api": ">=1 <2", "products": ["pve"], "architectures": ["amd64", "arm64"],
        "page": "storage", "area": "node", "permissions": ["host:service", "root"],
        "app": {"runtime": "host", "port": 8880, "modes": ["integrated", "standalone"],
                "install": ["app/install.sh", "--yes"], "update": ["app/install.sh", "--update"],
                "uninstall": ["app/install.sh", "--uninstall"],
                "data": ["/var/lib/easyzfs"]},
    }
    data.update(changes)
    return data


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root = base / "plugins"
        self.remote = base / "remote"
        (self.remote / "plugins").mkdir(parents=True)
        (self.remote / "repository.json").write_text(json.dumps(
            {"schema": 1, "name": "Example plugins", "maintainer": "Example"}))
        self.publish(manifest())
        self.free_ports = set(range(1, 65536))
        for patch in (mock.patch.object(plugins, "PLUGINS_DIR", str(self.root)),
                      mock.patch.object(plugins, "STATE_FILE", str(self.root / "state.json")),
                      mock.patch.object(plugins, "_port_free", lambda port: port in self.free_ports),
                      mock.patch.object(plugin_repos, "_git", self.fake_git),
                      mock.patch.object(plugin_repos, "_product", lambda: "pve"),
                      mock.patch.object(plugin_repos, "_architecture", lambda: "amd64"),
                      mock.patch.object(plugin_repos, "_port_user", lambda port: "easyzfs"),
                      mock.patch.object(plugin_repos, "THIRD_PARTY", True)):
            patch.start()
            self.addCleanup(patch.stop)

    def fake_git(self, args, cwd=None, timeout=None):
        if args[0] == "clone":
            self.assertEqual(args[-2], URL)
            shutil.copytree(self.remote, args[-1], symlinks=True)
            return ""
        if args[:2] == ["rev-parse", "HEAD"]:
            return "c0ffee"
        raise AssertionError(args)

    def publish(self, data, folder=None):
        path = self.remote / "plugins" / (folder or data["id"])
        (path / "app").mkdir(parents=True, exist_ok=True)
        (path / "plugin.json").write_text(json.dumps(data))
        (path / "app" / "install.sh").write_text("#!/bin/bash\necho installed\n")
        (path / "icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
        return path

    def item(self, plugin_id="easyzfs"):
        return next(i for i in plugin_repos.catalog() if i["id"] == plugin_id)

    def test_only_plain_https_addresses(self):
        self.assertEqual(plugin_repos.normalise_url(URL + ".git/"), URL)
        self.assertEqual(plugin_repos.normalise_url("https://GitHub.com/a/b"), "https://github.com/a/b")
        for url in ("http://github.com/a/b", "https://user:pw@github.com/a/b", "https://github.com/a/b?x=1",
                    "git@github.com:a/b.git", "file:///srv/repo", "https://github.com/a/../b",
                    "https://github.com/", "ext::sh -c id", None):
            self.assertIsNone(plugin_repos.normalise_url(url), url)
        self.assertEqual(plugin_repos.repository_key(URL), "github-com-example-proxmenux-plugins")

    def test_versions(self):
        self.assertTrue(plugin_repos.newer("2.10.0", "2.9.31"))
        self.assertTrue(plugin_repos.newer("1.0.0", "1.0.0-beta.2"))
        self.assertTrue(plugin_repos.newer("v1.1", "1.0.9"))
        self.assertFalse(plugin_repos.newer("1.0.0", "1.0.0"))
        self.assertFalse(plugin_repos.newer("latest", "1.0.0"))

    def test_a_repository_lists_its_valid_plugins(self):
        broken = self.publish(manifest(id="broken", page="terminal"))
        os.symlink("/etc/shadow", broken / "shadow")
        plugin_repos.add_repository(URL)
        repo = plugin_repos.repositories()[0]
        self.assertEqual((repo["name"], repo["maintainer"], repo["commit"]), ("Example plugins", "Example", "c0ffee"))
        item = self.item()
        self.assertEqual(item["problems"], [])
        self.assertEqual(item["description"], "ZFS pools, datasets and shares.")
        self.assertTrue(item["icon"].startswith("data:image/svg+xml;base64,"))
        self.assertEqual(item["unsupported"], "")
        self.assertEqual((item["screenshots"], item["screenshot_credits"]), ([], []))
        self.assertIn("unknown page", self.item("broken")["problems"])
        self.assertIn("shadow is a link", self.item("broken")["problems"])
        with self.assertRaises(plugins.PluginError):
            plugin_repos.add_repository(URL)
        # The clones are not plugins of their own.
        self.assertEqual(plugins.installed(), [])

    def test_screenshots_cite_where_they_come_from(self):
        shot = "https://raw.githubusercontent.com/gnacho/easyzfs/main/assets/hero-en-dark.png"
        self.publish(manifest(screenshots=[shot]))
        plugin_repos.add_repository(URL)
        item = self.item()
        self.assertEqual(item["screenshots"], [shot])
        self.assertEqual(item["screenshot_credits"], [{"label": "github.com/gnacho/easyzfs",
                                                       "url": "https://github.com/gnacho/easyzfs"}])

    def test_install_copies_the_folder_and_waits_for_the_app(self):
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        with self.assertRaisesRegex(plugins.PluginError, "type the plugin id"):
            plugin_repos.install(key, "easyzfs", "standalone")
        with self.assertRaisesRegex(plugins.PluginError, "mode"):
            plugin_repos.install(key, "easyzfs", "docker", "easyzfs")
        self.free_ports.discard(8880)
        with self.assertRaisesRegex(plugins.PluginError, "port 8880 is in use by easyzfs"):
            plugin_repos.install(key, "easyzfs", None, "easyzfs")
        self.free_ports.add(8880)
        # Integrated unless the administrator chooses standalone.
        self.assertEqual(plugin_repos.install(key, "easyzfs", None, "easyzfs"), "install")
        self.assertTrue((self.root / "easyzfs" / "app" / "install.sh").is_file())
        plugin = plugins.installed()[0]
        self.assertEqual(plugins.status(plugin), "installing")
        self.assertFalse(plugin["state"]["enabled"])
        self.assertEqual(plugin["state"]["source"], {"repository": key, "url": URL, "commit": "c0ffee"})
        self.assertEqual(plugin["state"]["mode"], "integrated")
        self.assertEqual(len(plugin["state"]["app_secret"]), 64)
        self.assertEqual(plugins.page_tabs("storage", lambda area: True), [])
        with self.assertRaisesRegex(plugins.PluginError, "already installed"):
            plugin_repos.install(key, "easyzfs", "standalone", "easyzfs")
        with self.assertRaises(plugins.PluginError):
            plugins.set_enabled("easyzfs", True)

        self.assertTrue(plugins.finish_run("easyzfs", "install", 1))
        plugin = plugins.installed()[0]
        self.assertEqual(plugins.status(plugin), "install_failed")
        self.assertIn("exited with code 1", plugin["state"]["error"])
        self.assertEqual(plugins.retry_run("easyzfs"), "install")
        # Closing the terminal ends the command with a signal.
        self.assertTrue(plugins.finish_run("easyzfs", "install", -15))
        self.assertIn("terminal was closed", plugins.installed()[0]["state"]["error"])
        self.assertEqual(plugins.retry_run("easyzfs"), "install")
        self.assertTrue(plugins.finish_run("easyzfs", "install", 0))
        self.assertFalse(plugins.finish_run("easyzfs", "install", 0))
        state = plugins.installed()[0]["state"]
        self.assertEqual((state["status"], state["enabled"]), ("installed", True))
        self.assertEqual([t["path"] for t in plugins.page_tabs("storage", lambda area: True)], ["/plugins/easyzfs/"])
        self.assertEqual(self.item()["installed"], {"version": "1.0.0", "status": "installed", "from_here": True,
                                                    "enabled": True, "mode": "integrated", "integrated": True,
                                                    "error": "", "app_version": ""})
        # The key of the app never reaches the browser.
        self.assertNotIn(state["app_secret"], json.dumps(plugin_repos.catalog()))

    def test_an_update_keeps_the_mode_and_the_key(self):
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        plugin_repos.install(key, "easyzfs", None, "easyzfs")
        plugins.finish_run("easyzfs", "install", 0)
        secret = plugins.installed()[0]["state"]["app_secret"]
        self.publish(manifest(version="1.1.0"))
        plugin_repos.refresh()
        self.assertEqual(plugin_repos.update("easyzfs"), "update")
        state = plugins.installed()[0]["state"]
        self.assertEqual((state["mode"], state["app_secret"]), ("integrated", secret))
        # A new version that drops the installed mode is not installed over it.
        self.publish(manifest(version="1.2.0", app=dict(manifest()["app"], modes=["standalone"])))
        plugin_repos.refresh()
        plugins.finish_run("easyzfs", "update", 0)
        with self.assertRaisesRegex(plugins.PluginError, "installed mode"):
            plugin_repos.update("easyzfs")

    def test_standalone_apps_keep_their_own_address(self):
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        plugin_repos.install(key, "easyzfs", "standalone", "easyzfs")
        plugins.finish_run("easyzfs", "install", 0)
        state = plugins.installed()[0]["state"]
        self.assertEqual((state["mode"], "app_secret" in state), ("standalone", False))
        self.assertEqual(plugins.page_tabs("storage", lambda area: True), [])
        self.assertIsNone(plugins.app_target("easyzfs"))

    def test_updates_come_from_the_same_repository(self):
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        plugin_repos.install(key, "easyzfs", "standalone", "easyzfs")
        plugins.finish_run("easyzfs", "install", 0)
        self.assertFalse(self.item()["update"])
        with self.assertRaisesRegex(plugins.PluginError, "no newer version"):
            plugin_repos.update("easyzfs")

        self.publish(manifest(version="1.1.0"))
        plugin_repos.refresh()
        self.assertTrue(self.item()["update"])
        self.assertEqual(plugin_repos.available_updates(), {"easyzfs": "1.1.0"})
        self.assertEqual(plugin_repos.update("easyzfs"), "update")
        plugin = plugins.installed()[0]
        self.assertEqual((plugin["manifest"]["version"], plugins.status(plugin)), ("1.1.0", "updating"))
        self.assertTrue(plugins.finish_run("easyzfs", "update", 0))
        self.assertEqual(plugin_repos.available_updates(), {})

        self.publish(manifest(version="1.2.0", permissions=["host:service", "root", "network:any"]))
        plugin_repos.refresh()
        with self.assertRaisesRegex(plugins.PluginError, "new permissions"):
            plugin_repos.update("easyzfs")
        self.assertEqual(plugin_repos.update("easyzfs", "easyzfs"), "update")

    def test_uninstall_runs_the_app_command_and_keeps_its_data(self):
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        plugin_repos.install(key, "easyzfs", "integrated", "easyzfs")
        plugins.finish_run("easyzfs", "install", 0)
        self.assertEqual([t["id"] for t in plugins.page_tabs("storage", lambda area: True)], ["easyzfs"])
        self.assertEqual(plugins.uninstall("easyzfs"), "uninstall")
        plugin = plugins.installed()[0]
        self.assertEqual((plugins.status(plugin), plugin["state"]["enabled"]), ("uninstalling", False))
        self.assertEqual(plugins.page_tabs("storage", lambda area: True), [])
        with self.assertRaises(plugins.PluginError):
            plugins.set_enabled("easyzfs", True)
        # A failed uninstaller leaves it incomplete, to run again.
        self.assertTrue(plugins.finish_run("easyzfs", "uninstall", 2))
        plugin = plugins.installed()[0]
        self.assertEqual(plugins.status(plugin), "uninstall_failed")
        self.assertIn("exited with code 2", plugin["state"]["error"])
        self.assertEqual(plugins.retry_run("easyzfs"), "uninstall")
        self.assertTrue(plugins.finish_run("easyzfs", "uninstall", 0))
        self.assertEqual(plugins.installed(), [])
        self.assertFalse((self.root / "easyzfs").exists())
        self.assertNotIn("easyzfs", json.loads((self.root / "state.json").read_text()))
        # Offered again, as before installing it.
        self.assertNotIn("installed", self.item())

    def test_a_plugin_without_an_uninstaller_is_removed_at_once(self):
        data = manifest()
        del data["app"]["uninstall"]
        self.publish(data)
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        plugin_repos.install(key, "easyzfs", "standalone", "easyzfs")
        with self.assertRaisesRegex(plugins.PluginError, "busy"):
            plugins.uninstall("easyzfs")
        plugins.finish_run("easyzfs", "install", 0)
        self.assertIsNone(plugins.uninstall("easyzfs"))
        self.assertEqual(plugins.installed(), [])

    def test_a_removed_repository_leaves_its_plugins_installed(self):
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        plugin_repos.install(key, "easyzfs", "standalone", "easyzfs")
        plugin_repos.remove_repository(key)
        self.assertEqual(plugin_repos.repositories(), [])
        # It stays in the Catalog, without an origin, to be managed there.
        [item] = plugin_repos.catalog()
        self.assertEqual((item["id"], item["orphan"], item["name"], item["update"]), ("easyzfs", True, "EasyZFS", False))
        self.assertEqual([p["id"] for p in plugins.installed()], ["easyzfs"])
        self.assertFalse((self.root / "repositories" / key).exists())

    def test_the_official_plugins_come_with_proxmenux(self):
        official = self.root / "official" / "easyzfs"
        shutil.copytree(self.remote / "plugins" / "easyzfs", official)
        with mock.patch.object(plugin_repos, "VERSION_FILE", str(self.root / "missing")):
            repos = plugin_repos.repositories()
            self.assertEqual([(r["key"], r["name"], r["official"]) for r in repos], [("official", "ProxMenux", True)])
            item = self.item()
            self.assertTrue(item["official"])
            self.assertEqual(plugin_repos.install("official", "easyzfs", "standalone", "easyzfs"), "install")
            source = plugins.installed()[0]["state"]["source"]
            self.assertEqual(source["repository"], "official")
            with self.assertRaises(plugins.PluginError):
                plugin_repos.remove_repository("official")
            plugin_repos.refresh()  # Nothing to fetch: they come with ProxMenux updates.
            plugin_repos.add_repository(URL)
            self.assertEqual([r["key"] for r in plugin_repos.repositories()][0], "official")
            # The same id in another repository is not an update of the official one.
            self.publish(manifest(version="9.0.0"))
            plugin_repos.refresh()
            self.assertEqual(plugin_repos.available_updates(), {})
            # A newer official version, with a ProxMenux update, is.
            (official / "plugin.json").write_text(json.dumps(manifest(version="1.1.0")))
            self.assertEqual(plugin_repos.available_updates(), {"easyzfs": "1.1.0"})
            self.assertEqual(sorted((i["repository"], i["orphan"]) for i in plugin_repos.catalog()),
                             [("github-com-example-proxmenux-plugins", False), ("official", False)])
        # Neither folder is an installed plugin.
        self.assertEqual([p["id"] for p in plugins.installed()], ["easyzfs"])

    def test_repositories_of_others_wait_for_the_published_format(self):
        plugin_repos.add_repository(URL)
        with mock.patch.object(plugin_repos, "THIRD_PARTY", False):
            with self.assertRaisesRegex(plugins.PluginError, "not available yet"):
                plugin_repos.add_repository("https://github.com/other/plugins")
            self.assertEqual(plugin_repos.repositories(), [])
            self.assertEqual(plugin_repos.catalog(), [])

    def test_what_needs_other_hardware_is_shown_but_not_installed(self):
        lcd = manifest(id="aoostar-lcd", name="AOOSTAR LCD", permissions=["host:service"],
                       requires={"label": "AOOSTAR front LCD", "usb": ["0416:90a1"]})
        lcd["app"] = {"runtime": "host", "modes": ["standalone"], "install": ["app/install.sh"]}
        self.publish(lcd)
        fans = manifest(id="wtr-fans", name="Fans", requires={"label": "WTR MAX", "dmi_vendor": ["AOOSTAR"],
                                                               "dmi_product": ["WTR MAX"]})
        self.publish(fans)
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        other = {"dmi_vendor": ["supermicro"], "dmi_product": ["x11sch"]}
        with mock.patch.object(plugin_repos, "_dmi", lambda: other), \
             mock.patch.object(plugin_repos, "_usb_ids", lambda: {"1d6b:0002"}):
            items = {i["id"]: i for i in plugin_repos.catalog()}
            self.assertEqual(sorted(items), ["aoostar-lcd", "easyzfs", "wtr-fans"])
            self.assertEqual(items["aoostar-lcd"]["unsupported"], "hardware")
            self.assertEqual(items["easyzfs"]["unsupported"], "")
            with self.assertRaisesRegex(plugins.PluginError, "hardware"):
                plugin_repos.install(key, "aoostar-lcd", "standalone", "")
        aoostar = {"dmi_vendor": ["aoostar"], "dmi_product": ["wtr max"]}
        with mock.patch.object(plugin_repos, "_dmi", lambda: aoostar), \
             mock.patch.object(plugin_repos, "_usb_ids", lambda: {"0416:90a1"}):
            items = {i["id"]: i for i in plugin_repos.catalog()}
            self.assertEqual(items["aoostar-lcd"]["unsupported"], "")
            self.assertEqual(items["aoostar-lcd"]["requires"], "AOOSTAR front LCD")
            self.assertIsNone(items["aoostar-lcd"]["app"]["port"])
            # A service has no web interface: no integrated mode, and no port to check.
            self.free_ports.clear()
            with self.assertRaisesRegex(plugins.PluginError, "mode"):
                plugin_repos.install(key, "aoostar-lcd", "integrated", "aoostar-lcd")
            self.assertEqual(plugin_repos.install(key, "aoostar-lcd", None, "aoostar-lcd"), "install")
            plugins.finish_run("aoostar-lcd", "install", 0)
            self.assertEqual(plugins.installed()[0]["state"]["mode"], "standalone")
        # Installed, it stays in the Catalog to be managed even if the panel is
        # unplugged, without offering a version it could not install.
        lcd["version"] = "2.9.32"
        self.publish(lcd)
        plugin_repos.refresh()
        with mock.patch.object(plugin_repos, "_dmi", lambda: aoostar), \
             mock.patch.object(plugin_repos, "_usb_ids", lambda: set()):
            items = {i["id"]: i for i in plugin_repos.catalog()}
            self.assertIn("aoostar-lcd", items)
            self.assertFalse(items["aoostar-lcd"]["update"])
            self.assertEqual(plugin_repos.available_updates(), {})
        with mock.patch.object(plugin_repos, "_dmi", lambda: aoostar), \
             mock.patch.object(plugin_repos, "_usb_ids", lambda: {"0416:90a1"}):
            self.assertEqual(plugin_repos.available_updates(), {"aoostar-lcd": "2.9.32"})

    def test_hardware_is_read_from_the_firmware_and_the_usb_bus(self):
        root = self.root.parent
        (root / "dmi").mkdir()
        (root / "dmi" / "sys_vendor").write_text("AOOSTAR\n")
        (root / "dmi" / "product_name").write_text("WTR MAX\n")
        (root / "usb" / "1-2").mkdir(parents=True)
        (root / "usb" / "1-2" / "idVendor").write_text("0416\n")
        (root / "usb" / "1-2" / "idProduct").write_text("90A1\n")
        with mock.patch.object(plugin_repos, "DMI_DIR", str(root / "dmi")), \
             mock.patch.object(plugin_repos, "USB_DIR", str(root / "usb")):
            self.assertTrue(plugin_repos.hardware_matches({"label": "x", "dmi_product": ["wtr max"], "usb": ["0416:90a1"]}))
            self.assertFalse(plugin_repos.hardware_matches({"label": "x", "dmi_vendor": ["Minisforum"]}))
            self.assertFalse(plugin_repos.hardware_matches({"label": "x", "usb": ["1234:5678"]}))

    @contextmanager
    def fake_auth(self, mode):
        import types
        auth = types.SimpleNamespace(
            stored=[], revoked=[], JWT_ISSUER="proxmenux-monitor", JWT_AUDIENCE="api",
            load_auth_config=lambda: {}, access_mode=lambda config: mode,
            find_user=lambda name, config=None: {"uid": "u1", "username": name} if name == "Pedro" else None,
            _get_jwt_secret=lambda: "s" * 48)
        auth.store_api_token_metadata = lambda token, name, scope, plugin: (
            auth.stored.append((name, scope, plugin)) or {"id": "tok1"})
        auth.revoke_api_token = lambda token_id: auth.revoked.append(token_id)
        # patch.dict(sys.modules, ...) also discards imports made by grant().
        # Some native dependencies of jwt can only be loaded once per process.
        previous = sys.modules.get("auth_manager", mock.sentinel.missing)
        sys.modules["auth_manager"] = auth
        try:
            yield auth
        finally:
            if previous is mock.sentinel.missing:
                sys.modules.pop("auth_manager", None)
            else:
                sys.modules["auth_manager"] = previous

    def test_a_plugin_that_reads_the_monitor_api_gets_its_own_token(self):
        import plugin_access
        self.publish(manifest(id="proxdnx", name="ProxDnx", permissions=["host:service", "root", "monitor:api:read"]))
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        with self.fake_auth("password") as auth, \
             mock.patch.object(plugin_access, "monitor_url", lambda: "http://127.0.0.1:8008"):
            plugin_repos.install(key, "proxdnx", "standalone", "proxdnx", username="Pedro")
            plugin_repos.install(key, "easyzfs", "standalone", "easyzfs", username="Pedro")
            state = json.loads((self.root / "state.json").read_text())
            self.assertEqual(state["proxdnx"]["monitor_url"], "http://127.0.0.1:8008")
            self.assertEqual(state["proxdnx"]["monitor_token_id"], "tok1")
            self.assertTrue(state["proxdnx"]["monitor_token"].startswith("ey"))
            # The token belongs to the plugin, not to the account that installed it.
            self.assertEqual(auth.stored, [("Plugin proxdnx", "read_only", "proxdnx")])
            self.assertNotIn("monitor_token", state["easyzfs"])
            # The token never reaches the browser.
            self.assertNotIn("monitor_token", json.dumps(plugin_repos.catalog()))
            self.assertNotIn("monitor_token", json.dumps([plugins.summary(p) for p in plugins.installed()]))
            plugins.finish_run("proxdnx", "install", 0)
            plugins.uninstall("proxdnx")
            plugins.finish_run("proxdnx", "uninstall", 0)
            self.assertEqual(auth.revoked, ["tok1"])
        self.assertIsNotNone(sys.modules.get("jwt"), "The auth fixture must preserve the token library loaded by grant")
        # An open Monitor needs no token: only its address.
        with self.fake_auth("open"), \
             mock.patch.object(plugin_access, "monitor_url", lambda: "https://127.0.0.1:8008"):
            plugin_repos.install(key, "proxdnx", "standalone", "proxdnx", username=None)
            entry = json.loads((self.root / "state.json").read_text())["proxdnx"]
            self.assertEqual((entry["monitor_url"], "monitor_token" in entry), ("https://127.0.0.1:8008", False))

    def test_a_plugin_installed_without_accounts_gets_its_token_once_they_are_on(self):
        import plugin_access
        perms = ["host:service", "root", "monitor:api:read"]
        self.publish(manifest(id="proxdnx", name="ProxDnx", permissions=perms))
        plugin_repos.add_repository(URL)
        key = plugin_repos.repositories()[0]["key"]
        with mock.patch.object(plugin_access, "monitor_url", lambda: "http://127.0.0.1:8008"):
            with self.fake_auth("open"):
                plugin_repos.install(key, "proxdnx", "standalone", "proxdnx", username=None)
                plugins.finish_run("proxdnx", "install", 0)
            self.assertNotIn("monitor_token", json.loads((self.root / "state.json").read_text())["proxdnx"])
            # Accounts are turned on: the next update brings the plugin its token.
            self.publish(manifest(id="proxdnx", name="ProxDnx", permissions=perms, version="1.1.0"))
            plugin_repos.refresh()
            with self.fake_auth("password") as auth:
                plugin_repos.update("proxdnx", username="Pedro")
                entry = json.loads((self.root / "state.json").read_text())["proxdnx"]
                self.assertEqual(entry["monitor_token_id"], "tok1")
                self.assertTrue(entry["monitor_token"].startswith("ey"))
                self.assertEqual(auth.stored, [("Plugin proxdnx", "read_only", "proxdnx")])
                # Once it has one, later updates keep it instead of issuing another.
                plugins.finish_run("proxdnx", "update", 0)
                self.publish(manifest(id="proxdnx", name="ProxDnx", permissions=perms, version="1.2.0"))
                plugin_repos.refresh()
                plugin_repos.update("proxdnx", username="Pedro")
                self.assertEqual(len(auth.stored), 1)

    def test_a_failed_refresh_keeps_the_last_copy(self):
        plugin_repos.add_repository(URL)
        (self.remote / "repository.json").unlink()
        plugin_repos.refresh()
        repo = plugin_repos.repositories()[0]
        self.assertIn("repository.json", repo["error"])
        self.assertEqual(self.item()["version"], "1.0.0")


if __name__ == "__main__":
    unittest.main()
