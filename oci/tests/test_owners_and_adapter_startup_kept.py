"""A rebuild keeps who owns the data and how a stack member starts: a reused
volume and a ZFS clone keep their owners, access granted already leaves the
datasets as they are, and arguments the user added to the startup of a member
of a dedicated stack go to the new container."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src"), str(Path(__file__).resolve().parent)]

import oci_instance_transaction as transaction  # noqa: E402
import oci_stack_replay as replay  # noqa: E402

INSTALLER = ROOT / "remote" / "install_oci.sh"
DEPLOYMENT = {"security": {"unprivileged": True}, "environment": [],
              "mounts": [{"type": "managed-volume", "container_path": "/data", "backup": True}]}
TEMPLATE = {"proxmox": {"installer_profile": {"volume_preparations": [
    {"container_path": "/data", "owner_strategy": "mapped-application-user"}]}}}


class ReusedVolumesKeepTheirOwner(unittest.TestCase):
    def test_a_preparation_skips_the_owner_and_mode_of_a_reused_volume(self):
        script = INSTALLER.read_text()
        loop = script[script.index("while IFS= read -r encoded; do\n      [[ -n $encoded ]] || continue\n      item=$(printf '%s' \"$encoded\" | base64 -d)\n      target="):
                      script.index(".proxmox.installer_profile.volume_preparations[]? | @base64")]
        reused = loop.index("is_reused_managed_mount")
        self.assertLess(reused, loop.index('case "$owner_strategy" in'))
        self.assertLess(reused, loop.index('chmod "$preparation_mode"'))
        # The volume that holds the path decides, as for read-only volumes.
        self.assertIn("sort_by(.container_path | length) | last | .container_path // empty", loop)

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
    def test_only_the_volumes_the_operation_takes_over_count_as_reused(self):
        script = INSTALLER.read_text()
        function = re.search(r"^is_reused_managed_mount\(\) \{\n.*?^\}\n", script, re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as folder:
            deployment = Path(folder, "deployment.json")
            deployment.write_text('{"transaction_reuse_mounts": [{"container_path": "/data", "key": "mp0"}]}')

            def reused(path, transaction_file="journal"):
                env = dict(os.environ, DEPLOYMENT_FILE=str(deployment), PROXMENUX_OCI_TRANSACTION=transaction_file)
                return subprocess.run(["bash", "-c", function + f'is_reused_managed_mount "{path}"'],
                                      env=env).returncode == 0

            self.assertTrue(reused("/data"))
            self.assertFalse(reused("/config"))
            self.assertFalse(reused(""))
            # A first installation reuses nothing.
            self.assertFalse(reused("/data", ""))


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
class AReusedVolumeFollowsANewApplicationUser(unittest.TestCase):
    def owned(self, previous, owner, current="1000:1000", unprivileged="1"):
        script = INSTALLER.read_text()
        function = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", script, re.M | re.S).group(0)
                           for name in ("previous_application_host_ids", "owned_by_previous_application_user"))
        uid, gid = current.split(":")
        with tempfile.TemporaryDirectory() as folder:
            deployment = Path(folder, "deployment.json")
            deployment.write_text(json.dumps({} if previous is None else {"transaction_application_ids": previous}))
            stub = f"stat() {{ echo {owner}; }}\n"
            return subprocess.run(["bash", "-c", stub + function + "owned_by_previous_application_user /x"],
                                  env=dict(os.environ, DEPLOYMENT_FILE=str(deployment), CONTAINER_PUID=uid,
                                           CONTAINER_PGID=gid, UNPRIVILEGED_FLAG=unprivileged)).returncode == 0

    def test_only_a_root_still_owned_by_the_previous_user_follows(self):
        # PUID changed from 1000 to 1001 in Modify.
        self.assertTrue(self.owned([1000, 1000], "101000:101000", "1001:1001"))
        self.assertTrue(self.owned([1000, 1000], "1000:1000", "1001:1001", unprivileged="0"))
        # An owner set by hand stays.
        self.assertFalse(self.owned([1000, 1000], "100033:100033", "1001:1001"))
        # The same user, or a previous one that cannot be told, changes nothing.
        self.assertFalse(self.owned([1000, 1000], "101000:101000"))
        self.assertFalse(self.owned(None, "101000:101000", "1001:1001"))

    def test_the_preparation_asks_it_only_for_the_application_user(self):
        script = INSTALLER.read_text()
        loop = script[script.index("Only an owner\n      # still the one of the previous application user follows a new one."):
                      script.index('case "$owner_strategy" in')]
        self.assertIn('[[ $owner_strategy == mapped-application-user ]] && owned_by_previous_application_user', loop)

    def follow(self, previous, current, unprivileged="0", mounts=(), link=False):
        """Run the follow over a small volume of files of this user, with chown
        and chgrp recorded instead of run. `mounts`: directories of the volume
        listed as mount points; `link`: the volume reached through a link."""
        script = INSTALLER.read_text()
        functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", script, re.M | re.S).group(0)
                            for name in ("previous_application_host_ids", "mount_points_below",
                                         "follow_previous_application_user"))
        uid, gid = current
        host = 100000 if unprivileged == "1" else 0
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        rootfs, bin_dir = base / "rootfs", base / "bin"
        volume = base / "elsewhere" if link else rootfs / "data"
        (volume / "cache").mkdir(parents=True)
        if link:
            rootfs.mkdir()
            (rootfs / "data").symlink_to(volume)
        (volume / "spoolman.db").write_text("data")
        (volume / "cache" / "item").write_text("data")
        (volume / "outside").symlink_to("/etc/hosts")
        mountinfo = base / "mountinfo"
        lines = ["22 1 0:21 / / rw - ext4 /dev/root rw", f"23 22 0:22 / {volume} rw - ext4 /dev/data rw"]
        for name in mounts:
            (volume / name).mkdir()
            (volume / name / "file").write_text("data")
            escaped = str(volume / name).replace("\\", "\\134").replace(" ", "\\040")
            lines.append(f"24 23 0:21 /srv {escaped} rw - ext4 /dev/root rw")
        mountinfo.write_text("\n".join(lines) + "\n")
        bin_dir.mkdir()
        calls = base / "calls"
        for tool in ("chown", "chgrp"):
            stub = bin_dir / tool
            stub.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{calls}"\n')
            stub.chmod(0o755)
        deployment = base / "deployment.json"
        deployment.write_text(json.dumps({"transaction_application_ids": previous}))
        done = subprocess.run(
            ["bash", "-c", 'set -Eeuo pipefail\noci_log() { echo "$*" >> "$LOG"; }\n' + functions
             + f'follow_previous_application_user "{rootfs}/data" /data'],
            env=dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", DEPLOYMENT_FILE=str(deployment),
                     LOG=str(base / "log"), CONTAINER_PUID=str(uid), CONTAINER_PGID=str(gid), MOUNTINFO=str(mountinfo),
                     UNPRIVILEGED_FLAG=unprivileged, HOST_BIND_UID=str(host + uid), HOST_BIND_GID=str(host + gid)),
            capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        log = base / "log"
        return (calls.read_text() if calls.exists() else ""), (log.read_text() if log.exists() else ""), volume

    def test_the_files_inside_the_volume_follow_too(self):
        # Spoolman: PUID 1000 -> 1001 left spoolman.db and its logs to the old user.
        me = (os.getuid(), os.getgid())
        calls, log, volume = self.follow(list(me), (me[0] + 1, me[1] + 1))
        changed = " ".join(calls.split())
        for entry in (volume, volume / "spoolman.db", volume / "cache", volume / "cache" / "item",
                      volume / "outside"):
            self.assertIn(f" {entry}", changed)
        # The link itself, never what it points to.
        self.assertNotIn("/etc/hosts", changed)
        self.assertTrue(all(line.startswith(("chown -h -- ", "chgrp -h -- ")) for line in calls.splitlines()))
        self.assertIn(f"chown -h -- {me[0] + 1} ", calls)
        self.assertIn(f"chgrp -h -- {me[1] + 1} ", calls)
        self.assertIn("The reused volume follows the new application user: /data (5 owners, 5 groups changed)", log)

    def test_only_what_changed_and_what_the_previous_user_owns_follows(self):
        me = (os.getuid(), os.getgid())
        # Only PGID changed: the owners stay.
        calls, log, _volume = self.follow(list(me), (me[0], me[1] + 1))
        self.assertNotIn("chown", calls)
        self.assertIn("(0 owners, 5 groups changed)", log)
        # Entries of another user stay as they are.
        calls, log, _volume = self.follow([me[0] + 7, me[1] + 7], (me[0] + 1, me[1] + 1))
        self.assertEqual(calls, "")
        self.assertIn("(0 owners, 0 groups changed)", log)

    def test_mounts_below_the_volume_are_not_entered(self):
        # A host directory bound below the volume from the same filesystem
        # keeps its device: -xdev alone would walk into it.
        me = (os.getuid(), os.getgid())
        calls, log, volume = self.follow(list(me), (me[0] + 1, me[1] + 1), mounts=("media", "my [x] media*"))
        for name in ("media", "my [x] media*"):
            self.assertNotIn(str(volume / name), calls)
        self.assertIn(f" {volume / 'spoolman.db'}", " ".join(calls.split()))
        self.assertIn("(5 owners, 5 groups changed)", log)

    def test_a_volume_reached_through_a_link_keeps_its_owner(self):
        me = (os.getuid(), os.getgid())
        calls, log, _volume = self.follow(list(me), (me[0] + 1, me[1] + 1), link=True)
        self.assertEqual(calls, "")
        self.assertIn("Keeping the owner of the reused volume: /data", log)

    def test_the_follow_stays_inside_the_volume(self):
        script = INSTALLER.read_text()
        function = re.search(r"^follow_previous_application_user\(\) \{\n.*?^\}\n", script, re.M | re.S).group(0)
        self.assertEqual(function.count("-xdev"), 2)
        self.assertNotIn(" -L ", function)
        self.assertNotIn("-follow", function)
        loop = script[script.index("Only an owner\n      # still the one of the previous application user follows a new one."):
                      script.index('case "$owner_strategy" in')]
        self.assertIn('owned_by_previous_application_user "${rootfs}${target}"; then\n'
                      '          follow_previous_application_user "${rootfs}${target}" "$target"', loop)

    def test_the_operation_passes_the_previous_user(self):
        record = {"deployment": {"environment": [{"name": "PUID", "value": "1000"}, {"name": "PGID", "value": "1000"}]},
                  "template": {}, "observed": {"config": "lxc.init.uid: 0\nlxc.init.gid: 0\n"}}
        self.assertEqual(transaction.previous_application_ids(record), [1000, 1000])
        record["observed"]["config"] = "lxc.init.uid: 0\nlxc.init.uid: 1\n"
        self.assertIsNone(transaction.previous_application_ids(record))
        source = (ROOT / "remote" / "oci_instance_transaction.py").read_text()
        self.assertIn("runtime_deployment['transaction_application_ids'] = previous_ids", source)


class AMemberStartupOfTheImageIsCheckedBeforeTheStackStops(unittest.TestCase):
    def setUp(self):
        from test_start_command_check import build
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = Path(self.tmp.name, "image.tar")
        build(self.archive, [[("usr/bin", "dir", ""), ("usr/bin/bash", "file", "")]])

    def member(self, command, entrypoint=("/sbin/docker-entrypoint.sh",)):
        return {"template": {"proxmox": {"installer_profile": {"runtime": {"compose_entrypoint": command}}}},
                "observed": {"image": {"defaults": {"Entrypoint": list(entrypoint), "Cmd": ["serve"]}}},
                "deployment": {"mounts": [{"container_path": "/data"}]}}

    def test_a_program_of_the_old_image_missing_in_the_new_one_is_refused(self):
        with self.assertRaises(ValueError) as refused:
            transaction.refuse_missing_member_start_file(
                self.member(["/sbin/docker-entrypoint.sh", "serve", "--debug"]), self.archive)
        self.assertIn("/sbin/docker-entrypoint.sh", str(refused.exception))

    def test_programs_the_adapter_provides_or_the_new_image_has_pass(self):
        for record in (self.member(["/usr/local/bin/app-postgres-lxc-start"]),
                       self.member(["/usr/bin/bash", "start"], entrypoint=("/usr/bin/bash",)),
                       self.member(["/data/run.sh"], entrypoint=("/data/run.sh",)),
                       self.member(["docker-entrypoint.sh", "serve"], entrypoint=("docker-entrypoint.sh",)),
                       {"template": {}, "observed": {}}):
            with self.subTest(record=record):
                transaction.refuse_missing_member_start_file(record, self.archive)

    def test_the_stack_checks_it_while_it_prepares_the_images(self):
        source = (ROOT / "remote" / "oci_stack_native.py").read_text()
        prepare = source[source.index("    def prepare(self, record, operation"):source.index("    def prepare_changed_stack")]
        self.assertIn("member_tx.refuse_missing_member_start_file(record, archive)", prepare)


class FastZfsRecoveryKeepsTheOwnersOfItsClones(unittest.TestCase):
    def cleanup(self, archive):
        with patch.object(transaction, "owned", return_value=b"arch: amd64\n"), patch.object(transaction, "run"), \
                patch.object(transaction.oci_mount_lock, "release"), \
                patch.object(transaction, "remove_empty_format_directories") as removed, \
                patch.object(transaction, "archived_volume_owners", return_value={}), \
                patch.object(transaction, "restore_volume_owners") as owners:
            transaction.cleanup_restored_format_dirs(900, DEPLOYMENT, "identity", TEMPLATE, archive)
        return removed, owners

    def test_the_recipe_is_not_applied_over_the_clones(self):
        removed, owners = self.cleanup(Path("/var/lib/vz/dump/vzdump-lxc-900" + transaction.zfs_recovery.SUFFIX))
        owners.assert_not_called()
        removed.assert_called_once()

    def test_a_restored_backup_still_gets_its_owners_back(self):
        _removed, owners = self.cleanup(Path("/var/lib/vz/dump/vzdump-lxc-900.tar.zst"))
        owners.assert_called_once()
        _removed, owners = self.cleanup(None)
        owners.assert_called_once()


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class AccessGrantedAlreadyLeavesTheDatasets(unittest.TestCase):
    def grant(self, granted):
        script = INSTALLER.read_text()
        functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", script, re.M | re.S).group(0)
                            for name in ("zfs_datasets_without_acl", "grant_shared_access"))
        acl = "user:101000:rwx\\ndefault:user:101000:rwx\\nuser:100000:rwx\\n" if granted else "user::rwx\\n"
        stubs = f"""
