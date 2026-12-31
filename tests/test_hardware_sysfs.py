"""Sensors, network adapters and GPUs as sysfs describes them.

The trees below copy the layout of a Raspberry Pi CM5 (RP1 I/O controller,
RTL8125 on PCIe, V3D and VC6 DRM devices) and of x86 hosts (coretemp,
igc NICs, i915 and simpledrm).
"""
from pathlib import Path
import ast
import os
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import cpu_sensors
import hardware_sysfs
import system_board_info
import audit_inventory

PI_SENSORS = """\
rpi_volt-isa-0000
Adapter: ISA adapter
in0:              N/A

cpu_thermal-virtual-0
Adapter: Virtual device
temp1:        +50.7°C

r8169_1_800:00-mdio-0
Adapter: MDIO adapter
temp1:        +36.0°C  (high = +120.0°C)

rp1_adc-isa-c8000
Adapter: ISA adapter
in1:           1.47 V
temp1:        +59.0°C
"""

X86_SENSORS = """\
nvme-pci-0400
Adapter: PCI adapter
Composite:    +52.9°C  (low  =  -5.2°C, high = +79.8°C)
                       (crit = +84.8°C)

coretemp-isa-0000
Adapter: ISA adapter
Package id 0:  +55.0°C  (high = +100.0°C, crit = +100.0°C)
Core 0:        +55.0°C  (high = +100.0°C, crit = +100.0°C)

acpitz-acpi-0
Adapter: ACPI interface
temp1:        +27.8°C
"""


class SysfsTree:
    """A throwaway /sys with devices, class links and driver links."""

    def __init__(self, root: Path):
        self.root = root
        self.devices = root / "devices"

    def device(self, relative, subsystem=None, driver=None, of_compatible=None):
        path = self.devices / relative
        path.mkdir(parents=True, exist_ok=True)
        if subsystem:
            target = self.root / "bus" / subsystem
            target.mkdir(parents=True, exist_ok=True)
            os.symlink(target, path / "subsystem")
        if driver:
            target = self.root / "drivers" / driver
            target.mkdir(parents=True, exist_ok=True)
            os.symlink(target, path / "driver")
        if of_compatible is not None:
            (path / "of_node").mkdir()
            if of_compatible:
                (path / "of_node" / "compatible").write_bytes(
                    b"".join(entry.encode() + b"\x00" for entry in of_compatible))
        return path

    def hwmon(self, number, name, device):
        path = self.root / "class/hwmon" / f"hwmon{number}"
        path.mkdir(parents=True)
        (path / "name").write_text(name + "\n")
        os.symlink(device, path / "device")

    def net(self, name, device=None, speed="1000", wireless=False):
        path = self.root / "class/net" / name
        path.mkdir(parents=True)
        (path / "address").write_text("2c:cf:67:00:00:01\n")
        (path / "operstate").write_text("up\n")
        (path / "speed").write_text(speed + "\n")
        if wireless:
            (path / "wireless").mkdir()
        if device:
            os.symlink(device, path / "device")
            (device / "net" / name).mkdir(parents=True, exist_ok=True)

    def drm(self, name, device):
        path = self.root / "class/drm" / name
        path.mkdir(parents=True)
        os.symlink(device, path / "device")

    def device_link(self, supplier, consumer):
        """A device link, as the kernel lays it out under virtual/devlink."""
        link = self.devices / "virtual/devlink" / f"{supplier.name}--{consumer.name}"
        link.mkdir(parents=True)
        os.symlink(consumer, link / "consumer")
        os.symlink(supplier, link / "supplier")
        os.symlink(link, supplier / f"consumer:platform:{consumer.name}")

    def thermal_zone(self, number, zone_type, in_device_tree=False):
        zone = self.device(f"virtual/thermal/thermal_zone{number}", subsystem="thermal")
        (zone / "type").write_text(zone_type + "\n")
        if in_device_tree:
            (self.root / "device-tree/thermal-zones" / zone_type).mkdir(parents=True)
        return zone


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sys = SysfsTree(Path(os.path.realpath(folder.name)))
        (self.sys.root / "class/hwmon").mkdir(parents=True)
        (self.sys.root / "class/net").mkdir(parents=True)
        (self.sys.root / "class/drm").mkdir(parents=True)
        (self.sys.root / "bus/pci/devices").mkdir(parents=True)
        (self.sys.root / "device-tree").mkdir()

    @property
    def hwmon_root(self):
        return str(self.sys.root / "class/hwmon")

    @property
    def dt_root(self):
        return str(self.sys.root / "device-tree")

    @property
    def pci_root(self):
        return str(self.sys.root / "bus/pci/devices")

    @property
    def net_root(self):
        return str(self.sys.root / "class/net")

    def pci_function(self, relative, driver):
        device = self.sys.device(relative, subsystem="pci", driver=driver)
        os.symlink(device, self.sys.root / "bus/pci/devices" / device.name)
        return device

    def pi(self):
        zone = self.sys.thermal_zone(0, "cpu-thermal", in_device_tree=True)
        # Bridges and taps live in the virtual tree too
        (self.sys.devices / "virtual/net/fwbr100i0").mkdir(parents=True)
        self.sys.hwmon(0, "cpu_thermal", zone)
        adc = self.sys.device("platform/axi/1000120000.pcie/1f000c8000.adc", subsystem="platform",
                              of_compatible=["raspberrypi,rp1-adc"])
        self.sys.hwmon(1, "rp1_adc", adc)
        firmware = self.sys.device("platform/soc/firmware/raspberrypi-hwmon", subsystem="platform")
        self.sys.hwmon(2, "rpi_volt", firmware)
        nic = self.pci_function("platform/axi/1000110000.pcie/pci0001:00/0001:00:00.0/0001:08:00.0", "r8169")
        phy = self.sys.device(f"{nic.relative_to(self.sys.devices)}/mdio_bus/r8169-1-800/r8169-1-800:00",
                              subsystem="mdio_bus")
        self.sys.hwmon(3, "r8169_1_800:00", phy)
        rp1 = self.pci_function("platform/axi/1000120000.pcie/pci0002:00/0002:00:00.0/0002:01:00.0", "rp1")
        gem = self.sys.device("platform/axi/1000120000.pcie/1f00100000.ethernet", subsystem="platform",
                              driver="macb", of_compatible=["raspberrypi,rp1-gem", "cdns,macb"])
        gpio = self.sys.device("platform/axi/1000120000.pcie/1f000d0000.gpio", subsystem="platform",
                               driver="rp1-gpio")
        self.sys.device_link(rp1, gem)
        self.sys.device_link(rp1, gpio)
        self.sys.net("eth0", gem)
        self.sys.net("eth1", nic, speed="-1")
        self.sys.net("vmbr0")
        v3d = self.sys.device("platform/axi/1002000000.v3d", subsystem="platform", driver="v3d",
                              of_compatible=["brcm,2712-v3d"])
        vc6 = self.sys.device("platform/gpu", subsystem="platform", driver="vc4-drm",
                              of_compatible=["brcm,bcm2712-vc6"])
        self.sys.drm("card0", v3d)
        self.sys.drm("renderD128", v3d)
        self.sys.drm("card1", vc6)
        self.sys.drm("card1-HDMI-A-1", vc6)

    def x86(self):
        coretemp = self.sys.device("platform/coretemp.0", subsystem="platform", driver="coretemp")
        self.sys.hwmon(0, "coretemp", coretemp)
        # The ACPI thermal zone: its hwmon hangs from the zone, which links
        # to its ACPI companion
        zone = self.sys.thermal_zone(0, "acpitz")
        acpi = self.sys.device("LNXSYSTM:00/LNXSYBUS:00/LNXTHERM:00", subsystem="acpi")
        os.symlink(acpi, zone / "device")
        self.sys.hwmon(1, "acpitz", zone)
        for number, slot in enumerate(("0000:07:00.0", "0000:08:00.0")):
            nic = self.pci_function(f"pci0000:00/0000:00:1c.{number}/{slot}", "igc")
            self.sys.net(f"enp{number + 3}s0", nic)
        i915 = self.pci_function("pci0000:00/0000:00:02.0", "i915")
        self.sys.drm("card0", i915)
        self.sys.drm("renderD128", i915)
        fb = self.sys.device("platform/simple-framebuffer.0", subsystem="platform", driver="simpledrm",
                             of_compatible=[])
        self.sys.drm("card1", fb)


