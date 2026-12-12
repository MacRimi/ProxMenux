"""Offline Monitor integration. Never import the host health workers or start a guest."""
import ast
import json
from pathlib import Path
from queue import Queue
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "AppImage" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import guest_snapshots as snapshots
import health_thresholds as thresholds
import notification_events as events
import notification_templates as templates

STAMP = 1767100000
DAY = 86400
CONFIG = f"""memory: 512
[pve:pending]
memory: 2048
[pve:cloudinit]
snaptime: 1500000000
[before-upgrade]
# Private notes
snaptime: {STAMP}
lxc.environment: PASSWORD=do-not-export
memory: 128
[creating]
snaptime: 12345
snapstate: prepare
[removing]
snapstate: delete
snaptime: 12346
[current]
snaptime: 10000
[undated]
snaptime: invalid
"""


def extract(filename, name, scope):
    source = SCRIPTS / filename
    tree = ast.parse(source.read_text())
    fn = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module([fn], []), str(source), "exec"), scope)
    return scope[name]


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for directory in ("lxc", "qemu-server"):
            (self.root / directory).mkdir()
        self.ct = self.root / "lxc" / "101.conf"
        self.ct.write_text(CONFIG)
        self.vm = self.root / "qemu-server" / "102.conf"
        self.vm.write_text(CONFIG)
        self.active = {}
        self.db = SimpleNamespace(record_error=self.record, clear_error=self.active.pop,
                                  get_active_errors=lambda: list(self.active.values()))

    def record(self, key, category, severity, reason, details):
        self.active[key] = dict(error_key=key, category=category, severity=severity,
                                reason=reason, details=details)

    def check(self, days=7, now=STAMP + 7 * DAY + 1):
        return snapshots.check_age(days, now, self.db.get_active_errors(), self.db, self.root)

    def test_details_are_metadata_only_and_live_config_is_unchanged(self):
        read = extract("flask_server.py", "_read_pve_conf_fast", {"_NUMERIC_CONF_KEYS": {"memory"}})
        for path in [self.ct, self.vm]:
            rows = []
            config = read(path, snapshots=rows)
            self.assertEqual(config, read(path))
            self.assertEqual(config["memory"], 512)
            self.assertEqual(rows, [{"name": "before-upgrade", "snaptime": STAMP},
                                    {"name": "undated", "snaptime": None}])
            self.assertNotIn("do-not-export", json.dumps([config, rows]))
        self.assertEqual(snapshots.completed("memory: 256\n"), [])

    def test_strict_limit_and_independent_local_guests(self):
        (self.root / "other-node").mkdir()
        (self.root / "other-node" / "103.conf").write_text(CONFIG)
        self.assertIsNone(self.check(now=STAMP + 7 * DAY))
        self.assertEqual(len(self.check()["checks"]), 2)
        self.assertEqual(len(self.active), 2)
        self.ct.unlink()
        self.assertEqual(set(self.check()["checks"]), {"VM 102 / before-upgrade"})
        self.assertEqual(len(self.active), 1)
        self.assertIsNone(self.check(8))
        self.assertFalse(self.active)

    def test_unavailable_configuration_is_not_deletion_and_zero_disables_reads(self):
        self.check()
        self.ct.write_text("")
        (self.root / "qemu-server").rename(self.root / "offline")
        self.check()
        self.assertEqual(len(self.active), 2)
        with patch.object(Path, "iterdir", side_effect=AssertionError):
            self.assertIsNone(self.check(0))
        self.assertFalse(self.active)

    def test_reusing_a_name_does_not_inherit_the_previous_alert(self):
        self.check()
        original = set(self.active)
        self.ct.write_text(CONFIG.replace(str(STAMP), str(STAMP - 1)))
        self.check()
        self.assertEqual(len(set(self.active) - original), 1)
        self.assertEqual(len(self.active), 2)

    def test_thresholds_and_scheduler(self):
        clock = SimpleNamespace(time=lambda: STAMP + 10 * DAY)
        check = extract("health_monitor.py", "_check_guest_snapshots",
                        {"time": clock, "health_persistence": self.db})
        monitor = SimpleNamespace(platform_type="pbs", cached_results={}, last_check_times={})
        self.addCleanup(thresholds.invalidate_cache)
        thresholds.invalidate_cache()
        with patch.object(thresholds, "_CONFIG_PATH", str(self.root / "test.json")), \
                patch.object(thresholds, "_DB_DIR", str(self.root)), \
                patch.object(snapshots, "check_age", return_value=None) as scan:
            self.assertIsNone(check(monitor, []))
            scan.assert_not_called()
            monitor.platform_type = "pve"
            self.assertEqual(thresholds.get("guest_snapshots", "days"), 0)
            for bad in (True, -1, 0.1, 3651, "nan"):
                with self.assertRaises(thresholds.ThresholdValidationError):
                    thresholds.save({"guest_snapshots": {"days": bad}})
            thresholds.save({"guest_snapshots": {"days": 7}})
            check(monitor, [])
            check(monitor, [])
            scan.assert_called_once_with(7, clock.time(), [], self.db)
            thresholds.reset_section("guest_snapshots")
            check(monitor, [])
            self.assertEqual(scan.call_args.args[0], 0)

    def test_real_notification_poller_deduplicates_and_does_not_announce_removal(self):
        queue = Queue()
        self.check()
        collector = events.PollingCollector(queue)
        with patch.dict(sys.modules, health_persistence=SimpleNamespace(health_persistence=self.db)), \
                patch.object(events, "_hostname", return_value="lab"), \
                patch.object(events.startup_grace, "should_suppress_category", return_value=False), \
                patch.object(collector, "_persist_last_notified"), \
                patch.object(collector, "_save_known_errors_meta"), \
                patch.object(thresholds, "get", return_value=7), \
                patch.object(events.time, "time", return_value=STAMP + 8 * DAY) as now:
            collector._check_persistent_health()
            self.assertEqual(queue.qsize(), 2)
            event = queue.get()
            self.assertEqual(event.event_type, "guest_snapshot_old")
            self.assertNotEqual(queue.get().fingerprint, event.fingerprint)
            for language in ("en", "es", "de", "fr", "it", "pt", "ru", "sv", "sk"):
                message = templates.render_template(event.event_type, event.data, language=language)
                self.assertIn("before-upgrade", message["body"])
                self.assertIn("UTC", message["body"])
                self.assertNotIn("{", message["body"])
            now.return_value += 2 * DAY
            collector._check_persistent_health()
            self.check(0)
            collector._check_persistent_health()
            self.assertTrue(queue.empty())


if __name__ == "__main__":
    unittest.main()
