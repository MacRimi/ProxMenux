"""A downloaded image archive is used only for the image it holds: the
reference it was downloaded for, the name its installer gave it and the digest
that was inspected. Deleting the downloaded image of an installation never
takes one another installed guest still uses.

Archives are real disposable OCI fixtures; guests, the registry and skopeo
are mocked."""
from contextlib import nullcontext, redirect_stdout
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oci_image_cache as cache  # noqa: E402
import oci_image_names  # noqa: E402
import oci_stack_replay  # noqa: E402
from oci_installation_state import image_from_archive  # noqa: E402
from test_stack_image_cache import archive_fixture  # noqa: E402

OLD = time.time() - 3 * cache.MIN_AGE_SECONDS
INSTALLER = (ROOT / "remote" / "install_oci.sh").read_text()


class CacheFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.root, self.folder = base / "instances", base / "cache"
        self.root.mkdir()
        self.folder.mkdir()
        pve = self.root.parent / "pve"
        (pve / "local/lxc").mkdir(parents=True)
        self.enterContext(patch.object(cache.instances, "PVE", pve))
        self.enterContext(patch.object(cache, "remove_leftovers"))
        self.existing = set()
        for name, value in (("guest_exists", None), ("cluster_guests", {})):
            patcher = (patch.object(cache.instances, name, side_effect=lambda vmid: vmid in self.existing)
                       if value is None else patch.object(cache.instances, name, return_value=value))
            patcher.start()
            self.addCleanup(patcher.stop)

    def archive(self, name, version, age=0, reference=None):
        path = self.folder / name
        archive_fixture(path, version)
        os.utime(path, (OLD - age, OLD - age))
        if reference:
            cache.note_reference(path, reference)
        return path

    def record(self, vmid, app_id, archive, reference="example/demo", exists=True, deployment=None):
        directory = self.root / str(vmid)
        directory.mkdir()
        (directory / "oci-compose.json").write_text(json.dumps({
            "schema_version": 1, "vmid": vmid, "installation_id": "00000000-0000-4000-8000-%012d" % vmid,
            "status": "installed",
            "template": {"id": app_id, "container_contract": {"image": {"reference": reference}}},
            "deployment": deployment or {},
            "observed": {"archive_path": str(archive), "image": {"architecture": "amd64"}}}))
        if exists:
            self.existing.add(vmid)

    def unused(self):
        return sorted(path.name for path, _ in cache.unused_archives(self.root))


