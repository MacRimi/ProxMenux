"""An update or a change keeps every persistent path the container has mounted
and mounts the ones a newer recipe adds. The media server of the Arr suite,
which mounts one shared /data in place of its own media paths, updates."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))
import oci_instance_transaction as transaction


def jellyfin_in_the_suite():
    template = json.loads((ROOT / 'catalog/apps/jellyfin.json').read_text())
    mounts = [{'type': 'managed-volume', 'container_path': '/config'},
              {'type': 'host-bind', 'container_path': '/data', 'source': '/mnt/pve/arrsuite'}]
    return {'template': template, 'deployment': {'mounts': mounts}}


class RequiredPathsKept(unittest.TestCase):
    def test_the_media_server_of_the_suite_updates(self):
        record = jellyfin_in_the_suite()
        transaction.required_paths_kept(record, copy.deepcopy(record))

    def test_a_mounted_required_path_cannot_be_removed(self):
        record = jellyfin_in_the_suite()
        candidate = copy.deepcopy(record)
        candidate['deployment']['mounts'] = candidate['deployment']['mounts'][1:]
        with self.assertRaisesRegex(ValueError, 'Required persistent paths'):
            transaction.required_paths_kept(record, candidate)

    def test_a_path_a_newer_recipe_requires_must_be_mounted(self):
        record = jellyfin_in_the_suite()
        candidate = copy.deepcopy(record)
        candidate['template']['container_contract']['volumes'].append(
            {'container_path': '/cache', 'required': True})
        with self.assertRaisesRegex(ValueError, 'Required persistent paths'):
            transaction.required_paths_kept(record, candidate)
        candidate['deployment']['mounts'].append({'type': 'managed-volume', 'container_path': '/cache'})
        transaction.required_paths_kept(record, candidate)


if __name__ == '__main__':
    unittest.main()
