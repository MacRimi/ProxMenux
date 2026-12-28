"""The optional status belongs only to its installation and cannot change updates."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage" / "scripts"))
import oci_instance_info as info  # noqa: E402


class PipelineStatus(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(info, ROOT=str(root / "instances"),
                                         ENGINE_REMOTE=str(root), _conf_dir=lambda: root))
        self.enterContext(patch.object(info.oci_console_logs, "configured_log", return_value=None))
        self.installation = "50000000-3000-4000-8000-000000000022"
        self.conf = root / "120.conf"
        self.conf.write_text(f"# proxmenux-instance={self.installation}\n")
        self.record = root / "instances/120/oci-compose.json"
        self.record.parent.mkdir(parents=True)
        self.installed = "sha256:" + "a" * 64
        self.candidate = "sha256:" + "b" * 64
        self.guest()
        self.status = root / "pipeline-status" / f"{self.installation}.json"
        self.now = int(time.time())
        self.enterContext(patch.object(info.time, "time", return_value=self.now))
        self.data = dict(schema_version=1, reported_at=self.now, source="Build 23", stable="2.4.0",
                         installed_digest=self.installed, candidate="2.4.1", candidate_digest=self.candidate,
                         checks={"digest": self.candidate, "result": "passed"}, window_utc="02:00-03:00")
        self.default = info.info(120, with_pipeline=True)

    def guest(self, **fields):
        record = dict(schema_version=1, vmid=120, installation_id=self.installation, status="installed",
                      observed={"image": {"manifest_digest": self.installed}})
        self.record.write_text(json.dumps({**record, **fields}))

    def publish(self, **changes):
        self.status.parent.mkdir(mode=0o700, exist_ok=True)
        self.status.write_text(json.dumps({**self.data, **changes}))
        self.status.chmod(0o600)
        return info.info(120, with_pipeline=True)

    def test_only_the_display_changes(self):
        before = self.record.read_bytes()
        self.assertNotIn("pipeline", self.default)
        view = self.publish(secret="never expose", checks={"result": "passed", "digest": self.candidate,
                                                         "logs": "private"})
        self.assertEqual(view, info.info(120, with_pipeline=True))
        with patch.object(info, "_pipeline_status", side_effect=AssertionError("not a modal request")):
            self.assertEqual(info.info(120), self.default)
        self.assertEqual(view.pop("pipeline"), {
            "source": "Build 23", "stable": "2.4.0", "candidate": "2.4.1",
            "candidate_digest": self.candidate, "installed_digest": self.installed, "checks": "passed",
            "window_utc": "02:00-03:00", "reported_at": self.now})
        self.assertEqual(view, self.default)
        self.assertEqual(self.record.read_bytes(), before)
        self.status.unlink()
        self.assertEqual(info.info(120, with_pipeline=True), self.default)

    def test_checks_must_match_the_exact_candidate(self):
        for result in ("passed", "failed", "pending"):
            view = self.publish(checks=dict(result=result, digest=self.candidate))
            self.assertEqual(view["pipeline"]["checks"], result)
        for checks in (None, {}, "passed", dict(result="passed", digest=self.installed),
                       dict(result="unexpected", digest=self.candidate)):
            self.assertNotIn("checks", self.publish(checks=checks)["pipeline"])
        self.assertNotIn("window_utc", self.publish(window_utc="24:00-25:00")["pipeline"])

    def test_unrelated_or_stale_reports_are_absent(self):
        for change in (dict(schema_version=2), dict(schema_version=True), dict(source="<b>unsafe"),
                       dict(installed_digest=self.candidate), dict(candidate_digest="missing"),
                       dict(stable="bad/tag"), dict(stable=[]), dict(stable=""),
                       dict(candidate="x" * 129), dict(reported_at=self.now + 1),
                       dict(reported_at=self.now - 86400), dict(reported_at="now")):
            with self.subTest(change=change):
                self.assertEqual(self.publish(**change), self.default)
        self.assertIn("pipeline", self.publish(reported_at=self.now - 86399))
        for fields in (dict(status="failed"), dict(status="updating"), dict(pending_transaction="busy"),
                       dict(stack={"members": [{"vmid": 120}]}), dict(stack_member={"primary_vmid": 120}),
                       dict(vmid=121), dict(observed={}), dict(observed={"image": {"manifest_digest": self.candidate}})):
            self.guest(**fields)
            self.assertNotIn("pipeline", info.info(120, with_pipeline=True))
        self.guest()
        self.conf.write_text("# proxmenux-instance=50000000-3000-4000-8000-000000000023\n")
        self.assertNotIn("pipeline", info.info(120, with_pipeline=True))

    def test_bad_files_cannot_break_the_instance_card(self):
        self.publish()
        for data in (b"{", b"[]", b"\xff", b"[" * 1500 + b"]" * 1500,
                     json.dumps(self.data).encode() + b" " * 4096):
            self.status.write_bytes(data)
            self.assertEqual(info.info(120, with_pipeline=True), self.default)
        self.publish()
        self.status.chmod(0o666)
        self.assertEqual(info.info(120, with_pipeline=True), self.default)
        self.status.chmod(0o600)
        saved = self.status.rename(self.status.with_suffix(".old"))
        self.status.symlink_to(saved)
        self.assertEqual(info.info(120, with_pipeline=True), self.default)
        self.status.unlink()
        os.mkfifo(self.status)
        self.assertEqual(info.info(120, with_pipeline=True), self.default)
        self.status.unlink()
        saved.rename(self.status)
        folder = self.status.parent
        target = folder.rename(folder.with_name("elsewhere"))
        folder.symlink_to(target, target_is_directory=True)
        self.assertEqual(info.info(120, with_pipeline=True), self.default)


if __name__ == "__main__":
    unittest.main()
