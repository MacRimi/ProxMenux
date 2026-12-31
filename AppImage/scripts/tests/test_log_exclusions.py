"""Exclusions of the system log viewer (#781): journalctl leaves out the
entries whose message contains an excluded text, so a flood of one message
does not fill the entries loaded, and the counters leave them out too."""
from datetime import datetime
from pathlib import Path
import ast
import json
import re
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import log_exclusions  # noqa: E402

FLOOD = "pvestatd: error fetching datastores - 500 Can't connect to pbs:8007 (No route to host)"


class Texts(unittest.TestCase):
    def test_texts_are_literal_unique_and_bounded(self):
        values = ["  No route to host ", "no ROUTE to host", "", "a\nb", "x" * 300] + [f"t{i}" for i in range(30)]
        texts = log_exclusions.texts(values)
        self.assertEqual(texts[0], "No route to host")
        self.assertEqual(texts[1], "x" * log_exclusions.MAX_LENGTH)
        self.assertEqual(len(texts), log_exclusions.MAX_EXCLUSIONS)
        self.assertNotIn("a\nb", texts)

    def test_nothing_to_exclude_adds_no_arguments(self):
        self.assertEqual(log_exclusions.grep_arguments([]), [])
        self.assertEqual(log_exclusions.grep_arguments(["  "]), [])


class Pattern(unittest.TestCase):
    def matches(self, exclusions, message):
        arguments = log_exclusions.grep_arguments(exclusions)
        self.assertEqual(arguments[:2], ["--case-sensitive=false", "--grep"])
        # The pattern only uses what PCRE2 and Python share: a lookahead and (?s).
        return re.search(arguments[2], message, re.I) is not None

    def test_an_entry_is_kept_only_without_any_excluded_text(self):
        self.assertFalse(self.matches(["no route to host"], FLOOD))
        self.assertFalse(self.matches(["other", "CAN'T CONNECT"], FLOOD))
        self.assertTrue(self.matches(["no route to host"], "pvestatd: status update time (5.1 seconds)"))
        self.assertFalse(self.matches(["second line"], "first line\nsecond line"))

    def test_regex_characters_are_taken_literally(self):
        self.assertTrue(self.matches(["a.c (x)"], "abc x"))
        self.assertFalse(self.matches(["a.c (x)"], "see a.c (x) here"))
        self.assertTrue(self.matches(["[*]"], "plain"))


class JournalFields(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = SCRIPTS / "flask_server.py"
        routes = [node for node in ast.parse(server.read_text()).body
                  if isinstance(node, ast.FunctionDef) and node.name in ("api_logs", "api_notifications")]
        for route in routes:
            route.decorator_list = []
        cls.code = compile(ast.Module(body=routes, type_ignores=[]), str(server), "exec")

    def read(self, route, entries, service=None):
        args = SimpleNamespace(get=lambda key, default: service if key == "service" else default,
                               getlist=lambda key: [])
        scope = dict(request=SimpleNamespace(args=args), jsonify=lambda data: data, subprocess=subprocess,
                     datetime=datetime, json=json, os=SimpleNamespace(path=SimpleNamespace(exists=lambda _: False)))
        exec(self.code, scope)
        journal = "\n".join(map(json.dumps, entries))
        with patch.object(subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0, journal),
                                                          subprocess.CompletedProcess([], 0, "[]")]):
            return scope[route]()

    def test_journal_arrays_and_null_do_not_break_rows_or_the_next_notification(self):
        normal = {"SYSLOG_IDENTIFIER": "pveproxy", "_SYSTEMD_UNIT": "pveproxy.service", "_PID": "42",
                  "_HOSTNAME": "node", "MESSAGE": "email sent\nsecond line"}
        for field in (["one", "two"], [65, 255], None):
            with self.subTest(field=field):
                entry = dict.fromkeys(normal, field)
                records = [entry, normal]
                rows = self.read("api_logs", records)["logs"]
                self.assertEqual(set(rows[0]), {"service", "unit", "pid", "hostname", "message", "level",
                                                "timestamp", "source"})
                self.assertEqual([(r["service"], r["unit"], r["pid"], r["hostname"], r["message"]) for r in rows],
                                 [("system", "", "", "", ""),
                                  ("pveproxy", "pveproxy.service", "42", "node", normal["MESSAGE"])])
                notes = self.read("api_notifications", records)["notifications"]
                self.assertEqual(set(notes[0]), {"service", "message", "timestamp", "source", "type"})
                self.assertEqual([(n["service"], n["message"], n["type"]) for n in notes],
                                 [("proxmox", "", "info"), ("pveproxy", normal["MESSAGE"], "email")])
        self.assertEqual(self.read("api_logs", [normal])["logs"], rows[1:])

    def test_ambiguous_identifier_uses_the_unit_for_display_and_filtering(self):
        entry = {"SYSLOG_IDENTIFIER": ["x", "y"], "_SYSTEMD_UNIT": "unit.service", "MESSAGE": "alert"}
        for route, key in [("api_logs", "logs"), ("api_notifications", "notifications")]:
            self.assertEqual(self.read(route, [entry])[key][0]["service"], "unit.service")
        self.assertEqual(self.read("api_notifications", [entry])["notifications"][0]["type"], "alert")
        self.assertEqual(len(self.read("api_logs", [entry], "unit.service")["logs"]), 1)
        self.assertEqual(self.read("api_logs", [entry], "x")["logs"], [])


