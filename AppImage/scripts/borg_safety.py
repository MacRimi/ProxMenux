"""What a Borg destination may hold before it reaches borg and ssh.

borg splits BORG_RSH into the ssh command line, passes the user and host of an
ssh repository to ssh as its own argument, and reads a repository that begins
with a dash as one of its options. Every value is checked when it is saved, and
the key is quoted where it is used, so a value can never turn into an option."""
import os
import re
import shlex

# What would make a value an option (a leading dash) or break it apart
# (blanks, control characters, the '|' of borg-targets.txt) is refused; the
# rest is the user's: ssh_config aliases, IPv6, any other character in a key
# name. A key path takes no blanks either: a runner of an earlier release
# still splits it.
_USER = re.compile(r'[^\s\x00-\x1f\x7f:/|\[\]-][^\s\x00-\x1f\x7f:/|\[\]]{0,254}')
_HOST = re.compile(r'[^\s\x00-\x1f\x7f:/@|\[\]-][^\s\x00-\x1f\x7f:/@|\[\]]{0,252}|\[[0-9A-Fa-f:.]{2,45}\]')
_KEY = re.compile(r'/[^\s\x00-\x1f\x7f|]{1,4095}')
_UNSAFE = re.compile(r'[|\x00-\x1f\x7f]')
# The user runs to the last '@' before the host, as ssh reads it.
_SCP = re.compile(r'(?:([^:/\[\]]+)@)?(\[[^\]]*\]|[^:@\[\]]*):(.*)', re.S)


def user_problem(user):
    return None if _USER.fullmatch(user or '') else 'invalid SSH user'


def host_problem(host):
    return None if _HOST.fullmatch(host or '') else 'invalid SSH host'


def path_problem(path):
    if not path or _UNSAFE.search(path):
        return 'invalid repository path'
    return None


def key_problem(key):
    """An SSH key is an absolute path of plain characters, or none."""
    if not key:
        return None
    return None if _KEY.fullmatch(key) and '/../' not in key + '/' else 'invalid SSH key path'


def repo_problem(repo):
    """None for an absolute path, ssh://[user@]host[:port]/path or
    [user@]host:path; otherwise why the repository is refused."""
    if not repo or _UNSAFE.search(repo):
        return 'invalid repository'
    if repo.startswith('/'):
        return None
    if repo.startswith('ssh://'):
        authority, slash, path = repo[len('ssh://'):].partition('/')
        if not slash or path_problem(path):
            return 'an ssh:// repository needs a path'
        user, at, address = authority.rpartition('@')
        if at and user_problem(user):
            return user_problem(user)
        if address.startswith('['):
            host, bracket, rest = address.partition(']')
            host += bracket
            port = rest[1:] if rest.startswith(':') else None
            if rest and port is None:
                return 'invalid SSH host'
        else:
            host, colon, port = address.partition(':')
            port = port if colon else None
        if host_problem(host):
            return host_problem(host)
        if port is not None and not (port.isdigit() and 1 <= int(port) <= 65535):
            return 'invalid SSH port'
        return None
    # scp style: [user@]host:path, the host of IPv6 in brackets
    match = _SCP.fullmatch(repo)
    if not match or path_problem(match.group(3)):
        return 'the repository must be an absolute path or an ssh:// address'
    if match.group(1) is not None and user_problem(match.group(1)):
        return user_problem(match.group(1))
    return host_problem(match.group(2))


KEY_DIR = '/root/.ssh'
# Files ssh and sshd read from that directory: a key written there would
# replace their configuration.
_SSH_FILES = {'config', 'rc', 'environment', 'known_hosts', 'known_hosts2', 'known_hosts.old',
              'authorized_keys', 'authorized_keys2'}


def new_key_problem(path, key_dir=KEY_DIR):
    """A key is generated only inside the SSH directory of root, under a
    name ssh does not read for anything else."""
    problem = key_problem(path)
    if problem or not path:
        return problem or 'invalid SSH key path'
    parent = os.path.realpath(os.path.dirname(path))
    if parent != key_dir and not parent.startswith(key_dir + '/'):
        return f'new SSH keys are created in {key_dir}'
    name = os.path.basename(path)
    if not name or name in _SSH_FILES or name.endswith('.pub') or name.startswith('.'):
        return 'this name is used by ssh for another file'
    return None


def usable_repo(repo):
    """A saved repository borg must never read as an option."""
    return bool(repo) and not repo.startswith('-') and not _UNSAFE.search(repo)


def rsh(key):
    """BORG_RSH for a key: borg splits it as a shell would, so the key stays
    one argument whatever it holds."""
    return (f'ssh -i {shlex.quote(key)} -o IdentitiesOnly=yes '
            '-o StrictHostKeyChecking=accept-new')
