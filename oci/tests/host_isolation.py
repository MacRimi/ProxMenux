"""Every host path the OCI engine reads, writes or removes, pointed at a
temporary folder: a test run as root on a Proxmox host never reaches the
state of its guests. A test patches its own layout after this one."""
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ('src', 'remote')]

import oci_compose_jobs as compose_jobs  # noqa: E402
import oci_console  # noqa: E402
import oci_extra_network as extra_network  # noqa: E402
import oci_image_cache as image_cache  # noqa: E402
import oci_instances as instances  # noqa: E402
import oci_operation_notice as operation_notice  # noqa: E402
import oci_remove  # noqa: E402
import oci_runtime_settings as runtime_settings  # noqa: E402
import oci_stack_public_routes as public_routes  # noqa: E402
import oci_usb_passthrough as usb_passthrough  # noqa: E402
from proxmenux_oci import detached  # noqa: E402


def isolate(test):
    """Patch the host paths for the duration of the test; returns the folder."""
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    base = Path(folder.name)
    pve, run = base / 'etc/pve', base / 'run'
    lxc, nodes = pve / 'lxc', pve / 'nodes'
    host_monitor = (pve / 'proxmenux/host-monitor', lxc / 'proxmenux-host-monitor')
    targets = [
        (oci_remove, 'CLUSTER_NODES', nodes),
        (oci_remove, 'SNIPPETS', base / 'var/lib/vz/snippets'),
        (oci_remove, 'MONITOR_APPS', base / 'etc/proxmenux/apps'),
        (oci_remove, 'CLUSTER_RECORDS', pve / 'priv/proxmenux/oci'),
        (oci_remove, 'HOST_MONITOR_INCLUDES', host_monitor),
        (oci_remove, 'STACK_CONTRACTS', pve / 'priv'),
        (oci_remove, 'SYS_NET', base / 'sys/class/net'),
        (public_routes, 'DIRECTORY', pve / 'priv/proxmenux-stack-public-routes'),
        (public_routes, 'CONFIGS', lxc),
        (oci_console, 'LOG_DIR', base / 'var/log/proxmenux/oci'),
        (oci_console, 'LOGROTATE', base / 'etc/logrotate.d/proxmenux-oci'),
        (usb_passthrough, 'RULES', base / 'etc/udev/rules.d'),
        (usb_passthrough, 'RUN_DIR', run),
        (usb_passthrough, 'CONF_DIR', lxc),
        (usb_passthrough, 'VM_CONF_DIR', pve / 'qemu-server'),
        (runtime_settings, 'CLUSTER_DIR', pve / 'proxmenux'),
        (runtime_settings, 'HOST_MONITOR_INCLUDES', host_monitor),
        (runtime_settings, 'legacy_include_path', lambda vmid: lxc / f'{int(vmid)}.proxmenux-sysctls'),
        (runtime_settings, 'seccomp_path', lambda vmid: lxc / f'{int(vmid)}.proxmenux-seccomp'),
        (runtime_settings, 'LOCAL_CONFIGS', lxc),
        (runtime_settings, 'GUEST_CONFIGS', nodes),
        (runtime_settings, 'PVE_LOCKS', run / 'lock/lxc'),
        (extra_network, 'SYS_NET', base / 'sys/class/net'),
        (extra_network, 'GUESTS', nodes),
        (extra_network, 'ALLOCATION_LOCK', run / 'lock/proxmenux-private-network.lock'),
        (instances, 'ROOT', base / 'usr/local/share/proxmenux/oci/instances'),
        (instances, 'PVE', pve),
        (instances, 'WATCHDOG_STARTS', run / 'proxmenux/oci-watchdog-starts'),
        (instances, 'guest_exists', lambda vmid: any(nodes.glob(f'*/lxc/{vmid}.conf'))
         or any(nodes.glob(f'*/qemu-server/{vmid}.conf'))),
        (operation_notice, 'MARKERS', run / 'proxmenux/oci-operations'),
        (operation_notice, 'INSTANCES', base / 'usr/local/share/proxmenux/oci/instances'),
        (operation_notice, 'TOKEN', run / 'proxmenux/monitor-internal.token'),
        (compose_jobs, 'STATE_ROOT', base / 'var/lib/proxmenux/oci/jobs'),
        (compose_jobs, 'INSTANCE_ROOT', base / 'usr/local/share/proxmenux/oci/instances'),
        (image_cache, 'STAGING', base / 'var/tmp'),
        (detached, 'LOGS', base / 'var/log/proxmenux/oci/operations'),
    ]
    for target, name, value in targets:
        patcher = patch.object(target, name, value)
        patcher.start()
        test.addCleanup(patcher.stop)
    return base
