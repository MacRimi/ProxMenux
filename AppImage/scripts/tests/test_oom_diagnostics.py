#!/usr/bin/env python3
"""An out-of-memory kill says what ran out of memory and what was killed, in
the Health Monitor and in one single notification."""

import json
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from queue import Queue
from unittest import mock

APPIMAGE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(APPIMAGE / 'scripts'), str(APPIMAGE / 'scripts' / 'tests')]

import notification_templates as templates  # noqa: E402
import proxmox_known_errors  # noqa: E402
from health_fixture_modules import load_health_modules  # noqa: E402
from proxmox_known_errors import (  # noqa: E402
    OOM_TEXT,
    analyze_oom_event,
    analyze_oom_events,
    format_oom_diagnosis,
    get_error_context,
    localize_oom_text,
    oom_event_id,
    oom_evidence,
    oom_victim,
)


def setUpModule():
    global health_monitor, notification_events
    temporary = tempfile.TemporaryDirectory(prefix='oom-')
    unittest.addModuleCleanup(temporary.cleanup)
    for path, text in (('lxc/108.conf', 'hostname: web\n[old]\nhostname: previous\n'),
                       ('qemu-server/105.conf', 'name: db\n')):
        conf = Path(temporary.name, path)
        conf.parent.mkdir()
        conf.write_text(text)
    guests = mock.patch.object(proxmox_known_errors, 'PVE_CONFIG', temporary.name)
    guests.start()
    unittest.addModuleCleanup(guests.stop)
    health_monitor, notification_events, _ = load_health_modules(temporary.name)


LANGUAGES = ('en', 'es', 'de', 'fr', 'it', 'pt', 'ru', 'sk', 'sv')

# Based on LeidenSpain's real LXC OOM block.
LXC_OOM = """
apt-get invoked oom-killer: gfp_mask=0x101cca, order=3, oom_score_adj=0
memory: usage 131056kB, limit 131072kB, failcnt 1922
swap: usage 0kB, limit 0kB, failcnt 0
Memory cgroup stats for /lxc/108:
oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=ns,mems_allowed=0,oom_memcg=/lxc/108,task_memcg=/lxc/108/ns/.lxc,task=apt-get,pid=1183877,uid=100000
Memory cgroup out of memory: Killed process 1183877 (apt-get) total-vm:79700kB, anon-rss:65056kB
"""
HOST_OOM = """
Jan 02 09:54:02 pve kernel: cron invoked oom-killer: gfp_mask=0xcc0(GFP_KERNEL), order=0, oom_score_adj=0
Jan 02 09:54:02 pve kernel: oom-kill:constraint=CONSTRAINT_NONE,nodemask=(null),cpuset=/,mems_allowed=0,global_oom,task_memcg={cgroup},task={process},pid=41,uid=0
Jan 02 09:54:02 pve kernel: Out of memory: Killed process 41 ({process}) total-vm:9000000kB, anon-rss:4194304kB, file-rss:0kB, shmem-rss:0kB, UID:0
"""
KVM_KILLED = HOST_OOM.format(cgroup='/qemu.slice/105.scope', process='kvm')
UNIT_OOM = """
cron invoked oom-killer: gfp_mask=0xcc0(GFP_KERNEL), order=0, oom_score_adj=0
memory: usage 2097152kB, limit 2097152kB, failcnt 19
oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=/,mems_allowed=0,oom_memcg=/system.slice/job.service,task_memcg=/system.slice/job.service,task=cron,pid=20,uid=0
Memory cgroup out of memory: Killed process 20 (cron) total-vm:4206028kB, anon-rss:2092624kB, file-rss:3348kB, shmem-rss:0kB, UID:0
"""


