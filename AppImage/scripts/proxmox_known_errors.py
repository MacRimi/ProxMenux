#!/usr/bin/env python3
"""
Database of known Proxmox/Linux errors with causes, solutions, and severity levels.

This provides the AI with accurate, pre-verified information about common errors,
reducing hallucinations and ensuring consistent, helpful responses.

Each entry includes:
- pattern: regex pattern to match against error messages/logs
- cause: brief explanation of what causes this error
- cause_detailed: more comprehensive explanation for detailed mode
- severity: info, warning, critical
- solution: brief actionable solution
- solution_detailed: step-by-step solution for detailed mode
- url: optional documentation link
"""

import re
import subprocess
from typing import Optional, Dict, Any, List


PVE_CONFIG = '/etc/pve'


def _oom_guest(path: str) -> Dict[str, str]:
    """The VM or CT a memory cgroup belongs to, with its name."""
    match = re.search(r'/(?:(lxc)/(\d+)|qemu\.slice/(\d+)\.scope)(?=/|$)', path or '')
    if not match:
        return {'guest_type': '', 'guest_id': '', 'guest': ''}
    guest_type, folder = ('CT', 'lxc') if match.group(1) else ('VM', 'qemu-server')
    guest_id = match.group(2) or match.group(3)
    name = ''
    try:
        with open(f'{PVE_CONFIG}/{folder}/{guest_id}.conf', encoding='utf-8', errors='replace') as conf:
            for line in conf:
                if line.startswith('['):
                    break
                if line.startswith(('hostname:', 'name:')):
                    name = line.split(':', 1)[1].strip()
                    break
    except OSError:
        pass
    return {'guest_type': guest_type, 'guest_id': guest_id,
            'guest': f'{guest_type} {guest_id}' + (f' ({name})' if name else '')}


# Above this a limit means "no limit".
_OOM_NO_LIMIT_KIB = 1 << 50
OOM_KILLED_RE = re.compile(r'Out of memory(?: \([^)\n]*\))?:\s+Killed process', re.IGNORECASE)
OOM_START_RE = re.compile(r'invoked oom-killer|oom-kill:constraint=', re.IGNORECASE)
OOM_REPORT_RE = re.compile(r'invoked oom-killer', re.IGNORECASE)
# The report ends without killing anything.
OOM_NO_KILL_RE = re.compile(
    r'OOM victim .* is already exiting|Out of memory and no killable processes', re.IGNORECASE)
# The kernel then kills every other process of the same cgroup.
OOM_GROUP_RE = re.compile(r'going to be killed due to memory\.oom\.group', re.IGNORECASE)


