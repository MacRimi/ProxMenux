"""An application on DHCP finds its address when it starts: Proxmox asks it
only once the application runs, so a mount hook asks it first for the DHCP
interfaces of each start. The hook line is the same on every container, is
not a setting, and does nothing where ProxMenux is missing."""

import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_accelerators  # noqa: E402
import oci_console  # noqa: E402
import oci_dhcp_lease as lease  # noqa: E402
import oci_nvidia_dynamic as dynamic  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402


class InterfacesOfEachStart(unittest.TestCase):
    def note(self, config):
        with tempfile.TemporaryDirectory() as folder:
            configs, hooks = Path(folder) / "pve", Path(folder) / "lxc"
            configs.mkdir()
            (configs / "135.conf").write_text(config)
            with patch.object(lease, "CONFIGS", configs), patch.object(lease, "HOOKS", hooks):
                names = lease.before_start(135)
                note = hooks / "135" / "hook" / lease.BEFORE_START
                return names, note.read_text() if note.exists() else None

    def test_the_dhcp_interfaces_proxmox_manages_are_noted(self):
        config = ("net0: name=eth0,bridge=vmbr0,host-managed=1,hwaddr=BC:24:11:00:00:01,ip=dhcp,type=veth\n"
                  "net1: name=eth1,bridge=vmbr1,host-managed=1,ip=10.77.0.2/16,type=veth\n")
        self.assertEqual(self.note(config), (["eth0"], "eth0\n"))

    def test_a_fixed_address_or_an_interface_proxmox_does_not_manage_leaves_nothing(self):
        for line in ("net0: name=eth0,bridge=vmbr0,host-managed=1,ip=192.168.0.65/24,gw=192.168.0.1,type=veth",
                     "net0: name=eth0,bridge=vmbr0,ip=dhcp,type=veth",
                     "net0: name=eth0,bridge=vmbr0,host-managed=1,ip=manual,type=veth"):
            with self.subTest(line=line):
                self.assertEqual(self.note(line + "\n"), ([], None))

    def test_a_snapshot_section_is_not_read(self):
        config = ("net0: name=eth0,host-managed=1,ip=192.168.0.65/24,type=veth\n\n[before]\n"
                  "net0: name=eth0,host-managed=1,ip=dhcp,type=veth\n")
        self.assertEqual(self.note(config), ([], None))


class TheHookLine(unittest.TestCase):
    def test_it_is_guarded_and_has_no_bracket_proxmox_would_read_as_a_snapshot(self):
        line = oci_console.DHCP_HOOK
        self.assertTrue(line.startswith("lxc.hook.mount: /bin/sh -c 'test -x "))
        self.assertIn("; exit 0'", line)
        self.assertNotIn("[", line)
        self.assertTrue(oci_console.is_dhcp_hook(line + "\n"))
        self.assertFalse(oci_console.is_dhcp_hook(line.replace("exit 0", "id; exit 0")))

    def test_it_is_not_a_setting_of_the_container(self):
        config = ("arch: amd64\nlxc.hook.mount: /usr/local/lib/proxmenux/oci/nvidia-mount-x.sh\n"
                  f"{oci_console.DHCP_HOOK}\n").encode()
        self.assertEqual(oci_console.without_dhcp_hook(config),
                         b"arch: amd64\nlxc.hook.mount: /usr/local/lib/proxmenux/oci/nvidia-mount-x.sh\n")
        self.assertNotIn("lxc.hook.mount", transaction.settings(f"arch: amd64\n{oci_console.DHCP_HOOK}\n".encode()))

    def test_the_dynamic_nvidia_check_counts_only_its_own_hook(self):
        hook = "/usr/local/lib/proxmenux/oci/nvidia-mount-" + "a" * 64 + ".sh"
        config = f"lxc.hook.mount: {hook}\n{oci_console.DHCP_HOOK}\n".encode()
        hooks = [line.split(": ", 1)[1] for line in config.decode().splitlines()
                 if line.startswith("lxc.hook.mount: ") and not oci_console.is_dhcp_hook(line)]
        self.assertEqual(hooks, [hook])
        source = Path(oci_accelerators.__file__).read_text()
        self.assertIn("not oci_console.is_dhcp_hook(line)", source)

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "the NVIDIA hook must belong to root")
    def test_a_dynamic_nvidia_container_with_the_hook_passes_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            hook = Path(tmp) / "nvidia-mount.sh"
            hook.write_text("#!/bin/sh\n")
            hook.chmod(0o755)
            digest = hashlib.sha256(hook.read_bytes()).hexdigest()
            inventory = {"gpus": ["NVIDIA GeForce RTX 3060, GPU-1234, 550.0"]}
            config = "\n".join(["lxc.environment: NVIDIA_VISIBLE_DEVICES=all",
                                "lxc.environment: NVIDIA_DRIVER_CAPABILITIES=compute,utility,video",
                                f"lxc.hook.mount: {hook}", oci_console.start_mark_hook(165),
                                oci_console.DHCP_HOOK]).encode()
            with patch.object(dynamic.nv, "mount_lines", return_value=[]), patch.object(dynamic.nv, "check_devices"):
                self.assertEqual(dynamic.validate(config, inventory, inventory, hook, digest)["hook_sha256"], digest)

    def test_every_reader_of_mount_hooks_knows_it(self):
        for name in ("oci_restore_recovery.py", "oci_stack_replay.py", "oci_nvidia_dynamic.py",
                     "oci_runtime_settings.py", "oci_instance_transaction.py"):
            with self.subTest(name=name):
                self.assertIn("dhcp_hook", (ROOT / "remote" / name).read_text())


class WrittenOnEveryCreation(unittest.TestCase):
    def configured(self, text):
        with tempfile.TemporaryDirectory() as folder:
            conf = Path(folder) / "135.conf"
            conf.write_text(text)
            real = Path

            def redirected(value, *rest):
                return conf if str(value) == "/etc/pve/lxc/135.conf" else real(value, *rest)
            with patch.object(oci_console, "LOG_DIR", Path(folder) / "log"), \
                    patch.object(oci_console, "_ensure_logrotate"), patch.object(oci_console, "Path", redirected):
                oci_console.enable_log(135)
                oci_console.enable_log(135)
            return conf.read_text()

    def test_a_container_with_a_network_gets_it_once_and_its_snapshots_are_left_alone(self):
        text = self.configured("arch: amd64\nnet0: name=eth0,host-managed=1,ip=dhcp,type=veth\n\n[snap]\narch: amd64\n")
        current, _, snapshot = text.partition("\n[")
        self.assertEqual(current.splitlines().count(oci_console.DHCP_HOOK), 1)
        self.assertNotIn("lxc.hook.mount", snapshot)

    def test_a_host_monitor_without_a_network_of_its_own_does_not(self):
        self.assertNotIn(oci_console.DHCP_HOOK, self.configured("arch: amd64\nlxc.net.0.type: none\n"))


class TheScript(unittest.TestCase):
    def test_it_never_stops_the_start_and_cleans_up(self):
        script = (ROOT / "remote" / "oci_dhcp_before_start.sh").read_text()
        self.assertTrue(script.rstrip().endswith("exit 0"))
        self.assertIn("-d -1 -4", script)
        self.assertIn('wait "$pid"', script)
        self.assertIn('rm -rf "$work"', script)
        self.assertTrue(os.access(ROOT / "remote" / "oci_dhcp_before_start.sh", os.X_OK))

    def test_the_start_hook_notes_the_interfaces(self):
        self.assertIn('--before-start "$1"', (ROOT / "remote" / "oci_console_mark.sh").read_text())


if __name__ == "__main__":
    unittest.main()