class OomDiagnosticsTest(unittest.TestCase):
    def reason(self, text):
        return format_oom_diagnosis(analyze_oom_event(text))

    def test_lxc_memcg_scope_and_limits(self):
        result = analyze_oom_event(LXC_OOM)
        self.assertEqual(result['scope'], 'lxc')
        self.assertEqual(result['ctid'], '108')
        self.assertEqual(result['constraint'], 'CONSTRAINT_MEMCG')
        self.assertEqual(result['memory_usage_kib'], 131056)
        self.assertEqual(result['memory_limit_kib'], 131072)
        self.assertEqual(result['swap_limit_kib'], 0)
        self.assertEqual(result['victim_process'], 'apt-get')
        self.assertEqual(result['victim_pid'], '1183877')

    def test_a_container_at_its_limit_is_named_and_the_host_is_not_blamed(self):
        self.assertEqual(self.reason(LXC_OOM).split('\n'), [
            'CT 108 (web) ran out of memory: the kernel killed "apt-get"',
            'Memory: 128 MiB of 128 MiB',
            'Memory used by "apt-get" (PID 1183877): 64 MiB'])

    def test_a_host_out_of_memory_names_the_vm_it_killed(self):
        self.assertEqual(self.reason(KVM_KILLED).split('\n'), [
            'The host ran out of memory: the kernel killed VM 105 (db)',
            'Memory used by "kvm" (PID 41): 4.0 GiB'])

    def test_a_host_out_of_memory_does_not_blame_the_limit_of_a_container(self):
        text = HOST_OOM.format(cgroup='/lxc/108/ns/system.slice', process='node')
        analysis = analyze_oom_event(text)
        self.assertEqual((analysis['scope'], analysis['ctid']), ('host', ''))
        self.assertTrue(self.reason(text).startswith(
            'The host ran out of memory: the kernel killed "node" in CT 108 (web)\n'))
        self.assertEqual(oom_victim(analysis), 'node — CT 108 (web)')

    def test_a_service_at_its_limit_is_named(self):
        self.assertTrue(self.reason(UNIT_OOM).startswith(
            'job.service reached its memory limit: the kernel killed "cron"\nMemory: 2.0 GiB of 2.0 GiB\n'))

    def test_a_limit_inside_a_container_is_not_the_one_of_the_container(self):
        for path, inside in (('/lxc/108/ns', False), ('/lxc/108/ns/docker/0a1b', True)):
            text = LXC_OOM.replace('oom_memcg=/lxc/108,', f'oom_memcg={path},')
            self.assertEqual(self.reason(text).startswith(
                'A memory limit inside CT 108 (web) was reached: the kernel killed "apt-get"\n'), inside, path)

    def test_a_limit_shared_by_several_vms_names_the_one_killed(self):
        text = UNIT_OOM.replace('oom_memcg=/system.slice/job.service,task_memcg=/system.slice/job.service',
                                'oom_memcg=/qemu.slice,task_memcg=/qemu.slice/105.scope').replace('(cron)', '(kvm)')
        self.assertTrue(self.reason(text).startswith(
            'qemu.slice reached its memory limit: the kernel killed "VM 105 (db)"\n'))

    def test_a_cpuset_does_not_blame_the_host(self):
        text = HOST_OOM.format(cgroup='/lxc/108/ns', process='node').replace('CONSTRAINT_NONE', 'CONSTRAINT_CPUSET')
        self.assertTrue(self.reason(text).startswith(
            'A memory limit was reached: the kernel killed "node — CT 108 (web)"\n'))

    def test_no_limit_is_not_shown_as_one(self):
        text = UNIT_OOM.replace('oom-kill:', 'swap: usage 0kB, limit 9007199254740988kB, failcnt 0\noom-kill:')
        self.assertNotIn('Swap', self.reason(text))

    def test_the_process_that_asked_for_memory_can_be_the_one_killed(self):
        text = UNIT_OOM.replace('Memory cgroup out of memory:', 'Out of memory (oom_kill_allocating_task):')
        self.assertEqual([oom_victim(found) for found in analyze_oom_events(text + LXC_OOM)],
                         ['cron — job.service', 'apt-get — CT 108 (web)'])

    def test_every_kill_of_the_same_log_is_reported(self):
        events = analyze_oom_events(LXC_OOM + KVM_KILLED + UNIT_OOM)
        self.assertEqual([oom_victim(event) for event in events],
                         ['apt-get — CT 108 (web)', 'VM 105 (db)', 'cron — job.service'])
        self.assertEqual(events[1]['invoker'], 'cron')
        self.assertIsNone(events[1]['memory_limit_kib'])

    def test_a_cgroup_killed_as_a_group_is_one_event(self):
        rest = 'Tasks in /system.slice/job.service are going to be killed due to memory.oom.group set\n' + ''.join(
            f'Memory cgroup out of memory: Killed process {pid} (worker) anon-rss:10kB\n' for pid in range(5))
        self.assertEqual(len(analyze_oom_events(UNIT_OOM + rest)), 1)
        self.assertEqual(len(analyze_oom_events(UNIT_OOM + rest + LXC_OOM)), 2)

    def test_process_names_with_spaces_or_parentheses(self):
        text = LXC_OOM.replace('(apt-get)', '(Web Content (x))')
        self.assertEqual(analyze_oom_event(text)['victim_process'], 'Web Content (x)')

    def test_known_error_context_includes_event_evidence(self):
        context = get_error_context(LXC_OOM, category='memory', detail_level='detailed')
        self.assertIn('Event analysis:', context)
        self.assertIn('CT 108 (web) ran out of memory', context)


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
        self.stdout, self.returncode, self.stderr = stdout, returncode, ''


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
        later = Completed('eth0: link becomes ready')
        self.assertEqual(oom_evidence(WARNING_ONLY, run=lambda *a, **k: later), WARNING_ONLY)
        def broken(*args, **kwargs):
            raise OSError('journalctl missing')
        self.assertEqual(oom_evidence(WARNING_ONLY, run=broken), WARNING_ONLY)


