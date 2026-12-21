"""Uninstalling ProxMenux keeps the records of the OCI applications, with the
journals and backups of their operations, and stops while one of them has an
update or recovery left halfway."""
import json
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless
import uuid

ROOT = Path(__file__).resolve().parents[3]
MENU = (ROOT / 'scripts/menus/config_menu.sh').read_text()
FLOCK = f'''#!{sys.executable}
import fcntl, sys, time
args = sys.argv[1:]
wait = float(args[args.index('-w') + 1]) if '-w' in args else 0
deadline = time.monotonic() + wait
while True:
    try:
        fcntl.flock(int(args[-1]), fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.exit(0)
    except BlockingIOError:
        if '-n' in args or time.monotonic() >= deadline:
            sys.exit(1)
        time.sleep(0.05)
'''
# Run inside the uninstall: whether another process could take the registry lock.
PROBE = '''import fcntl, sys
fd = open(sys.argv[1], 'a')
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    print('registry free')
except BlockingIOError:
    print('registry held')
'''


def modern_bash():
    """The uninstall gives its locks named descriptors (bash 4.1 and later)."""
    version = subprocess.run(['bash', '-c', 'echo "${BASH_VERSINFO[0]} ${BASH_VERSINFO[1]}"'],
                             capture_output=True, text=True).stdout.split()
    return len(version) == 2 and tuple(map(int, version)) >= (4, 1)


def function(name):
    return name + '() {' + MENU.split('\n' + name + '() {', 1)[1].split('\n}\n', 1)[0] + '\n}\n'


def record(vmid, **fields):
    value = {'schema_version': 1, 'vmid': vmid, 'installation_id': str(uuid.uuid4()), 'status': 'installed'}
    value.update(fields)
    return value


