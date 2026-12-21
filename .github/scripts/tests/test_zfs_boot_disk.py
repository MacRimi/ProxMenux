"""Boot disks on ZFS: the root pool is read from the commands of the host, a
plan only uses empty disks, and each operation runs the steps of the Proxmox
VE procedure in order, on the stable names of the disks."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "storage"))
import zfs_boot_disk as zbd  # noqa: E402

GIB = 1024 ** 3
ID = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-"

MIRROR = f"""  pool: rpool
 state: ONLINE
config:

\tNAME                                                            STATE     READ WRITE CKSUM
\trpool                                                           ONLINE       0     0     0
\t  mirror-0                                                      ONLINE       0     0     0
\t    {ID}scsi0-part3  ONLINE       0     0     0
\t    {ID}scsi1-part3  ONLINE       0     0     0

errors: No known data errors
"""

DEGRADED = f"""  pool: rpool
 state: DEGRADED
status: One or more devices could not be used because the label is missing or
\tinvalid.  Sufficient replicas exist for the pool to continue
\tfunctioning in a degraded state.
action: Replace the device using 'zpool replace'.
  scan: scrub repaired 0B in 00:00:02 with 0 errors on Fri Dec  4 20:15:30 2026
config:

\tNAME                                                            STATE     READ WRITE CKSUM
\trpool                                                           DEGRADED     0     0     0
\t  mirror-0                                                      DEGRADED     0     0     0
\t    {ID}scsi0-part3  ONLINE       0     0     0
\t    12395882788995983759                                        UNAVAIL      0     0     0  was {ID}scsi1-part3

errors: No known data errors
"""

RESILVERING = f"""  pool: rpool
 state: DEGRADED
  scan: resilver in progress since Fri Dec  4 20:17:19 2026
\t2.27G / 2.24G scanned, 228M / 2.24G issued at 228M/s
\t217M resilvered, 9.95% done, 00:00:09 to go
config:

\tNAME                                                              STATE     READ WRITE CKSUM
\trpool                                                             DEGRADED     0     0     0
\t  mirror-0                                                        DEGRADED     0     0     0
\t    {ID}scsi0-part3    ONLINE       0     0     0
\t    replacing-1                                                   DEGRADED     0     0     0
\t      12395882788995983759                                        UNAVAIL      0     0     0  was {ID}scsi1-part3
\t      {ID}scsi2-part3  ONLINE       0     0     0  (resilvering)

errors: No known data errors
"""

SINGLE = f"""  pool: rpool
 state: ONLINE
config:

\tNAME                                                          STATE     READ WRITE CKSUM
\trpool                                                         ONLINE       0     0     0
\t  {ID}scsi0-part3  ONLINE       0     0     0

