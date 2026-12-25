"""Intel iGPU SR-IOV: the kernel parameters it adds and removes, the VM and
container configs it reads and rewrites, the boot helper that creates the
virtual functions, and the platform list both the menu and the Monitor read."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GPU = ROOT / "scripts/gpu_tpu"
SCRIPT = GPU / "intel_igpu_sriov.sh"
BOOT = GPU / "intel_sriov_boot.sh"
PLATFORMS = GPU / "intel_sriov_platforms.json"

# A container that maps the iGPU (card0/renderD128) the way ProxMenux and
# hand-written configs do, plus a Coral, a snapshot and a comment.
CT_IGPU = """arch: amd64
dev0: /dev/apex_0,gid=990
dev1: path=/dev/dri/renderD128,mode=0660,gid=993
hostname: frigate
ostype: ubuntu
lxc.cgroup2.devices.allow: c 226:0 rwm # iGPU
lxc.cgroup2.devices.allow: c 226:128 rwm
lxc.cgroup2.devices.allow: c 189:* rwm
# lxc.mount.entry: /dev/dri/card0 dev/dri/card0 none bind,optional,create=file
lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir
lxc.mount.entry: /dev/dri/renderD128 dev/dri/renderD128 none bind,optional,create=file
lxc.mount.entry: /dev/dri/card0 dev/dri/card0 none bind,optional,create=file