class ArchiveReferenceTests(CacheFixture):
    def test_partial_registry_blocks_automatic_and_explicit_deletion_until_repaired(self):
        own = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        missing = self.archive("proxmenux-update-amd64-" + "e" * 64 + ".tar", "2")
        obsolete = self.archive("proxmenux-update-amd64-" + "a" * 64 + ".tar", "3")
        self.record(101, "image-demo", own)
        self.record(102, "image-other", missing)
        path = self.root / "102" / "oci-compose.json"
        saved = json.loads(path.read_text())
        config = cache.instances.PVE / "local/lxc/102.conf"
        marker = "#proxmenux-instance=" + saved["installation_id"]
        config.write_text(marker + "\n")
        path.unlink()
        for bad in (None, "{", json.dumps(dict(saved, installation_id="00000000-0000-4000-8000-000000000000")),
                    json.dumps(dict(saved, observed={}))):
            if bad is not None:
                path.write_text(bad)
            self.assertEqual(cache.prune(self.root, lock=False), [])
            self.assertEqual(cache.archives_of([101], self.root), {})
            self.assertTrue(missing.is_file() and obsolete.is_file())
        path.write_text(json.dumps(saved))
        for notes in (marker[:24], marker + "\n" + marker):
            config.write_text(notes)
            self.assertEqual(self.unused(), [])
            self.assertEqual(cache.archives_of([101], self.root), {})
        config.write_text(marker)
        self.assertEqual([p for p, _ in cache.prune(self.root, lock=False)], [obsolete])
        self.assertTrue(missing.is_file())
        self.assertEqual(cache.prune(self.root, lock=False), [])
        self.assertEqual(list(cache.archives_of([101], self.root)), [own])

    def test_clones_failed_and_unrecoverable_guests_do_not_block_cleanup(self):
        used = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        old = self.archive("proxmenux-update-amd64-" + "e" * 64 + ".tar", "2")
        self.record(101, "image-demo", used)
        configs = cache.instances.PVE / "local/lxc"
        mark = "#proxmenux-instance=00000000-0000-4000-8000-%012d\n"
        (configs / "101.conf").write_text(mark % 101)
        self.assertEqual(self.unused(), [old.name])
        (configs / "150.conf").write_text(mark % 101)
        self.assertEqual(self.unused(), [old.name])
        self.assertEqual(list(cache.archives_of([101], self.root)), [used])
        (configs / "160.conf").write_text(mark % 160)
        self.assertEqual(self.unused(), [])
        (self.root / ".unrecoverable.json").write_text(json.dumps({"160": "00000000-0000-4000-8000-%012d" % 160}))
        self.assertEqual(self.unused(), [old.name])
        self.record(170, "image-failed", None)
        path = self.root / "170" / "oci-compose.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), status="failed", observed=None)))
        (configs / "170.conf").write_text(mark % 170)
        self.assertEqual(self.unused(), [old.name])

    def test_non_oci_guest_and_snapshot_notes_do_not_block_cleanup(self):
        used = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        old = self.archive("proxmenux-update-amd64-" + "e" * 64 + ".tar", "2")
        self.record(101, "image-demo", used)
        config = cache.instances.PVE / "local/lxc/102.conf"
        config.write_text("hostname: plain\n[old]\n#proxmenux-instance=00000000-0000-4000-8000-000000000102\n")
        self.assertEqual(self.unused(), [old.name])
        config.unlink()
        config.mkdir()
        self.assertEqual(self.unused(), [])

    def test_references_have_one_spelling(self):
        for given, expected in (("postgres", "docker.io/library/postgres:latest"),
                                ("postgres:16", "docker.io/library/postgres:16"),
                                ("docker.io/library/postgres:16@sha256:" + "a" * 64, "docker.io/library/postgres:16"),
                                ("ghcr.io/owner/app", "ghcr.io/owner/app:latest"),
                                ("owner/app@sha256:" + "b" * 64, "docker.io/owner/app@sha256:" + "b" * 64),
                                ("localhost:5000/app:1", "localhost:5000/app:1")):
            with self.subTest(given=given):
                self.assertEqual(cache.normalized_reference(given), expected)

    def test_the_offline_fallback_installs_only_an_archive_of_the_same_image(self):
        # Generic stacks share the template id of a service name between stacks.
        mariadb = self.archive("image-db_amd64_" + "1" * 16 + ".tar", "1", age=60, reference="mariadb:11")
        self.archive("image-db_amd64_" + "2" * 16 + ".tar", "2", reference="postgres:16")
        self.archive("image-db_amd64_" + "3" * 16 + ".tar", "3")
        saved = cache.saved_archive(self.folder, "image-db", "amd64", "docker.io/library/mariadb:11")
        self.assertEqual(saved["archive"], str(mariadb))
        self.assertIsNone(cache.saved_archive(self.folder, "image-db", "amd64", "redis:7"))
        self.assertIsNone(cache.saved_archive(self.folder, "image-db", "amd64", "mariadb:10"))

    def test_an_archive_keeps_every_reference_of_its_image(self):
        path = self.archive("image-db_amd64_" + "1" * 16 + ".tar", "1", reference="postgres:16")
        cache.note_reference(path, "docker.io/library/postgres:16")
        cache.note_reference(path, "postgres:16.4")
        self.assertEqual(cache.noted_references(path),
                         ["docker.io/library/postgres:16", "docker.io/library/postgres:16.4"])

    def test_the_newest_archive_of_each_removed_image_is_kept(self):
        older = self.archive("image-db_amd64_" + "1" * 16 + ".tar", "1", age=120, reference="postgres:16")
        newer = self.archive("image-db_amd64_" + "2" * 16 + ".tar", "2", age=60, reference="postgres:16")
        self.archive("image-db_amd64_" + "3" * 16 + ".tar", "3", age=180, reference="mariadb:11")
        self.record(101, "image-db", newer, reference="postgres:16", exists=False)
        self.assertEqual(self.unused(), [older.name])

    def test_an_installed_image_does_not_take_the_kept_archive_of_another(self):
        used = self.archive("proxmenux-update-amd64-" + "d" * 64 + ".tar", "9")
        postgres = self.archive("image-db_amd64_" + "1" * 16 + ".tar", "1", reference="postgres:16")
        mariadb = self.archive("image-db_amd64_" + "2" * 16 + ".tar", "2", reference="mariadb:11")
        self.record(101, "image-db", used, reference="postgres:16")
        self.assertEqual(self.unused(), [postgres.name])
        self.assertTrue(mariadb.exists())

    def test_an_archive_from_before_references_follows_its_application(self):
        used = self.archive("proxmenux-update-amd64-" + "d" * 64 + ".tar", "9")
        legacy = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        self.record(101, "image-demo", used)
        self.assertEqual(self.unused(), [legacy.name])

    def test_an_archive_without_a_noted_reference_is_not_kept_for_reinstall(self):
        # It is never installed without the registry, so both sides agree.
        legacy = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        self.record(101, "image-other", self.archive("image-other_amd64_" + "2" * 16 + ".tar", "2"))
        self.assertEqual(self.unused(), [legacy.name])
        self.assertIsNone(cache.saved_archive(self.folder, "image-demo", "amd64", "example/demo"))

    def test_removing_an_installation_notes_its_archive_for_an_offline_reinstall(self):
        archive = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        record = {"template": {"id": "image-demo", "container_contract": {"image": {"reference": "example/demo:2"}}},
                  "observed": {"archive_path": str(archive)}}
        self.assertIsNone(cache.keep_for_reinstall(record))
        self.assertEqual(cache.noted_references(archive), ["docker.io/example/demo:2"])
        self.assertEqual(self.unused(), [])
        saved = cache.saved_archive(self.folder, "image-demo", "amd64", "example/demo:2")
        self.assertEqual(saved["archive"], str(archive))

    def test_prune_notes_installed_archives_and_forgets_stale_notes(self):
        installed = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        self.record(101, "image-demo", installed, reference="example/demo:2")
        stale = self.folder / (".image-gone_amd64_" + "2" * 16 + ".tar.reference")
        stale.write_text(json.dumps({"references": ["docker.io/example/gone:latest"]}))
        removed = cache.prune(self.root, lock=False)
        self.assertEqual(removed, [])
        self.assertEqual(cache.noted_references(installed), ["docker.io/example/demo:2"])
        self.assertFalse(stale.exists())

    def test_a_removed_archive_takes_its_references_with_it(self):
        used = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1", reference="example/demo")
        old = self.archive("proxmenux-update-amd64-" + "e" * 64 + ".tar", "2")
        cache.note_reference(old, "example/demo")
        self.record(101, "image-demo", used)
        self.assertEqual([path for path, _ in cache.prune(self.root, lock=False)], [old])
        self.assertFalse(cache.reference_file(old).exists())
        self.assertTrue(cache.reference_file(used).exists())


