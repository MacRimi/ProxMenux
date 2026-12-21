"""Optional image variables are asked with what identifies them, and stay unset by default."""

import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "remote"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from proxmenux_oci.catalog import Catalog
from proxmenux_oci.converter import ConversionError
from proxmenux_oci.installer import ADVANCED_MODE, DEFAULT_MODE, InstallError, build_deployment
from oci_runtime import effective_entrypoint
from test_advanced_flow_order import RecordingUI, addresses, storages


@patch("proxmenux_oci.i18n.language", return_value="en")
@patch("proxmenux_oci.installer.host.storages", side_effect=storages)
@patch("proxmenux_oci.installer.host.bridges", return_value=[{"iface": "vmbr0", "cidr": "192.0.2.10/24"}])
@patch("proxmenux_oci.installer.host.timezone", return_value="Europe/Madrid")
@patch("proxmenux_oci.installer.access.ask_ipv4", return_value=("dhcp", None))
@patch("proxmenux_oci.installer.access.ask_addresses", side_effect=addresses)
class OptionalVariableTests(unittest.TestCase):
    def build(self, app, ui):
        return build_deployment(Catalog(ROOT).compose(app), ui, ADVANCED_MODE)

    def optional_questions(self, ui):
        return [text for text in ui.asked if "Configure the optional variable" in text]

    def test_first_question_explains_them_and_links_the_documentation(self, *_):
        ui = RecordingUI()
        plan = self.build("amule", ui)
        questions = self.optional_questions(ui)
        self.assertIn("answer No: the image keeps its own value", questions[0])
        self.assertIn("https://github.com/ngosang/docker-amule", questions[0])
        self.assertTrue(all("answer No" not in text for text in questions[1:]))
        restart = next(text for text in questions if "MOD_AUTO_RESTART_ENABLED" in text)
        self.assertIn("Restart aMule automatically on a schedule (true or false)", restart)
        self.assertIn("Example value: true", restart)
        self.assertFalse([e for e in plan["environment"] if e["name"].startswith("MOD_")])

    def test_the_example_is_a_hint_not_a_default(self, *_):
        ui = RecordingUI()
        asked_defaults = {}
        ui.confirm = lambda text, default=False: ui.asked.append(text) or "MOD_AUTO_RESTART_CRON" in text
        ui.ask = lambda text, default=None, required=True: asked_defaults.setdefault(text, default) or ""
        self.build("amule", ui)
        prompt = next(text for text in asked_defaults if text.startswith("Schedule of the automatic restart"))
        self.assertIn(asked_defaults[prompt], (None, ""))

    def test_internxt_prompts_for_2fa_in_both_modes(self, *_):
        template = Catalog(ROOT).compose("internxt-webdav")
        confirm = "Does your Internxt account use two-factor authentication (2FA)?"
        secret = "Internxt TOTP secret (Base32)"
        for mode in (DEFAULT_MODE, ADVANCED_MODE):
            for enabled in (False, True):
                with self.subTest(mode=mode, enabled=enabled):
                    ui = RecordingUI({"Internxt account email": "user@example.test",
                                      confirm: enabled, secret: "JBSWY3DPEHPK3PXP"})
                    plan = build_deployment(template, ui, mode)
                    self.assertIn(confirm, ui.asked)
                    otp = [entry for entry in plan["environment"] if entry["name"] == "INXT_OTPTOKEN"]
                    if enabled:
                        self.assertGreater(ui.asked.index(secret), ui.asked.index(confirm))
                        self.assertEqual(otp, [{"name": "INXT_OTPTOKEN", "sensitive": True,
                                                "value": "JBSWY3DPEHPK3PXP"}])
                    else:
                        self.assertNotIn(secret, ui.asked)
                        self.assertEqual(otp, [])

    def test_enabling_internxt_2fa_requires_the_secret(self, *_):
        template = Catalog(ROOT).compose("internxt-webdav")
        ui = RecordingUI({"Internxt account email": "user@example.test",
                          "Does your Internxt account use two-factor authentication (2FA)?": True,
                          "Internxt TOTP secret (Base32)": ""})
        with self.assertRaisesRegex(InstallError, "INXT_OTPTOKEN: a value is required"):
            build_deployment(template, ui, DEFAULT_MODE)

    def test_internxt_email_is_visible_while_typing_and_redacted_in_the_plan(self, *_):
        template = Catalog(ROOT).compose("internxt-webdav")
        for mode in (DEFAULT_MODE, ADVANCED_MODE):
            with self.subTest(mode=mode):
                ui = RecordingUI({"Internxt account email": "user@example.test"})
                with patch.object(ui, "ask", wraps=ui.ask) as ask, patch.object(ui, "password", wraps=ui.password) as password:
                    plan = build_deployment(template, ui, mode)
                ask.assert_any_call("Internxt account email", required=True)
                password.assert_any_call("Internxt account password", required=True)
                self.assertEqual(next(entry for entry in plan["environment"] if entry["name"] == "INXT_USER"),
                                 {"name": "INXT_USER", "value": "user@example.test", "sensitive": True})

    def test_internxt_certificate_mount_is_included_in_backups(self, *_):
        template = Catalog(ROOT).compose("internxt-webdav")
        for mode in (DEFAULT_MODE, ADVANCED_MODE):
            with self.subTest(mode=mode):
                plan = build_deployment(template, RecordingUI({"Internxt account email": "user@example.test"}), mode)
                mount, = plan["mounts"]
                self.assertEqual(mount["container_path"], "/root/.internxt-cli/certs")
                self.assertEqual(mount["type"], "managed-volume")
                self.assertTrue(mount["backup"])


class InternxtSecretContractTests(unittest.TestCase):
    def test_only_sensitive_fields_can_override_masking_and_opt_in_secrets_stay_masked(self):
        catalog = Catalog(ROOT)
        template = catalog.compose("internxt-webdav")
        for name, changes in (("INXT_USER", {"sensitive": False}), ("INXT_OTPTOKEN", {"mask_input": False})):
            with self.subTest(name=name):
                bad = copy.deepcopy(template)
                item = next(item for item in bad["container_contract"]["environment"] if item["name"] == name)
                item.update(changes)
                with self.assertRaises(ConversionError):
                    catalog.validate(bad)

    def test_runtime_normalizes_totp_without_changing_the_account_password(self):
        template = Catalog(ROOT).compose("internxt-webdav")
        entrypoint = template["proxmox"]["installer_profile"]["runtime"]["compose_entrypoint"]
        self.assertIn("INXT_OTPTOKEN", effective_entrypoint(Path("unused.tar"), None, entrypoint))
        shell, flag, wrapper = entrypoint
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory) / "entrypoint.sh"
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "${INXT_OTPTOKEN:-}" "$INXT_PASSWORD"\n')
            stub.chmod(0o700)
            for token, expected in ((" jbsw y3dp\t ehpk3pxp ", "JBSWY3DPEHPK3PXP"), ("", "")):
                with self.subTest(token_set=bool(token)):
                    result = subprocess.run([shell, flag, wrapper.replace("/app/docker/entrypoint.sh", str(stub))],
                                            env={**os.environ, "INXT_OTPTOKEN": token, "INXT_PASSWORD": "original-value"},
                                            capture_output=True, check=True, text=True, timeout=5)
                    self.assertEqual(result.stdout.splitlines(), [expected, "original-value"])

if __name__ == "__main__":
    unittest.main()
