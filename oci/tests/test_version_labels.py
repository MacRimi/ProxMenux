"""A version label that only repeats a moving tag is not taken as a version."""
import ast
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'remote'))

import oci_installation_state as state

LABEL = 'org.opencontainers.image.version'
CASES = [
    (None, None),
    ({}, None),
    ({LABEL: ''}, None),
    ({LABEL: '1.2.3'}, '1.2.3'),
    ({'build_version': 'v4'}, 'v4'),
    ({LABEL: 'latest'}, None),
    ({LABEL: ' Stable '}, None),
    ({LABEL: 'nightly', 'build_version': '2.0'}, '2.0'),
]


def digest(value):
    return 'sha256:' + state.sha(value)


class VersionLabelTests(unittest.TestCase):
    def resolve(self, labels):
        platform = json.dumps({'schemaVersion': 2, 'config': {'digest': 'sha256:' + 'c' * 64},
                               'layers': [{'digest': 'sha256:' + 'd' * 64, 'size': 15}]}).encode()
        index = json.dumps({'schemaVersion': 2, 'manifests': [
            {'digest': digest(platform), 'platform': {'architecture': 'amd64', 'os': 'linux'}}]}).encode()
        config = json.dumps({'architecture': 'amd64', 'os': 'linux', 'created': '2026-10-18T00:00:00Z',
                             'config': {'Labels': labels, 'Env': []}}).encode()
        with patch.object(state, 'command', side_effect=[index, platform, config]):
            return state.resolve_candidate('example/app:stable', 'amd64')['version']

    def test_the_engine(self):
        for labels, expected in CASES:
            with self.subTest(labels=labels):
                self.assertEqual(self.resolve(labels), expected)

    @unittest.skipUnless(shutil.which('jq'), 'jq is not installed')
    def test_the_installer(self):
        script = (ROOT / 'remote' / 'install_oci.sh').read_text()
        query = re.search(r"IMAGE_VERSION=\$\(jq -r '([^']+org\.opencontainers[^']+)'", script).group(1)
        for labels, expected in CASES:
            with self.subTest(labels=labels):
                shown = subprocess.run(['jq', '-r', query], input=json.dumps({'Labels': labels}),
                                       capture_output=True, text=True, check=True).stdout.strip()
                self.assertEqual(shown, expected or '')

    def test_engine_installer_and_monitor_know_the_same_tags(self):
        script = (ROOT / 'remote' / 'install_oci.sh').read_text()
        installer = set(re.findall(r'"([^"]+)"', re.search(r'IN\(([^)]*)\) \| not', script).group(1)))
        source = (ROOT.parent / 'AppImage' / 'scripts' / 'lxc_apps.py').read_text()
        monitor = ast.literal_eval(re.search(r'^_MOVING_DOCKER_TAGS = (\{.*?\})', source, re.M | re.S).group(1))
        self.assertEqual(installer, state.MUTABLE_TAGS)
        self.assertEqual(monitor, state.MUTABLE_TAGS)


if __name__ == '__main__':
    unittest.main()
