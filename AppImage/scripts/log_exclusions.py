"""Exclusions of the system log viewer (#781): entries whose message contains
one of the given texts are left out by journalctl itself, so a flood of one
message does not fill the entries the viewer loads."""
import collections
import re
import subprocess
import threading

MAX_EXCLUSIONS = 20
MAX_LENGTH = 200


def texts(values):
    """The exclusions asked for: literal texts, without repeats or control
    characters, within the limits."""
    result = []
    for value in values or []:
        text = str(value).strip()[:MAX_LENGTH]
        if text and text.casefold() not in {t.casefold() for t in result} \
                and not any(ord(c) < 32 or ord(c) == 127 for c in text):
            result.append(text)
    return result[:MAX_EXCLUSIONS]


def journal_fields(entry, default_service='system'):
    """Text shared by the System Logs and Notifications views."""
    # journalctl JSON represents repeated and binary fields as arrays and
    # oversized fields as null. Never guess a service from a list of values.
    def text(key, fallback=''):
        value = entry.get(key, '')
        return value if isinstance(value, str) else fallback

    unit = text('_SYSTEMD_UNIT')
    return {
        'service': text('SYSLOG_IDENTIFIER') or unit or default_service,
        'unit': unit,
        'message': text('MESSAGE', '…'),
        'pid': text('_PID'),
        'hostname': text('_HOSTNAME'),
    }


def grep_arguments(values):
    """journalctl arguments that keep only the entries whose message contains
    none of the texts, ignoring case. Empty when there is nothing to exclude."""
    wanted = texts(values)
    if not wanted:
        return []
    pattern = '(?s)^(?!.*(?:' + '|'.join(re.escape(text) for text in wanted) + '))'
    return ['--case-sensitive=false', '--grep', pattern]


def newest_lines(command, limit, timeout=120):
    """The last `limit` lines a journalctl command writes. journalctl returns
    nothing when --grep is combined with --since and -n or -r (systemd 257),
    and reading newest first cannot stop at a date on a journal whose order
    is not by time, so the range is read forward and only the last lines are
    kept."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    timer = threading.Timer(timeout, process.kill)
    timer.daemon = True
    timer.start()
    try:
        lines = collections.deque((line for line in process.stdout if line.strip()), maxlen=limit)
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
    return list(lines)
