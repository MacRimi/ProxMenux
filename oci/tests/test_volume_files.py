"""A file an application writes outside its volumes, such as the .env where
AnythingLLM keeps its providers, models and keys, is kept in a data volume:
the container reaches it through a link, a new installation starts with the
file of the image, and the update of an installation made before the recipe
declared it moves the file of the old container into the volume. A file the
volume already holds is kept, unless the old container read another one, and
a mount the user added on that path is left alone."""

import contextlib
import inspect
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_installation_state as state  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
import oci_volume_files as volume_files  # noqa: E402
from proxmenux_oci.catalog import Catalog, stack_errors  # noqa: E402

ENV = {"container_path": "/app/server/.env", "volume_path": "/app/server/storage/.env"}
OWNER = (os.getuid(), os.getgid())


def template(files=(ENV,), volumes=("/app/server/storage",)):
    return {"id": "image-anythingllm",
            "container_contract": {"image": {"reference": "mintplexlabs/anythingllm:latest"},
                                   "volumes": [{"container_path": path} for path in volumes]},
            "proxmox": {"installer_profile": {"volume_files": [dict(item) for item in files]}}}


def deployment(**extra):
    result = {"mounts": [{"type": "managed-volume", "container_path": "/app/server/storage"}]}
    result.update(extra)
    return result


class Recipe(unittest.TestCase):
    def test_anythingllm_keeps_its_settings_file_in_its_storage_volume(self):
        composed = Catalog(ROOT).compose("anythingllm")
        self.assertEqual(volume_files.entries(composed), [ENV])
        self.assertIn("/app/server/storage", [v["container_path"] for v in composed["container_contract"]["volumes"]])

    def test_every_catalog_file_that_carries_the_recipe_declares_it(self):
        for name in ("apps", "overlays"):
            saved = json.loads((ROOT / "catalog" / name / "anythingllm.json").read_text())
            self.assertEqual(saved["proxmox"]["installer_profile"]["volume_files"], [ENV], name)

    def test_every_declaration_of_the_catalog_fits_its_volumes(self):
        catalog = Catalog(ROOT)
        declaring = {path.stem for name in ("apps", "overlays") for path in (ROOT / "catalog" / name).glob("*.json")
                     if '"volume_files"' in path.read_text()}
        for item in catalog.load_index()["applications"]:
            curated = item.get("curated_path")
            if item["id"] in declaring or curated and '"volume_files"' in (ROOT / curated).read_text():
                with self.subTest(item["id"]):
                    self.assertTrue(volume_files.entries(catalog.compose(item["id"])))

    def test_a_declaration_outside_the_volumes_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not inside a volume"):
            volume_files.entries(template([{"container_path": "/app/.env", "volume_path": "/data/.env"}]))
        with self.assertRaisesRegex(ValueError, "not inside a volume"):
            volume_files.entries(template([{"container_path": "/app/.env", "volume_path": "/app/server/storage"}]))
        with self.assertRaisesRegex(ValueError, "already inside a volume"):
            volume_files.entries(template([{"container_path": "/app/server/storage/a", "volume_path": "/app/server/storage/b"}]))
        with self.assertRaises(ValueError):
            volume_files.entries(template([{"container_path": "/app/../etc/passwd", "volume_path": "/app/server/storage/x"}]))


class Mounts(unittest.TestCase):
    def test_a_line_the_user_added_in_proxmox_holds_the_file(self):
        line = "lxc.mount.entry: /rpool/data/subvol-101-disk-1/.env app/server/.env none bind,create=file 0 0"
        self.assertTrue(volume_files.held("/app/server/.env", deployment(custom_lxc=[line])))
        self.assertTrue(volume_files.held("/app/server/.env", deployment(), [line]))
        self.assertTrue(volume_files.held("/app/server/.env", deployment(), ["mp1: /srv/app,mp=/app/server"]))
        self.assertFalse(volume_files.held("/app/server/.env", deployment(),
                                           ["mp0: local-zfs:subvol-101-disk-1,mp=/app/server/storage,backup=1"]))

    def test_only_an_installation_with_its_volume_writable_keeps_the_file(self):
        self.assertEqual(volume_files.pending(template(), deployment()), [ENV])
        self.assertEqual(volume_files.pending(template(), {"mounts": []}), [])
        read_only = {"mounts": [{"type": "host-bind", "container_path": "/app/server/storage", "read_only": True}]}
        self.assertEqual(volume_files.pending(template(), read_only), [])


