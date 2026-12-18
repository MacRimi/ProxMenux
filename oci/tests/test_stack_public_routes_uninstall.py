"""The route hook of a stack member outlives ProxMenux on a node."""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'remote'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oci_stack_public_routes as routes
from test_stack_public_routes import OWNER, fixture


class RouteHookWithoutProxMenux(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for key, value in {'DIRECTORY': self.root / 'owned', 'HELPER': self.root / 'engine' / 'helper.py',
                           'CONFIGS': self.root / 'configs', 'ROOT_UID': os.getuid()}.items():
            stack.enter_context(patch.object(routes, key, value))
        routes.HELPER.parent.mkdir()
        routes.HELPER.write_text('import sys\nprint(" ".join(sys.argv[1:]))\nsys.exit(3)\n')
        routes.HELPER.chmod(0o644)
        routes.DIRECTORY.mkdir()
        routes.CONFIGS.mkdir()
        self.deployment = fixture()

    def local(self, *vmids):
        for vmid in vmids:
            (routes.CONFIGS / f'{vmid}.conf').write_text('arch: amd64\n')

    def hook(self, content=None):
        """Run the include the way liblxc runs a version-0 start-host hook."""
        content = routes.include_content() if content is None else content
        command = content.split(' = ', 1)[1].rstrip('\n').replace('/usr/bin/python3', sys.executable)
        return subprocess.run(['/bin/sh', '-c', f'exec {command} 4901 lxc start-host'],
                              capture_output=True, text=True, timeout=30)

    def legacy(self, vmid=4901):
        content = routes._previous_contents()[0]
        routes.include_path(vmid).write_bytes(content)
        return content

    def test_a_member_starts_where_the_helper_is_missing(self):
        routes.HELPER.unlink()
        result = self.hook()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_helper_still_decides_where_it_is_installed(self):
        result = self.hook()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stdout.strip(), 'start 4901 lxc start-host')

    def test_an_include_of_an_earlier_release_is_still_owned(self):
        line = routes.install(self.deployment, 4901, OWNER)
        self.legacy()
        self.assertEqual(routes.check(line, self.deployment, 4901, OWNER), self.deployment['stack_public_routes'])
        self.assertTrue(routes.remove(4901, OWNER))
        self.assertFalse(routes.include_path(4901).exists())

    def test_refresh_brings_earlier_includes_to_the_current_hook(self):
        routes.install(self.deployment, 4901, OWNER)
        self.legacy()
        changed = routes.include_path(4902)
        changed.write_text('lxc.hook.start-host = /custom\n')
        current = routes.include_path(4903)
        current.write_text(routes.include_content())
        other = routes.DIRECTORY / 'notes.conf'
        other.write_bytes(routes._previous_contents()[0])
        self.local(4901, 4902, 4903)
        self.assertEqual(routes.refresh(), 1)
        self.assertEqual(routes.include_path(4901).read_text(), routes.include_content())
        self.assertEqual(changed.read_text(), 'lxc.hook.start-host = /custom\n')
        self.assertEqual(current.read_text(), routes.include_content())
        self.assertEqual(other.read_bytes(), routes._previous_contents()[0])
        self.assertEqual(routes.refresh(), 0)

    def test_refresh_leaves_the_members_of_other_nodes_as_they_are(self):
        content = self.legacy(4901)
        self.legacy(4902)
        self.local(4902)
        self.assertEqual(routes.refresh(), 1)
        self.assertEqual(routes.include_path(4901).read_bytes(), content)
        self.assertEqual(routes.include_path(4902).read_text(), routes.include_content())

    def test_refresh_without_any_stack_does_nothing(self):
        routes.DIRECTORY.rmdir()
        self.assertEqual(routes.refresh(), 0)
        self.assertFalse(routes.DIRECTORY.exists())

    def test_refresh_is_a_command_of_the_helper(self):
        self.legacy()
        self.local(4901)
        with patch.object(routes.os, 'geteuid', return_value=0), \
             patch.object(sys, 'argv', ['helper', 'refresh']):
            routes.main()
        self.assertEqual(routes.include_path(4901).read_text(), routes.include_content())


class InstallersRefreshTheHook(unittest.TestCase):
    def test_every_installer_refreshes_the_installed_includes(self):
        root = Path(__file__).resolve().parents[2]
        for name in ('install_proxmenux.sh', 'install_proxmenux_beta.sh'):
            text = (root / name).read_text()
            copied = text.index('[ -d "./oci" ] && replace_oci_engine; then')
            refresh = text.index('python3 -I "$BASE_DIR/oci/engine/remote/oci_stack_public_routes.py" refresh')
            self.assertLess(copied, refresh, name)


if __name__ == '__main__':
    unittest.main()