getfacl() {{ printf '{acl}'; }}
setfacl() {{ echo "setfacl $*" >> "$CALLS"; }}
find() {{ :; }}
stat() {{ echo 0; }}
zfs() {{ if [[ $1 == list ]]; then printf 'tank/share\\t/tank/share\\toff\\n'; else echo "zfs $*" >> "$CALLS"; fi; }}
findmnt() {{ case "$*" in *FSTYPE*) echo zfs ;; *) echo tank/share ;; esac; }}
oci_log() {{ :; }}
ACL_DATASETS=()
"""
        with tempfile.TemporaryDirectory() as folder:
            calls = Path(folder, "calls")
            calls.touch()
            done = subprocess.run(["bash", "-c", stubs + functions + "grant_shared_access /tank/share"],
                                  env=dict(os.environ, CALLS=str(calls), HOST_BIND_UID="101000", HOST_BIND_GID="101000",
                                           HOST_ROOT_UID="100000", HOST_ROOT_GID="100000"),
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            return calls.read_text()

    def test_a_grant_made_before_does_not_turn_acls_on_again(self):
        calls = self.grant(granted=True)
        self.assertNotIn("zfs set", calls)
        self.assertNotIn("setfacl", calls)

    def test_a_new_grant_turns_them_on_before_writing_the_rule(self):
        calls = self.grant(granted=False).splitlines()
        self.assertIn("zfs set acltype=posixacl xattr=sa tank/share", calls)
        self.assertLess(calls.index("zfs set acltype=posixacl xattr=sa tank/share"),
                        next(index for index, line in enumerate(calls) if line.startswith("setfacl")))


class AdapterStartupWithExtraArguments(unittest.TestCase):
    def official(self, entrypoint, role, adapter="install_paperless_stack.sh", defaults=None):
        record = {"deployment": {"rootfs_replay": {"adapter": adapter, "role": role}},
                  "observed": {"image": {"defaults": defaults or {"Entrypoint": ["/sbin/docker-entrypoint.sh"],
                                                                 "Cmd": ["/usr/local/bin/paperless_cmd.sh"]}}}}
        projection = {"runtime": {"entrypoint": entrypoint}, "generated_files": [], "native_devices": [],
                      "preserved_raw_runtime": []}
        with patch.object(replay, "normalize", return_value=projection):
            if adapter == "install_nextcloud_stack.sh":
                return replay.nextcloud_installer_profile(record)["runtime"]
            converter = (replay.paperless_installer_profile if adapter == "install_paperless_stack.sh"
                         else replay.tandoor_installer_profile)
            return converter(record)["runtime"]

    def test_the_declared_startup_is_translated_as_before(self):
        self.assertEqual(self.official("/usr/local/bin/paperless-postgres-lxc-start", "database"),
                         {"compose_entrypoint": ["/usr/local/bin/paperless-postgres-lxc-start"], "command": []})
        self.assertEqual(self.official("/sbin/docker-entrypoint.sh /usr/local/bin/paperless_cmd.sh", "application"), {})

    def test_arguments_added_by_the_user_go_to_the_new_container(self):
        self.assertEqual(self.official("tini -- docker-entrypoint.sh valkey-server --maxmemory 256mb", "broker"),
                         {"compose_entrypoint": ["tini", "--", "docker-entrypoint.sh", "valkey-server",
                                                 "--maxmemory", "256mb"], "command": []})
        self.assertEqual(self.official("/usr/local/bin/tandoor-postgres-lxc-start -c work_mem=64MB", "database",
                                       "install_tandoor_stack.sh")["compose_entrypoint"],
                         ["/usr/local/bin/tandoor-postgres-lxc-start", "-c", "work_mem=64MB"])
        self.assertEqual(self.official("docker-entrypoint.sh redis-server --save ''", "cache",
                                       "install_nextcloud_stack.sh")["compose_entrypoint"],
                         ["docker-entrypoint.sh", "redis-server", "--save", ""])
        # The application keeps its whole command only once the user added to it.
        self.assertEqual(self.official("/sbin/docker-entrypoint.sh /usr/local/bin/paperless_cmd.sh --debug",
                                       "application"),
                         {"compose_entrypoint": ["/sbin/docker-entrypoint.sh", "/usr/local/bin/paperless_cmd.sh",
                                                 "--debug"], "command": []})

    def test_another_startup_is_still_refused(self):
        for entrypoint, role, adapter in (("valkey-server", "broker", "install_paperless_stack.sh"),
                                          ("/bin/sh", "application", "install_paperless_stack.sh"),
                                          ("redis-server", "cache", "install_nextcloud_stack.sh")):
            with self.subTest(entrypoint=entrypoint), self.assertRaises(ValueError):
                self.official(entrypoint, role, adapter)

    def test_immich_keeps_the_added_arguments_too(self):
        record = {"deployment": {"rootfs_replay": {"adapter": "install_immich_stack.sh", "role": "valkey"}},
                  "observed": {"config": ""}}
        projection = {"runtime": {"entrypoint": "docker-entrypoint.sh valkey-server --appendonly yes"},
                      "generated_files": [], "native_devices": [], "preserved_raw_runtime": [],
                      "deployment": {"network": {"ipv4": "10.0.0.2/24"}}}
        with patch.object(replay, "normalize", return_value=projection), \
                patch.object(replay, "portable_record", side_effect=lambda record, profile: {
                    "deployment": {}, "profile": profile}), \
                patch.object(replay, "recorded_usb", return_value=[]):
            result = replay.immich_record(record)
        self.assertEqual(result["profile"]["runtime"]["compose_entrypoint"],
                         ["docker-entrypoint.sh", "valkey-server", "--appendonly", "yes"])
        projection["runtime"]["entrypoint"] = "valkey-server --appendonly yes"
        with patch.object(replay, "normalize", return_value=projection), self.assertRaises(ValueError):
            replay.immich_record(record)


if __name__ == "__main__":
    unittest.main()
