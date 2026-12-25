"""Both storage endpoints, with synthetic zpool output and no access to the host."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


SOURCE = Path(__file__).resolve().parents[1] / "flask_server.py"
GIB = 1024 ** 3


def row(name, size, allocated, free):
    return f"{name}\t{size}\t{allocated}\t{free}"


class ZfsPoolTotalsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        names = {"_zfs_pool_usage", "api_storage_summary", "get_storage_info"}
        functions = [node for node in ast.parse(SOURCE.read_text()).body
                     if isinstance(node, ast.FunctionDef) and node.name in names]
        for function in functions:
            function.decorator_list = []
        cls.code = compile(ast.Module(body=functions, type_ignores=[]), str(SOURCE), "exec")

    def storage(self, rows, error=False):
        """One ZFS dataset, one unrelated local partition and no PVE storages."""
        partitions = [SimpleNamespace(fstype="zfs", mountpoint="/tank/data"),
                      SimpleNamespace(fstype="ext4", mountpoint="/", device="/dev/sda1")]
        results = []
        for endpoint in ("api_storage_summary", "get_storage_info"):
            def run(args, **kwargs):
                if args[0] == "lsblk":
                    return SimpleNamespace(returncode=0, stdout="")
                extra = "\tONLINE\t-\t25\t1.00" if endpoint == "get_storage_info" else ""
                return SimpleNamespace(returncode=int(error), stdout="\n".join(r + extra for r in rows))

            usage = Mock(return_value=SimpleNamespace(used=3 * GIB, free=7 * GIB))
            process = Mock(side_effect=run)
            env = dict(jsonify=lambda data: data, subprocess=SimpleNamespace(run=process),
                       psutil=SimpleNamespace(disk_partitions=lambda: partitions, disk_usage=usage),
                       get_system_disks=lambda: {}, get_storage_controllers=lambda slots: {},
                       get_zpool_status_details=lambda: None, health_persistence=Mock())
            exec(self.code, env)
            data = env[endpoint]()
            self.assertNotIn("error", data)
            self.assertEqual([call.args[0][:2] for call in process.call_args_list],
                             [["lsblk", "-b"], ["zpool", "list"]])
            usage.assert_called_once_with("/")
            results.append(data)
        self.assertEqual(results[0].get("zfs_pool_totals"), results[1].get("zfs_pool_totals"))
        return results

    def test_sums_raw_values_before_display_rounding_in_both_views(self):
        rows = [row("tank", 2 * GIB + 17, GIB, GIB + 17),
                row("archive", 3 * GIB + 22, 0, 3 * GIB + 22)]
        for data in self.storage(rows):
            self.assertEqual(data.get("zfs_pool_totals"), {
                "size_bytes": 5 * GIB + 39, "allocated_bytes": GIB, "free_bytes": 4 * GIB + 39,
            })
            self.assertEqual((data["used"], data["available"]), (4, 11))
            self.assertEqual(data["total_bytes"], 0)

    def test_incomplete_or_duplicate_pool_never_shows_a_partial_total(self):
        tank = row("tank", GIB, 0, GIB)
        for bad in (row("lost", "-", "-", "-"), row("lost", GIB, "-", 0),
                    row("lost", 0, 0, 0), row("lost", GIB, -1, GIB), row("lost", GIB, GIB, 1),
                    row("tank/data", GIB, 0, GIB), "truncated", tank):
            with self.subTest(bad=bad):
                _, full = self.storage([tank, bad, row("other", GIB, GIB, 0)])
                self.assertIsNone(full.get("zfs_pool_totals"))
                self.assertIn("other", [p["name"] for p in full["zfs_pools"]])

    def test_no_pools_failed_command_and_next_refresh(self):
        rows = [row("archive", GIB, GIB, 0)]
        self.assertIsNone(self.storage([])[0].get("zfs_pool_totals"))
        self.assertIsNone(self.storage(rows, error=True)[0].get("zfs_pool_totals"))
        self.assertEqual(self.storage(rows)[0]["zfs_pool_totals"]["free_bytes"], 0)
