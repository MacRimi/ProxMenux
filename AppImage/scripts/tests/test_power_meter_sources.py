"""Power sources: only measured values, each with what it covers. The whole
machine wins over its parts, a UPS is listed but never taken as the machine,
and the PMIC is never run on hosts without vcgencmd."""
import ast
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import hardware_monitor  # noqa: E402
import hardware_sysfs  # noqa: E402

PMIC_OUTPUT = """ 3V7_WL_SW_A current(0)=0.00000000A
   3V3_SYS_A current(1)=0.11320790A
   1V8_SYS_A current(2)=0.20884900A
  DDR_VDD2_A current(3)=0.01659081A
  DDR_VDDQ_A current(4)=0.00000000A
   1V1_SYS_A current(5)=0.29375490A
    0V8_SW_A current(6)=0.33571990A
  VDD_CORE_A current(7)=0.67867990A
   3V3_DAC_A current(17)=0.00024420A
   3V3_ADC_A current(18)=0.00073260A
   0V8_AON_A current(16)=0.00329670A
      HDMI_A current(22)=0.01611720A
 3V7_WL_SW_V volt(8)=0.00000000V
   3V3_SYS_V volt(9)=3.30724900V
   1V8_SYS_V volt(10)=1.81049900V
  DDR_VDD2_V volt(11)=1.10146400V
  DDR_VDDQ_V volt(12)=0.60805800V
   1V1_SYS_V volt(13)=1.10476100V
    0V8_SW_V volt(14)=0.79926660V
  VDD_CORE_V volt(15)=0.74998700V
   3V3_DAC_V volt(20)=3.31135200V
   3V3_ADC_V volt(21)=3.30768900V
   0V8_AON_V volt(19)=0.79970620V
      HDMI_V volt(23)=5.10272000V
     EXT5V_V volt(24)=5.12148000V
      BATT_V volt(25)=3.01452700V
"""


