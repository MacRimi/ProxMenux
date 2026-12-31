"""The Intel and AMD GPUs of an application: the ones it has are the ones
Modify proposes, wherever they were added, and each is told apart in the list."""
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'remote')]

import lxc_hardware
from proxmenux_oci import extra_devices, installer, recreation, ui as interface
from proxmenux_oci.catalog import Catalog

NODES = ['/dev/dri/renderD128', '/dev/dri/renderD129', '/dev/dri/renderD130']


def device(ident, path, **extra):
    return {'id': ident, 'kind': 'character-device', 'host_path': path, 'container_path': path, 'mode': '0660',
            'deny_write': False, 'gid_strategy': 'host-device-gid', **extra}


class Host(unittest.TestCase):
    def setUp(self):
        self.found = {'intel': NODES[:1], 'amd': NODES[1:], 'nvidia': False, 'nvidia_gpus': [], 'soc': [],
                      'amd_gfx_target': None, 'arch': 'amd64'}
        self.ui = Mock()
        self.ui.choose.side_effect = lambda text, options, default=None, **kw: default
        self.ui.checklist.side_effect = lambda text, options, defaults, **kw: list(defaults)
        self.ui.ask.side_effect = lambda text, default=None, **kw: default
        for target in (patch.object(installer.host, 'gpus', side_effect=lambda: self.found),
                       patch.object(installer.host, 'drm_gpu_labels', return_value={}),
                       patch('proxmenux_oci.extra_devices.by_identity', side_effect=lambda item, **kw: item),
                       patch.object(recreation.os.path, 'exists', side_effect=lambda path: path in NODES)):
            target.start()
            self.addCleanup(target.stop)

    def edit(self, devices, app='hwencoderx', profile='vaapi'):
        deployment = {'hardware_profile': profile, 'devices': devices, 'environment': []}
        recreation.edit_acceleration({'template': Catalog(ROOT).compose(app), 'deployment': deployment}, self.ui,
                                     confirm=False)
        self.deployment = deployment
        return [(d['id'], d['host_path']) for d in deployment['devices'] if d.get('host_path')]

    def offered(self):
        _, options, defaults = self.ui.checklist.call_args.args
        return [node for node, _ in options], defaults


class ModifyTests(Host):
    def test_only_the_gpus_of_the_container_are_ticked(self):
        kept = self.edit([device('hwencoderx-render', NODES[1])])
        self.assertEqual(self.offered(), (NODES, NODES[1:2]))
        self.assertEqual(kept, [('hwencoderx-render', NODES[1])])
        self.assertIn({'name': 'GPU_DEVICE', 'value': NODES[1], 'sensitive': False}, self.deployment['environment'])

    def test_a_container_without_a_gpu_is_offered_all_of_them(self):
        self.edit([])
        self.assertEqual(self.offered(), (NODES, NODES))

    def test_a_gpu_added_elsewhere_is_one_of_the_list(self):
        for ident in ('adopted-dri-renderD129', 'manual-dri-renderD129'):
            with self.subTest(ident=ident):
                kept = self.edit([device('hwencoderx-render', NODES[0]), device(ident, NODES[1])])
                self.assertEqual(self.offered()[1], NODES[:2])
                self.assertEqual(kept, [('hwencoderx-render', NODES[0]), ('hwencoderx-render-2', NODES[1])])
                self.assertEqual([d['uid'] for d in self.deployment['devices']], [10001, 10001])

    def test_a_gpu_added_elsewhere_goes_when_it_is_unticked(self):
        self.ui.checklist.side_effect = lambda *args, **kw: NODES[:1]
        added = [device('adopted-dri-renderD129', NODES[1]), device('manual-dri-renderD130', NODES[2])]
        coral = device('manual-apex_0', '/dev/apex_0')
        self.assertEqual(self.edit([device('hwencoderx-render', NODES[0]), *added, coral]),
                         [('manual-apex_0', '/dev/apex_0'), ('hwencoderx-render', NODES[0])])

    def test_a_gpu_that_left_the_host_goes(self):
        gone = '/dev/dri/renderD131'
        self.assertEqual(self.edit([device('hwencoderx-render', NODES[0]), device('adopted-dri-renderD131', gone)]),
                         [('hwencoderx-render', NODES[0])])

    def test_the_permissions_given_in_proxmox_are_kept(self):
        self.edit([device('hwencoderx-render', NODES[0]),
                   device('adopted-dri-renderD129', NODES[1], uid=1000, mode='0666')])
        self.assertEqual([(d['uid'], d['mode']) for d in self.deployment['devices']],
                         [(10001, '0660'), (1000, '0666')])

    def test_nvidia_added_by_hand_is_not_attached_twice(self):
        self.found.update(nvidia=True)
        self.edit([device('hwencoderx-render', NODES[0]), {'id': 'manual-nvidia', 'kind': 'nvidia-runtime'}],
                  profile='vaapi-nvidia')
        self.assertEqual(sum(d['kind'] == 'nvidia-runtime' for d in self.deployment['devices']), 1)

    def test_a_profile_without_gpu_list_keeps_what_was_added(self):
        self.found.update(nvidia=True)
        self.assertEqual(self.edit([device('manual-dri-renderD129', NODES[1])], profile='nvidia'),
                         [('manual-dri-renderD129', NODES[1])])

    def test_an_application_with_one_gpu_proposes_the_one_it_has(self):
        for app, ident in (('jellyfin', 'vaapi-render'), ('frigate', None)):
            request = next(r for p in Catalog(ROOT).compose(app)['proxmox']['installer_profile'][
                'hardware_acceleration']['profiles'] if p['id'] == 'vaapi' for r in p['device_requests']
                if r.get('host_path_default', '').startswith('/dev/dri'))
            with self.subTest(app=app):
                self.found.update(intel=NODES, amd=[])
                self.assertEqual(self.edit([device(ident or request['id'], NODES[1])], app=app),
                                 [(request['id'], NODES[1])])
                self.assertEqual(self.edit([device('adopted-dri-renderD129', NODES[1])], app=app),
                                 [(request['id'], NODES[1])])

    def test_no_gpu_left_is_said_and_changes_nothing(self):
        self.found.update(intel=[], amd=[])
        candidate = {'template': Catalog(ROOT).compose('hwencoderx'), 'deployment': {
            'hardware_profile': 'vaapi', 'devices': [device('hwencoderx-render', NODES[0])], 'environment': []}}
        self.assertIs(recreation.edit_section(candidate, self.ui, 'acceleration'), candidate)
        self.assertIn('No Intel or AMD GPU was found', self.ui.message.call_args.args[0])

    def test_an_empty_choice_is_asked_again(self):
        answers = [[], [], NODES[2:]]
        self.ui.checklist.side_effect = lambda *args, **kw: answers.pop(0)
        candidate = {'template': Catalog(ROOT).compose('hwencoderx'), 'deployment': {
            'hardware_profile': 'vaapi', 'devices': [device('hwencoderx-render', NODES[0])], 'environment': []}}
        edited = recreation.edit_section(candidate, self.ui, 'acceleration')
        self.assertEqual([d['host_path'] for d in edited['deployment']['devices']], NODES[2:])
        self.assertEqual(sum('Choose at least one GPU' in call.args[0] for call in self.ui.message.call_args_list), 2)