[before-upgrade]
dev1: path=/dev/dri/renderD128,gid=993
lxc.cgroup2.devices.allow: c 226:0 rwm
"""

# A container with an NVIDIA card only, through its own device files.
CT_NVIDIA = """dev0: path=/dev/nvidia0,mode=0660,gid=44
dev1: path=/dev/nvidiactl,mode=0660,gid=44
hostname: jellyfin
lxc.cgroup2.devices.allow: c 195:* rwm
"""


def _bash_major():
    if not shutil.which("bash"):
        return 0
    done = subprocess.run(["bash", "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True,
                          check=False)
    return int(done.stdout.strip() or 0)


BASH4 = _bash_major() >= 4
GNU_DATE = subprocess.run(["date", "-d", "@0", "+%s"], capture_output=True, text=True,
                          check=False).stdout.strip() == "0"

# Stand-ins for the menu helpers, so the actions run without dialogs or hosts.
STUBS = r"""
translate() { printf '%s' "$1"; }
msg_info() { echo "INFO $*"; }; msg_ok() { echo "OK $*"; }; msg_info2() { echo "INFO2 $*"; }
msg_error() { echo "ERROR $*"; }; msg_warn() { echo "WARN $*"; }; msg_success() { echo "SUCCESS $*"; }
show_proxmenux_logo() { :; }; msg_title() { :; }; is_web_mode() { return 1; }
hybrid_yesno() { printf 'YESNO %s\n%b\n' "$1" "$2"; return "${YESNO_RC:-0}"; }
hybrid_msgbox() { printf 'MSG %s\n%b\n' "$1" "$2"; }
pmx_offer_reboot() { echo "REBOOT"; }; pmx_mark_reboot_required() { echo "REBOOT"; }
_sriov_pause() { :; }; _sriov_register_tool() { echo "REGISTER $1"; }
systemctl() { echo "SYSTEMCTL $*"; }
qm() { :; }; pct() { :; }
SRIOV_LOG_FILE="$SRIOV_TEST_LOG"
"""


def bash(code, *args, env=None):
    full = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
    full.update(env or {})
    return subprocess.run(["bash", "-c", code, "bash", *args], capture_output=True, text=True,
                          env=full, timeout=30, check=False)


def lib(call, *args, env=None):
    return bash(f'source "{SCRIPT}"; {call}', *args, env=env)


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class CmdlineTokens(unittest.TestCase):
    def test_tokens_are_added_once_and_others_stay(self):
        done = lib('_sriov_cmdline_add "$1" xe.force_probe=46a3 "i915.force_probe=!46a3" iommu=pt',
                   "root=ZFS=rpool/ROOT/pve-1 boot=zfs iommu=pt")
        self.assertEqual(done.stdout.strip(),
                         "root=ZFS=rpool/ROOT/pve-1 boot=zfs iommu=pt xe.force_probe=46a3 i915.force_probe=!46a3")
        again = lib('_sriov_cmdline_add "$1" xe.force_probe=46a3 "i915.force_probe=!46a3"', done.stdout.strip())
        self.assertEqual(again.stdout.strip(), done.stdout.strip())

    def test_only_the_exact_tokens_are_removed(self):
        line = "root=ZFS=rpool/ROOT/pve-1 boot=zfs  xe.force_probe=46a3 xe.force_probe=46a30 i915.force_probe=!46a3 quiet"
        done = lib('_sriov_cmdline_remove "$1" xe.force_probe=46a3 "i915.force_probe=!46a3"', line)
        self.assertEqual(done.stdout.strip(), "root=ZFS=rpool/ROOT/pve-1 boot=zfs xe.force_probe=46a30 quiet")

    def test_the_grub_drop_in_appends_to_the_default_line(self):
        done = lib('_sriov_grub_dropin_content "xe.force_probe=46a3 i915.force_probe=!46a3"')
        self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT xe.force_probe=46a3 '
                      'i915.force_probe=!46a3"', done.stdout)
        # Sourced by GRUB as shell: it must parse and keep the earlier value.
        check = bash(f'GRUB_CMDLINE_LINUX_DEFAULT="quiet"; {done.stdout}\nprintf %s "$GRUB_CMDLINE_LINUX_DEFAULT"')
        self.assertEqual(check.stdout, "quiet xe.force_probe=46a3 i915.force_probe=!46a3")


@unittest.skipUnless(BASH4, "bash 4 or newer is needed")
class VmConfigs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def hostpci(self, text):
        conf = self.dir / "100.conf"
        conf.write_text(text)
        return lib('_sriov_conf_hostpci "$1"', str(conf)).stdout.splitlines()

    def test_devices_are_read_in_every_form(self):
        rows = self.hostpci("#description hostpci9: 00:02.1\n"
                            "hostpci0: 0000:00:02.1,pcie=1\nhostpci1: host=00:02.2\n"
                            "hostpci2: 01:00.0;01:00.1,pcie=1,x-vga=1\nhostpci3: 00:02,pcie=1\n"
                            "hostpci4: mapping=igpu,pcie=1\n")
        self.assertEqual(rows, ["0 0000:00:02.1", "1 0000:00:02.2", "2 0000:01:00.0 0000:01:00.1",
                                "3 0000:00:02", "4 map:igpu"])

    def test_pending_changes_count_and_snapshots_do_not(self):
        rows = self.hostpci("name: win\n[PENDING]\nhostpci1: 0000:00:02.3,pcie=1\n"
                            "[snap1]\nhostpci0: 0000:00:02.1\n")
        self.assertEqual(rows, ["1 0000:00:02.3"])

    def test_a_whole_slot_carries_every_function(self):
        for devs, bdf, expected in (("0000:00:02", "0000:00:02.1", 0), ("0000:00:02.1", "0000:00:02.1", 0),
                                    ("0000:00:02.10", "0000:00:02.1", 1), ("0000:00:02.2", "0000:00:02.1", 1)):
            with self.subTest(devs=devs, bdf=bdf):
                self.assertEqual(lib('_sriov_devlist_has "$1" "$2"', devs, bdf).returncode, expected)

    def test_the_vms_with_a_device_and_its_index(self):
        (self.dir / "101.conf").write_text("hostpci0: 0000:01:00.0\nhostpci2: 0000:00:02.1,pcie=1\n")
        (self.dir / "102.conf").write_text("hostpci0: 0000:00:02.2;0000:00:1f.3\n")
        env = {"PMX_SRIOV_QEMU_DIR": str(self.dir)}
        self.assertEqual(lib('_sriov_vms_with_device 0000:00:02.1', env=env).stdout.split(), ["101"])
        self.assertEqual(lib('_sriov_vm_hostpci_index 101 0000:00:02.1', env=env).stdout.strip(), "2")
        # An entry with other devices is left to the user.
        self.assertNotEqual(lib('_sriov_vm_hostpci_index 102 0000:00:02.2', env=env).returncode, 0)

    def test_parameters_are_validated_strictly(self):
        for value, ok in (("0000:00:02.1", 0), ("0000:00:02.7", 0), ("0000:00:02.0", 1), ("00:02.1", 1),
                          ("0000:00:02.1;id", 1)):
            with self.subTest(vf=value):
                self.assertEqual(lib('_sriov_valid_vf "$1"', value).returncode, ok)
        for value, ok in (("100", 0), ("999999999", 0), ("99", 1), ("1e3", 1), ("100 ", 1)):
            with self.subTest(vmid=value):
                self.assertEqual(lib('_sriov_valid_vmid "$1"', value).returncode, ok)
        for value, ok in (("enable", 0), ("fix_lxc", 0), ("reboot", 1), ("", 1)):
            with self.subTest(action=value):
                self.assertEqual(lib('_sriov_valid_action "$1"', value).returncode, ok)


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class ContainerNodes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def run_mode(self, mode, text, *nodes):
        conf = self.dir / "108.conf"
        conf.write_text(text)
        return lib(f'_sriov_lxc_rewrite {mode} "$1" "$2" "$3" "$4" "$5"', str(conf), *nodes).stdout

    def test_igpu_nodes_follow_the_igpu_and_nothing_else_changes(self):
        nodes = ("card0", "renderD128", "card1", "renderD129")
        self.assertEqual(self.run_mode("check", CT_IGPU, *nodes).strip(), "old=1 new=0")
        result = self.run_mode("apply", CT_IGPU, *nodes)
        current, snapshot = result.split("[before-upgrade]")
        self.assertIn("dev1: path=/dev/dri/renderD129,mode=0660,gid=993", current)
        self.assertIn("c 226:1 rwm # iGPU", current)
        self.assertIn("c 226:129 rwm", current)
        # Mount entries change the host source only: the node keeps its name
        # inside the container, so apps pinned to renderD128 keep working.
        self.assertIn("lxc.mount.entry: /dev/dri/renderD129 dev/dri/renderD128 none", current)
        self.assertIn("lxc.mount.entry: /dev/dri/card1 dev/dri/card0 none", current)
        self.assertIn("lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir", current)
        self.assertIn("dev0: /dev/apex_0,gid=990", current)
        self.assertIn("c 189:* rwm", current)
        self.assertIn("# lxc.mount.entry: /dev/dri/card0 dev/dri/card0", current)
        self.assertEqual(snapshot, CT_IGPU.split("[before-upgrade]")[1])
        self.assertEqual(len(result.splitlines()), len(CT_IGPU.splitlines()))

    def test_the_plan_lists_each_changed_line(self):
        plan = self.run_mode("plan", CT_IGPU, "card0", "renderD128", "card1", "renderD129").splitlines()
        self.assertEqual(len(plan), 5)
        self.assertIn("lxc.cgroup2.devices.allow: c 226:128 rwm\tlxc.cgroup2.devices.allow: c 226:129 rwm", plan)

    def test_a_fixed_config_is_not_changed_again(self):
        nodes = ("card0", "renderD128", "card1", "renderD129")
        once = self.run_mode("apply", CT_IGPU, *nodes)
        self.assertEqual(self.run_mode("check", once, *nodes).strip().split()[0], "old=0")
        self.assertEqual(self.run_mode("apply", once, *nodes), once)

    def test_a_mount_target_alone_is_not_a_reference(self):
        # A mount whose host source is another node only names the old node as
        # its container target: nothing to rewrite there.
        text = "lxc.mount.entry: /dev/dri/renderD129 dev/dri/renderD128 none bind,optional,create=file\n"
        nodes = ("card0", "renderD128", "card1", "renderD129")
        self.assertEqual(self.run_mode("check", text, *nodes).strip(), "old=0 new=1")
        self.assertEqual(self.run_mode("apply", text, *nodes), text)

    def test_going_back_restores_the_original(self):
        once = self.run_mode("apply", CT_IGPU, "card0", "renderD128", "card1", "renderD129")
        self.assertEqual(self.run_mode("apply", once, "card1", "renderD129", "card0", "renderD128"), CT_IGPU)

    def test_a_config_with_both_numbers_is_left_for_review(self):
        both = CT_IGPU + ""
        both = both.replace("lxc.cgroup2.devices.allow: c 189:* rwm",
                            "lxc.cgroup2.devices.allow: c 226:129 rwm\nlxc.cgroup2.devices.allow: c 189:* rwm", 1)
        self.assertEqual(self.run_mode("check", both, "card0", "renderD128", "card1", "renderD129").strip(),
                         "old=1 new=1")

    def test_other_gpus_and_longer_numbers_are_not_touched(self):
        nodes = ("card1", "renderD129", "card0", "renderD128")
        text = CT_NVIDIA + "lxc.cgroup2.devices.allow: c 226:12 rwm\ndev2: /dev/dri/card10\n"
        self.assertEqual(self.run_mode("check", text, *nodes).strip(), "old=0 new=0")
        self.assertEqual(self.run_mode("apply", text, *nodes), text)

    def test_the_whole_directory_counts_as_using_the_gpu(self):
        conf = self.dir / "100.conf"
        conf.write_text("hostname: adguard\nlxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir\n")
        self.assertEqual(lib('_sriov_lxc_uses_nodes "$1" card0 renderD128', str(conf)).returncode, 0)
        conf.write_text(CT_NVIDIA)
        self.assertNotEqual(lib('_sriov_lxc_uses_nodes "$1" card0 renderD128', str(conf)).returncode, 0)


@unittest.skipUnless(shutil.which("bash") and os.uname().sysname == "Linux", "Linux bash is needed")
class BootHelper(unittest.TestCase):
    PF = "0000:00:02.0"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.sys = self.dir / "sys"
        pf = self.sys / self.PF
        pf.mkdir(parents=True)
        for name, value in (("vendor", "0x8086"), ("device", "0x46a3"), ("class", "0x030000"),
                            ("sriov_totalvfs", "7"), ("sriov_numvfs", "0"), ("sriov_drivers_autoprobe", "1")):
            (pf / name).write_text(value + "\n")
        self.drivers = self.dir / "drivers"
        for driver in ("i915", "xe"):
            (self.drivers / driver).mkdir(parents=True)
        self.state = self.dir / "igpu-sriov.conf"
        self.status = self.dir / "status.json"
        self.cmdline = self.dir / "cmdline"
        self.env = {"PMX_SRIOV_SYSFS": str(self.sys), "PMX_SRIOV_STATE_FILE": str(self.state),
                    "PMX_SRIOV_STATUS_FILE": str(self.status), "PMX_SRIOV_CMDLINE": str(self.cmdline),
                    "PMX_SRIOV_DRIVER_WAIT": "0", "PMX_SRIOV_PLATFORMS": str(PLATFORMS)}

    def bind(self, driver):
        link = self.sys / self.PF / "driver"
        if link.is_symlink():
            link.unlink()
        link.symlink_to(self.drivers / driver)

    def write_state(self, vfs=2):
        self.state.write_text(f'# test\nPF={self.PF}\nDEVICE_ID=46a3\nVFS={vfs}\n'
                              'TOKENS="xe.force_probe=46a3 i915.force_probe=!46a3"\nPREEXISTING_TOKENS=""\n'
                              'REQUIRED_TOKENS="xe.force_probe=46a3 i915.force_probe=!46a3"\nBOOTLOADER=grub\n')

    def start(self):
        return bash(f'bash "{BOOT}" start', env=self.env)

    def status_json(self):
        return json.loads(self.status.read_text())

    def test_without_state_nothing_happens(self):
        done = self.start()
        self.assertEqual(done.returncode, 0)
        self.assertFalse(self.status.exists())
        printed = json.loads(bash(f'bash "{BOOT}" status-json', env=self.env).stdout)
        self.assertEqual((printed["managed"], printed["health"], printed["platform"], printed["supported"]),
                         (False, "not_configured", "Alder Lake-P", True))

    def test_before_the_reboot_the_status_is_pending(self):
        self.write_state()
        self.cmdline.write_text("BOOT_IMAGE=/vmlinuz quiet intel_iommu=on\n")
        self.bind("i915")
        self.assertEqual(self.start().returncode, 0)
        status = self.status_json()
        self.assertEqual((status["health"], status["managed"], status["configured_vfs"]), ("pending_reboot", True, 2))
        self.assertEqual((self.sys / self.PF / "sriov_numvfs").read_text().strip(), "0")

    def test_a_pf_not_on_xe_is_left_alone(self):
        self.write_state()
        self.cmdline.write_text("quiet xe.force_probe=46a3 i915.force_probe=!46a3\n")
        self.bind("i915")
        self.assertEqual(self.start().returncode, 0)
        self.assertEqual(self.status_json()["health"], "inactive_driver")
        self.assertEqual((self.sys / self.PF / "sriov_numvfs").read_text().strip(), "0")
        self.assertEqual((self.sys / self.PF / "sriov_drivers_autoprobe").read_text().strip(), "1")

    def test_on_xe_the_vfs_are_created_for_vfio(self):
        self.write_state(vfs=2)
        self.cmdline.write_text("quiet xe.force_probe=46a3 i915.force_probe=!46a3\n")
        self.bind("xe")
        # The kernel creates the VF links; the fake ones exist up front.
        for index in (1, 2):
            vf = self.sys / f"0000:00:02.{index}"
            vf.mkdir()
            (vf / "driver_override").write_text("(null)\n")
            (self.sys / self.PF / f"virtfn{index - 1}").symlink_to(vf)
        done = self.start()
        self.assertEqual(done.returncode, 0, done.stderr)
        pf = self.sys / self.PF
        self.assertEqual(pf.joinpath("sriov_drivers_autoprobe").read_text().strip(), "0")
        self.assertEqual(pf.joinpath("sriov_numvfs").read_text().strip(), "2")
        for index in (1, 2):
            self.assertEqual((self.sys / f"0000:00:02.{index}/driver_override").read_text().strip(), "vfio-pci")
        status = self.status_json()
        self.assertEqual((status["health"], status["active_vfs"], status["pf_driver"], status["route"]),
                         ("active", 2, "xe", "xe"))
        self.assertEqual(set(status), {"managed", "route", "pf", "device_id", "platform", "supported",
                                       "configured_vfs", "active_vfs", "health", "kernel", "pf_driver", "updated"})

    def test_on_xe_failed_vfs_are_an_error_not_active(self):
        self.write_state(vfs=9)
        self.cmdline.write_text("quiet xe.force_probe=46a3 i915.force_probe=!46a3\n")
        self.bind("xe")
        done = self.start()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("could not create 9 VFs", done.stderr)
        status = self.status_json()
        self.assertEqual((status["health"], status["active_vfs"], status["configured_vfs"]), ("vf_failed", 0, 9))
        # Read again live, the status stays the same.
        live = json.loads(bash(f'bash "{BOOT}" status-json', env=self.env).stdout)
        self.assertEqual(live["health"], "vf_failed")

    def test_enabled_since_this_boot_without_vfs_is_pending(self):
        self.write_state(vfs=2)
        with open(self.state, "a") as handle:
            handle.write("ENABLED_AT=2026-12-25T18:00:00+01:00\n")
        self.cmdline.write_text("quiet xe.force_probe=46a3 i915.force_probe=!46a3\n")
        self.bind("xe")
        stat = self.dir / "stat"
        env = dict(self.env, PMX_SRIOV_PROC_STAT=str(stat))
        stat.write_text("cpu 1 2 3\nbtime 1767000000\n")
        self.assertEqual(json.loads(bash(f'bash "{BOOT}" status-json', env=env).stdout)["health"], "pending_reboot")
        stat.write_text("btime 1799000000\n")
        self.assertEqual(json.loads(bash(f'bash "{BOOT}" status-json', env=env).stdout)["health"], "vf_failed")

    def test_a_state_for_another_device_is_refused(self):
        self.write_state()
        (self.sys / self.PF / "device").write_text("0x9a49\n")
        self.cmdline.write_text("quiet xe.force_probe=46a3 i915.force_probe=!46a3\n")
        self.bind("xe")
        self.assertNotEqual(self.start().returncode, 0)
        self.assertEqual((self.sys / self.PF / "sriov_numvfs").read_text().strip(), "0")

    def test_state_values_are_read_as_data(self):
        self.state.write_text('PF=0000:00:02.0\nTOKENS="a b"\nEVIL=$(touch /tmp/x)\n')
        self.assertEqual(lib('_sriov_state_get TOKENS', env=self.env).stdout, "a b\n")
        self.assertEqual(lib('_sriov_state_get EVIL', env=self.env).stdout, "$(touch /tmp/x)\n")


@unittest.skipUnless(BASH4, "bash 4 or newer is needed")
class KernelGate(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_only_kernel_7_0_and_newer_pass(self):
        for release, ok in (("7.0.14-26-pve", 0), ("7.1.0-1-pve", 0), ("10.0.1", 0), ("6.17.2-1-pve", 1),
                            ("6.14.11-9-pve", 1), ("6.18.0", 1), ("pve", 1), ("", 1)):
            with self.subTest(release=release):
                self.assertEqual(lib('_sriov_kernel_at_least "$1"', release).returncode, ok)

    def detect(self, release):
        pf = self.dir / "sys/0000:00:02.0"
        pf.mkdir(parents=True, exist_ok=True)
        for name, value in (("vendor", "0x8086"), ("device", "0x46a3"), ("class", "0x030000"),
                            ("sriov_totalvfs", "7")):
            (pf / name).write_text(value + "\n")
        code = (STUBS + 'pveversion() { :; }; modinfo() { echo "max_vfs:Limit"; }\n'
                'uname() { [[ "$1" == "-m" ]] && echo x86_64 || echo 0; }\n'
                '_sriov_detect; printf "%s" "$SRIOV_UNSUPPORTED"')
        return lib(code, env={"PMX_SRIOV_SYSFS": str(self.dir / "sys"), "PMX_SRIOV_KERNEL_RELEASE": release,
                              "PMX_SRIOV_PLATFORMS": str(PLATFORMS), "SRIOV_TEST_LOG": str(self.dir / "log"),
                              "PMX_SRIOV_STATE_FILE": str(self.dir / "igpu-sriov.conf"),
                              "PMX_SRIOV_STATUS_FILE": str(self.dir / "status.json")})

    def test_an_older_running_kernel_is_refused_by_name(self):
        # 6.14 already has xe max_vfs, but no iGPU of the list has SR-IOV there.
        done = self.detect("6.17.2-1-pve")
        self.assertIn("6.17.2-1-pve", done.stdout)
        self.assertIn("7.0", done.stdout)
        self.assertEqual(self.detect("7.0.14-26-pve").stdout, "")

    def test_the_next_boot_kernel_follows_pins_then_the_newest(self):
        kernel, boot = self.dir / "kernel", self.dir / "boot"
        kernel.mkdir()
        boot.mkdir()
        for name in ("vmlinuz-6.14.11-9-pve", "vmlinuz-7.0.14-9-pve", "vmlinuz-7.0.14-26-pve", "vmlinuz-9.9-generic"):
            (boot / name).write_text("")
        env = {"PMX_SRIOV_KERNEL_CONF_DIR": str(kernel), "PMX_SRIOV_BOOT_DIR": str(boot)}
        self.assertEqual(lib("_sriov_next_boot_kernel", env=env).stdout.strip(), "7.0.14-26-pve")
        (kernel / "proxmox-boot-pin").write_text("6.14.11-9-pve\n")
        self.assertEqual(lib("_sriov_next_boot_kernel", env=env).stdout.strip(), "6.14.11-9-pve")
        (kernel / "next-boot-pin").write_text("7.0.14-9-pve\n")
        self.assertEqual(lib("_sriov_next_boot_kernel", env=env).stdout.strip(), "7.0.14-9-pve")


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class InitramfsModules(unittest.TestCase):
    MARK = "# ProxMenux Intel iGPU SR-IOV: load xe early (intel_igpu_sriov.sh)"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "modules"

    def test_the_xe_line_is_added_and_only_ours_is_removed(self):
        self.file.write_text("# List of modules\nraid1")
        self.assertNotEqual(lib('_sriov_initramfs_has_xe "$1"', str(self.file)).returncode, 0)
        added = lib('_sriov_initramfs_add_content "$1"', str(self.file)).stdout
        self.assertEqual(added, f"# List of modules\nraid1\n{self.MARK}\nxe\n")
        self.file.write_text(added)
        self.assertEqual(lib('_sriov_initramfs_has_xe "$1"', str(self.file)).returncode, 0)
        self.assertEqual(lib('_sriov_initramfs_remove_content "$1"', str(self.file)).stdout,
                         "# List of modules\nraid1\n")
        # An xe line of the user stays, with or without arguments.
        self.file.write_text(f"xe force_probe=46a3\n{self.MARK}\nxe\nraid1\n")
        self.assertEqual(lib('_sriov_initramfs_remove_content "$1"', str(self.file)).stdout,
                         "xe force_probe=46a3\nraid1\n")
        self.file.write_text("  xe\n")
        self.assertEqual(lib('_sriov_initramfs_has_xe "$1"', str(self.file)).returncode, 0)
        self.file.write_text("xen_blkfront\n")
        self.assertNotEqual(lib('_sriov_initramfs_has_xe "$1"', str(self.file)).returncode, 0)


@unittest.skipUnless(BASH4, "bash 4 or newer is needed")
class ResourceMappings(unittest.TestCase):
    MAPPING = """igpu-vf1
