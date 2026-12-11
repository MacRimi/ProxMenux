"""The USB bridge a disk is connected through, when there is one.

Errors seen through a USB enclosure are often the enclosure's (its bridge
chip resetting the link or failing SMART passthrough), not the disk's. The
history of a disk records which bridge each observation came through, so
after the disk is moved to another enclosure the old ones can be told apart.
"""
import os

SYS = '/sys'


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            return handle.read().strip()
    except OSError:
        return ''


def usb_bridge(device_name, sys_root=None):
    """{'id': 'usb:152d:0583', 'name': 'JMicron JMS583'} for a disk behind a
    USB bridge, or None for a disk connected directly or not present."""
    sys_root = sys_root or SYS
    name = (device_name or '').replace('/dev/', '').strip()
    if not name or '/' in name:
        return None
    path = os.path.join(sys_root, 'class', 'block', name)
    if not os.path.exists(path):
        return None
    current = os.path.realpath(path)
    stop = os.path.realpath(os.path.join(sys_root, 'devices'))
    while current.startswith(stop) and current != stop:
        vendor = _read(os.path.join(current, 'idVendor'))
        product = _read(os.path.join(current, 'idProduct'))
        if vendor and product:
            label = ' '.join(part for part in (_read(os.path.join(current, 'manufacturer')),
                                                _read(os.path.join(current, 'product'))) if part)
            return {'id': f'usb:{vendor}:{product}'.lower(), 'name': label or f'USB {vendor}:{product}'}
        current = os.path.dirname(current)
    return None
