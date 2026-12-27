"""Every failed login is its own notification, sent at once."""

import importlib.util
import logging
import logging.handlers
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from queue import Empty, Queue
from unittest import mock


SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import notification_channels  # noqa: E402
import notification_events  # noqa: E402
import notification_manager  # noqa: E402
import pve_auth  # noqa: E402
try:
    from flask import Flask
except ImportError:
    Flask = None
from notification_events import NotificationEvent  # noqa: E402


PVE_PAM_LINE = ('pam_unix(proxmox-ve-auth:auth): authentication failure; logname= uid=0 '
                'euid=0 tty= ruser= rhost=::ffff:127.0.0.1  user=root')
PVE_ROOT_LINE = 'authentication failure; rhost=::ffff:127.0.0.1 user=root@pam msg=Authentication failure'
SSH_PAM_LINE = ('pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=ssh '
                'ruser= rhost=192.0.2.10  user=root')
SSH_FAILED_LINE = 'Failed password for root from 192.0.2.10 port 60820 ssh2'
SU_LINES = (
    ('su', 'pam_unix(su:auth): authentication failure; logname=root uid=65534 euid=0 tty=/dev/pts/3 '
           'ruser=nobody rhost=  user=root'),
    ('su', 'FAILED SU (to root) nobody on pts/3'),
)
SUDO_LINES = (
    ('sudo', 'pam_unix(sudo:auth): authentication failure; logname=pedro uid=1000 euid=0 tty=/dev/pts/5 '
             'ruser=pedro rhost=  user=pedro'),
    ('sudo', 'pedro : 3 incorrect password attempts ; TTY=pts/5 ; PWD=/root ; USER=root ; COMMAND=/usr/bin/true'),
)
CONSOLE_LINES = (
    ('login', 'pam_unix(login:auth): authentication failure; logname=LOGIN uid=0 euid=0 tty=/dev/tty1 '
              'ruser= rhost=  user=root'),
    ('login', "FAILED LOGIN (1) on '/dev/tty1' FOR 'root', Authentication failure"),
)


class QuietHandler(logging.NullHandler):
    def __init__(self, *args, **kwargs):
        super().__init__()


def forget_sign_in_attempts(test):
    pve_auth._attempts.clear()
    test.addCleanup(pve_auth._attempts.clear)


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class RecordingChannel:
    def __init__(self):
        self.sent = []

    def send(self, title, body, severity, data):
        self.sent.append((title, body))
        return {'success': True, 'error': ''}