\tmap id=8086:46a3,iommugroup=31,node=pve1,path=0000:00:02.1,subsystem-id=8086:3024
\tmap id=8086:46a3,iommugroup=33,node=pve2,path=0000:00:02.3
igpu
\tdescription whole iGPU
\tmap id=8086:46a3,iommugroup=0,node=pve1,path=0000:00:02.0
igpu-slot
\tmap id=8086:46a3,node=pve1,path=00:02
nic
\tmap id=8086:15f3,node=pve1,path=0000:03:00.0;0000:00:02.4
"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        (self.dir / "pci.cfg").write_text(self.MAPPING)
        self.qemu = self.dir / "qemu"
        self.qemu.mkdir()
        self.env = {"PMX_SRIOV_PCI_MAPPING": str(self.dir / "pci.cfg"), "PMX_SRIOV_NODE": "pve1",
                    "PMX_SRIOV_QEMU_DIR": str(self.qemu)}

    def call(self, code, *args):
        return lib(code, *args, env=self.env)

    def test_mappings_resolve_per_node_with_and_without_the_slot(self):
        self.assertEqual(self.call('_sriov_mappings_for 0000:00:02.1').stdout.split(), ["igpu-slot", "igpu-vf1"])
        self.assertEqual(self.call('_sriov_mappings_for 0000:00:02.1 exact').stdout.split(), ["igpu-vf1"])
        # On pve1, 00:02.3 has no mapping of its own; on pve2 it does.
        self.assertEqual(self.call('_sriov_mappings_for 0000:00:02.3 exact').stdout.split(), [])
        self.env["PMX_SRIOV_NODE"] = "pve2"
        self.assertEqual(self.call('_sriov_mappings_for 0000:00:02.3 exact').stdout.split(), ["igpu-vf1"])
        self.env["PMX_SRIOV_NODE"] = "pve1"
        self.assertEqual(self.call('_sriov_mappings_for 0000:00:02.4 exact').stdout.split(), ["nic"])

    def test_a_vf_given_by_mapping_is_seen_and_can_be_removed(self):
        (self.qemu / "201.conf").write_text("name: win\nhostpci0: mapping=igpu-vf1,pcie=1\n")
        (self.qemu / "202.conf").write_text("hostpci1: mapping=igpu,pcie=1,x-vga=1\n")
        (self.qemu / "203.conf").write_text("hostpci2: mapping=igpu-slot\n")
        (self.qemu / "204.conf").write_text("hostpci0: 0000:01:00.0\n[snap]\nhostpci1: mapping=igpu-vf1\n")
        self.assertEqual(self.call('_sriov_vms_with_device 0000:00:02.1').stdout.split(), ["201", "203"])
        self.assertEqual(self.call('_sriov_vm_hostpci_index 201 0000:00:02.1').stdout.strip(), "0")
        # A mapping of the whole slot is more than this one VF.
        self.assertNotEqual(self.call('_sriov_vm_hostpci_index 203 0000:00:02.1').returncode, 0)
        self.assertEqual(self.call('_sriov_vms_with_whole_igpu 0000:00:02.0').stdout.split(), ["202", "203"])

    def test_a_running_vm_with_the_mapping_counts_as_using_the_vf(self):
        code = ('_sriov_vm_running() { return 0; }\n'
                'qm() { printf "boot: order=scsi0\\nhostpci3: mapping=igpu-vf1,pcie=1\\n"; }\n'
                '_sriov_vm_uses_device_now 201 0000:00:02.1 && echo yes\n'
                '_sriov_vm_uses_device_now 201 0000:00:02.2 || echo no')
        self.assertEqual(self.call(code).stdout.split(), ["yes", "no"])


