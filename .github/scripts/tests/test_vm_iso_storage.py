"""Exercise the VM ISO selectors with isolated PVE storage and no network."""
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
VM = ROOT / "scripts/vm"


class IsoStorageTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.dest = self.root / "nas" / "custom ISO dir"
        self.dest.mkdir(parents=True)
        (self.root / "local").mkdir()
        self.status = self.root / "status"
        self.status.write_text("Name Type Status Total Used Available %\n"
                               "local dir active 200 190 10 95%\n"
                               "offline nfs inactive 0 0 0 0%\n"
                               "nas nfs active 20000000 100 19999900 0%\n")

    def wizard(self, body, success=True):
        # Skip the installed host's utils, language setup and menu entry points.
        functions = (ROOT / "scripts/global/iso_storage_helpers.sh").read_text()
        for script, start in (("select_linux_iso", "function select_linux_iso_official"),
                              ("select_nas_iso", "function _has_curl"),
                              ("vm_creator", "function mount_iso_to_vm"),
                              ("uupdump_creator", "function run_uupdump_creator")):
            text = (VM / f"{script}.sh").read_text()
            functions += "\n" + text[text.index(start):] + "\n"
        harness = r'''
WORK=$PWD
translate() { printf '%s' "$1"; }
msg_ok() { :; }
msg_warn() { :; }
msg_success() { :; }
msg_error() { echo "$*" >&2; }
curl() { return 1; }
pvesm() {
    case "$1" in
      status) [[ "$2 $3" == "-content iso" ]] || return 1; cat "$WORK/status" ;;
      path)
        case "$2" in
          nas:iso/*) printf '%s/nas/custom ISO dir/%s\n' "$WORK" "${2#*:iso/}" ;;
          local:iso/*) printf '%s/local/%s\n' "$WORK" "${2#*:iso/}" ;;
          *) return 1 ;;
        esac ;;
      *) return 1 ;;
    esac
}
dialog() {
    echo "$*" >> dialog.log
    [[ "$CHOICE_STORAGE" != cancel ]] || return 1
    if [[ "$2" == --inputbox ]]; then
        [[ "$SCRATCH" != cancel ]] || return 1
        echo "${SCRATCH:-${!#}}" >&2
        return 0
    fi
    echo "${CHOICE_STORAGE:-nas}" >&2
}
wget() {
    while [[ "$1" != -O ]]; do shift || return 1; done
    echo "$PWD/$2" > "$WORK/download.log"
    printf '%s' "${PAYLOAD-image}" > "$2"
    if [[ "$OFFLINE" == yes ]]; then : > "$WORK/status"; fi
    if [[ "$CONCURRENT" == yes ]]; then echo "other" > "$ISO_PATH"; fi
    return "${WGET_RC:-0}"
}
qm() { echo "$*" >> qm.log; }
apt-get() { exit 97; }
show_proxmenux_logo() { :; }
whiptail() { echo "https://example.test/download?id=123&pack=en-us&edition=pro" >&2; }
cabextract() { :; }
wimlib-imagex() { :; }
genisoimage() { :; }
chntpw() { :; }
aria2c() { echo "list" > download-list.txt; mkdir -p UUPs; }
tar() {
    printf '#!/bin/bash\n[[ "$TMPDIR/uup-temp" == "$PWD" ]] || exit 98\nprintf windows > built.ISO\nexit %s\n' \
        "${CONVERTER_RC:-0}" > "$CONVERTER/convert.sh"
}
'''
        result = subprocess.run(["bash", "-c", functions + harness + body],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                cwd=self.root, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_linux_and_nas_resolve_empty_custom_storage_by_volid(self):
        for pick in ("select_linux_iso_official 'Alpine Linux'", "VM_PRESET=truenas-scale; select_nas_iso"):
            with self.subTest(pick=pick):
                result = self.wizard(pick + r''' || exit 1
echo "$ISO_VOLID"
echo "$ISO_PATH"
mount_iso_to_vm 123 "$ISO_PATH" ide2 "$ISO_VOLID"
''')
                volid, path = result.splitlines()
                self.assertEqual(Path(path).parent, self.dest)
                self.assertEqual(volid, f"nas:iso/{Path(path).name}")
                self.assertIn(f"-ide2 {volid},media=cdrom", (self.root / "qm.log").read_text())
                self.assertNotIn("offline", (self.root / "dialog.log").read_text())

    def test_single_storage_needs_no_dialog(self):
        self.status.write_text("Name Type Status\nnas nfs active\n")
        self.assertEqual(self.wizard("select_linux_iso_official 'Alpine Linux' && echo \"$ISO_VOLID\"").split(":")[0], "nas")
        self.assertFalse((self.root / "dialog.log").exists())

    def test_cancel_invalid_or_no_storage_never_falls_back_to_local(self):
        for choice in ("cancel", "offline"):
            self.wizard(f"CHOICE_STORAGE={choice}; select_linux_iso_official 'Alpine Linux'", False)
        self.status.write_text("Name Type Status\nnas nfs inactive\n")
        self.wizard("select_linux_iso_official 'Alpine Linux'", False)
        self.assertFalse((self.root / "download.log").exists())
        self.assertFalse(list((self.root / "local").iterdir()))

    DOWNLOAD = '''
iso_select_download virtio-win.iso ISO_VOLID ISO_PATH || exit 1
download_vm_iso https://example.test/virtio-win.iso "$ISO_PATH" "$ISO_VOLID" || exit 1
mount_iso_to_vm 123 "$ISO_PATH" ide3 "$ISO_VOLID"
'''

    def test_driver_download_and_retry_after_failed_transfer(self):
        image = self.dest / "virtio-win.iso"
        image.write_text("original")
        for error in ("WGET_RC=8", "PAYLOAD=''"):
            self.wizard(error + "\n" + self.DOWNLOAD, False)
            self.assertEqual(image.read_text(), "original")
            self.assertEqual(list(self.dest.iterdir()), [image])
            self.assertFalse((self.root / "qm.log").exists())
        self.wizard(self.DOWNLOAD)
        self.assertIn(str(self.dest) + "/virtio-win.iso.part.", (self.root / "download.log").read_text())
        self.assertEqual(image.read_text(), "image")
        self.assertIn("-ide3 nas:iso/virtio-win.iso,media=cdrom", (self.root / "qm.log").read_text())

    def test_concurrent_file_is_not_overwritten(self):
        self.wizard("CONCURRENT=yes\n" + self.DOWNLOAD, False)
        self.assertEqual((self.dest / "virtio-win.iso").read_text(), "other\n")
        self.assertFalse((self.root / "qm.log").exists())

    def test_mount_goes_offline_during_download(self):
        self.wizard("OFFLINE=yes\n" + self.DOWNLOAD, False)
        self.assertFalse(list(self.dest.iterdir()))
        self.assertFalse(list((self.root / "local").iterdir()))
        self.assertFalse((self.root / "qm.log").exists())

    def test_missing_storage_directory_or_symlink_never_uses_another_path(self):
        elsewhere = self.root / "local" / "virtio-win.iso"
        elsewhere.write_text("untouched")
        link = self.dest / "virtio-win.iso"
        link.symlink_to(elsewhere)
        self.wizard(self.DOWNLOAD, False)
        self.assertEqual(elsewhere.read_text(), "untouched")
        link.unlink()
        self.dest.rmdir()
        self.wizard(self.DOWNLOAD, False)
        self.assertFalse((self.root / "download.log").exists())
        self.assertFalse(self.dest.exists())

    def test_uup_cancel_and_explicit_scratch_folder(self):
        self.wizard("SCRATCH=cancel; run_uupdump_creator", False)
        self.assertFalse((self.root / "download.log").exists())
        self.wizard('SCRATCH="$WORK/scratch"; run_uupdump_creator')
        self.assertIn("/scratch/.proxmenux-uup.", (self.root / "download.log").read_text())
        self.assertFalse(list((self.root / "scratch").iterdir()))
        self.assertEqual((self.dest / "built.ISO").read_text(), "windows")

    def test_uup_build_returns_its_file_and_only_cleans_its_own_work(self):
        old = self.dest / "old.iso"
        old.write_text("existing")
        keep = self.dest / "uup-converter"
        keep.mkdir()
        self.wizard("CONVERTER_RC=1; run_uupdump_creator", False)
        self.assertEqual(set(self.dest.iterdir()), {old, keep})
        output = self.wizard('run_uupdump_creator && echo "$ISO_VOLID|$ISO_PATH|$OS_TYPE"')
        image = self.dest / "built.ISO"
        self.assertEqual(output, f"nas:iso/built.ISO|{image}|2")
        self.assertIn(str(self.dest) + "/.proxmenux-uup.", (self.root / "download.log").read_text())
        self.assertEqual(image.read_text(), "windows")
        image.write_text("other")
        self.wizard("run_uupdump_creator", False)
        self.assertEqual(image.read_text(), "other")
        self.assertEqual(set(self.dest.iterdir()), {old, keep, image})


if __name__ == "__main__":
    unittest.main()
