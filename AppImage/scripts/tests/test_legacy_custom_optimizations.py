import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import post_install_versions as versions  # noqa: E402


# Stock outputs from v1.1.7 scripts/post_install/customizable_post_install.sh
FILES = {
    "sysctl.d/99-maxwatches.conf": b"""# ProxMenux configuration

fs.inotify.max_user_watches = 1048576
fs.inotify.max_user_instances = 1048576
fs.inotify.max_queued_events = 1048576
""",
    "security/limits.d/99-limits.conf": b"""# ProxMenux configuration

* soft     nproc          1048576
* hard     nproc          1048576
* soft     nofile         1048576
* hard     nofile         1048576
root soft     nproc          unlimited
root hard     nproc          unlimited
root soft     nofile         unlimited
root hard     nofile         unlimited
""",
    "sysctl.d/99-maxkeys.conf": b"""# ProxMenux configuration

kernel.keys.root_maxkeys=1000000
kernel.keys.maxkeys=1000000
""",
    "sysctl.d/99-swap.conf": b"""# ProxMenux configuration

vm.swappiness = 10
vm.vfs_cache_pressure = 100
""",
    "sysctl.d/99-fs.conf": b"""# ProxMenux configuration

fs.nr_open = 12000000
fs.file-max = 9223372036854775807
fs.aio-max-nr = 1048576
""",
    "logrotate.conf": b"""# ProxMenux optimized configuration
daily
su root adm
rotate 7
create
compress
size=10M
delaycompress
copytruncate

include /etc/logrotate.d
""",
}


class LegacyCustomTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / "installed_tools.json"
        self.registry.write_text('{"time_sync":true}')
        for name, data in FILES.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        etc = patch.object(versions, "_ETC", self.root)
        etc.start()
        self.addCleanup(etc.stop)

    def load(self):
        return versions.load_installed_tools(self.registry)

    def test_logrotate_uses_custom_flow_without_writing_registry(self):
        before = self.registry.read_bytes()
        item = self.load().get("logrotate")
        self.assertEqual(item, {"installed": True, "version": "1.0", "source": "custom"})
        self.assertEqual(self.registry.read_bytes(), before)

    def test_only_custom_updates_even_when_auto_is_available(self):
        keys = ("system_limits", "logrotate")
        auto = {key: {"version": "3.0"} for key in keys}
        custom = {key: {"version": "1.1"} for key in keys}
        installed = self.load()
        updates = versions._detect_updates(auto, custom, installed)
        self.assertEqual([(u["key"], u["source"]) for u in updates],
                         [("logrotate", "custom"), ("system_limits", "custom")])
        self.assertEqual(versions._detect_updates(auto, {}, installed), [])

    def test_require_complete_unmodified_profiles(self):
        for name, data in FILES.items():
            with self.subTest(name=name):
                path = self.root / name
                key = "logrotate" if name == "logrotate.conf" else "system_limits"
                path.unlink()
                self.assertNotIn(key, self.load())
                path.write_bytes(data + b"# local edit\n")
                self.assertNotIn(key, self.load())
                path.write_bytes(data.replace(b"configuration\n\n", b"configuration\n")
                                 .replace(b"configuration\ndaily", b"configuration (Log2RAM-friendly)\ndaily"))
                self.assertNotIn(key, self.load())
                path.write_bytes(data)

    def test_explicit_entries_win(self):
        for key in ("system_limits", "logrotate"):
            for value in (False, {"installed": False}, True, {"installed": True, "source": "auto"}):
                self.registry.write_text(json.dumps({key: value}))
                item = self.load()[key]
                self.assertNotEqual(item["source"], "custom")
                self.assertEqual(item["installed"], value if isinstance(value, bool) else value["installed"])

    def test_skip_missing_or_invalid_registry(self):
        self.registry.unlink()
        for data in (None, "{", ""):
            if data is not None:
                self.registry.write_text(data)
            self.assertFalse({"system_limits", "logrotate"}.intersection(self.load()))

    def test_ignore_symlink_and_keep_independent_profile(self):
        path = self.root / "logrotate.conf"
        backup = path.rename(self.root / "original")
        path.symlink_to(backup)
        installed = self.load()
        self.assertNotIn("logrotate", installed)
        self.assertIn("system_limits", installed)

    def test_cached_updates_follow_edits_deletion_and_restore(self):
        scripts = Path(__file__).resolve().parents[3] / "scripts/post_install"
        load = versions.load_installed_tools
        with patch.multiple(versions, _cache={}, _INSTALLED_JSON=self.registry,
                            load_installed_tools=lambda: load(self.registry),
                            _AUTO_SCRIPT=scripts / "auto_post_install.sh",
                            _CUSTOM_SCRIPT=scripts / "customizable_post_install.sh",
                            _write_persisted_snapshot=lambda *args: None,
                            _load_notified_versions_from_disk=dict):
            def keys():
                return {u["key"] for u in versions.get_updates()} & {"logrotate", "system_limits"}

            versions.scan(persist=False)
            self.assertEqual(keys(), {"logrotate", "system_limits"})
            (self.root / "logrotate.conf").write_bytes(b"local")
            self.assertEqual(keys(), {"system_limits"})
            (self.root / "sysctl.d/99-fs.conf").unlink()
            self.assertEqual(keys(), set())
            (self.root / "logrotate.conf").write_bytes(FILES["logrotate.conf"])
            self.assertEqual(keys(), {"logrotate"})