class OomInTheHealthMonitor(unittest.TestCase):
    def run_log_check(self, text):
        monitor = health_monitor.health_monitor
        monitor.last_check_times.pop('logs_analysis', None)
        recorder = mock.MagicMock()
        recorder.is_error_active.return_value = False
        with mock.patch.object(health_monitor.subprocess, 'run', return_value=Completed(text)), \
                mock.patch.object(health_monitor, 'oom_evidence', lambda log: log), \
                mock.patch.object(health_monitor, 'health_persistence', recorder):
            result = monitor._check_logs_with_persistence()
        monitor.last_check_times.pop('logs_analysis', None)
        return result, {c.kwargs['error_key']: c.kwargs for c in recorder.record_error.call_args_list}

    def test_the_panel_shows_what_was_killed(self):
        result, recorded = self.run_log_check(
            LXC_OOM + "Jan 02 pve systemd[1]: job.service: Failed with result 'oom-kill'.\n")
        reason = result['checks']['log_critical_errors']['detail']
        self.assertTrue(reason.startswith('CT 108 (web) ran out of memory: the kernel killed "apt-get"\n'))
        self.assertEqual(result['reason'], reason)
        self.assertEqual({entry['reason'] for entry in recorded.values()}, {reason})
        self.assertEqual(len(recorded), 2)
        self.assertEqual(result['alert_reason'], '')

    def test_two_kills_are_both_named(self):
        result, recorded = self.run_log_check(LXC_OOM + KVM_KILLED)
        self.assertEqual(result['reason'].split('\n'), [
            '2 critical errors:', 'CT 108 (web) ran out of memory: the kernel killed "apt-get"',
            'The host ran out of memory: the kernel killed VM 105 (db)'])
        self.assertEqual(len(recorded), 3)

    def test_another_critical_error_is_still_sent_and_named(self):
        result, _ = self.run_log_check(LXC_OOM + 'Jan 02 10:00:00 pve kernel: kernel panic - not syncing\n')
        self.assertIn('Kernel panic', result['reason'])
        self.assertIn('Kernel panic', result['alert_reason'])
        self.assertNotIn('CT 108', result['alert_reason'])

    def test_an_application_message_is_shown_as_it_is(self):
        result, _ = self.run_log_check('Jan 02 10:00:00 pve worker[7]: CUDA out of memory on GPU 0\n')
        self.assertIn('CUDA out of memory on GPU 0', result['reason'])
        self.assertNotIn('alert_reason', result)


