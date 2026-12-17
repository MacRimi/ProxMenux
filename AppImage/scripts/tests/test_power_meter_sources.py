"""Power meter sources: sensors, hwmon and RAPL first, then IPMI, and a PMIC
estimate only as the last resort, never run on hosts without vcgencmd."""
import ast
from pathlib import Path
import re
import subprocess
import sys
import tempfile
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
        self.assertTrue(meter["estimate"])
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
            self.assertIsNone(hardware_monitor.get_pmic_power_estimate())
            self.assertIsNone(hardware_monitor.get_pmic_power_estimate())
        run.assert_not_called()
        self.assertEqual(which.call_count, 1)

    def test_the_reading_is_cached(self):
        with mock.patch.object(hardware_monitor.shutil, "which", return_value="/usr/bin/vcgencmd"), \
                mock.patch.object(hardware_monitor.subprocess, "run", return_value=completed(PMIC_OUTPUT)) as run:
            first = hardware_monitor.get_pmic_power_estimate()
            second = hardware_monitor.get_pmic_power_estimate()
        self.assertEqual(first, second)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/vcgencmd", "pmic_read_adc"])

    def test_a_board_without_pmic_readings_backs_off(self):
        with mock.patch.object(hardware_monitor.shutil, "which", return_value="/usr/bin/vcgencmd"), \
                mock.patch.object(hardware_monitor.subprocess, "run", return_value=completed("", 255)) as run:
            self.assertIsNone(hardware_monitor.get_pmic_power_estimate())
            self.assertIsNone(hardware_monitor.get_pmic_power_estimate())
        self.assertEqual(run.call_count, 1)

    def test_a_board_that_answered_retries_soon_after_a_failure(self):
        clock = [1000.0]
        results = [completed(PMIC_OUTPUT), completed("", 1), completed(PMIC_OUTPUT)]
        with mock.patch.object(hardware_monitor.shutil, "which", return_value="/usr/bin/vcgencmd"), \
                mock.patch.object(hardware_monitor.time, "time", side_effect=lambda: clock[0]), \
                mock.patch.object(hardware_monitor.subprocess, "run", side_effect=results) as run:
            self.assertIsNotNone(hardware_monitor.get_pmic_power_estimate())
            clock[0] += hardware_monitor._PMIC_CACHE_TTL
            self.assertIsNone(hardware_monitor.get_pmic_power_estimate())
            clock[0] += hardware_monitor._PMIC_CACHE_TTL
            self.assertIsNotNone(hardware_monitor.get_pmic_power_estimate())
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

    def test_reads_microwatts_and_skips_gpus(self):
        self.chip(0, "coretemp", {"temp1_input": "45000"})
        self.chip(1, "amdgpu", {"power1_input": "14000000", "power1_label": "PPT"}, pci_class="0x030000")
        self.chip(2, "power_meter", {"power1_input": "182500000"})
        meter = hardware_monitor.get_hwmon_power_info(str(self.root))
        self.assertEqual(meter, {"name": "power1", "watts": 182.5, "adapter": "power_meter"})

    def test_runtime_pm_directories_are_not_readings(self):
        self.chip(0, "cpu_thermal", {"temp1_input": "52000"})
        self.chip(1, "amdgpu", {"power1_input": "14000000"}, pci_class="0x030000")
        self.assertIsNone(hardware_monitor.get_hwmon_power_info(str(self.root)))


def flask_functions(names, namespace):
    nodes = [node for node in ast.parse((SCRIPTS / "flask_server.py").read_text(encoding="utf-8")).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "flask_server.py", "exec"), namespace)
    return namespace


class Monitor:
    def __init__(self, hwmon=None, rapl=None, pmic=None):
        self.hwmon, self.rapl, self.pmic = hwmon, rapl, pmic
        self.calls = []

    def get_hwmon_power_info(self):
        self.calls.append("hwmon")
        return self.hwmon

    def get_power_info(self):
        self.calls.append("rapl")
        return self.rapl

    def get_pmic_power_estimate(self):
        self.calls.append("pmic")
        return self.pmic

    def get_hba_temperatures(self):
        return []