class LabelTests(unittest.TestCase):
    LSPCI = {'0000:00:02.0': '00:02.0 "VGA compatible controller" "Intel Corporation" "AlderLake-S GT1" -r0c "A" "B"',
             '0000:03:00.0': '03:00.0 "VGA" "AMD [AMD/ATI]" "Navi 23 [Radeon RX 6600]" -rc7 "A" "B"',
             '0000:04:00.0': '04:00.0 "VGA" "AMD [AMD/ATI]" "Navi 23 [Radeon RX 6600]" -rc7 "A" "B"'}

    def labels(self, run):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for node, (address, vendor) in zip(NODES, zip(self.LSPCI, ('0x8086', '0x1002', '0x1002'))):
                pci = root / 'sys/devices/pci0000:00' / address
                pci.mkdir(parents=True)
                (pci / 'vendor').write_text(vendor + '\n')
                entry = root / 'sys/class/drm' / Path(node).name
                entry.mkdir(parents=True)
                (entry / 'device').symlink_to(pci)
            with patch.object(lxc_hardware.subprocess, 'run', side_effect=run):
                return lxc_hardware.drm_gpu_labels(NODES, root)

    def test_each_gpu_has_its_vendor_model_and_address(self):
        labels = self.labels(lambda command, **kw: SimpleNamespace(stdout=self.LSPCI[command[-1]] + '\n'))
        self.assertEqual(list(labels.values()), ['Intel · AlderLake-S GT1 · 0000:00:02.0',
                                                 'AMD · Radeon RX 6600 · 0000:03:00.0',
                                                 'AMD · Radeon RX 6600 · 0000:04:00.0'])

    def test_without_lspci_the_vendor_and_address_remain(self):
        def missing(*args, **kw):
            raise FileNotFoundError('lspci')
        self.assertEqual(self.labels(missing)[NODES[2]], 'AMD · 0000:04:00.0')

    def test_the_text_interface_shows_the_node_beside_its_label(self):
        terminal = interface.TerminalUI()
        with patch.object(terminal, 'confirm', return_value=True) as confirm:
            chosen = terminal.checklist('GPU', extra_devices.ReadableTags([(NODES[0], 'Intel')]), [])
        self.assertEqual((chosen, confirm.call_args.args[0]), (NODES[:1], f'{NODES[0]} · Intel'))


if __name__ == '__main__':
    unittest.main()
