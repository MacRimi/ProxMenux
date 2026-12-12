"""The startup check asks for the address a browser would use: without the
default port of its scheme. Nextcloud trusts the host of its first request."""
from pathlib import Path
import re
import subprocess
import unittest

SCRIPT = (Path(__file__).resolve().parents[1] / 'remote/install_oci.sh').read_text()


def url(scheme, port, path='/'):
    function = re.search(r'^healthcheck_url\(\) \{\n.*?^\}\n', SCRIPT, re.M | re.S).group(0)
    done = subprocess.run(['bash', '-c', function + f'HC_SCHEME={scheme} IP=192.0.2.10 HC_PATH={path}; healthcheck_url {port}'],
                          capture_output=True, text=True, check=True)
    return done.stdout


class HealthcheckUrlTests(unittest.TestCase):
    def test_default_ports_are_left_out(self):
        self.assertEqual(url('https', 443), 'https://192.0.2.10/')
        self.assertEqual(url('http', 80, '/status'), 'http://192.0.2.10/status')

    def test_other_ports_are_kept(self):
        self.assertEqual(url('http', 443), 'http://192.0.2.10:443/')
        self.assertEqual(url('https', 8443), 'https://192.0.2.10:8443/')
        self.assertEqual(url('http', 3000), 'http://192.0.2.10:3000/')

    def test_every_probe_address_uses_it(self):
        self.assertIn('HC_URL=$(healthcheck_url "$HC_PORT")', SCRIPT)
        self.assertIn('HC_URLS+=("$(healthcheck_url "$HC_ALT_PORT")")', SCRIPT)

    def test_the_loopback_of_the_container_is_only_used_by_the_check(self):
        # The notes and the result of the installation keep the address of
        # the container, empty when it has none yet.
        block = re.search(r'^  HC_HOST=\$IP\n.*?^  \[\[ -n \$HC_HOST \]\].*?\n', SCRIPT, re.M | re.S).group(0)
        function = re.search(r'^healthcheck_url\(\) \{\n.*?^\}\n', SCRIPT, re.M | re.S).group(0)
        stubs = ('grep() { return 0; }; lxc-info() { echo 1234; }; translate() { echo "$1"; }; '
                 'die() { echo "died: $1"; exit 1; }; ')
        for ip, host in (('', '127.0.0.1'), ('192.0.2.10', '192.0.2.10')):
            with self.subTest(ip=ip):
                done = subprocess.run(['bash', '-c', stubs + function + f'VMID=108 IP={ip} HC_SCHEME=http HC_PATH=/\n'
                                       + block + 'echo "$IP|$(healthcheck_url 8080)"'],
                                      capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), f'{ip}|http://{host}:8080/')


if __name__ == '__main__':
    unittest.main()
