"""Installed memory read from SMBIOS, EDAC, the device tree or /proc/meminfo."""

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import audit_inventory  # noqa: E402
import memory_info  # noqa: E402

DMIDECODE = """# dmidecode 3.6
Getting SMBIOS data from sysfs.
SMBIOS 3.6.0 present.

Handle 0x003B, DMI type 16, 23 bytes
Physical Memory Array
\tLocation: System Board Or Motherboard
\tUse: System Memory
\tError Correction Type: None
\tMaximum Capacity: 64 GB
\tNumber Of Devices: 2

Handle 0x003C, DMI type 17, 92 bytes
Memory Device
\tSize: 32 GB
\tForm Factor: SODIMM
\tLocator: Controller0-ChannelA-DIMM0
\tType: DDR5
\tType Detail: Synchronous
\tSpeed: 4800 MT/s
\tManufacturer: Micron Technology
\tSerial Number: EB4CD78D
\tPart Number: CT32G48C40S5.M16D1
\tConfigured Memory Speed: 4800 MT/s
\tConfigured Voltage: 1.1 V
\tMemory Subsystem Controller Manufacturer ID: Unknown

Handle 0x003D, DMI type 17, 92 bytes
Memory Device
\tSize: No Module Installed
\tForm Factor: SODIMM
\tLocator: Controller1-ChannelA-DIMM0
\tType: Unknown
"""

NO_SMBIOS = "# dmidecode 3.6\n# No SMBIOS nor DMI entry point found, sorry.\n"

# A board with 8 GiB, of which the firmware keeps 4 MiB: three ranges with
# two address cells and two size cells.
PI_REG = bytes.fromhex(
    "00000000 00000000 00000000 3fc00000"
    "00000000 40000000 00000000 c0000000"
    "00000001 00000000 00000001 00000000".replace(" ", ""))


class Ctx:
    def __init__(self, output):
        self.output = output

    def run(self, cmd, timeout=0):
        return 0, self.output


class MemoryInfoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.write("proc/meminfo", "MemTotal:        8145664 kB\nMemFree: 1 kB\n")

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def device_tree(self, nodes=(("memory@0", b"memory\0", PI_REG, None),)):
        self.write("proc/device-tree/#address-cells", (2).to_bytes(4, "big"))
        self.write("proc/device-tree/#size-cells", (2).to_bytes(4, "big"))
        self.write("proc/device-tree/chosen/bootargs", b"console=ttyAMA0\0")
        for name, device_type, reg, status in nodes:
            self.write(f"proc/device-tree/{name}/device_type", device_type)
            self.write(f"proc/device-tree/{name}/reg", reg)
            if status is not None:
                self.write(f"proc/device-tree/{name}/status", status)

    def test_smbios_modules_keep_the_hardware_page_fields(self):
        memory = memory_info.read_memory(DMIDECODE, self.root)

        self.assertEqual(memory["source"], "smbios")
        self.assertEqual(memory["installed_bytes"], 32 * 1024 ** 3)
        self.assertEqual(memory["usable_bytes"], 8145664 * 1024)
        self.assertEqual((memory["type"], memory["speed"]), ("DDR5", "4800 MT/s"))
        self.assertEqual(memory["error_correction"], "None")
        self.assertEqual((memory["slots_total"], memory["slots_empty"]), (2, 1))
        [module] = memory["modules"]
        self.assertEqual(module["slot"], "Controller0-ChannelA-DIMM0")
        self.assertEqual(module["size"], 32 * 1024 * 1024)
        self.assertEqual(module["configured_speed"], "4800 MT/s")
        self.assertEqual(module["max_speed"], "4800 MT/s")
        self.assertEqual(module["manufacturer"], "Micron Technology")
        self.assertEqual(module["serial"], "EB4CD78D")
        self.assertEqual(module["voltage"], "1.1 V")

    def test_unknown_module_voltage_is_left_out(self):
        text = DMIDECODE.replace("Configured Voltage: 1.1 V", "Configured Voltage: Unknown")

        [module] = memory_info.read_memory(text, self.root)["modules"]

        self.assertNotIn("voltage", module)

    def test_smbios_wins_over_the_device_tree(self):
        self.device_tree()

        self.assertEqual(memory_info.read_memory(DMIDECODE, self.root)["source"], "smbios")

    def test_audit_inventory_counts_slots_with_the_same_parser(self):
        result = audit_inventory._memory_modules(Ctx(DMIDECODE), self.root)

        self.assertEqual((result["slots"], result["populated"], result["empty"]), (2, 1, 1))
        self.assertEqual((result["source"], result["installed_bytes"]), ("smbios", 32 * 1024 ** 3))
        self.assertEqual(result["modules"], [{
            "locator": "Controller0-ChannelA-DIMM0", "size": "32 GB", "type": "DDR5",
            "form_factor": "SODIMM", "speed": "4800 MT/s",
            "manufacturer": "Micron Technology", "part_number": "CT32G48C40S5.M16D1",
        }])

    def test_audit_inventory_reports_the_device_tree_size_like_the_hardware_page(self):
        self.device_tree()

        result = audit_inventory._memory_modules(Ctx(NO_SMBIOS), self.root)

        self.assertEqual(result["source"], "device-tree")
        self.assertEqual(result["installed_bytes"], 8188 * 1024 ** 2)
        self.assertEqual(result["usable_bytes"], 8145664 * 1024)
        self.assertEqual((result["slots"], result["populated"], result["empty"], result["modules"]),
                         (None, 0, 0, []))

    def test_audit_inventory_keeps_slots_that_report_no_module(self):
        empty_slots = DMIDECODE.replace("\tSize: 32 GB\n", "\tSize: No Module Installed\n")

        result = audit_inventory._memory_modules(Ctx(empty_slots), self.root)

        self.assertEqual((result["slots"], result["populated"], result["empty"]), (2, 0, 2))

    def test_device_tree_gives_the_installed_size_without_smbios(self):
        self.device_tree()

        memory = memory_info.read_memory(NO_SMBIOS, self.root)

        self.assertEqual(memory["source"], "device-tree")
        self.assertEqual(memory["installed_bytes"], 8188 * 1024 ** 2)
        self.assertEqual(memory["modules"], [])
        self.assertIsNone(memory["type"])
        self.assertIsNone(memory["speed"])
        self.assertIsNone(memory["slots_total"])

    def test_device_tree_without_memory_nodes_is_not_a_source(self):
        # An EFI stub on ACPI machines leaves a tree with /chosen only.
        self.device_tree(nodes=())

        memory = memory_info.read_memory(NO_SMBIOS, self.root)

        self.assertIsNone(memory["source"])
        self.assertIsNone(memory["installed_bytes"])
        self.assertEqual(memory["usable_bytes"], 8145664 * 1024)

    def test_disabled_and_untyped_memory_nodes_are_skipped(self):
        small = bytes.fromhex("00000000000000000000000040000000")
        self.device_tree(nodes=(
            ("memory@0", b"memory\0", small, None),
            ("memory@80000000", b"memory\0", small, b"disabled\0"),
            ("memory@c0000000", b"reserved\0", small, None),
        ))

        self.assertEqual(memory_info.read_memory(NO_SMBIOS, self.root)["installed_bytes"], 1024 ** 3)

    def test_edac_dimms_stand_in_for_smbios(self):
        for index, label in enumerate(("CPU_SrcID#0_Ha#0_Chan#0_DIMM#0", "CPU_SrcID#0_Ha#0_Chan#1_DIMM#0")):
            base = f"sys/devices/system/edac/mc/mc0/dimm{index}"
            self.write(f"{base}/size", "16384\n")
            self.write(f"{base}/dimm_label", label + "\n")
            self.write(f"{base}/dimm_mem_type", "Registered-DDR4\n")
            self.write(f"{base}/dimm_edac_mode", "SECDED\n")
        self.write("sys/devices/system/edac/mc/mc0/dimm2/size", "0\n")
        self.device_tree()

        memory = memory_info.read_memory(NO_SMBIOS, self.root)

        self.assertEqual(memory["source"], "edac")
        self.assertEqual(memory["installed_bytes"], 32 * 1024 ** 3)
        self.assertEqual(memory["type"], "Registered-DDR4")
        self.assertEqual(memory["error_correction"], "SECDED")
        self.assertEqual([module["slot"] for module in memory["modules"]],
                         ["CPU_SrcID#0_Ha#0_Chan#0_DIMM#0", "CPU_SrcID#0_Ha#0_Chan#1_DIMM#0"])

    def test_empty_edac_tree_falls_through(self):
        (self.root / "sys/devices/system/edac/mc/power").mkdir(parents=True)

        memory = memory_info.read_memory(NO_SMBIOS, self.root)

        self.assertIsNone(memory["source"])
        self.assertEqual(memory["modules"], [])


if __name__ == "__main__":
    unittest.main()
