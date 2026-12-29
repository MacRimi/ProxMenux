"""A change to a qualified fixture alone must trigger the workflow that runs it."""
from pathlib import Path
import runpy
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


class QualifiedPathsTests(unittest.TestCase):
    def test_each_lane_file_triggers_both_events(self):
        manifest = runpy.run_path(str(ROOT / ".github/scripts/run_offline_qualified.py"))
        workflow = (ROOT / ".github/workflows/test-offline-qualified.yml").read_text(encoding="utf-8")
        events = yaml.load(workflow, Loader=yaml.BaseLoader)["on"]
        for event in ("pull_request", "push"):
            paths = events[event]["paths"]
            for lane in ("PYTHON_FILES", "NODE_FILES"):
                # The workflow lists individual files or their whole directory tree.
                missing = [
                    name for name in manifest[lane]
                    if name not in paths and not any(f"{parent}/**" in paths for parent in Path(name).parents)
                ]
                with self.subTest(event=event, lane=lane):
                    self.assertFalse(missing, f"Missing workflow paths: {', '.join(missing)}")


if __name__ == "__main__":
    unittest.main()
