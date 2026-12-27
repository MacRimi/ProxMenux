"""Exercise the actual events handler without starting the Monitor or calling Proxmox."""
import ast
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000
DAY = 86400


class SystemLogEvents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ROOT / "AppImage/scripts/flask_server.py"
        route = next(node for node in ast.parse(server.read_text()).body
                     if isinstance(node, ast.FunctionDef) and node.name == "api_events")
        route.decorator_list = []
        cls.code = compile(ast.Module(body=[route], type_ignores=[]), str(server), "exec")

    def response(self, ages, returncode=0, **args):
        tasks = [dict(upid=str(i), starttime=NOW - age if age is not None else 0)
                 for i, age in enumerate(ages)]
        scope = dict(
            request=SimpleNamespace(args=args), jsonify=lambda data: data,
            time=SimpleNamespace(time=lambda: NOW), datetime=datetime, json=json,
            subprocess=SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(
                returncode=returncode, stdout=json.dumps(tasks))),
        )
        exec(self.code, scope)
        return scope["api_events"]()

    def events(self, ages, **args):
        result = self.response(ages, **args)
        self.assertNotIn("error", result)
        self.assertEqual(result["total"], len(result["events"]))
        return [event["upid"] for event in result["events"]]

    def test_selected_range_includes_boundary_and_excludes_older_events(self):
        ages = [0, DAY, DAY + 1, 3 * DAY, 3 * DAY + 1, None]
        self.assertEqual(self.events(ages, since_days="1"), ["0", "1"])
        self.assertEqual(self.events(ages, since_days="3"), ["0", "1", "2", "3"])
        self.assertEqual(self.events([DAY + 1], since_days="1"), [])

    def test_limit_applies_to_matching_tasks_and_unfiltered_clients_still_work(self):
        ages = [4 * DAY, 1, 2]
        self.assertEqual(self.events(ages, limit="1", since_days="1"), ["1"])
        self.assertEqual(self.events(ages, limit="1"), ["0"])
        self.assertEqual(self.events([None, 100 * DAY]), ["0", "1"])

    def test_custom_range_uses_the_log_count_bounds(self):
        for days in ("0", "-2", "invalid"):
            self.assertEqual(self.events([1, 2 * DAY], since_days=days), ["0"])
        self.assertEqual(self.events([90 * DAY, 91 * DAY], since_days="500"), ["0"])


    def test_failed_query_is_distinct_from_an_empty_range(self):
        failed = self.response([], returncode=1, since_days="1")
        self.assertIn("error", failed)
        self.assertEqual(failed["events"], [])
        self.assertEqual(self.events([], since_days="1"), [])
        self.assertEqual(self.events([], returncode=1), [])
