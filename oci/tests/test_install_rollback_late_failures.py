"""A rolled back installation takes back what it changed on the host, and a
failure that comes once the container works does not destroy it: a late
check or the optional host firewall rule only warns, an application still
starting when its check runs out of time keeps its container, and a kept
container can be removed from the management menu."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "remote"))

from proxmenux_oci import management  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_acl_snapshot  # noqa: E402

INSTALLER = (ROOT / "remote" / "install_oci.sh").read_text()
ACL_HELPER = ROOT / "remote" / "oci_acl_snapshot.py"
OWNER = "0f8e7d6c-5b4a-4321-9876-0123456789ab"
VMID = 98765

STUBS = """
stop_spinner() { :; }; stop_image_download() { :; }; cleanup_volume_seed_staging() { :; }
cleanup_canonical_inputs() { :; }; cleanup_runtime_console_log() { :; }; oci_log() { :; }
msg_info() { :; }; msg_ok() { :; }; msg_warn() { echo "WARN $*"; }; msg_info2() { echo "INFO $*"; }
translate() { printf '%s' "$1"; }; oci_quiet() { "$@"; }; sleep() { :; }
die() { echo "DIE $* PRESERVE=${PRESERVE_FAILED_CT:-0}"; exit 1; }
"""


def function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S).group(0)


def run_bash(body):
    return subprocess.run(["bash", "-c", body], capture_output=True, text=True)


def fake_setfacl(folder, record):
    """A setfacl that writes down the inode of each file it is given and the
    listing it read."""
    tool = Path(folder) / "setfacl"
    tool.write_text(f"""#!{sys.executable}
import os, sys
listing = sys.stdin.buffer.read()
with open({str(record)!r}, "ab") as out:
    for line in listing.splitlines():
        if line.startswith(b"# file: "):
            out.write(b"inode %d\\n" % os.stat(line[8:]).st_ino)
    out.write(listing)