class NativeStackGroupTests(CacheFixture):
    def native(self, role="application"):
        return {"archive_volume": f"local:vztmpl/image-nextcloud-{role}_amd64_{'a' * 16}.tar",
                "replay_profile": {"adapter": "install_nextcloud_stack.sh", "role": role}}

    def test_the_group_is_the_installers_archive_name(self):
        self.assertEqual(oci_image_names.archive_group({"deployment": self.native()}), "image-nextcloud-application")
        self.assertEqual(oci_image_names.archive_group({"deployment": {"archive_group": "image-immich-postgres"}}),
                         "image-immich-postgres")
        self.assertIsNone(oci_image_names.archive_group({"deployment": {"template_storage": "local"}}))
        self.assertEqual(cache.cache_group({"template": {"id": "image-demo"}, "deployment": {}}), "image-demo")

    def test_an_installed_stack_member_does_not_keep_its_old_archives(self):
        used = self.archive("proxmenux-update-amd64-" + "d" * 64 + ".tar", "9")
        old = self.archive("image-nextcloud-application_amd64_" + "1" * 16 + ".tar", "1")
        self.record(101, "image-nextcloud-stack-application", used, reference="nextcloud:apache",
                    deployment=self.native())
        self.assertEqual(self.unused(), [old.name])

    def test_removing_an_updated_member_links_its_archive_under_the_installers_name(self):
        digest = "f" * 64
        update = self.archive(f"proxmenux-update-amd64-{digest}.tar", "4")
        target = cache.keep_for_reinstall({
            "template": {"id": "image-nextcloud-stack-database",
                         "container_contract": {"image": {"reference": "postgres:16"}}},
            "deployment": self.native("database"), "observed": {"archive_path": str(update)}})
        self.assertEqual(target.name, f"image-nextcloud-database_amd64_{digest[:16]}.tar")
        self.assertEqual(cache.noted_references(target), ["docker.io/library/postgres:16"])

    def test_the_translated_member_keeps_the_group(self):
        record = {
            "vmid": 101, "template": {"id": "image-nextcloud-stack-application",
                                      "container_contract": {"image": {"reference": "nextcloud:apache"}}},
            "deployment": dict(self.native(), rootfs_replay={"adapter": "install_nextcloud_stack.sh"}),
            "observed": {"image": {"architecture": "amd64", "manifest_digest": "sha256:" + "c" * 64}}}
        projection = {"deployment": {"mounts": [], "resources": {}}, "preserved_native": {}}
        with patch.object(oci_stack_replay, "normalize", return_value=projection):
            translated = oci_stack_replay.portable_record(record, {})
        self.assertEqual(translated["deployment"]["archive_group"], "image-nextcloud-application")
        self.assertNotIn("archive_volume", translated["deployment"])
        self.assertEqual(cache.cache_group(translated), "image-nextcloud-application")