@unittest.skipUnless(BASH4 and os.uname().sysname == "Linux", "Linux bash 4 is needed")
class Actions(unittest.TestCase):
    PF = "0000:00:02.0"
    TOKENS = "xe.force_probe=46a3 i915.force_probe=!46a3"
    MARK = InitramfsModules.MARK

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        pf = self.dir / "sys" / self.PF
        pf.mkdir(parents=True)
        for name, value in (("vendor", "0x8086"), ("device", "0x46a3"), ("class", "0x030000"),
                            ("sriov_totalvfs", "7"), ("sriov_numvfs", "0"), ("sriov_drivers_autoprobe", "0")):
            (pf / name).write_text(value + "\n")
        for sub in ("qemu", "lxc", "by-path", "kernel", "boot"):
            (self.dir / sub).mkdir()
        self.state = self.dir / "igpu-sriov.conf"
        self.dropin = self.dir / "grub.d/proxmenux-igpu-sriov.cfg"
        self.modules = self.dir / "modules"
        self.unit = self.dir / "proxmenux-igpu-sriov.service"
        self.cmdline = self.dir / "cmdline"
        self.env = {"PMX_SRIOV_SYSFS": str(self.dir / "sys"), "PMX_SRIOV_STATE_FILE": str(self.state),
                    "PMX_SRIOV_STATUS_FILE": str(self.dir / "status.json"), "PMX_SRIOV_CMDLINE": str(self.cmdline),
                    "PMX_SRIOV_DRI_BYPATH": str(self.dir / "by-path"), "PMX_SRIOV_GRUB_DROPIN": str(self.dropin),
                    "PMX_SRIOV_INITRAMFS_MODULES": str(self.modules), "PMX_SRIOV_UNIT_FILE": str(self.unit),
                    "PMX_SRIOV_QEMU_DIR": str(self.dir / "qemu"), "PMX_SRIOV_LXC_DIR": str(self.dir / "lxc"),
                    "PMX_SRIOV_PCI_MAPPING": str(self.dir / "pci.cfg"), "PMX_SRIOV_NODE": "pve1",
                    "PMX_SRIOV_KERNEL_CONF_DIR": str(self.dir / "kernel"),
                    "PMX_SRIOV_BOOT_DIR": str(self.dir / "boot"), "PMX_SRIOV_PLATFORMS": str(PLATFORMS),
                    "PMX_SRIOV_PROC_STAT": str(self.dir / "stat"), "SRIOV_TEST_LOG": str(self.dir / "log")}

    def run_action(self, code, **extra):
        env = dict(self.env, **extra)
        return lib(STUBS + code, env=env)

    def nodes(self, card, render, bdf=None):
        for kind, name in (("card", card), ("render", render)):
            link = self.dir / "by-path" / f"pci-{bdf or self.PF}-{kind}"
            if link.is_symlink():
                link.unlink()
            link.symlink_to(f"../{name}")

    def enabled(self, **values):
        state = {"PF": self.PF, "DEVICE_ID": "46a3", "VFS": "2", "TOKENS": f'"{self.TOKENS}"',
                 "PREEXISTING_TOKENS": '""', "REQUIRED_TOKENS": f'"{self.TOKENS}"', "BOOTLOADER": "grub",
                 "IGPU_CARD_BEFORE": "card0", "IGPU_RENDER_BEFORE": "renderD128", "LXC_IGPU_CTS": '""',
                 "LXC_FIXED_CTS": '""', "LXC_OTHER_GPU_CTS": '""', "INITRAMFS_XE": "1"}
        state.update(values)
        self.state.write_text("".join(f"{k}={v}\n" for k, v in state.items()))
        self.dropin.parent.mkdir(exist_ok=True)
        self.dropin.write_text(f'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT {self.TOKENS}"\n')
        self.modules.write_text(f"raid1\n{self.MARK}\nxe\n")
        self.unit.write_text("[Unit]\n")
        self.cmdline.write_text(f"quiet {self.TOKENS}\n")

    def test_failed_vfs_show_the_log_and_a_new_number_is_tried_now(self):
        self.enabled(VFS="9")
        done = self.run_action('_sriov_pf_driver() { echo xe; }; _sriov_gpu_name() { echo iGPU; }\n'
                               'SRIOV_PF=0000:00:02.0; _sriov_status_text')
        self.assertRegex(done.stdout, r"State:\s+Error: the virtual GPUs could not be created\. See the log: "
                                      r"journalctl -b -u proxmenux-igpu-sriov\.service")
        done = self.run_action('_sriov_pf_driver() { echo xe; }; _sriov_apply_vfs() { echo "APPLY $2"; return 0; }\n'
                               'SRIOV_PF=0000:00:02.0; SRIOV_VFS=2 _sriov_action_set_vfs')
        self.assertIn("APPLY 2", done.stdout)
        self.assertNotIn("applies at the next boot", done.stdout)

    def test_a_failed_boot_refresh_keeps_sriov_enabled(self):
        self.enabled()
        done = self.run_action('_sriov_refresh_boot() { echo REFRESH; return 1; }\n'
                               '_sriov_update_initramfs() { echo INITRAMFS; return 0; }\n'
                               '_sriov_action_disable; echo "rc=$?"')
        self.assertIn("rc=1", done.stdout)
        self.assertNotIn("SR-IOV disabled.", done.stdout)
        self.assertIn("run Disable SR-IOV again", done.stdout)
        self.assertTrue(self.state.exists())
        self.assertTrue(self.unit.exists())
        self.assertIn(self.TOKENS, self.dropin.read_text())
        self.assertEqual(self.modules.read_text(), f"raid1\n{self.MARK}\nxe\n")
        self.assertNotIn("SYSTEMCTL disable", done.stdout)
        # The initramfs was rebuilt without xe, so it is rebuilt again with it.
        self.assertEqual(done.stdout.count("INITRAMFS"), 2)

    def test_a_failed_initramfs_rebuild_keeps_sriov_enabled(self):
        self.enabled()
        done = self.run_action('_sriov_refresh_boot() { echo REFRESH; return 0; }\n'
                               '_sriov_update_initramfs() { echo INITRAMFS; return 1; }\n'
                               '_sriov_action_disable; echo "rc=$?"')
        self.assertIn("rc=1", done.stdout)
        self.assertNotIn("REFRESH", done.stdout)
        self.assertTrue(self.state.exists() and self.unit.exists() and self.dropin.exists())
        self.assertIn(self.MARK, self.modules.read_text())

    def test_disable_removes_only_what_sriov_added(self):
        self.enabled()
        done = self.run_action('_sriov_refresh_boot() { echo REFRESH; return 0; }\n'
                               '_sriov_update_initramfs() { echo INITRAMFS; return 0; }\n'
                               '_sriov_action_disable; echo "rc=$?"')
        self.assertIn("rc=0", done.stdout)
        self.assertIn("SR-IOV disabled.", done.stdout)
        self.assertFalse(self.state.exists() or self.unit.exists() or self.dropin.exists())
        self.assertEqual(self.modules.read_text(), "raid1\n")
        self.assertIn("REBOOT", done.stdout)

    def test_disable_sets_back_containers_given_the_igpu_during_sriov(self):
        self.enabled(LXC_FIXED_CTS='"108"', LXC_OTHER_GPU_CTS='"104"')
        self.nodes("card1", "renderD129")
        lxc = self.dir / "lxc"
        fixed = ("lxc.cgroup2.devices.allow: c 226:129 rwm\n"
                 "lxc.mount.entry: /dev/dri/renderD129 dev/dri/renderD128 none bind,optional,create=file\n")
        (lxc / "108.conf").write_text(fixed)
        (lxc / "120.conf").write_text("dev0: /dev/dri/renderD129,gid=104\n")
        (lxc / "104.conf").write_text("lxc.cgroup2.devices.allow: c 226:129 rwm\n")
        (lxc / "130.conf").write_text("lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir\n")
        done = self.run_action('_sriov_ct_running() { return 1; }\n_sriov_revert_lxc_nodes')
        self.assertEqual((lxc / "108.conf").read_text(),
                         "lxc.cgroup2.devices.allow: c 226:128 rwm\n"
                         "lxc.mount.entry: /dev/dri/renderD128 dev/dri/renderD128 none bind,optional,create=file\n")
        self.assertEqual((lxc / "120.conf").read_text(), "dev0: /dev/dri/renderD128,gid=104\n")
        # It used the other GPU before SR-IOV: listed, not changed.
        self.assertEqual((lxc / "104.conf").read_text(), "lxc.cgroup2.devices.allow: c 226:129 rwm\n")
        self.assertRegex(done.stdout, r"WARN These containers name the current iGPU nodes.* 104")
        self.assertIn("devN", done.stdout)

    def test_device_entries_are_flagged_because_their_name_changes_in_the_container(self):
        lxc = self.dir / "lxc"
        (lxc / "108.conf").write_text("lxc.cgroup2.devices.allow: c 226:128 rwm\n"
                                      "lxc.mount.entry: /dev/dri/renderD128 dev/dri/renderD128 none bind\n")
        (lxc / "115.conf").write_text("dev0: /dev/dri/renderD128,gid=104\n")
        done = self.run_action('_sriov_fix_nodes card0 renderD128 card1 renderD129 forward 108 115; echo "rc=$?"',
                               YESNO_RC="1")
        self.assertIn("rc=1", done.stdout)
        note = next(line for line in done.stdout.splitlines() if "devN" in line)
        self.assertTrue(note.endswith(" 115"), note)
        self.assertIn("+ lxc.mount.entry: /dev/dri/renderD129 dev/dri/renderD128 none bind", done.stdout)

    def test_fixed_containers_are_recorded_before_the_restart_prompt(self):
        self.enabled(LXC_IGPU_CTS='"108"')
        self.nodes("card1", "renderD129")
        conf = self.dir / "lxc/108.conf"
        conf.write_text("hostname: plex\nlxc.cgroup2.devices.allow: c 226:128 rwm\n"
                        "lxc.mount.entry: /dev/dri/renderD128 dev/dri/renderD128 none bind,optional,create=file\n")
        # Cancel in the Monitor ends the script at the restart prompt.
        done = self.run_action('_sriov_ct_running() { return 0; }\n'
                               'hybrid_yesno() { [[ "$1" == "Restart container" ]] && { echo CANCELLED; exit 143; }; '
                               'return 0; }\n_sriov_action_fix_lxc')
        self.assertIn("CANCELLED", done.stdout)
        self.assertIn("c 226:129 rwm", conf.read_text())
        self.assertIn('LXC_FIXED_CTS="108"', self.state.read_text())

    def test_dialog_text_keeps_its_line_breaks(self):
        raw = ('hybrid_msgbox() { printf "MSG<%s>\\n" "$2"; }; hybrid_yesno() { printf "YESNO<%s>\\n" "$2"; }\n'
               'hybrid_menu() { printf "MENU<%s>\\n" "$2" >&2; return 1; }\n')
        done = self.run_action(raw + '_sriov_msg T "$(printf "a\\nb")"; _sriov_yesno T "$(printf "c\\nd")"\n'
                               '_sriov_detect() { :; }; _sriov_health() { echo not_configured; }\n'
                               '_sriov_status_text() { printf "GPU: x\\nState: y\\n"; }; _sriov_main_menu')
        lines = done.stdout.splitlines()
        self.assertIn("MSG<a\\nb>", lines)
        self.assertIn("YESNO<c\\nd>", lines)
        self.assertIn("MENU<\\nGPU: x\\nState: y\\n>", done.stderr.splitlines())
        # The web mode prints the same text with echo -e.
        done = self.run_action('echo -e "$(_sriov_dialog_text "$(printf "a\\nb")")"')
        self.assertEqual(done.stdout, "a\nb\n")

    @unittest.skipUnless(GNU_DATE, "GNU date is needed")
    def test_a_status_left_by_disable_goes_after_the_reboot(self):
        status = self.dir / "status.json"
        (self.dir / "stat").write_text("cpu 1 2 3\nbtime 1767000000\n")

        def record(updated):
            status.write_text('{"managed": false, "pf": "0000:00:02.0", "health": "pending_reboot", '
                              f'"updated": "{updated}"}}\n')

        # Written in this boot: the reboot is still pending.
        record("2026-01-10T10:00:00+01:00")
        self.run_action("_sriov_drop_stale_status")
        self.assertTrue(status.exists())
        record("2025-12-20T10:00:00+01:00")
        self.enabled()
        self.run_action("_sriov_drop_stale_status")
        self.assertTrue(status.exists())
        self.state.unlink()
        self.run_action("_sriov_drop_stale_status")
        self.assertFalse(status.exists())

    def enable(self, refresh_rc):
        self.cmdline.write_text("quiet intel_iommu=on iommu=pt\n")
        self.modules.write_text("raid1\n")
        self.nodes("card0", "renderD128")
        self.nodes("card1", "renderD129", bdf="0000:01:00.0")
        (self.dir / "lxc/104.conf").write_text("dev0: /dev/dri/renderD129\n")
        (self.dir / "boot/vmlinuz-6.14.11-9-pve").write_text("")
        code = ('SRIOV_DEVICE_ID=46a3; SRIOV_PLATFORM="Alder Lake-P"; SRIOV_UNSUPPORTED=""\n'
                '_sriov_manual_setup() { :; }; _sriov_vm_mode_settings() { :; }; _sriov_impact_text() { :; }\n'
                '_sriov_detect_bootloader() { echo grub; }; _sriov_configured_cmdline() { echo "quiet"; }\n'
                '_sriov_iommu_active() { return 0; }; _sriov_initramfs_available() { return 0; }\n'
                f'_sriov_refresh_boot() {{ echo REFRESH; return {refresh_rc}; }}\n'
                '_sriov_update_initramfs() { echo INITRAMFS; return 0; }\n'
                '_sriov_action_enable; echo "rc=$?"')
        return self.run_action(code, SRIOV_VFS="2")

    def test_enable_loads_xe_early_and_records_it(self):
        done = self.enable(0)
        self.assertIn("rc=0", done.stdout)
        self.assertEqual(self.modules.read_text(), f"raid1\n{self.MARK}\nxe\n")
        state = self.state.read_text()
        for line in ("INITRAMFS_XE=1", 'LXC_OTHER_GPU_CTS="104"', "IGPU_CARD_BEFORE=card0",
                     'TOKENS="xe.force_probe=46a3 i915.force_probe=!46a3"'):
            self.assertIn(line, state)
        # The newest installed kernel is older than 7.0: enable warns.
        self.assertIn("(6.14.11-9-pve) is older than 7.0", done.stdout)
        self.assertIn(self.TOKENS, self.dropin.read_text())

    def test_a_failed_enable_leaves_nothing_behind(self):
        done = self.enable(1)
        self.assertIn("rc=1", done.stdout)
        self.assertIn("Nothing was changed", done.stdout)
        self.assertFalse(self.state.exists() or self.dropin.exists())
        self.assertEqual(self.modules.read_text(), "raid1\n")


