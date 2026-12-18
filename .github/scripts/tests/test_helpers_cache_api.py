"""The Community Scripts cache: token, guard against empty answers and the
script details the Monitor reads instead of the API."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]

SCRIPT = {
    "slug": "app", "name": "App", "description": "An app", "type": "t1", "categories": ["c1"],
    "expand": {"type": {"type": "lxc"}, "categories": [{"name": "Media"}]},
    "install_methods": [
        {"resources": {"os": "debian", "version": "12", "cpu": 2, "ram": 2048, "hdd": 8}, "config_path": "/opt/app/.env"},
        {"resources": {"os": "alpine", "version": "3.20", "cpu": 1, "ram": 512, "hdd": 2}},
    ],
    "repository": "https://github.com/example/app", "repository_data": {"version": "1.2.3"},
    "last_update_commit": "2026-12-01", "script_updated": "2026-12-02",
}


def load():
    spec = importlib.util.spec_from_file_location("generate_helpers_cache", ROOT / ".github/scripts/generate_helpers_cache.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"requests": sys.modules.get("requests") or types.ModuleType("requests")}):
        spec.loader.exec_module(module)
    return module


class Response:
    def __init__(self, data, status_code=200):
        self.data = data
        self.status_code = status_code

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class HelpersCacheApiTests(unittest.TestCase):
    def setUp(self):
        self.gen = load()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.output = Path(self.dir.name) / "helpers_cache.json"
        self.calls = []
        for patch in (mock.patch.object(self.gen, "OUTPUT_FILE", self.output),
                      mock.patch.object(self.gen, "_icon_tools", return_value=None),
                      mock.patch.object(self.gen, "apply_dark_logos", return_value=0)):
            patch.start()
            self.addCleanup(patch.stop)

    def serve(self, scripts, categories=({"id": "c1", "name": "Media"},)):
        def get(url, params=None, headers=None, timeout=None):
            self.calls.append(headers or {})
            items = list(scripts) if "script_scripts" in url else list(categories)
            return Response({"items": items, "totalPages": 1})
        self.gen.requests.get = get

    def run_main(self):
        with mock.patch("builtins.print"):
            return self.gen.main()

    def test_the_token_goes_in_the_authorization_header(self):
        self.serve([SCRIPT])
        with mock.patch.object(self.gen, "API_TOKEN", "secret-token"), \
                mock.patch.dict(self.gen._AUTH, {"bearer": False}):
            self.assertEqual(self.run_main(), 0)
        self.assertTrue(self.calls)
        self.assertTrue(all(headers.get("Authorization") == "secret-token" for headers in self.calls))

    def test_a_token_refused_as_it_is_is_sent_as_bearer(self):
        served = []

        def get(url, params=None, headers=None, timeout=None):
            auth = (headers or {}).get("Authorization", "")
            served.append(auth)
            if not auth.startswith("Bearer "):
                return Response({}, 401)
            items = [SCRIPT] if "script_scripts" in url else [{"id": "c1", "name": "Media"}]
            return Response({"items": items, "totalPages": 1})
        self.gen.requests.get = get
        with mock.patch.object(self.gen, "API_TOKEN", "secret-token"), \
                mock.patch.dict(self.gen._AUTH, {"bearer": False}):
            self.assertEqual(self.run_main(), 0)
        # One refused try, then every request goes as Bearer.
        self.assertEqual(served[0], "secret-token")
        self.assertTrue(all(auth == "Bearer secret-token" for auth in served[1:]))

    def test_each_entry_carries_the_details_of_its_install_method(self):
        self.serve([SCRIPT])
        self.assertEqual(self.run_main(), 0)
        cache = {entry["os"]: entry for entry in json.loads(self.output.read_text())}
        self.assertEqual(cache["debian"]["resources"], {"cpu": 2, "ram": 2048, "hdd": 8, "os": "debian", "version": "12"})
        self.assertEqual(cache["debian"]["method_config_path"], "/opt/app/.env")
        self.assertEqual(cache["alpine"]["resources"]["ram"], 512)
        for entry in cache.values():
            self.assertEqual((entry["repository"], entry["version"], entry["last_update_commit"], entry["script_updated"]),
                             ("https://github.com/example/app", "1.2.3", "2026-12-01", "2026-12-02"))

    def test_an_empty_answer_leaves_the_cache_as_it_is(self):
        # With public access closed, a missing or expired token gets an empty list and status 200.
        self.output.write_text(json.dumps([{"slug": "kept"}]))
        self.serve([])
        self.assertEqual(self.run_main(), 1)
        self.assertEqual(json.loads(self.output.read_text()), [{"slug": "kept"}])
        self.serve([SCRIPT], categories=())
        self.assertEqual(self.run_main(), 1)
        self.assertEqual(json.loads(self.output.read_text()), [{"slug": "kept"}])

    def test_far_fewer_scripts_than_the_cache_leave_it_as_it_is(self):
        previous = [{"slug": f"app{i}"} for i in range(10)]
        self.output.write_text(json.dumps(previous))
        self.serve([SCRIPT])
        self.assertEqual(self.run_main(), 1)
        self.assertEqual(json.loads(self.output.read_text()), previous)


if __name__ == "__main__":
    unittest.main()