class Link(unittest.TestCase):
    def setUp(self):
        self.rootfs = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.rootfs)
        (self.rootfs / "app" / "server" / "storage").mkdir(parents=True)
        self.image = self.rootfs / "app" / "server" / ".env"
        self.kept = self.rootfs / "app" / "server" / "storage" / ".env"
        self.logged = []

    def link(self, plan=None, recipe=None):
        self.notices = []
        return volume_files.link(self.rootfs, recipe or template(), plan or deployment(), self.logged.append,
                                 lambda kind, path: self.notices.append((kind, path)))

    def write_through_the_link(self, text):
        # AnythingLLM saves its settings with fs.writeFileSync(path, data, {flag: "w"}).
        with open(self.image, "w") as handle:
            handle.write(text)

    def test_a_new_installation_starts_with_the_file_of_the_image(self):
        self.image.write_text("SERVER_PORT=3001\n")
        os.chmod(self.image, 0o640)
        self.assertEqual(self.link(), ["/app/server/.env"])
        self.assertTrue(self.image.is_symlink())
        self.assertEqual(os.readlink(self.image), "/app/server/storage/.env")
        self.assertEqual(self.kept.read_text(), "SERVER_PORT=3001\n")
        self.assertEqual(self.kept.stat().st_mode & 0o777, 0o640)
        self.assertEqual((self.kept.stat().st_uid, self.kept.stat().st_gid), OWNER)

    def test_the_application_writes_into_the_volume(self):
        self.image.write_text("SERVER_PORT=3001\n")
        self.link()
        # The link is absolute inside the container; point it at the test rootfs.
        os.unlink(self.image)
        self.image.symlink_to(self.kept)
        self.write_through_the_link("LLM_PROVIDER='gemini'\n")
        self.assertEqual(self.kept.read_text(), "LLM_PROVIDER='gemini'\n")

    def test_a_file_the_volume_already_holds_is_never_overwritten(self):
        self.image.write_text("SERVER_PORT=3001\n")
        self.kept.write_text("LLM_PROVIDER='gemini'\n")
        self.link()
        self.assertEqual(self.kept.read_text(), "LLM_PROVIDER='gemini'\n")
        self.assertTrue(self.image.is_symlink())
        self.assertFalse(Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX).exists())

    def test_the_file_the_old_container_kept_fills_an_empty_volume(self):
        # The update put the file of the old container where the image had its own.
        self.image.write_text("LLM_PROVIDER='gemini'\nSIG_KEY='old'\n")
        self.link(deployment(transaction_rootfs_carry={"archive": "x", "paths": ["/app/server/.env"]}))
        self.assertEqual(self.kept.read_text(), "LLM_PROVIDER='gemini'\nSIG_KEY='old'\n")
        self.assertTrue(self.image.is_symlink())

    def carry(self, **extra):
        return deployment(transaction_rootfs_carry={"archive": "x", "paths": ["/app/server/.env"]}, **extra)

    def test_the_file_the_old_container_read_wins_over_a_different_one_of_the_volume(self):
        # Such as a copy left by an update that failed and was rolled back
        # while the volume is a host directory: the old container kept
        # reading its own file, and the user changed it since.
        self.image.write_text("FROM_ROOTFS=1\n")
        self.kept.write_text("FROM_VOLUME=1\n")
        self.link(self.carry())
        self.assertEqual(self.kept.read_text(), "FROM_ROOTFS=1\n")
        self.assertEqual(Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX).read_text(), "FROM_VOLUME=1\n")
        # The user is told where the copy of the volume is kept.
        self.assertEqual(self.notices, [(volume_files.KEPT_PREVIOUS, "/app/server/storage/.env.before-update")])
        self.assertTrue(self.image.is_symlink())

    def test_a_copy_kept_by_an_earlier_update_is_never_overwritten(self):
        earlier = Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX)
        earlier.write_text("EARLIER=1\n")
        Path(str(earlier) + ".1").write_text("EARLIER=2\n")
        self.image.write_text("FROM_ROOTFS=1\n")
        self.kept.write_text("FROM_VOLUME=1\n")
        self.link(self.carry())
        self.assertEqual(self.kept.read_text(), "FROM_ROOTFS=1\n")
        self.assertEqual(earlier.read_text(), "EARLIER=1\n")
        self.assertEqual(Path(str(earlier) + ".1").read_text(), "EARLIER=2\n")
        self.assertEqual(Path(str(earlier) + ".2").read_text(), "FROM_VOLUME=1\n")
        self.assertEqual(self.notices, [(volume_files.KEPT_PREVIOUS, "/app/server/storage/.env.before-update.2")])

    def test_the_same_file_in_the_volume_and_the_old_container_is_simply_linked(self):
        self.image.write_text("FROM_ROOTFS=1\n")
        self.kept.write_text("FROM_ROOTFS=1\n")
        self.assertEqual(self.link(self.carry()), ["/app/server/.env"])
        self.assertEqual(self.notices, [])
        self.assertEqual(sorted(path.name for path in self.kept.parent.iterdir()), [".env"])

    def test_a_link_in_the_volume_back_to_the_file_does_not_make_a_loop(self):
        # A link the user made to reach the file from the volume before the
        # recipe declared it: the settings of the old container stay in use.
        self.image.write_text("KEY=secret\n")
        self.kept.symlink_to("/app/server/.env")
        self.assertEqual(self.link(self.carry()), ["/app/server/.env"])
        self.assertFalse(self.kept.is_symlink())
        self.assertEqual(self.kept.read_text(), "KEY=secret\n")
        self.assertEqual(os.readlink(self.image), "/app/server/storage/.env")
        aside = Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX)
        self.assertEqual(os.readlink(aside), "/app/server/.env")
        self.assertEqual(self.notices, [(volume_files.KEPT_PREVIOUS, "/app/server/storage/.env.before-update")])

    def test_a_link_in_the_volume_is_not_taken_as_its_file_on_a_new_installation(self):
        self.image.write_text("SERVER_PORT=3001\n")
        self.kept.symlink_to("/app/server/.env")
        self.assertEqual(self.link(), ["/app/server/.env"])
        self.assertEqual(self.kept.read_text(), "SERVER_PORT=3001\n")
        self.assertTrue(Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX).is_symlink())
        self.assertEqual(self.notices, [(volume_files.KEPT_PREVIOUS, "/app/server/storage/.env.before-update")])

    def test_a_folder_in_the_volume_at_the_path_is_kept_aside(self):
        self.image.write_text("FROM_ROOTFS=1\n")
        self.kept.mkdir()
        (self.kept / "inside").write_text("data\n")
        self.link(self.carry())
        self.assertEqual(self.kept.read_text(), "FROM_ROOTFS=1\n")
        self.assertEqual((Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX) / "inside").read_text(), "data\n")

    def test_a_failed_link_puts_back_what_the_volume_held(self):
        self.image.write_text("FROM_ROOTFS=1\n")
        self.kept.write_text("FROM_VOLUME=1\n")
        with unittest.mock.patch("oci_volume_files._point", side_effect=OSError(30, "Read-only file system")):
            self.assertEqual(self.link(self.carry()), [])
        self.assertEqual(self.kept.read_text(), "FROM_VOLUME=1\n")
        self.assertEqual(sorted(path.name for path in self.kept.parent.iterdir()), [".env"])
        self.assertFalse(self.image.is_symlink())
        self.assertEqual(self.image.read_text(), "FROM_ROOTFS=1\n")
        self.assertEqual(self.notices, [(volume_files.NOT_LINKED, "/app/server/.env")])

    def test_a_mount_the_user_added_on_the_path_is_left_alone(self):
        self.image.write_text("SERVER_PORT=3001\n")
        line = "lxc.mount.entry: /rpool/data/subvol-101-disk-1/.env app/server/.env none bind,create=file 0 0"
        self.assertEqual(self.link(deployment(custom_lxc=[line])), [])
        self.assertFalse(self.image.is_symlink())
        self.assertFalse(self.kept.exists())

    def test_an_image_without_the_file_starts_with_an_empty_one(self):
        self.link()
        self.assertEqual(self.kept.read_text(), "")
        self.assertTrue(self.image.is_symlink())

    def test_a_link_in_the_volume_is_not_written_through(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        (outside / "host").write_text("host")
        self.image.write_text("SERVER_PORT=3001\n")
        self.kept.symlink_to(outside / "host")
        self.link(deployment(transaction_rootfs_carry={"archive": "x", "paths": ["/app/server/.env"]}))
        self.assertEqual((outside / "host").read_text(), "host")
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["host"])
        self.assertEqual(os.readlink(Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX)), str(outside / "host"))
        self.assertFalse(self.kept.is_symlink())

    def test_a_volume_filled_with_the_data_of_the_image_is_linked(self):
        # The official image ships a README.md in /app/server/storage: the new
        # volume is filled with it first, then the file is kept next to it.
        (self.kept.parent / "README.md").write_text("storage\n")
        self.image.write_text("SERVER_PORT=3001\n")
        self.assertEqual(self.link(), ["/app/server/.env"])
        self.assertEqual((self.kept.parent / "README.md").read_text(), "storage\n")
        self.assertEqual(self.kept.read_text(), "SERVER_PORT=3001\n")

    def link_filled(self, plan=None):
        self.notices = []
        return volume_files.link(self.rootfs, template(), plan or deployment(), self.logged.append,
                                 lambda kind, path: self.notices.append((kind, path)),
                                 ["/app/server/storage"])

    def test_the_copy_a_volume_just_filled_got_from_the_image_takes_the_file_the_application_reads(self):
        self.kept.write_text("FROM_IMAGE_VOLUME=1\n")
        self.image.write_text("FROM_IMAGE_ROOTFS=1\n")
        self.assertEqual(self.link_filled(), ["/app/server/.env"])
        self.assertEqual(self.kept.read_text(), "FROM_IMAGE_ROOTFS=1\n")
        self.assertEqual(self.notices, [])

    def test_the_file_of_the_old_container_wins_over_the_copy_of_a_volume_just_filled(self):
        # An update that adds the volume: the settings of the user stay in use.
        self.kept.write_text("FROM_IMAGE_VOLUME=1\n")
        self.image.write_text("LLM_PROVIDER='gemini'\n")
        self.link_filled(deployment(transaction_rootfs_carry={"archive": "x", "paths": ["/app/server/.env"]}))
        self.assertEqual(self.kept.read_text(), "LLM_PROVIDER='gemini'\n")
        self.assertFalse(Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX).exists())
        self.assertEqual(self.notices, [])
        self.assertTrue(self.image.is_symlink())

    def test_a_volume_filled_by_the_image_without_the_file_starts_with_the_one_of_the_image(self):
        self.image.write_text("SERVER_PORT=3001\n")
        self.assertEqual(self.link_filled(), ["/app/server/.env"])
        self.assertEqual(self.kept.read_text(), "SERVER_PORT=3001\n")

    def test_a_container_that_already_links_the_file_is_left_as_it_is(self):
        # A second pass, such as a kept container checked again, neither
        # copies the file again nor touches the link or the kept file.
        self.image.write_text("SERVER_PORT=3001\n")
        self.link()
        self.kept.write_text("LLM_PROVIDER='gemini'\n")
        self.assertEqual(self.link(), [])
        self.assertEqual(os.readlink(self.image), "/app/server/storage/.env")
        self.assertEqual(self.kept.read_text(), "LLM_PROVIDER='gemini'\n")
        self.assertFalse(Path(str(self.kept) + volume_files.PREVIOUS_SUFFIX).exists())
        self.assertEqual(self.notices, [])

    def test_an_image_with_default_data_in_the_volume_and_the_file_there_too(self):
        # The image ships data in the declared volume, its own copy of the
        # file among it: the new volume is filled with all of it, the data
        # stays, and the file the application reads is the one kept.
        (self.kept.parent / "README.md").write_text("storage\n")
        (self.kept.parent / "models").mkdir()
        self.kept.write_text("FROM_IMAGE_VOLUME=1\n")
        self.image.write_text("SERVER_PORT=3001\n")
        self.assertEqual(self.link_filled(), ["/app/server/.env"])
        self.assertEqual((self.kept.parent / "README.md").read_text(), "storage\n")
        self.assertTrue((self.kept.parent / "models").is_dir())
        self.assertEqual(self.kept.read_text(), "SERVER_PORT=3001\n")
        self.assertEqual(os.readlink(self.image), "/app/server/storage/.env")
        self.assertEqual(self.notices, [])

    def test_without_its_volume_the_file_stays_in_the_rootfs(self):
        self.image.write_text("SERVER_PORT=3001\n")
        self.assertEqual(self.link({"mounts": []}), [])
        self.assertFalse(self.image.is_symlink())


