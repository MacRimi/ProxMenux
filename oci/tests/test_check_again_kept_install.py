"""An installation kept when its start check ran out of time can be checked
again: the installer saved its inputs and what its start learned, and a check
that finds the application answering finishes the installation as the
installation would have, from its start check on. One that still finds no
answer keeps the container and both choices. Only a person checks again."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

from proxmenux_oci import management  # noqa: E402
import oci_instances as instances  # noqa: E402

INSTALLER = (ROOT / "remote" / "install_oci.sh").read_text()
INSTALLATION = "0f8e7d6c-5b4a-4321-9876-0123456789ab"
VMID = 98761
# The container as the installation created it, and as Proxmox shows it once
# the person raised its memory while it was kept.
CREATED = (f"arch: amd64\ncores: 2\ndescription: <!-- proxmenux-instance={INSTALLATION} -->\n"
           "hostname: app\nmemory: 512\nrootfs: local-lvm:vm-98761-disk-0,size=8G\n").encode()
RAISED = CREATED.replace(b"memory: 512", b"memory: 2048").replace(b"arch: amd64\n", b"arch: amd64\nlock: mounted\n")


def function(name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S).group(0)


class Registry(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "instances"
        self.files = Path(folder.name)
        self.record(status="failed")
        (self.files / "template.json").write_text(json.dumps({"id": "app"}))
        (self.files / "deployment.json").write_text(json.dumps({"vmid": VMID}))

    def record(self, **values):
        value = {"schema_version": 1, "vmid": VMID, "installation_id": INSTALLATION, "status": "failed",
                 "template": {"id": "app"}, "deployment": {"vmid": VMID}, "observed": None}
        value.update(values)
        instances.write(instances.location(self.root, VMID), value)

    def keep(self, image=None, config=None, **state):
        saved = {"installation_id": INSTALLATION, "archive": "/cache/app.tar", "digest": "sha256:" + "a" * 64,
                 "watchdog": True}
        saved.update(state)
        read_image = (patch.object(instances, "image_from_archive", side_effect=image) if image
                      else patch.object(instances, "image_from_archive",
                                        return_value={"manifest_digest": "sha256:" + "b" * 64}))
        with read_image, patch.object(instances, "command", return_value=config or CREATED):
            instances.keep_resume(self.root, VMID, INSTALLATION, saved, self.files / "template.json",
                                  self.files / "deployment.json")

    def saved(self):
        return json.loads((instances.resume_directory(self.root, VMID) / "state.json").read_text())

    def test_a_kept_installation_saves_its_inputs_and_the_image_it_read(self):
        self.keep()
        directory = instances.resume_state(self.root, VMID)
        self.assertEqual(directory, instances.resume_directory(self.root, VMID))
        saved = json.loads((directory / "state.json").read_text())
        self.assertEqual(saved["image"], {"manifest_digest": "sha256:" + "b" * 64})
        self.assertEqual(json.loads((directory / "deployment.json").read_text()), {"vmid": VMID})
        self.assertEqual(oct(directory.stat().st_mode & 0o777), "0o700")

    def test_only_the_failed_installation_it_belongs_to_can_be_checked_again(self):
        with self.assertRaises(ValueError):
            instances.keep_resume(self.root, VMID, "another", {"installation_id": "another"},
                                  self.files / "template.json", self.files / "deployment.json")
        self.keep()
        self.assertIsNone(instances.resume_state(self.root, VMID, "another"))
        self.record(status="installed")
        self.assertIsNone(instances.resume_state(self.root, VMID))
        self.record(status="failed", installation_id="1f8e7d6c-5b4a-4321-9876-0123456789ab")
        self.assertIsNone(instances.resume_state(self.root, VMID))

    def test_finishing_it_uses_the_saved_image_and_forgets_the_saved_state(self):
        self.keep()
        observed = {"config": "", "image": {"manifest_digest": "sha256:" + "b" * 64}}
        with patch.object(instances, "observe", return_value=observed) as observe:
            instances.finish(self.root, VMID, "/cache/app.tar", "sha256:" + "a" * 64)
        self.assertEqual(observe.call_args.args[4], {"manifest_digest": "sha256:" + "b" * 64})
        value = instances.read(self.root, VMID)
        self.assertEqual(value["status"], "installed")
        self.assertNotIn("failed_at", value)
        self.assertFalse(instances.resume_directory(self.root, VMID).exists())

    def test_a_check_that_fails_again_keeps_the_image_saved_first(self):
        self.keep()
        # The cache removed the archive before the check that failed again.
        self.keep(image=OSError("gone"))
        self.assertEqual(self.saved()["image"], {"manifest_digest": "sha256:" + "b" * 64})
        self.assertEqual(self.saved()["config"], CREATED.decode())

    def test_settings_changed_in_proxmox_while_kept_stay_changes_made_in_proxmox(self):
        self.keep()
        with patch.object(instances, "command", return_value=RAISED):
            self.assertEqual(instances.resume_changes(self.root, VMID, INSTALLATION), ["memory"])
        self.assertEqual(self.saved()["changed_in_proxmox"], ["memory"])
        # A check that fails again keeps what the installation created, with
        # what the check itself changed.
        wrapped = RAISED.replace(b"hostname: app\n", b"entrypoint: /init\nhostname: app\n")
        self.keep(config=wrapped)
        created = self.saved()["config"]
        self.assertIn("memory: 512", created)
        self.assertIn("entrypoint: /init", created)
        with patch.object(instances, "command", return_value=wrapped):
            self.assertEqual(instances.resume_changes(self.root, VMID, INSTALLATION), ["memory"])
        observed = {"config": wrapped.decode(), "config_sha256": instances.sha(wrapped), "api_config_sha256": "x",
                    "image": {}}
        with patch.object(instances, "observe", return_value=dict(observed)):
            instances.finish(self.root, VMID, "/cache/app.tar", "sha256:" + "a" * 64)
        recorded = instances.read(self.root, VMID)["observed"]
        self.assertIn("memory: 512", recorded["config"])
        self.assertIn("entrypoint: /init", recorded["config"])
        self.assertIn(f"proxmenux-instance={INSTALLATION}", recorded["config"])
        self.assertEqual(recorded["config_sha256"], instances.sha(recorded["config"].encode()))
        self.assertNotIn("api_config_sha256", recorded)
        self.assertEqual(instances.settings_changed(recorded["config"], wrapped), ["memory"])

    def test_nothing_changed_in_proxmox_records_the_container_as_it_is(self):
        self.keep()
        with patch.object(instances, "command", return_value=CREATED.replace(b"arch: amd64\n", b"arch: amd64\nparent: s1\n")):
            self.assertEqual(instances.resume_changes(self.root, VMID, INSTALLATION), [])
        observed = {"config": CREATED.decode(), "config_sha256": instances.sha(CREATED), "image": {}}
        with patch.object(instances, "observe", return_value=dict(observed)):
            instances.finish(self.root, VMID, "/cache/app.tar", "sha256:" + "a" * 64)
        self.assertEqual(instances.read(self.root, VMID)["observed"], observed)

    def test_a_retired_record_takes_its_saved_state_with_it(self):
        self.keep()
        instances.retire(self.root, VMID, instances.read(self.root, VMID))
        self.assertFalse(instances.resume_directory(self.root, VMID).exists())

    def test_a_record_swept_once_its_container_is_gone_takes_its_saved_state_with_it(self):
        # The saved state holds the credentials and environment values.
        self.keep()
        decisions = instances.reconcile(self.root, [], {})
        self.assertEqual([(row["vmid"], row["action"]) for row in decisions], [(VMID, "delete")])
        self.assertFalse(instances.location(self.root, VMID).exists())
        self.assertFalse(instances.resume_directory(self.root, VMID).exists())
        self.assertFalse(instances.location(self.root, VMID).parent.exists())

    def test_a_removal_that_keeps_a_work_backup_drops_the_saved_state(self):
        source = (ROOT / "remote" / "oci_remove.py").read_text()
        kept = source[source.index("if work_backup.forget(root, member) is False:"):]
        kept = kept[:kept.index("continue")]
        self.assertLess(kept.index("instances.discard_resume(root, member)"),
                        kept.index("instances.location(root, member).unlink(missing_ok=True)"))


class Menu(unittest.TestCase):
    def setUp(self):
        self.ui = Mock(unattended=False)
        self.ui.choose.return_value = None

    def manage(self, resumable, action=None, runner=None, ui=None):
        with patch.object(instances, "resume_state", return_value=Path("/saved") if resumable else None), \
                patch.object(management, "_check_again", return_value=True) as check, \
                patch.object(management, "_remove", return_value=True) as remove:
            result = management._manage_incomplete(ROOT, ui or self.ui, {"vmid": VMID}, action, runner)
        return result, check, remove

    def test_a_kept_installation_offers_check_again_before_remove(self):
        self.manage(True)
        options = self.ui.choose.call_args.args[1]
        self.assertEqual([key for key, _ in options], ["check", "remove"])
        self.manage(False)
        self.assertEqual([key for key, _ in self.ui.choose.call_args.args[1]], ["remove"])

    def test_check_again_runs_only_for_a_person(self):
        result, check, _ = self.manage(True, "check")
        self.assertTrue(result)
        check.assert_called_once()
        unattended = Mock(unattended=True)
        result, check, remove = self.manage(True, "check", ui=unattended)
        self.assertFalse(result)
        check.assert_not_called()
        remove.assert_not_called()
        result, check, _ = self.manage(True, "check", runner=Mock())
        check.assert_not_called()

    def test_one_that_cannot_be_checked_again_says_so(self):
        result, check, _ = self.manage(False, "check")
        self.assertFalse(result)
        check.assert_not_called()
        self.ui.message.assert_called_once()

    def test_a_complete_installation_is_never_checked_again(self):
        row = {"vmid": VMID, "reason": "matched", "stack": None, "pending": False, "status": "installed"}
        modules = {"oci_work_backup": types.SimpleNamespace(unreleased=lambda *_: []),
                   "oci_instances": types.SimpleNamespace(ROOT=Path("/inert"))}
        with patch.dict(sys.modules, modules), \
                patch.object(management, "carry_records", return_value={VMID: "current"}), \
                patch.object(management, "check_selected", side_effect=lambda _project, selected: selected), \
                patch.object(management, "_run_lifecycle") as run, \
                patch.object(management, "_manage_incomplete") as incomplete:
            self.assertFalse(management.manage_instance(ROOT, self.ui, row, action="check"))
            self.assertFalse(management.manage_instance(ROOT, self.ui, dict(row, stack=True, status="failed"),
                                                        action="check"))
        run.assert_not_called()
        incomplete.assert_not_called()

    def test_the_monitor_and_the_command_line_accept_check(self):
        from proxmenux_oci import cli
        args = cli.build_parser().parse_args(["manage", "101", "--action", "check"])
        self.assertEqual(args.action, "check")
        wrapper = (ROOT.parent / "scripts/oci/manage_instance.sh").read_text()
        self.assertIn('${ACTION:-} != "check"', wrapper)


class CheckAgain(Registry):
    def setUp(self):
        super().setUp()
        self.keep()
        self.ui = Mock(unattended=False)
        self.ui.review.return_value = True
        self.seen = {}

    def run_check(self, result=None, error=None):
        from proxmenux_oci import installer, cli, console

        def stream(command):
            self.seen.update(command=command, resume=os.environ.get("PROXMENUX_OCI_RESUME"))
            if error:
                raise error
            return result

        patches = [patch.object(instances, "ROOT", self.root),
                   patch.object(installer, "_stream_process", side_effect=stream),
                   patch.object(management, "carry_records"),
                   patch.object(management.subprocess, "run"),
                   patch.object(management.images, "offer_removal", return_value=(False, None)),
                   patch.object(cli, "_print_installation_summary"),
                   patch.object(management, "set_watchdog", return_value=True),
                   patch.object(console, "show_logo"), patch.object(console, "msg_title"),
                   patch.object(console, "msg_ok"), patch.object(console, "msg_warn"),
                   patch.object(console, "wait_for_enter")]
        with contextlib.ExitStack() as stack:
            mocks = [stack.enter_context(item) for item in patches]
            outcome = management._check_again(ROOT, self.ui, VMID)
        return outcome, dict(zip(("root", "stream", "carry", "run", "offer", "summary", "watchdog"), mocks))

    def test_an_answering_application_finishes_its_installation(self):
        outcome, mocks = self.run_check(result={"vmid": VMID, "urls": []})
        self.assertTrue(outcome)
        directory = instances.resume_directory(self.root, VMID)
        self.assertEqual(self.seen["command"], ["bash", str(ROOT / "remote/install_oci.sh"),
                                                str(directory / "template.json"),
                                                str(directory / "deployment.json"), "0"])
        self.assertEqual(self.seen["resume"], str(directory / "state.json"))
        self.assertNotIn("PROXMENUX_OCI_RESUME", os.environ)
        mocks["carry"].assert_called_once()
        mocks["summary"].assert_called_once()
        mocks["watchdog"].assert_called_once_with(ROOT, [VMID], True)

    def test_one_that_still_does_not_answer_keeps_its_container_and_its_choices(self):
        from proxmenux_oci.installer import InstallError
        outcome, mocks = self.run_check(error=InstallError("ended with exit code 1"))
        self.assertFalse(outcome)
        mocks["carry"].assert_not_called()
        mocks["watchdog"].assert_not_called()
        self.assertIsNotNone(instances.resume_state(self.root, VMID))

    def test_nothing_runs_when_the_person_declines(self):
        self.ui.review.return_value = False
        outcome, mocks = self.run_check(result={"vmid": VMID})
        self.assertIs(outcome, management.CANCELLED)
        mocks["stream"].assert_not_called()


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class Installer(unittest.TestCase):
    STUBS = """
