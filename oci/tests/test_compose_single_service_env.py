"""A Compose file with a single service reads its .env and env_file
companions like one with several; a docker run command or an image
reference is converted as written."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from proxmenux_oci.custom import _compose_definition, template_from_compose

SINGLE = '''services:
  proxmox-mcp:
    image: ghcr.io/ry-ops/proxmox-mcp-server:2.14.0
    env_file:
      - .env
    extra_hosts:
      - "${PROXMOX_HOST}:${PROXMOX_API_IP}"
    ports:
      - "8080:8080"
'''
DOTENV = 'PROXMOX_HOST=pve.example.test\nPROXMOX_API_IP=192.0.2.10\n'


class NoPrompt:
    """Every value must come from the files: any question fails the test."""
    def __init__(self, directory=None, compose=True):
        self._compose_source_dir = directory
        self._compose_definition = compose

    def __getattr__(self, name):
        def asked(*args, **kwargs):
            raise AssertionError(f'unexpected question: {name}')
        return asked


def environment(template):
    entries = template['container_contract'].get('environment') or []
    return {entry['name']: entry.get('example') for entry in entries}


class SingleServiceEnv(unittest.TestCase):
    def test_a_single_service_reads_its_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, '.env').write_text(DOTENV)
            template = _compose_definition(NoPrompt(Path(directory)), SINGLE)[0]
        compatibility = template['compatibility']
        self.assertTrue(compatibility['automatic_install_candidate'], compatibility['untranslated_blockers'])
        self.assertEqual(compatibility['untranslated_blockers'], [])
        self.assertEqual(environment(template)['PROXMOX_API_IP'], '192.0.2.10')

    def test_a_value_missing_from_the_files_is_asked_for(self):
        with tempfile.TemporaryDirectory() as directory, \
                self.assertRaisesRegex(AssertionError, 'unexpected question'):
            _compose_definition(NoPrompt(Path(directory)), SINGLE)[0]

    def test_a_docker_run_command_is_converted_as_written(self):
        text = '''services:
  app:
    image: nginx:1.27
    environment:
      PASSWORD: abc$def
'''
        template = _compose_definition(NoPrompt(compose=False), text)[0]
        expected = template_from_compose(text)
        # Each template records the second it was generated.
        for value in (template, expected):
            value['source'].pop('generated_at', None)
        self.assertEqual(template, expected)


if __name__ == '__main__':
    unittest.main()