class SystemBatteryTests(Fixture):
    def setUp(self):
        super().setUp()
        self.root = self.sys.root / "class/power_supply"
        override = patch.object(hardware_sysfs, "POWER_SUPPLY_ROOT", str(self.root))
        override.start()
        self.addCleanup(override.stop)

    def supply(self, name, kind, **values):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        for key, value in dict(values, type=kind).items():
            (path / key).write_text(f"{value}\n")

    def test_supply_type_and_device_scope(self):
        self.assertEqual(hardware_sysfs.system_batteries(), [])
        self.supply("BAT0", "Battery", scope="Device", capacity=64)
        self.supply("BAT1", "Battery", present=0)
        self.supply("BAT2", "UPS")
        self.supply("ADP1", "Mains", online=1)
        self.assertEqual(hardware_sysfs.system_batteries(), [])
        self.supply("CMB0", "Battery", status="Full", capacity=100, charge_now=5881000,
                    charge_full=5881000, charge_full_design=6000000, current_now=0,
                    cycle_count=0, manufacturer="GDPT", model_name="CN6613-2S3P")
        self.assertEqual(hardware_sysfs.system_batteries(), [{
            "name": "CMB0", "low": None, "manufacturer": "GDPT", "model": "CN6613-2S3P", "status": "full",
            "capacity": 100, "health": 98, "cycles": None, "external": True, "runtime": None,
        }])

    def test_live_discharge_and_removal(self):
        self.supply("AC", "Mains", online=0)
        self.supply("mouse", "USB", scope="Device", online=1)
        self.supply("a", "Battery", capacity=0, status="Discharging", charge_now=500,
                    current_now=1000, cycle_count=4)
        self.supply("b", "Battery", scope="System", present=1, status="Discharging",
                    energy_now=4000, power_now=1000, energy_full=8000, energy_full_design=10000)
        a, b = hardware_sysfs.system_batteries()
        self.assertEqual((a["external"], a["capacity"], a["cycles"], a["runtime"]), (False, 0, 4, 1800))
        self.assertEqual((b["capacity"], b["health"], b["runtime"]), (50, 80, 14400))
        self.supply("USB-C", "USB", online=1)
        self.supply("b", "Battery", present=0)
        self.supply("a", "Battery", status="Not charging")
        a, = hardware_sysfs.system_batteries()
        self.assertTrue(a["external"])
        self.assertEqual(a["status"], "idle")
        self.assertIsNone(a["runtime"])

    def test_live_payload_keeps_nut_and_negative_discharge_current(self):
        self.supply("internal", "Battery", status="Discharging", charge_now=500,
                    current_now=-1000, capacity=50, capacity_level="Low")
        ns = flask_functions("get_hardware_live_info")
        ups = [{"name": "unrelated"}]
        ns.update(get_ups_info=lambda client=None: ups,
                  upsmon_client=types.SimpleNamespace(read_client=lambda: None))
        read = ns["get_hardware_live_info"]
        self.assertEqual(read()["batteries"][0]["runtime"], 1800)
        self.assertTrue(read()["batteries"][0]["low"])
        self.supply("internal", "Battery", status="Charging")
        self.assertIsNone(read()["batteries"][0]["runtime"])
        self.supply("internal", "Battery", present=0)
        self.assertEqual(read()["batteries"], [])
        self.assertEqual(read()["ups"], ups)

    def test_unavailable_or_inconsistent_readings(self):
        self.supply("AC", "Mains", online=0)
        self.supply("PD", "USB_PD", online="bad")
        self.supply("a", "Battery", status="Discharging", capacity=101, energy_now=123, current_now=12,
                    energy_full=0, energy_full_design=0, cycle_count=-1)
        a, = hardware_sysfs.system_batteries()
        for key in ("capacity", "external", "cycles", "runtime", "health"):
            self.assertIsNone(a[key])
        self.supply("PD", "USB_PD", online=2)
        self.supply("a", "Battery", power_now=1)
        a, = hardware_sysfs.system_batteries()
        self.assertTrue(a["external"])
        self.assertIsNone(a["runtime"])
        self.supply("a", "Battery", status="unexpected", capacity="9" * 5000)
        a, = hardware_sysfs.system_batteries()
        self.assertEqual(a["status"], "unknown")
        self.assertIsNone(a["capacity"])


