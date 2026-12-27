"""The GPU flows know an Intel iGPU whose SR-IOV ProxMenux manages: the state
file marks the PF before its VFs exist, the iGPU's nodes are found by its PCI
address whatever their numbers, xe is kept off an iGPU given whole to a VM,
and the plain LXC wizard shares the managed PF but never a VF."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
HELPERS = ROOT / "scripts/global/pci_passthrough_helpers.sh"
SCRIPTS = ROOT / "scripts/gpu_tpu"
sys.path.insert(0, str(ROOT / "scripts/lxc"))


def bash_ok():
    bash = shutil.which("bash")
    if not bash:
        return False
    done = subprocess.run([bash, "-c", "((BASH_VERSINFO[0] >= 4))"], check=False)
    return done.returncode == 0


@unittest.skipUnless(bash_ok(), "bash 4 or newer is needed")
class HelperTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "igpu-sriov.conf"
        self.sys = self.root / "sys"
        self.dev = self.root / "dev"
        self.bin = self.root / "bin"
        (self.sys / "bus/pci/devices").mkdir(parents=True)
        (self.dev / "dri/by-path").mkdir(parents=True)
        self.bin.mkdir()
        self.aliases = ""

    def run_helper(self, script, *args):
        modinfo = self.bin / "modinfo"
        modinfo.write_text("#!/bin/sh\nprintf '%s' \"$MODINFO_ALIASES\"\n")
        modinfo.chmod(0o755)
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "PROXMENUX_IGPU_SRIOV_STATE": str(self.state),
               "PROXMENUX_SYSFS_ROOT": str(self.sys), "PROXMENUX_DEV_ROOT": str(self.dev),
               "MODINFO_ALIASES": self.aliases}
        done = subprocess.run(["bash", "-c", f'source "{HELPERS}"; {script}', "bash", *args],
                              capture_output=True, text=True, env=env, check=False)
        self.assertEqual(done.stderr, "")
        return done

    def managed(self, *bdf):
        return self.run_helper('_pci_sriov_managed "$@" && echo yes || echo no', *bdf).stdout.strip()

    def pci(self, bdf, vendor, device, klass, driver=None):
        path = self.sys / "bus/pci/devices" / bdf
        path.mkdir(parents=True)
        (path / "vendor").write_text(vendor + "\n")
        (path / "device").write_text(device + "\n")
        (path / "class").write_text(klass + "\n")
        if driver:
            target = self.sys / "bus/pci/drivers" / driver
            target.mkdir(parents=True, exist_ok=True)
            (path / "driver").symlink_to(target)
        return path

    def test_no_state_file_means_not_managed(self):
        self.assertEqual(self.managed(), "no")
        self.assertEqual(self.managed("0000:00:02.0"), "no")

    def test_the_state_file_names_the_managed_pf_in_any_form(self):
        for line in ("PF=0000:00:02.0", 'PF="0000:00:02.0"', "PF='00:02.0'", "  PF=0000:00:02.0  "):
            with self.subTest(line=line):
                self.state.write_text(f"DEVICE_ID=46a3\n{line}\nVFS=2\n")
                self.assertEqual(self.managed(), "yes")
                self.assertEqual(self.managed("0000:00:02.0"), "yes")
                self.assertEqual(self.managed("00:02.0"), "yes")
                self.assertEqual(self.managed("0000:01:00.0"), "no")
                self.assertEqual(self.run_helper("_pci_sriov_managed_pf").stdout, "0000:00:02.0\n")

    def test_a_state_file_without_a_valid_pf_does_not_manage_anything(self):
        for text in ("VFS=2\n", "PF=\n", "PF=$(reboot)\n", "PF=0000:00:02\n"):
            with self.subTest(text=text):
                self.state.write_text(text)
                self.assertEqual(self.managed(), "no")
                self.assertEqual(self.managed("0000:00:02.0"), "no")

    def test_nodes_are_found_by_pci_address_not_by_number(self):
        # Under xe with a second GPU, the iGPU is card1/renderD129.
        for name in ("card0", "card1", "renderD128", "renderD129"):
            (self.dev / "dri" / name).write_text("")
        (self.dev / "dri/by-path/pci-0000:00:02.0-card").symlink_to("../card1")
        (self.dev / "dri/by-path/pci-0000:00:02.0-render").symlink_to("../renderD129")
        (self.dev / "dri/by-path/pci-0000:02:00.0-card").symlink_to("../card0")
        (self.dev / "dri/by-path/pci-0000:02:00.0-render").symlink_to("../renderD128")
        done = self.run_helper('_pci_drm_nodes "$1"', "00:02.0")
        self.assertEqual(done.stdout.split(), ["/dev/dri/card1", "/dev/dri/renderD129"])

    def test_nodes_fall_back_to_sysfs_and_fail_when_unknown(self):
        (self.dev / "dri/renderD130").write_text("")
        drm = self.pci("0000:00:02.0", "0x8086", "0x46a3", "0x030000", "xe") / "drm"
        (drm / "renderD130").mkdir(parents=True)
        self.assertEqual(self.run_helper('_pci_drm_nodes "$1"', "0000:00:02.0").stdout.split(),
                         ["/dev/dri/renderD130"])
        self.assertNotEqual(self.run_helper('_pci_drm_nodes "$1"', "0000:03:00.0").returncode, 0)

    def test_vf_nodes_are_recognised(self):
        pf = self.pci("0000:00:02.0", "0x8086", "0x46a3", "0x030000", "xe")
        vf = self.pci("0000:00:02.1", "0x8086", "0x46a3", "0x030000")
        (vf / "physfn").symlink_to(pf)
        for name, device in (("renderD128", pf), ("renderD130", vf)):
            node = self.sys / "class/drm" / name
            node.mkdir(parents=True)
            (node / "device").symlink_to(device)
        script = 'for n in "$@"; do _pci_drm_node_is_vf "$n" && echo "$n"; done; true'
        self.assertEqual(self.run_helper(script, "/dev/dri/renderD128", "/dev/dri/renderD130").stdout,
                         "/dev/dri/renderD130\n")

    def test_xe_is_blacklisted_for_an_igpu_it_knows(self):
        self.pci("0000:00:02.0", "0x8086", "0x46a3", "0x030000", "i915")
        self.aliases = "pci:v00008086d000046A3sv*sd*bc03sc*i*\n"
        self.assertEqual(self.run_helper('_pci_intel_xe_vfio_line "$1"', "0000:00:02.0").stdout,
                         "blacklist xe\n")

    def test_nothing_is_written_when_xe_does_not_know_the_device(self):
        self.pci("0000:00:02.0", "0x8086", "0x3e92", "0x030000", "i915")
        self.aliases = "pci:v00008086d000046A3sv*sd*bc03sc*i*\n"
        self.assertEqual(self.run_helper('_pci_intel_xe_vfio_line "$1"', "0000:00:02.0").stdout, "")

    def test_an_igpu_already_on_xe_is_kept_off_it(self):
        self.pci("0000:00:02.0", "0x8086", "0x46a3", "0x030000", "xe")
        self.assertEqual(self.run_helper('_pci_intel_xe_vfio_line "$1"', "0000:00:02.0").stdout,
                         "blacklist xe\n")

    def test_another_intel_gpu_on_xe_keeps_its_driver(self):
        self.pci("0000:00:02.0", "0x8086", "0x46a3", "0x030000", "i915")
        self.pci("0000:03:00.0", "0x8086", "0xe20b", "0x030000", "xe")
        self.aliases = "pci:v00008086d000046A3sv*sd*bc03sc*i*\n"
        self.assertEqual(self.run_helper('_pci_intel_xe_vfio_line "$1"', "0000:00:02.0").stdout,
                         "softdep xe pre: vfio-pci\n")
        # Unless that GPU goes to the VM as well.
        self.assertEqual(self.run_helper('_pci_intel_xe_vfio_line "$@"', "0000:00:02.0", "0000:03:00.0").stdout,
                         "blacklist xe\n")


class ScriptTests(unittest.TestCase):
    def test_the_flows_check_the_managed_marker(self):
        for name in ("add_gpu_vm.sh", "switch_gpu_mode.sh", "switch_gpu_mode_direct.sh", "add_gpu_lxc.sh"):
            with self.subTest(script=name):
                self.assertIn("_pci_sriov_managed", (SCRIPTS / name).read_text())

    def test_whole_igpu_passthrough_keeps_xe_off_and_the_way_back_removes_it(self):
        for name in ("add_gpu_vm.sh", "switch_gpu_mode.sh", "switch_gpu_mode_direct.sh"):
            with self.subTest(script=name):
                self.assertIn("_pci_intel_xe_vfio_line", (SCRIPTS / name).read_text())
        for name in ("switch_gpu_mode.sh", "switch_gpu_mode_direct.sh"):
            with self.subTest(script=name):
                source = (SCRIPTS / name).read_text()
                self.assertIn("-e '/^blacklist xe$/d'", source)
                self.assertIn("'/^softdep xe pre: vfio-pci$/d'", source)

    def test_intel_lxc_nodes_are_resolved_by_pci_address(self):
        source = (SCRIPTS / "add_gpu_lxc.sh").read_text()
        self.assertIn('_pci_drm_nodes "$INTEL_PCI"', source)
        self.assertIn("_pci_drm_node_is_vf", source)


class PlainLxcPolicyTests(unittest.TestCase):
    def test_the_managed_pf_is_shared_and_its_vf_is_not(self):
        try:
            import plain_lxc_resources as resources
            from plain_lxc_spec import LxcError
        except ImportError as error:  # pragma: no cover - the tree always has both
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / "igpu-sriov.conf"
            driver = root / "bus/pci/drivers/xe"
            driver.mkdir(parents=True)
            pf = root / "devices/pci0000:00/0000:00:02.0"
            vf = root / "devices/pci0000:00/0000:00:02.1"
            for device in (pf, vf):
                device.mkdir(parents=True)
                (device / "driver").symlink_to(driver)
            (pf / "sriov_numvfs").write_text("2\n")
            (vf / "physfn").symlink_to(pf)
            (root / "dev/char").mkdir(parents=True)
            (root / "dev/char/226:128").symlink_to(pf)
            (root / "dev/char/226:130").symlink_to(vf)
            pf_node = {"rdev": str(os.makedev(226, 128))}
            vf_node = {"rdev": str(os.makedev(226, 130))}

            def check(identity):
                resources.device_policy("/dev/dri/renderD128", identity, root, state)

            with self.assertRaisesRegex(LxcError, "^resource_unavailable$"):
                check(pf_node)
            state.write_text("PF=0000:00:01.0\n")
            with self.assertRaisesRegex(LxcError, "^resource_unavailable$"):
                check(pf_node)
            state.write_text('PF="0000:00:02.0"\nVFS=2\n')
            check(pf_node)
            with self.assertRaisesRegex(LxcError, "^resource_unavailable$"):
                check(vf_node)


if __name__ == "__main__":
    unittest.main()