class JournalLines(unittest.TestCase):
    """Real journal lines: one attempt, one event."""

    def setUp(self):
        forget_sign_in_attempts(self)
        self.queue = Queue()
        self.watcher = notification_events.JournalWatcher(self.queue)

    def feed(self, *lines):
        for syslog_id, message in lines:
            self.watcher._process_entry({'MESSAGE': message, 'SYSLOG_IDENTIFIER': syslog_id})
        events = []
        while True:
            try:
                events.append(self.queue.get_nowait())
            except Empty:
                return [event for event in events if event.event_type == 'auth_fail']

    def test_wrong_password_on_a_pam_user_is_one_event(self):
        events = self.feed(('IPCC.xs', PVE_PAM_LINE), ('pvedaemon', PVE_ROOT_LINE))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data['username'], 'root@pam')
        self.assertEqual(events[0].data['source_ip'], '127.0.0.1')
        self.assertEqual(events[0].data['service'], 'pve')

    def test_every_realm_is_reported_with_its_user(self):
        lines = [
            "authentication failure; rhost=::ffff:127.0.0.1 user=t140nouser@pam msg=no such user ('t140nouser@pam')",
            "authentication failure; rhost=::ffff:127.0.0.1 user=t140nouser@pve msg=no such user ('t140nouser@pve')",
            'authentication failure; rhost=::ffff:192.0.2.5 user=jdoe@corp-ad msg=invalid credentials',
        ]
        events = self.feed(*[('pvedaemon', line) for line in lines])
        self.assertEqual([event.data['username'] for event in events],
                         ['t140nouser@pam', 't140nouser@pve', 'jdoe@corp-ad'])

    def test_plain_text_pvedaemon_line(self):
        self.watcher._process_plain(
            'Dec 22 17:56:01 pve pvedaemon[1234]: authentication failure; '
            'rhost=::ffff:192.0.2.7 user=admin@pve msg=Authentication failure')
        event = self.queue.get_nowait()
        self.assertEqual((event.data['username'], event.data['source_ip']), ('admin@pve', '192.0.2.7'))

    def test_backup_server_login_is_one_event(self):
        events = self.feed(
            ('proxmox-backup-proxy', 'pam_unix(proxmox-backup-auth:auth): authentication failure; logname= '
                                     'uid=0 euid=0 tty= ruser= rhost=::ffff:192.0.2.8  user=root'),
            ('proxmox-backup-proxy', 'authentication failure; rhost=[::ffff:192.0.2.8]:50422 user=admin@pbs '
                                     'msg=authentication failed - invalid credentials'),
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data['username'], 'admin@pbs')
        self.assertEqual(events[0].data['source_ip'], '192.0.2.8')
        self.assertEqual(events[0].data['service'], 'pbs')

    def test_ssh_wrong_password_is_one_event(self):
        events = self.feed(('sshd-session', SSH_PAM_LINE), ('sshd-session', SSH_FAILED_LINE))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data['username'], 'root')
        self.assertEqual(events[0].data['source_ip'], '192.0.2.10')
        self.assertEqual(events[0].data['service'], 'ssh')

    def test_ssh_invalid_user_is_one_event(self):
        events = self.feed(
            ('sshd-session', 'Invalid user t140nouser from 192.0.2.10 port 60822'),
            ('sshd-session', 'pam_unix(sshd:auth): check pass; user unknown'),
            ('sshd-session', 'pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 '
                             'tty=ssh ruser= rhost=192.0.2.10'),
            ('sshd-session', 'Failed password for invalid user t140nouser from 192.0.2.10 port 60822 ssh2'),
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data['username'], 't140nouser')

    def test_monitor_login_failure_is_one_event(self):
        events = self.feed(
            ('proxmenux-authproxmenux-auth', 'authentication failure; rhost=::ffff:192.0.2.40 user=admin'),
            ('AppRun', '2026-01-01 10:00:00,258 [WARNING] proxmenux-auth: authentication failure; '
                       'rhost=::ffff:192.0.2.40 user=admin'),
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data['service'], 'proxmenux')
        self.assertEqual(events[0].data['source_ip'], '192.0.2.40')

    def test_a_typed_user_name_cannot_hide_the_attempt(self):
        for typed in ('x[WARNING] proxmenux-auth: y', 'PAM 2 more authentication failures',
                      'pam_unix(sshd:auth)'):
            with self.subTest(typed=typed):
                events = self.feed(('proxmenux-authproxmenux-auth',
                                    f'authentication failure; rhost=192.0.2.40 user={typed}'))
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].data['service'], 'proxmenux')
                self.assertEqual(events[0].data['source_ip'], '192.0.2.40')

    def test_sshd_summary_of_earlier_attempts_is_not_another_attempt(self):
        events = self.feed(('sshd', 'PAM 2 more authentication failures; logname= uid=0 euid=0 tty=ssh '
                                    'ruser= rhost=192.0.2.10  user=root'))
        self.assertEqual(events, [])

    def test_an_invalid_api_ticket_is_not_a_login(self):
        events = self.feed(('pveproxy', 'authentication failure: 401 permission denied - invalid PVE ticket'))
        self.assertEqual(events, [])

    def test_other_pam_services_are_still_reported(self):
        events = self.feed(('login', 'pam_unix(login:auth): authentication failure; logname=LOGIN uid=0 '
                                     'euid=0 tty=/dev/pts/3 ruser= rhost=192.0.2.20  user=root'))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data['service'], 'login')
        self.assertEqual(events[0].data['source_ip'], '192.0.2.20')

    def test_the_same_attempt_again_is_not_dropped_by_the_journal_dedup(self):
        events = self.feed(('pvedaemon', PVE_ROOT_LINE), ('pvedaemon', PVE_ROOT_LINE))
        self.assertEqual(len(events), 2)

    def test_a_failed_su_is_one_event_from_its_terminal(self):
        events = self.feed(*SU_LINES)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].data['username'], events[0].data['source_ip'], events[0].data['service']),
                         ('root', 'local (/dev/pts/3)', 'su'))

    def test_a_failed_sudo_is_one_event_from_its_terminal(self):
        events = self.feed(*SUDO_LINES)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].data['username'], events[0].data['source_ip'], events[0].data['service']),
                         ('pedro', 'local (/dev/pts/5)', 'sudo'))

    def test_a_failed_console_login_is_one_event(self):
        events = self.feed(*CONSOLE_LINES)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].data['username'], events[0].data['source_ip'], events[0].data['service']),
                         ('root', 'local (/dev/tty1)', 'login'))

    def test_an_unknown_user_on_the_console_is_one_event(self):
        events = self.feed(
            ('login', 'pam_unix(login:auth): check pass; user unknown'),
            ('login', 'pam_unix(login:auth): authentication failure; logname=LOGIN uid=0 euid=0 '
                      'tty=/dev/tty1 ruser= rhost='),
            ('login', "FAILED LOGIN (1) on '/dev/tty1' FOR 'UNKNOWN', Authentication failure"),
        )
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].data['username'], events[0].data['source_ip']),
                         ('unknown', 'local (/dev/tty1)'))

    def test_a_local_failure_without_terminal_is_local(self):
        events = self.feed(('polkit-agent-helper-1', 'pam_unix(polkit-1:auth): authentication failure; '
                                                     'logname= uid=1000 euid=0 tty= ruser=pedro rhost=  user=pedro'))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data['source_ip'], 'local')

    def test_the_console_summary_of_earlier_attempts_is_not_another_attempt(self):
        events = self.feed(('login', 'PAM 2 more authentication failures; logname=LOGIN uid=0 euid=0 '
                                     'tty=/dev/tty1 ruser= rhost=  user=root'))
        self.assertEqual(events, [])

    def test_a_loopback_failure_the_monitor_did_not_cause_is_reported(self):
        pve_auth._attempts.append(('other@pve', float('inf')))
        events = self.feed(('pvedaemon', PVE_ROOT_LINE))
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].data['username'], events[0].data['source_ip']), ('root@pam', '127.0.0.1'))


