"""Refresh the package lists of the host on demand, then count its updates.

Proxmox refreshes the lists once a day; this runs `apt-get update` when the
user asks for it, in the background, one at a time. Nothing is installed.
"""
import fcntl
import os
import signal
import stat
import subprocess
import threading
import time
import uuid

import apt_plan

TIMEOUT = 180
JOB_TTL = 3600
RETRY_AFTER = 10
HOST_UPDATE_LOCK = '/run/proxmenux-host-update.lock'
# apt and dpkg hold POSIX record locks on these while they work.
PACKAGE_LOCKS = ('/var/lib/dpkg/lock-frontend', '/var/lib/dpkg/lock', '/var/lib/apt/lists/lock')
COMMAND = ['apt-get', 'update']
ENV = {'DEBIAN_FRONTEND': 'noninteractive', 'APT_LISTCHANGES_FRONTEND': 'none', 'LC_ALL': 'C', 'LANG': 'C'}

_lock = threading.Lock()
_jobs = {}
_refreshing = threading.Event()


class Running(Exception):
    """A refresh started from the Monitor is still running."""


class Busy(Exception):
    """Another package operation holds apt or dpkg."""


def _record_lock_free(path):
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _take_host_update_lock():
    """Hold the lock of host updates, so none starts while the lists refresh."""
    try:
        fd = os.open(HOST_UPDATE_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    except OSError:
        raise Busy() from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Busy()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, Busy):
        os.close(fd)
        raise Busy() from None
    if not all(_record_lock_free(path) for path in PACKAGE_LOCKS):
        os.close(fd)
        raise Busy()
    return fd


def running():
    """Whether a refresh holds the package lists; host updates wait for it."""
    return _refreshing.is_set()


def failure(returncode, output):
    """A short reason when `apt-get update` did not refresh every list, else None."""
    lines = [line.strip() for line in (output or '').splitlines()]
    if any('Could not get lock' in line for line in lines):
        return 'Package lists are locked by another operation'
    for line in lines:
        if line.startswith(('W: ', 'E: ')) and 'Failed to fetch' in line:
            return _short('Some repositories could not be reached: ' + line[3:])
    for line in lines:
        if line.startswith(('W: ', 'E: ')) and 'Some index files failed to download' in line:
            return 'Some repositories could not be reached'
    if returncode != 0:
        errors = [line[3:] for line in lines if line.startswith('E: ')]
        return _short(errors[0]) if errors else f'apt-get update failed (exit {returncode})'
    return None


def _short(text, limit=300):
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _stop(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        process.communicate(timeout=5)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _refresh():
    env = dict(os.environ, **ENV)
    try:
        process = subprocess.Popen(COMMAND, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, env=env, start_new_session=True,
                                   close_fds=True)
    except OSError:
        return 'apt-get could not be started'
    try:
        output, _ = process.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        _stop(process)
        return 'The repositories did not answer in time'
    return failure(process.returncode, output)


def _count():
    result = apt_plan.dry_run()
    if result.returncode != 0:
        raise RuntimeError('The pending updates could not be counted')
    return apt_plan.parse(result.stdout)


def _release(lock_fd):
    _refreshing.clear()
    try:
        os.close(lock_fd)
    except OSError:
        pass


def run(job_id, on_refresh=None, lock_fd=None):
    error = None
    packages = None
    try:
        error = _refresh()
    except Exception:
        error = 'The package lists could not be refreshed'
    finally:
        if lock_fd is not None:
            _release(lock_fd)
    # Even a partial refresh may have changed the lists: count again.
    try:
        apt_plan.invalidate()
        packages = _count()
        if on_refresh is not None:
            on_refresh(packages)
    except Exception as exc:
        packages = None
        if not error:
            error = str(exc) if isinstance(exc, RuntimeError) else 'The pending updates could not be counted'
    with _lock:
        job = _jobs[job_id]
        if error:
            job.update(state='failed', error=error)
        else:
            job.update(state='done', error=None, count=len(packages), packages=packages)


def start(on_refresh=None):
    """Start one refresh; raises Running or Busy instead of a second one."""
    now = time.monotonic()
    with _lock:
        for key in list(_jobs):
            if _jobs[key]['state'] != 'running' and now - _jobs[key]['created'] >= JOB_TTL:
                del _jobs[key]
        if any(job['state'] == 'running' for job in _jobs.values()):
            raise Running()
        lock_fd = _take_host_update_lock()
        # Set before looking at host updates: either side then sees the other.
        _refreshing.set()
        try:
            if _host_update_active():
                raise Busy()
            job_id = uuid.uuid4().hex
            _jobs[job_id] = dict(state='running', error=None, created=now)
            try:
                threading.Thread(target=run, args=(job_id, on_refresh, lock_fd), daemon=True).start()
            except BaseException:
                _jobs.pop(job_id, None)
                raise
        except BaseException:
            _release(lock_fd)
            raise
        return job_id


def _host_update_active():
    import host_update_jobs
    return host_update_jobs.active()


def get(job_id):
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return None
        return {key: value for key, value in job.items() if key != 'created'}