def analyze_oom_event(text: str) -> Optional[Dict[str, Any]]:
    """Extract the scope and victim from a complete Linux OOM block.

    The process on the ``invoked oom-killer`` line is only the allocation
    trigger.  The authoritative scope is carried by ``constraint`` and
    ``oom_memcg``; the actual victim is carried by ``Killed process``.
    ``task_memcg`` only tells where the victim was running.  ``guest_limit``
    says whether the limit is the one of the guest or one set inside it.
    """
    killed = OOM_KILLED_RE.search(text or '')
    if not killed and not re.search(
        r'invoked oom-killer|oom-kill:|memory cgroup out of memory', text or '', re.IGNORECASE
    ):
        return None

    result: Dict[str, Any] = {
        'scope': 'unknown',
        'constraint': '',
        'cgroup_path': '',
        'ctid': '',
        'guest_type': '',
        'guest_id': '',
        'guest': '',
        'guest_limit': '',
        'invoker': '',
        'victim_process': '',
        'victim_pid': '',
        'victim_rss_kib': None,
        'memory_usage_kib': None,
        'memory_limit_kib': None,
        'swap_usage_kib': None,
        'swap_limit_kib': None,
    }

    constraint = re.search(r'constraint=([A-Z0-9_]+)', text, re.IGNORECASE)
    if constraint:
        result['constraint'] = constraint.group(1).upper()

    cgroup = re.search(r'oom_memcg=([^,\s]+)', text, re.IGNORECASE)
    if not cgroup:
        cgroup = re.search(r'Memory cgroup stats for\s+([^:\s]+)', text, re.IGNORECASE)
    if cgroup:
        result['cgroup_path'] = cgroup.group(1)
    task = re.search(r'task_memcg=([^,\s]+)', text, re.IGNORECASE)
    running_in = _oom_guest(task.group(1) if task else '')

    if cgroup or result['constraint'] == 'CONSTRAINT_MEMCG' or re.search(
        r'memory cgroup out of memory', text, re.IGNORECASE
    ):
        result['scope'] = 'memory_cgroup'
        result.update(_oom_guest(result['cgroup_path']))
        if result['guest']:
            own = re.search(r'/(?:lxc/\d+(?:/ns)?|qemu\.slice/\d+\.scope)/?$', result['cgroup_path'])
            result['guest_limit'] = 'own' if own else 'inner'
            if result['guest_type'] == 'CT':
                result['scope'], result['ctid'] = 'lxc', result['guest_id']
        else:
            result.update(running_in)
    elif result['constraint'] or killed:
        # A cpuset or a memory policy leaves the rest of the host memory free.
        result['scope'] = 'host' if result['constraint'] in ('', 'CONSTRAINT_NONE') else 'restricted'
        result.update(running_in)

    invoker = re.search(r'([^\n]+?)\s+invoked oom-killer', text, re.IGNORECASE)
    if invoker:
        result['invoker'] = re.sub(r'^.*\bkernel:\s+', '', invoker.group(1)).strip()

    victim = re.search(r'Killed process\s+(\d+)\s+\((.+?)\)(?=[\s,]|$)([^\n]*)', text, re.IGNORECASE)
    if victim:
        result['victim_pid'] = victim.group(1)
        result['victim_process'] = victim.group(2)
        resident = re.findall(r'(?:anon|file|shmem)-rss:(\d+)kB', victim.group(3))
        if resident:
            result['victim_rss_kib'] = sum(map(int, resident))

    memory = re.search(
        r'memory:\s+usage\s+(\d+)kB,\s+limit\s+(\d+)kB', text, re.IGNORECASE
    )
    if memory:
        result['memory_usage_kib'] = int(memory.group(1))
        result['memory_limit_kib'] = int(memory.group(2))

    swap = re.search(
        r'swap:\s+usage\s+(\d+)kB,\s+limit\s+(\d+)kB', text, re.IGNORECASE
    )
    if swap:
        result['swap_usage_kib'] = int(swap.group(1))
        result['swap_limit_kib'] = int(swap.group(2))

    return result


def analyze_oom_events(text: str) -> List[Dict[str, Any]]:
    """One analysis for each process the kernel killed in this log."""
    events: List[Dict[str, Any]] = []
    block: List[str] = []
    unfinished = ''
    group = False
    for line in (text or '').splitlines():
        if OOM_START_RE.search(line):
            group = False
            if OOM_REPORT_RE.search(line):
                unfinished, block = '\n'.join(block), []
        elif OOM_GROUP_RE.search(line):
            group = True
        block.append(line)
        if OOM_KILLED_RE.search(line):
            analysis = None if group else analyze_oom_event('\n'.join(block))
            if analysis:
                events.append(analysis)
            block = []
        elif OOM_NO_KILL_RE.search(line):
            unfinished, block = '\n'.join(block), []
    if not events:
        analysis = analyze_oom_event('\n'.join(block)) or analyze_oom_event(unfinished)
        if analysis:
            events.append(analysis)
    return events


def oom_event_id(analysis: Dict[str, Any]) -> str:
    """The same kill has the same identity in the Health Monitor and in its alert."""
    where = analysis.get('guest_id') or analysis.get('cgroup_path') or 'unknown'
    return f"oom_event_{analysis.get('scope')}_{where}_{analysis.get('victim_process') or 'unknown'}"


def _has_oom(text: str) -> bool:
    return bool(OOM_START_RE.search(text or '') or OOM_KILLED_RE.search(text or ''))


