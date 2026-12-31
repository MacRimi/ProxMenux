"""What each Proxmox storage holds: listed by Proxmox, grouped by guest and by
content, read-only and only for administrators."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_usage as usage
import permissions

CONFIG = """dir: local
\tpath /var/lib/vz
\tcontent iso,vztmpl,backup

lvmthin: local-lvm
\tthinpool data
\tvgname pve
\tcontent rootdir,images

zfspool: tank
\tpool tank/data
\tcontent images,rootdir

pbs: PBS-Cloud
\tdatastore main
\tserver 192.0.2.10
"""

THIN_LIST = """Volid                      Format  Type             Size VMID
local-lvm:base-231-disk-1  raw     images    53687091200 231
local-lvm:vm-101-disk-0    raw     rootdir    8589934592 101
local-lvm:vm-101-disk-1    raw     rootdir    4294967296 101
local-lvm:vm-240-disk-0    raw     images     8589934592 240
"""

LVS = json.dumps({"report": [{"lv": [
    {"lv_name": "data", "vg_name": "pve", "lv_size": "300000000000", "data_percent": "30.00", "pool_lv": ""},
    {"lv_name": "base-231-disk-1", "vg_name": "pve", "lv_size": "53687091200", "data_percent": "10.00", "pool_lv": "data"},
    {"lv_name": "vm-101-disk-0", "vg_name": "pve", "lv_size": "8589934592", "data_percent": "50.00", "pool_lv": "data"},
    {"lv_name": "vm-101-disk-1", "vg_name": "pve", "lv_size": "4294967296", "data_percent": "25.00", "pool_lv": "data"},
    {"lv_name": "vm-240-disk-0", "vg_name": "pve", "lv_size": "8589934592", "data_percent": "", "pool_lv": "data"},
    {"lv_name": "snap_vm-101-disk-0_before", "vg_name": "pve", "lv_size": "8589934592", "data_percent": "5.00", "pool_lv": "data"},
    {"lv_name": "vm-900-disk-0", "vg_name": "other", "lv_size": "100", "data_percent": "100", "pool_lv": "data"},
]}]})

DIR_LIST = """Volid                                                    Format  Type     Size VMID
local:backup/vzdump-lxc-101-2026_10_03-15_07_31.tar.zst  tar.zst backup   305253918 101
local:backup/vzdump-qemu-777-2026_10_03-15_07_46.vma.zst vma.zst backup   115610287 777
local:iso/proxmox-ve_9.0-1.iso                           iso     iso     1641615360
local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst     tzst    vztmpl   125000000
"""


class StorageContents(unittest.TestCase):
    def setUp(self):
        self.pve = tempfile.TemporaryDirectory()
        self.addCleanup(self.pve.cleanup)
        root = Path(self.pve.name)
        (root / "nodes/pve1/lxc").mkdir(parents=True)
        (root / "nodes/pve2/qemu-server").mkdir(parents=True)
        (root / "nodes/pve1/lxc/101.conf").write_text("hostname: adguard\nmemory: 512\n[snap]\nhostname: old\n")
        (root / "nodes/pve2/qemu-server/231.conf").write_text("name: debian-template\ntemplate: 1\n")
        self.names = usage._guest_names(str(root / "nodes"))

    def contents(self, storage, outputs):
        calls = []

        def run(vmid, argv, deadline, limit=0):
            calls.append(argv)
            for prefix, text in outputs:
                if argv[:len(prefix)] == prefix:
                    return text
            raise usage.Unavailable

        with patch("builtins.open", unittest.mock.mock_open(read_data=CONFIG)), \
                patch.object(usage, "_run", side_effect=run), \
                patch.object(usage, "_guest_names", return_value=self.names):
            return usage.contents(storage), calls

    def test_only_admin_can_list_a_storage(self):
        rule = "/api/storage/contents/<storage>"
        self.assertEqual(permissions.classify(rule, "POST"), "admin")
        for profile in ("operator", "observer", "operator_no_terminal"):
            self.assertFalse(permissions.allows(permissions.permissions_of(profile), "admin"))

    def test_guest_names_come_from_every_node_without_snapshots(self):
        self.assertEqual(self.names, {101: ("adguard", "lxc"), 231: ("debian-template", "qemu")})

    def test_a_thin_pool_shows_what_each_guest_really_takes_up(self):
        result, calls = self.contents("local-lvm", [(["pvesm", "list"], THIN_LIST), (["lvs"], LVS)])
        guests = {g["vmid"]: g for g in result["guests"]}
        self.assertTrue(result["thin"])
        self.assertEqual(guests[101]["disks"], 2)
        self.assertEqual(guests[101]["allocated"], 8589934592 + 4294967296)
        self.assertEqual(guests[101]["used"], 4294967296 + 1073741824)
        self.assertEqual(guests[101]["snapshots"], int(8589934592 * 0.05))
        self.assertEqual((guests[101]["name"], guests[101]["type"]), ("adguard", "lxc"))
        self.assertEqual(guests[231]["used"], int(53687091200 * 0.10))
        # A disk Proxmox has not activated has no reading: its size is shown.
        self.assertIsNone(guests[240]["used"])
        self.assertEqual(guests[240]["allocated"], 8589934592)
        self.assertEqual(calls[0], ["pvesm", "list", "local-lvm"])

    def test_a_directory_groups_backups_by_guest_and_the_rest_by_content(self):
        result, _ = self.contents("local", [(["pvesm", "list"], DIR_LIST)])
        guests = {g["vmid"]: g for g in result["guests"]}
        self.assertEqual((guests[101]["backups"], guests[101]["backup_bytes"], guests[101]["disks"]), (1, 305253918, 0))
        self.assertEqual(guests[777]["name"], "")
        self.assertEqual(result["content"]["iso"], {"count": 1, "bytes": 1641615360})
        self.assertEqual(result["content"]["vztmpl"], {"count": 1, "bytes": 125000000})
        self.assertFalse(result["thin"])

    def test_zfs_volumes_bring_their_snapshots(self):
        zfs = ("tank/data\t1000\t0\n"
               "tank/data/subvol-101-disk-0\t5000\t700\n")
        listing = "Volid Format Type Size VMID\ntank:subvol-101-disk-0 subvol rootdir 8000 101\n"
        result, _ = self.contents("tank", [(["pvesm", "list"], listing), (["zfs", "list"], zfs)])
        self.assertEqual((result["guests"][0]["used"], result["guests"][0]["snapshots"]), (5000, 700))

    def test_unknown_or_unsafe_names_are_refused_before_running_anything(self):
        for name in ("nope", "../etc", "a b", "", "-rf"):
            result, calls = self.contents(name, [])
            self.assertEqual(result, {"error": "target"}, name)
            self.assertEqual(calls, [])

    def test_a_datastore_gives_the_space_its_server_reports_as_available(self):
        listing = "Volid Format Type Size VMID\nPBS-Cloud:backup/ct/101/2026-10-03T15:07:31Z pbs-ct backup 305253918 101\n"
        head = "Name Type Status Total (KiB) Used (KiB) Available (KiB) %\n"
        status = (["pvesm", "status", "--storage", "PBS-Cloud"], head + "PBS-Cloud pbs active 65739288 2631400 59736116 4.00%\n")
        result, _ = self.contents("PBS-Cloud", [(["pvesm", "list"], listing), status])
        self.assertEqual(result["available"], 59736116 * 1024)
        # Without that reading the backups are still listed.
        for outputs in ([], [(status[0], head + "PBS-Cloud pbs inactive 0 0 0 0.00%\n")]):
            result, _ = self.contents("PBS-Cloud", [(["pvesm", "list"], listing), *outputs])
            self.assertEqual(result["guests"][0]["backups"], 1)
            self.assertNotIn("available", result)

    def test_a_listing_that_fails_says_so(self):
        result, _ = self.contents("PBS-Cloud", [])
        self.assertEqual(result, {"error": "unavailable"})


if __name__ == "__main__":
    unittest.main()