class SensorsOutputTests(unittest.TestCase):
    def test_a_chip_name_with_a_colon_starts_its_own_chip(self):
        readings = [(chip, label) for chip, _a, label, _v in hardware_sysfs.iter_sensor_readings(PI_SENSORS)]
        self.assertIn(("r8169_1_800:00-mdio-0", "temp1"), readings)
        self.assertIn(("cpu_thermal-virtual-0", "temp1"), readings)
        self.assertEqual(sum(1 for chip, label in readings if chip == "cpu_thermal-virtual-0"), 1)

    def test_x86_output_reads_as_before(self):
        readings = list(hardware_sysfs.iter_sensor_readings(X86_SENSORS))
        self.assertEqual([(c, a, l) for c, a, l, _v in readings], [
            ("nvme-pci-0400", "PCI adapter", "Composite"),
            ("coretemp-isa-0000", "ISA adapter", "Package id 0"),
            ("coretemp-isa-0000", "ISA adapter", "Core 0"),
            ("acpitz-acpi-0", "ACPI interface", "temp1"),
        ])


class SensorNameTests(Fixture):
    def name(self, chip, label, pci_names=None):
        facts = hardware_sysfs.chip_facts(chip, self.hwmon_root, self.dt_root)
        return hardware_sysfs.platform_sensor(label, facts, cpu_sensors.measures_cpu, pci_names)

    def test_the_cpu_thermal_zone_is_the_cpu(self):
        self.pi()
        self.assertEqual(self.name("cpu_thermal-virtual-0", "temp1"), ("CPU", "cpu"))

    def test_a_phy_sensor_is_named_after_its_interface(self):
        self.pi()
        self.assertEqual(
            self.name("r8169_1_800:00-mdio-0", "temp1", {"0001:08:00.0": "RTL8125 2.5GbE Controller"}),
            ("eth1 PHY (RTL8125 2.5GbE Controller)", "pci"),
        )

    def test_a_device_tree_chip_is_not_an_x86_motherboard(self):
        self.pi()
        self.assertEqual(self.name("rp1_adc-isa-c8000", "temp1"), ("RP1 ADC", "other"))

    def test_device_tree_thermal_zones_are_named_by_their_type(self):
        zone = self.sys.thermal_zone(3, "gpu-thermal", in_device_tree=True)
        self.sys.hwmon(5, "gpu_thermal", zone)
        self.assertEqual(self.name("gpu_thermal-virtual-0", "temp1"), ("GPU", "gpu"))

    def test_x86_driver_thermal_zones_keep_their_label(self):
        for number, zone_type in enumerate(("pch_cannonlake", "soc_dts0", "iwlwifi_1")):
            zone = self.sys.thermal_zone(number, zone_type)
            self.sys.hwmon(number, zone_type, zone)
            self.assertIsNone(self.name(f"{zone_type}-virtual-0", "temp1"))

    def test_x86_chips_keep_their_label_rules(self):
        self.x86()
        self.assertIsNone(self.name("coretemp-isa-0000", "Package id 0"))
        self.assertIsNone(self.name("coretemp-isa-0000", "Core 0"))
        self.assertIsNone(self.name("acpitz-acpi-0", "temp1"))
        self.assertIsNone(self.name("acpitz-virtual-0", "temp1"))
        facts = hardware_sysfs.chip_facts("acpitz-acpi-0", self.hwmon_root, self.dt_root)
        self.assertIs(facts["of_node"], False)
        self.assertNotIn("zone_type", facts)

    def test_the_isa_adapter_of_a_device_tree_board_names_no_bus(self):
        self.pi()
        self.assertTrue(hardware_sysfs.chip_facts("rp1_adc-isa-c8000", self.hwmon_root, self.dt_root)
                        .get("isa_on_device_tree"))
        for chip in ("cpu_thermal-virtual-0", "r8169_1_800:00-mdio-0"):
            self.assertNotIn("isa_on_device_tree", hardware_sysfs.chip_facts(chip, self.hwmon_root, self.dt_root))

    def test_x86_isa_chips_keep_their_adapter(self):
        self.x86()
        os.rmdir(self.dt_root)
        self.assertNotIn("isa_on_device_tree",
                         hardware_sysfs.chip_facts("coretemp-isa-0000", self.hwmon_root, self.dt_root))

    def test_chips_sharing_a_name_are_told_apart_by_address(self):
        for number in (0, 1):
            device = self.sys.device(f"platform/coretemp.{number}", subsystem="platform")
            self.sys.hwmon(number, "coretemp", device)
        found = hardware_sysfs.find_hwmon("coretemp-isa-0001", self.hwmon_root)
        self.assertEqual(os.path.basename(found), "hwmon1")