def completed(stdout, returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class PmicParseTests(unittest.TestCase):
    def test_sums_the_rails_with_current_and_voltage(self):
        meter = hardware_monitor.parse_pmic_adc(PMIC_OUTPUT)
        expected = (0.1132079 * 3.307249 + 0.208849 * 1.810499 + 0.01659081 * 1.101464
                    + 0.2937549 * 1.104761 + 0.3357199 * 0.7992666 + 0.6786799 * 0.749987
                    + 0.0002442 * 3.311352 + 0.0007326 * 3.307689 + 0.0032967 * 0.7997062
                    + 0.0161172 * 5.10272)
        self.assertAlmostEqual(meter["watts"], round(expected, 2))
        self.assertNotIn("estimate", meter)
        self.assertEqual(meter["name"], "SoC power")
        self.assertEqual(meter["source"], "pmic")
        self.assertEqual(meter["input_voltage"], 5.12)

    def test_firmware_without_the_command_gives_nothing(self):
        self.assertIsNone(hardware_monitor.parse_pmic_adc("error=2 error_msg=\"Command not registered\"\n"))
        self.assertIsNone(hardware_monitor.parse_pmic_adc("     EXT5V_V volt(24)=5.12148000V\n"))


class PmicCommandTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(hardware_monitor._pmic_cache,
                                {"result": None, "time": 0.0, "unsupported_until": 0.0, "ever_ok": False})
        patch.start()
        self.addCleanup(patch.stop)

    def test_hosts_without_vcgencmd_never_run_it(self):
        with mock.patch.object(hardware_monitor.shutil, "which", return_value=None) as which, \
                mock.patch.object(hardware_monitor.subprocess, "run") as run:
            self.assertIsNone(hardware_monitor.get_pmic_power())
            self.assertIsNone(hardware_monitor.get_pmic_power())
        run.assert_not_called()
        self.assertEqual(which.call_count, 1)

    def test_the_reading_is_cached(self):
        with mock.patch.object(hardware_monitor.shutil, "which", return_value="/usr/bin/vcgencmd"), \
                mock.patch.object(hardware_monitor.subprocess, "run", return_value=completed(PMIC_OUTPUT)) as run:
            first = hardware_monitor.get_pmic_power()
            second = hardware_monitor.get_pmic_power()
        self.assertEqual(first, second)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/vcgencmd", "pmic_read_adc"])

    def test_a_board_without_pmic_readings_backs_off(self):
        with mock.patch.object(hardware_monitor.shutil, "which", return_value="/usr/bin/vcgencmd"), \
                mock.patch.object(hardware_monitor.subprocess, "run", return_value=completed("", 255)) as run:
            self.assertIsNone(hardware_monitor.get_pmic_power())
            self.assertIsNone(hardware_monitor.get_pmic_power())
        self.assertEqual(run.call_count, 1)

    def test_a_board_that_answered_retries_soon_after_a_failure(self):
        clock = [1000.0]
        results = [completed(PMIC_OUTPUT), completed("", 1), completed(PMIC_OUTPUT)]
        with mock.patch.object(hardware_monitor.shutil, "which", return_value="/usr/bin/vcgencmd"), \
                mock.patch.object(hardware_monitor.time, "time", side_effect=lambda: clock[0]), \
                mock.patch.object(hardware_monitor.subprocess, "run", side_effect=results) as run:
            self.assertIsNotNone(hardware_monitor.get_pmic_power())
            clock[0] += hardware_monitor._PMIC_CACHE_TTL
            self.assertIsNone(hardware_monitor.get_pmic_power())
            clock[0] += hardware_monitor._PMIC_CACHE_TTL
            self.assertIsNotNone(hardware_monitor.get_pmic_power())
        self.assertEqual(run.call_count, 3)


class HwmonPowerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def chip(self, index, name, files, pci_class=None):
        chip = self.root / f"hwmon{index}"
        (chip / "power").mkdir(parents=True)
        (chip / "name").write_text(name + "\n")
        for file_name, value in files.items():
            (chip / file_name).write_text(value + "\n")
        if pci_class:
            device = self.root / f"device{index}"
            device.mkdir()
            (device / "class").write_text(pci_class + "\n")
            (chip / "device").symlink_to(device)
        return chip

    def test_reads_every_input_in_watts_and_skips_gpus(self):
        self.chip(0, "coretemp", {"temp1_input": "45000"})
        self.chip(1, "amdgpu", {"power1_input": "14000000", "power1_label": "PPT"}, pci_class="0x030000")
        self.chip(2, "power_meter", {"power1_input": "182500000"})
        self.chip(3, "ina219", {"power1_input": "4200000", "power1_label": "board"})
        self.assertEqual(hardware_monitor.get_hwmon_power_readings(str(self.root)), [
            {"chip": "power_meter", "label": "power1", "watts": 182.5},
            {"chip": "ina219", "label": "board", "watts": 4.2},
        ])

    def test_the_acpi_meter_is_read_from_its_average(self):
        self.chip(0, "power_meter", {"power1_average": "174000000", "power1_average_interval": "1000"})
        self.chip(1, "power_meter", {"power1_average": str(0xFFFFFFFF * 1000)})
        self.assertEqual(hardware_monitor.get_hwmon_power_readings(str(self.root)), [
            {"chip": "power_meter", "label": "power1", "watts": 174.0},
        ])
        self.assertEqual(hardware_monitor.power_reading_scope("power_meter"), "system")

    def test_runtime_pm_directories_are_not_readings(self):
        self.chip(0, "cpu_thermal", {"temp1_input": "52000"})
        self.chip(1, "amdgpu", {"power1_input": "14000000"}, pci_class="0x030000")
        self.assertEqual(hardware_monitor.get_hwmon_power_readings(str(self.root)), [])


class RaplTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patch = mock.patch.dict(hardware_monitor._rapl_state,
                                {"samples": None, "time": None, "watts": None, "vendor": "AMD"})
        patch.start()
        self.addCleanup(patch.stop)

    def zone(self, name, domain, energy, wrap="262143328850"):
        zone = self.root / name
        zone.mkdir(exist_ok=True)
        (zone / "name").write_text(domain + "\n")
        (zone / "energy_uj").write_text(f"{energy}\n")
        (zone / "max_energy_range_uj").write_text(wrap + "\n")

    def test_the_first_call_takes_a_second_sample_instead_of_reporting_zero(self):
        self.zone("intel-rapl:0", "package-0", 1000000)
        clock = [100.0]

        def sleep(seconds):
            clock[0] += seconds
            self.zone("intel-rapl:0", "package-0", 1000000 + int(12.0 * seconds * 1000000))

        with mock.patch.object(hardware_monitor.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(hardware_monitor.time, "sleep", side_effect=sleep) as slept:
            meter = hardware_monitor.get_power_info(str(self.root))
        slept.assert_called_once()
        self.assertEqual(meter["watts"], 12.0)
        self.assertEqual(meter["adapter"], "AMD RAPL")

    def test_later_calls_use_the_previous_sample_and_sum_every_package(self):
        self.zone("intel-rapl:0", "package-0", 5000000)
        self.zone("intel-rapl:1", "package-1", 9000000)
        self.zone("intel-rapl:0:0", "core", 1)
        self.zone("intel-rapl:2", "psys", 1)
        hardware_monitor._rapl_state.update(time=10.0, watts=1.0, samples={
            str(self.root / "intel-rapl:0"): (0, 262143328850),
            str(self.root / "intel-rapl:1"): (4000000, 262143328850),
        })
        with mock.patch.object(hardware_monitor.time, "monotonic", return_value=15.0), \
                mock.patch.object(hardware_monitor.time, "sleep") as slept:
            meter = hardware_monitor.get_power_info(str(self.root))
        slept.assert_not_called()
        self.assertEqual(meter["watts"], 2.0)
        self.assertEqual(meter["packages"], 2)

    def test_a_wrapped_counter_uses_its_range(self):
        self.zone("intel-rapl:0", "package-0", 1000000, wrap="10000000")
        hardware_monitor._rapl_state.update(time=0.0, watts=None, samples={
            str(self.root / "intel-rapl:0"): (9000000, 10000000),
        })
        with mock.patch.object(hardware_monitor.time, "monotonic", return_value=1.0):
            self.assertEqual(hardware_monitor.get_power_info(str(self.root))["watts"], 2.0)

    def test_close_calls_repeat_the_last_value(self):
        self.zone("intel-rapl:0", "package-0", 1000000)
        zone = str(self.root / "intel-rapl:0")
        hardware_monitor._rapl_state.update(time=10.0, watts=7.5, samples={zone: (900000, None)})
        with mock.patch.object(hardware_monitor.time, "monotonic", return_value=10.01):
            self.assertEqual(hardware_monitor.get_power_info(str(self.root))["watts"], 7.5)
        self.assertEqual(hardware_monitor._rapl_state["samples"][zone], (900000, None))

    def test_an_old_sample_is_replaced_by_a_fresh_pair(self):
        zone = str(self.root / "intel-rapl:0")
        self.zone("intel-rapl:0", "package-0", 1000000, wrap="65532610987")
        hardware_monitor._rapl_state.update(time=0.0, watts=3.0, samples={zone: (900000, 65532610987)})
        clock = [hardware_monitor._RAPL_MAX_AGE + 100.0]

        def sleep(seconds):
            clock[0] += seconds
            self.zone("intel-rapl:0", "package-0", 1000000 + int(250.0 * seconds * 1000000), wrap="65532610987")

        with mock.patch.object(hardware_monitor.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(hardware_monitor.time, "sleep", side_effect=sleep) as slept:
            self.assertEqual(hardware_monitor.get_power_info(str(self.root))["watts"], 250.0)
        slept.assert_called_once()

    def test_no_package_domain_means_no_reading(self):
        self.zone("intel-rapl:0", "psys", 1)
        self.assertIsNone(hardware_monitor.get_power_info(str(self.root)))


IPMI = {"name": "Power Meter", "watts": 182.0, "unit": "Watts"}
RAPL = {"name": "CPU Power", "watts": 31.4, "adapter": "Intel RAPL", "packages": 1}
PMIC = {"name": "SoC power", "watts": 3.4, "adapter": "PMIC rails", "source": "pmic", "input_voltage": 5.12}
UPS = {"name": "salon", "host": "localhost", "model": "Back-UPS BX1600MI", "ups.realpower": "96",
       "ups.load": "12", "ups.realpower.nominal": "900", "load_percent_raw": 12.0}


class PowerSourceTests(unittest.TestCase):
    def test_ipmi_whole_machine_comes_before_rapl(self):
        sources = hardware_monitor.build_power_sources(ipmi_meter=IPMI, rapl=RAPL)
        self.assertEqual([(s["scope"], s["watts"]) for s in sources], [("system", 182.0), ("cpu", 31.4)])
        meter = hardware_monitor.primary_power_meter(sources)
        self.assertEqual((meter["watts"], meter["scope"], meter["source"]), (182.0, "system", "ipmi"))

    def test_the_acpi_meter_of_a_bmc_is_not_a_second_machine(self):
        acpi = [{"chip": "power_meter-acpi-0", "label": "power1", "watts": 191.0}]
        sources = hardware_monitor.build_power_sources(readings=acpi, ipmi_meter=IPMI, rapl=RAPL)
        self.assertEqual([(s["scope"], s["kind"], s["watts"]) for s in sources],
                         [("system", "ipmi", 182.0), ("cpu", "rapl", 31.4)])
        # Without a BMC reading the ACPI meter is the machine.
        sources = hardware_monitor.build_power_sources(readings=acpi, rapl=RAPL)
        self.assertEqual(hardware_monitor.primary_power_meter(sources)["watts"], 191.0)

    def test_the_ups_is_listed_but_never_the_machine(self):
        sources = hardware_monitor.build_power_sources(ups_list=[UPS], rapl=RAPL)
        ups = [s for s in sources if s["scope"] == "ups"]
        self.assertEqual(len(ups), 1)
        self.assertEqual((ups[0]["watts"], ups[0]["name"], ups[0]["model"]), (96.0, "salon", "Back-UPS BX1600MI"))
        self.assertEqual(hardware_monitor.primary_power_meter(sources)["scope"], "cpu")
        self.assertIsNone(hardware_monitor.primary_power_meter(
            hardware_monitor.build_power_sources(ups_list=[UPS])))

    def test_a_ups_without_real_power_gives_no_watts_from_its_load(self):
        ups = {key: value for key, value in UPS.items() if key != "ups.realpower"}
        ups["ups.power"] = "150"
        self.assertEqual(hardware_monitor.build_power_sources(ups_list=[ups]), [])

    def test_the_pmic_is_a_measurement_with_its_input_voltage(self):
        sources = hardware_monitor.build_power_sources(pmic=PMIC)
        self.assertEqual(sources, [{"id": "pmic", "kind": "pmic", "scope": "soc", "watts": 3.4,
                                    "label": "PMIC", "input_voltage": 5.12}])
        meter = hardware_monitor.primary_power_meter(sources)
        self.assertNotIn("estimate", meter)
        self.assertEqual(meter["input_voltage"], 5.12)

    def test_sensor_readings_are_scoped_by_chip(self):
        readings = [
            {"chip": "nouveau-pci-0100", "label": "power1", "watts": 21.0},
            {"chip": "ina219-i2c-1-40", "label": "power1", "watts": 4.2},
            {"chip": "power_meter-acpi-0", "label": "power1", "watts": 140.0},
            {"chip": "zenpower-pci-00c3", "label": "SVI2_P_Core", "watts": 9.0},
        ]
        names = {"nouveau-pci-0100": "GP107GL [Quadro P1000]"}
        sources = hardware_monitor.build_power_sources(readings=readings, rapl=RAPL, gpu_name=names.get)
        self.assertEqual([(s["scope"], s["label"]) for s in sources], [
            ("system", "power_meter-acpi-0 power1"),
            ("cpu", "zenpower-pci-00c3 SVI2_P_Core"),
            ("cpu", "Intel RAPL"),
            ("gpu", "GP107GL [Quadro P1000]"),
            ("sensor", "ina219-i2c-1-40 power1"),
        ])
        self.assertEqual(hardware_monitor.primary_power_meter(sources)["watts"], 140.0)

    def test_a_gpu_without_a_name_keeps_its_chip(self):
        sources = hardware_monitor.build_power_sources(
            readings=[{"chip": "nouveau-pci-0100", "label": "power1", "watts": 21.0}], gpu_name=lambda chip: None)
        self.assertEqual((sources[0]["scope"], sources[0]["label"]), ("gpu", "nouveau-pci-0100 power1"))

    def test_without_measurements_there_is_nothing(self):
        self.assertEqual(hardware_monitor.build_power_sources(), [])
        self.assertIsNone(hardware_monitor.primary_power_meter([]))


def flask_functions(names, namespace):
    nodes = [node for node in ast.parse((SCRIPTS / "flask_server.py").read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "flask_server.py", "exec"), namespace)
    return namespace


class Monitor:
    def __init__(self, hwmon=None, rapl=None, pmic=None):
        self.hwmon, self.rapl, self.pmic = hwmon or [], rapl, pmic
        self.calls = []

    def get_hwmon_power_readings(self):
        self.calls.append("hwmon")
        return self.hwmon

    def get_power_info(self):
        self.calls.append("rapl")
        return self.rapl

    def get_pmic_power(self):
        self.calls.append("pmic")
        return self.pmic

    def get_hba_temperatures(self):
        return []

    build_power_sources = staticmethod(hardware_monitor.build_power_sources)


class ProcessorNumbers(unittest.TestCase):
    """Each processor has its own sensor chip and repeats the same reading
    names: with several, every CPU reading says which processor it is."""

    def number(self, temperatures):
        namespace = flask_functions(("_number_processors",), {
            "vital_signs": SimpleNamespace(PER_PROCESSOR_DRIVERS=("coretemp", "k10temp", "zenpower"))})
        namespace["_number_processors"](temperatures)
        return temperatures

    def test_two_processors_are_numbered_by_their_chip(self):
        readings = self.number([
            {"name": "CPU Package", "type": "cpu", "_chip": "coretemp-isa-0000"},
            {"name": "CPU Core 0", "type": "cpu", "_chip": "coretemp-isa-0000"},
            {"name": "CPU Package", "type": "cpu", "_chip": "coretemp-isa-0001"},
            {"name": "CPU Core 0", "type": "cpu", "_chip": "coretemp-isa-0001"},
            {"name": "NVMe SSD", "type": "nvme", "_chip": "nvme-pci-0100"},
        ])
        self.assertEqual([r.get("processor") for r in readings], [1, 1, 2, 2, None])
        self.assertFalse(any("_chip" in r for r in readings))

    def test_one_processor_gets_no_number(self):
        readings = self.number([{"name": "CPU Package", "type": "cpu", "_chip": "coretemp-isa-0000"},
                                {"name": "CPU", "type": "cpu", "_chip": "acpitz-acpi-0"}])
        self.assertEqual([r.get("processor") for r in readings], [None, None])


class CollectionTests(unittest.TestCase):
    def temperature_info(self, monitor, sensors_output=""):
        namespace = flask_functions(("get_temperature_info", "_number_processors"), {
            "re": re, "hardware_monitor": monitor, "hardware_sysfs": hardware_sysfs,
            "vital_signs": SimpleNamespace(PER_PROCESSOR_DRIVERS=("coretemp", "k10temp", "zenpower")),
            "get_storage_temperatures": lambda: ([], set()),
            "get_cached_sensors_output": lambda: sensors_output,
            "_sensor_chip_facts": lambda chip: {},
            "_name_temperature": lambda name, adapter, chip, facts, pci_names=None: (name, "other"),
            "_SENSOR_NAME_KEYS": {},
        })
        return namespace["get_temperature_info"]()

    def sources(self, monitor, readings, ipmi_power, ups_list, lspci=""):
        namespace = flask_functions(("get_power_sources", "_power_gpu_name"), {
            "hardware_monitor": monitor, "hardware_sysfs": hardware_sysfs,
            "get_cached_lspci_vmm": lambda: lspci,
        })
        return namespace["get_power_sources"](readings, ipmi_power, ups_list)

    def test_every_sensors_power_line_is_kept_with_its_chip(self):
        output = ("power_meter-acpi-0\nAdapter: ACPI interface\npower1:  182.00 W  (interval = 1.00 s)\n\n"
                  "ina219-i2c-1-40\nAdapter: i2c\npower1:  850.00 mW\n\n"
                  "amdgpu-pci-0400\nAdapter: PCI adapter\nPPT:  10.00 W\n")
        monitor = Monitor(hwmon=[{"chip": "x", "label": "y", "watts": 1.0}])
        info = self.temperature_info(monitor, output)
        self.assertEqual([(r["chip"], r["watts"]) for r in info["power_readings"]],
                         [("power_meter-acpi-0", 182.0), ("ina219-i2c-1-40", 0.85)])
        self.assertEqual(monitor.calls, [])
        self.assertNotIn("power_meter", info)

    def test_a_power_line_without_a_reading_gives_no_watts_from_its_limit(self):
        output = ("i915-pci-0300\nAdapter: PCI adapter\npower1:        N/A  (max =  55.00 W)\n\n"
                  "amdgpu-pci-0400\nAdapter: PCI adapter\nPPT:          N/A  (cap = 190.00 W)\n")
        self.assertEqual(self.temperature_info(Monitor(), output)["power_readings"], [])

    def test_hwmon_is_only_read_without_lm_sensors(self):
        readings = [{"chip": "ina219", "label": "power1", "watts": 5.0}]
        self.assertEqual(self.temperature_info(Monitor(hwmon=readings))["power_readings"], readings)
        monitor = Monitor(hwmon=readings)
        info = self.temperature_info(monitor, "coretemp-isa-0000\nAdapter: ISA adapter\nCore 0:  +45.0°C\n")
        self.assertEqual(info["power_readings"], [])
        self.assertEqual(monitor.calls, [])

    def test_rapl_and_ipmi_are_both_listed_and_ipmi_is_the_machine(self):
        monitor = Monitor(rapl=RAPL)
        ipmi = {"power_supplies": [], "power_meter": IPMI}
        sources = self.sources(monitor, [], ipmi, [UPS])
        self.assertEqual([s["scope"] for s in sources], ["system", "ups", "cpu"])
        self.assertEqual(sorted(monitor.calls), ["pmic", "rapl"])

    def test_gpu_readings_are_named_from_lspci(self):
        lspci = "Slot:\t01:00.0\nClass:\tVGA compatible controller\nVendor:\tNVIDIA Corporation\nDevice:\tGP107GL [Quadro P1000]\n\n"
        sources = self.sources(Monitor(), [{"chip": "nouveau-pci-0100", "label": "power1", "watts": 21.0}],
                               None, None, lspci)
        self.assertEqual((sources[0]["scope"], sources[0]["label"]), ("gpu", "GP107GL [Quadro P1000]"))

    def ipmi_power(self, output):
        namespace = flask_functions(("get_ipmi_power",), {"re": re, "get_cached_ipmi_sensors": lambda: output})
        tree = ast.parse((SCRIPTS / "flask_server.py").read_text(encoding="utf-8"))
        pattern = [node for node in tree.body if isinstance(node, ast.Assign)
                   and ast.unparse(node.targets[0]) == "_IPMI_SYSTEM_POWER_RE"]
        exec(compile(ast.Module(body=pattern, type_ignores=[]), "flask_server.py", "exec"), namespace)
        return namespace["get_ipmi_power"]()

    def test_bmc_whole_machine_sensors_are_the_power_meter(self):
        dell = ("Pwr Consumption  | 112.000    | Watts      | ok    | na | na\n"
                "PS1 Status       | 0x1        | discrete   | 0x0100| na | na\n")
        self.assertEqual(self.ipmi_power(dell)["power_meter"]["watts"], 112.0)
        hp = "Power Meter      | 182        | Watts      | ok\n"
        self.assertEqual(self.ipmi_power(hp)["power_meter"]["name"], "Power Meter")
        discrete = "System Power     | 0x0        | discrete   | 0x0080\n"
        self.assertIsNone(self.ipmi_power(discrete)["power_meter"])
        psu = "Power Supply 1   | 95         | Watts      | ok\n"
        result = self.ipmi_power(psu)
        self.assertIsNone(result["power_meter"])
        self.assertEqual(result["power_supplies"][0]["watts"], 95.0)

    def test_live_and_static_payloads_carry_the_same_sources(self):
        tree = ast.parse((SCRIPTS / "flask_server.py").read_text(encoding="utf-8"))
        functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for name, key in (("get_hardware_live_info", "result"), ("_get_hardware_info_uncached", "hardware_data")):
            assigned = {ast.unparse(node.targets[0]): ast.unparse(node.value) for node in ast.walk(functions[name])
                        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)}
            self.assertTrue(assigned[f"{key}['power_sources']"].startswith("get_power_sources("), name)
            self.assertEqual(assigned[f"{key}['power_meter']"],
                             f"hardware_monitor.primary_power_meter({key}['power_sources'])", name)
        api = ast.unparse(functions["api_hardware"]) if "api_hardware" in functions else ""
        self.assertIn("'power_sources'", api)


if __name__ == "__main__":
    unittest.main()