stop_spinner() { :; }; stop_image_download() { :; }; cleanup_volume_seed_staging() { :; }
cleanup_runtime_console_log() { :; }; oci_log() { :; }; undo_host_changes() { :; }; discard_host_undo() { :; }
cleanup_canonical_inputs() { echo "CLEANED"; }
msg_info() { :; }; msg_ok() { :; }; msg_warn() { echo "WARN $*"; }; msg_info2() { echo "INFO $*"; }
translate() { printf '%s' "$1"; }; oci_quiet() { "$@"; }
pct() { echo "pct $*" >>"$CALLS"; }
"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        (self.temp / "deployment.json").write_text("{}")
        (self.temp / "template.json").write_text("{}")

    def kept(self, readiness, preserve=1):
        python = self.temp / "python3"
        python.write_text(f"#!/bin/sh\necho \"python3 $*\" >>{self.temp}/calls\n"
                          f"case \"$*\" in *keep-resume*) cat >{self.temp}/state.json ;; esac\n")
        python.chmod(0o755)
        body = (self.STUBS + function("save_resume_state") + function("cleanup_failed_install") + f"""
set -u
CALLS={self.temp}/calls PATH="{self.temp}:$PATH"
VMID={VMID} SCRIPT_DIR=/engine CT_CREATED=1 INSTALL_COMPLETE=0 PRESERVE_FAILED_CT={preserve}
READINESS_STAGE={readiness} SYSCTL_INCLUDE= SECCOMP_PROFILE_FILE= INSTANCE_ID={INSTALLATION}
RUNTIME_CONSOLE_LOG=/log/{VMID}.console.log OCI_LOG= PROXMENUX_OCI_TRANSACTION= HOST_UNDO_DIR=
TEMPLATE_FILE={self.temp}/template.json DEPLOYMENT_FILE={self.temp}/deployment.json
ARCHIVE_PATH=/cache/app.tar DIGEST=sha256:abc CREATED= IMAGE_VERSION=1.0 HALT_RELAY_STATE=wrapped
CREDENTIALS='[{{"label":"admin","password":"x"}}]' PASSWORD_STATE=retrieved OWN_ADDRESS=10.0.0.5
RESOLVED_CHARACTER_DEVICES=(/dev/dri/renderD128) PROXMENUX_OCI_WATCHDOG_REQUESTED=1
(exit 1); cleanup_failed_install || true
""")
        result = subprocess.run(["bash", "-c", body], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.temp / "calls").read_text() if (self.temp / "calls").exists() else ""
        return result.stdout, calls

    def test_a_container_kept_at_its_start_check_saves_what_a_check_again_needs(self):
        output, calls = self.kept(readiness=1)
        self.assertIn(f"keep-resume {VMID} --instance {INSTALLATION}", calls)
        saved = json.loads((self.temp / "state.json").read_text())
        self.assertEqual(saved["halt_relay"], "wrapped")
        self.assertEqual(saved["character_devices"], ["/dev/dri/renderD128"])
        self.assertIs(saved["watchdog"], True)
        self.assertEqual(saved["own_address"], "10.0.0.5")
        self.assertIn("choose Check again", output)
        # The inputs are removed once they are saved.
        self.assertLess(output.index("choose Check again"), output.index("CLEANED"))
        self.assertNotIn("pct destroy", calls)

    def test_one_kept_before_its_start_check_cannot_be_checked_again(self):
        output, calls = self.kept(readiness=0)
        self.assertNotIn("keep-resume", calls)
        self.assertNotIn("Check again", output)
        self.assertIn("choose Remove", output)

    def test_the_check_again_never_removes_the_container_and_skips_the_creation(self):
        resume = INSTALLER.index('if [[ -n $RESUME_STATE ]]; then\n  # The kept container is never removed')
        self.assertIn("  CT_CREATED=1\n  PRESERVE_FAILED_CT=1\n  resume_inputs\nelse", INSTALLER[resume:resume + 200])
        # Nothing can fail between them and the start check without the trap keeping it.
        self.assertLess(INSTALLER.index("trap cleanup_failed_install EXIT"), resume)
        start = INSTALLER.index("if [[ -n $RESUME_STATE ]]; then\n  resume_start\nelse")
        readiness = INSTALLER.index("READINESS_STAGE=1\nif [[ $START_AFTER == 1 && $HAS_STARTUP_HEALTHCHECK == 1 ]]")
        for creation in ('msg_info "$(translate "Creating the container...")"', "download_and_verify_archive \"$attempt\"",
                         "POST_START_CONFIGURATION_COUNT=$("):
            self.assertLess(start, INSTALLER.index(creation))
            self.assertLess(INSTALLER.index(creation), readiness)
        self.assertIn('[[ -n $RESUME_STATE ]] || ! vmid_taken "$VMID" || die', INSTALLER)
        # What follows the start check runs as it does for any installation.
        tail = INSTALLER[readiness:]
        for step in ("settle_halt_relay\n", "apply_host_monitor_firewall\n", 'oci_instances.py" complete "$VMID"',
                     "HAOS_URLS=$(python3"):
            self.assertIn(step, tail)

    def test_a_kept_host_monitor_listening_on_its_port_can_be_checked_again(self):
        deployment = self.temp / "deployment.json"
        deployment.write_text(json.dumps({"host_monitor": "glances",
                                          "security": {"unprivileged": False, "privileged_acknowledged": True}}))
        (self.temp / "template.json").write_text(json.dumps({"proxmox": {"installer_profile": {"host_monitor": "glances"}}}))
        for name, text in (("ip", "echo '2: vmbr0 inet 192.0.2.10/24 brd 192.0.2.255 scope global vmbr0'"),
                           ("ss", "echo 'LISTEN 0 4096 0.0.0.0:61208 0.0.0.0:*'")):
            (self.temp / name).write_text(f"#!/bin/sh\n{text}\n")
            (self.temp / name).chmod(0o755)

        def check(resume):
            body = ("die() { echo \"DIE $*\"; exit 1; }\nrequire_command() { :; }\ntranslate() { printf '%s' \"$1\"; }\n"
                    + function("validate_host_monitor") + f"""
PATH="{self.temp}:$PATH" DEPLOYMENT_FILE={deployment} TEMPLATE_FILE={self.temp}/template.json
APP_ID=image-glances IMAGE_REF=nicolargo/glances:latest IPV4=host MAC_ADDRESS= GATEWAY= BRIDGE=vmbr0 DRY_RUN=0
RESUME_STATE={resume}
validate_host_monitor && echo PASSED
""")
            return subprocess.run(["bash", "-c", body], capture_output=True, text=True).stdout

        self.assertIn("DIE The host port is already in use: 61208", check(""))
        self.assertIn("PASSED", check("/saved/state.json"))

    def test_a_check_again_that_cannot_complete_the_record_is_a_failed_check(self):
        complete = INSTALLER[INSTALLER.index('oci_instances.py" complete "$VMID"'):]
        failure = complete[:complete.index("Container installed, but without a verifiable record")]
        self.assertIn("if [[ -n $RESUME_STATE ]]; then", failure)
        self.assertIn("INSTALL_COMPLETE=0\n    die ", failure)

    def test_the_saved_state_is_read_back(self):
        saved = self.temp / "saved.json"
        saved.write_text(json.dumps({"installation_id": INSTALLATION, "archive": "/cache/app.tar",
                                     "digest": "sha256:abc", "halt_relay": "unwrapped", "credentials": [],
                                     "own_address": "10.0.0.7", "console_log": "/log/c.log", "watchdog": True,
                                     "character_devices": ["/dev/a", "/dev/b"]}))
        python = self.temp / "python3"
        python.write_text("#!/bin/sh\nexit 0\n")
        python.chmod(0o755)
        body = (self.STUBS + "die() { echo \"DIE $*\"; exit 1; }\n" + function("resume_inputs") + f"""
set -u
PATH="{self.temp}:$PATH" CALLS=/dev/null VMID={VMID} SCRIPT_DIR=/engine INSTANCE_ROOT=/inert OCI_LOG=
RESUME_STATE={saved} TEMPLATE_FILE={self.temp}/template.json DEPLOYMENT_FILE={self.temp}/deployment.json
resume_inputs
echo "$INSTANCE_ID|$ARCHIVE_PATH|$HALT_RELAY_STATE|$OWN_ADDRESS|${{RESOLVED_CHARACTER_DEVICES[*]}}|$PROXMENUX_OCI_WATCHDOG_REQUESTED"
rm -rf -- "$CANONICAL_INPUT_DIR"
""")
        result = subprocess.run(["bash", "-c", body], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(result.stdout.strip().splitlines()[-1],
                         f"{INSTALLATION}|/cache/app.tar|unwrapped|10.0.0.7|/dev/a /dev/b|1")


if __name__ == "__main__":
    unittest.main()
