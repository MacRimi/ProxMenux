"""Language defaults are always read from a synthetic menu config."""
import ast
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ROUTES = ROOT / 'AppImage/scripts/flask_auth_routes.py'
MENU = (ROOT / 'scripts/menus/config_menu.sh').read_text()
FUNCTIONS = MENU[MENU.index('change_language() {'):MENU.index('show_version_info() {')]


def read_default(path):
    # Load the pure helper without the auth module's system log handlers.
    tree = ast.parse(ROUTES.read_text())
    tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef)
                 and f.name == 'monitor_default_language']
    scope = {'json': json}
    exec(compile(tree, str(ROUTES), 'exec'), scope)
    return scope['monitor_default_language'](path)


class MonitorLanguage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'config.json'

    def menu(self, choice, source=''):
        script = FUNCTIONS + r"""
CONFIG_FILE=$1
choice=$2
source=$3
translate() { echo "$1"; }
dialog() {
    case " $* " in
        *" --msgbox "*) echo "$*" >&2 ;;
        *" --default-item "*) [[ -n "$source" ]] || return 1; echo "$source" >&2 ;;
        *) [[ -n "$choice" ]] || return 1; echo "$choice" >&2 ;;
    esac
}
change_language
"""
        return subprocess.run(['bash', '-c', script, 'test', self.path, choice, source],
                              stdin=subprocess.DEVNULL, capture_output=True,
                              check=True, text=True).stderr

    def test_follow_and_reset(self):
        self.assertIsNone(read_default(self.path))
        self.path.write_text('{"language":"es","other":42}')
        self.assertIsNone(read_default(self.path))
        self.path.chmod(0o640)
        self.menu('Monitor', 'tui')
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(read_default(self.path), 'es')
        self.assertEqual(json.loads(self.path.read_text())['other'], 42)
        self.path.write_text(self.path.read_text().replace('"es"', '"de"'))
        self.assertEqual(read_default(self.path), 'de')
        self.menu('Monitor', 'browser')
        self.assertIsNone(read_default(self.path))

    def test_cancel_noop_and_first_install(self):
        for choices in [('', ''), ('Monitor', ''), ('Monitor', 'browser'), ('Monitor', 'bad')]:
            self.menu(*choices)
            self.assertFalse(self.path.exists())
        self.menu('Monitor', 'tui')
        inode = self.path.stat().st_ino
        self.menu('Monitor', 'tui')
        self.assertEqual(inode, self.path.stat().st_ino)

    def test_invalid_settings(self):
        for text in ('[', 'null', '', '[]', '{} {}'):
            self.path.write_text(text)
            self.assertIn('Could not save', self.menu('Monitor', 'tui'))
            self.assertEqual(text, self.path.read_text())
            self.assertIsNone(read_default(self.path))
        for value in (None, {}, ['fr'], 'unknown', '../auth'):
            self.path.write_text(json.dumps(dict(language=value, monitor_language_source='tui')))
            self.assertIsNone(read_default(self.path))
