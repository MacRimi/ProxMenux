"""The console log of an OCI container never hands a Tailscale login link to
the page (whoever opens one joins the node to their tailnet), nor the tailnet
account the node is logged in with."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oci_console_logs  # noqa: E402

LINK = "https://login.tailscale.com/a/" + "1a2b3c4d5e6f"
HIDDEN = oci_console_logs.TAILSCALE_LOGIN_HIDDEN


class LoginLinks(unittest.TestCase):
    def test_a_login_link_is_hidden(self):
        lines = oci_console_logs.clean(f"To authenticate, visit:\n\n\t{LINK}\n")
        self.assertEqual(lines, ["To authenticate, visit:", "", f"\t{HIDDEN}", ""])

    def test_a_link_inside_a_line_or_with_colours_is_hidden(self):
        text = f"boot: 2026/12/25 AuthURL is {LINK}, waiting\r\n\x1b[1m{LINK.upper()}\x1b[0m\n"
        lines = oci_console_logs.clean(text)
        self.assertEqual(lines[:2], [f"boot: 2026/12/25 AuthURL is {HIDDEN} waiting", HIDDEN])
        for line in lines:
            self.assertNotIn("1a2b3c4d5e6f", line.lower())

    def test_other_links_are_left_as_they_are(self):
        text = "see https://tailscale.com/kb/1019/subnets and https://login.tailscale.com/admin/machines\n"
        self.assertEqual(oci_console_logs.clean(text)[0], text.strip())


ACCOUNT = "jane.doe@example.com"
OTHER = "old.user@example.org"
ACCOUNT_HIDDEN = oci_console_logs.TAILSCALE_ACCOUNT_HIDDEN


class AccountName(unittest.TestCase):
    """Lines in tailscaled's own wording (ipn/ipnlocal and types/persist)."""

    def test_active_login_is_hidden(self):
        lines = oci_console_logs.clean(
            f"2026/12/25 10:00:00 active login: {ACCOUNT}\n"
            f"boot: 2026/12/25 10:00:01 active login: \x1b[1m{ACCOUNT}\x1b[0m\r\n")
        self.assertEqual(lines[:2], [f"2026/12/25 10:00:00 active login: {ACCOUNT_HIDDEN}",
                                     f"boot: 2026/12/25 10:00:01 active login: {ACCOUNT_HIDDEN}"])

    def test_a_changed_login_hides_both_accounts(self):
        line = oci_console_logs.clean(f'active login: "{ACCOUNT}" (changed from "{OTHER}")')[0]
        self.assertEqual(line, f"active login: {ACCOUNT_HIDDEN} (changed from {ACCOUNT_HIDDEN})")

    def test_profile_switches_hide_the_account_and_keep_the_profile_id(self):
        text = (f'pm.Start: switching to profile "{ACCOUNT}" (a1b2)\n'
                f'userswitch: switching to background profile "{ACCOUNT}" (a1b2)\n'
                f'userswitch: staying on profile "{ACCOUNT}" (a1b2)\n'
                f'userswitch: an error occurred; staying on profile "{ACCOUNT}" (a1b2): boom\n')
        lines = oci_console_logs.clean(text)
        self.assertEqual(lines[:4], [
            f"pm.Start: switching to profile {ACCOUNT_HIDDEN} (a1b2)",
            f"userswitch: switching to background profile {ACCOUNT_HIDDEN} (a1b2)",
            f"userswitch: staying on profile {ACCOUNT_HIDDEN} (a1b2)",
            f"userswitch: an error occurred; staying on profile {ACCOUNT_HIDDEN} (a1b2): boom",
        ])

    def test_the_persist_user_in_a_prefs_dump_is_hidden(self):
        line = ("updated prefs: Prefs{ra=false mesh=true dns=true want=true routes=[] "
                f'Persist{{o=, n=[AbCdE] u="{ACCOUNT}" ak=-}}}}, reason: EditPrefs')
        self.assertEqual(oci_console_logs.clean(line)[0], line.replace(f'"{ACCOUNT}"', ACCOUNT_HIDDEN))

    def test_lines_without_an_account_are_left_as_they_are(self):
        text = ("Received error: login: context canceled\n"
                'failed switching profile to "a1b2": not found\n'
                "Persist=nil\n"
                "user@host:~$ tailscale status\n")
        self.assertEqual(oci_console_logs.clean(text)[:4], text.splitlines())


class Reads(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "120.console.log"
        patcher = patch.object(oci_console_logs, "configured_log", return_value=str(self.path))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_tail_and_the_follow_hide_the_link(self):
        self.path.write_text(f"starting\nTo authenticate, visit: {LINK}\n")
        first = oci_console_logs.read(120, lines=50)
        self.assertEqual(first["lines"], ["starting", f"To authenticate, visit: {HIDDEN}"])
        with self.path.open("a") as handle:
            handle.write(f"again {LINK}\n")
        follow = oci_console_logs.read(120, offset=first["offset"], inode=first["inode"])
        self.assertEqual(follow["lines"], [f"again {HIDDEN}"])
        self.assertNotIn("1a2b3c4d5e6f", repr((first, follow)))

    def test_the_tail_and_the_follow_hide_the_account_and_leave_the_file_alone(self):
        original = f"starting\nactive login: {ACCOUNT}\n"
        self.path.write_text(original)
        first = oci_console_logs.read(120, lines=50)
        self.assertEqual(first["lines"], ["starting", f"active login: {ACCOUNT_HIDDEN}"])
        with self.path.open("a") as handle:
            handle.write(f'active login: "{OTHER}" (changed from "{ACCOUNT}")\n')
        follow = oci_console_logs.read(120, offset=first["offset"], inode=first["inode"])
        self.assertEqual(follow["lines"], [f"active login: {ACCOUNT_HIDDEN} (changed from {ACCOUNT_HIDDEN})"])
        self.assertNotIn("example.", repr((first, follow)))
        self.assertTrue(self.path.read_text().startswith(original))
        self.assertIn(OTHER, self.path.read_text())


if __name__ == "__main__":
    unittest.main()
