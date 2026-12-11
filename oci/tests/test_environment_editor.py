"""Variables can be edited all at once as NAME=value text, where lines can be
pasted (#792): secrets stay hidden and kept, deleted lines remove their
variable, and the optional variables of the recipe are offered commented out."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from proxmenux_oci import recreation, stack_recreation
from proxmenux_oci.catalog import Catalog
from proxmenux_oci.ui import UserCancelled

ENVIRONMENT = [
    {"name": "TZ", "value": "Europe/Madrid", "sensitive": False},
    {"name": "DB_PASSWORD", "value": "s3cr$t", "sensitive": True},
    {"name": "GREETING", "value": " hello ", "sensitive": False},
]
CONTRACT = [
    {"name": "TZ", "required": True, "sensitive": False, "example": "Etc/UTC"},
    {"name": "DB_PASSWORD", "required": True, "sensitive": True, "example": None},
    {"name": "OIDC_ISSUER", "required": False, "sensitive": False, "example": "https://id.example.com"},
    {"name": "PUBLIC_URL", "required": False, "sensitive": False, "example": "x", "container_address": "http"},
]


class EditorUI:
    """Answers the questions of the editor with the texts given, in order."""

    def __init__(self, *texts, how="editor"):
        self.texts, self.how, self.shown, self.messages = list(texts), how, [], []

    def choose(self, text, options, default=None, **_):
        return self.how

    def edit_text(self, text, title=None):
        self.shown.append(text)
        if not self.texts:
            raise UserCancelled(title)
        edit = self.texts.pop(0)
        return edit(text) if callable(edit) else edit

    def message(self, text, title=None):
        self.messages.append(text)


class Text(unittest.TestCase):
    def test_secrets_are_hidden_and_optional_variables_offered(self):
        text = recreation.environment_text(ENVIRONMENT, CONTRACT)
        self.assertIn("TZ=Europe/Madrid\n", text)
        self.assertIn("DB_PASSWORD=<unchanged>\n", text)
        self.assertNotIn("s3cr", text)
        self.assertIn('GREETING=" hello "\n', text)
        self.assertIn("# OIDC_ISSUER=https://id.example.com\n", text)
        self.assertNotIn("PUBLIC_URL", text)

    def test_the_text_as_shown_gives_back_the_same_variables(self):
        values = recreation.parse_environment_text(recreation.environment_text(ENVIRONMENT, CONTRACT))
        self.assertEqual(recreation.apply_environment_text(ENVIRONMENT, values), ENVIRONMENT)


class Parse(unittest.TestCase):
    def test_env_file_lines_are_taken_literally(self):
        values = recreation.parse_environment_text(
            "# comment\n\nexport A=1\nB = two words \nC=\"quoted # not a comment\"\nD='single'\n"
            "E=$HOME/${USER}\nF=a#b\nG=\n")
        self.assertEqual(values, {"A": "1", "B": "two words", "C": "quoted # not a comment", "D": "single",
                                  "E": "$HOME/${USER}", "F": "a#b", "G": ""})

    def test_a_wrong_line_is_named(self):
        for text, fragment in (("A=1\nnot a variable\n", "Line 2"), ("A=1\nA=2\n", "A is set twice"),
                               ("1A=x\n", "Line 1"), ("A=\"a\\tb\"\n", "unsupported character")):
            with self.assertRaises(ValueError) as raised:
                recreation.parse_environment_text(text)
            self.assertIn(fragment, str(raised.exception))


class Apply(unittest.TestCase):
    def test_changes_additions_and_removals(self):
        result = recreation.apply_environment_text(
            ENVIRONMENT, {"TZ": "UTC", "DB_PASSWORD": "<unchanged>", "OIDC_CLIENT_SECRET": "abc", "OIDC_ISSUER": "x"},
            required={"TZ", "DB_PASSWORD"})
        self.assertEqual(result, [
            {"name": "TZ", "value": "UTC", "sensitive": False},
            {"name": "DB_PASSWORD", "value": "s3cr$t", "sensitive": True},
            {"name": "OIDC_CLIENT_SECRET", "value": "abc", "sensitive": True},
            {"name": "OIDC_ISSUER", "value": "x", "sensitive": False},
        ])

    def test_a_required_variable_cannot_be_removed(self):
        with self.assertRaises(ValueError) as raised:
            recreation.apply_environment_text(ENVIRONMENT, {"TZ": "UTC"}, required={"TZ", "DB_PASSWORD"})
        self.assertIn("DB_PASSWORD", str(raised.exception))

    def test_unchanged_only_keeps_a_secret(self):
        with self.assertRaises(ValueError):
            recreation.apply_environment_text(ENVIRONMENT, {"TZ": "<unchanged>", "NEW": "<unchanged>"})


class Editor(unittest.TestCase):
    def test_internxt_email_is_visible_in_both_editors_but_remains_sensitive(self):
        contract = Catalog(ROOT).compose("internxt-webdav")["container_contract"]["environment"]
        email = {"name": "INXT_USER", "value": "before@example.test", "sensitive": True}
        password = {"name": "INXT_PASSWORD", "value": "private-value", "sensitive": True}
        expected = [dict(email, value="after@example.test"), password]

        deployment = {"environment": [email, password]}
        ui = EditorUI(lambda text: text.replace(email["value"], expected[0]["value"]))
        recreation.edit_environment(deployment, ui, contract)
        self.assertIn("INXT_USER=before@example.test", ui.shown[0])
        self.assertIn("INXT_PASSWORD=<unchanged>", ui.shown[0])
        self.assertNotIn(password["value"], ui.shown[0])
        self.assertEqual(deployment["environment"], expected)

        deployment = {"environment": [email, password]}
        ui = EditorUI(how="one")
        with patch.object(ui, "confirm", create=True, side_effect=[True, False]), \
                patch.object(ui, "ask", create=True, side_effect=["INXT_USER", "after@example.test"]), \
                patch.object(ui, "password", create=True) as masked:
            recreation.edit_environment(deployment, ui, contract)
        masked.assert_not_called()
        self.assertEqual(deployment["environment"], expected)

    def test_pasted_lines_are_added_and_a_mistake_reopens_the_text_as_left(self):
        deployment = {"environment": [dict(item) for item in ENVIRONMENT]}
        wrong = lambda text: text + "OIDC_ISSUER https://id\n"
        ui = EditorUI(wrong, lambda text: text.replace("OIDC_ISSUER https://id", "OIDC_ISSUER=https://id"))
        recreation.edit_environment(deployment, ui, CONTRACT)
        self.assertEqual(len(ui.messages), 1)
        self.assertIn("OIDC_ISSUER https://id", ui.shown[1])
        self.assertEqual(deployment["environment"][-1], {"name": "OIDC_ISSUER", "value": "https://id",
                                                         "sensitive": False})

    def test_cancel_changes_nothing(self):
        deployment = {"environment": [dict(item) for item in ENVIRONMENT]}
        with self.assertRaises(UserCancelled):
            recreation.edit_environment(deployment, EditorUI())
        self.assertEqual(deployment["environment"], ENVIRONMENT)

    def test_modify_passes_the_recipe_variables(self):
        candidate = {"deployment": {"environment": [dict(item) for item in ENVIRONMENT]},
                     "template": {"container_contract": {"environment": CONTRACT}}}
        ui = EditorUI(lambda text: text.replace("TZ=Europe/Madrid\n", ""), lambda text: text)
        with self.assertRaises(UserCancelled):
            recreation.edit_setting(candidate, ui, "environment")
        self.assertIn("TZ", ui.messages[0])


class StackMember(unittest.TestCase):
    def test_a_stack_member_sets_and_removes_variables(self):
        member = {"vmid": 301, "deployment": {"environment": [{"name": "API_KEY", "sensitive": True}]}}
        live = {"API_KEY": "k", "MODE": "a", "OLD": "x"}
        ui = EditorUI(lambda text: text.replace("MODE=a", "MODE=b").replace("OLD=x\n", "") + "NEW=1\n")
        with patch.object(stack_recreation, "live_environment", return_value=live):
            changed, removed = stack_recreation.edit_variables(ui, member)
        self.assertNotIn("k", ui.shown[0].split("API_KEY=")[1].splitlines()[0])
        self.assertEqual(changed, {"MODE": "b", "NEW": "1"})
        self.assertEqual(removed, ["OLD"])
        summary = stack_recreation.summary(member, {
            "environment": {"set": changed, "unset": removed}, "add_mounts": [], "change_mounts": {},
            "remove_mounts": [], "add_devices": [], "remove_devices": []})
        self.assertIn("Variable removed: OLD", summary)
        self.assertNotIn("=b", summary)


if __name__ == "__main__":
    unittest.main()