def oom_evidence(filtered_log, run=subprocess.run):
    """The kernel lines an OOM analysis reads. The lines that name the memory
    cgroup (oom-kill:, Memory cgroup stats, memory: usage) are informational,
    so a warning-filtered log leaves them out and the container is lost; when
    the filtered log shows an OOM, the kernel log of the same window is read
    at every priority."""
    if not _has_oom(filtered_log):
        return filtered_log
    try:
        result = run(['journalctl', '-k', '-b', '0', '--since', '5 minutes ago', '--no-pager'],
                     capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return filtered_log
    if result.returncode != 0 or not _has_oom(result.stdout):
        return filtered_log
    return result.stdout


# The wording of an OOM diagnosis. Translations live under
# runtime.notifications.outOfMemory in the message catalogs.
OOM_TEXT = {
    'guest': '{guest} ran out of memory: the kernel killed "{process}"',
    'guestLimit': 'A memory limit inside {guest} was reached: the kernel killed "{process}"',
    'host': 'The host ran out of memory: the kernel killed "{process}"',
    'hostGuest': 'The host ran out of memory: the kernel killed "{process}" in {guest}',
    'hostVm': 'The host ran out of memory: the kernel killed {guest}',
    'unit': '{unit} reached its memory limit: the kernel killed "{process}"',
    'group': 'A memory limit was reached: the kernel killed "{process}"',
    'unknown': 'Memory ran out while "{process}" was requesting it',
    'memory': 'Memory: {used} of {limit}',
    'swap': 'Swap: {used} of {limit}',
    'process': 'Memory used by "{process}" (PID {pid}): {used}',
}
_OOM_FIELDS = {'guest': '(?:CT|VM) .+', 'used': r'[\d.]+ [MG]iB', 'limit': r'[\d.]+ [MG]iB', 'pid': r'\d+'}


def _oom_line_pattern(template: str):
    parts = re.split(r'\{(\w+)\}', template)
    return re.compile(''.join(
        f'(?P<{part}>{_OOM_FIELDS.get(part, ".+")})' if index % 2 else re.escape(part)
        for index, part in enumerate(parts)))


_OOM_PATTERNS = {key: _oom_line_pattern(template) for key, template in OOM_TEXT.items()}


def localize_oom_text(text: str, message) -> str:
    """Translate the lines format_oom_diagnosis wrote. ``message(key, **values)``
    returns the text of a key, or '' to keep the line as it is."""
    lines = []
    for line in str(text).split('\n'):
        for key, pattern in _OOM_PATTERNS.items():
            match = pattern.fullmatch(line)
            if match:
                line = message(key, **match.groupdict()) or line
                break
        lines.append(line)
    return '\n'.join(lines)


def _oom_size(kib: int) -> str:
    return f'{kib / 1048576:.1f} GiB' if kib >= 1048576 else f'{kib / 1024:.0f} MiB'


def _oom_unit(analysis: Dict[str, Any]) -> str:
    """The systemd unit whose memory limit was reached, when it is no guest."""
    return '' if analysis.get('guest_limit') else (analysis.get('cgroup_path') or '').rstrip('/').rsplit('/', 1)[-1]


def oom_victim(analysis: Dict[str, Any]) -> str:
    """What the kernel killed, for a title: a VM, or a process and where it ran."""
    guest = analysis.get('guest')
    process = analysis.get('victim_process') or guest or analysis.get('invoker') or 'unknown'
    if guest and (process == guest or analysis.get('guest_type') == 'VM' and process == 'kvm'):
        return guest
    place = guest or _oom_unit(analysis)
    return f'{process} — {place}' if place else process


def format_oom_diagnosis(analysis: Optional[Dict[str, Any]]) -> str:
    """Say what ran out of memory, what was killed and how much it used."""
    if not analysis:
        return ''

    process, guest = analysis.get('victim_process'), analysis.get('guest')
    unit, victim = _oom_unit(analysis), process
    if not process:
        key, process = 'unknown', analysis.get('invoker') or 'unknown'
    elif analysis.get('scope') == 'host':
        key = 'host' if not guest else 'hostVm' if oom_victim(analysis) == guest else 'hostGuest'
    elif analysis.get('guest_limit'):
        key = 'guestLimit' if analysis['guest_limit'] == 'inner' else 'guest'
    else:
        key = 'unit' if unit else 'group'
        victim = oom_victim(analysis) if guest else process
    lines = [OOM_TEXT[key].format(guest=guest, process=victim or process, unit=unit)]

    for key in ('memory', 'swap'):
        used, limit = analysis.get(f'{key}_usage_kib'), analysis.get(f'{key}_limit_kib')
        if used is not None and limit and limit < _OOM_NO_LIMIT_KIB:
            lines.append(OOM_TEXT[key].format(used=_oom_size(used), limit=_oom_size(limit)))
    if analysis.get('victim_rss_kib'):
        lines.append(OOM_TEXT['process'].format(
            process=process, pid=analysis.get('victim_pid'), used=_oom_size(analysis['victim_rss_kib'])))
    return '\n'.join(lines)


# Known error patterns with causes and solutions
PROXMOX_KNOWN_ERRORS: List[Dict[str, Any]] = [
    # ==================== SUBSCRIPTION/LICENSE ====================
    {
        "pattern": r"no valid subscription|subscription.*invalid|not subscribed",
        "cause": "Proxmox enterprise repository requires paid subscription",
        "cause_detailed": "Proxmox VE uses a subscription model for enterprise features. Without a valid subscription key, access to the enterprise repository is denied. This is normal for home/lab users.",
        "severity": "info",
        "solution": "Use no-subscription repository or purchase subscription",
        "solution_detailed": "For home/lab use: Switch to the no-subscription repository by editing /etc/apt/sources.list.d/pve-enterprise.list. For production: Purchase a subscription at proxmox.com/pricing",
        "url": "https://pve.proxmox.com/wiki/Package_Repositories",
        "category": "updates"
    },
    
    # ==================== CLUSTER/COROSYNC ====================
    {
        "pattern": r"quorum.*lost|lost.*quorum|not.*quorate",
        "cause": "Cluster lost majority of voting nodes",
        "cause_detailed": "Corosync cluster requires more than 50% of configured votes to maintain quorum. When quorum is lost, the cluster becomes read-only to prevent split-brain scenarios.",
        "severity": "critical",
        "solution": "Check network connectivity between nodes; ensure majority of nodes are online",
        "solution_detailed": "1. Verify network connectivity: ping all cluster nodes\n2. Check corosync status: systemctl status corosync\n3. View cluster status: pvecm status\n4. If nodes are unreachable, check firewall rules (ports 5405-5412 UDP)\n5. For emergency single-node operation: pvecm expected 1",
        "url": "https://pve.proxmox.com/wiki/Cluster_Manager",
        "category": "cluster"
    },
    {
        "pattern": r"corosync.*qdevice.*error|qdevice.*connection.*failed|qdevice.*not.*connected",
        "cause": "QDevice helper node is unreachable",
        "cause_detailed": "The Corosync QDevice provides an additional vote for 2-node clusters. When it cannot connect, the cluster may lose quorum if one node fails.",
        "severity": "warning",
        "solution": "Check QDevice server connectivity and corosync-qnetd service",
        "solution_detailed": "1. Verify QDevice server is running: systemctl status corosync-qnetd (on QDevice host)\n2. Check connectivity: nc -zv <qdevice-ip> 5403\n3. Restart qdevice: systemctl restart corosync-qdevice\n4. Check certificates: corosync-qdevice-net-certutil -s",
        "url": "https://pve.proxmox.com/wiki/Cluster_Manager#_corosync_external_vote_support",
        "category": "cluster"
    },
    {
        "pattern": r"corosync.*retransmit|corosync.*token.*timeout|ring.*mark.*faulty",
        "cause": "Network latency or packet loss between cluster nodes",
        "cause_detailed": "Corosync uses multicast/unicast for cluster communication. High latency, packet loss, or network congestion causes token timeouts and retransmissions, potentially leading to node eviction.",
        "severity": "warning",
        "solution": "Check network quality between nodes; consider increasing token timeout",
        "solution_detailed": "1. Test network latency: ping -c 100 <other-node>\n2. Check for packet loss between nodes\n3. Verify MTU settings match on all interfaces\n4. Increase token timeout in /etc/pve/corosync.conf if needed (default 1000ms)\n5. Check switch/router for congestion",
        "category": "cluster"
    },
    
    # ==================== DISK/STORAGE ====================
    {
        "pattern": r"SMART.*FAILED|smart.*failed.*health|Pre-fail|Old_age.*FAILING",
        "cause": "Disk SMART health check failed - disk is failing",
        "cause_detailed": "SMART (Self-Monitoring, Analysis and Reporting Technology) detected critical disk health issues. The disk is likely failing and data loss is imminent.",
        "severity": "critical",
        "solution": "IMMEDIATELY backup data and replace disk",
        "solution_detailed": "1. URGENT: Backup all data from this disk immediately\n2. Check SMART details: smartctl -a /dev/sdX\n3. Note the failing attributes (Reallocated_Sector_Ct, Current_Pending_Sector, etc.)\n4. Plan disk replacement\n5. If in RAID/ZFS: initiate disk replacement procedure",
        "category": "disks"
    },
    {
        "pattern": r"Reallocated_Sector_Ct.*threshold|reallocated.*sectors?.*exceeded",
        "cause": "Disk has excessive bad sectors being remapped",
        "cause_detailed": "The disk firmware has remapped multiple bad sectors to spare areas. While the disk is still functioning, this indicates physical degradation and eventual failure.",
        "severity": "warning",
        "solution": "Monitor closely and plan disk replacement",
        "solution_detailed": "1. Check current value: smartctl -A /dev/sdX | grep Reallocated\n2. If value is increasing, plan immediate replacement\n3. Backup important data\n4. Run extended SMART test: smartctl -t long /dev/sdX",
        "category": "disks"
    },
    {
        "pattern": r"\bata\d.*\berror\b|\bATA\b.*bus.*error|Emask.*0x|DRDY.*ERR|\bUNC\b.*error",
        "cause": "ATA communication error with disk",
        "cause_detailed": "The SATA/ATA controller encountered communication errors with the disk. This can indicate cable issues, controller problems, or disk failure.",
        "severity": "warning",
        "solution": "Check SATA cables and connections; verify disk health with smartctl",
        "solution_detailed": "1. Check SMART health: smartctl -H /dev/sdX\n2. Inspect and reseat SATA cables\n3. Try different SATA port\n4. Check dmesg for pattern of errors\n5. If errors persist, disk may be failing",
        "category": "disks"
    },
    {
        "pattern": r"I/O.*error|blk_update_request.*error|Buffer I/O error",
        "cause": "Disk I/O operation failed",
        "cause_detailed": "The kernel failed to read or write data to the disk. This can be caused by disk failure, cable issues, or filesystem corruption.",
        "severity": "critical",
        "solution": "Check disk health and connections immediately",
        "solution_detailed": "1. Check SMART status: smartctl -H /dev/sdX\n2. Check dmesg for related errors: dmesg | grep -i error\n3. Verify disk is still accessible: lsblk\n4. If ZFS: check pool status with zpool status\n5. Consider filesystem check if safe to unmount",
        "category": "disks"
    },
    {
        "pattern": r"zfs.*pool.*DEGRADED|pool.*is.*degraded",
        "cause": "ZFS pool has reduced redundancy",
        "cause_detailed": "One or more devices in the ZFS pool are unavailable or experiencing errors. The pool is still functional but without full redundancy.",
        "severity": "warning",
        "solution": "Identify failed device with 'zpool status' and replace",
        "solution_detailed": "1. Check pool status: zpool status <pool>\n2. Identify the DEGRADED or UNAVAIL device\n3. If device is present but erroring: zpool scrub <pool>\n4. To replace: zpool replace <pool> <old-device> <new-device>\n5. Monitor resilver progress: zpool status",
        "category": "storage"
    },
    {
        "pattern": r"zfs.*pool.*FAULTED|pool.*is.*faulted",
        "cause": "ZFS pool is inaccessible",
        "cause_detailed": "The ZFS pool has lost too many devices and cannot maintain data integrity. Data may be inaccessible.",
        "severity": "critical",
        "solution": "Check failed devices; may need data recovery",
        "solution_detailed": "1. Check status: zpool status <pool>\n2. Identify all failed devices\n3. Attempt to online devices: zpool online <pool> <device>\n4. If drives are physically present, try zpool clear <pool>\n5. May require data recovery if multiple drives failed",
        "category": "storage"
    },
    
    # ==================== CEPH ====================
    {
        "pattern": r"ceph.*OSD.*down|osd\.\d+.*down|ceph.*osd.*failed",
        "cause": "Ceph OSD daemon is not running",
        "cause_detailed": "A Ceph Object Storage Daemon (OSD) has stopped or crashed. This reduces storage redundancy and may trigger data rebalancing.",
        "severity": "warning",
        "solution": "Check disk health and restart OSD service",
        "solution_detailed": "1. Check OSD status: ceph osd tree\n2. View OSD logs: journalctl -u ceph-osd@<id>\n3. Check underlying disk: smartctl -H /dev/sdX\n4. Restart OSD: systemctl start ceph-osd@<id>\n5. If OSD keeps crashing, check for disk failure",
        "category": "storage"
    },
    {
        "pattern": r"ceph.*health.*WARN|HEALTH_WARN",
        "cause": "Ceph cluster has warnings",
        "cause_detailed": "Ceph detected issues that don't prevent operation but should be addressed. Common causes: degraded PGs, clock skew, full OSDs.",
        "severity": "warning",
        "solution": "Run 'ceph health detail' for specific issues",
        "solution_detailed": "1. Get details: ceph health detail\n2. Common fixes:\n   - Degraded PGs: wait for recovery or add capacity\n   - Clock skew: sync NTP on all nodes\n   - Full OSDs: add storage or delete data\n3. Check: ceph status",
        "category": "storage"
    },
    {
        "pattern": r"ceph.*health.*ERR|HEALTH_ERR",
        "cause": "Ceph cluster has critical errors",
        "cause_detailed": "Ceph has detected critical issues that may affect data availability or integrity. Immediate attention required.",
        "severity": "critical",
        "solution": "Run 'ceph health detail' and address errors immediately",
        "solution_detailed": "1. Get details: ceph health detail\n2. Check OSD status: ceph osd tree\n3. Check MON status: ceph mon stat\n4. View PG status: ceph pg stat\n5. Address each error shown in health detail",
        "category": "storage"
    },
    
    # ==================== VM/CT ERRORS ====================
    {
        "pattern": r"TASK ERROR.*failed to get exclusive lock|lock.*timeout|couldn't acquire lock",
        "cause": "Resource is locked by another operation",
        "cause_detailed": "Another task is currently holding a lock on this VM/CT. This prevents concurrent modifications that could cause corruption.",
        "severity": "info",
        "solution": "Wait for other task to complete or check for stuck tasks",
        "solution_detailed": "1. Check running tasks: cat /var/log/pve/tasks/active\n2. Wait for task completion\n3. If task is stuck (>1h), check process: ps aux | grep <vmid>\n4. As last resort, remove lock file: rm /var/lock/qemu-server/lock-<vmid>.conf",
        "category": "vms"
    },
    {
        "pattern": r"kvm.*not.*available|kvm.*disabled|hardware.*virtualization.*disabled",
        "cause": "KVM/hardware virtualization not available",
        "cause_detailed": "The CPU's hardware virtualization extensions (Intel VT-x or AMD-V) are either not supported, not enabled in BIOS, or blocked by another hypervisor.",
        "severity": "warning",
        "solution": "Enable VT-x/AMD-V in BIOS settings",
        "solution_detailed": "1. Reboot into BIOS/UEFI\n2. Find Virtualization settings (often in CPU or Advanced section)\n3. Enable Intel VT-x or AMD-V/SVM\n4. Save and reboot\n5. Verify: grep -E 'vmx|svm' /proc/cpuinfo",
        "category": "vms"
    },
    {
        "pattern": r"out of memory|OOM.*kill|cannot allocate memory|memory.*exhausted",
        "cause": "The kernel invoked the OOM killer under memory pressure",
        "cause_detailed": "Linux could not satisfy a memory allocation in the relevant host, cgroup, cpuset or NUMA scope. The process named as having invoked the OOM killer only triggered the allocation; it is not necessarily the largest consumer or the process that was killed. The complete OOM block is required to identify the scope, victim and likely cause.",
        "severity": "critical",
        "solution": "Inspect the complete OOM event and current host/cgroup memory before changing allocations",
        "solution_detailed": "1. Read the complete kernel OOM block, including 'Killed process', 'Mem-Info' and task rows\n2. Determine whether it was a host-wide or memory-cgroup OOM\n3. Review free -h, swap, CommitLimit/Committed_AS and active VM/LXC allocations\n4. On ZFS hosts, compare ARC size and c_max with the configured zfs_arc_max\n5. Adjust the confirmed consumer, ARC cap or workload only after identifying the exhausted scope",
        "category": "memory"
    },
    
    # ==================== FIREWALL ====================
    {
        "pattern": r"pve-firewall.*(module (ip6?_tables|ebtables) not found|(ip6?tables|ebtables)-restore.*(unable to|can't) initiali[sz]e|kernel doesn't support the ebtables)",
        "cause": "pve-firewall cannot apply its rules: the running kernel has no legacy iptables, ip6tables or ebtables support",
        "cause_detailed": "pve-firewall applies its rules through the iptables, ip6tables and ebtables alternatives. When an alternative points to its legacy variant and the running kernel does not ship the matching module (ip_tables, ip6_tables, ebtables), every update cycle fails and no firewall rule is applied.",
        "severity": "warning",
        "solution": "Switch the iptables, ip6tables and ebtables alternatives to their -nft variants with update-alternatives, or use the nftables firewall (proxmox-firewall with nftables: 1 in the host firewall options)",
        "solution_detailed": "1. Check the backends: update-alternatives --display iptables (and ip6tables, ebtables)\n2. Either install proxmox-firewall and set 'nftables: 1' in the host firewall options\n3. Or switch every alternative to its nftables variant: update-alternatives --set iptables /usr/sbin/iptables-nft, update-alternatives --set ip6tables /usr/sbin/ip6tables-nft and update-alternatives --set ebtables /usr/sbin/ebtables-nft\n4. Restart the firewall service and check: journalctl -u pve-firewall -n 20",
        "url": "https://pve.proxmox.com/wiki/Firewall#pve_firewall_nft",
        "category": "logs"
    },

    # ==================== NETWORK ====================
    {
        "pattern": r"bond.*slave.*link.*down|bond.*no.*active.*slave",
        "cause": "Network bond lost a slave interface",
        "cause_detailed": "One or more physical interfaces in a network bond have lost link. Depending on bond mode, this may reduce bandwidth or affect failover.",
        "severity": "warning",
        "solution": "Check physical cable connections and switch ports",
        "solution_detailed": "1. Check bond status: cat /proc/net/bonding/bond0\n2. Identify down slave interface\n3. Check physical cable connection\n4. Check switch port status and errors\n5. Verify interface: ethtool <slave-iface>",
        "category": "network"
    },
    {
        "pattern": r"link.*not.*ready|carrier.*lost|link.*down|NIC.*Link.*Down",
        "cause": "Network interface lost link",
        "cause_detailed": "The physical or virtual network interface has lost its connection. This could be a cable issue, switch problem, or driver issue.",
        "severity": "warning",
        "solution": "Check cable, switch port, and interface status",
        "solution_detailed": "1. Check interface: ip link show <iface>\n2. Check cable connection\n3. Check switch port LEDs\n4. Try: ip link set <iface> down && ip link set <iface> up\n5. Check driver: ethtool -i <iface>",
        "category": "network"
    },
    {
        "pattern": r"bridge.*STP.*blocked|spanning.*tree.*blocked",
        "cause": "Spanning Tree Protocol blocked a port",
        "cause_detailed": "STP detected a potential network loop and blocked a bridge port to prevent broadcast storms. This is normal behavior but may indicate network topology issues.",
        "severity": "info",
        "solution": "Review network topology; this may be expected behavior",
        "solution_detailed": "1. Check bridge status: brctl show\n2. View STP state: brctl showstp <bridge>\n3. If unexpected, review network topology for loops\n4. Consider disabling STP if network is simple: brctl stp <bridge> off",
        "category": "network"
    },
    
    # ==================== SERVICES ====================
    {
        "pattern": r"pvedaemon.*failed|pveproxy.*failed|pvestatd.*failed",
        "cause": "Critical Proxmox service failed",
        "cause_detailed": "One of the core Proxmox daemons has crashed or failed to start. This may affect web GUI access or API functionality.",
        "severity": "critical",
        "solution": "Restart the failed service; check logs for cause",
        "solution_detailed": "1. Check status: systemctl status <service>\n2. View logs: journalctl -u <service> -n 50\n3. Restart: systemctl restart <service>\n4. If persistent, check: /var/log/pveproxy/access.log",
        "category": "pve_services"
    },
    {
        "pattern": r"failed to start.*service|service.*start.*failed|service.*activation.*failed",
        "cause": "System service failed to start",
        "cause_detailed": "A systemd service unit failed during startup. This could be due to configuration errors, missing dependencies, or resource issues.",
        "severity": "warning",
        "solution": "Check service logs with journalctl -u <service>",
        "solution_detailed": "1. Check status: systemctl status <service>\n2. View logs: journalctl -xeu <service>\n3. Check config: systemctl cat <service>\n4. Verify dependencies: systemctl list-dependencies <service>\n5. Try restart: systemctl restart <service>",
        "category": "services"
    },
    
    # ==================== BACKUP ====================
    {
        "pattern": r"backup.*failed|vzdump.*error|backup.*job.*failed",
        "cause": "Backup job failed",
        "cause_detailed": "A scheduled or manual backup operation failed. Common causes: storage full, VM locked, network issues for remote storage.",
        "severity": "warning",
        "solution": "Check backup storage space and VM status",
        "solution_detailed": "1. Check backup log in Datacenter > Backup\n2. Verify storage space: df -h\n3. Check if VM is locked: qm list or pct list\n4. Verify backup storage is accessible\n5. Try manual backup to identify specific error",
        "category": "backups"
    },
    
    # ==================== CERTIFICATES ====================
    {
        "pattern": r"certificate.*expired|SSL.*certificate.*expired|cert.*expir",
        "cause": "SSL/TLS certificate has expired",
        "cause_detailed": "An SSL certificate used for secure communication has passed its expiration date. This may cause connection failures or security warnings.",
        "severity": "warning",
        "solution": "Renew the certificate using pvenode cert set or Let's Encrypt",
        "solution_detailed": "1. Check certificate: pvenode cert info\n2. For self-signed renewal: pvecm updatecerts\n3. For Let's Encrypt: pvenode acme cert order\n4. Restart pveproxy after renewal: systemctl restart pveproxy",
        "url": "https://pve.proxmox.com/wiki/Certificate_Management",
        "category": "security"
    },
    
    # ==================== HARDWARE/TEMPERATURE ====================
    {
        "pattern": r"temperature.*critical|thermal.*critical|CPU.*overheating|temp.*above.*threshold",
        "cause": "Component temperature critical",
        "cause_detailed": "A hardware component (CPU, disk, etc.) has reached a dangerous temperature. Sustained high temperatures can cause hardware damage or system shutdowns.",
        "severity": "critical",
        "solution": "Check cooling system immediately; clean dust, verify fans",
        "solution_detailed": "1. Check current temps: sensors\n2. Verify all fans are running\n3. Clean dust from heatsinks and filters\n4. Ensure adequate airflow\n5. Consider reapplying thermal paste if CPU\n6. Check ambient room temperature",
        "category": "temperature"
    },
    
    # ==================== AUTHENTICATION ====================
    {
        "pattern": r"authentication.*failed|login.*failed|invalid.*credentials|access.*denied",
        "cause": "Authentication failure",
        "cause_detailed": "A login attempt failed due to invalid credentials or permissions. Multiple failures may indicate a brute-force attack.",
        "severity": "info",
        "solution": "Verify credentials; check for unauthorized access attempts",
        "solution_detailed": "1. Review auth logs: journalctl -u pvedaemon | grep auth\n2. Check for multiple failures from same IP\n3. Verify user exists: pveum user list\n4. If attack suspected, consider fail2ban\n5. Reset password if needed: pveum passwd <user>",
        "category": "security"
    },
]


def find_matching_error(text: str, category: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Find a known error that matches the given text.
    
    Args:
        text: Error message or log content to match against
        category: Optional category to filter by
        
    Returns:
        Matching error dict or None
    """
    if not text:
        return None
    
    text_lower = text.lower()
    
    for error in PROXMOX_KNOWN_ERRORS:
        # Filter by category if specified
        if category and error.get("category") != category:
            continue
            
        try:
            if re.search(error["pattern"], text_lower, re.IGNORECASE):
                return error
        except re.error:
            continue
    
    return None


def get_error_context(text: str, category: Optional[str] = None, detail_level: str = "standard") -> Optional[str]:
    """Get formatted context for a known error.
    
    Args:
        text: Error message to match
        category: Optional category filter
        detail_level: "minimal", "standard", or "detailed"
        
    Returns:
        Formatted context string or None
    """
    error = find_matching_error(text, category)
    if not error:
        return None

    oom_diagnosis = ''
    if error.get('category') == 'memory':
        oom_diagnosis = format_oom_diagnosis(analyze_oom_event(text))
    
    # NOTE: we intentionally do NOT emit a "Severity:" line here.
    # The catalogue's severity is the *typical* severity of a class
    # of error, not the *actual* severity of the event the user is
    # looking at. A SATA cable warning (rate 11–100 errors/24h, SMART
    # PASSED) used to render "Severity: CRITICAL" in the body because
    # the catalogue says SMART_FAILED is critical generically — that
    # contradicted the WARNING badge on the notification header and
    # frightened operators unnecessarily. The event-level severity
    # (computed by `_check_disk_io` with the tiered model) is already
    # carried by the notification's own severity field; repeating a
    # different value here is noise at best, misinformation at worst.
    if detail_level == "minimal":
        result = f"Known issue: {error['cause']}"
        if oom_diagnosis:
            result += f"\n{oom_diagnosis}"
        return result

    elif detail_level == "standard":
        lines = [
            f"KNOWN PROXMOX ERROR DETECTED:",
            f"  Cause: {error['cause']}",
            f"  Solution: {error['solution']}"
        ]
        if error.get("url"):
            lines.append(f"  Docs: {error['url']}")
        if oom_diagnosis:
            lines.append("  Event analysis:")
            lines.extend(f"    {line}" for line in oom_diagnosis.splitlines())
        return "\n".join(lines)

    else:  # detailed
        lines = [
            f"KNOWN PROXMOX ERROR DETECTED:",
            f"  Cause: {error.get('cause_detailed', error['cause'])}",
            f"  Solution: {error.get('solution_detailed', error['solution'])}"
        ]
        if error.get("url"):
            lines.append(f"  Documentation: {error['url']}")
        if oom_diagnosis:
            lines.append("  Event analysis:")
            lines.extend(f"    {line}" for line in oom_diagnosis.splitlines())
        return "\n".join(lines)


def get_all_patterns() -> List[str]:
    """Get all error patterns for external use."""
    return [error["pattern"] for error in PROXMOX_KNOWN_ERRORS]
