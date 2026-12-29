"""Journal reads and counts for the system log viewer. Entries whose message contains
one of the given texts are left out by journalctl itself, so a flood of one
message does not fill the entries the viewer loads."""
import collections
from contextlib import contextmanager
import json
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


def grep_arguments(values):
    """journalctl arguments that keep only the entries whose message contains
    none of the texts, ignoring case. Empty when there is nothing to exclude."""
    wanted = texts(values)
    if not wanted:
        return []
    pattern = '(?s)^(?!.*(?:' + '|'.join(re.escape(text) for text in wanted) + '))'
    return ['--case-sensitive=false', '--grep', pattern]


@contextmanager
def _journal(command, timeout, stderr):
    """Stop the reader even if journalctl stalls or the consumer fails."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr, text=True)
    timer = threading.Timer(timeout, process.kill)
    timer.daemon = True
    timer.start()
    try:
        yield process
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()


def newest_lines(command, limit, timeout=120):
    """The last `limit` lines a journalctl command writes. journalctl returns
    nothing when --grep is combined with --since and -n or -r (systemd 257),
    and reading newest first cannot stop at a date on a journal whose order
    is not by time, so the range is read forward and only the last lines are
    kept."""
    with _journal(command, timeout, subprocess.DEVNULL) as process:
        return list(collections.deque((line for line in process.stdout if line.strip()), maxlen=limit))


def count_entries(command, timeout=30):
    """Count complete journal records in one pass without retaining messages."""
    total = errors = warnings = 0
    with _journal(command, timeout, subprocess.STDOUT) as process:
        for line in process.stdout:
            if not line.strip():
                continue
            entry = json.loads(line)
            if not isinstance(entry, dict):
                raise ValueError("Invalid journal entry")
            priority = str(entry.get("PRIORITY", "6"))
            total += 1
            if priority in ("0", "1", "2", "3"):
                errors += 1
            elif priority == "4":
                warnings += 1
        status = process.wait()
    # journalctl --grep returns 1 for an empty match. An interrupted read
    # must never present the counts accumulated so far as the entire range.
    if status and not (status == 1 and not total and "--grep" in command):
        raise subprocess.CalledProcessError(status, command)
    return dict(total=total, errors=errors, warnings=warnings, info=total - errors - warnings)