class OomNotifications(unittest.TestCase):
    def collect(self, text):
        queue = Queue()
        watcher = notification_events.JournalWatcher(queue)
        with mock.patch.object(notification_events, '_hostname', return_value='pve'):
            for line in text.strip().splitlines():
                watcher._check_kernel_critical(line, 'kernel', 4, {'_TRANSPORT': 'kernel'})
        return [queue.get_nowait() for _ in range(queue.qsize())]

    def test_one_event_names_what_was_killed(self):
        event, = self.collect(LXC_OOM)
        self.assertEqual((event.event_type, event.severity, event.entity_id), ('oom_kill', 'CRITICAL', oom_event_id(analyze_oom_event(LXC_OOM))))
        text = templates.render_template('oom_kill', dict(event.data, hostname='pve'), 'es')
        self.assertEqual(text['title'], 'pve: Sin memoria — apt-get — CT 108 (web)')
        self.assertTrue(text['body'].startswith(
            'CT 108 (web) se quedó sin memoria: el kernel terminó «apt-get»\nMemoria: 128 MiB de 128 MiB'))

    def test_two_vms_killed_are_two_events(self):
        events = self.collect(KVM_KILLED + KVM_KILLED.replace('105', '106'))
        self.assertEqual([event.data['process'] for event in events], ['VM 105 (db)', 'VM 106'])
        self.assertEqual(len({event.fingerprint for event in events}), 2)

    def test_two_processes_of_a_container_or_of_two_units_are_two_events(self):
        other = LXC_OOM.replace('(apt-get)', '(mysqld)').replace('task=apt-get', 'task=mysqld')
        self.assertEqual(len(self.collect(LXC_OOM + other)), 2)
        self.assertEqual(len(self.collect(UNIT_OOM + UNIT_OOM.replace('job.service', 'other.service'))), 2)

    def test_a_report_that_kills_nothing_is_not_mixed_with_the_next_one(self):
        report = LXC_OOM.strip().rsplit('\n', 1)[0] + '\n'
        for end in ('Memory cgroup out of memory: OOM victim 11 (node) is already exiting. Skip killing the task\n',
                    'Out of memory and no killable processes...\n', ''):
            event, = self.collect(report + end + UNIT_OOM)
            self.assertEqual(event.data['process'], 'cron — job.service', end)
            self.assertEqual([oom_victim(found) for found in analyze_oom_events(report + end + UNIT_OOM)],
                             ['cron — job.service'], end)
        self.assertEqual([found['victim_process'] for found in analyze_oom_events(report)], [''])

    def test_a_long_process_table_does_not_hide_the_memory_figures(self):
        head, rest = LXC_OOM.split('Memory cgroup stats')
        table = ''.join(f'[{pid:>7}] 100000 {pid}  1000  100  40960  0  0 worker\n' for pid in range(800))
        event, = self.collect(head + table + 'Memory cgroup stats' + rest)
        self.assertIn('Memory: 128 MiB of 128 MiB', event.data['reason'])

    def test_a_cgroup_killed_as_a_group_is_one_event(self):
        rest = 'Tasks in /system.slice/job.service are going to be killed due to memory.oom.group set\n' \
               'Memory cgroup out of memory: Killed process 21 (worker) anon-rss:10kB\n'
        self.assertEqual(len(self.collect(UNIT_OOM + rest)), 1)

    def poll(self, collector, errors):
        persistence = mock.MagicMock()
        persistence.get_active_errors.return_value = errors
        persistence.is_error_acknowledged.return_value = False
        with mock.patch.dict(sys.modules, {'health_persistence': mock.MagicMock(health_persistence=persistence)}), \
                mock.patch.object(notification_events, '_hostname', return_value='pve'), \
                mock.patch.object(notification_events.startup_grace, 'should_suppress_category', lambda _: False, create=True), \
                mock.patch.object(collector, '_persist_last_notified'), \
                mock.patch.object(collector, '_get_cooldown_from_db', return_value=None), \
                mock.patch.object(collector, '_save_known_errors_meta'):
            collector._check_persistent_health()
        return [collector._queue.get_nowait() for _ in range(collector._queue.qsize())]

    def test_the_health_monitor_sends_the_same_event_as_the_watcher(self):
        # The cooldown then leaves one alert, and a kill nobody saw live is not lost.
        live, = self.collect(LXC_OOM)
        kill = {'error_key': 'log_critical_aaaa', 'category': 'logs', 'severity': 'CRITICAL',
                'reason': live.data['reason'], 'details': {'oom_analysis': live.data['oom_analysis']}}
        for started, age, sent in ((True, 9000, 1), (False, 60, 1), (False, 9000, 0)):
            collector = notification_events.PollingCollector(Queue())
            collector._first_poll_done, collector._known_errors, collector._last_notified = started, {}, {}
            seen = datetime.fromtimestamp(time.time() - age).isoformat()
            events = self.poll(collector, [dict(kill, first_seen=seen)])
            self.assertEqual(len(events), sent, (started, age))
            for event in events:
                self.assertEqual((event.event_type, event.fingerprint), ('oom_kill', live.fingerprint))
                self.assertEqual(event.data['process'], live.data['process'])

    def test_a_kill_has_no_recovery(self):
        def error(key, details):
            return {'error_key': key, 'category': 'logs', 'severity': 'CRITICAL', 'reason': key, 'details': details}
        collector = notification_events.PollingCollector(Queue())
        collector._first_poll_done = True
        collector._known_errors, collector._last_notified = {}, {}
        errors = [error('log_critical_errors', {}), error('log_critical_aaaa', {'oom_analysis': {'scope': 'lxc'}}),
                  error('log_critical_bbbb', '{"oom_analysis": null}')]
        sent = self.poll(collector, errors)
        self.assertEqual([(event.event_type, event.data['error_key']) for event in sent],
                         [('oom_kill', 'log_critical_aaaa'), ('system_problem', 'log_critical_bbbb')])
        sent = self.poll(collector, [])
        self.assertEqual([(event.event_type, event.data['error_key']) for event in sent],
                         [('error_resolved', 'log_critical_bbbb')])