class LoginCount(unittest.TestCase):
    def setUp(self):
        from health_fixture_modules import load_health_modules
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.module, _, _ = load_health_modules(directory.name)
        self.monitor = self.module.health_monitor

    def check_count(self, lines, count):
        with mock.patch.object(self.monitor, '_check_certificates', return_value=None), \
                mock.patch.object(self.monitor, '_check_fail2ban_bans', return_value={}), \
                mock.patch.object(self.module.subprocess, 'run') as run, \
                mock.patch.object(pve_auth, 'take_sign_in_attempt') as consume:
            run.return_value.returncode = 0
            run.return_value.stdout = '\n'.join(lines)
            for _ in range(2):  # Fresh query and cached result.
                check = self.monitor._check_security()['checks']['login_attempts']
                self.assertEqual(check['count'], count)
                self.assertEqual(check['status'], 'WARNING' if count > 50 else 'OK')
            consume.assert_not_called()
            run.assert_called_once()
            command = run.call_args.args[0]
            self.assertIn('keyboard-interactive/pam', command[command.index('-g') + 1])

    def test_pve_repeats_count_once_each_not_once_per_line(self):
        self.check_count([PVE_PAM_LINE, PVE_ROOT_LINE] * 57 + [
            'authentication failure: 401 permission denied - invalid PVE ticket'] * 2, 57)

    def test_threshold_and_loopback_without_live_state(self):
        self.check_count([PVE_PAM_LINE, PVE_ROOT_LINE] * 50, 50)

    def test_ssh_and_console(self):
        self.check_count([SSH_PAM_LINE, 'Invalid user example from 192.0.2.10',
                          SSH_FAILED_LINE, SSH_FAILED_LINE.replace('password', 'keyboard-interactive/pam'),
                          'PAM 2 more authentication failures; rhost=192.0.2.10 user=root',
                          SU_LINES[0][1]], 3)


