"""Read-only reboot evidence, independent of APT pending-update caches."""
import os
import copy
from pathlib import Path
import re
import subprocess

_RELEASE = re.compile(r"^(\d+)\.(\d+)\.(\d+)-(\d+)-pve$")
_PACKAGE = re.compile(r"^(?:proxmox|pve)-kernel-(\d+\.\d+\.\d+-\d+-pve)(?:-signed)?(?::[a-z0-9]+)?$")
PROC_VERSION = Path('/proc/version')
# Build version a Debian-packaged kernel reports after its '#<n>' build tag.
_DEBIAN_BUILD = re.compile(r"#\S+.*\bDebian (\d[^\s()]*)")
# Debian release names: upstream version, optional ABI number, flavour suffix
# (6.12.48+deb13-amd64, 6.1.0-25-amd64, 6.18.65+rpt-rpi-v8).
_DEBIAN_RELEASE = re.compile(r"^\d+(?:\.\d+)*(?:-\d+)?([+-].*)$")
_TRANSITIONAL = ('unpacked', 'half-configured', 'half-installed', 'triggers-awaited', 'triggers-pending')


def _without_epoch(version):
    return version.split(':', 1)[1] if ':' in version else version


def _dpkg_newer(candidate, current):
    proc = subprocess.run(['dpkg', '--compare-versions', candidate, 'gt', current],
                          capture_output=True, text=True, timeout=5)
    if proc.returncode not in (0, 1):
        raise ValueError('dpkg could not compare versions')
    return proc.returncode == 0


def _debian_reboot_status(running, result):
    """Kernels packaged as linux-image-<release> (Debian, Raspberry Pi OS...).

    A reboot is needed when the package of the running release was upgraded
    in place, or when a newer package of the same flavour is installed.
    """
    try:
        build = _DEBIAN_BUILD.search(PROC_VERSION.read_text())
    except OSError:
        return result
    if not build:
        return dict(result, state="not_applicable")
    running_version = build.group(1)
    proc = subprocess.run(
        ['dpkg-query', '-W', '-f=${db:Status-Status}\t${binary:Package}\t${Version}\n', 'linux-image-*'],
        capture_output=True, text=True, timeout=5)
    if proc.returncode not in (0, 1):
        return result
    packages = {}
    for line in proc.stdout.splitlines():
        fields = line.split('\t')
        if len(fields) != 3:
            return result
        state, package, version = fields
        package = package.split(':', 1)[0]
        if state in _TRANSITIONAL:
            return dict(result, reason="partial_kernel")
        if state == 'installed' and package.startswith('linux-image-'):
            packages[package[len('linux-image-'):]] = version
    installed_version = packages.get(running)
    if installed_version is not None and \
            _without_epoch(installed_version) != _without_epoch(running_version):
        # Same release name, new package revision: the versions tell them apart.
        return dict(result, state="required", reason="kernel",
                    running_kernel=f"{running} ({_without_epoch(running_version)})",
                    installed_kernel=f"{running} ({_without_epoch(installed_version)})")
    flavour = _DEBIAN_RELEASE.fullmatch(running)
    newest = None
    same_flavour = False
    if flavour:
        for release, version in packages.items():
            other = _DEBIAN_RELEASE.fullmatch(release)
            if release == running or not other or other.group(1) != flavour.group(1):
                continue
            same_flavour = True
            # Without the running package (removed after an upgrade) the
            # build version of the running kernel is the reference.
            if _dpkg_newer(version, newest[1] if newest else installed_version or running_version):
                newest = (release, version)
    if newest:
        return dict(result, state="required", reason="kernel", installed_kernel=newest[0])
    if installed_version is None and not same_flavour:
        return dict(result, state="not_applicable")
    return dict(result, state="current")


def _release_tuple(version):
    """Numeric comparison key for a PVE release string."""
    return tuple(map(int, _RELEASE.fullmatch(version).groups()))


def _marker_kernel_versions():
    """Kernel versions listed in /run/reboot-required.pkgs, or None when the
    marker cannot be attributed only to kernel packages (keep the warning)."""
    try:
        lines = Path('/run/reboot-required.pkgs').read_text(errors='replace').splitlines()
    except OSError:
        return None
    versions = []
    for line in lines:
        entry = line.strip()
        if not entry:
            continue
        match = _PACKAGE.fullmatch(entry)
        if not match:
            return None
        versions.append(match.group(1))
    return versions or None


def proxmenux_changes():
    """What ProxMenux changed that waits for the next boot, as it wrote it next
    to the Debian marker ("ProxMenux: log2ram")."""
    try:
        lines = Path('/run/reboot-required.pkgs').read_text(errors='replace').splitlines()
    except OSError:
        return []
    changes = [line.split(':', 1)[1].strip() for line in lines if line.startswith('ProxMenux:')]
    return [change for change in changes if change]


