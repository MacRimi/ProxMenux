"""Host directories named at install and Modify: a declared mount point that is
not mounted, a new directory outside the shared root, a directory another
container mounts, data already there and an application that cannot write
to it. The installer only owns the directories it creates."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "remote"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from proxmenux_oci import host, host_paths
from proxmenux_oci.catalog import Catalog
from proxmenux_oci.installer import DEFAULT_MODE, build_deployment
from proxmenux_oci.recreation import apply_path_changes
from test_advanced_flow_order import storages

INSTALLER = ROOT / "remote/install_oci.sh"


class ScriptedUI:
    """Answers a question with the next scripted answer for it, then with its default."""

    def __init__(self, answers=None):
        self.answers = {key: list(value) for key, value in (answers or {}).items()}
        self.asked = []
        self.messages = []

    def _answer(self, text, default):
        self.asked.append(text)
        for key, values in self.answers.items():
            if key in text and values:
                return values.pop(0)
        return default

    def ask(self, text, default=None, required=True):
        return self._answer(text, default if default is not None else "")

    def password(self, text, required=True):
        return self._answer(text, "")

    def choose(self, text, options, default=None, **_kwargs):
        return self._answer(text, default)

    def confirm(self, text, default=False):
        return self._answer(text, default)

    def message(self, text, *_args):
        self.messages.append(text)

    def info(self, text, *_args):
        pass


class HostFactsTests(unittest.TestCase):
    def test_a_declared_mount_point_that_is_not_mounted_is_named(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "fstab").write_text("# comment\nUUID=1 / ext4 defaults 0 1\nUUID=2 none swap sw 0 0\n"
                                          "UUID=3 /mnt/tank ext4 nofail 0 2\nUUID=4 /mnt/up ext4 defaults 0 2\n")
            (folder / "storage.cfg").write_text(
                "dir: local\n\tpath /var/lib/vz\n\tcontent iso\n\n"
                "nfs: nas\n\texport /volume1\n\tserver 192.0.2.5\n\tcontent images\n\n"
                "dir: usb\n\tpath /mnt/usb/pve\n\tis_mountpoint /mnt/usb\n\n"
                "cifs: smb\n\tpath /srv/smb\n\tserver 192.0.2.6\n\n"
                "nfs: off\n\texport /volume2\n\tserver 192.0.2.5\n\tdisable\n\n"
                "nfs: other\n\texport /volume3\n\tserver 192.0.2.5\n\tnodes pve2,pve3\n")
            (folder / "mountinfo").write_text(
                "22 1 0:21 / / rw - ext4 /dev/sda1 rw\n"
                "40 22 0:40 / /mnt/up rw - ext4 /dev/sdb1 rw\n"
                "41 22 0:41 / /srv/smb rw - cifs //192.0.2.6/share rw\n")
            facts = dict(fstab=folder / "fstab", storage_config=folder / "storage.cfg",
                         mountinfo=folder / "mountinfo", node="pve1")
            self.assertEqual(host.unmounted_mountpoint("/mnt/tank/media", **facts), ("/mnt/tank", str(folder / "fstab")))
            self.assertEqual(host.unmounted_mountpoint("/mnt/pve/nas/dump", **facts)[0], "/mnt/pve/nas")
            self.assertEqual(host.unmounted_mountpoint("/mnt/usb/pve/data", **facts)[0], "/mnt/usb")
            # A disabled storage, or one kept for other nodes, is not mounted here.
            for mounted in ("/mnt/up/media", "/srv/smb/x", "/var/lib/vz/data", "/mnt/oci-shared/app/data",
                            "/mnt/pve/off/x", "/mnt/pve/other/x"):
                self.assertIsNone(host.unmounted_mountpoint(mounted, **facts), mounted)
            self.assertEqual(host.filesystem_at("/mnt/up/media", folder / "mountinfo"), ("ext4", "/mnt/up"))
            self.assertEqual(host.filesystem_at("/srv/smb/x", folder / "mountinfo"), ("cifs", "/srv/smb"))
            self.assertEqual(host.filesystem_at("/mnt/tank", folder / "mountinfo"), ("ext4", "/"))
            # A host that does not tell what is mounted is not judged.
            self.assertEqual(host.unmounted_mountpoint("/mnt/pve/other/x", **dict(facts, node="pve2"))[0],
                             "/mnt/pve/other")
            self.assertIsNone(host.unmounted_mountpoint("/mnt/tank/media", fstab=folder / "fstab",
                                                        storage_config=folder / "storage.cfg",
                                                        mountinfo=folder / "missing"))

    def test_a_missing_directory_below_an_unmounted_mount_point_is_never_created(self):
        import oci_host_mounts
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(oci_host_mounts, "unmounted_mountpoint", return_value=("/mnt/tank", "/etc/fstab")):
                with self.assertRaisesRegex(ValueError, "not mounted.*/mnt/tank/media \\(/mnt/tank\\)"):
                    oci_host_mounts.refuse_unmounted("/mnt/tank/media")
                # One that is there is not created, so it is left to the user.
                oci_host_mounts.refuse_unmounted(directory)
            with patch.object(oci_host_mounts, "unmounted_mountpoint", return_value=None):
                oci_host_mounts.refuse_unmounted("/mnt/tank/media")

    def test_the_installer_checks_before_it_creates_a_host_directory(self):
        source = INSTALLER.read_text()
        create = source.index('oci_create_directory "$SOURCE" "$MOUNT_BIND_UID" "$MOUNT_BIND_GID" 0775')
        check = source.index('oci_host_mounts.py" refuse-unmounted "$SOURCE"')
        self.assertLess(create - check, 300)
        self.assertGreater(create, check)
        result = subprocess.run([sys.executable, str(ROOT / "remote/oci_host_mounts.py"), "refuse-unmounted",
                                 "/nonexistent/proxmenux-test"], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_root_user_of_the_host_writes_anywhere(self):
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o755)
            with patch("os.stat", return_value=os.stat_result((0o40755, 0, 0, 0, 1000, 1000, 0, 0, 0, 0))), \
                    patch("subprocess.run") as run:
                self.assertTrue(host.can_write(directory, 0, 0))
                run.return_value.stdout = ""
                self.assertFalse(host.can_write(directory, 100000, 100000))

    def test_the_containers_that_mount_a_directory_are_found_across_the_cluster(self):
        with tempfile.TemporaryDirectory() as directory:
            nodes = Path(directory)
            for node, vmid, text in (("pve1", "105", "mp0: /mnt/oci-shared/app/config,mp=/config\n"),
                                     ("pve2", "210", "mp1: /mnt/media/movies,mp=/movies,ro=1\n"),
                                     ("pve1", "300", "mp0: local-lvm:vm-300-disk-1,mp=/data\n"
                                                     "[snapshot]\nmp1: /mnt/old,mp=/old\n")):
                (nodes / node / "lxc").mkdir(parents=True, exist_ok=True)
                (nodes / node / "lxc" / f"{vmid}.conf").write_text("arch: amd64\n" + text)
            self.assertEqual(host.host_bind_users("/mnt/oci-shared/app", nodes), ["105"])
            self.assertEqual(host.host_bind_users("/mnt/media", nodes), ["210"])
            self.assertEqual(host.host_bind_users("/mnt/media/movies/new", nodes), ["210"])
            self.assertEqual(host.host_bind_users("/mnt/old", nodes), [])
            self.assertEqual(host.host_bind_users("/mnt/oci-shared/app-2", nodes), [])
            # The container being modified, and one that only reads, write nothing there.
            self.assertEqual(host.host_bind_users("/mnt/oci-shared/app", nodes, exclude=("105",)), [])
            self.assertEqual(host.host_bind_users("/mnt/media", nodes, writers_only=True), [])
            # A container mounting a directory above it, as a share of the
            # shared root, does not use it.
            self.assertEqual(host.host_bind_users("/mnt/media/movies/new", nodes, within=True), [])
            self.assertEqual(host.host_bind_users("/mnt/oci-shared", nodes, within=True), ["105"])

    def test_a_directory_holds_entries_only_when_something_is_in_it(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(host.holds_entries(directory))
            Path(directory, "db").write_text("x")
            self.assertTrue(host.holds_entries(directory))
        self.assertFalse(host.holds_entries("/nonexistent/proxmenux-test"))


@patch("proxmenux_oci.i18n.language", return_value="en")
@patch("proxmenux_oci.host.filesystem_at", return_value=("ext4", "/"))
class PathReviewTests(unittest.TestCase):
    def review(self, source, answers=None, unmounted=None, users=()):
        ui = ScriptedUI(answers)
        with patch("proxmenux_oci.host.unmounted_mountpoint", return_value=unmounted), \
                patch("proxmenux_oci.host.host_bind_users", return_value=list(users)):
            return ui, host_paths.accept_host_path(ui, source)

    def test_a_missing_directory_outside_the_shared_root_is_created_only_when_confirmed(self, *_):
        ui, accepted = self.review("/mnt/meida/library", {"does not exist": [False]})
        self.assertFalse(accepted)
        parent = host.existing_parent("/mnt/meida/library")
        self.assertIn(f"below {parent}, on the ext4 filesystem mounted at /", ui.asked[0])
        _ui, accepted = self.review("/mnt/meida/library")
        self.assertTrue(accepted)
        ui, accepted = self.review("/mnt/oci-shared/app/data")
        self.assertEqual((ui.asked, accepted), ([], True))

    def test_a_missing_directory_below_an_unmounted_mount_point_is_refused(self, *_):
        ui, accepted = self.review("/mnt/tank/media", {"not mounted now": [True]},
                                   unmounted=("/mnt/tank", "/etc/fstab"))
        self.assertFalse(accepted)
        self.assertEqual(ui.asked, [])
        self.assertIn("mount point declared in /etc/fstab that is not mounted now", ui.messages[0])
        self.assertIn("Mount it first or choose another directory.", ui.messages[0])

    def test_an_existing_directory_below_an_unmounted_mount_point_is_refused_by_default(self, *_):
        with tempfile.TemporaryDirectory() as directory:
            ui, accepted = self.review(directory, unmounted=("/mnt/tank", "/etc/fstab"))
            self.assertFalse(accepted)
            self.assertIn("mount point declared in /etc/fstab that is not mounted now", ui.asked[0])
            _ui, accepted = self.review(directory, {"not mounted now": [True]},
                                        unmounted=("/mnt/tank", "/etc/fstab"))
            self.assertTrue(accepted)

    def test_a_directory_other_containers_mount_is_shared_without_asking(self, *_):
        # Several applications sharing a directory (the one that downloads and
        # the one that plays) is what host directories are for.
        with tempfile.TemporaryDirectory() as directory:
            ui, accepted = self.review(directory, users=["105", "210"])
            self.assertEqual((ui.asked, ui.messages, accepted), ([], [], True))

    def test_a_refused_path_is_asked_again_with_the_alternative(self, *_):
        ui = ScriptedUI({"Host path": ["/mnt/tank/data", "/mnt/oci-shared/app-2/data"]})
        unmounted = lambda path: ("/mnt/tank", "/etc/fstab") if host.inside(path, "/mnt/tank") else None
        with patch("proxmenux_oci.host.unmounted_mountpoint", side_effect=unmounted), \
                patch("os.path.exists", side_effect=lambda path: not host.inside(path, "/mnt/tank")), \
                patch("os.path.lexists", side_effect=lambda path: not host.inside(path, "/mnt/tank")):
            source = host_paths.ask_host_path(ui, "Host path", "/mnt/oci-shared/app/data",
                                              alternative="/mnt/oci-shared/app-2/data")
        self.assertEqual(source, "/mnt/oci-shared/app-2/data")
        self.assertEqual(sum("not mounted now" in text for text in ui.messages), 1)


@patch("proxmenux_oci.i18n.language", return_value="en")
@patch("proxmenux_oci.installer.host.storages", side_effect=storages)
@patch("proxmenux_oci.installer.host.default_storage", side_effect=lambda content, default: default)
@patch("proxmenux_oci.installer.host.default_bridge", side_effect=lambda default: default)
@patch("proxmenux_oci.installer.host.bridges", return_value=[{"iface": "vmbr0", "cidr": "192.0.2.10/24"}])
@patch("proxmenux_oci.installer.host.timezone", return_value="Europe/Madrid")
@patch("proxmenux_oci.installer.host.gpus", return_value={"intel": [], "amd": [], "nvidia": False})
@patch("proxmenux_oci.installer.access.ask_ipv4", return_value=("dhcp", None))
@patch("proxmenux_oci.host.unmounted_mountpoint", return_value=None)
@patch("proxmenux_oci.host.filesystem_at", return_value=("ext4", "/"))
class InstallationTests(unittest.TestCase):
    catalog = Catalog(ROOT)
    HOST_PATH = "Host path for /source"

    def build(self, answers, users=lambda path, **_: []):
        template = self.catalog.compose("duplicati")
        ui = ScriptedUI(answers)
        with patch("proxmenux_oci.host.host_bind_users", side_effect=users):
            return ui, build_deployment(template, ui, DEFAULT_MODE)

    @staticmethod
    def source(plan):
        return next(m for m in plan["mounts"] if m["container_path"] == "/source")

    def test_a_second_installation_gets_directories_of_its_own(self, *_):
        _ui, plan = self.build({})
        self.assertEqual(self.source(plan)["source"], "/mnt/oci-shared/duplicati/source")
        used = lambda path, **_: ["105"] if host.paths_overlap(path, "/mnt/oci-shared/duplicati") else []
        _ui, plan = self.build({}, used)
        self.assertEqual(self.source(plan)["source"], "/mnt/oci-shared/duplicati-2/source")

    def test_a_share_of_the_shared_root_does_not_move_the_directories_of_an_application(self, *_):
        holder = lambda path, within=False, **_: [] if within else ["400"]
        ui, plan = self.build({}, holder)
        self.assertEqual(self.source(plan)["source"], "/mnt/oci-shared/duplicati/source")
        self.assertFalse(any("duplicati-" in text for text in ui.asked))

    def test_directories_other_containers_mount_are_shared_without_asking(self, *_):
        template = self.catalog.compose("duplicati")
        volume = next(v for v in template["container_contract"]["volumes"] if v["container_path"] == "/source")
        volume["installation_choice"] = ["host-bind"]
        # Another container mounts this very directory; the root of the
        # application is free, so the installation keeps its directories.
        mounted = lambda path, **_: ["105"] if path == "/mnt/oci-shared/duplicati/source" else []
        ui = ScriptedUI()
        with patch("proxmenux_oci.host.host_bind_users", side_effect=mounted), \
                patch("proxmenux_oci.host.unmounted_mountpoint", return_value=None):
            plan = build_deployment(template, ui, DEFAULT_MODE)
        self.assertFalse(any(self.HOST_PATH in text for text in ui.asked))
        self.assertEqual(self.source(plan)["source"], "/mnt/oci-shared/duplicati/source")

    def test_a_directory_not_offered_is_asked_when_its_mount_point_is_not_mounted(self, *_):
        template = self.catalog.compose("duplicati")
        volume = next(v for v in template["container_contract"]["volumes"] if v["container_path"] == "/source")
        volume["installation_choice"] = ["host-bind"]
        not_mounted = lambda path: ("/mnt/oci-shared", "/etc/fstab") if host.inside(path, "/mnt/oci-shared") else None
        for unmounted, asked in ((lambda path: None, False), (not_mounted, True)):
            ui = ScriptedUI({self.HOST_PATH: ["/srv/backup-source"]})
            with patch("proxmenux_oci.host.host_bind_users", return_value=[]), \
                    patch("proxmenux_oci.host.unmounted_mountpoint", side_effect=unmounted), \
                    patch("proxmenux_oci.host_paths.os.path.exists", return_value=True):
                plan = build_deployment(template, ui, DEFAULT_MODE)
            self.assertEqual(any(self.HOST_PATH in text for text in ui.asked), asked)
            self.assertEqual(self.source(plan)["source"],
                             "/srv/backup-source" if asked else "/mnt/oci-shared/duplicati/source")

    def test_a_directory_another_container_uses_is_taken_as_typed(self, *_):
        with tempfile.TemporaryDirectory() as directory:
            used = lambda path, **_: ["105"] if host.paths_overlap(path, directory) else []
            ui, plan = self.build({self.HOST_PATH: [directory]}, used)
            self.assertEqual(self.source(plan)["source"], directory)

    def test_an_existing_directory_of_the_application_offers_access(self, *_):
        with tempfile.TemporaryDirectory() as directory:
            with patch("proxmenux_oci.host.can_write", return_value=False) as check:
                ui, plan = self.build({self.HOST_PATH: [directory]})
            question = next(text for text in ui.asked if "Grant Duplicati access" in text)
            uid, gid = check.call_args.args[1:]
            self.assertIn(f"(IDs {uid}", question)
            self.assertGreaterEqual(uid, 100000)
            self.assertIs(self.source(plan)["grant_access"], True)
            with patch("proxmenux_oci.host.can_write", return_value=True):
                ui, plan = self.build({self.HOST_PATH: [directory]})
            self.assertNotIn("grant_access", self.source(plan))

    def test_a_read_only_directory_the_application_cannot_read_is_only_told(self, *_):
        template = self.catalog.compose("hwencoderx")
        prompt = "Host path for /input"
        for readable in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                ui = ScriptedUI({prompt: [directory]})
                messages = []
                ui.message = lambda text, *args, **kw: messages.append(text)
                with patch("proxmenux_oci.host.host_bind_users", return_value=[]), \
                        patch("proxmenux_oci.host.unmounted_mountpoint", return_value=None), \
                        patch("proxmenux_oci.host.gpus", return_value={"intel": [], "amd": [], "nvidia": False}), \
                        patch("proxmenux_oci.host.can_read", return_value=readable) as check:
                    plan = build_deployment(template, ui, DEFAULT_MODE)
                check.assert_called_once_with(directory, 110001, 110001)
                told = [text for text in messages if "cannot be read by HWEncoderX" in text]
                self.assertEqual(len(told), 0 if readable else 1)
                mount = next(m for m in plan["mounts"] if m["container_path"] == "/input")
                self.assertEqual((mount["source"], mount["read_only"]), (directory, True))
                self.assertNotIn("grant_access", mount)

    def test_reading_a_directory_needs_to_list_and_enter_it(self, *_):
        with tempfile.TemporaryDirectory() as directory, patch("subprocess.run") as run:
            run.return_value.stdout = ""
            for mode, expected in ((0o755, True), (0o750, False), (0o754, False), (0o751, False)):
                os.chmod(directory, mode)
                self.assertIs(host.can_read(directory, 110001, 110001), expected, oct(mode))
            run.return_value.stdout = "user:110001:r-x\n"
            self.assertTrue(host.can_read(directory, 110001, 110001))
            self.assertFalse(host.can_write(directory, 110001, 110001))

    def test_a_directory_the_wizard_proposes_is_created(self, *_):
        for app in ("hwencoderx", "subsyncarr", "movieclaw", "opencloud", "privatebin"):
            for folder in ("apps", "curated"):
                recipe = json.loads((ROOT / "catalog" / folder / f"{app}.json").read_text())
                self.assertNotIn("host_bind_policies", recipe["proxmox"]["installer_profile"], app)
        ui = ScriptedUI({})
        with patch("proxmenux_oci.host.host_bind_users", return_value=[]), \
                patch("proxmenux_oci.host.unmounted_mountpoint", return_value=None), \
                patch("proxmenux_oci.host.gpus", return_value={"intel": [], "amd": [], "nvidia": False}):
            plan = build_deployment(self.catalog.compose("hwencoderx"), ui, DEFAULT_MODE)
        mount = next(m for m in plan["mounts"] if m["container_path"] == "/input")
        self.assertEqual((mount["type"], mount["create_if_missing"]), ("host-bind", True))

    def test_data_already_there_is_not_paired_with_new_secrets_silently(self, *_):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "Duplicati-server.sqlite").write_text("x")
            secrets = lambda plan: {e["name"]: e["value"] for e in plan["environment"] if e["sensitive"]}
            question = "already hold data"
            with patch("proxmenux_oci.host.can_write", return_value=True):
                ui, generated = self.build({self.HOST_PATH: [directory], question: ["continue"]})
                self.assertTrue(any(question in text and directory in text for text in ui.asked))
                ui, kept = self.build({self.HOST_PATH: [directory], "(empty = generate)": ["old-key", "old-pass"]})
                entered = [text for text in ui.asked if "(empty = generate)" in text]
                self.assertTrue(entered)
                self.assertIn("old-key", secrets(kept).values())
                self.assertNotIn("old-key", secrets(generated).values())
                ui, moved = self.build({self.HOST_PATH: [directory, "/mnt/oci-shared/duplicati/fresh"],
                                        question: ["another"]})
                self.assertEqual(self.source(moved)["source"], "/mnt/oci-shared/duplicati/fresh")
                self.assertEqual(sum(question in text for text in ui.asked), 1)
            # An empty directory holds nothing to pair.
            Path(directory, "Duplicati-server.sqlite").unlink()
            with patch("proxmenux_oci.host.can_write", return_value=True):
                ui, _plan = self.build({self.HOST_PATH: [directory]})
            self.assertFalse(any(question in text for text in ui.asked))


class ModifyTests(unittest.TestCase):
    def test_a_new_host_directory_of_a_path_drops_the_access_rule_of_the_old_one(self):
        deployment = {"mounts": [{"type": "host-bind", "container_path": "/media", "source": "/mnt/a",
                                  "grant_access": True, "read_only": False}]}
        apply_path_changes(deployment, {"remove": [], "add": [], "change": {"/media": {"source": "/mnt/b"}}})
        self.assertEqual(deployment["mounts"][0]["source"], "/mnt/b")
        self.assertNotIn("grant_access", deployment["mounts"][0])

    def test_a_stack_member_directory_is_created_for_its_application_user(self):
        import oci_stack_modify as stack_modify
        record = {"deployment": {"security": {"unprivileged": True},
                                 "environment": [{"name": "PUID", "value": "1000"}, {"name": "PGID", "value": "1001"}]}}
        self.assertEqual(stack_modify.directory_owner(record, b"unprivileged: 1\nlxc.init.uid: 0\n"), (101000, 101001))
        privileged = {"deployment": {"security": {"unprivileged": False},
                                     "environment": [{"name": "PUID", "value": "1000"}]}}
        self.assertEqual(stack_modify.directory_owner(privileged, b"arch: amd64\n"), (1000, 0))
        # The variables this Modify just set are those of the container now.
        live = b"unprivileged: 1\nenv: TZ=UTC\0PUID=1002\0PGID=1003\n"
        self.assertEqual(stack_modify.directory_owner(record, live), (101002, 101003))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory, "new", "media")
            existing = Path(directory)
            with patch.object(stack_modify.os, "chown") as chown, patch.object(stack_modify, "msg_warn"):
                stack_modify.host_directory(str(target), (101000, 101001))
                stack_modify.host_directory(str(existing), (101000, 101001))
            chown.assert_called_once_with(target, 101000, 101001)


    def test_a_stack_member_directory_follows_a_user_map_set_in_proxmox(self):
        import oci_stack_modify as stack_modify
        record = {"deployment": {"security": {"unprivileged": True},
                                 "environment": [{"name": "PUID", "value": "1000"}, {"name": "PGID", "value": "1000"}]}}
        config = (b"unprivileged: 1\n"
                  b"lxc.idmap: u 0 100000 1000\nlxc.idmap: g 0 100000 1000\n"
                  b"lxc.idmap: u 1000 1000 1\nlxc.idmap: g 1000 1000 1\n"
                  b"lxc.idmap: u 1001 101001 64535\nlxc.idmap: g 1001 101001 64535\n")
        self.assertEqual(stack_modify.directory_owner(record, config), (1000, 1000))
        record["deployment"]["environment"] = [{"name": "PUID", "value": "33"}, {"name": "PGID", "value": "33"}]
        self.assertEqual(stack_modify.directory_owner(record, config), (100033, 100033))

    def test_member_modify_warns_about_an_existing_directory_it_cannot_write_to(self):
        import oci_stack_modify as stack_modify
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(stack_modify.host_mounts, "unwritable", return_value=True) as check, \
                    patch.object(stack_modify, "msg_warn") as warn:
                stack_modify.host_directory(directory, (101000, 101000), "/media")
                stack_modify.host_directory(directory, (101000, 101000), "/media", writable=False)
            check.assert_called_once_with(directory, 101000, 101000, "/media")
            warn.assert_called_once()
            self.assertIn(directory, warn.call_args.args[0])

    def test_a_new_required_path_of_the_catalog_is_reviewed_like_any_other(self):
        from proxmenux_oci import recreation
        template = Catalog(ROOT).compose("duplicati")
        latest = copy.deepcopy(template)
        latest["container_contract"]["volumes"].append(
            {"id": "new", "container_path": "/new-data", "required": True, "default": "host-bind"})
        index = {"applications": [{"id": "duplicati", "template_id": template["id"]}]}
        with tempfile.TemporaryDirectory() as directory:
            for users in ([], ["105"]):
                candidate = {"template": copy.deepcopy(template), "deployment": {
                    "rootfs": {"storage": "local-lvm"}, "security": {}, "resources": {"memory_mb": 1024},
                    "mounts": [{"container_path": v["container_path"], "type": "managed-volume"}
                               for v in template["container_contract"]["volumes"]],
                    "environment": [{"name": e["name"], "value": e.get("example") or "1000", "sensitive": e["sensitive"]}
                                    for e in template["container_contract"]["environment"] if e.get("required")]}}
                ui = ScriptedUI({"Host directory": [directory]})
                with patch.object(Catalog, "load_index", return_value=index), \
                        patch.object(Catalog, "compose", return_value=latest), \
                        patch("proxmenux_oci.host.unmounted_mountpoint", return_value=None), \
                        patch("proxmenux_oci.host.host_bind_users", return_value=users), \
                        patch("proxmenux_oci.host.can_write", return_value=False):
                    recreation.refresh_template(candidate, ui)
                added = candidate["deployment"]["mounts"][-1]
                self.assertEqual(added["source"], directory)
                self.assertIs(added.get("grant_access"), True)


class WriteAccessAtInstallTests(unittest.TestCase):
    def test_an_existing_directory_the_application_cannot_write_to_is_named(self):
        import oci_host_mounts as host_mounts
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o755)
            with patch.object(host_mounts.subprocess, "run") as run:
                run.return_value.stdout = ""
                self.assertTrue(host_mounts.unwritable(directory, 101000, 101000, "/data"))
                run.return_value.stdout = "user:101000:rwx\n"
                self.assertFalse(host_mounts.unwritable(directory, 101000, 101000, "/data"))
            self.assertFalse(host_mounts.unwritable(directory, 0, 0, "/data"))
            self.assertFalse(host_mounts.unwritable(directory, 101000, 101000, "/dev/dri"))
            self.assertFalse(host_mounts.unwritable(os.path.join(directory, "missing"), 101000, 101000))
            os.chmod(directory, 0o777)
            self.assertFalse(host_mounts.unwritable(directory, 101000, 101000, "/data"))
        self.assertIn("/mnt/a (UID 101000, GID 101001)", host_mounts.unwritable_warning("/mnt/a", 101000, 101001))

    def run_check(self, *, created="0", read_only="false", strategy=None, previous=False, writable=False):
        source = INSTALLER.read_text()
        start = source.index("    elif [[ -d $SOURCE && $SOURCE_CREATED == 0")
        end = source.index("\n    fi\n", start) + len("\n    fi\n")
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            (fixture / "data").mkdir()
            preparations = [{"container_path": "/data", "owner_strategy": strategy}] if strategy else []
            (fixture / "template.json").write_text(json.dumps(
                {"proxmox": {"installer_profile": {"volume_preparations": preparations}}}))
            script = r'''set -Eeuo pipefail
SOURCE="$FIXTURE/data"; TARGET=/data; IDMAP=""; GRANT_ACCESS=false
SOURCE_CREATED=$CREATED; READ_ONLY=$READ_ONLY_VALUE
TEMPLATE_FILE="$FIXTURE/template.json"; SCRIPT_DIR="$FIXTURE"
HOST_BIND_UID=101000; HOST_BIND_GID=101000; HOST_ROOT_UID=100000; HOST_ROOT_GID=100000
MOUNT_WARNINGS=()
oci_log() { :; }
owned_by_previous_application_user() { [[ $PREVIOUS == 1 ]]; }
python3() { shift; printf '%s\n' "$*" >>"$FIXTURE/calls"; [[ $WRITABLE == 0 ]] && echo "warning $4:$5"; [[ $WRITABLE == 0 ]]; }
if false; then :
''' + source[start:end] + r'''
printf 'warnings=%s\n' "${MOUNT_WARNINGS[*]-}"
'''
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=15,
                                    env=dict(os.environ, FIXTURE=str(fixture), CREATED=created,
                                             READ_ONLY_VALUE=read_only, PREVIOUS="1" if previous else "0",
                                             WRITABLE="1" if writable else "0"))
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = (fixture / "calls").read_text() if (fixture / "calls").exists() else ""
            return result.stdout, calls

    def test_the_installer_checks_an_existing_directory_with_the_user_it_knows(self):
        output, calls = self.run_check()
        self.assertIn("warnings=warning 101000:101000", output)
        self.assertIn("unwritable", calls)
        output, _calls = self.run_check(writable=True)
        self.assertIn("warnings=\n", output)
        # A volume preparation for the root of the container checks with it.
        output, _calls = self.run_check(strategy="mapped-root")
        self.assertIn("warning 100000:100000", output)

    def test_directories_created_read_only_or_following_the_new_user_are_not_checked(self):
        for kwargs in ({"created": "1"}, {"read_only": "true"},
                       {"strategy": "mapped-application-user", "previous": True}):
            output, calls = self.run_check(**kwargs)
            self.assertEqual(calls, "", kwargs)
            self.assertIn("warnings=\n", output)


class StackInstallWriteAccessTests(unittest.TestCase):
    def test_a_member_warns_about_an_existing_directory_it_cannot_write_to(self):
        import install_generic_stack as stack_install
        service = {"deployment": {"security": {"unprivileged": True},
                                  "environment": [{"name": "PUID", "value": "1000"}, {"name": "PGID", "value": "1001"}]},
                   "template": {}}
        mount = {"type": "host-bind", "container_path": "/media", "source": "/mnt/media"}
        with patch("oci_host_mounts.unwritable", return_value=True) as check, \
                patch.object(stack_install, "msg_warn") as warn:
            stack_install.warn_unwritable(service, mount, (0, 0))
        check.assert_called_once_with("/mnt/media", 101000, 101001, "/media")
        self.assertIn("/mnt/media (UID 101000, GID 101001)", warn.call_args.args[0])
        service["template"] = {"proxmox": {"installer_profile": {"volume_preparations": [
            {"container_path": "/media", "owner_strategy": "mapped-root"}]}}}
        with patch("oci_host_mounts.unwritable", return_value=False) as check, \
                patch.object(stack_install, "msg_warn") as warn:
            stack_install.warn_unwritable(service, mount, (0, 0))
        check.assert_called_once_with("/mnt/media", 100000, 100000, "/media")
        warn.assert_not_called()


def preparation_loop():
    source = INSTALLER.read_text()
    start = source.index("  if (( failed == 0 )) && [[ $(jq -r '.stack_managed")
    end = source.index("\n  if (( failed == 0 && tls_count == 1 )); then", start)
    return source[start:end]


class PreparationOfHostDirectoriesTests(unittest.TestCase):
    def run_loop(self, *, created, previous_owner=False, mount_type="host-bind"):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            target = fixture / "rootfs" / "data"
            target.mkdir(parents=True)
            (target / "lost+found").mkdir()
            target.chmod(0o750)
            template = {"proxmox": {"installer_profile": {"volume_preparations": [{
                "container_path": "/data", "remove_lost_found": True,
                "owner_strategy": "mapped-application-user", "mode": "2775"}]}}}
            (fixture / "template.json").write_text(json.dumps(template))
            (fixture / "deployment.json").write_text(json.dumps({"mounts": [
                {"type": mount_type, "container_path": "/data", "source": "/mnt/nas/data", "read_only": False}]}))
            script = r'''set -Eeuo pipefail
rootfs="$FIXTURE/rootfs"
TEMPLATE_FILE="$FIXTURE/template.json"
DEPLOYMENT_FILE="$FIXTURE/deployment.json"
HOST_BIND_UID=101000; HOST_BIND_GID=101000
HOST_ROOT_UID=100000; HOST_ROOT_GID=100000
SCRIPT_DIR="$REMOTE"
CREATED_HOST_SOURCES=()
[[ $CREATED == 1 ]] && CREATED_HOST_SOURCES=(/mnt/nas/data)
rootfs_path() { python3 "$SCRIPT_DIR/oci_rootfs_paths.py" resolve "$@"; }
oci_quiet() { printf 'WRITE cleanup\n'; }
is_reused_managed_mount() { return 1; }
owned_by_previous_application_user() { [[ $PREVIOUS == 1 ]]; }
failed=0; volumes_prepared=0
oci_log() { printf 'log %s\n' "$*"; }
chown() { printf 'WRITE chown %s\n' "$*"; }
chmod() { printf 'WRITE chmod %s\n' "$*"; }
''' + preparation_loop() + r'''
printf 'failed=%s prepared=%s\n' "$failed" "$volumes_prepared"
'''
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=15,
                                    env=dict(os.environ, FIXTURE=str(fixture), REMOTE=str(ROOT / "remote"),
                                             CREATED="1" if created else "0",
                                             PREVIOUS="1" if previous_owner else "0"))
            self.assertIn("failed=0", result.stdout, result.stderr)
            return result.stdout

    def test_an_existing_host_directory_keeps_its_owner_mode_and_contents(self):
        output = self.run_loop(created=False)
        self.assertNotIn("WRITE", output)
        self.assertIn("Keeping the owner of the existing host directory: /data", output)
        self.assertIn("prepared=0", output)

    def test_a_host_directory_created_by_this_installation_is_prepared(self):
        output = self.run_loop(created=True)
        for operation in ("cleanup", "chown 101000:101000", "chmod 2775"):
            self.assertIn(f"WRITE {operation}", output)
        self.assertIn("prepared=1", output)

    def test_only_an_owner_of_the_previous_application_user_follows_the_new_one(self):
        output = self.run_loop(created=False, previous_owner=True)
        self.assertIn("WRITE chown 101000:101000", output)
        self.assertNotIn("WRITE chmod", output)
        self.assertNotIn("WRITE cleanup", output)

    def test_a_container_volume_is_still_prepared(self):
        output = self.run_loop(created=False, mount_type="managed-volume")
        self.assertIn("prepared=1", output)

    def test_the_mount_loop_records_the_directories_it_creates(self):
        source = INSTALLER.read_text()
        create = source.index('oci_create_directory "$SOURCE" "$MOUNT_BIND_UID" "$MOUNT_BIND_GID" 0775')
        self.assertIn('CREATED_HOST_SOURCES+=("$SOURCE")', source[create:create + 200])
        self.assertLess(source.index("CREATED_HOST_SOURCES=()"), create)


if __name__ == "__main__":
    unittest.main()
