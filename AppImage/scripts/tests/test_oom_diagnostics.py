#!/usr/bin/env python3
"""Regression tests based on LeidenSpain's real LXC OOM block."""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from proxmox_known_errors import (  # noqa: E402
    analyze_oom_event,
    format_oom_diagnosis,
    get_error_context,
    oom_evidence,
)


LXC_OOM = """
apt-get invoked oom-killer: gfp_mask=0x101cca, order=3, oom_score_adj=0
memory: usage 131056kB, limit 131072kB, failcnt 1922
swap: usage 0kB, limit 0kB, failcnt 0
Memory cgroup stats for /lxc/108:
oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=ns,mems_allowed=0,oom_memcg=/lxc/108,task_memcg=/lxc/108/ns/.lxc,task=apt-get,pid=1183877,uid=100000
Memory cgroup out of memory: Killed process 1183877 (apt-get) total-vm:79700kB, anon-rss:65056kB
"""


class OomDiagnosticsTest(unittest.TestCase):
    def test_lxc_memcg_scope_and_limits(self):
        result = analyze_oom_event(LXC_OOM)
        self.assertIsNotNone(result)
        self.assertEqual(result['scope'], 'lxc')
        self.assertEqual(result['ctid'], '108')
        self.assertEqual(result['constraint'], 'CONSTRAINT_MEMCG')
        self.assertEqual(result['memory_usage_kib'], 131056)
        self.assertEqual(result['memory_limit_kib'], 131072)
        self.assertEqual(result['swap_limit_kib'], 0)
        self.assertEqual(result['victim_process'], 'apt-get')
        self.assertEqual(result['victim_pid'], '1183877')

    def test_diagnosis_does_not_blame_host(self):
        diagnosis = format_oom_diagnosis(analyze_oom_event(LXC_OOM))
        self.assertIn('LXC 108', diagnosis)
        self.assertIn('not a host-wide OOM', diagnosis)
        self.assertIn('128.0 MiB used of 128.0 MiB', diagnosis)
        self.assertIn('Killed process: apt-get', diagnosis)

    def test_known_error_context_includes_event_evidence(self):
        context = get_error_context(LXC_OOM, category='memory', detail_level='detailed')
        self.assertIn('Event analysis:', context)
        self.assertIn('LXC 108 memory cgroup', context)


# The same OOM as journalctl -p warning returns it: the lines that name the
# memory cgroup are informational and are left out.
WARNING_ONLY = """
_osmium_pbf_in invoked oom-killer: gfp_mask=0x100cca(GFP_HIGHUSER_MOVABLE), order=0, oom_score_adj=0
Memory cgroup out of memory: Killed process 274089 (osmium) total-vm:1983132kB, anon-rss:1822728kB
"""
KERNEL_BLOCK = """
_osmium_pbf_in invoked oom-killer: gfp_mask=0x100cca(GFP_HIGHUSER_MOVABLE), order=0, oom_score_adj=0
memory: usage 2097152kB, limit 2097152kB, failcnt 49
Memory cgroup stats for /lxc/127:
oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=ns,mems_allowed=0-1,oom_memcg=/lxc/127,task_memcg=/lxc/127/ns/.lxc,task=osmium,pid=274089,uid=100000
Memory cgroup out of memory: Killed process 274089 (osmium) total-vm:1983132kB, anon-rss:1822728kB
"""


class Completed:
    def __init__(self, stdout, returncode=0):
        self.stdout, self.returncode = stdout, returncode


class OomEvidenceTest(unittest.TestCase):
    def test_a_warning_filtered_log_alone_loses_the_container(self):
        self.assertNotEqual(analyze_oom_event(WARNING_ONLY)['ctid'], '127')

    def test_the_full_kernel_block_names_the_container(self):
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            return Completed(KERNEL_BLOCK)
        analysis = analyze_oom_event(oom_evidence(WARNING_ONLY, run=run))
        self.assertEqual((analysis['scope'], analysis['ctid']), ('lxc', '127'))
        self.assertEqual(analysis['memory_limit_kib'], 2097152)
        self.assertIn('-k', calls[0])
        self.assertNotIn('-p', calls[0])

    def test_without_an_oom_the_kernel_log_is_not_read(self):
        def run(command, **kwargs):
            raise AssertionError('journalctl must not run without an OOM')
        self.assertEqual(oom_evidence('kernel: some other warning', run=run), 'kernel: some other warning')

    def test_a_failed_read_keeps_the_filtered_log(self):
        self.assertEqual(oom_evidence(WARNING_ONLY, run=lambda *a, **k: Completed('', 1)), WARNING_ONLY)
        def broken(*args, **kwargs):
            raise OSError('journalctl missing')
        self.assertEqual(oom_evidence(WARNING_ONLY, run=broken), WARNING_ONLY)



if __name__ == '__main__':
    unittest.main()
