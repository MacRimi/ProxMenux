"""A change that waits for the next boot is recorded where the Monitor reads
it, and the user is asked whether to restart now."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
UTILS = ROOT / "scripts/utils.sh"
SETUP = ROOT / "scripts/global/log2ram_setup.sh"
WRAPPER = ROOT / "scripts/post_install/update_post_install_function.sh"


def function(path, name):
    source = path.read_text()
    return name + "() {" + source.split(name + "() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class RebootOffer(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run_dir = Path(folder.name)

    def run_bash(self, body, answer=1):
        script = ("translate() { printf '%s' \"$1\"; }\nmsg_warn() { echo \"WARN $1\"; }\n"
                  "msg_info2() { echo \"INFO $1\"; }\nreboot() { echo REBOOTED; }\n"
                  f"hybrid_whiptail_yesno() {{ echo \"ASKED $2\"; return {answer}; }}\n"
                  + function(UTILS, "pmx_mark_reboot_required") + function(UTILS, "pmx_offer_reboot") + body)
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10,
                                env={"PATH": "/usr/bin:/bin", "PMX_RUN_DIR": str(self.run_dir)})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_change_is_recorded_once_beside_the_debian_marker(self):
        self.run_bash('pmx_mark_reboot_required log2ram; pmx_mark_reboot_required log2ram\n')
        self.assertTrue((self.run_dir / "reboot-required").exists())
        self.assertEqual((self.run_dir / "reboot-required.pkgs").read_text(), "ProxMenux: log2ram\n")

    def test_declining_keeps_the_record_and_does_not_reboot(self):
        output = self.run_bash('pmx_offer_reboot log2ram\n', answer=1)
        self.assertIn("ASKED Some changes require a reboot", output)
        self.assertNotIn("REBOOTED", output)
        self.assertIn("INFO You can reboot later manually.", output)
        self.assertIn("ProxMenux: log2ram", (self.run_dir / "reboot-required.pkgs").read_text())

    def test_accepting_reboots(self):
        self.assertIn("REBOOTED", self.run_bash('pmx_offer_reboot log2ram\n', answer=0))

    def test_the_update_wrapper_offers_the_reboot_its_tools_ask_for(self):
        text = WRAPPER.read_text()
        self.assertIn('NECESSARY_REBOOT=0\n    set +e\n    "$fn"', text)
        self.assertIn('pmx_offer_reboot', text)


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class Log2RamRebootPending(unittest.TestCase):
    def pending(self, folders):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "var/log"
            log.mkdir(parents=True)
            for name, kind in folders.items():
                if kind == "folder":
                    (log / name).mkdir()
                else:
                    (log / name).symlink_to(f"/var/hdd.{name}")
            script = function(SETUP, "pmx_log2ram_reboot_pending") + "pmx_log2ram_reboot_pending"
            return subprocess.run(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", "PMX_L2R_ROOT": folder},
                                  timeout=10).returncode == 0

    def test_a_folder_still_in_ram_needs_the_boot(self):
        self.assertTrue(self.pending({"journal": "link", "pve": "link", "proxmox-backup": "folder"}))

    def test_everything_on_disk_needs_no_reboot(self):
        self.assertFalse(self.pending({"journal": "link", "pve": "link"}))


if __name__ == "__main__":
    unittest.main()