class MonitorSignInLines(unittest.TestCase):
    """The Monitor's sign-in through the local API, without its route."""

    def setUp(self):
        forget_sign_in_attempts(self)
        self.queue = Queue()
        self.watcher = notification_events.JournalWatcher(self.queue)

    def test_proxmox_line_of_a_monitor_sign_in_is_not_a_second_notice(self):
        with mock.patch.object(pve_auth, '_request', return_value=(401, None)):
            with self.assertRaises(pve_auth.PVEAuthError):
                pve_auth.login('root', 'wrong', 'pam')
        self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'pvedaemon', 'MESSAGE': PVE_ROOT_LINE})
        self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'proxmenux-auth', 'MESSAGE':
                                     'authentication failure; rhost=::ffff:192.0.2.40 '
                                     f'user={pve_auth.userid("root", "pam")}'})
        event = self.queue.get_nowait()
        self.assertTrue(self.queue.empty())
        self.assertEqual((event.data['username'], event.data['source_ip']), ('root@pam', '192.0.2.40'))

    def test_the_same_on_a_backup_server(self):
        with mock.patch.object(pve_auth, '_request', return_value=(401, None)):
            with self.assertRaises(pve_auth.PVEAuthError):
                pve_auth.login('admin@pbs', 'wrong', None)
        self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'proxmox-backup-proxy', 'MESSAGE':
                                     'authentication failure; rhost=[::ffff:127.0.0.1]:50422 user=admin@pbs '
                                     'msg=authentication failed - invalid credentials'})
        self.assertTrue(self.queue.empty())


@unittest.skipIf(Flask is None, 'Flask is not installed')
class MonitorSignIn(unittest.TestCase):
    """A Proxmox account refused on the Monitor: Proxmox and the Monitor both log it."""

    def setUp(self):
        forget_sign_in_attempts(self)
        self.queue = Queue()
        self.watcher = notification_events.JournalWatcher(self.queue)
        with mock.patch.object(logging, 'FileHandler', QuietHandler), \
                mock.patch.object(logging.handlers, 'SysLogHandler', QuietHandler):
            spec = importlib.util.spec_from_file_location('auth_fail_routes', SCRIPTS_DIR / 'flask_auth_routes.py')
            self.routes = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.routes)
        for patcher in (
            mock.patch.object(self.routes, '_pve_enabled', return_value=True),
            mock.patch.object(self.routes.access_log, 'record'),
            mock.patch.object(pve_auth, '_request', side_effect=self.proxmox_refuses),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        app = Flask(__name__)
        app.register_blueprint(self.routes.auth_bp)
        self.client = app.test_client()

    def proxmox_refuses(self, method, path, data=None, **_kwargs):
        user = data['username']
        self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'pvedaemon', 'MESSAGE':
                                     f'authentication failure; rhost=::ffff:127.0.0.1 user={user} '
                                     f'msg=Authentication failure'})
        return 401, None

    def sign_in(self, json):
        with self.assertLogs('proxmenux-auth', 'WARNING') as logged:
            answer = self.client.post('/api/auth/pve/login', json=json,
                                      environ_base={'REMOTE_ADDR': '192.0.2.40'})
        self.assertEqual(answer.status_code, 401)
        for record in logged.records:
            self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'proxmenux-auth', 'MESSAGE': record.getMessage()})
        events = []
        while not self.queue.empty():
            events.append(self.queue.get_nowait())
        return [event for event in events if event.event_type == 'auth_fail']

    def test_one_notice_with_the_browser_address_and_user_at_realm(self):
        events = self.sign_in({'username': 'root', 'password': 'wrong', 'realm': 'pam'})
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].data['username'], events[0].data['source_ip'], events[0].data['service']),
                         ('root@pam', '192.0.2.40', 'proxmenux'))
        self.assertEqual(pve_auth._attempts, [])

    def test_a_wrong_second_factor_is_one_notice(self):
        events = self.sign_in({'username': 'tfa@pve', 'code': '000000',
                               'challenge': 'PVE:!tfa!{"totp"%3Atrue}:6AF78F9D::sig'})
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].data['username'], events[0].data['source_ip']), ('tfa@pve', '192.0.2.40'))

    def test_each_attempt_is_dropped_once(self):
        self.sign_in({'username': 'root', 'password': 'wrong', 'realm': 'pam'})
        self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'pvedaemon', 'MESSAGE': PVE_ROOT_LINE})
        event = self.queue.get_nowait()
        self.assertEqual((event.data['username'], event.data['source_ip']), ('root@pam', '127.0.0.1'))

    def test_a_granted_sign_in_leaves_nothing_behind(self):
        with mock.patch.object(pve_auth, '_request', return_value=(200, {'ticket': None})):
            with self.assertRaises(pve_auth.PVEAuthError):
                pve_auth.login('root', 'right', 'pam')
        self.assertEqual(pve_auth._attempts, [])
        self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'pvedaemon', 'MESSAGE': PVE_ROOT_LINE})
        self.assertEqual(self.queue.qsize(), 1)

    def test_the_mark_lasts_a_minute(self):
        with mock.patch.object(pve_auth.time, 'monotonic', return_value=1000.0):
            with self.assertRaises(pve_auth.PVEAuthError):
                pve_auth.login('root', 'wrong', 'pam')
        self.queue.queue.clear()
        with mock.patch.object(pve_auth.time, 'monotonic', return_value=1000.0 + pve_auth.ATTEMPT_TTL + 1):
            self.watcher._process_entry({'SYSLOG_IDENTIFIER': 'pvedaemon', 'MESSAGE': PVE_ROOT_LINE})
        self.assertEqual(self.queue.qsize(), 1)