""")
    tool.chmod(0o755)
    return tool


@unittest.skipUnless(shutil.which("bash") and shutil.which("gzip"), "needs bash and gzip")
class RollbackUndoesHostChanges(unittest.TestCase):
    """The helpers and the rollback, run with the host tools replaced by
    functions that write down what they are asked."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        self.calls = self.temp / "calls"
        self.restored = self.temp / "restored"
        self.bin = self.temp / "bin"
        self.bin.mkdir()
        fake_setfacl(self.bin, self.restored)
        start = INSTALLER.index("# What a new installation changes on the host")
        self.helpers = INSTALLER[start:INSTALLER.index("\nensure_rootfs_directory()")]
        self.addCleanup(lambda: [shutil.rmtree(path, ignore_errors=True)
                                 for path in Path("/var/tmp").glob(f"proxmenux-oci-host-{VMID}.*")])

    def tools(self, pct_config_exists):
        return STUBS + f"""
getfacl() {{ echo "getfacl $*" >>"{self.calls}"; printf '# file: %s\\n# owner: 0\\n# group: 0\\nuser::rwx\\n' "${{@: -1}}"; }}
zfs() {{
  echo "zfs $*" >>"{self.calls}"
  if [[ $1 == get ]]; then printf 'acltype\\toff\\tdefault\\nxattr\\ton\\tlocal\\n'; fi
}}
pct() {{ echo "pct $*" >>"{self.calls}"; [[ $1 != config ]] || return {0 if pct_config_exists else 1}; }}
python3() {{
  echo "python3 $*" >>"{self.calls}"
  if [[ $1 == */oci_acl_snapshot.py ]]; then "{sys.executable}" "{ACL_HELPER}" "${{@:2}}"; fi
}}
PATH="{self.bin}:$PATH"
"""

    def install(self, script, status=3, pct_config_exists=False, transaction="", complete=0, instance=""):
        body = (self.tools(pct_config_exists) + self.helpers + f"""
set -u
VMID={VMID} SCRIPT_DIR=/engine CT_CREATED=1 INSTALL_COMPLETE={complete} PRESERVE_FAILED_CT=0
SYSCTL_INCLUDE= SECCOMP_PROFILE_FILE= INSTANCE_ID={instance} RUNTIME_CONSOLE_LOG= OCI_LOG=
PROXMENUX_OCI_TRANSACTION={transaction}
{script}
(exit {status}); cleanup_failed_install || true
echo "UNDO_DIR=$HOST_UNDO_DIR"
""")
        result = run_bash(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text().splitlines() if self.calls.exists() else []
        return result.stdout, calls

    def test_a_rolled_back_installation_removes_the_directories_it_created_while_empty(self):
        existing = self.temp / "tank"
        existing.mkdir()
        script = f"""
note_created_directories "{existing}/media/movies"
mkdir -p "{existing}/media/movies"
note_created_directories "{existing}/media/music"
mkdir -p "{existing}/media/music"
note_created_directories "{existing}/data"
mkdir -p "{existing}/data"
echo kept >"{existing}/data/file"
"""
        self.install(script)
        # Deepest first, so a created parent goes once its children are gone.
        self.assertFalse((existing / "media").exists())
        # Something was written to it: the directory and its file stay.
        self.assertTrue((existing / "data" / "file").exists())
        self.assertTrue(existing.is_dir())

    def test_the_access_rules_and_the_zfs_setting_are_put_back(self):
        shared = self.temp / "shared"
        shared.mkdir()
        script = f"""
snapshot_access_rules "{shared}" || echo SNAPSHOT-FAILED
note_zfs_acl_setting tank/shared
"""
        output, calls = self.install(script)
        self.assertNotIn("SNAPSHOT-FAILED", output)
        self.assertIn(f"getfacl -R -P -p -n -- {shared}", calls)
        self.assertIn(f"python3 /engine/oci_acl_snapshot.py restore {shared}", "\n".join(calls))
        # Only the rules, on the directory they were saved from: the owners
        # are not put back.
        restored = self.restored.read_text()
        self.assertIn(f"inode {shared.stat().st_ino}\n", restored)
        self.assertIn("user::rwx", restored)
        self.assertNotIn("# owner:", restored)
        # Its value where it was set on the dataset, inherited where it was not.
        self.assertIn("zfs set xattr=on tank/shared", calls)
        self.assertIn("zfs inherit acltype tank/shared", calls)
        # The saved rules are deleted with the installation.
        self.assertIn("UNDO_DIR=\n", output)
        self.assertEqual(list(Path("/var/tmp").glob(f"proxmenux-oci-host-{VMID}.*")), [])

    def test_a_directory_this_installation_created_needs_no_saved_rules(self):
        made = self.temp / "made"
        _, calls = self.install(f'note_created_directories "{made}"; mkdir "{made}"; snapshot_access_rules "{made}"')
        self.assertFalse([call for call in calls if call.startswith("getfacl")])
        self.assertFalse(made.exists())

    def test_nothing_is_undone_while_the_container_still_exists(self):
        shared, made = self.temp / "shared", self.temp / "made"
        shared.mkdir()
        script = f"""
note_created_directories "{made}"; mkdir "{made}"
snapshot_access_rules "{shared}"; note_zfs_acl_setting tank/shared
"""
        output, calls = self.install(script, pct_config_exists=True)
        self.assertTrue(made.is_dir())
        self.assertFalse([call for call in calls if " restore " in call or call.startswith(("zfs set", "zfs inherit"))])
        self.assertFalse(self.restored.exists())
        self.assertIn("UNDO_DIR=\n", output)

    def test_a_completed_installation_keeps_its_changes(self):
        shared, made = self.temp / "shared", self.temp / "made"
        shared.mkdir()
        script = f"""
note_created_directories "{made}"; mkdir "{made}"
snapshot_access_rules "{shared}"; note_zfs_acl_setting tank/shared
"""
        output, calls = self.install(script, status=0)
        self.assertTrue(made.is_dir())
        self.assertFalse([call for call in calls if " restore " in call or call.startswith(("zfs set", "zfs inherit"))])
        self.assertFalse(self.restored.exists())
        self.assertEqual(list(Path("/var/tmp").glob(f"proxmenux-oci-host-{VMID}.*")), [])

    def test_a_kept_container_keeps_its_changes_and_says_how_to_remove_it(self):
        made = self.temp / "made"
        script = f'note_created_directories "{made}"; mkdir "{made}"; PRESERVE_FAILED_CT=1'
        output, calls = self.install(script)
        self.assertTrue(made.is_dir())
        self.assertFalse([call for call in calls if call.startswith("pct destroy")])
        self.assertIn("To remove it, select it in Manage installed OCI applications and choose Remove.", output)

    def test_an_interrupted_late_check_keeps_the_record_of_a_complete_installation(self):
        output, calls = self.install("", status=130, pct_config_exists=True, complete=1, instance=OWNER)
        self.assertFalse([call for call in calls if "oci_instances.py" in call and f" failed {VMID}" in call])
        self.assertFalse([call for call in calls if call.startswith("pct destroy")])
        output, calls = self.install("", status=130, pct_config_exists=True, instance=OWNER)
        self.assertIn(f"python3 /engine/oci_instances.py --root /usr/local/share/proxmenux/oci/instances "
                      f"failed {VMID} --instance {OWNER}", calls)

    def test_an_update_records_nothing(self):
        shared, made = self.temp / "shared", self.temp / "made"
        shared.mkdir()
        script = f"""
note_created_directories "{made}"; snapshot_access_rules "{shared}"; note_zfs_acl_setting tank/shared
echo "COUNTS=${{#CREATED_HOST_DIRECTORIES[@]}}${{#ACL_SNAPSHOTS[@]}}${{#ZFS_ACL_SETTINGS[@]}}"
"""
        output, calls = self.install(script, transaction="/journal")
        self.assertIn("COUNTS=000", output)
        self.assertFalse([call for call in calls if call.startswith(("getfacl", "zfs get"))])

    def test_the_installer_records_its_changes_where_it_makes_them(self):
        grant = function("grant_shared_access")
        self.assertLess(grant.index("snapshot_access_rules"), grant.index("zfs set acltype=posixacl"))
        self.assertLess(grant.index("note_zfs_acl_setting"), grant.index("zfs set acltype=posixacl"))
        self.assertLess(grant.index("snapshot_access_rules"), grant.index("setfacl -R"))
        created = INSTALLER.index('oci_create_directory "$SOURCE" "$MOUNT_BIND_UID"')
        self.assertIn('note_created_directories "$SOURCE"', INSTALLER[created - 220:created])


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class LateFailuresKeepTheInstallation(unittest.TestCase):
    def test_a_host_firewall_rule_that_cannot_be_read_only_warns(self):
        body = STUBS + function("apply_host_monitor_firewall") + """
set -u
HOST_FIREWALL_ENABLED=1 HOST_FIREWALL_SOURCE=192.0.2.0/24 HOST_FIREWALL_PORT=61208 INSTANCE_ID=x
pvesh() { echo "pvesh $*" >&2; [[ $1 != get ]] || return 1; }
apply_host_monitor_firewall; echo "status=$?"
"""
        result = run_bash(body)
        self.assertIn("WARN Could not add the confirmed host firewall rule", result.stdout)
        self.assertIn("status=0", result.stdout)
        self.assertNotIn("DIE", result.stdout)
        self.assertNotIn("pvesh create", result.stderr)

    def test_the_rule_is_added_on_this_node_whatever_its_hostname(self):
        body = STUBS + function("apply_host_monitor_firewall") + """
HOST_FIREWALL_ENABLED=1 HOST_FIREWALL_SOURCE=192.0.2.0/24 HOST_FIREWALL_PORT=61208 INSTANCE_ID=x
hostname() { echo pve.example.lan; }
pvesh() { echo "pvesh $1 $2" >&2; [[ $1 != get ]] || echo '[{"type":"in","action":"ACCEPT"}]'; }
apply_host_monitor_firewall; echo "status=$?"
"""
        result = run_bash(body)
        self.assertIn("pvesh get /nodes/localhost/firewall/rules", result.stderr)
        self.assertIn("pvesh create /nodes/localhost/firewall/rules", result.stderr)
        self.assertIn("status=0", result.stdout)

    def test_device_permissions_found_missing_once_complete_only_warn(self):
        for running, expected in (("return 0", "The image did not grant the application user access"),
                                  ("return 1", "The container stopped before the GPU permissions were verified")):
            with self.subTest(running=running), tempfile.NamedTemporaryFile("w", suffix=".json") as plan:
                json.dump({"device_permissions": {"strategy": "linuxserver-native-init"}}, plan)
                plan.flush()
                body = STUBS + function("check_native_device_permissions") + f"""
DEPLOYMENT_FILE={plan.name} VMID=150 RESOLVED_CHARACTER_DEVICES=(/dev/dri/renderD128)
container_is_running() {{ {running}; }}
pct() {{ return 1; }}
check_native_device_permissions; echo "status=$?"
"""
                if not shutil.which("jq"):
                    self.skipTest("needs jq")
                result = run_bash(body)
                self.assertIn(f"WARN {expected}", result.stdout)
                self.assertIn("status=0", result.stdout)
                self.assertNotIn("DIE", result.stdout)

    def test_the_installation_is_complete_before_its_late_checks(self):
        tail = INSTALLER[INSTALLER.index("\napply_host_monitor_firewall\n"):]
        self.assertLess(tail.index("INSTALL_COMPLETE=1"), tail.index("check_native_device_permissions"))
        # Its record says so before the check that can wait for minutes.
        self.assertLess(tail.index('oci_instances.py" complete'), tail.index("check_native_device_permissions"))
        self.assertNotIn("die ", function("check_native_device_permissions"))
        self.assertNotIn("die ", function("apply_host_monitor_firewall"))


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class SlowFirstStartKeepsItsContainer(unittest.TestCase):
    def ready_failed(self, timed_out, running, stack=False, stopped=0):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as plan:
            json.dump({"stack_managed": stack}, plan)
            plan.flush()
            body = STUBS + function("ready_failed") + f"""
DEPLOYMENT_FILE={plan.name} PRESERVE_FAILED_CT=0 READY_TIMED_OUT={timed_out} READY_STOPPED={stopped}
READY_ERROR="The application did not respond in time:"
die_container_stopped() {{ echo "STOPPED PRESERVE=$PRESERVE_FAILED_CT"; exit 1; }}
container_is_running() {{ {'return 0' if running else 'return 1'}; }}
ready_failed
"""
            return run_bash(body).stdout

    def test_a_running_application_past_its_check_keeps_its_container(self):
        self.assertIn("DIE The application did not respond in time: PRESERVE=1", self.ready_failed(1, True))

    def test_a_stopped_or_stack_container_is_still_rolled_back(self):
        self.assertIn("PRESERVE=0", self.ready_failed(1, False))
        self.assertIn("PRESERVE=0", self.ready_failed(1, True, stack=True))
        self.assertIn("PRESERVE=0", self.ready_failed(0, True))
        self.assertIn("STOPPED PRESERVE=0", self.ready_failed(0, True, stopped=1))

    def test_the_check_says_when_it_ran_out_of_time(self):
        body = STUBS + function("startup_healthcheck") + """
msg_progress() { :; }; oci_uncaught_output() { :; }; sleep() { SECONDS=$((SECONDS + $1)); }
HC_TIMEOUT=4 HC_STABILITY=0 HC_URL=http://x/ RUNTIME_CONSOLE_LOG= VMID=150 READY_TIMED_OUT=0
container_is_running() { return 0; }; healthcheck_probe() { return 1; }
startup_healthcheck; echo "status=$? timed_out=$READY_TIMED_OUT"
container_is_running() { return 1; }
startup_healthcheck; echo "status=$? timed_out=$READY_TIMED_OUT"
"""
        lines = run_bash(body).stdout.splitlines()
        self.assertEqual([line for line in lines if line.startswith("status=")],
                         ["status=1 timed_out=1", "status=1 timed_out=0"])


class FakeUI:
    def __init__(self, choice="remove", unattended=False):
        self.choice, self.unattended = choice, unattended
        self.messages, self.choices = [], []

    def choose(self, text, options, default=None, title=None):
        self.choices.append((text, [tag for tag, _ in options]))
        return self.choice

    def message(self, text, title=None):
        self.messages.append(text)


class IncompleteInstallationCanBeRemoved(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.live = f"hostname: app\ndescription: proxmenux-instance={OWNER}\n".encode()
        for item in (patch.object(instances, "ROOT", self.root),
                     patch.object(management, "carry_records", return_value={150: "current"}),
                     patch.object(management, "_selected_configuration", side_effect=lambda vmid: self.live)):
            item.start()
            self.addCleanup(item.stop)

    def manage(self, status, ui, action=None, runner=None):
        (self.root / "150").mkdir(exist_ok=True)
        (self.root / "150" / "oci-compose.json").write_text(json.dumps({
            "schema_version": 1, "vmid": 150, "installation_id": OWNER, "status": status,
            "deployment": {}, "template": {}, "observed": None}))
        row = {"vmid": 150, "pending": False, "stack_pending": False}
        with patch.object(management, "_remove", return_value=True) as remove:
            result = management.manage_instance(ROOT, ui, row, action=action, runner=runner)
        return result, remove

    def test_a_failed_or_interrupted_installation_offers_its_removal(self):
        for status in ("failed", "installing"):
            with self.subTest(status=status):
                ui = FakeUI()
                result, remove = self.manage(status, ui)
                self.assertTrue(result)
                remove.assert_called_once_with(ROOT, ui, 150)
                self.assertEqual(ui.choices[0][1], ["remove"])

    def test_the_monitor_removes_it_directly(self):
        ui = FakeUI()
        result, remove = self.manage("failed", ui, action="remove")
        self.assertTrue(result)
        remove.assert_called_once()
        self.assertEqual(ui.choices, [])

    def test_nothing_else_runs_on_it_and_nobody_removes_it_unattended(self):
        for kwargs in ({"action": "update"}, {"action": "modify"}, {"runner": lambda *args: True}):
            with self.subTest(kwargs=kwargs):
                ui = FakeUI()
                result, remove = self.manage("failed", ui, **kwargs)
                self.assertFalse(result)
                remove.assert_not_called()
        ui = FakeUI(unattended=True)
        result, remove = self.manage("failed", ui, action="remove")
        self.assertFalse(result)
        remove.assert_not_called()

    def test_declining_removes_nothing(self):
        ui = FakeUI(choice=None)
        result, remove = self.manage("failed", ui)
        self.assertFalse(result)
        remove.assert_not_called()


if __name__ == "__main__":
    unittest.main()
