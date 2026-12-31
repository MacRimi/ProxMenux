"""A kernel loaded in memory is started by a plain reboot too, so the fast
reboot option only loads one when reboot-quick is used, and a Proxmox update
releases the previous kernel that older setups load at boot."""
from pathlib import Path
import os
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CUSTOM = ROOT / "scripts/post_install/customizable_post_install.sh"
UNINSTALL = ROOT / "scripts/post_install/uninstall-tools.sh"
COMMON = ROOT / "scripts/global/common-functions.sh"
QUICK = "alias reboot-quick='systemctl start kexec-pve.service && systemctl kexec'"
OLD_ALIAS = "alias reboot-quick='systemctl kexec'"
OLD_UNIT = ("[Unit]\nDescription=Loading new kernel into memory\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\n"
            "ExecStart=/sbin/kexec -d -l /boot/pve/vmlinuz\n\n[Install]\nWantedBy=default.target\n")
STUBS = r'''
translate() { printf '%s' "$1"; }
msg_info() { :; }; msg_info2() { :; }; msg_success() { :; }; msg_warn() { :; }
msg_ok() { printf 'ok: %s\n' "$1"; }
register_tool() { printf 'register %s %s\n' "$1" "$2"; }
pmx_journal_context() { :; }; pmx_apply_setting() { :; }; pmx_record_execution() { :; }
pmx_install_pkg() { :; }; apt-get() { :; }; dpkg() { return 0; }
pmx_write_file() { cat > "$1"; }
pmx_append_file() { cat >> "$1"; }
pmx_edit_file() { sed "$2" "$1" > "$1.new" && mv "$1.new" "$1"; }
pmx_remove_file() { rm -f "$1"; }
pmx_disable_service() { printf 'disable %s\n' "$1"; rm -f "$HOST/enabled" "$HOST/active"; }
kexec() { printf 'kexec %s\n' "$*" >> "$HOST/calls"; }
uname() { printf '%s\n' "$RUNNING"; }
systemctl() {
    case "$1" in
        is-enabled) if [[ -e $HOST/enabled ]]; then echo enabled; else echo static; fi ;;
        is-active) [[ -e $HOST/active ]] ;;
        *) printf 'systemctl %s\n' "$*" >> "$HOST/calls" ;;
    esac
}
'''


def function(path, name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", path.read_text(), re.M | re.S).group(0)


class KexecQuickReboot(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.host = Path(folder.name)
        self.unit = self.host / "kexec-pve.service"
        self.profile = self.host / ".bash_profile"
        (self.host / "boot").mkdir()

    def run_function(self, path, name, running="6.17.1-1-pve"):
        body = function(path, name).replace("/etc/systemd/system/kexec-pve.service", str(self.unit)) \
            .replace("/root/.bash_profile", str(self.profile))
        calls = self.host / "calls"
        calls.write_text("")
        result = subprocess.run(["bash", "-c", f"{STUBS}\n{body}\n{name}"], text=True, capture_output=True,
                                env={**os.environ, "HOST": str(self.host), "RUNNING": running,
                                     "PMX_KEXEC_LOADED": str(self.host / "loaded"),
                                     "PMX_BOOT_KERNEL": str(self.host / "boot/vmlinuz")})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout + calls.read_text()

    def test_a_new_setup_loads_no_kernel_until_reboot_quick(self):
        output = self.run_function(CUSTOM, "enable_kexec")
        unit = self.unit.read_text()
        self.assertNotIn("[Install]", unit)
        self.assertNotIn("RemainAfterExit", unit)
        self.assertIn("kexec -l /boot/pve/vmlinuz --initrd=/boot/pve/initrd.img --reuse-cmdline", unit)
        self.assertNotIn("systemctl enable", output)
        self.assertNotIn("systemctl start", output)
        self.assertEqual(self.profile.read_text(), QUICK + "\n")
        self.assertIn("register kexec true", output)

    def test_an_older_setup_is_converted_once(self):
        # One disabled by hand still holds the kernel of this boot.
        for marker in ("enabled", "active"):
            with self.subTest(marker=marker):
                self.convert(marker)

    def convert(self, marker):
        self.unit.write_text(OLD_UNIT)
        self.profile.write_text(f"export A=1\n{OLD_ALIAS}\n")
        (self.host / marker).touch()
        output = self.run_function(CUSTOM, "enable_kexec")
        self.assertIn("disable kexec-pve.service", output)
        self.assertIn("kexec -u", output)
        self.assertNotIn("[Install]", self.unit.read_text())
        self.assertEqual(self.profile.read_text(), f"export A=1\n{QUICK}\n")
        before = self.unit.read_text()
        again = self.run_function(CUSTOM, "enable_kexec")
        self.assertNotIn("disable", again)
        self.assertNotIn("kexec -u", again)
        self.assertEqual((self.unit.read_text(), self.profile.read_text()), (before, f"export A=1\n{QUICK}\n"))

    def test_the_uninstaller_removes_either_alias_and_the_loaded_kernel(self):
        for alias in (OLD_ALIAS, QUICK):
            with self.subTest(alias=alias):
                self.unit.write_text(OLD_UNIT)
                self.profile.write_text(f"export A=1\n{alias}\nalias reboot-quick='mine'\n")
                output = self.run_function(UNINSTALL, "uninstall_kexec")
                self.assertIn("kexec -u", output)
                self.assertFalse(self.unit.exists())
                self.assertEqual(self.profile.read_text(), "export A=1\nalias reboot-quick='mine'\n")

    def release(self, loaded="1", active=True, installed="6.17.2-1-pve"):
        (self.host / "loaded").write_text(loaded + "\n")
        (self.host / "active").unlink(missing_ok=True)
        if active:
            (self.host / "active").touch()
        kernel = self.host / f"boot/vmlinuz-{installed}"
        kernel.touch()
        link = self.host / "boot/vmlinuz"
        link.unlink(missing_ok=True)
        link.symlink_to(kernel)
        return self.run_function(COMMON, "pmx_release_preloaded_kernel")

    def test_an_update_releases_only_an_older_kernel_loaded_by_the_service(self):
        output = self.release()
        self.assertIn("kexec -u\nsystemctl stop kexec-pve.service", output)
        self.assertEqual(self.release(loaded="0"), "")
        self.assertEqual(self.release(active=False), "")
        self.assertEqual(self.release(installed="6.17.1-1-pve"), "")

    def test_every_update_path_releases_it_and_can_find_the_function(self):
        for name in ("global/update-pve-safe", "global/update-pve8", "global/update-pve9_2", "global/update-pbs",
                     "utilities/pbs_update", "utilities/upgrade_pve8_to_pve9"):
            with self.subTest(name=name):
                source = (ROOT / f"scripts/{name}.sh").read_text()
                self.assertEqual(len(re.findall(r"^\s*pmx_release_preloaded_kernel$", source, re.M)), 1)
                self.assertRegex(source, r"source \"\$LOCAL_SCRIPTS/global/common-functions\.sh\"")


if __name__ == "__main__":
    unittest.main()
