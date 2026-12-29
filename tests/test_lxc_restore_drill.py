"""Offline checks for the lab-only LXC restore drill. No PVE imports or guest access."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/backup_restore/lxc_restore_drill.pl"
SOURCE = """arch: amd64
hostname: fixture
ostype: debian
meta: ctime=1,uid=aaaaaaaaaaaaaaaaaaaa
unprivileged: 1
onboot: 0
rootfs: local:subvol-111-disk-0,size=3G
"""
COPY = SOURCE.replace("fixture", "pmx-drill").replace("-111-", "-222-").replace("a" * 20, "b" * 20)


class RestoreDrill(unittest.TestCase):
    def evaluate(self, code, *args):
        return subprocess.run(
            ["perl", "-e", "require shift; " + code, str(SCRIPT), *args],
            text=True, capture_output=True, timeout=5)

    def test_explicit_consent(self):
        for args in ([], ["--boot"], ["--trusted-lab", "--boot", "--vmid", "222"]):
            result = subprocess.run(["perl", str(SCRIPT), *args], capture_output=True, text=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Usage:", result.stderr)

    def test_lab_profile(self):
        code = 'print RestoreDrill::profile($ARGV[0])->{owner}'
        self.assertEqual(self.evaluate(code, SOURCE).stdout, "111")
        for extra in ("net0: name=eth0", "mp0: /mnt,mp=/data", "dev0: /dev/dri",
                      "lxc.mount.entry: /data", "hookscript: local:snippets/test.pl",
                      "features: nesting=1", "unused0: local:volume", "lock: backup",
                      "unprivileged: 1", "[pending]", "entrypoint: /bin/sh", "tags: oci"):
            with self.subTest(extra=extra):
                self.assertNotEqual(self.evaluate(code, SOURCE + extra).returncode, 0)
        for key, value in (("unprivileged: 1", "unprivileged: 0"), ("3G", "40G"),
                           ("debian", "other"), ("local:subvol-111-disk-0", "/host"),
                           ("uid=", "old=")):
            self.assertNotEqual(self.evaluate(code, SOURCE.replace(key, value)).returncode, 0)

    def test_identity_and_volume_must_both_match(self):
        code = '''my $src = RestoreDrill::profile($ARGV[0]);
                  print RestoreDrill::restored_guard($ARGV[1], $src, 222, "pmx-drill", "local")->{volume};'''
        self.assertEqual(self.evaluate(code, SOURCE, COPY).stdout, "local:subvol-222-disk-0")
        for key, value in (("pmx-drill", "another"), ("-222-", "-223-"), ("local:", "other:"),
                           ("b" * 20, "a" * 20), ("onboot: 0", "onboot: 1")):
            with self.subTest(key=key):
                self.assertNotEqual(self.evaluate(code, SOURCE, COPY.replace(key, value)).returncode, 0)

    def test_worker_rechecks_the_restored_guest_after_locking(self):
        # The native worker runs after the parent has checked the target.
        code = r'''
            no warnings 'redefine';
            our ($worker, $locked);
            my ($module, $dir, $source, $op) = @ARGV;
            require $module;
            local $PlainLxcRemoval::CFS_ROOT = $dir;
            local @RestoreDrill::ISA = ('PVE::RPCEnvironment');
            local *RestoreDrill::check_reservations = sub {};
            local *PlainLxcRemoval::root_volume_exists = sub { die unless $locked; 1 };
            local *PVE::INotify::nodename = sub { 'lab' };
            local *PVE::LXC::check_running = sub { 0 };
            local *PVE::LXC::Config::config_file = sub { "$dir/222.conf" };
            local *PVE::LXC::Config::lock_config = sub {
                local $locked = 1;
                if ($worker) {
                    # The target changed while the worker was waiting for the lock.
                    for my $file (qw(.version .vmlist 222.conf)) {
                        rename("$dir/new$file", "$dir/$file") or die $! if -e "$dir/new$file";
                    }
                }
                return $_[2]->();
            };
            local *PVE::RPCEnvironment::fork_worker = sub {
                local $worker = 1;
                $_[4]->('task');
                return ('task', 0);
            };
            my $guard = RestoreDrill::pin_restored(RestoreDrill::profile($source), 222, 'pmx-drill', 'local');
            my $rpc = bless {drill => {%$guard, action => $op}}, 'RestoreDrill';
            $rpc->fork_worker($op, 222, 'root@pam', sub { die unless $locked; print 'called' });
        '''
        module = SCRIPT.parents[1] / "lxc" / "PlainLxcRemoval.pm"
        for change in ("other", "generation", "restart", "file", "edit", "missing", "node", "type"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "222.conf").write_text(COPY)
                (root / ".version").write_text('{"starttime":1}')
                target = {"node": "lab", "type": "lxc", "version": 4}
                (root / ".vmlist").write_text(json.dumps({"version": 4, "ids": {"222": target}}))
                if change == "generation":
                    target["version"] = 5
                if change == "node":
                    target["node"] = "elsewhere"
                if change == "type":
                    target["type"] = "qemu"
                if change == "restart":
                    (root / "new.version").write_text('{"starttime":2}')
                if change in ("file", "edit"):
                    (root / "new222.conf").write_text(COPY + ("memory: 384\n" if change == "edit" else ""))
                ids = {"333": dict(target, version=6)}
                if change != "missing":
                    ids["222"] = target
                (root / "new.vmlist").write_text(json.dumps({"version": 6, "ids": ids}))
                result = self.evaluate(code, str(module), tmp, SOURCE, "vzdestroy")
                if change == "other":
                    self.assertEqual((result.returncode, result.stdout), (0, "called"), result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("changed", result.stderr)
                    self.assertEqual(result.stdout, "")

    def test_pbs_requires_exactly_one_protected_snapshot(self):
        code = '''
            my $row = {volid => "fixture", protected => 1, format => "pbs-ct", size => 500};
            $row->{verification} = {state => $ARGV[0]} if $ARGV[0];
            my @list = ($row);
            $row->{protected} = 0 if $ARGV[1] eq "unprotected";
            $row->{size} = 1 if $ARGV[1] eq "incomplete";
            $row->{size} = 6 * 1024**3 if $ARGV[1] eq "oversized";
            $row->{format} = "pbs-vm" if $ARGV[1] eq "vm";
            $row->{volid} = "other" if $ARGV[1] eq "different";
            push @list, $row if $ARGV[1] eq "duplicate";
            RestoreDrill::pbs_inventory("fixture", \\@list);
        '''
        for verification in ("", "ok"):
            self.assertEqual(self.evaluate(code, verification, "").returncode, 0)
        for verification, kind in [("failed", ""), ("unknown", "")] + [
                ("ok", k) for k in ("unprotected", "incomplete", "oversized", "vm", "different", "duplicate")]:
            with self.subTest(verification=verification, kind=kind):
                self.assertIn("protected PBS", self.evaluate(code, verification, kind).stderr)

    def test_pbs_requires_ct_snapshot_uid_and_no_local_options(self):
        snapshot = "lab:backup/ct/111/2026-01-01T00:00:00Z"
        uid = ["--guest-uid", "a" * 20]
        for extra in ([snapshot], [snapshot.replace("ct", "vm"), *uid], [snapshot, *uid, "--archive", "/tmp/file"],
                      [snapshot + "/extra", *uid], [snapshot, "--guest-uid", "invalid"]):
            result = subprocess.run(["perl", str(SCRIPT), "--trusted-lab", "--storage", "lab",
                                     "--vmid", "222", "--pbs", *extra], capture_output=True, text=True, timeout=5)
            self.assertIn("Usage:", result.stderr)