class Reading(unittest.TestCase):
    def journal(self, count):
        """A journalctl that writes `count` JSON entries in its own order."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        script = Path(folder.name) / "journalctl.py"
        script.write_text("import json\n"
                          f"for index in range({count}):\n"
                          "    print(json.dumps({'MESSAGE': f'm{index}'}))\n"
                          "    print()\n")
        return [sys.executable, str(script)]

    def messages(self, lines):
        return [json.loads(line)["MESSAGE"] for line in lines]

    def test_the_last_entries_of_the_range_are_kept(self):
        self.assertEqual(self.messages(log_exclusions.newest_lines(self.journal(50_000), 3)),
                         ["m49997", "m49998", "m49999"])
        self.assertEqual(self.messages(log_exclusions.newest_lines(self.journal(2), 10)), ["m0", "m1"])

    def test_diagnostics_do_not_consume_rows_or_count_as_entries(self):
        for status in (0, 1):
            script = 'import sys; print("diagnostic", file=sys.stderr); '
            script += 'print("{}"); print("warning", file=sys.stderr)' if not status else 'sys.exit(1)'
            command = [sys.executable, "-u", "-c", script, "--grep", "test"]
            if not status:
                self.assertEqual(log_exclusions.newest_lines(command, 1), ["{}\n"])
                self.assertEqual(log_exclusions.count_entries(command)["total"], 1)
            else:
                with self.assertRaises(subprocess.CalledProcessError):
                    log_exclusions.newest_lines(command, 1)

    def test_partial_filtered_results_are_not_exportable(self):
        for end in ("raise SystemExit(1)", "import time; time.sleep(20)"):
            command = [sys.executable, "-c", f"print('{{}}', flush=True); {end}", "--grep", "private"]
            with self.subTest(end=end):
                with self.assertRaises(subprocess.CalledProcessError) as failed:
                    log_exclusions.newest_lines(command, 10, timeout=0.25)
                self.assertNotIn("private", str(failed.exception))
        self.assertEqual(self.messages(log_exclusions.newest_lines(self.journal(3), 2)), ["m1", "m2"])


class EntryCounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = SCRIPTS / "flask_server.py"
        routes = [node for node in ast.parse(server.read_text()).body
                  if isinstance(node, ast.FunctionDef) and node.name in ("api_logs_counts", "api_logs")]
        for route in routes:
            route.decorator_list = []
        cls.code = compile(ast.Module(body=routes, type_ignores=[]), str(server), "exec")

    def query(self, route, output, status=0, days="1", exclude=()):
        args = SimpleNamespace(get=lambda key, default: days if key == "since_days" else default,
                               getlist=lambda key: exclude)
        scope = dict(request=SimpleNamespace(args=args), jsonify=lambda data: data, subprocess=subprocess,
                     datetime=datetime, json=json)
        exec(self.code, scope)
        popen = subprocess.Popen
        self.commands = []

        def journal(command, *args, **kwargs):
            self.commands.append(command)
            # The default journalctl format can wrap a single entry onto several lines.
            text = output
            if text and "--output=json" not in command and "json" not in command:
                text = "node: failed\n      details\n"
            return popen([sys.executable, "-c", f"print({text!r}); raise SystemExit({status})"], *args, **kwargs)

        with patch.object(subprocess, "Popen", journal):
            return scope[route]()

    def counts(self, *args, **kwargs):
        return self.query("api_logs_counts", *args, **kwargs)

    def test_rows_and_counts_use_the_same_interval_and_exclusions(self):
        for days, interval in [("0", 1), ("invalid", 1), ("120", 90)]:
            for route in ("api_logs", "api_logs_counts"):
                with self.subTest(route=route, days=days):
                    result = self.query(route, '{"PRIORITY":"3"}', days=days, exclude=["skip"])
                    self.assertIn(f"{interval} days ago", self.commands[0])
                    self.assertEqual(self.commands[0][-3:], log_exclusions.grep_arguments(["skip"]))
                    self.assertEqual(result["total"], 1)
        self.query("api_logs", "", days=None)
        self.assertNotIn("--since", self.commands[0])
        self.assertEqual(self.commands[0][1:3], ["-n", "200"])

    def test_filtered_viewer_discards_rows_on_failure_and_can_retry(self):
        row = '{"MESSAGE":"sample"}'
        failed = self.query("api_logs", row, status=1, exclude=["private"])
        self.assertIn("error", failed)
        self.assertNotIn("private", str(failed))
        self.assertEqual(failed["logs"], [])
        self.assertEqual(self.query("api_logs", row, exclude=["private"])["total"], 1)

    def test_one_entry_per_message_and_one_pass_for_all_priorities(self):
        rows = [json.dumps({"PRIORITY": str(p)}) for p in range(8)] + ["{}"]
        self.assertEqual(self.counts("\n".join(rows), days="120", exclude=["test [1]"]),
                         dict(since_days=90, total=9, errors=4, warnings=1, info=4))
        command, = self.commands
        self.assertEqual(command[0], "journalctl")
        self.assertIn("--output-fields=PRIORITY", command)
        self.assertIn("90 days ago", command)
        self.assertNotIn("-n", command)
        self.assertEqual(command[-3:], log_exclusions.grep_arguments(["test [1]"]))

    def test_empty_range_is_not_a_partial_or_failed_query(self):
        empty = dict(since_days=1, total=0, errors=0, warnings=0, info=0)
        self.assertEqual(self.counts("", days="invalid"), empty)
        self.assertEqual(self.counts("", status=1, exclude=["excluded"]), empty)
        for text, status in [("", 1), ('{"PRIORITY":"3"}', 1), ("private text", 0), ("null", 0), ("", -9)]:
            with self.subTest(text=text, status=status):
                result = self.counts(text, status)
                self.assertIn("error", result)
                self.assertNotIn("private text", str(result))
                self.assertFalse(result["total"])

    def test_timeout_discards_a_partial_read_and_the_next_query_works(self):
        command = [sys.executable, "-c", "import time; print('{}', flush=True); time.sleep(20)"]
        with self.assertRaises(subprocess.CalledProcessError):
            log_exclusions.count_entries(command, timeout=0.2)
        self.assertEqual(self.counts('{"PRIORITY":"4"}')["warnings"], 1)


class Server(unittest.TestCase):
    def test_both_endpoints_pass_the_exclusions_to_journalctl(self):
        source = (SCRIPTS / "flask_server.py").read_text()
        counts = source[source.index("def api_logs_counts():"):source.index("def api_logs():")]
        logs = source[source.index("def api_logs():"):source.index("def api_logs_download():")]
        for body in (counts, logs):
            self.assertIn("log_exclusions.grep_arguments(request.args.getlist('exclude'))", body)
        self.assertIn("log_exclusions.newest_lines(cmd + excluded, count, query_timeout)", logs)
        # --since with -n and --grep returns nothing: -n leaves the command.
        self.assertIn("del cmd[cmd.index('-n'):cmd.index('-n') + 2]", logs)
        self.assertIn('cp "$SCRIPT_DIR/log_exclusions.py"', (SCRIPTS / "build_appimage.sh").read_text())


if __name__ == "__main__":
    unittest.main()