def reboot_status():
    """No package refresh, installation, mount or bootloader operation."""
    try:
        running = os.uname().release
    except OSError:
        return dict(state="unknown", running_kernel=None, installed_kernel=None)
    result = dict(state="unknown", running_kernel=running, installed_kernel=None)
    if not isinstance(running, str) or not re.fullmatch(r'\d+\.\d+[A-Za-z0-9_.+\-]*', running):
        return result
    marker_present = False
    try:
        if Path('/run/reboot-required').exists():
            marker_present = True
            changes = proxmenux_changes()
            if changes:
                return dict(result, state="required", reason="marker", changes=changes)
            marker_kernels = _marker_kernel_versions()
            running_match = _RELEASE.fullmatch(running)
            if marker_kernels is None or running_match is None:
                return dict(result, state="required", reason="marker")
            newest_marker = max(marker_kernels, key=_release_tuple)
            if _release_tuple(newest_marker) > tuple(map(int, running_match.groups())):
                return dict(result, state="required", reason="marker",
                            installed_kernel=newest_marker)
            # A kernel-only marker for a kernel that is not newer than the
            # running one is stale, e.g. an update of an older branch. Let the
            # installed-vs-running check below decide.
    except OSError:
        return result
    # With the marker there, a doubt keeps the reboot it asks for.
    undecided = dict(result, state="required", reason="marker") if marker_present else result
    partial = undecided if marker_present else dict(result, reason="partial_kernel")
    match = _RELEASE.fullmatch(running)
    if not match:
        if running.endswith('-pve'):
            return result
        try:
            return _debian_reboot_status(running, result)
        except (OSError, subprocess.SubprocessError, ValueError):
            return result
    try:
        proc = subprocess.run(
            ['dpkg-query', '-W', '-f=${db:Status-Status}\t${binary:Package}\n'],
            capture_output=True, text=True, timeout=5)
        if proc.returncode != 0 or not proc.stdout.strip():
            return undecided
        installed = []
        valid_states = {'installed', 'config-files', 'not-installed', 'unpacked',
                        'half-configured', 'half-installed', 'triggers-awaited', 'triggers-pending'}
        for line in proc.stdout.splitlines():
            fields = line.split('\t')
            if len(fields) != 2 or fields[0] not in valid_states:
                return undecided
            state, package = fields
            kernel = _PACKAGE.fullmatch(package)
            if kernel:
                if state in _TRANSITIONAL:
                    return partial
                if state == 'installed':
                    installed.append(kernel.group(1))
        if not installed:
            return undecided
        newest = max(installed, key=lambda v: tuple(map(int, _RELEASE.fullmatch(v).groups())))
        newer = tuple(map(int, _RELEASE.fullmatch(newest).groups())) > tuple(map(int, match.groups()))
        return dict(result, state="required" if newer else "current", installed_kernel=newest,
                    reason="kernel" if newer else None)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return undecided


def with_reboot_status(updates, reboot):
    """Copy, never rewrite a cached package result or hide its existing error."""
    if reboot['state'] == 'not_applicable':
        return updates
    result = dict(updates or dict(status='UNKNOWN', count=None, checks={}))
    result['checks'] = dict(result.get('checks') or {})
    # Keep the package result separate so a later reboot-only overlay can
    # clear its own INFO/UNKNOWN without hiding a package-check failure.
    base_status = result.get('package_status', result.get('status', 'UNKNOWN'))
    if result.get('all_dismissed'):
        base_status = 'OK'
    result['package_status'] = base_status
    result['status'] = base_status
    required = reboot['state'] == 'required'
    unknown = reboot['state'] == 'unknown'
    result['reboot_required'] = True if required else None if unknown else False
    result['reboot_state'] = dict(reboot)
    if required and reboot.get('installed_kernel'):
        detail = f"Reboot required: running {reboot['running_kernel']}; installed {reboot['installed_kernel']}"
    elif required and reboot.get('changes'):
        detail = f"Reboot required by ProxMenux changes: {', '.join(reboot['changes'])}"
    elif required:
        detail = 'Reboot required by the operating system'
    elif unknown and reboot.get('reason') == 'partial_kernel':
        detail = 'A kernel package is not fully installed; run dpkg --configure -a'
    else:
        detail = 'Could not determine whether a reboot is required' if unknown else 'No reboot required'
    result['checks']['reboot_required'] = dict(status='INFO' if required else 'UNKNOWN' if unknown else 'OK',
                                               detail=detail, error_key='reboot_required')
    if result.get('status') == 'OK' and (required or unknown):
        result['status'] = 'INFO' if required else 'UNKNOWN'
    return result


def refresh_health_reboot(snapshot):
    """Refresh only reboot evidence on an immutable, dated health snapshot.

    Never runs the full health check, APT, persistence writes or lifecycle
    commands. Other categories and the audit timestamp retain their age.
    """
    result = copy.deepcopy(snapshot)
    details = result.get('details')
    if not isinstance(details, dict) or not isinstance(details.get('updates'), dict):
        raise ValueError('Health snapshot has no updates result')
    details['updates'] = with_reboot_status(details['updates'], reboot_status())
    if details['updates']['status'] == snapshot['details']['updates']['status']:
        return result
    issues = {status: [] for status in ('CRITICAL', 'WARNING', 'UNKNOWN', 'INFO')}
    for key, block in details.items():
        if not isinstance(block, dict):
            continue
        status = block.get('status', 'UNKNOWN')
        if status in issues:
            label = key.replace('_', ' ').capitalize()
            reason = block.get('reason')
            if key == 'updates' and not reason:
                # Reuse the existing localized reboot detail contract rather
                # than introducing an untranslated, context-free "Updates".
                issues[status].append(block['checks']['reboot_required']['detail'])
            else:
                issues[status].append(f'{label}: {reason}' if reason else label)
    result['overall'] = ('CRITICAL' if issues['CRITICAL'] else 'WARNING'
                         if issues['WARNING'] or issues['UNKNOWN'] else 'OK')
    primary = next((values for values in issues.values() if values), [])
    result['summary'] = '; '.join(primary) if primary else 'All systems operational'
    return result
