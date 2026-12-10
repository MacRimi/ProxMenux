"""Exclusions of the system log viewer (#781): journalctl leaves out the
entries whose message contains an excluded text, so a flood of one message
does not fill the entries loaded, and the counters leave them out too."""
from pathlib import Path
import json
import re
import sys
import tempfile
import unittest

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