class NetworkAdapterTests(Fixture):
    def test_platform_and_pci_ports_are_both_listed(self):
        self.pi()
        adapters = {a["name"]: a for a in hardware_sysfs.network_adapters(self.net_root)}
        self.assertEqual(set(adapters), {"eth0", "eth1"})
        self.assertEqual(adapters["eth0"]["bus"], "platform")
        self.assertEqual(adapters["eth0"]["driver"], "macb")
        self.assertEqual(adapters["eth0"]["compatible"], "raspberrypi,rp1-gem")
        self.assertEqual(adapters["eth0"]["pci"], "1f00100000.ethernet")
        self.assertEqual(adapters["eth0"]["model"], "RP1 GEM")
        self.assertEqual(adapters["eth0"]["vendor"], "Raspberry Pi")
        self.assertEqual(adapters["eth1"]["model"], "")
        self.assertEqual(adapters["eth1"]["vendor"], "")
        self.assertEqual(adapters["eth1"]["bus"], "pci")
        self.assertEqual(adapters["eth1"]["pci_slot"], "0001:08:00.0")
        self.assertIsNone(adapters["eth1"]["speed_mbps"])

    def test_device_tree_models_read_as_names(self):
        self.assertEqual(hardware_sysfs.device_model_name("rp1-gem"), "RP1 GEM")
        self.assertEqual(hardware_sysfs.device_model_name("rk3588-gmac"), "RK3588 GMAC")
        self.assertEqual(hardware_sysfs.device_model_name("bcm2711-genet-v5"), "BCM2711 GENET V5")
        self.assertEqual(hardware_sysfs.device_model_name("ethernet"), "Ethernet")
        self.assertEqual(hardware_sysfs.device_model_name(""), "")

    def test_an_io_controller_with_the_network_class_is_not_a_nic(self):
        self.pi()
        adapters = hardware_sysfs.network_adapters(self.net_root)
        self.assertFalse(hardware_sysfs.pci_function_is_nic("0002:01:00.0", "rp1", adapters, self.pci_root))
        self.assertTrue(hardware_sysfs.pci_function_is_nic("0001:08:00.0", "r8169", adapters, self.pci_root))

    def test_a_controller_whose_consumers_have_no_interface_stays_a_nic(self):
        self.pi()
        # eth0 is moved into a container: no interface left to point at
        adapters = [a for a in hardware_sysfs.network_adapters(self.net_root) if a["name"] != "eth0"]
        self.assertTrue(hardware_sysfs.pci_function_is_nic("0002:01:00.0", "rp1", adapters, self.pci_root))

    def test_x86_nics_stay_nics_whatever_holds_them(self):
        self.x86()
        pci_root = str(self.sys.root / "bus/pci/devices")
        adapters = hardware_sysfs.network_adapters(self.net_root)
        self.assertTrue(hardware_sysfs.pci_function_is_nic("07:00.0", "igc", adapters, pci_root))
        # Passed through to a VM, unbound, or moved into a container
        self.pci_function("pci0000:00/0000:00:1c.4/0000:0b:00.0", "vfio-pci")
        self.assertTrue(hardware_sysfs.pci_function_is_nic("0b:00.0", "vfio-pci", adapters, pci_root))
        self.assertTrue(hardware_sysfs.pci_function_is_nic("0c:00.0", "", adapters, pci_root))
        moved = self.pci_function("pci0000:00/0000:00:1c.5/0000:0d:00.0", "igb")
        (moved / "net").mkdir()
        self.assertTrue(hardware_sysfs.pci_function_is_nic("0d:00.0", "igb", [], pci_root))
        # virtio-net keeps its interface one level down
        virtio = self.pci_function("pci0000:00/0000:00:12.0", "virtio-pci")
        (virtio / "virtio0" / "net").mkdir(parents=True)
        self.assertTrue(hardware_sysfs.pci_function_is_nic("00:12.0", "virtio-pci", [], pci_root))
        # Driver bound without an interface: firmware that failed to load,
        # or a Wi-Fi card whose interface was deleted
        self.pci_function("pci0000:00/0000:00:1c.6/0000:0e:00.0", "ath10k_pci")
        self.assertTrue(hardware_sysfs.pci_function_is_nic("0e:00.0", "ath10k_pci", adapters, pci_root))
        wifi = self.pci_function("pci0000:00/0000:00:1c.7/0000:0f:00.0", "iwlwifi")
        (wifi / "ieee80211" / "phy0").mkdir(parents=True)
        self.assertTrue(hardware_sysfs.pci_function_is_nic("0f:00.0", "iwlwifi", adapters, pci_root))


