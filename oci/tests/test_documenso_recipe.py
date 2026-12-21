"""Documenso's default installer must collect usable mail settings."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from proxmenux_oci.catalog import Catalog
from proxmenux_oci.installer import DEFAULT_MODE
from proxmenux_oci.stack import DefaultsUI, StackError, build_stack


class DocumensoUI(DefaultsUI):
    def __init__(self, mail_host, authenticate=False):
        self.mail_host = mail_host
        self.authenticate = authenticate
        self.groups = []

    def ask(self, text, default=None, required=True, **kwargs):
        values = {
            "SMTP host": self.mail_host,
            "SMTP port": "587",
            "SMTP implicit TLS, true for port 465 (true or false)": "false",
            "SMTP sender email address": "sender@example.invalid",
            "SMTP user": "smtp-user",
        }
        if text in values:
            if not required:
                raise AssertionError(f"{text} must require a value")
            return values[text]
        return super().ask(text, default, required, **kwargs)

    def confirm(self, text, default=False):
        if text.startswith("Configure "):
            self.groups.append(text)
        return self.authenticate and text == "Configure Documenso SMTP authentication (optional)"

    def password(self, text, required=True, **kwargs):
        if text != "SMTP password" or not required:
            raise AssertionError(f"Unexpected password prompt: {text}")
        return "fixture-$password"


class DocumensoRecipeTests(unittest.TestCase):
    def plan(self, ui):
        with (
            patch("proxmenux_oci.host.default_storage", return_value="local-zfs"),
            patch("proxmenux_oci.host.default_bridge", return_value="vmbr0"),
            patch("proxmenux_oci.host.timezone", return_value="UTC"),
            patch("proxmenux_oci.network.ask_addresses", return_value=({"": "dhcp"}, None)),
        ):
            return build_stack(Catalog(ROOT).compose("documenso"), ui, DEFAULT_MODE)

    def test_default_requires_smtp_host(self):
        with self.assertRaisesRegex(StackError, "External credential is empty"):
            self.plan(DocumensoUI(""))

    def test_default_supports_authentication_and_skipping_certificate(self):
        for authenticate in (False, True):
            with self.subTest(authenticate=authenticate):
                ui = DocumensoUI("mail.example.invalid", authenticate)
                plan = self.plan(ui)
                app = next(service for service in plan["services"] if service["main"])
                env = {item["name"]: item for item in app["deployment"]["environment"]}
                self.assertEqual(env["NEXT_PRIVATE_SMTP_HOST"]["value"], "mail.example.invalid")
                self.assertEqual(env["NEXT_PRIVATE_SMTP_PORT"]["value"], "587")
                self.assertEqual(env["NEXT_PRIVATE_SMTP_FROM_ADDRESS"]["value"], "sender@example.invalid")
                self.assertNotIn("NEXT_PRIVATE_SIGNING_LOCAL_FILE_CONTENTS", env)
                self.assertEqual(ui.groups, [
                    "Configure Documenso SMTP authentication (optional)",
                    "Configure Documenso signing certificate (optional)",
                ])
                if authenticate:
                    self.assertEqual(env["NEXT_PRIVATE_SMTP_USERNAME"]["value"], "smtp-user")
                    self.assertEqual(env["NEXT_PRIVATE_SMTP_PASSWORD"]["value"], "fixture-$password")
                    self.assertTrue(env["NEXT_PRIVATE_SMTP_PASSWORD"]["sensitive"])
                else:
                    self.assertNotIn("NEXT_PRIVATE_SMTP_PASSWORD", env)