class UnwritableVolume(unittest.TestCase):
    """A volume the host cannot write to, such as an NFS share with
    root_squash chosen as a host directory: the installation goes on, the
    file stays in the rootfs as before the declaration, and the user is told."""

    def setUp(self):
        self.rootfs = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.rootfs)
        (self.rootfs / "app" / "server" / "storage").mkdir(parents=True)
        self.image = self.rootfs / "app" / "server" / ".env"
        self.kept = self.rootfs / "app" / "server" / "storage" / ".env"
        self.image.write_text("LLM_PROVIDER='gemini'\n")
        self.host = {"mounts": [{"type": "host-bind", "container_path": "/app/server/storage"}]}

    def link(self, plan=None):
        self.notices = []
        return volume_files.link(self.rootfs, template(), plan or self.host, lambda text: None,
                                 lambda kind, path: self.notices.append((kind, path)))

    def assert_left_in_the_rootfs(self):
        self.assertFalse(self.image.is_symlink())
        self.assertEqual(self.image.read_text(), "LLM_PROVIDER='gemini'\n")
        self.assertEqual(self.notices, [(volume_files.NOT_LINKED, "/app/server/.env")])
        self.assertEqual(sorted(path.name for path in self.image.parent.iterdir()), [".env", "storage"])

    def test_root_cannot_create_the_file(self):
        real_open = os.open

        def refused(path, flags, *args):
            if flags & os.O_CREAT and str(path).startswith(os.path.realpath(self.kept)):
                raise PermissionError(13, "Permission denied", path)
            return real_open(path, flags, *args)
        with unittest.mock.patch("oci_volume_files.os.open", refused):
            self.assertEqual(self.link(), [])
        self.assert_left_in_the_rootfs()
        self.assertFalse(self.kept.exists())

    def test_root_cannot_give_the_file_its_owner(self):
        with unittest.mock.patch("oci_volume_files.os.fchown", side_effect=PermissionError(1, "Operation not permitted")):
            self.assertEqual(self.link(), [])
        self.assert_left_in_the_rootfs()
        # Nothing half made is left in the volume to win over the rootfs later.
        self.assertEqual(list(self.kept.parent.iterdir()), [])

    def test_a_folder_it_made_in_the_volume_is_taken_back(self):
        recipe = template([{"container_path": "/app/server/.env", "volume_path": "/app/server/storage/a/b/.env"}])
        with unittest.mock.patch("oci_volume_files.os.fchown", side_effect=PermissionError(1, "Operation not permitted")):
            self.assertEqual(volume_files.link(self.rootfs, recipe, self.host, lambda text: None), [])
        self.assertEqual(list(self.kept.parent.iterdir()), [])
        self.assertFalse(self.image.is_symlink())

    def test_the_file_of_the_old_container_cannot_take_the_place_of_the_one_of_the_volume(self):
        self.kept.write_text("FROM_VOLUME=1\n")
        plan = dict(self.host, transaction_rootfs_carry={"archive": "x", "paths": ["/app/server/.env"]})
        with unittest.mock.patch("oci_volume_files.os.fchown", side_effect=PermissionError(1, "Operation not permitted")):
            self.assertEqual(self.link(plan), [])
        # The settings of the old container stay in use; neither file is lost.
        self.assert_left_in_the_rootfs()
        self.assertEqual(self.kept.read_text(), "FROM_VOLUME=1\n")
        self.assertEqual(sorted(path.name for path in self.kept.parent.iterdir()), [".env"])

    def test_a_link_that_cannot_be_made_in_the_rootfs_takes_back_the_copy(self):
        with unittest.mock.patch("oci_volume_files.os.rename", side_effect=OSError(30, "Read-only file system")):
            self.assertEqual(self.link(), [])
        self.assert_left_in_the_rootfs()
        self.assertEqual(list(self.kept.parent.iterdir()), [])

    def test_the_command_tells_the_installer_and_succeeds(self):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        (work / "template.json").write_text(json.dumps(template()))
        (work / "deployment.json").write_text(json.dumps(self.host))
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch("oci_volume_files.os.fchown", side_effect=PermissionError(1, "Operation not permitted")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = volume_files.main(["link", str(self.rootfs), str(work / "template.json"),
                                        str(work / "deployment.json")])
        self.assertEqual(status, 0)
        self.assertEqual(out.getvalue(), f"{volume_files.NOT_LINKED}\t/app/server/.env\n")
        self.assertIn("stays in the rootfs", err.getvalue())

    def test_an_update_carries_the_file_left_in_the_rootfs(self):
        # Left in the rootfs, the next update keeps it as before the declaration.
        @contextlib.contextmanager
        def container_root(vmid, mount_stopped=True):
            yield self.rootfs
        with unittest.mock.patch("oci_carried_record.container_root", container_root):
            self.assertEqual(transaction.carried_volume_files(
                900, {"template": template(), "deployment": self.host}, ""), ["/app/server/.env"])


class Stacks(unittest.TestCase):
    def stack(self):
        recipe = template()
        recipe["compose_stack"] = {"services": [{"name": "app"}, {"name": "db"}]}
        return recipe

    def test_a_stack_recipe_that_declares_it_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not supported in a stack"):
            volume_files.entries(self.stack())
        self.assertEqual(stack_errors(self.stack()), ["proxmox/installer_profile/volume_files: not supported in a stack"])
        self.assertEqual(stack_errors(template()), [])
        with self.assertRaisesRegex(Exception, "not supported in a stack"):
            Catalog(ROOT).validate(self.stack(), required=False)

    def test_a_member_of_a_stack_is_refused_before_it_is_made(self):
        with self.assertRaisesRegex(ValueError, "not supported in a stack"):
            volume_files.check(template(), deployment(stack_managed=True))
        volume_files.check(template(), deployment())
        volume_files.check(template(files=()), deployment(stack_managed=True))
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        checked = script.index('oci_volume_files.py" check "$TEMPLATE_FILE" "$DEPLOYMENT_FILE"')
        self.assertLess(checked, script.index('\nCREATE_ARGS=(\n  "$VMID" "$ARCHIVE_VOLUME"'))

    def test_no_stack_of_the_catalog_declares_it(self):
        catalog = Catalog(ROOT)
        for item in catalog.load_index()["applications"]:
            sources = [ROOT / "catalog" / name / f"{item['id']}.json" for name in ("apps", "overlays")]
            if item.get("curated_path"):
                sources.append(ROOT / item["curated_path"])
            if any(path.is_file() and '"volume_files"' in path.read_text() for path in sources):
                with self.subTest(item["id"]):
                    self.assertEqual(stack_errors(catalog.compose(item["id"])), [])


class Update(unittest.TestCase):
    def carried(self, files, config=""):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "app" / "server" / "storage").mkdir(parents=True)
            for name, content in files:
                path = Path(root, name)
                if content is None:
                    path.symlink_to("/app/server/storage/.env")
                else:
                    path.write_text(content)

            @contextlib.contextmanager
            def container_root(vmid, mount_stopped=True):
                yield Path(root)
            with unittest.mock.patch("oci_carried_record.container_root", container_root):
                return transaction.carried_volume_files(900, {"template": template(), "deployment": deployment()},
                                                        config)

    def test_an_installation_made_before_the_declaration_carries_its_file(self):
        self.assertEqual(self.carried([("app/server/.env", "LLM_PROVIDER='gemini'\n")]), ["/app/server/.env"])

    def test_an_installation_that_already_links_it_carries_nothing(self):
        self.assertEqual(self.carried([("app/server/.env", None)]), [])
        self.assertEqual(self.carried([]), [])

    def test_a_mount_of_the_live_container_keeps_holding_it(self):
        line = "lxc.mount.entry: /rpool/data/subvol-101-disk-1/.env app/server/.env none bind,create=file 0 0"
        self.assertEqual(self.carried([("app/server/.env", "stale defaults\n")], "arch: amd64\n" + line + "\n"), [])

    def test_the_update_carries_it_with_the_content_of_the_rootfs(self):
        source = inspect.getsource(transaction.apply)
        asked = source.index("carried_volume_files(vmid, candidate, before.decode())")
        self.assertLess(asked, source.index("rootfs_carry_room("))
        self.assertLess(asked, source.index("stop(vmid, record['deployment']"))
        self.assertLess(source.index("rootfs_carry_room("), source.index("keep_rootfs_content(vmid, carried"))