class PlatformGpuTests(Fixture):
    def dri_labels(self, config):
        return hardware_sysfs.dri_gpu_labels(config, str(self.sys.root / "class/drm"), system_board_info.vendor_name)

    def test_the_gpu_an_lxc_receives_is_named_by_what_it_is(self):
        self.pi()
        # An OCI install passes the render node only
        self.assertEqual(self.dri_labels("dev0: path=/dev/dri/renderD128,mode=0660,gid=992\n"), ["Broadcom V3D"])
        # Both nodes of the same GPU give one name
        self.assertEqual(self.dri_labels("dev0: /dev/dri/card0\ndev1: /dev/dri/renderD128\n"), ["Broadcom V3D"])
        # A bind of the whole folder gets the GPUs of the host
        self.assertEqual(self.dri_labels("lxc.mount.entry: /dev/dri dev/dri none bind,optional,create=dir\n"),
                         ["Broadcom V3D"])
        # A node this host does not have names nothing
        self.assertEqual(self.dri_labels("dev0: /dev/dri/renderD129\n"), [])

    def test_pci_gpus_given_to_an_lxc_keep_their_vendor(self):
        self.x86()
        (self.sys.devices / "pci0000:00/0000:00:02.0/vendor").write_text("0x8086\n")
        self.assertEqual(self.dri_labels("dev0: /dev/dri/renderD128,gid=104\n"), ["Intel GPU"])
        # The firmware framebuffer is no GPU
        self.assertEqual(self.dri_labels("dev0: /dev/dri/card1\n"), [])

    def test_soc_drm_devices_are_gpus_with_their_nodes(self):
        self.pi()
        gpus = hardware_sysfs.platform_gpus(str(self.sys.root / "class/drm"), system_board_info.vendor_name)
        # card1 is the display pipeline (KMS only, no render node)
        self.assertEqual([g["slot"] for g in gpus], ["platform:1002000000.v3d"])
        v3d = gpus[0]
        self.assertEqual(v3d["name"], "V3D")
        self.assertEqual(v3d["compatible"], "brcm,2712-v3d")
        self.assertEqual(v3d["drm_nodes"], ["/dev/dri/card0", "/dev/dri/renderD128"])
        self.assertEqual(v3d["vendor"], "Broadcom")
        self.assertEqual(v3d["bus"], "platform")
        self.assertEqual(v3d["pci_driver"], "v3d")

    def test_gpu_names_leave_out_the_soc_part_number(self):
        self.assertEqual(hardware_sysfs.gpu_model_name("2712-v3d"), "V3D")
        self.assertEqual(hardware_sysfs.gpu_model_name("bcm2712-vc6"), "VC6")
        self.assertEqual(hardware_sysfs.gpu_model_name("rk3588-mali"), "Mali")
        self.assertEqual(hardware_sysfs.gpu_model_name("mali-valhall-csf"), "Mali Valhall CSF")
        self.assertEqual(hardware_sysfs.gpu_model_name("v3d"), "V3D")
        self.assertEqual(hardware_sysfs.gpu_model_name(""), "")

    def test_x86_pci_gpus_and_framebuffers_are_not_added(self):
        self.x86()
        self.assertEqual(hardware_sysfs.platform_gpus(str(self.sys.root / "class/drm")), [])

    def test_a_display_controller_without_render_node_is_not_a_gpu(self):
        kms = self.sys.device("platform/display-subsystem", subsystem="platform", driver="rockchip-drm",
                              of_compatible=["rockchip,display-subsystem"])
        self.sys.drm("card0", kms)
        mali = self.sys.device("platform/fb000000.gpu", subsystem="platform", driver="panthor",
                               of_compatible=["rockchip,rk3588-mali", "arm,mali-valhall-csf"])
        self.sys.drm("card1", mali)
        self.sys.drm("renderD128", mali)
        gpus = hardware_sysfs.platform_gpus(str(self.sys.root / "class/drm"))
        self.assertEqual([(g["name"], g["drm_nodes"]) for g in gpus],
                         [("Mali", ["/dev/dri/card1", "/dev/dri/renderD128"])])

    def test_virtual_drivers_and_firmware_framebuffers_are_not_gpus(self):
        vgem = self.sys.device("platform/vgem", subsystem="platform", driver="vgem")
        self.sys.drm("card0", vgem)
        self.sys.drm("renderD128", vgem)
        for number, driver in enumerate(("efidrm", "vesadrm"), start=1):
            fb = self.sys.device(f"platform/framebuffer.{number}", subsystem="platform", driver=driver,
                                 of_compatible=["simple-framebuffer"])
            self.sys.drm(f"card{number}", fb)
        self.assertEqual(hardware_sysfs.platform_gpus(str(self.sys.root / "class/drm")), [])

    def test_faux_devices_npus_and_bus_driver_names_are_not_gpus(self):
        # vgem on recent kernels: a faux device bound to faux_driver
        vgem = self.sys.device("faux/vgem", subsystem="faux", driver="faux_driver")
        self.sys.drm("card0", vgem)
        self.sys.drm("renderD128", vgem)
        # The Rockchip NPU registers a render node; its bus driver is upper case
        npu = self.sys.device("platform/fdab0000.npu", subsystem="platform", driver="RKNPU",
                              of_compatible=["rockchip,rk3588-rknpu"])
        self.sys.drm("card1", npu)
        self.sys.drm("renderD129", npu)
        other = self.sys.device("platform/f0000000.npu", subsystem="platform", driver="vendor-accel",
                                of_compatible=["vendor,soc-npu"])
        self.sys.drm("renderD130", other)
        # A firmware framebuffer whose bus driver is not its DRM driver name
        fb = self.sys.device("platform/simple-framebuffer.0", subsystem="platform", driver="simple-framebuffer")
        self.sys.drm("card2", fb)
        self.assertEqual(hardware_sysfs.platform_gpus(str(self.sys.root / "class/drm")), [])


ARM_LSCPU = """\
CPU(s):                                  4
Vendor ID:                               ARM
Model name:                              Cortex-A76
Thread(s) per core:                      1
Core(s) per cluster:                     4
Socket(s):                               -
Cluster(s):                              1
"""