class PowerMeterOrderTests(unittest.TestCase):
    def temperature_info(self, monitor, sensors_output=""):
        namespace = flask_functions(("get_temperature_info",), {
            "re": re, "hardware_monitor": monitor, "hardware_sysfs": hardware_sysfs,
            "get_storage_temperatures": lambda: ([], set()),
            "get_cached_sensors_output": lambda: sensors_output,
            "_sensor_chip_facts": lambda chip: {},
            "_name_temperature": lambda name, adapter, chip, facts, pci_names=None: (name, "other"),
            "_SENSOR_NAME_KEYS": {},
        })
        return namespace["get_temperature_info"]()

    def resolve(self, monitor, sensor_meter, ipmi_power):
        namespace = flask_functions(("resolve_power_meter",), {"hardware_monitor": monitor})
        return namespace["resolve_power_meter"](sensor_meter, ipmi_power)

    def test_sensors_power_line_wins(self):
        monitor = Monitor(hwmon={"name": "x"}, rapl={"name": "y"})
        info = self.temperature_info(monitor, "acpi_power_meter-acpi-0\nAdapter: ACPI interface\npower1:  182.00 W\n")
        self.assertEqual(info["power_meter"]["watts"], 182.0)
        self.assertEqual(monitor.calls, [])

    def test_hwmon_comes_before_rapl(self):
        hwmon = {"name": "power1", "watts": 5.0, "adapter": "ina219"}
        monitor = Monitor(hwmon=hwmon, rapl={"name": "CPU Power"})
        self.assertEqual(self.temperature_info(monitor)["power_meter"], hwmon)
        self.assertEqual(monitor.calls, ["hwmon"])

    def test_hwmon_is_only_read_without_lm_sensors(self):
        rapl = {"name": "CPU Power", "watts": 12.4, "adapter": "Intel RAPL (CPU only)"}
        monitor = Monitor(hwmon={"name": "pout1", "watts": 300.0, "adapter": "pmbus"}, rapl=rapl)
        info = self.temperature_info(monitor, "coretemp-isa-0000\nAdapter: ISA adapter\nCore 0:  +45.0°C\n")
        self.assertEqual(info["power_meter"], rapl)
        self.assertEqual(monitor.calls, ["rapl"])
        self.assertEqual([t["name"] for t in info["temperatures"]], ["Core 0"])

    def test_rapl_still_used_when_hwmon_has_nothing(self):
        rapl = {"name": "CPU Power", "watts": 12.4, "adapter": "Intel RAPL (CPU only)"}
        monitor = Monitor(rapl=rapl)
        self.assertEqual(self.temperature_info(monitor)["power_meter"], rapl)

    def test_pmic_estimate_only_after_ipmi(self):
        rapl = {"name": "CPU Power", "watts": 12.4}
        monitor = Monitor(pmic={"name": "SoC power (estimate)"})
        self.assertEqual(self.resolve(monitor, rapl, None), rapl)
        ipmi = {"power_supplies": [], "power_meter": {"name": "Pwr Consumption", "watts": 90}}
        self.assertEqual(self.resolve(monitor, None, ipmi)["watts"], 90)
        self.assertEqual(monitor.calls, [])
        self.assertEqual(self.resolve(monitor, None, {"power_supplies": [], "power_meter": None}),
                         {"name": "SoC power (estimate)"})
        self.assertEqual(monitor.calls, ["pmic"])

    def test_live_and_static_payloads_share_the_resolver(self):
        tree = ast.parse((SCRIPTS / "flask_server.py").read_text(encoding="utf-8"))
        functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for name in ("get_hardware_live_info", "_get_hardware_info_uncached"):
            targets = [ast.unparse(node.targets[0]) for node in ast.walk(functions[name])
                       if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                       and ast.unparse(node.value.func) == "resolve_power_meter"]
            self.assertEqual(len(targets), 1, name)
            self.assertIn("['power_meter']", targets[0], name)
        static = functions["_get_hardware_info_uncached"]
        lines = {ast.unparse(node.value): node.lineno for node in ast.walk(static)
                 if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "hardware_data['power_meter']"}
        self.assertLess(lines["temp_info['power_meter']"],
                        lines["resolve_power_meter(hardware_data['power_meter'], ipmi_power)"])


if __name__ == "__main__":
    unittest.main()
