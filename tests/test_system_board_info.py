"""The Hardware page keeps its CPU and board blocks on ARM boards."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import system_board_info

ARM_LSCPU = """\
Architecture:             aarch64
  CPU op-mode(s):         32-bit, 64-bit
  Byte Order:             Little Endian
CPU(s):                   4
  On-line CPU(s) list:    0-3
Vendor ID:                ARM
  Model name:             Cortex-A76
    Model:                1
    Thread(s) per core:   1
    Core(s) per cluster:  4
    Socket(s):            -
    Cluster(s):           1
    Stepping:             r4p1
    CPU(s) scaling MHz:   62%
    CPU max MHz:          2400.0000
    CPU min MHz:          1500.0000
Caches (sum of all):
  L1d:                    256 KiB (4 instances)
  L1i:                    256 KiB (4 instances)
  L2:                     2 MiB (4 instances)
  L3:                     2 MiB (1 instance)
Vulnerabilities:
  Spectre v1:             Mitigation; __user pointer sanitization
"""

# lscpu on an RK3588: one block per core type, each with its own counts
BIG_LITTLE_LSCPU = """\
Architecture:                       aarch64
CPU(s):                             8
On-line CPU(s) list:                0-7
Vendor ID:                          ARM
Model name:                         Cortex-A55
Model:                              0
Thread(s) per core:                 1
Core(s) per socket:                 4
Socket(s):                          1
CPU max MHz:                        1800.0000
CPU min MHz:                        408.0000
Model name:                         Cortex-A76
Model:                              0
Thread(s) per core:                 1
Core(s) per socket:                 2
Socket(s):                          2
CPU max MHz:                        2352.0000
CPU min MHz:                        408.0000
"""

X86_LSCPU = """\
Architecture:                         x86_64
CPU(s):                               16
Model name:                           Intel(R) Core(TM) i7-10700 CPU @ 2.90GHz
Thread(s) per core:                   2
Core(s) per socket:                   8
Socket(s):                            1
CPU max MHz:                          4800.0000
CPU min MHz:                          800.0000
Virtualization:                       VT-x
L1d cache:                            256 KiB
L1i cache:                            256 KiB
L2 cache:                             2 MiB
L3 cache:                             16 MiB
"""


class LscpuTests(unittest.TestCase):
    def test_arm_dash_socket_count_keeps_the_rest_of_the_cpu_block(self):
        cpu = system_board_info.parse_lscpu(ARM_LSCPU)
        self.assertEqual(cpu["model"], "Cortex-A76")
        self.assertEqual(cpu["total_threads"], 4)
        self.assertEqual(cpu["max_mhz"], 2400.0)
        self.assertNotIn("sockets", cpu)

    def test_arm_cores_are_counted_per_cluster(self):
        cpu = system_board_info.parse_lscpu(ARM_LSCPU)
        self.assertEqual(cpu["cores_per_socket"], 4)

    def test_big_little_names_every_core_type_and_adds_their_cores(self):
        cpu = system_board_info.parse_lscpu(BIG_LITTLE_LSCPU)
        self.assertEqual(cpu["model"], "Cortex-A55 + Cortex-A76")
        self.assertEqual(cpu["cores_per_socket"], 8)
        self.assertNotIn("sockets", cpu)
        self.assertEqual(cpu["total_threads"], 8)

    def test_x86_output_is_read_as_before(self):
        cpu = system_board_info.parse_lscpu(X86_LSCPU)
        self.assertEqual(cpu["sockets"], 1)
        self.assertEqual(cpu["cores_per_socket"], 8)
        self.assertEqual(cpu["total_threads"], 16)
        self.assertEqual(cpu["virtualization"], "VT-x")
        self.assertEqual(cpu["l3_cache"], "16 MiB")
        self.assertEqual(cpu["min_mhz"], 800.0)

    def test_a_comma_decimal_separator_is_read(self):
        cpu = system_board_info.parse_lscpu("CPU max MHz: 1800,0000\nCPU min MHz: 600,0000\n")
        self.assertEqual(cpu["max_mhz"], 1800.0)
        self.assertEqual(cpu["min_mhz"], 600.0)

    def test_garbage_never_raises(self):
        self.assertEqual(system_board_info.parse_lscpu(""), {})
        self.assertEqual(system_board_info.parse_lscpu("Socket(s): many\nCPU(s):\n"), {})


class ReadCpuTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cpus = self.root / "cpu"
        self.kvm = self.root / "kvm"

    def topology(self, groups):
        for number, siblings in enumerate(groups):
            folder = self.cpus / f"cpu{number}" / "topology"
            folder.mkdir(parents=True)
            (folder / "core_cpus_list").write_text(siblings + "\n")

    def read(self, output):
        return system_board_info.read_cpu(output, str(self.cpus), str(self.kvm))

    def test_the_kernel_topology_counts_cores_lscpu_leaves_out(self):
        self.topology(["0-1", "0-1", "2-3", "2-3"])
        cpu = self.read("CPU(s): 4\nModel name: Cortex-A72\nSocket(s): -\n")
        self.assertEqual(cpu["cores_per_socket"], 2)

    def test_kvm_is_the_virtualization_of_an_arm_host(self):
        self.kvm.write_text("")
        self.assertEqual(self.read(ARM_LSCPU)["virtualization"], "KVM")

    def test_no_kvm_device_leaves_virtualization_out(self):
        self.assertNotIn("virtualization", self.read(ARM_LSCPU))

    def test_x86_keeps_what_lscpu_says(self):
        self.topology(["0,8", "1,9", "2,10"])
        self.kvm.write_text("")
        self.assertEqual(self.read(X86_LSCPU), system_board_info.parse_lscpu(X86_LSCPU))


class DeviceTreeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_raspberry_pi_board_comes_from_the_device_tree(self):
        (self.root / "model").write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\x00")
        (self.root / "serial-number").write_bytes(b"d83adde2e1b9f5c2\x00")
        (self.root / "compatible").write_bytes(b"raspberrypi,5-model-b\x00brcm,bcm2712\x00")
        board = system_board_info.read_device_tree_board(str(self.root))
        # The model already names the maker; the last compatible is the SoC
        self.assertEqual(board, {
            "model": "Raspberry Pi 5 Model B Rev 1.0",
            "serial": "d83adde2e1b9f5c2",
            "soc": "Broadcom BCM2712",
        })

    def test_a_maker_the_model_does_not_name_is_kept(self):
        (self.root / "model").write_bytes(b"FriendlyElec NanoPi R6S\x00")
        (self.root / "compatible").write_bytes(b"friendlyarm,nanopi-r6s\x00rockchip,rk3588s\x00")
        board = system_board_info.read_device_tree_board(str(self.root))
        self.assertEqual(board["manufacturer"], "friendlyarm")
        self.assertEqual(board["soc"], "Rockchip RK3588S")

    def test_an_unknown_soc_vendor_is_shown_as_written(self):
        self.assertEqual(system_board_info.soc_name("acme,widget-9"), "acme widget-9")

    def test_x86_host_without_device_tree_gets_nothing(self):
        board = system_board_info.read_device_tree_board(str(self.root / "missing"))
        self.assertEqual(board, {})


class BoardIdentityTests(unittest.TestCase):
    """One decision for the Hardware page and the audit."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "model").write_bytes(b"Raspberry Pi Compute Module 5 Rev 1.0\x00")
        (self.root / "compatible").write_bytes(b"raspberrypi,5-compute-module\x00brcm,bcm2712\x00")

    def test_empty_or_placeholder_dmi_falls_back_to_the_device_tree(self):
        for dmi in ({}, {"manufacturer": "", "model": ""}, {"manufacturer": "Default string"}):
            board = system_board_info.board_identity(dmi, str(self.root))
            self.assertEqual(board["model"], "Raspberry Pi Compute Module 5 Rev 1.0")
            self.assertEqual(board["soc"], "Broadcom BCM2712")

    def test_any_dmi_field_keeps_dmi(self):
        dmi = {"manufacturer": "", "model": "Board X"}
        self.assertIs(system_board_info.board_identity(dmi, str(self.root)), dmi)

    def test_a_host_without_device_tree_keeps_its_dmi_fields(self):
        dmi = {"manufacturer": "", "model": ""}
        self.assertIs(system_board_info.board_identity(dmi, str(self.root / "missing")), dmi)


if __name__ == "__main__":
    unittest.main()
