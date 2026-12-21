"""Every view of a disk takes its rotation and type from disk_identity."""
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import disk_identity
import audit_inventory


class DiskMediaTypeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, flag in (("sda", "1"), ("sdb", "0"), ("nvme0n1", "0")):
            (self.root / name / "queue").mkdir(parents=True)
            (self.root / name / "queue/rotational").write_text(flag + "\n")
        sys_block = patch.object(disk_identity, "_SYS_BLOCK", str(self.root))
        sys_block.start()
        self.addCleanup(sys_block.stop)

    def test_the_kernel_flag_answers_when_smartctl_did_not(self):
        self.assertEqual(disk_identity.rotation_rate("sda"), -1)
        self.assertEqual(disk_identity.rotation_rate("sdb"), 0)
        self.assertEqual(disk_identity.rotation_rate("sdz"), 0)

    def test_what_smartctl_reported_wins(self):
        self.assertEqual(disk_identity.rotation_rate("sda", 0), 0)
        self.assertEqual(disk_identity.rotation_rate("sdb", 5400), 5400)
        self.assertEqual(disk_identity.rotation_rate("sda", None), -1)

    def test_media_type(self):
        self.assertEqual(disk_identity.media_type("sda", -1), "HDD")
        self.assertEqual(disk_identity.media_type("sda", 7200), "HDD")
        self.assertEqual(disk_identity.media_type("sdb", 0), "SSD")
        self.assertEqual(disk_identity.media_type("nvme0n1", 0), "NVMe")

    def test_the_inventory_agrees_with_the_monitor(self):
        rows = ('NAME="sda" MODEL="WDC WD7500BPVT" SERIAL="WX1" SIZE="750156374016" ROTA="1" TRAN="usb" TYPE="disk"\n'
                'NAME="sdb" MODEL="Samsung SSD" SERIAL="S1" SIZE="500107862016" ROTA="0" TRAN="sata" TYPE="disk"\n')
        ctx = types.SimpleNamespace(run=lambda *a, **k: (0, rows),
                                    monitor_snapshot={"smart": {"/dev/sda": [0, {"rotation_rate": 0}]}})
        with patch.object(audit_inventory, "_disk_observations", return_value={}):
            disks = {d["name"]: d["rotational"] for d in audit_inventory._physical_disks(ctx)}
        # The USB bridge marks sda rotational; smartctl, through the Monitor, says solid state.
        self.assertEqual(disks, {"sda": False, "sdb": False})

    def _card(self, disk, **fields):
        device = self.root / disk / "device"
        device.mkdir(parents=True)
        for field, value in fields.items():
            (device / field).write_text(value + "\n")

    def test_an_sd_card_reports_its_name_serial_and_kind(self):
        self._card("mmcblk0", name="SC32G", serial="0x1a2b3c4d", type="SD")
        self.assertEqual(disk_identity.mmc_card("mmcblk0"),
                         {"model": "SC32G", "serial": "0x1a2b3c4d", "interface": "SD"})

    def test_an_emmc_is_told_apart_from_an_sd_card(self):
        self._card("mmcblk1", name="BJTD4R", serial="0x00000abc", type="MMC")
        self.assertEqual(disk_identity.mmc_card("mmcblk1")["interface"], "MMC")

    def test_missing_or_empty_fields_are_left_out(self):
        self._card("mmcblk2", name="", type="SD")
        self.assertEqual(disk_identity.mmc_card("mmcblk2"), {"interface": "SD"})
        self.assertEqual(disk_identity.mmc_card("mmcblk9"), {})

    def test_other_disks_are_not_cards(self):
        self._card("sdc", name="SC32G", serial="0x1", type="SD")
        self.assertEqual(disk_identity.mmc_card("sdc"), {})
        self.assertEqual(disk_identity.mmc_card("nvme0n1"), {})