class AuditInventoryTests(unittest.TestCase):
    def ctx(self, outputs):
        def run(argv, timeout=None, allowed_codes=None):
            return 0, outputs.get(" ".join(argv), "")
        return types.SimpleNamespace(run=run, node="pi")

    def hardware(self, outputs, board):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        kvm = Path(folder.name) / "kvm"
        kvm.write_text("")
        read_cpu = system_board_info.read_cpu

        def host_cpu(output):
            return read_cpu(output, cpu_root=str(Path(folder.name) / "cpu"), kvm_device=str(kvm))

        with patch.object(audit_inventory, "_memory_modules", return_value={}), \
                patch.object(audit_inventory, "_physical_disks", return_value=[]), \
                patch.object(audit_inventory, "_network_adapters", return_value=[]), \
                patch.object(audit_inventory, "_controllers", return_value=[]), \
                patch.object(audit_inventory, "_iommu_groups", return_value={}), \
                patch.object(audit_inventory, "_host_memory", return_value=0), \
                patch.object(system_board_info, "read_device_tree_board", return_value=board), \
                patch.object(system_board_info, "read_cpu", side_effect=host_cpu):
            return audit_inventory._hardware(self.ctx(outputs))

    def test_an_arm_board_reads_like_the_hardware_page(self):
        cpuinfo = "processor\t: 0\nBogoMIPS\t: 108.00\n" * 4
        hw = self.hardware({"cat /proc/cpuinfo": cpuinfo, "lscpu": ARM_LSCPU},
                           {"model": "Raspberry Pi Compute Module 5 Rev 1.0", "serial": "5606e862",
                            "soc": "Broadcom BCM2712"})
        self.assertEqual(hw["cpu"], {"model": "Cortex-A76", "sockets": 1, "cores_per_socket": 4,
                                     "threads": 4, "virtualisation": "kvm"})
        self.assertEqual(hw["system"]["product"], "Raspberry Pi Compute Module 5 Rev 1.0")
        self.assertEqual(hw["system"]["serial"], "5606e862")
        self.assertEqual(hw["board"]["product"], "Raspberry Pi Compute Module 5 Rev 1.0")
        self.assertEqual(hw["board"]["soc"], "Broadcom BCM2712")

    def test_one_baseboard_field_is_enough_to_keep_dmi(self):
        outputs = {"cat /proc/cpuinfo": "", "lscpu": ARM_LSCPU,
                   "dmidecode -s baseboard-product-name": "Board X\n"}
        hw = self.hardware(outputs, {"model": "Device-tree board", "soc": "Broadcom BCM2712"})
        self.assertEqual(hw["board"], {"manufacturer": "", "product": "Board X"})
        self.assertEqual(hw["system"]["product"], "")

    def test_x86_reads_cpuinfo_and_dmi_as_before(self):
        cpuinfo = ("processor\t: 0\nmodel name\t: Intel(R) Core(TM) i5-12450H\nphysical id\t: 0\n"
                   "cpu cores\t: 8\nflags\t\t: fpu vmx sse\n")
        outputs = {"cat /proc/cpuinfo": cpuinfo,
                   "dmidecode -s system-manufacturer": "Acme\n",
                   "dmidecode -s baseboard-product-name": "B660\n"}
        hw = self.hardware(outputs, {"model": "should not be read"})
        self.assertEqual(hw["cpu"], {"model": "Intel(R) Core(TM) i5-12450H", "sockets": 1,
                                     "cores_per_socket": 8, "threads": 1, "virtualisation": "vmx"})
        self.assertEqual(hw["system"]["manufacturer"], "Acme")
        self.assertEqual(hw["board"]["product"], "B660")


class AuditDevicesTests(Fixture):
    def ctx(self, outputs):
        def run(argv, timeout=None, allowed_codes=None):
            return 0, outputs.get(" ".join(argv), "")
        return types.SimpleNamespace(run=run, node="pi")

    def test_the_io_controller_reads_as_on_the_hardware_page(self):
        self.pi()
        lspci = ("0001:08:00.0 Ethernet controller: Realtek RTL8125 2.5GbE Controller\n"
                 "0002:01:00.0 Ethernet controller: Raspberry Pi Ltd RP1 PCIe 2.0 South Bridge\n")
        adapters = hardware_sysfs.network_adapters(self.net_root)
        with patch.object(hardware_sysfs, "PCI_ROOT", self.pci_root), \
                patch.object(hardware_sysfs, "network_adapters", return_value=adapters):
            controllers = audit_inventory._controllers(self.ctx({"lspci -D": lspci}))
        self.assertEqual([(c["slot"], c["class"]) for c in controllers],
                         [("0001:08:00.0", "Ethernet controller"), ("0002:01:00.0", "System controller")])

    def test_an_emmc_without_smart_reads_as_on_the_storage_page(self):
        lsblk = 'NAME="mmcblk0" MODEL="" SERIAL="0xbd7d5348" SIZE="62537072640" ROTA="0" TRAN="mmc" TYPE="disk"\n'
        emmc = {"life_used": "0-10%", "life_used_pct": 10, "reserve": "normal", "health": "healthy"}
        with patch.object(audit_inventory, "_disk_observations", return_value={}), \
                patch.object(audit_inventory.disk_identity, "is_physical_disk", return_value=True), \
                patch.object(audit_inventory.disk_identity, "media_type", return_value="SSD"), \
                patch.object(audit_inventory.disk_identity, "media_kind", return_value="eMMC"), \
                patch.object(audit_inventory.disk_identity, "emmc_health", return_value=emmc), \
                patch.object(audit_inventory.disk_identity, "mmc_card", return_value={"model": "CJTD4R"}):
            disk, = audit_inventory._physical_disks(self.ctx({
                "lsblk -dn -P -b -o NAME,MODEL,SERIAL,SIZE,ROTA,TRAN,TYPE": lsblk}))
        self.assertEqual((disk["model"], disk["health"], disk["media_kind"]), ("CJTD4R", "healthy", "eMMC"))
        self.assertEqual(disk["emmc_health"], emmc)

    def test_x86_disks_read_as_before(self):
        lsblk = 'NAME="sda" MODEL="Samsung SSD 870" SERIAL="S1" SIZE="500107862016" ROTA="0" TRAN="sata" TYPE="disk"\n'
        with patch.object(audit_inventory, "_disk_observations", return_value={}), \
                patch.object(audit_inventory.disk_identity, "is_physical_disk", return_value=True), \
                patch.object(audit_inventory.disk_identity, "media_type", return_value="SSD"), \
                patch.object(audit_inventory.disk_identity, "media_kind", return_value=""):
            disk, = audit_inventory._physical_disks(self.ctx({
                "lsblk -dn -P -b -o NAME,MODEL,SERIAL,SIZE,ROTA,TRAN,TYPE": lsblk}))
        self.assertEqual(disk["model"], "Samsung SSD 870")
        self.assertIsNone(disk["health"])
        self.assertNotIn("media_kind", disk)
        self.assertNotIn("emmc_health", disk)


def flask_functions(*names):
    """Functions of flask_server.py, without importing the whole server."""
    source = Path(__file__).resolve().parents[1] / "AppImage/scripts/flask_server.py"
    tree = ast.parse(source.read_text())
    nodes = [node for node in tree.body if getattr(node, "name", None) in names]
    namespace = {"re": re, "hardware_sysfs": hardware_sysfs, "hardware_monitor": None,
                 "cpu_sensors": cpu_sensors}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), namespace)
    return namespace