class PlatformList(unittest.TestCase):
    def test_the_list_comes_from_the_kernel_source_and_is_well_formed(self):
        data = json.loads(PLATFORMS.read_text(encoding="utf-8"))
        self.assertEqual(data["source"], "linux v7.0 drivers/gpu/drm/xe/xe_pci.c")
        seen = set()
        for platform in data["platforms"]:
            self.assertTrue(platform["name"])
            self.assertIsInstance(platform["verified"], bool)
            for device in platform["device_ids"]:
                self.assertRegex(device, r"^[0-9a-f]{4}$")
                self.assertNotIn(device, seen)
                seen.add(device)
        verified = [p["name"] for p in data["platforms"] if p["verified"]]
        self.assertEqual(verified, ["Alder Lake-P"])
        names = {p["name"] for p in data["platforms"]}
        # Meteor Lake and Lunar Lake have no SR-IOV in that driver.
        self.assertTrue({"Tiger Lake", "Alder Lake-S", "Alder Lake-N", "Raptor Lake-P"} <= names)
        self.assertFalse({"Meteor Lake", "Arrow Lake", "Lunar Lake"} & names)

    @unittest.skipUnless(shutil.which("bash"), "bash is needed")
    def test_the_script_finds_the_platform_with_or_without_jq(self):
        self.assertEqual(lib('_sriov_platform_name 46A3').stdout.strip(), "Alder Lake-P")
        self.assertEqual(lib('_sriov_platform_name 7d55').stdout.strip(), "")
        if shutil.which("python3"):
            with tempfile.TemporaryDirectory() as folder:
                os.symlink(shutil.which("python3"), Path(folder) / "python3")
                for tool in ("bash", "cat", "dirname"):
                    if shutil.which(tool):
                        os.symlink(shutil.which(tool), Path(folder) / tool)
                done = lib('_sriov_platform_name a7a0', env={"PATH": folder})
                self.assertEqual(done.stdout.strip(), "Raptor Lake-P", done.stderr)