class ChannelRateLimit(unittest.TestCase):
    """The per-channel limit of 30 messages a minute never drops a failed login."""

    def send_burst(self, event_type, count=40):
        channel = notification_channels.GotifyChannel('https://gotify.example.invalid', 'token')
        with mock.patch.object(channel, '_http_request', return_value=(200, '')) as post:
            results = [channel.send('t', 'b', 'WARNING', {'_event_type': event_type}) for _ in range(count)]
        return post.call_count, results

    def test_forty_failed_logins_in_a_minute_are_forty_sends(self):
        sent, results = self.send_burst('auth_fail')
        self.assertEqual(sent, 40)
        self.assertTrue(all(result['success'] for result in results))

    def test_other_events_keep_the_limit(self):
        sent, results = self.send_burst('ip_block')
        self.assertEqual(sent, 30)
        self.assertEqual(sum(1 for result in results if result.get('rate_limited')), 10)

    def test_every_channel_hands_the_event_to_the_limit(self):
        channels = [
            notification_channels.TelegramChannel('123:abc', '42', rich_format=False),
            notification_channels.GotifyChannel('https://gotify.example.invalid', 'token'),
            notification_channels.PushoverChannel('u' * 30, 'a' * 30),
            notification_channels.DiscordChannel('https://discord.example.invalid/api/webhooks/1/x'),
            notification_channels.EmailChannel({'host': 'smtp.example.invalid', 'to': 'a@example.invalid'}),
            notification_channels.AppriseChannel('json://example.invalid'),
        ]
        for channel in channels:
            with self.subTest(channel=type(channel).__name__), \
                    mock.patch.object(type(channel), 'validate_config', return_value=(True, '')), \
                    mock.patch.object(channel, '_send_with_retry',
                                      return_value={'success': True, 'error': None}) as limited:
                channel.send('t', 'b', 'WARNING', {'_event_type': 'auth_fail'})
                self.assertEqual(limited.call_args.args[1]['_event_type'], 'auth_fail')


