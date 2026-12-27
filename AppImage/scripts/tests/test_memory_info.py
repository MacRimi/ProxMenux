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

# A desktop board that names its channels in Bank Locator.
TWO_CHANNELS = '\nHandle 0x0, DMI type 16, 23 bytes\nPhysical Memory Array\n\tUse: System Memory\n\tError Correction Type: None\n\tMaximum Capacity: 96 GB\n\tNumber Of Devices: 2\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: 16 GB\n\tForm Factor: SODIMM\n\tLocator: DIMM 0\n\tBank Locator: P0 CHANNEL A\n\tType: DDR5\n\tType Detail: Synchronous\n\tSpeed: 4800 MT/s\n\tManufacturer: A-DATA Technology\n\tPart Number:                     \n\tRank: 1\n\tConfigured Memory Speed: 4800 MT/s\n\tConfigured Voltage: 1.1 V\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: 16 GB\n\tForm Factor: SODIMM\n\tLocator: DIMM 0\n\tBank Locator: P0 CHANNEL B\n\tType: DDR5\n\tType Detail: Synchronous\n\tSpeed: 4800 MT/s\n\tManufacturer: A-DATA Technology\n\tPart Number: \n\tRank: 1\n\tConfigured Memory Speed: 4800 MT/s\n\tConfigured Voltage: 1.1 V\n'

# A server with two processors and four slots each, half of them empty.
TWO_CPUS = '\nHandle 0x0, DMI type 16, 23 bytes\nPhysical Memory Array\n\tUse: System Memory\n\tError Correction Type: Multi-bit ECC\n\tMaximum Capacity: 512 GB\n\tNumber Of Devices: 4\n\nHandle 0x0, DMI type 16, 23 bytes\nPhysical Memory Array\n\tUse: System Memory\n\tError Correction Type: Multi-bit ECC\n\tMaximum Capacity: 512 GB\n\tNumber Of Devices: 4\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: No Module Installed\n\tForm Factor: DIMM\n\tLocator: PROC 1 DIMM 1\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: No Module Installed\n\tForm Factor: DIMM\n\tLocator: PROC 1 DIMM 2\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: 32 GB\n\tForm Factor: DIMM\n\tLocator: PROC 1 DIMM 3\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous Registered (Buffered)\n\tSpeed: 2133 MT/s\n\tManufacturer: HP\n\tPart Number: 752370-091\n\tRank: 2\n\tConfigured Memory Speed: 2133 MT/s\n\tConfigured Voltage: 1.2 V\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: 32 GB\n\tForm Factor: DIMM\n\tLocator: PROC 1 DIMM 4\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous Registered (Buffered)\n\tSpeed: 2133 MT/s\n\tManufacturer: HP\n\tPart Number: 752370-091\n\tRank: 2\n\tConfigured Memory Speed: 2133 MT/s\n\tConfigured Voltage: 1.2 V\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: 32 GB\n\tForm Factor: DIMM\n\tLocator: PROC 2 DIMM 1\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous Registered (Buffered)\n\tSpeed: 2133 MT/s\n\tManufacturer: HP\n\tPart Number: 752370-091\n\tRank: 2\n\tConfigured Memory Speed: 2133 MT/s\n\tConfigured Voltage: 1.2 V\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: 32 GB\n\tForm Factor: DIMM\n\tLocator: PROC 2 DIMM 2\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous Registered (Buffered)\n\tSpeed: 2133 MT/s\n\tManufacturer: HP\n\tPart Number: 752370-091\n\tRank: 2\n\tConfigured Memory Speed: 2133 MT/s\n\tConfigured Voltage: 1.2 V\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: No Module Installed\n\tForm Factor: DIMM\n\tLocator: PROC 2 DIMM 3\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous\n\nHandle 0x1, DMI type 17, 92 bytes\nMemory Device\n\tSize: No Module Installed\n\tForm Factor: DIMM\n\tLocator: PROC 2 DIMM 4\n\tBank Locator: Not Specified\n\tType: DDR4\n\tType Detail: Synchronous\n'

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

    def test_channels_come_from_the_bank_locator(self):
        memory = memory_info.read_memory(TWO_CHANNELS, self.root)
        self.assertEqual([(m["slot"], m["channel"], m["cpu"]) for m in memory["modules"]],
                         [("DIMM 0", "A", 1), ("DIMM 0", "B", 1)])
        # A part number of spaces is no part number.
        self.assertNotIn("part_number", memory["modules"][0])
        # Unbuffered (Unregistered) is not an RDIMM.
        self.assertNotIn("registered", memory["modules"][0])
        self.assertEqual(memory["max_capacity_bytes"], 96 * 1024 ** 3)

    def test_a_server_groups_its_slots_by_processor(self):
        memory = memory_info.read_memory(TWO_CPUS, self.root)
        self.assertEqual([(s["slot"], s["cpu"], s["channel"], s["size"] > 0) for s in memory["slots"]], [
            ("PROC 1 DIMM 1", 1, None, False), ("PROC 1 DIMM 2", 1, None, False),
            ("PROC 1 DIMM 3", 1, None, True), ("PROC 1 DIMM 4", 1, None, True),
            ("PROC 2 DIMM 1", 2, None, True), ("PROC 2 DIMM 2", 2, None, True),
            ("PROC 2 DIMM 3", 2, None, False), ("PROC 2 DIMM 4", 2, None, False)])
        module = memory["modules"][0]
        self.assertEqual((module["registered"], module["rank"], module["part_number"]), (True, 2, "752370-091"))
        self.assertEqual(memory["max_capacity_bytes"], 1024 ** 4)
        self.assertEqual((memory["slots_total"], memory["slots_empty"]), (8, 4))

    def test_intel_controllers_keep_their_channels_apart(self):
        place = memory_info._location
        self.assertEqual(place("Controller0-ChannelA-DIMM0", "BANK 0")["channel"], "0A")
        self.assertEqual(place("Controller1-ChannelA-DIMM0", "BANK 0")["channel"], "1A")
        self.assertEqual(place("DIMM1", "BANK 1"), {"cpu": None, "channel": None})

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
