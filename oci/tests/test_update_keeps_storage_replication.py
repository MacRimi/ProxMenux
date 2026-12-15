"""Proxmox refuses to remove a container with storage replication, and the
rebuilt container has new disks that no longer share a snapshot with the
copies on the target. An update removes the job with its copies and creates
it again as it was, after the update and after a recovery."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

JOB = {"id": "103-0", "guest": 103, "jobnum": 0, "schedule": "*/15", "source": "pmxlab1", "target": "pmxlab2",
       "type": "local", "comment": "lab", "rate": 50}


class Proxmox:
    def __init__(self, jobs, nodes=("pmxlab1", "pmxlab2")):
        self.jobs, self.nodes, self.calls = [dict(job) for job in jobs], nodes, []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:3] == ("pvesh", "get", "/cluster/replication"):
            return json.dumps(self.jobs).encode()
        if args[:3] == ("pvesh", "get", "/cluster/status"):
            return json.dumps([{"type": "node", "name": name, "online": 1} for name in self.nodes]).encode()
        if args[:2] == ("pvesr", "delete"):
            if "--force" in args:
                self.jobs = [job for job in self.jobs if job["id"] != args[2]]
            else:
                for job in self.jobs:
                    if job["id"] == args[2]:
                        job["remove_job"] = "full"
        if args[:2] == ("pvesr", "run"):
            self.jobs = [job for job in self.jobs if not (job["id"] == args[3] and job.get("remove_job"))]
        if args[:2] == ("pvesr", "create-local-job"):
            self.jobs.append({"id": args[2], "guest": 103, "target": args[3]})
        return b""


def patched(proxmox):
    return patch.multiple(transaction, run=proxmox, log=lambda *_: None, msg_ok=lambda *_: None,
                          msg_warn=lambda *_: None, translate=lambda text: text)


class StorageReplication(unittest.TestCase):
    def test_the_jobs_of_the_container_are_read_with_their_settings(self):
        other = dict(JOB, id="104-0", guest=104)
        with patched(Proxmox([JOB, other])):
            jobs = transaction.replication_jobs(103)
        self.assertEqual([job["id"] for job in jobs], ["103-0"])
        self.assertEqual(jobs[0]["target"], "pmxlab2")
        self.assertEqual(jobs[0]["rate"], 50)

    def test_an_offline_target_stops_before_anything_is_touched(self):
        proxmox = Proxmox([JOB], nodes=("pmxlab1",))
        with patched(proxmox), self.assertRaisesRegex(ValueError, "pmxlab2"):
            transaction.check_replication_targets(transaction.replication_jobs(103))
        self.assertFalse([call for call in proxmox.calls if call[0] == "pvesr"])

    def test_the_job_goes_with_its_copies_and_comes_back_as_it_was(self):
        proxmox = Proxmox([JOB])
        with patched(proxmox):
            saved = [{k: v for k, v in job.items() if k != "remove_job"} for job in transaction.replication_jobs(103)]
            transaction.remove_replication(103, saved)
            self.assertEqual(proxmox.jobs, [])
            self.assertIn(("pvesr", "run", "--id", "103-0"), proxmox.calls)
            self.assertEqual(transaction.restore_replication({"vmid": 103, "replication_jobs": saved}), ["103-0"])
        self.assertIn(("pvesr", "create-local-job", "103-0", "pmxlab2", "--schedule", "*/15",
                       "--rate", "50", "--comment", "lab"), proxmox.calls)

    def test_creating_it_again_twice_leaves_one_job(self):
        proxmox = Proxmox([JOB])
        with patched(proxmox):
            self.assertEqual(transaction.restore_replication({"vmid": 103, "replication_jobs": [JOB]}), [])
        self.assertFalse([call for call in proxmox.calls if call[:2] == ("pvesr", "create-local-job")])

    def test_a_job_left_half_removed_is_replaced(self):
        proxmox = Proxmox([dict(JOB, remove_job="full")])
        with patched(proxmox):
            self.assertEqual(transaction.restore_replication({"vmid": 103, "replication_jobs": [JOB]}), ["103-0"])
        self.assertIn(("pvesr", "delete", "103-0", "--force", "1"), proxmox.calls)

    def test_every_end_of_an_operation_creates_it_again(self):
        source = (ROOT / "remote" / "oci_instance_transaction.py").read_text()
        self.assertEqual(source.count("    report_replication(state)\n"), 3)
        self.assertIn("member_tx.report_replication(child)", (ROOT / "remote" / "oci_stack_native.py").read_text())
        start = source.index("def apply(")
        apply = source[start:source.index("\ndef ", start + 1)]
        self.assertLess(apply.index("check_replication_targets("), apply.index("stop(vmid"))
        self.assertLess(apply.index("detach_replication(vmid, state, show)\n    checkpoint(journal, state, 'replacing-root')"), apply.index("run('pct', 'destroy'"))


if __name__ == "__main__":
    unittest.main()
