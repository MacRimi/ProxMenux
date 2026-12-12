"""Modify without rebuilding: a mount added on a data path the image keeps in
the rootfs would hide what is there, and the next update would no longer
carry it. It is refused while that path holds data."""
import contextlib
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
import oci_native_modify as native  # noqa: E402
from test_modify_image_reuse import record, CONFIG  # noqa: E402


def plex():
    saved = record()
    saved['template']['container_contract']['volumes'] = [
        {'container_path': '/transcode', 'installation_choice': ['managed-volume', 'skip']}]
    saved['observed']['image']['defaults'] = {'Volumes': {'/transcode': {}}, 'Env': []}
    return saved


class AMountOnARootfsPathWithData(unittest.TestCase):
    def setUp(self):
        self.record = plex()
        self.candidate = copy.deepcopy(self.record)
        self.candidate['deployment']['mounts'] = [{'type': 'managed-volume', 'container_path': '/transcode',
                                                   'source': 'local-zfs', 'size_gb': 4, 'backup': True}]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rootfs = Path(folder.name)
        os.makedirs(self.rootfs / 'transcode')

        @contextlib.contextmanager
        def container_root(vmid, mount_stopped=True):
            yield self.rootfs
        for item in (patch.object(native.transaction, 'preflight'),
                     patch('oci_carried_record.container_root', container_root)):
            item.start()
            self.addCleanup(item.stop)

    def test_it_is_refused_before_anything_is_applied(self):
        (self.rootfs / 'transcode' / 'segment.ts').write_bytes(b'x')
        with self.assertRaises(ValueError) as refused:
            native.plan(self.record, self.candidate, CONFIG)
        self.assertEqual(str(refused.exception),
                         'The image declares data paths that are still stored in the rootfs: /transcode')

    def test_an_empty_path_takes_the_mount(self):
        result = native.plan(self.record, self.candidate, CONFIG)
        self.assertIn('/transcode', result['values']['mp0'])

    def test_a_path_that_cannot_be_read_safely_is_refused(self):
        os.rmdir(self.rootfs / 'transcode')
        (self.rootfs / 'transcode').symlink_to(self.rootfs)
        with self.assertRaisesRegex(ValueError, 'still stored in the rootfs: /transcode'):
            native.plan(self.record, self.candidate, CONFIG)

    def test_other_edits_do_not_read_the_container(self):
        candidate = copy.deepcopy(self.record)
        candidate['deployment']['resources']['memory_mb'] = 1024
        with patch('oci_carried_record.container_root', side_effect=AssertionError('read')):
            self.assertEqual(native.plan(self.record, candidate, CONFIG)['values'], {'memory': '1024'})


class AMountOnAPathTheUpdateCarries(unittest.TestCase):
    """Tor from 1.2.7 keeps its keys in the rootfs, and the update carries
    them; a mount over that path is refused, as the update refuses it."""
    def setUp(self):
        self.record = record()
        self.record['observed']['image']['defaults'] = {'Volumes': {'/var/lib/tor': {}}, 'Env': []}
        patcher = patch.object(native.transaction, 'preflight')
        patcher.start()
        self.addCleanup(patcher.stop)

    def candidate(self, target):
        candidate = copy.deepcopy(self.record)
        candidate['deployment']['mounts'] = [{'type': 'managed-volume', 'container_path': target,
                                              'source': 'local-zfs', 'size_gb': 4, 'backup': True}]
        return candidate

    def test_a_mount_over_it_or_its_parent_is_refused(self):
        for target in ('/var/lib/tor', '/var/lib'):
            with self.subTest(target=target), \
                    patch('oci_carried_record.container_root', side_effect=AssertionError('read')):
                with self.assertRaisesRegex(ValueError, 'still stored in the rootfs: /var/lib/tor'):
                    native.plan(self.record, self.candidate(target), CONFIG)

    def test_a_mount_elsewhere_is_taken(self):
        with patch('oci_carried_record.container_root', side_effect=AssertionError('read')):
            result = native.plan(self.record, self.candidate('/media'), CONFIG)
        self.assertIn('/media', result['values']['mp0'])


if __name__ == '__main__':
    unittest.main()