class OomTranslations(unittest.TestCase):
    def catalog(self, language):
        return json.loads((APPIMAGE / 'messages' / language / 'common.json').read_text(encoding='utf-8'))

    def test_every_language_has_every_line_with_its_values(self):
        for language in LANGUAGES:
            texts = self.catalog(language)['runtime']['notifications']['outOfMemory']
            self.assertEqual(set(texts), set(OOM_TEXT), language)
            for key, text in texts.items():
                self.assertEqual(set(re.findall(r'\{\w+\}', text)), set(re.findall(r'\{\w+\}', OOM_TEXT[key])),
                                 (language, key))
        self.assertEqual(self.catalog('en')['runtime']['notifications']['outOfMemory'], OOM_TEXT)

    def test_each_line_is_recognized_as_itself(self):
        values = {'guest': 'CT 108 (web)', 'process': 'a "b" in VM', 'unit': 'job.service',
                  'used': '1.5 GiB', 'limit': '128 MiB', 'pid': '7'}
        for key, template in OOM_TEXT.items():
            line = template.format(**values)
            self.assertEqual(localize_oom_text(line, lambda found, **got: f'{found} {got == {k: values[k] for k in got}}'),
                             f'{key} True')
        self.assertEqual(localize_oom_text('another reason', lambda *a, **k: 'x'), 'another reason')

    def test_the_degraded_health_notice_is_translated(self):
        data = {'hostname': 'pve', 'health_degraded': {'categories': [
            {'cat_key': 'logs', 'status': 'CRITICAL', 'reason': 'CT 108 (web) ran out of memory: the kernel killed "node"'}]}}
        body = templates._format_health_degraded(data, 'de')[1]
        self.assertEqual(body, 'CT 108 (web) hatte keinen Speicher mehr: Der Kernel hat „node“ beendet')
        data['health_degraded']['categories'][0]['reason'] = '2 critical errors:\nKernel panic\nother'
        self.assertEqual(templates._format_health_degraded(data, 'es')[1], '2 errores críticos:\nKernel panic\nother')

    def test_the_email_has_the_text_of_the_reader(self):
        import notification_channels
        data = {'hostname': 'pve', 'process': 'node — CT 108 (web)', '_event_type': 'oom_kill', '_group': 'services',
                'reason': format_oom_diagnosis(analyze_oom_event(LXC_OOM)), '_notification_language': 'es'}
        rendered = templates.render_template('oom_kill', data, 'es')
        channel = notification_channels.EmailChannel({})
        page = channel._format_html(rendered['title'], rendered['body'], 'CRITICAL', data)
        self.assertIn('CT 108 (web) se quedó sin memoria', page)
        self.assertNotIn('ran out of memory', page)

    def test_the_ai_gets_the_known_error_in_every_language(self):
        import ai_context_enrichment
        data = {'reason': format_oom_diagnosis(analyze_oom_event(UNIT_OOM))}
        with mock.patch.object(ai_context_enrichment, 'get_event_frequency', return_value=None), \
                mock.patch.object(ai_context_enrichment, 'get_system_uptime', return_value=''):
            context = ai_context_enrichment.enrich_context_for_ai('pve: Sin memoria', 'terminó', 'oom_kill', data)
        self.assertIn('OOM killer', context)


if __name__ == '__main__':
    unittest.main()
