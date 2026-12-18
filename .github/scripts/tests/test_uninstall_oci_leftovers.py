"""Uninstalling ProxMenux leaves no OCI service running and no member that cannot start."""
from pathlib import Path
import shlex
import subprocess
import tempfile
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[3]
MENU = (ROOT / 'scripts/menus/config_menu.sh').read_text()
UNIT = '/etc/systemd/system/proxmenux-oci-watchdog.service'


def function(name):
    return name + '() {' + MENU.split('\n' + name + '() {', 1)[1].split('\n}\n', 1)[0] + '\n}\n'


class UninstallOciLeftovers(TestCase):
    def run_uninstall(self, root, route_status):
        base = root / 'install'
        helper = base / 'oci/engine/remote/oci_stack_public_routes.py'
        helper.parent.mkdir(parents=True)
        helper.write_text(f'import sys\nopen({str(root / "events")!r}, "a").write("refresh\\n")\nsys.exit({route_status})\n')
        unit = root / 'proxmenux-oci-watchdog.service'
        unit.write_text('[Unit]\n')
        body = (function('remove_oci_watchdog') + function('uninstall_proxmenu')).replace(UNIT, str(unit))
        body = body.replace('/usr/bin/python3', shlex.quote(__import__('sys').executable))
        prefix = f'BASE_DIR={shlex.quote(str(base))}\nEVENTS={shlex.quote(str(root / "events"))}\n'
        prefix += 'translate() { echo "$1"; }\npmx_journal_context() { :; }\npmx_record_execution() { :; }\nsleep() { :; }\n'
        prefix += ('dialog() { if [[ " $* " == *" --gauge "* ]]; then cat >/dev/null; fi; '
                   'if [[ " $* " == *" --msgbox "* ]]; then echo "msgbox $*" >> "$EVENTS"; fi; return 0; }\n')
        prefix += 'systemctl() { echo "systemctl $*" >> "$EVENTS"; }\n'
        prefix += 'pmx_remove_file() { echo "pmx_remove_file $1" >> "$EVENTS"; command rm -f "$1"; }\n'
        prefix += 'rm() { echo "rm $*" >> "$EVENTS"; }\n'
        for name in ('remove_usbip_sharing', 'remove_registry_logins', 'uninstall_proxmenux_monitor',
                     'pmx_write_file', 'pmx_edit_file'):
            prefix += f'{name}() {{ echo "{name}" >> "$EVENTS"; }}\n'
        result = subprocess.run(['bash'], input=prefix + body + '\nuninstall_proxmenu\n',
                                text=True, capture_output=True, timeout=20)
        return result, (root / 'events').read_text().splitlines(), unit

    def test_the_watchdog_is_stopped_and_its_unit_removed_before_the_engine_goes(self):
        with tempfile.TemporaryDirectory() as temp:
            result, events, unit = self.run_uninstall(Path(temp), 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events[0], 'refresh')
        disable = events.index('systemctl disable --now proxmenux-oci-watchdog.service')
        removed = events.index(f'pmx_remove_file {unit}')
        reload = events.index('systemctl daemon-reload', removed)
        engine = next(index for index, event in enumerate(events) if event.startswith('rm -rf ') and event.endswith('/install'))
        self.assertLess(disable, removed)
        self.assertLess(reload, engine)
        self.assertFalse(unit.exists())

    def test_routes_that_cannot_be_made_inert_stop_the_uninstall_before_any_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            result, events, unit = self.run_uninstall(Path(temp), 1)
            self.assertTrue(unit.exists())
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(events[0], 'refresh')
        self.assertEqual(len(events), 2, events)
        self.assertIn('could not be updated', events[1])
