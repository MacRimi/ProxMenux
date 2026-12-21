"""The start hook of a multi-container application asks a dependency from
inside the network of its container, as the engine does: the firewall of the
container filters what comes from the host, and the host may have no route to
its VLAN or zone. The contract of the hook stays as it is."""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "remote" / "stack_dependency_hook.sh"


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class HookAsksFromTheMemberNetwork(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "nsenter"
        self.stub("pct", '[[ $1 == config ]] && [[ -f "$STUB_ROOT/net" ]] && '
                         'echo "net0: name=eth0,bridge=vmbr0,firewall=1,ip=10.77.5.31/24,type=veth"\nexit 0')
        self.stub("lxc-info", "echo 4242")
        # Enters nothing: records the namespace and runs the command here.
        self.stub("nsenter", 'echo "$*" >>"$STUB_ROOT/nsenter"\nshift\nexec "$@"')
        self.stub("curl", 'echo "curl $*" >>"$STUB_ROOT/curl"')
        text = HOOK.read_text()
        self.functions = text[text.index("dependency_is_healthy() {"):text.index("\nstart_dependencies()")]

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def healthy(self, check, with_network=True):
        if with_network:
            (self.root / "net").touch()
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", STUB_ROOT=str(self.root))
        command = self.functions + f"\ndependency_is_healthy 4801 '{check}'"
        return subprocess.run(["bash", "-c", command], text=True, capture_output=True, env=env)

    def entered(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_a_tcp_check_connects_inside_the_network_of_the_dependency(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            result = self.healthy('{"type":"tcp","host":"127.0.0.1","port":%d}' % port)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.entered()), 1)
        self.assertTrue(self.entered()[0].startswith("--net=/proc/4242/ns/net python3 - 127.0.0.1 "))

    def test_a_tcp_check_inside_the_network_still_fails_without_a_listener(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            port = server.getsockname()[1]
        result = self.healthy('{"type":"tcp","host":"127.0.0.1","port":%d}' % port)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.entered()), 1)

    def test_an_http_check_asks_inside_the_network_of_the_dependency(self):
        result = self.healthy('{"type":"http","url":"http://10.77.5.31:8080/health"}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.entered(), ["--net=/proc/4242/ns/net curl -fsS --max-time 3 http://10.77.5.31:8080/health"])

    def test_a_container_without_an_interface_is_asked_from_the_host(self):
        result = self.healthy('{"type":"http","url":"http://10.77.5.31:8080/health"}', with_network=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.entered(), [])
        self.assertIn("curl -fsS --max-time 3 http://10.77.5.31:8080/health",
                      (self.root / "curl").read_text())

    def test_a_published_copy_of_the_hook_is_replaced_on_update(self):
        # The copy of 1.2.9 is refreshed to this one by `--refresh`.
        self.assertIn("502e051bd1b2f1d0a503e422e6a862ea00aeef66fde68467894a82c6a3e76536", HOOK.read_text())


if __name__ == "__main__":
    unittest.main()