class HwmonFanTests(Fixture):
    def setUp(self):
        super().setUp()
        self.parse = flask_functions("_parse_sensor_fans", "identify_fan")["_parse_sensor_fans"]
        root = patch.object(hardware_sysfs, "HWMON_ROOT", self.hwmon_root)
        root.start()
        self.addCleanup(root.stop)

    def add_chip(self, number, name):
        self.sys.hwmon(number, name, self.sys.device(f"platform/controller{number}"))
        return Path(self.hwmon_root) / f"hwmon{number}"

    def test_missing_sensors_reads_ite_fans_including_stopped_channels(self):
        chip = self.add_chip(3, "it8613")
        (chip / "fan10_input").write_text("0\n")
        (chip / "fan2_input").write_text("1350\n")
        (chip / "fan2_label").write_text("CPU Fan\n")
        first = self.parse("")
        self.assertEqual([(f["name"], f["speed"], f["unit"], f["adapter"]) for f in first],
                         [("CPU Fan", 1350, "RPM", "it8613"), ("fan10", 0, "RPM", "it8613")])
        self.assertEqual(first, self.parse(None))
        (chip / "fan2_input").write_text("800")
        self.assertEqual(self.parse("")[0]["speed"], 800)

    def test_faults_disabled_channels_and_missing_inputs_are_not_zero(self):
        chip = self.add_chip(8, "it8728")
        for number, value in enumerate(["-1", "N/A", "999", "123", "1500"], 1):
            (chip / f"fan{number}_input").write_text(value)
        (chip / "fan3_fault").write_text("1")
        (chip / "fan4_enable").write_text("0")
        (chip / "fan5_fault").write_text("0")
        (chip / "fan6_input").symlink_to(chip / "gone")
        (chip / "fan7_min").write_text("700")
        self.assertEqual([f["speed"] for f in self.parse("")], [1500])
        with patch.object(hardware_sysfs, "HWMON_ROOT", str(chip / "gone")):
            self.assertEqual(self.parse(""), [])

    def test_separate_chips_and_unusable_labels(self):
        for number, name in [(3, "it8613"), (6, "pwmfan")]:
            chip = self.add_chip(number, name)
            (chip / "fan1_input").write_text("780")
            (chip / "fan1_label").write_text('invalid "label"')
        self.assertEqual([(f["name"], f["adapter"]) for f in self.parse("")],
                         [("fan1 (hwmon3)", "it8613"), ("fan1 (hwmon6)", "pwmfan")])

    def test_sensors_remains_authoritative_including_ignored_channels(self):
        chip = self.add_chip(1, "it8613")
        (chip / "fan1_input").write_text("812")
        output = "it8613-isa-0290\nAdapter: ISA adapter\nCPU: 1200 RPM\n"
        self.assertEqual([(f["name"], f["speed"]) for f in self.parse(output)], [("CPU", 1200)])
        self.assertEqual(self.parse(X86_SENSORS), [])

    def test_fan_limits_are_not_readings_and_do_not_hide_other_channels(self):
        output = ("it8613-isa-0290\nAdapter: ISA adapter\n"
                  "fan1: FAULT  (min = 900 RPM, max = 4200 RPM)\n"
                  "fan2: N/A  (max = 4500 RPM)\n"
                  "fan3: 0 RPM  (min = 600 RPM) ALARM\n"
                  "fan4: 1200 RPM  (min = 700 RPM)\n")
        self.assertEqual([(f["name"], f["speed"]) for f in self.parse(output)],
                         [("fan3", 0), ("fan4", 1200)])
        for invalid in ("-10 RPM", "1.2.3 RPM", "100 RPMs", "min = 2100 RPM"):
            with self.subTest(value=invalid):
                reread = f"it8613-isa-0290\nAdapter: ISA adapter\nbad: {invalid}\nfan2: 965 RPM\n"
                self.assertEqual([f["speed"] for f in self.parse(reread)], [965])

    def test_temperature_limits_are_not_readings(self):
        ns = flask_functions("get_temperature_info")
        ns.update(get_storage_temperatures=lambda: ([], set()),
                  _number_processors=lambda rows: None, _sensor_chip_facts=lambda chip: {},
                  _name_temperature=lambda label, *args: (label, "other"), _SENSOR_NAME_KEYS={},
                  get_cached_sensors_output=lambda: "it8613-isa-0290\nAdapter: ISA adapter\n"
                  "temp1: FAULT  (crit = +90.0°C)\ntemp2: N/A  (high = +65.0°C)\n"
                  "temp3: -2.0°C  (high = +70.0°C, crit = +95.0°C)\n")
        readings = ns["get_temperature_info"]()["temperatures"]
        self.assertEqual([(r["current"], r["high"], r["critical"]) for r in readings], [(-2, 70, 95)])

    def test_gpu_fan_reading_is_independent_of_temperature_order(self):
        ns = flask_functions("get_gpu_info")
        ns.update(get_cached_lspci=lambda: "03:00.0 VGA compatible controller: AMD Radeon",
                  identify_gpu_type=lambda _: "discrete", get_pci_device_info=lambda _: {},
                  _get_sriov_info=lambda _: {})
        for values, expected in (("edge: +33.0°C\nfan1: FAULT  (min = 900 RPM)", None),
                                 ("fan1: 0 RPM  (min = 900 RPM)\nedge: +33.0°C", 0),
                                 ("fan1: 1275 RPM", 1275),
                                 ("edge: +33.0°C\nfan1: 650 RPM  (max = 2850 RPM)", 650)):
            with self.subTest(values=values):
                ns["get_cached_sensors_output"] = lambda: "amdgpu-pci-0300\nAdapter: PCI adapter\n" + values
                gpu, = ns["get_gpu_info"]()
                self.assertEqual(gpu.get("fan_speed"), expected)
                self.assertEqual(gpu.get("fan_unit"), "RPM" if expected is not None else None)
                if "edge:" in values:
                    self.assertEqual(gpu.get("temperature"), 33.0)

        # A stale reading from another slot or an ambiguous vendor cannot
        # identify the GPU, even if a fan is the only value reported.
        ns["get_cached_sensors_output"] = lambda: "amdgpu-pci-0400\nAdapter: PCI adapter\nfan1: 810 RPM\n"
        self.assertNotIn("fan_speed", ns["get_gpu_info"]()[0])
        ns["get_cached_lspci"] = lambda: ("03:00.0 VGA compatible controller: AMD Radeon\n"
                                           "04:00.0 VGA compatible controller: AMD Radeon")
        self.assertEqual([gpu.get("fan_speed") for gpu in ns["get_gpu_info"]()], [None, 810])
        ns["get_cached_sensors_output"] = lambda: "amdgpu\nAdapter: PCI adapter\nfan1: 900 RPM\n"
        self.assertEqual([gpu.get("fan_speed") for gpu in ns["get_gpu_info"]()], [None, None])
        ns["get_cached_sensors_output"] = lambda: ("amdgpu-pci-0400\nAdapter: PCI adapter\n"
                                                   "edge: FAULT  (crit = +90.0°C)\nfan1: N/A  (min = 800 RPM)")
        for gpu in ns["get_gpu_info"]():
            self.assertNotIn("fan_speed", gpu)
            self.assertNotIn("temperature", gpu)