errors: No known data errors
"""

BOOT_UEFI = """System currently booted with uefi
FAA4-5656 is configured with: uefi (versions: 7.0.2-6-pve)
WARN: /dev/disk/by-uuid/FAA4-A733 does not exist - clean '/etc/kernel/proxmox-boot-uuids'! - skipping
"""
BOOT_GRUB = """System currently booted with legacy bios
FAA4-5656 is configured with: grub (versions: 7.0.2-6-pve)
FAA4-A733 is configured with: grub (versions: 7.0.2-6-pve)
"""


def disk(path, serial, size, parts=(), pttype=None, log_sec=512, phy_sec=512):
    return {"name": path[5:], "path": path, "type": "disk", "size": size, "serial": serial, "model": "QEMU HARDDISK",
            "phy-sec": phy_sec, "log-sec": log_sec, "fstype": None, "pttype": pttype, "mountpoints": [None],
            "ro": False, "rm": False, "tran": None,
            "children": [{"name": p[5:], "path": p, "type": "part", "size": s, "fstype": f, "uuid": u,
                          "parttype": t, "mountpoints": [None]} for p, s, f, u, t in parts]}


def boot_disk(path, uuid):
    return disk(path, path[-3:].upper(), 16 * GIB, parts=[
        (f"{path}1", 1 * 1024 ** 2, None, None, "21686148-6449-6e6f-744e-656564454649"),
        (f"{path}2", 512 * 1024 ** 2, "vfat", uuid, zbd.ESP_TYPE),
        (f"{path}3", 15 * GIB, "zfs_member", None, zbd.ZFS_TYPE)])


class FakeHost:
    def __init__(self, status=DEGRADED, boot=BOOT_UEFI, devices=None, uuids="FAA4-5656\nFAA4-A733\n", guests="",
                 ashift=12, listing=None):
        self.status, self.boot, self.uuids, self.guests, self.ashift = status, boot, uuids, guests, ashift
        self.listing = listing or "rpool\t16106127360\t1\t1\t-\t-\t1\t14\t1.00\tONLINE\t-\n"
        self.devices = devices if devices is not None else [
            boot_disk("/dev/sda", "FAA4-5656"),
            disk("/dev/sdb", "SPARE16", 16 * GIB),
            disk("/dev/sdc", "BIG24A", 24 * GIB),
            disk("/dev/sdd", "SMALL8", 8 * GIB),
            disk("/dev/sde", "USED", 16 * GIB, pttype="gpt"),
            disk("/dev/sdf", "GUEST", 16 * GIB),
        ]
        self.links = {"scsi-0QEMU_QEMU_HARDDISK_drive-scsi0": "/dev/sda",
                      "scsi-0QEMU_QEMU_HARDDISK_drive-scsi0-part3": "/dev/sda3",
                      "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2": "/dev/sdb",
                      "scsi-0QEMU_QEMU_HARDDISK_drive-scsi3": "/dev/sdc",
                      "scsi-0QEMU_QEMU_HARDDISK_drive-scsi5": "/dev/sdd",
                      "scsi-0QEMU_QEMU_HARDDISK_drive-scsi6": "/dev/sde",
                      "scsi-0QEMU_QEMU_HARDDISK_drive-scsi7": "/dev/sdf",
                      "wwn-0x5000c500deadbeef": "/dev/sdb"}
        self.commands, self.written = [], {}
        self.after_attach = MIRROR

    def run(self, command, timeout=60, check=True, merge=False):
        self.commands.append(command)
        name = command[0]
        if name == "findmnt":
            return "rpool/ROOT/pve-1 zfs\n"
        if command[:2] == ["zpool", "status"]:
            return self.status
        if command[:2] == ["zpool", "list"]:
            return self.listing
        if command[:2] in (["zpool", "replace"], ["zpool", "attach"]):
            self.status = self.after_attach
            return ""
        if name == "proxmox-boot-tool" and command[1] == "status":
            return self.boot
        if name == "lsblk":
            return json.dumps({"blockdevices": self.devices})
        if name == "zdb":
            return f"            ashift: {self.ashift}\n"
        if command[:2] == ["sgdisk", "-p"]:
            return ("Number  Start (sector)    End (sector)  Size       Code  Name\n"
                    "   1              34            2047   1007.0 KiB  EF02\n"
                    "   2            2048         1050623   512.0 MiB   EF00\n"
                    "   3         1050624        33554398   15.5 GiB    BF01\n")
        return ""

    def realpath(self, path):
        if path.startswith(str(zbd.BY_ID)):
            return self.links.get(path.rsplit("/", 1)[1], path)
        return path

    def exists(self, path):
        return True

    def by_id_links(self):
        return dict(self.links)

    def read(self, path):
        if path == zbd.BOOT_UUIDS:
            return self.uuids
        return ""

    def write(self, path, text):
        self.written[path] = text
        if path == zbd.BOOT_UUIDS:
            self.uuids = text

    def guest_configs(self):
        return self.guests or "scsi1: /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi7,size=16G\n"

    def sleep(self, seconds):
        pass


class Journal:
    def __init__(self):
        self.saved = []

    def save(self, operation):
        self.saved.append(copy.deepcopy(operation))

    def load(self, operation_id):
        found = [op for op in self.saved if op['id'] == operation_id]
        if not found:
            raise zbd.BootDiskError('operation_not_found')
        return copy.deepcopy(found[-1])

    def pending(self):
        latest = {op['id']: op for op in self.saved}
        return [op for op in latest.values() if op['status'] in ('queued', 'running')]


def execute(host, action, **body):
    return zbd.execute({"schema_version": 1, "action": action, **body}, host, Journal())


def checked_run(host, spec, confirm, journal=None):
    checked = execute(host, "plan", spec=spec)
    with tempfile.TemporaryDirectory() as folder:
        original = zbd.LOCK
        zbd.LOCK = Path(folder) / "lock"
        try:
            return zbd.execute({"schema_version": 1, "action": "run", "plan": checked["plan"],
                                "plan_hash": checked["plan_hash"], "confirm": confirm}, host, journal or Journal())
        finally:
            zbd.LOCK = original


class ReadingTheHost(unittest.TestCase):
    def test_a_missing_disk_is_read_with_its_guid_and_former_name(self):
        status = zbd.parse_status(DEGRADED)
        members = zbd.leaves(status["vdevs"])
        self.assertEqual(zbd.layout(status), "mirror")
        self.assertEqual([(m["name"], m["state"], m["was"]) for m in members],
                         [(f"{ID}scsi0-part3", "ONLINE", None),
                          ("12395882788995983759", "UNAVAIL", f"{ID}scsi1-part3")])

    def test_a_resilver_is_followed_with_its_progress(self):
        status = zbd.parse_status(RESILVERING)
        self.assertTrue(status["resilvering"])
        self.assertEqual(status["progress"], 9.95)
        self.assertEqual(len(zbd.leaves(status["vdevs"])), 3)

    def test_the_boot_partitions_and_the_stale_ones(self):
        boot = zbd.parse_boot_tool(BOOT_UEFI)
        self.assertEqual((boot["booted"], boot["entries"], boot["missing"]),
                         ("uefi", {"FAA4-5656": "uefi"}, ["FAA4-A733"]))
        self.assertEqual(zbd.parse_boot_tool(BOOT_GRUB)["booted"], "legacy")

    def test_only_empty_unused_disks_are_offered(self):
        ctx = execute(FakeHost(), "context")
        self.assertEqual([c["serial"] for c in ctx["candidates"]], ["SPARE16", "BIG24A", "SMALL8"])
        # The stable name the installer would use, never wwn- when another exists.
        self.assertEqual(ctx["candidates"][0]["name"], "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2")
        self.assertEqual((ctx["layout"], ctx["boot_mode"], ctx["operations"]), ("mirror", "uefi", ["replace"]))
        missing = ctx["members"][1]
        self.assertEqual((missing["present"], missing["state"]), (False, "UNAVAIL"))

    def test_a_host_that_does_not_boot_with_proxmox_boot_tool_is_left_alone(self):
        with self.assertRaises(zbd.BootDiskError) as refused:
            execute(FakeHost(uuids=""), "context")
        self.assertEqual(refused.exception.code, "boot_tool_not_used")

    def test_growth_counts_only_real_free_space(self):
        reserve = ("rpool\t16106127360\t1\t1\t-\t-\t1\t14\t1.00\tONLINE\t-\n"
                   "\tmirror-0\t16106127360\t1\t1\t-\t-\t1\t14\t-\tONLINE\t-\n"
                   f"\t{ID}scsi0-part3\t16642998272\t-\t-\t-\t-\t-\t-\t-\tONLINE\t-\n")
        bigger = reserve.replace("16642998272", "25231622144")
        self.assertEqual(zbd.growable(FakeHost(listing=reserve), "rpool"), 0)
        self.assertEqual(zbd.growable(FakeHost(listing=bigger), "rpool"), 25231622144 - 16106127360)


class Plans(unittest.TestCase):
    def test_a_missing_disk_is_replaced_from_the_healthy_one(self):
        checked = execute(FakeHost(), "plan", spec={"operation": "replace", "old": "12395882788995983759",
                                                    "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"})["plan"]
        self.assertEqual(checked["steps"], ["partition", "replace", "boot", "resilver", "clean"])
        self.assertEqual(checked["source"]["name"], "scsi-0QEMU_QEMU_HARDDISK_drive-scsi0")
        self.assertFalse(checked["grow_partition"])

    def test_a_larger_disk_stretches_its_partition(self):
        checked = execute(FakeHost(), "plan", spec={"operation": "replace", "old": "12395882788995983759",
                                                    "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi3"})["plan"]
        self.assertTrue(checked["grow_partition"])

    def test_what_cannot_work_is_refused_before_anything_is_written(self):
        cases = [({"new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi5"}, {}, "disk_too_small"),
                 ({"new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi6"}, {}, "disk_unavailable"),
                 ({"new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi7"}, {}, "disk_unavailable"),
                 ({"operation": "attach"}, {}, "operation_unavailable"),
                 ({}, {"status": RESILVERING}, "pool_busy")]
        for spec, host, code in cases:
            with self.subTest(code=code), self.assertRaises(zbd.BootDiskError) as refused:
                execute(FakeHost(**host), "plan", spec={"operation": "replace", "old": "12395882788995983759",
                                                        "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2", **spec})
            self.assertEqual(refused.exception.code, code)

    def test_sector_size_against_the_ashift_of_the_pool(self):
        devices = FakeHost().devices
        devices[1] = disk("/dev/sdb", "SPARE16", 16 * GIB, log_sec=4096, phy_sec=4096)
        spec = {"operation": "replace", "old": "12395882788995983759", "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"}
        with self.assertRaises(zbd.BootDiskError) as refused:
            execute(FakeHost(devices=devices, ashift=9), "plan", spec=spec)
        self.assertEqual(refused.exception.code, "sector_size_unsupported")
        devices[1] = disk("/dev/sdb", "SPARE16", 16 * GIB, log_sec=512, phy_sec=4096)
        self.assertEqual(execute(FakeHost(devices=devices, ashift=9), "plan", spec=spec)["plan"]["warnings"],
                         ["sector_size_slow"])


class Runs(unittest.TestCase):
    def test_a_replacement_follows_the_proxmox_procedure_on_stable_names(self):
        host = FakeHost()
        result = checked_run(host, {"operation": "replace", "old": "12395882788995983759",
                                    "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"}, "SPARE16")
        self.assertEqual(result["status"], "succeeded")
        written = [c for c in host.commands if c[0] in ("sgdisk", "wipefs", "zpool", "proxmox-boot-tool")
                   and c[:2] not in (["zpool", "status"], ["zpool", "list"], ["proxmox-boot-tool", "status"])]
        self.assertEqual(written, [
            ["sgdisk", f"{ID}scsi0", "-R", f"{ID}scsi2"],
            ["sgdisk", "-G", f"{ID}scsi2"],
            ["wipefs", "-a", f"{ID}scsi2-part2", f"{ID}scsi2-part3"],
            ["zpool", "replace", "-f", "rpool", "12395882788995983759", f"{ID}scsi2-part3"],
            ["proxmox-boot-tool", "format", f"{ID}scsi2-part2"],
            ["proxmox-boot-tool", "init", f"{ID}scsi2-part2"],
            ["proxmox-boot-tool", "clean"],
        ])

    def test_a_grub_host_gets_grub_on_the_new_disk(self):
        host = FakeHost(boot=BOOT_GRUB)
        checked_run(host, {"operation": "replace", "old": "12395882788995983759",
                           "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"}, "SPARE16")
        self.assertIn(["proxmox-boot-tool", "init", f"{ID}scsi2-part2", "grub"], host.commands)

    def test_a_larger_disk_gets_its_zfs_partition_to_the_end(self):
        host = FakeHost()
        checked_run(host, {"operation": "replace", "old": "12395882788995983759",
                           "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi3"}, "BIG24A")
        self.assertIn(["sgdisk", "-e", f"{ID}scsi3"], host.commands)
        self.assertIn(["sgdisk", "-d", "3", "-n", "3:1050624:0", "-t", f"3:{zbd.ZFS_TYPE}", f"{ID}scsi3"],
                      host.commands)

    def test_a_replaced_disk_still_connected_leaves_the_boot_list(self):
        devices = FakeHost().devices
        devices.append(boot_disk("/dev/sdg", "FAA4-A733"))
        host = FakeHost(status=MIRROR, devices=devices)
        host.links.update({"scsi-0QEMU_QEMU_HARDDISK_drive-scsi1": "/dev/sdg",
                           "scsi-0QEMU_QEMU_HARDDISK_drive-scsi1-part3": "/dev/sdg3"})
        result = checked_run(host, {"operation": "replace", "old": f"{ID}scsi1-part3",
                                    "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"}, "SPARE16")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(host.written[zbd.BOOT_UUIDS], "FAA4-5656\n")

    def test_a_single_disk_pool_gets_a_mirror(self):
        devices = FakeHost().devices
        host = FakeHost(status=SINGLE, devices=devices, uuids="FAA4-5656\n")
        result = checked_run(host, {"operation": "attach", "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"}, "SPARE16")
        self.assertEqual(result["status"], "succeeded")
        self.assertIn(["zpool", "attach", "-f", "rpool", f"{ID}scsi0-part3", f"{ID}scsi2-part3"], host.commands)

    def test_a_run_needs_the_serial_of_the_new_disk_and_an_unchanged_pool(self):
        spec = {"operation": "replace", "old": "12395882788995983759", "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"}
        with self.assertRaises(zbd.BootDiskError) as refused:
            checked_run(FakeHost(), spec, "WRONG")
        self.assertEqual(refused.exception.code, "confirmation_required")
        host = FakeHost()
        checked = execute(host, "plan", spec=spec)
        host.status = MIRROR
        with self.assertRaises(zbd.BootDiskError) as refused:
            zbd.admit(host, {"plan": checked["plan"], "plan_hash": checked["plan_hash"], "confirm": "SPARE16"}, Journal())
        self.assertEqual(refused.exception.code, "plan_changed")
        self.assertNotIn("sgdisk", [c[0] for c in host.commands])

    def test_a_failed_step_is_recorded_with_its_command(self):
        host = FakeHost()
        original = host.run

        def failing(command, **kwargs):
            if command[:2] == ["zpool", "replace"]:
                host.commands.append(command)
                raise zbd.BootDiskError("command_failed", "zpool replace -f")
            return original(command, **kwargs)
        host.run = failing
        journal = Journal()
        result = checked_run(host, {"operation": "replace", "old": "12395882788995983759",
                                    "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"}, "SPARE16", journal)
        self.assertEqual((result["status"], result["phase"], result["detail"]), ("failed", "replace", "zpool replace -f"))
        self.assertEqual(journal.saved[-1]["done"], ["partition"])


    def test_a_detached_operation_is_queued_and_followed_by_its_status(self):
        host, journal = FakeHost(), Journal()
        checked = execute(host, "plan", spec={"operation": "replace", "old": "12395882788995983759",
                                              "new": "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"})
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.object(zbd, "LOCK", Path(folder) / "lock"), \
                unittest.mock.patch.object(zbd.subprocess, "run") as started:
            started.return_value.returncode = 0
            queued = zbd.execute({"schema_version": 1, "action": "run", "plan": checked["plan"],
                                  "plan_hash": checked["plan_hash"], "confirm": "SPARE16", "detach": True}, host, journal)
            self.assertEqual((queued["status"], queued["operation_type"], queued["new"]),
                             ("queued", "replace", "scsi-0QEMU_QEMU_HARDDISK_drive-scsi2"))
            self.assertIn("--run", started.call_args_list[0][0][0])
            self.assertNotIn("sgdisk", [c[0] for c in host.commands])
            done = zbd.run_admitted(queued["id"], host, journal)
        self.assertEqual(done["status"], "succeeded")
        with unittest.mock.patch.object(zbd, "runner_active", return_value=False):
            self.assertEqual(zbd.status(journal, queued["id"])["status"], "succeeded")

    def test_a_runner_that_died_leaves_the_operation_unknown(self):
        journal = Journal()
        journal.save({"id": "a" * 32, "status": "running", "detached": True, "plan": {"operation": "grow"}, "done": []})
        with unittest.mock.patch.object(zbd, "runner_active", return_value=False), \
                unittest.mock.patch.object(zbd.time, "sleep"):
            self.assertEqual(zbd.status(journal, "a" * 32)["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
