"""All interactive terminals use the same keyboard, including Ctrl+D for EOF."""
import json
from pathlib import Path
import unittest

APP = Path(__file__).resolve().parents[3] / 'AppImage'


class TerminalCtrlKeysTests(unittest.TestCase):
    def test_interactive_terminals_use_the_shared_keyboard(self):
        for name in ('terminal-panel', 'script-terminal-modal', 'lxc-terminal-modal'):
            source = (APP / f'components/{name}.tsx').read_text(encoding='utf-8')
            with self.subTest(terminal=name):
                self.assertIn('useTerminalDevice()', source)
                self.assertRegex(source, r'showKeyBar\s*&&\s*\(?\s*<TerminalKeyBar\b')
                self.assertIn('terminalKeyActions(', source)

    def test_labels_in_all_monitor_languages(self):
        for path in (APP / 'messages').glob('*/common.json'):
            catalog = json.loads(path.read_text(encoding='utf-8'))
            with self.subTest(language=path.parent.name):
                for key in ('controlSequences', 'cancelInterrupt', 'endOfInput', 'exitNano',
                            'searchHistory', 'arrowUp', 'arrowDown', 'arrowLeft', 'arrowRight',
                            'copySelection', 'paste'):
                    self.assertTrue(catalog['scriptTerminal'][key].strip(), key)
                for key in ('title', 'description', 'showTerminalKeys'):
                    self.assertTrue(catalog['settings']['miscellaneous'][key].strip(), key)


if __name__ == '__main__':
    unittest.main()