class SavedRecipes(unittest.TestCase):
    def saved(self):
        recipe = json.loads((ROOT / "catalog" / "apps" / "anythingllm.json").read_text())
        del recipe["proxmox"]["installer_profile"]["volume_files"]
        return recipe

    def test_a_recipe_saved_before_the_declaration_follows_the_catalog(self):
        recipe = self.saved()
        transaction.current_recipe(recipe)
        self.assertEqual(recipe["proxmox"]["installer_profile"]["volume_files"], [ENV])

    def test_a_definition_the_user_wrote_is_left_as_it_is(self):
        recipe = self.saved()
        recipe["proxmox"]["custom_definition"] = True
        state.follow_catalog_volume_files(recipe)
        self.assertNotIn("volume_files", recipe["proxmox"]["installer_profile"])

    def test_a_recipe_with_other_volumes_or_another_image_does_not_take_it(self):
        recipe = self.saved()
        recipe["container_contract"]["volumes"][0]["container_path"] = "/data"
        state.follow_catalog_volume_files(recipe)
        self.assertNotIn("volume_files", recipe["proxmox"]["installer_profile"])
        recipe = self.saved()
        recipe["container_contract"]["image"]["reference"] = "example/anythingllm:latest"
        state.follow_catalog_volume_files(recipe)
        self.assertNotIn("volume_files", recipe["proxmox"]["installer_profile"])

    def test_the_overlay_alone_is_enough(self):
        # A catalog whose generated recipe lost the copy of the overlay.
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        directory = work / "catalog"
        shutil.copytree(ROOT / "catalog", directory)
        generated = json.loads((directory / "apps" / "anythingllm.json").read_text())
        del generated["proxmox"]["installer_profile"]["volume_files"]
        (directory / "apps" / "anythingllm.json").write_text(json.dumps(generated))
        recipe = self.saved()
        with unittest.mock.patch.object(state, "active_catalog", return_value=directory):
            state.follow_catalog_volume_files(recipe)
        self.assertEqual(recipe["proxmox"]["installer_profile"]["volume_files"], [ENV])

    def test_an_explicit_declaration_is_kept(self):
        recipe = self.saved()
        recipe["proxmox"]["installer_profile"]["volume_files"] = []
        state.follow_catalog_volume_files(recipe)
        self.assertEqual(recipe["proxmox"]["installer_profile"]["volume_files"], [])