class Wiring(unittest.TestCase):
    def test_the_unit_runs_the_installed_helper_before_the_guests(self):
        unit = lib('_sriov_unit_content').stdout
        for line in ("Type=oneshot", "RemainAfterExit=yes", "Before=pve-guests.service",
                     "After=systemd-modules-load.service systemd-udevd.service",
                     "ConditionPathExists=/usr/local/share/proxmenux/igpu-sriov.conf",
                     "ExecStart=/bin/bash /usr/local/share/proxmenux/scripts/gpu_tpu/intel_sriov_boot.sh start",
                     "WantedBy=multi-user.target"):
            self.assertIn(line, unit)

    def test_the_monitor_runs_it_as_an_administrator_with_its_four_parameters(self):
        routes = (ROOT / "AppImage/scripts/flask_terminal_routes.py").read_text(encoding="utf-8")
        self.assertIn("'gpu_tpu/intel_igpu_sriov.sh': frozenset({'SRIOV_ACTION', 'SRIOV_VFS', 'SRIOV_VF', "
                      "'SRIOV_VMID'})", routes)
        self.assertIn("'gpu_tpu/intel_igpu_sriov.sh': 'admin'", routes)

    def test_the_uninstaller_disables_it_through_the_script(self):
        text = (ROOT / "scripts/post_install/uninstall-tools.sh").read_text(encoding="utf-8")
        body = re.search(r"(?ms)^uninstall_intel_igpu_sriov\(\) \{.*?^\}", text).group()
        self.assertIn("SRIOV_ACTION=disable SRIOV_NO_REBOOT_PROMPT=1", body)
        self.assertIn('intel_igpu_sriov) desc=', text)
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('SRIOV_TOOL_KEY="intel_igpu_sriov"', script)

    @unittest.skipUnless(BASH4 and shutil.which("jq"), "bash 4 and jq are needed")
    def test_a_failed_disable_is_reported_by_the_uninstaller(self):
        text = (ROOT / "scripts/post_install/uninstall-tools.sh").read_text(encoding="utf-8")
        functions = "\n".join(re.search(rf"(?ms)^{name}\(\) \{{.*?^\}}", text).group()
                              for name in ("uninstall_intel_igpu_sriov", "show_uninstall_menu"))
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "gpu_tpu").mkdir()
            (Path(folder) / "gpu_tpu/intel_igpu_sriov.sh").write_text("exit 1\n")
            tools = Path(folder) / "tools.json"
            tools.write_text('{"intel_igpu_sriov": true}')
            code = (STUBS + functions + '\nensure_tools_json() { :; }; migrate_installed_tools() { :; }\n'
                    'pmx_journal_context() { :; }; clear() { :; }; reboot() { echo REBOOTED; }\n'
                    'dialog() { case "$*" in *--checklist*) echo intel_igpu_sriov >&2; return 0 ;;'
                    ' *"Confirm Uninstallation"*) return 0 ;; *) return 1 ;; esac; }\n'
                    'uninstall_intel_igpu_sriov; echo "RC $?"\nshow_uninstall_menu < /dev/null\n')
            done = bash(code, env={"LOCAL_SCRIPTS": folder, "TOOLS_JSON": str(tools), "SRIOV_TEST_LOG": "/dev/null"})
        self.assertIn("RC 1", done.stdout, done.stderr)
        self.assertIn("ERROR Some optimizations could not be uninstalled", done.stdout)
        self.assertNotIn("SUCCESS Selected optimizations have been uninstalled.", done.stdout)
        self.assertNotIn("REBOOTED", done.stdout)

    def test_containers_from_oci_images_are_never_rewritten(self):
        script = SCRIPT.read_text(encoding="utf-8")
        body = re.search(r"(?ms)^_sriov_fix_nodes\(\) \{.*?^\}", script).group()
        self.assertLess(body.index("_sriov_is_oci_ct"), body.index('changed+=("$ctid")'))


if __name__ == "__main__":
    unittest.main()