class DownloadedImageRemovalTests(CacheFixture):
    def test_an_archive_another_installed_guest_uses_is_not_offered(self):
        shared = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        own = self.archive("image-other_amd64_" + "2" * 16 + ".tar", "2")
        self.record(101, "image-demo", shared)
        self.record(102, "image-demo", shared)
        self.record(103, "image-other", own)
        self.assertEqual(cache.archives_of([101], self.root), {})
        self.assertEqual(list(cache.archives_of([103], self.root)), [own])
        self.assertEqual(list(cache.archives_of([101, 102], self.root)), [shared])

    def test_the_archive_of_a_removed_guest_does_not_count(self):
        shared = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        self.record(101, "image-demo", shared)
        self.record(102, "image-demo", shared, exists=False)
        self.assertEqual(list(cache.archives_of([101], self.root)), [shared])

    def test_nothing_is_offered_while_the_guests_cannot_be_listed(self):
        own = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1")
        self.record(101, "image-demo", own)
        with patch.object(cache.instances, "cluster_guests", return_value=None):
            self.assertEqual(cache.archives_of([101], self.root), {})

    def test_only_archives_actually_deleted_are_reported(self):
        first = self.archive("image-demo_amd64_" + "1" * 16 + ".tar", "1", reference="example/demo")
        second = self.archive("image-other_amd64_" + "2" * 16 + ".tar", "2")
        self.record(101, "image-demo", first)
        self.record(102, "image-other", second)
        real_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if path == second:
                raise PermissionError("busy")
            return real_unlink(path, *args, **kwargs)

        output = io.StringIO()
        with patch.object(cache.instances, "ROOT", self.root), \
                patch.object(cache.instances, "locked", side_effect=lambda *a, **k: nullcontext()), \
                patch.object(Path, "unlink", unlink), redirect_stdout(output):
            self.assertEqual(cache.main(["remove", "101", "102"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result, {"archives": [{"path": str(first), "size": result["freed"]}],
                                  "freed": result["freed"]})
        self.assertFalse(first.exists())
        self.assertFalse(cache.reference_file(first).exists())
        self.assertTrue(second.exists())


class RegistryRefusalTests(unittest.TestCase):
    def test_a_registry_that_answered_and_refused_stops_the_installation(self):
        for errors in (b'Error: reading manifest latest in docker.io/example/app: manifest unknown',
                       b'Error: requested access to the resource is denied',
                       b'Error: unauthorized: authentication required',
                       b'Error: choosing an image from manifest list docker://example/app:latest: '
                       b'no image found in manifest list for architecture "arm64", variant "v8", OS "linux"'):
            with self.subTest(errors=errors):
                self.assertTrue(cache.registry_refusal(errors))

    def test_a_registry_that_cannot_be_reached_lets_a_kept_image_stand_in(self):
        for errors in (b'dial tcp: lookup registry-1.docker.io: no such host',
                       b'Error: toomanyrequests: You have reached your pull rate limit',
                       b'reading manifest latest: received unexpected HTTP status: 429 Too Many Requests',
                       b'Get "https://registry-1.docker.io/v2/": dial tcp 1.2.3.4:443: i/o timeout',
                       b'Error: something nobody has classified', b''):
            with self.subTest(errors=errors):
                self.assertIsNone(cache.registry_refusal(errors))

    def test_the_installer_reports_a_refusal_before_looking_for_a_kept_image(self):
        branch = INSTALLER[INSTALLER.index('if INSPECT=$(resolve_image_manifest'):]
        self.assertLess(branch.index('registry-refusal "$INSPECT_ERRORS"'), branch.index('oci_image_cache.py" saved'))
        self.assertIn('saved "$ARCHIVE_DIR" "$APP_ID" "$ARCH" "$IMAGE_REF"', branch)


class InspectedImageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.archive = self.directory / ("image-demo_amd64_" + "1" * 16 + ".tar")
        self.image = archive_fixture(self.archive, "1")
        self.other = archive_fixture(self.directory / "other.tar", "2")

    def test_an_archive_matches_the_image_the_registry_described(self):
        index = {"Digest": "sha256:" + "a" * 64, "Layers": self.image["layers"]}
        self.assertTrue(cache.matches_inspection(self.archive, index, "amd64"))
        self.assertTrue(cache.matches_inspection(self.archive, {"Digest": self.image["manifest_digest"]}, "amd64"))
        self.assertFalse(cache.matches_inspection(self.archive, dict(index, Layers=self.other["layers"]), "amd64"))
        self.assertFalse(cache.matches_inspection(self.archive, index, "arm64"))
        self.assertFalse(cache.matches_inspection(self.archive, {"Digest": "sha256:" + "a" * 64}, "amd64"))
        # A layer served uncompressed is compressed by the copy.
        plain = cache.diff_ids(self.archive, self.image["config_digest"])
        other_plain = cache.diff_ids(self.directory / "other.tar", self.other["config_digest"])
        self.assertNotEqual(plain, self.image["layers"])
        self.assertTrue(cache.matches_inspection(self.archive, dict(index, Layers=plain), "amd64"))
        self.assertFalse(cache.matches_inspection(self.archive, dict(index, Layers=other_plain), "amd64"))
        broken = self.directory / "broken.tar"
        broken.write_bytes(b"not an archive")
        self.assertFalse(cache.matches_inspection(broken, index, "amd64"))


def download_function():
    start = INSTALLER.index('PULL_NAME=${SKOPEO_IMAGE_REF%@sha256:*}')
    body = INSTALLER.index('download_and_verify_archive() {', start)
    return INSTALLER[start:INSTALLER.index('\n}\n', body) + 3]


@unittest.skipUnless(shutil.which("bash"), "bash is required")
class InstallerDownloadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.fixture = self.directory / "fixture.tar"
        self.image = archive_fixture(self.fixture, "1")
        self.other = archive_fixture(self.directory / "other.tar", "2")

    def run_download(self, layers):
        archive = self.directory / ("image-demo_amd64_" + "a" * 16 + ".tar")
        calls = self.directory / "skopeo.calls"
        script = f'''
set -Eeuo pipefail
SCRIPT_DIR={ROOT / "remote"}
ARCH=amd64 APP_ID=image-demo IMAGE_REF=example/demo:latest SKOPEO_IMAGE_REF=example/demo:latest
DIGEST=sha256:{"a" * 64} TOTAL_LAYER_BYTES=0 TOTAL_LAYER_COUNT=1 OCI_LOG= VMID=120
ARCHIVE_PATH={archive}
INSPECT=$(cat {self.directory / "inspect.json"})
translate() {{ printf '%s' "$1"; }}
msg_progress() {{ :; }}; msg_ok() {{ :; }}; msg_warn() {{ :; }}; oci_log() {{ :; }}
oci_verify_archive() {{ return 0; }}
stat() {{ wc -c <"${{@: -1}}" | tr -d ' '; }}
sleep() {{ :; }}
skopeo() {{
  printf '%s\\n' "$*" >>{calls}
  printf 'TMPDIR=%s\\n' "$TMPDIR" >>{calls}
  local target=${{@: -1}}; target=${{target#oci-archive:}}; target=${{target%:*}}
  cp {self.fixture} "$target"
}}
{download_function()}
download_and_verify_archive 1
'''
        (self.directory / "inspect.json").write_text(json.dumps({"Digest": "sha256:" + "a" * 64, "Layers": layers}))
        env = dict(os.environ, PYTHONPATH=str(ROOT / "remote"))
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
        return result, archive, calls.read_text() if calls.exists() else ""

    def test_the_image_is_copied_by_the_inspected_digest(self):
        result, archive, calls = self.run_download(self.image["layers"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("docker://example/demo@sha256:" + "a" * 64 + " ", calls)
        self.assertNotIn("docker://example/demo:latest", calls)
        self.assertEqual(image_from_archive(archive)["layers"], self.image["layers"])
        work = re.search(r"^TMPDIR=(.*)$", calls, re.M).group(1)
        self.assertRegex(Path(work).name, r"^proxmenux-oci-download-120\.")
        self.assertFalse(Path(work).exists())

    def test_a_download_of_another_image_is_not_kept(self):
        result, archive, _ = self.run_download(self.other["layers"])
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(archive.exists())
        self.assertEqual([p.name for p in self.directory.glob("*.partial.*")], [])


class StackInstallerTests(unittest.TestCase):
    def test_dedicated_stack_installers_copy_and_check_the_inspected_image(self):
        for name in ("nextcloud", "paperless", "tandoor", "immich"):
            with self.subTest(name=name):
                text = (ROOT / "remote" / f"install_{name}_stack.sh").read_text()
                self.assertIn('"docker://${pull_name}@${digest}"', text)
                self.assertNotIn('"docker://${transport_image}"', text)
                self.assertIn('archive_is_image "$partial" "$inspect"', text)
                self.assertIn('archive_is_image "$archive_path" "$inspect" && oci_verify_archive', text)


if __name__ == "__main__":
    unittest.main()