class PhysicalDiskTests(unittest.TestCase):
    """Built on the sysfs layout of a board with an eMMC, its two boot
    areas, two empty USB bays and zram, next to the usual x86 disks."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.block = self.root / "sys/block"
        self.block.mkdir(parents=True)
        devices = self.root / "sys/devices"
        self._disk(devices / "mmc0/block/mmcblk0", sectors=122142720, kind="MMC",
                   life_time="0x01 0x01", pre_eol_info="0x01")
        self._disk(devices / "mmc0/block/mmcblk0/mmcblk0boot0", sectors=8192)
        self._disk(devices / "usb3/host0/block/sda", sectors=0, removable=1, kind="0")
        self._disk(devices / "ata1/host1/block/sdb", sectors=976773168, kind="0")
        self._disk(devices / "ata2/host2/block/sdc", sectors=0, kind="0")
        self._disk(devices / "pci0/nvme/nvme0/nvme0n1", sectors=2000409264)
        self._disk(devices / "virtual/block/zram0", sectors=4194304)
        self._disk(devices / "mmc1/block/mmcblk1", sectors=62333952, kind="SD")
        self._disk(devices / "mmc2/block/mmcblk2", sectors=31116288, kind="SDcombo")
        self._disk(devices / "virtual/block/md0", sectors=976773168)
        patcher = patch.object(disk_identity, "_SYS_BLOCK", str(self.block))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _disk(self, path, sectors, removable=0, kind=None, **device_fields):
        path.mkdir(parents=True)
        (path / "size").write_text(f"{sectors}\n")
        (path / "removable").write_text(f"{removable}\n")
        if kind is not None or device_fields:
            (path / "device").mkdir()
            if kind is not None:
                (path / "device/type").write_text(kind + "\n")
            for field, value in device_fields.items():
                (path / "device" / field).write_text(value + "\n")
        (self.block / path.name).symlink_to(path)

    def test_only_real_disks_are_physical(self):
        physical = {name: disk_identity.is_physical_disk(name) for name in
                    ("mmcblk0", "mmcblk0boot0", "sda", "sdb", "sdc", "nvme0n1", "zram0", "mmcblk1")}
        self.assertEqual(physical, {
            "mmcblk0": True, "mmcblk0boot0": False, "sda": False, "sdb": True,
            # A fixed disk that reports no capacity is failing, not absent.
            "sdc": True, "nvme0n1": True, "zram0": False, "mmcblk1": True,
        })

    def test_virtual_devices_are_never_physical(self):
        for name in ("loop0", "zd16", "zram0", "nbd0", "ram0", "sr0", "dm-0", ""):
            self.assertFalse(disk_identity.is_physical_disk(name, 1 << 30), name)

    def test_the_size_lsblk_gave_is_used(self):
        self.assertTrue(disk_identity.is_physical_disk("sda", 32 << 30))
        self.assertFalse(disk_identity.is_physical_disk("sda", 0))

    def test_media_kind_comes_from_the_mmc_core(self):
        self.assertEqual(disk_identity.media_kind("mmcblk0"), "eMMC")
        self.assertEqual(disk_identity.media_kind("mmcblk1"), "SD")
        # SCSI disks have a numeric device/type.
        self.assertEqual(disk_identity.media_kind("sdb"), "")
        self.assertEqual(disk_identity.media_type("mmcblk0", 0), "eMMC")
        self.assertEqual(disk_identity.media_type("mmcblk1", 0), "SD")
        self.assertEqual(disk_identity.media_type("sdb", 0), "SSD")
        # A combo card (memory plus SDIO functions) is still an SD card.
        self.assertEqual(disk_identity.media_kind("mmcblk2"), "SD")

    def test_emmc_wear_from_its_jedec_registers(self):
        self.assertEqual(disk_identity.emmc_health("mmcblk0"),
                         {"life_used": "0-10%", "life_used_pct": 10, "reserve": "normal", "health": "healthy"})
        device = self.block / "mmcblk0/device"
        for life, eol, expected in (("0x02 0x09", "0x01", ("80-90%", "normal", "warning")),
                                    ("0x01 0x03", "0x02", ("20-30%", "warning", "warning")),
                                    ("0x01 0x01", "0x03", ("0-10%", "urgent", "critical")),
                                    ("0x0B 0x01", "0x01", (">100%", "normal", "critical"))):
            with self.subTest(life=life, eol=eol):
                (device / "life_time").write_text(life + "\n")
                (device / "pre_eol_info").write_text(eol + "\n")
                health = disk_identity.emmc_health("mmcblk0")
                self.assertEqual((health["life_used"], health["reserve"], health["health"]), expected)
        # SD cards and older eMMC expose neither register.
        self.assertEqual(disk_identity.emmc_health("mmcblk1"), {})
        (device / "life_time").write_text("0x00 0x00\n")
        (device / "pre_eol_info").write_text("0x00\n")
        self.assertEqual(disk_identity.emmc_health("mmcblk0"), {})

    def test_listed_disks_leave_out_boot_areas_empty_bays_and_zram(self):
        rows = "\n".join(f'NAME="{n}" TYPE="disk" MODEL="" SERIAL="" WWN="" SIZE="{s}" TRAN="{t}" ROTA="0"'
                         for n, s, t in (("sda", 0, "usb"), ("mmcblk0", 62537072640, "mmc"),
                                         ("mmcblk0boot0", 4194304, "mmc"), ("zram0", 2147483648, ""),
                                         ("sdb", 500107862016, "sata")))
        with patch.object(disk_identity.subprocess, "run",
                          return_value=types.SimpleNamespace(returncode=0, stdout=rows)):
            disks = disk_identity.list_physical_disks()
        self.assertEqual([(d["name"], d["media_kind"]) for d in disks], [("mmcblk0", "eMMC"), ("sdb", "")])

    def test_the_audit_inventory_lists_the_same_disks(self):
        rows = ('NAME="mmcblk0" MODEL="" SERIAL="" SIZE="62537072640" ROTA="0" TRAN="mmc" TYPE="disk"\n'
                'NAME="mmcblk0boot0" MODEL="" SERIAL="" SIZE="4194304" ROTA="0" TRAN="mmc" TYPE="disk"\n'
                'NAME="sda" MODEL="456" SERIAL="" SIZE="0" ROTA="0" TRAN="usb" TYPE="disk"\n'
                'NAME="zd16" MODEL="" SERIAL="" SIZE="34359738368" ROTA="0" TRAN="" TYPE="disk"\n')
        ctx = types.SimpleNamespace(run=lambda *a, **k: (0, rows))
        self.assertEqual([r["NAME"] for r in audit_inventory._lsblk_pairs(ctx)], ["mmcblk0"])

    def test_the_audit_reads_smart_only_from_real_disks(self):
        import audit_checks
        self.assertEqual(disk_identity.physical_disk_names(),
                         ["md0", "mmcblk0", "mmcblk1", "mmcblk2", "nvme0n1", "sdb", "sdc"])
        self.assertEqual(audit_checks.AuditContext._block_devices(None),
                         ["mmcblk0", "mmcblk1", "mmcblk2", "nvme0n1", "sdb", "sdc"])

    def test_the_temperature_poller_reads_only_disks_smartctl_can_address(self):
        import disk_temperature_history as dth
        rows = ("sda disk 0\nsdb disk 500107862016\nmmcblk0 disk 62537072640\n"
                "mmcblk0boot0 disk 4194304\nzram0 disk 2147483648\nloop0 loop 2147483648\n")
        with patch.object(dth.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout=rows)):
            self.assertEqual(dth._enumerate_target_disks(), ["sdb"])

    def test_the_storage_summary_counts_real_disks_in_bytes(self):
        import ast
        source = Path(disk_identity.__file__).with_name("flask_server.py")
        node = next(n for n in ast.parse(source.read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == "api_storage_summary")
        node.decorator_list = []
        rows = "sda 0 disk\nmmcblk0 62537072640 disk\nmmcblk0boot0 4194304 disk\nzram0 2147483648 disk\n"

        def run(command, **kwargs):
            if command[0] == "lsblk":
                return types.SimpleNamespace(returncode=0, stdout=rows)
            return types.SimpleNamespace(returncode=1, stdout="")

        namespace = {"subprocess": types.SimpleNamespace(run=run), "disk_identity": disk_identity,
                     "psutil": types.SimpleNamespace(disk_partitions=lambda: []),
                     "jsonify": lambda value: value}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"), namespace)
        summary = namespace["api_storage_summary"]()
        self.assertEqual((summary["disk_count"], summary["total_bytes"]), (1, 62537072640))


class SmartctlStandbyTests(unittest.TestCase):
    def test_the_echoed_command_line_is_not_a_standby_answer(self):
        import json
        import smartctl_resolver
        argv = ["smartctl", "-n", "standby", "-A", "-j", "-d", "scsi", "/dev/mmcblk0"]
        failure = json.dumps({"smartctl": {"argv": argv, "exit_status": 2}})
        self.assertFalse(smartctl_resolver.smartctl_result_is_standby(2, failure, ""))
        parked = json.dumps({"smartctl": {"argv": argv, "exit_status": 2, "messages": [
            {"string": "Device is in STANDBY mode, exit(2)", "severity": "information"}]}})
        self.assertTrue(smartctl_resolver.smartctl_result_is_standby(2, parked, ""))
        self.assertTrue(smartctl_resolver.smartctl_result_is_standby(2, "Device is in STANDBY mode, exit(2)\n", ""))
        self.assertTrue(smartctl_resolver.smartctl_result_is_standby(2, "", "Device is in SLEEP mode"))
        self.assertFalse(smartctl_resolver.smartctl_result_is_standby(0, parked, ""))

    def test_the_reported_power_mode_is_a_standby_answer(self):
        import json
        import smartctl_resolver
        for name, expected in (("STANDBY", True), ("SLEEP", True), ("ACTIVE", False), ("IDLE", False)):
            with self.subTest(power_mode=name):
                output = json.dumps({"smartctl": {"argv": ["smartctl", "-n", "standby"], "exit_status": 2},
                                     "power_mode": {"name": name}})
                self.assertEqual(smartctl_resolver.smartctl_result_is_standby(2, output, ""), expected)

    def test_mmc_cards_get_no_smartctl_probe(self):
        import smartctl_resolver
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for name, kind in (("mmcblk0", "MMC"), ("mmcblk1", "SD"), ("mmcblk2", "SDcombo"), ("sda", "0")):
            (root / name / "device").mkdir(parents=True)
            (root / name / "device/type").write_text(kind + "\n")
        with patch.object(disk_identity, "_SYS_BLOCK", str(root)):
            self.assertEqual(smartctl_resolver.smartctl_probe_types("mmcblk0"), ())
            self.assertEqual(smartctl_resolver.smartctl_probe_types("/dev/mmcblk1"), ())
            self.assertEqual(smartctl_resolver.smartctl_probe_types("mmcblk2"), ())
            self.assertEqual(smartctl_resolver.smartctl_probe_types("sda")[0], "auto")
            self.assertEqual(smartctl_resolver.smartctl_probe_types("nvme0n1"), ("auto", "nvme"))


if __name__ == "__main__":
    unittest.main()
