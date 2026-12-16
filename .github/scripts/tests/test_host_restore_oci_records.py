"""A host backup restore keeps the OCI app records of the host it runs on,
and the OCI state that goes with them.

Both apply paths run against a sandbox: the boot-time script through its
PMX_RESTORE_* prefixes, the live apply with its absolute destination moved
into the sandbox. rsync is the real one; a host whose rsync is openrsync gets
a wrapper that drops the ACL/xattr options it does not support.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
HOST = ROOT / 'scripts/backup_restore/backup_host.sh'
LIB = ROOT / 'scripts/backup_restore/lib_host_backup_common.sh'
ONBOOT = ROOT / 'scripts/backup_restore/apply_pending_restore.sh'
STATE = 'usr/local/share/proxmenux'
RECORDS = STATE + '/oci/instances'
VARLIB = 'var/lib/proxmenux'
NOTE = 'OCI app records already on this host were kept'
SCHEDULED_NOTE = 'OCI app records already on this host will be kept'
# bash 3.2 has no mapfile; the restore runs on bash 5.
MAPFILE = (r'''type mapfile >/dev/null 2>&1 || mapfile() { local __name="$2" __line; eval "$__name=()"; '''
           r'''while IFS= read -r __line; do eval "$__name+=(\"\$__line\")"; done; }''')


def function(name, path):
    text = path.read_text()
    start = text.index(name + '() {')
    return text[start:text.index('\n}', start) + 2] + '\n'


def real_rsync():
    found = shutil.which('rsync')
    if not found:
        return None, None
    version = subprocess.run([found, '--version'], capture_output=True, text=True)
    text = version.stdout + version.stderr
    if 'openrsync' in text:
        return found, 'openrsync'
    if 'rsync  version' in text:
        return found, 'gnu'
    return None, None


WRAPPER = r'''#!/bin/bash
printf '%s\n' "$*" >> "$RSYNC_LOG"
if [[ "$RSYNC_FLAVOR" == openrsync ]]; then
    args=()
    for arg in "$@"; do
        case "$arg" in
            -aAXH) args+=(-aH) ;;
            --filter=-x\ security.selinux) ;;
            *) args+=("$arg") ;;
        esac
    done
    exec "$RSYNC_REAL" "${args[@]}"
fi
exec "$RSYNC_REAL" "$@"
'''


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class HostRestoreKeepsOciRecords(unittest.TestCase):
    def setUp(self):
        rsync, flavor = real_rsync()
        if not rsync:
            self.skipTest('rsync is not available')
        self.directory = tempfile.TemporaryDirectory(prefix='host-restore-oci-')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        wrapper = self.bin / 'rsync'
        wrapper.write_text(WRAPPER)
        wrapper.chmod(0o755)
        self.rsync_log = self.root / 'rsync.log'
        self.env = dict(os.environ, PATH=f'{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin',
                        RSYNC_LOG=str(self.rsync_log), RSYNC_REAL=rsync, RSYNC_FLAVOR=flavor)
        self.target = self.root / 'target'
        self.host_state = self.target / STATE

    def host(self):
        """The installed ProxMenux of the host, with the records of its apps."""
        write(self.host_state / 'config.json', 'host')
        write(self.host_state / 'stale.json', 'host')
        write(self.host_state / 'scripts/menus/main_menu.sh', 'installed code')
        write(self.host_state / 'oci/engine/remote/new_engine.py', 'installed engine')
        write(self.host_state / 'oci/instances/.lock', '')
        write(self.host_state / 'oci/instances/200/oci-compose.json', 'host-200')
        write(self.host_state / 'oci/instances/116/oci-compose.json', 'host-116')
        write(self.host_state / 'oci/instances/116/transactions/tx/transaction.json', 'journal')
        write(self.host_state / 'oci/instances/116/transactions/tx/backup/vzdump.tar.zst', 'work backup')
        write(self.host_state / 'oci/instances/secure-gateway/config.json', 'host-gateway')
        write(self.host_state / 'oci/installed.json', 'host-registry')
        write(self.host_state / 'oci/.encryption_key', 'host-key')
        write(self.host_state / 'oci/catalog-cache/stale.json', 'host')
        varlib = self.target / VARLIB
        write(varlib / 'settings.json', 'host')
        write(varlib / 'oci/jobs/116.json', 'host-job')
        write(varlib / 'oci-installations/116.json', 'host-evidence')

    def backup(self, rootfs, with_oci=True, records=True):
        state = rootfs / STATE
        write(state / 'config.json', 'backup')
        varlib = rootfs / VARLIB
        write(varlib / 'settings.json', 'backup')
        if with_oci:
            write(state / 'oci/engine/remote/old_engine.py', 'old engine')
            write(state / 'oci/catalog-cache/apps.json', 'backup')
            write(state / 'oci/installed.json', 'backup-registry')
            write(state / 'oci/.encryption_key', 'backup-key')
            write(state / 'oci/instances/.lock', '')
            if records:
                write(state / 'oci/instances/200/oci-compose.json', 'backup-200')
                write(state / 'oci/instances/300/oci-compose.json', 'backup-300')
            write(varlib / 'oci/jobs/116.json', 'backup-job')
            write(varlib / 'oci/jobs/300.json', 'backup-job')
            write(varlib / 'oci-installations/300.json', 'backup-evidence')

    def assert_records_untouched(self):
        records = self.host_state / 'oci/instances'
        self.assertEqual((records / '200/oci-compose.json').read_text(), 'host-200')
        self.assertEqual((records / '116/oci-compose.json').read_text(), 'host-116')
        self.assertEqual((records / '116/transactions/tx/transaction.json').read_text(), 'journal')
        self.assertTrue((records / '116/transactions/tx/backup/vzdump.tar.zst').is_file())
        self.assertTrue((records / '.lock').is_file())
        self.assertEqual((records / 'secure-gateway/config.json').read_text(), 'host-gateway')
        self.assertEqual((self.host_state / 'oci/installed.json').read_text(), 'host-registry')
        self.assertEqual((self.host_state / 'oci/.encryption_key').read_text(), 'host-key')

    def assert_varlib_state_untouched(self):
        varlib = self.target / VARLIB
        self.assertEqual((varlib / 'settings.json').read_text(), 'backup')
        self.assertEqual((varlib / 'oci/jobs/116.json').read_text(), 'host-job')
        self.assertEqual((varlib / 'oci-installations/116.json').read_text(), 'host-evidence')

    def assert_missing_records_added(self):
        self.assertEqual((self.host_state / 'oci/instances/300/oci-compose.json').read_text(), 'backup-300')

    def assert_missing_varlib_state_added(self):
        varlib = self.target / VARLIB
        self.assertEqual((varlib / 'oci/jobs/300.json').read_text(), 'backup-job')
        self.assertEqual((varlib / 'oci-installations/300.json').read_text(), 'backup-evidence')

    def assert_code_untouched(self):
        self.assertTrue((self.host_state / 'scripts/menus/main_menu.sh').is_file())
        self.assertTrue((self.host_state / 'oci/engine/remote/new_engine.py').is_file())
        self.assertFalse((self.host_state / 'oci/engine/remote/old_engine.py').exists())

    # Boot-time apply -------------------------------------------------

    def onboot(self, entries, with_oci=True):
        pending = self.root / 'pending'
        job = pending / 'r1'
        self.backup(job / 'rootfs', with_oci)
        write(job / 'apply-on-boot.list', '\n'.join(entries) + '\n')
        write(job / 'plan.env', 'HB_RESTORE_INCLUDE_ZFS=0\n')
        (pending / 'current').symlink_to(job)
        self.pre_restore = self.root / 'pre-restore'
        env = dict(self.env, PMX_RESTORE_PENDING_BASE=str(pending),
                   PMX_RESTORE_LOG_DIR=str(self.root / 'logs'),
                   PMX_RESTORE_DEST_PREFIX=str(self.target),
                   PMX_RESTORE_PRE_BACKUP_BASE=str(self.pre_restore),
                   PMX_RESTORE_RECOVERY_BASE=str(self.root / 'recovery'))
        result = subprocess.run(['/bin/bash', str(ONBOOT)], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return ''.join(path.read_text() for path in (self.root / 'logs').iterdir())

    def test_boot_apply_restores_state_and_keeps_records_engine_and_code(self):
        self.host()
        log = self.onboot([STATE])
        self.assertEqual((self.host_state / 'config.json').read_text(), 'backup')
        self.assertFalse((self.host_state / 'stale.json').exists())
        self.assertEqual((self.host_state / 'oci/catalog-cache/apps.json').read_text(), 'backup')
        self.assert_records_untouched()
        self.assert_missing_records_added()
        self.assert_code_untouched()
        self.assertIn('Failed:  0', log)
        self.assertIn('--exclude=/oci/instances/', self.rsync_log.read_text())
        saved = next(self.pre_restore.glob('*-onboot')) / STATE
        self.assertEqual((saved / 'stale.json').read_text(), 'host')
        self.assertFalse((saved / 'oci/instances').exists())

    def test_boot_apply_of_a_backup_without_oci_keeps_records(self):
        self.host()
        self.onboot([STATE, VARLIB], with_oci=False)
        self.assertEqual((self.host_state / 'config.json').read_text(), 'backup')
        self.assertFalse((self.host_state / 'oci/catalog-cache').exists())
        self.assert_records_untouched()
        self.assert_code_untouched()
        self.assert_varlib_state_untouched()

    def test_boot_apply_keeps_oci_state_of_var_lib(self):
        self.host()
        log = self.onboot([VARLIB])
        self.assert_varlib_state_untouched()
        self.assert_missing_varlib_state_added()
        self.assertIn('kept: /var/lib/proxmenux/oci/jobs', log)

    def test_boot_apply_of_an_ancestor_keeps_records(self):
        self.host()
        self.onboot(['usr/local/share', 'var/lib'])
        self.assertEqual((self.host_state / 'config.json').read_text(), 'backup')
        self.assert_records_untouched()
        self.assertTrue((self.host_state / 'oci/engine/remote/new_engine.py').is_file())
        self.assertFalse((self.host_state / 'oci/engine/remote/old_engine.py').exists())
        self.assert_varlib_state_untouched()

    def test_boot_apply_never_writes_the_records_directory_itself(self):
        self.host()
        log = self.onboot([RECORDS, RECORDS + '/300', STATE + '/oci/installed.json'])
        self.assert_records_untouched()
        self.assert_missing_records_added()
        self.assertIn('kept: /' + RECORDS, log)

    def test_boot_apply_on_a_host_without_records_brings_them_but_not_the_engine(self):
        write(self.host_state / 'config.json', 'host')
        self.onboot([STATE])
        self.assertEqual((self.host_state / 'config.json').read_text(), 'backup')
        self.assertEqual((self.host_state / 'oci/instances/200/oci-compose.json').read_text(), 'backup-200')
        self.assert_missing_records_added()
        self.assertEqual((self.host_state / 'oci/installed.json').read_text(), 'backup-registry')
        self.assertEqual((self.host_state / 'oci/.encryption_key').read_text(), 'backup-key')
        self.assertFalse((self.host_state / 'oci/engine').exists())

    # Live apply ------------------------------------------------------

    def live(self, paths, with_oci=True, preview=False, records=True, call=None):
        staging = self.root / 'staging'
        self.backup(staging / 'rootfs', with_oci, records)
        apply = function('_rs_apply', HOST)
        for old, new in (('dst="/$rel"', 'dst="$TEST_TARGET/$rel"'),
                         ('backup_root="/var/lib/proxmenux/pre-restore/',
                          'backup_root="$TEST_TARGET/var/lib/proxmenux/pre-restore/')):
            self.assertEqual(apply.count(old), 1, old)
            apply = apply.replace(old, new)
        diff = function('_rs_preview_diff', HOST)
        self.assertEqual(diff.count('dst="/$rel"'), 1)
        diff = diff.replace('dst="/$rel"', 'dst="$TEST_TARGET/$rel"')
        if call is None:
            call = '_rs_preview_diff "$1"' if preview else '_rs_apply "$1" hot ' + ' '.join(paths)
        script = '\n'.join((
            MAPFILE,
            'translate() { printf "%s" "$1"; }', 'hb_translate() { printf "%s" "$1"; }',
            'msg_ok() { echo "OK: $1"; }', 'msg_warn() { echo "WARN: $1"; }',
            'msg_info2() { echo "INFO: $1"; }', 'hb_human_elapsed() { echo 0s; }',
            'dialog() { cat "${@: -3:1}"; }',
            'hb_load_restore_paths() { eval "$2=(' + ' '.join(paths) + ')"; }',
            kept_block(HOST, 'RS_OCI_RECORDS_REL', 'RS_OCI_KEPT_PATHS'),
            function('hb_state_dir_excludes', LIB), function('hb_classify_path', LIB),
            *(function(name, HOST) for name in (
                '_rs_oci_kept_excludes', '_rs_oci_kept_state', '_rs_preview_host_only',
                '_rs_drop_kept_oci_paths', '_rs_has_oci_records', '_rs_note_kept_oci_records', '_rs_oci_fill_missing',
                '_rs_note_scheduled_oci_records')),
            apply, diff, call,
        ))
        env = dict(self.env, TEST_TARGET=str(self.target), HB_MONITOR_FLOW='1')
        result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', script, 'test', str(staging)],
                                env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_live_apply_restores_state_and_keeps_records_engine_and_code(self):
        self.host()
        output = self.live([STATE])
        self.assertEqual((self.host_state / 'config.json').read_text(), 'backup')
        self.assertFalse((self.host_state / 'stale.json').exists())
        self.assert_records_untouched()
        self.assert_missing_records_added()
        self.assert_code_untouched()
        self.assertIn('INFO: ' + NOTE, output)
        saved = next((self.target / 'var/lib/proxmenux/pre-restore').iterdir()) / STATE
        self.assertEqual((saved / 'stale.json').read_text(), 'host')
        self.assertFalse((saved / 'oci/instances').exists())
        self.assertFalse((saved / 'oci/engine').exists())
        self.assertFalse((saved / 'oci/.encryption_key').exists())

    def test_live_apply_of_a_backup_without_oci_keeps_records_silently(self):
        self.host()
        output = self.live([STATE, VARLIB], with_oci=False)
        self.assertFalse((self.host_state / 'oci/catalog-cache').exists())
        self.assert_records_untouched()
        self.assert_code_untouched()
        self.assert_varlib_state_untouched()
        self.assertNotIn('OCI app records', output)

    def test_live_apply_of_a_backup_without_records_says_nothing(self):
        self.host()
        output = self.live([STATE], records=False)
        self.assert_records_untouched()
        self.assertNotIn('OCI app records', output)

    def test_live_apply_keeps_oci_state_of_var_lib(self):
        self.host()
        self.live([VARLIB])
        self.assert_varlib_state_untouched()
        self.assert_missing_varlib_state_added()

    def test_live_apply_of_an_ancestor_keeps_records(self):
        self.host()
        self.live(['usr/local/share'])
        self.assertEqual((self.host_state / 'config.json').read_text(), 'backup')
        self.assert_records_untouched()
        self.assertTrue((self.host_state / 'oci/engine/remote/new_engine.py').is_file())
        self.assertFalse((self.host_state / 'oci/engine/remote/old_engine.py').exists())

    def test_live_apply_never_writes_the_records_directory_itself(self):
        self.host()
        output = self.live([RECORDS])
        self.assert_records_untouched()
        self.assert_missing_records_added()
        self.assertIn('INFO: ' + NOTE, output)
        self.assertNotIn(RECORDS, self.rsync_log.read_text() if self.rsync_log.exists() else '')

    def test_preview_does_not_list_the_records_or_the_engine(self):
        self.host()
        output = self.live([STATE, RECORDS], preview=True)
        self.assertIn('config.json', output)
        self.assertIn('catalog-cache', output)
        for kept in ('instances', 'engine', 'installed.json', 'encryption_key'):
            self.assertNotIn(kept, output)
        self.assertNotIn('══════ /' + RECORDS, output)

    def test_preview_of_an_ancestor_agrees_with_the_apply(self):
        self.host()
        output = self.live(['usr/local/share', 'var/lib'], preview=True)
        self.assertIn('stale.json', output)
        for kept in ('instances', 'engine', 'installed.json', 'encryption_key', 'jobs', 'oci-installations'):
            self.assertNotIn(kept, output)

    def test_preview_of_a_backup_without_oci_lists_only_what_goes(self):
        self.host()
        output = self.live([STATE], with_oci=False, preview=True)
        lines = output.splitlines()
        self.assertNotIn('Only in %s: oci' % (self.target / STATE), lines)
        self.assertIn('Only in %s/oci: catalog-cache' % (self.target / STATE), lines)
        for kept in ('instances', 'engine', 'installed.json', 'encryption_key'):
            self.assertNotIn(kept, output)

    def test_scheduled_restore_notes_the_records(self):
        self.host()
        output = self.live([STATE], call='_rs_note_scheduled_oci_records "$1" etc/hosts ' + STATE)
        self.assertIn('INFO: ' + SCHEDULED_NOTE, output)
        shutil.rmtree(self.root / 'staging')
        output = self.live([STATE], records=False, call='_rs_note_scheduled_oci_records "$1" ' + STATE)
        self.assertNotIn('OCI app records', output)

    # Pending staging -------------------------------------------------

    def test_staging_keeps_the_oci_state_for_the_boot_apply(self):
        self.host()
        staging = self.root / 'staging'
        self.backup(staging / 'rootfs')
        prepare = function('_rs_prepare_pending_restore', HOST)
        old = 'local pending_base="/var/lib/proxmenux/restore-pending"'
        self.assertEqual(prepare.count(old), 1)
        prepare = prepare.replace(old, 'local pending_base="$TEST_TARGET/pending"')
        onboot = self.root / 'scripts/backup_restore/apply_pending_restore.sh'
        write(onboot, '# inert\n')
        onboot.chmod(0o755)
        script = '\n'.join((
            'translate() { printf "%s" "$1"; }', 'msg_ok() { :; }', 'msg_warn() { echo "WARN: $1"; }',
            'msg_error() { echo "ERROR: $1"; }', 'systemctl() { :; }',
            '_rs_install_pending_service_unit() { :; }',
            'mv() { command mv -f "${@: -2:1}" "${@: -1}"; }',
            'LOCAL_SCRIPTS="$TEST_ROOT/scripts"', 'SCRIPT_DIR="$TEST_ROOT/none"',
            kept_block(HOST, 'RS_OCI_RECORDS_REL', 'RS_OCI_KEPT_PATHS'), prepare,
            '_rs_prepare_pending_restore "$1" %s %s %s' % (STATE, RECORDS, VARLIB),
        ))
        env = dict(self.env, TEST_TARGET=str(self.target), TEST_ROOT=str(self.root))
        result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', script, 'test', str(staging)],
                                env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        job = next(path for path in (self.target / 'pending').iterdir() if path.name not in ('completed', 'current'))
        self.assertEqual((job / 'apply-on-boot.list').read_text().split(), [STATE, RECORDS, VARLIB])
        staged = job / 'rootfs'
        self.assertEqual((staged / STATE / 'config.json').read_text(), 'backup')
        self.assertTrue((staged / STATE / 'oci/catalog-cache/apps.json').is_file())
        # Staged whole: the boot apply only adds what the host is missing.
        for kept in ('oci/instances/300', 'oci/installed.json', 'oci/.encryption_key'):
            self.assertTrue((staged / STATE / kept).exists(), kept)
        self.assertEqual((staged / VARLIB / 'settings.json').read_text(), 'backup')
        self.assertTrue((staged / VARLIB / 'oci/jobs/300.json').exists())


def kept_block(path, records, kept):
    """The definitions of the records path and the kept OCI paths in path."""
    text = path.read_text()
    first = re.search(r'^%s=.*$' % records, text, re.M).group()
    block = re.search(r'^%s=\(\n.*?^\)$' % kept, text, re.M | re.S).group()
    return first + '\n' + block + '\n'


def bash_list(definition, name):
    result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c',
                             definition + '\nprintf "%s\\n" "${' + name + '[@]}"'],
                            capture_output=True, text=True, check=True)
    return result.stdout.splitlines()


def exclude_patterns(items):
    """--exclude X / --exclude=X pairs as the set of their patterns."""
    patterns, waiting = set(), False
    for item in items:
        if waiting:
            patterns.add(item)
            waiting = False
        elif item == '--exclude':
            waiting = True
        elif item.startswith('--exclude='):
            patterns.add(item[len('--exclude='):])
        else:
            raise AssertionError('unexpected rsync option ' + item)
    return patterns


class RestoreListsAgree(unittest.TestCase):
    """The boot-time script is standalone, so its lists are copies."""

    def test_kept_oci_paths_match(self):
        live = bash_list(kept_block(HOST, 'RS_OCI_RECORDS_REL', 'RS_OCI_KEPT_PATHS'), 'RS_OCI_KEPT_PATHS')
        boot = bash_list(kept_block(ONBOOT, 'OCI_RECORDS_REL', 'OCI_KEPT_PATHS'), 'OCI_KEPT_PATHS')
        self.assertEqual(live, boot)
        self.assertIn(RECORDS + '/', live)

    def test_installed_code_excludes_match(self):
        apply = function('_rs_apply', HOST)
        live = re.search(r'rsync_extra\+=\(\n(.*?)\n\s*\)', apply, re.S).group(1)
        lib = LIB.read_text()
        start = lib.index('[[ "$rel" == "usr/local/share/proxmenux" ]]; then\n                rsync_opts+=(')
        backup = re.search(r'rsync_opts\+=\(\n(.*?)\n\s*\)', lib[start:], re.S).group(1)
        boot = re.search(r'^INSTALL_DIR_EXCLUDES=\(\n.*?^\)$', ONBOOT.read_text(), re.M | re.S).group()
        live = exclude_patterns(bash_list('x=(' + live + ')', 'x'))
        self.assertEqual(live, exclude_patterns(bash_list('x=(' + backup + ')', 'x')))
        self.assertEqual(live, exclude_patterns(bash_list(boot, 'INSTALL_DIR_EXCLUDES')))

    def test_state_dir_excludes_match(self):
        lib = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c',
                              function('hb_state_dir_excludes', LIB) + 'hb_state_dir_excludes'],
                             capture_output=True, text=True, check=True).stdout.splitlines()
        boot = re.search(r'^STATE_DIR_EXCLUDES=\(\n.*?^\)$', ONBOOT.read_text(), re.M | re.S).group()
        self.assertEqual(lib, bash_list(boot, 'STATE_DIR_EXCLUDES'))


if __name__ == '__main__':
    unittest.main()
