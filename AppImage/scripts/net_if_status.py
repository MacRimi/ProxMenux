"""Per-interface link state shared by the Network page and Health.

psutil.net_if_stats() leaves out an interface whose driver answers the
ethtool query with an error, for example an r8169 NIC that is administratively
down. Those interfaces are read from sysfs instead, so every view lists them.
"""
from collections import namedtuple
import os

SYS_CLASS_NET = '/sys/class/net'

# Same fields as psutil's snicstats.
IfStats = namedtuple('IfStats', ['isup', 'duplex', 'speed', 'mtu', 'flags'])

_IFF_UP = 0x1
_IFF_RUNNING = 0x40
_FLAG_NAMES = (
    (0x1, 'up'), (0x2, 'broadcast'), (0x4, 'debug'), (0x8, 'loopback'),
    (0x10, 'pointopoint'), (0x20, 'notrailers'), (0x40, 'running'),
    (0x80, 'noarp'), (0x100, 'promisc'), (0x200, 'allmulti'),
    (0x400, 'master'), (0x800, 'slave'), (0x1000, 'multicast'),
)


def _read(path):
    with open(path) as handle:
        return handle.read().strip()


def sysfs_if_stats(name, root=SYS_CLASS_NET):
    """Link state of one interface from sysfs, or None when it is not there."""
    base = os.path.join(root, name)
    try:
        flags = int(_read(os.path.join(base, 'flags')), 16)
    except (OSError, ValueError):
        return None
    try:
        mtu = int(_read(os.path.join(base, 'mtu')))
    except (OSError, ValueError):
        mtu = 0
    # Speed and duplex are unreadable while the link is down; psutil reports
    # them as 0 and NIC_DUPLEX_UNKNOWN (0) in that case too.
    try:
        speed = max(int(_read(os.path.join(base, 'speed'))), 0)
    except (OSError, ValueError):
        speed = 0
    try:
        duplex = {'full': 2, 'half': 1}.get(_read(os.path.join(base, 'duplex')), 0)
    except OSError:
        duplex = 0
    # psutil's isup is the RUNNING flag. sysfs flags never carry it: the
    # kernel adds it for ioctl and netlink when the interface is up and its
    # operational state is up or unknown, so it is derived the same way.
    isup = False
    if flags & _IFF_UP:
        try:
            isup = _read(os.path.join(base, 'operstate')) in ('up', 'unknown')
        except OSError:
            try:
                isup = _read(os.path.join(base, 'carrier')) == '1'
            except OSError:
                isup = False
    if isup:
        flags |= _IFF_RUNNING
    names = ','.join(label for bit, label in _FLAG_NAMES if flags & bit)
    return IfStats(isup, duplex, speed, mtu, names)


def net_if_stats(root=SYS_CLASS_NET):
    """psutil.net_if_stats() plus the interfaces it left out."""
    try:
        import psutil
        stats = dict(psutil.net_if_stats())
    except Exception:
        stats = {}
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return stats
    for name in names:
        if name in stats:
            continue
        fallback = sysfs_if_stats(name, root)
        if fallback is not None:
            stats[name] = fallback
    return stats