class FlaskSensorRuleTests(unittest.TestCase):
    def test_the_super_io_rule_stays_on_x86_only(self):
        identify = flask_functions("identify_temperature_sensor")["identify_temperature_sensor"]
        self.assertEqual(identify("temp1", "ACPI interface", "acpitz-acpi-0"), "Motherboard/Chipset")
        self.assertEqual(identify("temp1", "ISA adapter", "nct6798-isa-0290"), "Motherboard/Chipset")
        self.assertEqual(identify("temp1", "ISA adapter", "rp1_adc-isa-c8000", device_tree=True), "temp1")

    def test_gpu_chips_are_named_by_vendor_and_pci_address(self):
        ns = flask_functions("identify_temperature_sensor", "classify_temperature_sensor", "identify_fan")
        ns["hardware_monitor"] = type("Monitor", (), {"get_pci_gpu_map": staticmethod(
            lambda: {"00:02.0": {"vendor": "Intel", "name": "UHD Graphics"}})})
        self.assertEqual(ns["identify_temperature_sensor"]("temp1", "PCI adapter", "xe-pci-0010"),
                         "GPU Intel UHD Graphics")
        self.assertEqual(ns["identify_temperature_sensor"]("edge", "PCI adapter", "amdgpu-pci-0300"), "GPU AMD")
        self.assertEqual(ns["classify_temperature_sensor"]("temp1", "PCI adapter", "xe-pci-0010"), "gpu")
        self.assertEqual(ns["classify_temperature_sensor"]("temp1", "ISA adapter", "nct6798-isa-0290"), "other")
        self.assertEqual(ns["identify_fan"]("fan1", "PCI adapter", "nouveau-pci-0100"), "GPU NVIDIA")

    def test_fans_of_a_chip_after_a_phy_keep_their_own_chip(self):
        parse = flask_functions("_parse_sensor_fans", "identify_fan")["_parse_sensor_fans"]
        output = PI_SENSORS + "\npwmfan-isa-0000\nAdapter: ISA adapter\nfan1:        2700 RPM\n"
        self.assertEqual([(f["name"], f["speed"]) for f in parse(output)], [("fan1", 2700)])


class FlaskSensorNameTests(Fixture):
    """The names the Hardware page shows, label rules first."""

    def setUp(self):
        super().setUp()
        self.name_temperature = flask_functions(
            "identify_temperature_sensor", "classify_temperature_sensor", "_name_temperature",
        )["_name_temperature"]

    def name(self, chip, label, adapter, pci_names=None):
        facts = hardware_sysfs.chip_facts(chip, self.hwmon_root, self.dt_root)
        return self.name_temperature(label, adapter, chip, facts, pci_names)

    def test_raspberry_pi_sensors(self):
        self.pi()
        self.assertEqual(self.name("cpu_thermal-virtual-0", "temp1", "Virtual device"), ("CPU", "cpu"))
        self.assertEqual(self.name("rp1_adc-isa-c8000", "temp1", "ISA adapter"), ("RP1 ADC", "other"))
        self.assertEqual(
            self.name("r8169_1_800:00-mdio-0", "temp1", "MDIO adapter", {"0001:08:00.0": "RTL8125"}),
            ("eth1 PHY (RTL8125)", "pci"),
        )

    def test_x86_names_do_not_change(self):
        self.x86()
        self.assertEqual(self.name("acpitz-acpi-0", "temp1", "ACPI interface"), ("Motherboard/Chipset", "other"))
        self.assertEqual(self.name("coretemp-isa-0000", "Package id 0", "ISA adapter"), ("CPU Package", "cpu"))
        # A NIC with its own sensor, and k10temp on CPUs without labels
        nic = self.sys.root / "devices/pci0000:00/0000:00:1c.0/0000:07:00.0"
        self.sys.hwmon(2, "tg3", nic)
        self.assertEqual(self.name("tg3-pci-0700", "temp1", "PCI adapter", {"0000:07:00.0": "BCM5720"}),
                         ("PCI Device", "pci"))
        k10 = self.sys.device("pci0000:00/0000:00:18.3", subsystem="pci", driver="k10temp")
        self.sys.hwmon(3, "k10temp", k10)
        self.assertEqual(self.name("k10temp-pci-00c3", "temp1", "PCI adapter"), ("PCI Device", "pci"))
        zone = self.sys.thermal_zone(1, "pch_cannonlake")
        self.sys.hwmon(4, "pch_cannonlake", zone)
        self.assertEqual(self.name("pch_cannonlake-virtual-0", "temp1", "Virtual device"), ("temp1", "other"))


if __name__ == "__main__":
    unittest.main()