class Installer(unittest.TestCase):
    def test_the_link_is_made_once_the_volumes_and_the_carried_content_are_in_place(self):
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        linked = script.index("\nlink_volume_files\n")
        self.assertLess(script.index("\nrestore_carried_rootfs\n"), linked)
        self.assertLess(script.index('\nprepare_managed_format_directories "/var/lib/lxc/'), linked)
        self.assertLess(linked, script.index('translate "Starting the container..."'))

    def test_the_link_is_made_after_the_new_volumes_are_filled_from_the_image(self):
        # A new volume is filled only while it is empty: a file kept there
        # before would make the installation refuse to fill it.
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        profile = script[script.index("apply_installer_profile() {"):]
        self.assertIn("apply_volume_seeds || failed=1", profile[:profile.index("\n}\n")])
        self.assertLess(script.index("\napply_installer_profile\n"), script.index("\nlink_volume_files\n"))

    def test_the_installer_names_the_volumes_it_has_just_filled(self):
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        body = script[script.index("link_volume_files() {"):script.index("\nlink_volume_files\n")]
        self.assertIn('for target in "${VOLUME_SEEDED_NOW[@]}"; do', body)
        self.assertIn('filled+=(--filled-from-image "$target")', body)
        self.assertIn('link "${filled[@]}" "/var/lib/lxc/${VMID}/rootfs"', body)

    def test_the_command_takes_the_volumes_filled_from_the_image(self):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work)
        rootfs = work / "rootfs"
        (rootfs / "app" / "server" / "storage").mkdir(parents=True)
        (rootfs / "app" / "server" / ".env").write_text("FROM_IMAGE_ROOTFS=1\n")
        (rootfs / "app" / "server" / "storage" / ".env").write_text("FROM_IMAGE_VOLUME=1\n")
        (work / "template.json").write_text(json.dumps(template()))
        (work / "deployment.json").write_text(json.dumps(deployment()))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = volume_files.main(["link", "--filled-from-image", "/app/server/storage", str(rootfs),
                                        str(work / "template.json"), str(work / "deployment.json")])
        self.assertEqual(status, 0)
        self.assertEqual((rootfs / "app" / "server" / "storage" / ".env").read_text(), "FROM_IMAGE_ROOTFS=1\n")

    def test_check_again_does_not_seed_or_link_the_kept_container_again(self):
        # A kept container is only saved to be checked again once its
        # readiness checks start, after the file was linked; Check again
        # skips the steps that make the container, this one among them.
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        skipped = script.index("if [[ -n $RESUME_STATE ]]; then\n  resume_start\nelse\n")
        readiness = script.index("\nfi\n\nREADINESS_STAGE=1\n")
        for step in ("\nlink_volume_files\n", '"$SCRIPT_DIR/oci_volume_files.py" check',
                     "\napply_installer_profile\n"):
            self.assertLess(skipped, script.index(step))
            self.assertLess(script.index(step), readiness)
        saved = script[script.index("save_resume_state() {"):]
        self.assertIn("(( ${READINESS_STAGE:-0} == 1 ))", saved[:saved.index("\n}\n")])

    def test_what_the_user_is_told_reaches_the_screen(self):
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        body = script[script.index("link_volume_files() {"):script.index("\nlink_volume_files\n")]
        self.assertNotIn("oci_quiet python3", body)
        for kind in (volume_files.KEPT_PREVIOUS, volume_files.NOT_LINKED):
            self.assertIn(f"      {kind})\n        msg_warn ", body)

    def test_the_helper_is_shipped_with_the_installer(self):
        source = (ROOT / "src" / "proxmenux_oci" / "installer.py").read_text()
        self.assertEqual(source.count("'oci_volume_files.py'"), 2)


if __name__ == "__main__":
    unittest.main()
