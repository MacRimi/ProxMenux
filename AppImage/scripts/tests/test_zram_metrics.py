"""Tests for reading zram metrics from injectable proc and sys paths."""

import importlib
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

class ZramMetricsTests(unittest.TestCase):
    def test_reader_module_is_available(self):
        module_spec = importlib.util.find_spec("zram_metrics")
        self.assertIsNotNone(module_spec)
        module = importlib.import_module("zram_metrics")
        self.assertTrue(callable(getattr(module, "read_zram_metrics", None)))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.block_root = self.root / "sys" / "block"
        self.block_root.mkdir(parents=True)
        self.swaps_path = self.root / "proc" / "swaps"
        self.swaps_path.parent.mkdir(parents=True)
        self.swaps_path.write_text(
            "Filename\tType\tSize\tUsed\tPriority\n", encoding="utf-8"
        )

    def add_device(self, name="zram0", mm_stat="2097152 1048576 1179648 0"):
        device = self.block_root / name
        device.mkdir()
        (device / "disksize").write_text("1073741824\n", encoding="utf-8")
        (device / "mm_stat").write_text(mm_stat + "\n", encoding="utf-8")
        (device / "comp_algorithm").write_text(
            "lzo lzo-rle [zstd] lz4\n", encoding="utf-8"
        )
        return device

    def read_metrics(self):
        from zram_metrics import read_zram_metrics

        return read_zram_metrics(self.block_root, self.swaps_path)

    def test_no_zram_devices_reports_unavailable(self):
        (self.block_root / "sda").mkdir()

        self.assertEqual(self.read_metrics(), {"available": False, "devices": []})

    def test_reads_capacity_swap_usage_and_compression_counters(self):
        self.add_device()
        self.swaps_path.write_text(
            "Filename\tType\tSize\tUsed\tPriority\n"
            "/dev/zram0\tpartition\t1048576\t1024\t100\n",
            encoding="utf-8",
        )

        self.assertEqual(
            self.read_metrics(),
            {
                "available": True,
                "devices": [
                    {
                        "name": "zram0",
                        "active": True,
                        "capacity_bytes": 1073741824,
                        "swap_used_bytes": 1048576,
                        "original_bytes": 2097152,
                        "compressed_bytes": 1048576,
                        "memory_used_bytes": 1179648,
                        "algorithm": "zstd",
                        "compression_ratio": 2.0,
                        "saved_bytes": 917504,
                        "backing_device": None,
                        "backing_file": None,
                        "written_back_bytes": None,
                    }
                ],
            },
        )

    def test_zero_compressed_bytes_has_null_ratio(self):
        self.add_device(mm_stat="2097152 0 0 0")

        result = self.read_metrics()

        self.assertTrue(result["available"])
        self.assertEqual(len(result["devices"]), 1)
        self.assertFalse(result["devices"][0]["active"])
        self.assertEqual(result["devices"][0]["swap_used_bytes"], 0)
        self.assertIsNone(result["devices"][0]["compression_ratio"])

    def test_nearly_empty_device_has_no_ratio_or_savings(self):
        # One page of zeros compresses to 64 bytes, but the allocator holds 20 KiB.
        self.add_device(mm_stat="4096 64 20480 0 20480 0 0 0 0")

        device = self.read_metrics()["devices"][0]

        self.assertEqual(device["original_bytes"], 4096)
        self.assertIsNone(device["compression_ratio"])
        self.assertIsNone(device["saved_bytes"])

    def test_savings_never_go_negative(self):
        self.add_device(mm_stat="2097152 2000000 2200000 0")

        self.assertEqual(self.read_metrics()["devices"][0]["saved_bytes"], 0)

    def test_writeback_through_a_loop_device_names_its_file(self):
        device = self.add_device()
        (device / "backing_dev").write_text("/dev/loop0\n", encoding="utf-8")
        (device / "bd_stat").write_text("       3        0        0\n", encoding="utf-8")
        loop = self.block_root / "loop0" / "loop"
        loop.mkdir(parents=True)
        (loop / "backing_file").write_text("/var/swap\n", encoding="utf-8")

        # bd_stat counts 4 KiB units even on kernels built with larger pages.
        with mock.patch("os.sysconf", return_value=16384):
            result = self.read_metrics()["devices"][0]

        self.assertEqual(result["backing_device"], "/dev/loop0")
        self.assertEqual(result["backing_file"], "/var/swap")
        self.assertEqual(result["written_back_bytes"], 3 * 4096)

    def test_writeback_to_a_partition_and_disabled_writeback(self):
        device = self.add_device()
        (device / "backing_dev").write_text("/dev/sdb2\n", encoding="utf-8")

        result = self.read_metrics()["devices"][0]
        self.assertEqual(result["backing_device"], "/dev/sdb2")
        self.assertIsNone(result["backing_file"])
        self.assertIsNone(result["written_back_bytes"])

        (device / "backing_dev").write_text("none\n", encoding="utf-8")
        self.assertIsNone(self.read_metrics()["devices"][0]["backing_device"])

    def test_malformed_or_short_mm_stat_omits_device(self):
        for mm_stat in ("not-a-number 1048576 1179648", "2097152 1048576"):
            with self.subTest(mm_stat=mm_stat):
                device = self.block_root / "zram0"
                if device.exists():
                    (device / "mm_stat").write_text(mm_stat + "\n", encoding="utf-8")
                else:
                    self.add_device(mm_stat=mm_stat)

                result = self.read_metrics()

                self.assertFalse(result["available"])
                self.assertEqual(result["devices"], [])


if __name__ == "__main__":
    unittest.main()