class Delivery(unittest.TestCase):
    """From the journal line to the channel, with every guard in the way."""

    def setUp(self):
        forget_sign_in_attempts(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.db_path = Path(temp_dir.name) / 'health_monitor.db'
        conn = sqlite3.connect(str(self.db_path))
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('CREATE TABLE notification_last_sent (fingerprint TEXT PRIMARY KEY, '
                     'last_sent_ts INTEGER NOT NULL, count INTEGER DEFAULT 1)')
        conn.execute('CREATE TABLE notification_history (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                     'event_type TEXT NOT NULL, channel TEXT NOT NULL, title TEXT, message TEXT, '
                     'severity TEXT, sent_at TEXT NOT NULL, success INTEGER DEFAULT 1, '
                     'error_message TEXT, source TEXT DEFAULT \'server\')')
        conn.commit()
        conn.close()
        self.clock = Clock()
        for patcher in (
            mock.patch.object(notification_manager, 'DB_PATH', self.db_path),
            mock.patch.object(notification_manager, 'enrich_context_for_ai', return_value=''),
            mock.patch.object(notification_manager, '_format_with_ai_bounded', return_value=None),
            mock.patch('time.time', self.clock),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.channel = RecordingChannel()
        self.manager = notification_manager.NotificationManager()
        self.manager._enabled = True
        self.manager._config = {'email.enabled': 'true', 'email.rich_format': 'false', 'ai_enabled': 'false'}
        self.manager._channels = {'email': self.channel}
        self.queue = Queue()
        self.watcher = notification_events.JournalWatcher(self.queue)

    def attempt(self, after=0):
        self.clock.now += after
        self.watcher._process_entry({'MESSAGE': PVE_PAM_LINE, 'SYSLOG_IDENTIFIER': 'IPCC.xs'})
        self.watcher._process_entry({'MESSAGE': PVE_ROOT_LINE, 'SYSLOG_IDENTIFIER': 'pvedaemon'})
        while True:
            try:
                self.manager._process_event(self.queue.get_nowait())
            except Empty:
                return

    def test_shows_user_at_realm_and_source(self):
        self.attempt()
        self.assertEqual(len(self.channel.sent), 1)
        body = self.channel.sent[0][1]
        self.assertIn('root@pam', body)
        self.assertIn('127.0.0.1', body)

    def test_twenty_seconds_apart_are_two_notifications(self):
        self.attempt()
        self.attempt(after=20)
        self.assertEqual(len(self.channel.sent), 2)

    def test_an_hour_apart_are_two_notifications(self):
        self.attempt()
        self.attempt(after=3600)
        self.assertEqual(len(self.channel.sent), 2)

    def test_ten_attempts_in_thirty_seconds_are_ten_notifications_at_once(self):
        for _ in range(10):
            self.attempt(after=3)
        self.assertEqual(len(self.channel.sent), 10)
        self.clock.now += 3600
        self.assertEqual(self.manager._aggregator.flush_expired(), [])

    def test_a_persisted_cooldown_does_not_block_it(self):
        self.watcher._process_entry({'MESSAGE': PVE_ROOT_LINE, 'SYSLOG_IDENTIFIER': 'pvedaemon'})
        event = self.queue.get_nowait()
        conn = sqlite3.connect(str(self.db_path))
        conn.execute('INSERT INTO notification_last_sent VALUES (?, ?, 1)',
                     (event.fingerprint, int(self.clock.now)))
        conn.commit()
        conn.close()
        self.manager._load_cooldowns_from_db()
        self.assertIn(event.fingerprint, self.manager._cooldowns)
        self.manager._process_event(event)
        self.assertEqual(len(self.channel.sent), 1)

    def test_the_security_rate_limit_does_not_drop_it(self):
        while self.manager._group_limiter.allow('security'):
            pass
        before = self.manager._group_limiter.get_stats()['security']
        self.attempt()
        self.assertEqual(len(self.channel.sent), 1)
        self.assertEqual(self.manager._group_limiter.get_stats()['security'], before)

    def test_forty_attempts_in_a_minute_reach_a_real_channel(self):
        channel = notification_channels.GotifyChannel('https://gotify.example.invalid', 'token')
        self.manager._channels = {'gotify': channel}
        self.manager._config = {'gotify.enabled': 'true', 'gotify.rich_format': 'false', 'ai_enabled': 'false'}
        with mock.patch.object(channel, '_http_request', return_value=(200, '')) as post:
            for _ in range(40):
                self.attempt(after=1)
        self.assertEqual(post.call_count, 40)

    def test_other_events_keep_their_cooldown_dedup_and_grouping(self):
        def ban(ip):
            return NotificationEvent('ip_block', 'WARNING', {'hostname': 'pve', 'source_ip': ip,
                                                             'jail': 'sshd', 'failures': '5'},
                                     entity='user', entity_id=ip)
        self.manager._dispatch_event(ban('192.0.2.30'))
        self.clock.now += 3600
        self.manager._dispatch_event(ban('192.0.2.30'))
        self.assertEqual(len(self.channel.sent), 1)

        aggregator = notification_manager.BurstAggregator()
        self.assertIsNotNone(aggregator.ingest(ban('192.0.2.31')))
        self.assertIsNone(aggregator.ingest(ban('192.0.2.32')))

        self.watcher._emit('ip_block', 'WARNING', {'hostname': 'pve', 'source_ip': '192.0.2.33'},
                           entity='user', entity_id='192.0.2.33')
        self.watcher._emit('ip_block', 'WARNING', {'hostname': 'pve', 'source_ip': '192.0.2.33'},
                           entity='user', entity_id='192.0.2.33')
        self.assertEqual(self.queue.qsize(), 1)


if __name__ == '__main__':
    unittest.main()
