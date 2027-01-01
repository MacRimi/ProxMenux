"""NUT fixtures use neither host credentials nor a real UPS."""

import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import upsmon_client as client


def hardware_probe():
    source = SCRIPTS / "flask_server.py"
    fn = next(node for node in ast.parse(source.read_text()).body
              if isinstance(node, ast.FunctionDef) and node.name == "get_ups_info")
    namespace = {"subprocess": subprocess}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), "exec"), namespace)
    return namespace[fn.name]


class TestUpsmonClient(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "upsmon.conf"
        config = patch.object(client, "_CONFIG", self.file)
        config.start()
        self.addCleanup(config.stop)
        process = patch.object(subprocess, "run")
        self.run = process.start()
        self.addCleanup(process.stop)
        self.run.return_value.stdout = "LoadState=loaded\nActiveState=active\n"

    def test_absent_and_unconfigured_do_not_probe_services(self):
        self.assertIsNone(client.read_client())
        self.file.write_text("# MONITOR test 1 user secret primary\nMINSUPPLIES 1\n")
        self.assertIsNone(client.read_client())
        self.run.assert_not_called()

    def test_read_only_and_no_password_or_command_in_report(self):
        self.file.write_text('MONITOR ups@[::1]:3493 1 secretuser "secret # password" primary # A\n'
                             'MONITOR ups@nas 0 secretuser secret secondary\n'
                             'MINSUPPLIES 0\nHOSTSYNC 60\nFINALDELAY 0\nSHUTDOWNCMD "secret cmd"\n')
        before = self.file.read_bytes()
        result = client.read_client()
        self.assertEqual(result["service"], "active")
        self.assertFalse(result["partial"])
        self.assertEqual(result["settings"], {"MINSUPPLIES": 0, "HOSTSYNC": 60, "FINALDELAY": 0})
        self.assertEqual(result["sources"]["ups@nas"], {"power": 0, "role": "secondary", "reading": False})
        self.assertNotIn("secret", json.dumps(result) + str(self.run.call_args))
        self.assertEqual(client.read_client(), result)
        self.assertEqual(self.file.read_bytes(), before)

    def test_malformed_configuration_never_echoes_a_line_or_hides_other_sources(self):
        self.file.write_text('MONITOR test 1 user secret master\nMONITOR two 1 user secret slave\n'
                             'MONITOR test 2 user secret primary\nMONITOR broken 1 user "secret\n'
                             'MONITOR -l 1 secret secret secondary\nHOSTSYNC 9\nHOSTSYNC 4\nFINALDELAY bad\n')
        result = client.read_client()
        self.assertTrue(result["partial"])
        self.assertEqual(result["settings"], {})
        self.assertEqual([x["role"] for x in result["sources"].values()], ["primary", "secondary"])
        self.assertNotIn("secret", json.dumps(result))

    def test_an_apostrophe_is_part_of_the_password(self):
        self.file.write_text("MONITOR ups@nas 1 user it's secondary\nMONITOR two@nas 1 user \"a # b\" primary\n")
        result = client.read_client()
        self.assertFalse(result["partial"])
        self.assertEqual(list(result["sources"]), ["ups@nas", "two@nas"])

    def test_one_local_ups_configured_by_address_is_listed_once(self):
        probe = hardware_probe()
        for spec in ("ups", "ups@localhost:3493", "ups@192.0.2.10"):
            self.run.side_effect = None
            self.run.return_value.stdout = "LoadState=loaded\nActiveState=active\n"
            self.file.write_text(f"MONITOR {spec} 1 user secret primary\n")
            result = client.read_client()
            self.run.side_effect = [subprocess.CompletedProcess([], 0, stdout="ups\n"),
                                    subprocess.CompletedProcess([], 0, stdout="ups.status: OL\n")]
            self.assertEqual(len(probe(result)), 1, spec)

    def test_unavailable_file(self):
        for data in (b"\xff", b"X" * (client._LIMIT + 1), b"x\0", b"\\\n"):
            self.file.write_bytes(data)
            self.assertEqual(client.read_client(), {"error": True})
        self.run.assert_not_called()

    def test_service_is_not_inferred_from_ups_readings(self):
        self.file.write_text("MONITOR ups 1 user secret primary\n")
        for load, active, expected in (("not-found", "inactive", "missing"), ("loaded", "inactive", "inactive"),
                                       ("loaded", "failed", "failed"), ("loaded", "activating", "unknown")):
            self.run.return_value.stdout = f"LoadState={load}\nActiveState={active}\n"
            self.assertEqual(client.read_client()["service"], expected)
        self.run.side_effect = subprocess.TimeoutExpired("systemctl", 2)
        self.assertEqual(client.read_client()["service"], "unknown")

    def test_both_endpoints_include_client_even_when_ups_is_offline(self):
        self.file.write_text("MONITOR ups 1 user secret primary\n")
        source = SCRIPTS / "flask_server.py"
        names = {"get_ups_info", "get_hardware_live_info", "api_hardware", "api_hardware_live"}
        functions = [node for node in ast.parse(source.read_text()).body
                     if isinstance(node, ast.FunctionDef) and node.name in names]
        for fn in functions:
            fn.decorator_list.clear()
        namespace = {"subprocess": subprocess, "upsmon_client": client,
                     "hardware_sysfs": unittest.mock.Mock(),
                     "hardware_monitor": unittest.mock.Mock(), "jsonify": lambda value: value}
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), namespace)
        self.run.side_effect = [subprocess.CompletedProcess([], 0, stdout="LoadState=loaded\nActiveState=active\n"),
                                subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 1)]
        live = namespace["api_hardware_live"]()
        self.assertEqual(live["upsmon"]["service"], "active")
        self.assertFalse(live["upsmon"]["sources"]["ups"]["reading"])
        namespace["get_hardware_info"] = lambda: live
        self.assertEqual(namespace["api_hardware"]()["upsmon"], live["upsmon"])
        self.file.unlink()
        self.run.side_effect = [subprocess.CompletedProcess([], 1)]
        self.assertIsNone(namespace["api_hardware_live"]()["upsmon"])

    def test_matching_name_on_two_servers_status_loss_and_recovery(self):
        self.file.write_text("MONITOR test@localhost 1 a secret primary\nMONITOR test@nas 1 b secret secondary\n")
        result = client.read_client()
        probe = hardware_probe()
        ok = subprocess.CompletedProcess([], 0, stdout="ups.status: OL\n")
        listing = subprocess.CompletedProcess([], 0, stdout="test\n")
        for remote, state in ((ok, True), (OSError(), False), (subprocess.CompletedProcess([], 1), False),
                              (subprocess.CompletedProcess([], 0, stdout=""), False), (ok, True)):
            self.run.side_effect = [listing, ok, remote]
            rows = probe(result)
            self.assertEqual(rows[0]["status"], "OL")
            self.assertTrue(result["sources"]["test@localhost"]["reading"])
            self.assertEqual(result["sources"]["test@nas"]["reading"], state)
            self.assertEqual(self.run.call_args.args[0], ["upsc", "test@nas"])


if __name__ == "__main__":
    unittest.main()