@skipUnless(modern_bash(), 'needs bash 4.1 or later, as on Proxmox')
class UninstallOciRecords(TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.base = self.temp / 'install'
        self.registry = self.base / 'oci/instances'
        shutil.copytree(ROOT / 'oci/remote', self.base / 'oci/engine/remote',
                        ignore=shutil.ignore_patterns('__pycache__'))
        # Refreshing the routes of stack members needs a Proxmox host.
        (self.base / 'oci/engine/remote/oci_stack_public_routes.py').write_text('')
        (self.base / 'oci/catalog-cache').mkdir(parents=True)
        (self.base / 'scripts').mkdir()
        (self.base / 'scripts/utils.sh').write_text('')
        (self.base / 'config.json').write_text('{}')
        self.registry.mkdir()
        bin_dir = self.temp / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'flock').write_text(FLOCK)
        (bin_dir / 'flock').chmod(0o755)
        self.path = f'{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin'
        self.events = self.temp / 'events'

    def tearDown(self):
        shutil.rmtree(self.temp, ignore_errors=True)

    def write_record(self, vmid, **fields):
        directory = self.registry / str(vmid)
        directory.mkdir(exist_ok=True)
        (directory / 'oci-compose.json').write_text(json.dumps(record(vmid, **fields)))
        return directory

    def run_uninstall(self, on_confirm=''):
        body = function('uninstall_proxmenu')
        body = body.replace('/usr/bin/python3', shlex.quote(sys.executable))
        body = body.replace('/opt/googletrans-env', str(self.temp / 'legacy-google'))
        body = body.replace('flock -w 30', 'flock -w 1')
        probe = self.temp / 'probe.py'
        probe.write_text(PROBE)
        prefix = (f'BASE_DIR={shlex.quote(str(self.base))}\nEVENTS={shlex.quote(str(self.events))}\n'
                  f'PATH={shlex.quote(self.path)}\n'
                  f'ON_CONFIRM={shlex.quote(on_confirm)}\n')
        prefix += 'translate() { echo "$1"; }\npmx_journal_context() { :; }\n'
        prefix += 'pmx_record_execution() { printf "record %s | %s\\n" "$1" "$2" >> "$EVENTS"; }\n'
        prefix += 'sleep() { :; }\nclear() { :; }\nsystemctl() { :; }\n'
        prefix += ('dialog() {\n'
                   '  if [[ " $* " == *" --gauge "* ]]; then cat >/dev/null; echo gauge >> "$EVENTS"; return 0; fi\n'
                   '  if [[ " $* " == *" --yesno "* ]]; then eval "$ON_CONFIRM"; return 0; fi\n'
                   '  if [[ " $* " == *" --msgbox "* ]]; then printf "msgbox %s\\n" "$*" >> "$EVENTS"; fi\n'
                   '  if [[ " $* " == *" --infobox "* ]]; then echo infobox >> "$EVENTS"; fi\n'
                   '  return 0\n}\n')
        prefix += 'pmx_remove_file() { :; }\n'
        prefix += (f'uninstall_proxmenux_monitor() {{ {shlex.quote(sys.executable)} {shlex.quote(str(probe))} '
                   f'"$BASE_DIR/oci/instances/.lock" >> "$EVENTS"; }}\n')
        for name in ('remove_usbip_sharing', 'remove_oci_watchdog', 'remove_registry_logins',
                     'pmx_write_file', 'pmx_edit_file'):
            prefix += f'{name}() {{ :; }}\n'
        result = subprocess.run(['bash'], input=prefix + body + '\nuninstall_proxmenu\n',
                                text=True, capture_output=True, timeout=60)
        events = self.events.read_text() if self.events.exists() else ''
        return result, events

    def assert_untouched(self):
        self.assertTrue((self.base / 'oci/engine/remote/oci_instances.py').is_file())
        self.assertTrue((self.base / 'oci/catalog-cache').is_dir())
        self.assertTrue((self.base / 'scripts/utils.sh').is_file())

    def test_an_update_left_halfway_stops_the_uninstall_before_anything_is_removed(self):
        self.write_record(116, status='updating', pending_transaction='abc')
        self.write_record(120, pending_stack_transaction='def')
        self.write_record(130)
        result, events = self.run_uninstall()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('stopped halfway', events)
        self.assertIn('recover it:', events)
        self.assertIn('CT 116, CT 120', events)
        self.assertNotIn('CT 130', events)
        self.assertNotIn('gauge', events)
        self.assert_untouched()

    def test_each_kind_of_unfinished_operation_stops_the_uninstall(self):
        for fields in ({'status': 'recovering'}, {'pending_transaction': 'abc'}):
            with self.subTest(fields=fields):
                self.write_record(116, **fields)
                result, events = self.run_uninstall()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('CT 116', events)
                self.assert_untouched()
                self.events.unlink()

    def test_an_operation_left_halfway_after_the_confirmation_is_found_under_the_lock(self):
        directory = self.write_record(116)
        late = json.loads((directory / 'oci-compose.json').read_text())
        late.update(status='updating', pending_transaction='abc')
        staged = self.temp / 'late.json'
        staged.write_text(json.dumps(late))
        result, events = self.run_uninstall(on_confirm=f'cp {shlex.quote(str(staged))} '
                                                       f'{shlex.quote(str(directory / "oci-compose.json"))}')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('CT 116', events)
        self.assertNotIn('gauge', events)
        self.assert_untouched()

    def test_an_operation_in_progress_holds_the_registry_and_stops_the_uninstall(self):
        self.write_record(116)
        (self.registry / '.lock').touch()
        holder = subprocess.Popen([sys.executable, '-c',
                                   'import fcntl, sys, time\nfd = open(sys.argv[1], "a")\n'
                                   'fcntl.flock(fd, fcntl.LOCK_EX)\nprint("held", flush=True)\ntime.sleep(60)\n',
                                   str(self.registry / '.lock')], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'held')
            result, events = self.run_uninstall()
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('infobox', events)
        self.assertIn('operation is in progress', events)
        self.assertNotIn('gauge', events)
        self.assert_untouched()

    def test_records_journals_and_backups_stay_and_everything_else_goes(self):
        directory = self.write_record(116)
        backup = directory / 'transactions/0123/backup/vzdump-lxc-116.tar.zst'
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b'data')
        (directory / 'transactions/0123/transaction.json').write_text('{}')
        (self.registry / 'retained-zfs-recovery').mkdir()
        (self.registry / '.lock').touch()
        result, events = self.run_uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('gauge', events)
        self.assertEqual(sorted(path.name for path in self.base.iterdir()), ['oci'])
        self.assertEqual(sorted(path.name for path in (self.base / 'oci').iterdir()), ['instances'])
        self.assertEqual(backup.read_bytes(), b'data')
        self.assertTrue((directory / 'oci-compose.json').is_file())
        self.assertTrue((directory / 'transactions/0123/transaction.json').is_file())
        self.assertTrue((self.registry / 'retained-zfs-recovery').is_dir())
        # The uninstall holds the registry; no other process could start an operation.
        self.assertIn('registry held', events)
        final = re.search(r'msgbox .*Uninstallation Complete.*', events, re.S).group(0)
        self.assertIn('records of the OCI applications were kept', final)
        self.assertIn(str(self.registry), final)
        # The change journal describes what ran, and the lock keeps the registry's mode.
        self.assertIn('record Remove ProxMenux application directory (OCI records kept) | find', events)
        self.assertNotIn(f'| rm -rf {self.base}\n', events)
        self.assertEqual(stat.S_IMODE((self.registry / '.lock').stat().st_mode), 0o600)

    def test_an_unreadable_record_does_not_stop_the_uninstall_and_is_kept(self):
        (self.registry / '116').mkdir()
        (self.registry / '116/oci-compose.json').write_text('{broken')
        result, events = self.run_uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.registry / '116/oci-compose.json').read_text(), '{broken')
        self.assertFalse((self.base / 'scripts').exists())
        # A registry without a lock file gets one with the engine's mode.
        self.assertEqual(stat.S_IMODE((self.registry / '.lock').stat().st_mode), 0o600)

    def test_without_records_the_whole_install_directory_goes_as_before(self):
        (self.registry / '.lock').touch()
        result, events = self.run_uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.base.exists())
        self.assertNotIn('were kept', events)
        self.assertIn(f'record Remove ProxMenux application directory | rm -rf {self.base}\n', events)


class InstallersKeepOciRecords(TestCase):
    def test_no_installer_removes_the_install_directory_or_the_registry(self):
        for name in ('install_proxmenux.sh', 'install_proxmenux_beta.sh'):
            with self.subTest(installer=name):
                text = (ROOT / name).read_text()
                for line in text.splitlines():
                    if 'rm -rf' not in line:
                        continue
                    self.assertNotRegex(line, r'rm -rf "?\$BASE_DIR"?\s*$')
                    self.assertNotRegex(line, r'rm -rf "?\$BASE_DIR/oci(/instances)?"?\s*$')
                    self.assertNotIn('$registry', line)
