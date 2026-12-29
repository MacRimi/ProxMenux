"""Journal reads and counts for the system log viewer. Entries whose message contains
one of the given texts are left out by journalctl itself, so a flood of one
message does not fill the entries the viewer loads."""
import collections
from contextlib import closing
import json
import re
import subprocess
import tempfile
import threading

MAX_EXCLUSIONS = 20
MAX_LENGTH = 200


def range_days(value):
    """Use the same bounded range for the viewer rows and cards."""
    try:
        return max(1, min(int(value), 90))
    except (TypeError, ValueError):
        return 1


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
    def text(key):
        value = entry.get(key, '')
        return value if isinstance(value, str) else ''

    unit = text('_SYSTEMD_UNIT')
    return {
        'service': text('SYSLOG_IDENTIFIER') or unit or default_service,
        'unit': unit,
        'message': text('MESSAGE'),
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


def _journal_lines(command, timeout):
    """Stop the reader even if journalctl stalls or the consumer fails."""
    # Keep diagnostics out of both the JSON stream and the last N rows.
    # An anonymous file cannot fill up a pipe while we consume stdout.
    with tempfile.TemporaryFile() as diagnostics, subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=diagnostics, text=True) as process:
        timer = threading.Timer(timeout, process.kill)
        timer.daemon = True
        timer.start()
        try:
            seen = False
            for line in process.stdout:
                if line.strip():
                    seen = True
                    yield line
            status = process.wait()
            # With --grep, no matching entry gives status 1 and no output.
            # Don't include the user's filter or diagnostics in errors.
            if status and not (status == 1 and not seen and not diagnostics.tell() and "--grep" in command):
                raise subprocess.CalledProcessError(status, "journalctl")
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def newest_lines(command, limit, timeout=120):
    """The last `limit` lines a journalctl command writes. journalctl returns
    nothing when --grep is combined with --since and -n or -r (systemd 257),
    and reading newest first cannot stop at a date on a journal whose order
    is not by time, so the range is read forward and only the last lines are
    kept."""
    return list(collections.deque(_journal_lines(command, timeout), maxlen=limit))


def count_entries(command, timeout=120):
    """Count complete journal records in one pass without retaining messages.
    A journal of several GB takes more than a minute; the rows do not wait."""
    total = errors = warnings = 0
    with closing(_journal_lines(command, timeout)) as lines:
        for line in lines:
            entry = json.loads(line)
            if not isinstance(entry, dict):
                raise ValueError("Invalid journal entry")
            priority = str(entry.get("PRIORITY", "6"))
            total += 1
            if priority in ("0", "1", "2", "3"):
                errors += 1
            elif priority == "4":
                warnings += 1
    return dict(total=total, errors=errors, warnings=warnings, info=total - errors - warnings)
