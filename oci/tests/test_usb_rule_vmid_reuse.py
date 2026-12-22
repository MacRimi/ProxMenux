"""The udev rule of the USB devices of an OCI container names its
installation: a reconnection restarts only the container that still carries
it, and the rule goes away with the container when another guest takes the
VMID, when Remove finds another container there, and when an install is
rolled back."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_remove  # noqa: E402
import oci_usb_passthrough as usb  # noqa: E402
import host_isolation  # noqa: E402

OWNER = "0f8e7d6c-5b4a-4321-9876-0123456789ab"
OTHER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
ZIGBEE = {'id': 'zigbee', 'kind': 'usb', 'container_path': '/dev/ttyACM0', 'major': 166,
          'serial_link': '/dev/serial/by-id/usb-dresden_elektronik_ConBee_II_DE2141544-if00',
          'usb': {'vendor': '1cf1', 'product': '0030', 'serial': 'DE2141544', 'port': '3-9'}}
DEPLOYMENT = {'devices': [ZIGBEE]}


# The network device of the container the records saw, and of another one.
OWN_MAC, OTHER_MAC = 'BC:24:11:00:00:01', 'BC:24:11:00:00:02'


def config(identity=None, hostname='other', extra=(), mac=OWN_MAC):
    text = (f'arch: amd64\nhostname: {hostname}\nrootfs: local-lvm:vm-140-disk-0,size=4G\n'
            f'net0: name=eth0,bridge=vmbr0,hwaddr={mac},type=veth\n')
    if identity:
        text += f'description: proxmenux-instance={identity}\n'
    return (text + ''.join(f'{line}\n' for line in extra)).encode()


class RuleNamesItsInstallation(unittest.TestCase):
    def test_the_rule_and_its_reconnection_name_the_installation(self):
        rule = usb.rules(140, DEPLOYMENT, OWNER)
        self.assertTrue(rule.startswith(f'# ProxMenux OCI 140 proxmenux-instance={OWNER}: '))
        self.assertIn(f'oci_usb_passthrough.py reconnect 140 --instance {OWNER}"', rule)
        # An ordinary container keeps the rule it had.
        self.assertNotIn('--instance', usb.rules(140, DEPLOYMENT))
        with self.assertRaises(ValueError):
            usb.rules(140, DEPLOYMENT, 'not-an-identity; touch /tmp/x')

    def test_the_installation_is_read_back_from_the_rule(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(usb, 'RULES', Path(temp)), \
                mock.patch.object(usb.subprocess, 'run'):
            usb.write_rules(140, DEPLOYMENT, OWNER)
            self.assertEqual(usb.rule_instance(140), OWNER)
            usb.write_rules(140, DEPLOYMENT)
            self.assertIsNone(usb.rule_instance(140))
            self.assertIsNone(usb.rule_instance(141))

    def test_the_command_line_passes_the_installation(self):
        with mock.patch.object(usb.os, 'geteuid', return_value=0), \
                mock.patch.object(usb, 'reconnect', return_value='replaced') as reconnect, \
                mock.patch('builtins.print'):
            usb.main(['reconnect', '140', '--instance', OWNER])
        reconnect.assert_called_once_with(140, instance=OWNER)
        with mock.patch.object(usb.os, 'geteuid', return_value=0), mock.patch('sys.stderr'), \
                self.assertRaises(SystemExit):
            usb.main(['reconnect', '140', '--instance', '../x'])


class ReconnectChecksTheContainer(unittest.TestCase):
    def setUp(self):
        import oci_watchdog
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for patch in (mock.patch.object(usb, 'RUN_DIR', Path(temp.name)),
                      mock.patch.object(oci_watchdog, 'is_running', return_value=True),
                      mock.patch.object(oci_watchdog, 'is_busy', return_value=False)):
            patch.start()
            self.addCleanup(patch.stop)

    def reconnect(self, live, returncode=0):
        commands = []

        def run(command, **_):
            commands.append(command)
            if command[:2] == ['pct', 'config']:
                return mock.Mock(returncode=returncode, stdout=live)
            return mock.Mock(returncode=0, stdout=b'')
        with mock.patch.object(usb.subprocess, 'run', side_effect=run):
            result = usb.reconnect(140, sleep=lambda seconds: None, now=1000.0, instance=OWNER)
        return result, [command[:2] for command in commands]

    def test_another_container_with_the_vmid_is_not_restarted(self):
        for live in (config(), config(OTHER)):
            with self.subTest(live=live):
                self.assertEqual(self.reconnect(live), ('replaced', [['pct', 'config']]))

    def test_a_vmid_without_a_container_restarts_nothing(self):
        self.assertEqual(self.reconnect(b'', returncode=2), ('replaced', [['pct', 'config']]))

    def test_its_own_container_that_lost_its_mark_is_restarted(self):
        import oci_instances
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(oci_instances, 'ROOT', Path(temp)):
            (Path(temp) / '140').mkdir()
            (Path(temp) / '140' / 'oci-compose.json').write_text(json.dumps({
                'schema_version': 1, 'vmid': 140, 'installation_id': OWNER,
                'observed': {'config': config(OWNER, 'zigbee').decode()}}))
            self.assertEqual(self.reconnect(config(None, 'zigbee', mac=OTHER_MAC))[0], 'replaced')
            self.assertEqual(self.reconnect(config(None, 'zigbee'))[0], 'restarted')
            # Its name is the user's to change.
            for stamp in usb.RUN_DIR.glob('proxmenux-usb-reconnect-[0-9]*[0-9]'):
                stamp.unlink()
            self.assertEqual(self.reconnect(config(None, 'renamed'))[0], 'restarted')

    def test_an_older_rule_restarts_only_the_container_of_its_record(self):
        import oci_instances
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(oci_instances, 'ROOT', Path(temp) / 'instances'), \
                mock.patch.object(usb, 'RULES', Path(temp)):
            (Path(temp) / 'instances' / '140').mkdir(parents=True)
            (Path(temp) / 'instances' / '140' / f'retired-{OWNER}.json').write_text(json.dumps({
                'schema_version': 1, 'vmid': 140, 'installation_id': OWNER, 'deployment': DEPLOYMENT,
                'observed': {'config': config(OWNER, 'zigbee').decode()}}))
            usb.rule_path(140).write_text(usb.rules(140, DEPLOYMENT))
            for live, result in ((config(), 'replaced'), (config(OTHER), 'replaced'), (config(OWNER), 'restarted'),
                                 (config(None, 'debian', usb.lines(DEPLOYMENT)), 'restarted')):
                with self.subTest(live=live):
                    for stamp in usb.RUN_DIR.glob('proxmenux-usb-reconnect-[0-9]*[0-9]'):
                        stamp.unlink()
                    commands = []

                    def run(command, **_):
                        commands.append(command)
                        if command[:2] == ['pct', 'config']:
                            return mock.Mock(returncode=0, stdout=live)
                        return mock.Mock(returncode=0, stdout=b'')
                    with mock.patch.object(usb.subprocess, 'run', side_effect=run), mock.patch('builtins.print'):
                        self.assertEqual(usb.reconnect(140, sleep=lambda seconds: None, now=1000.0), result)
            # A rule no record wrote is the rule of an ordinary container.
            usb.rule_path(140).write_text(usb.rules(140, {'devices': [dict(ZIGBEE, usb=dict(ZIGBEE['usb'], serial='DE9999999'))]}))
            for stamp in usb.RUN_DIR.glob('proxmenux-usb-reconnect-[0-9]*[0-9]'):
                stamp.unlink()
            with mock.patch.object(usb.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=b'')), \
                    mock.patch('builtins.print'):
                self.assertEqual(usb.reconnect(140, sleep=lambda seconds: None, now=1000.0), 'restarted')

    def test_its_own_container_is_restarted(self):
        result, commands = self.reconnect(config(OWNER))
        self.assertEqual(result, 'restarted')
        self.assertEqual(commands, [['pct', 'config'], ['pct', 'shutdown'], ['systemd-run', '--scope']])


class RuleLeavesWithItsContainer(unittest.TestCase):
    def setUp(self):
        host_isolation.isolate(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.rules = self.temp / 'rules'
        self.root = self.temp / 'instances'
        self.nodes = self.temp / 'nodes'
        for directory in (self.rules, self.root, self.nodes / 'pve' / 'lxc', self.nodes / 'pve' / 'qemu-server'):
            directory.mkdir(parents=True)
        for patch in (mock.patch.object(usb, 'RULES', self.rules),
                      mock.patch.object(usb.subprocess, 'run'),
                      mock.patch.object(oci_remove, 'CLUSTER_NODES', self.nodes)):
            patch.start()
            self.addCleanup(patch.stop)
        self.live = {}
        patch = mock.patch.object(oci_remove, 'guest_config', side_effect=lambda vmid: self.live.get(vmid))
        patch.start()
        self.addCleanup(patch.stop)

    def record(self, identity=OWNER, retired=False, vmid=140):
        directory = self.root / str(vmid)
        directory.mkdir(exist_ok=True)
        name = f'retired-{identity}.json' if retired else 'oci-compose.json'
        (directory / name).write_text(json.dumps({
            'schema_version': 1, 'vmid': vmid, 'installation_id': identity, 'status': 'installed',
            'deployment': DEPLOYMENT, 'observed': {'config': config(identity, 'zigbee').decode()}}))

    def guest(self, identity=None, vmid=140, kind='lxc', hostname='other', extra=(), mac=OWN_MAC):
        (self.nodes / 'pve' / kind / f'{vmid}.conf').write_text('arch: amd64\n')
        if kind == 'lxc':
            self.live[vmid] = config(identity, hostname, extra, mac)

    def sweep(self):
        with mock.patch.object(oci_remove.instances, 'guest_exists',
                               side_effect=lambda vmid: any(self.nodes.glob(f'*/*/{vmid}.conf'))), \
                mock.patch.object(oci_remove.instances, 'cluster_guests', return_value={}):
            oci_remove.sweep_orphans(self.root)

    def test_a_named_rule_goes_when_another_container_takes_the_vmid(self):
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record(retired=True)
        self.guest(OTHER)
        self.sweep()
        self.assertFalse(usb.rule_path(140).exists())

    def test_an_older_rule_goes_when_it_is_the_rule_of_a_retired_record(self):
        usb.write_rules(140, DEPLOYMENT)
        self.record(retired=True)
        self.guest(None)
        self.sweep()
        self.assertFalse(usb.rule_path(140).exists())

    def test_a_vm_with_the_vmid_releases_the_rule(self):
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record(retired=True)
        self.guest(kind='qemu-server')
        self.sweep()
        self.assertFalse(usb.rule_path(140).exists())

    def test_the_rule_of_its_own_container_is_kept(self):
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record()
        self.guest(OWNER)
        self.sweep()
        self.assertTrue(usb.rule_path(140).exists())

    def test_a_container_that_only_lost_its_notes_keeps_its_rule(self):
        for named in (OWNER, None):
            with self.subTest(named=named):
                usb.write_rules(140, DEPLOYMENT, named)
                self.record()
                self.guest(None, hostname='zigbee')
                self.sweep()
                self.assertEqual(usb.rule_path(140).read_text(), usb.rules(140, DEPLOYMENT, named))

    def test_another_container_given_the_vmid_before_any_sweep_loses_the_rule(self):
        # The record still names the VMID: the container there is not the one it saw.
        for named in (OWNER, None):
            with self.subTest(named=named):
                usb.write_rules(140, DEPLOYMENT, named)
                self.record()
                self.guest(None, hostname='debian', mac=OTHER_MAC)
                self.sweep()
                self.assertFalse(usb.rule_path(140).exists())

    def test_an_older_rule_names_the_installation_its_container_carries(self):
        usb.write_rules(140, DEPLOYMENT)
        self.record()
        self.guest(OWNER, hostname='zigbee')
        self.sweep()
        self.assertEqual(usb.rule_instance(140), OWNER)
        self.assertEqual(usb.rule_path(140).read_text(), usb.rules(140, DEPLOYMENT, OWNER))

    def test_the_rule_is_left_alone_while_an_operation_is_under_way(self):
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record()
        path = self.root / '140' / 'oci-compose.json'
        path.write_text(json.dumps(dict(json.loads(path.read_text()), status='updating')))
        self.guest(None, hostname='debian')
        self.sweep()
        self.assertTrue(usb.rule_path(140).exists())

    def test_the_same_rule_of_an_ordinary_container_using_the_devices_is_kept(self):
        # The hardware wizard of plain containers writes the same text for the same devices.
        usb.write_rules(140, DEPLOYMENT)
        self.record(retired=True)
        self.guest(None, extra=usb.lines(DEPLOYMENT))
        self.sweep()
        self.assertTrue(usb.rule_path(140).exists())

    def test_the_rule_of_an_ordinary_container_is_kept(self):
        # Written by the hardware wizard of plain containers: no record wrote it.
        usb.write_rules(140, {'devices': [dict(ZIGBEE, usb=dict(ZIGBEE['usb'], serial='OTHER1'))]})
        self.record(retired=True)
        self.guest(None)
        self.sweep()
        self.assertTrue(usb.rule_path(140).exists())

    def test_a_container_on_another_node_keeps_its_rule(self):
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record(retired=True)
        (self.nodes / 'other' / 'lxc').mkdir(parents=True)
        (self.nodes / 'other' / 'lxc' / '140.conf').write_text('arch: amd64\n')
        self.sweep()
        self.assertTrue(usb.rule_path(140).exists())

    def test_remove_releases_the_rule_when_another_container_has_the_vmid(self):
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record()
        self.guest(OTHER)
        with mock.patch.object(oci_remove, 'msg_info'), mock.patch.object(oci_remove, 'msg_warn'), \
                mock.patch.object(oci_remove, 'msg_ok'), \
                mock.patch.object(oci_remove, 'remove_owned_host_firewall', return_value=True), \
                mock.patch.object(oci_remove, 'release_shared_host_files'), \
                mock.patch.object(oci_remove.image_cache, 'keep_for_reinstall'), \
                mock.patch.object(oci_remove.image_cache, 'prune', return_value=[]), \
                mock.patch.object(oci_remove.compose_jobs, 'forget_completed'), \
                mock.patch.object(oci_remove.work_backup, 'forget', return_value=True), \
                mock.patch.object(oci_remove.subprocess, 'run') as run:
            self.assertTrue(oci_remove.remove(self.root, 140))
        self.assertFalse(usb.rule_path(140).exists())
        self.assertNotIn('destroy', [arg for call in run.call_args_list for arg in call.args[0]])

    def remove_with(self, warn, answers=None):
        with mock.patch.object(oci_remove, 'msg_info'), mock.patch.object(oci_remove, 'msg_warn', warn), \
                mock.patch.object(oci_remove, 'msg_ok'), \
                mock.patch.object(oci_remove, 'remove_owned_host_firewall', return_value=True), \
                mock.patch.object(oci_remove, 'release_shared_host_files'), \
                mock.patch.object(oci_remove.image_cache, 'keep_for_reinstall'), \
                mock.patch.object(oci_remove.image_cache, 'prune', return_value=[]), \
                mock.patch.object(oci_remove.compose_jobs, 'forget_completed'), \
                mock.patch.object(oci_remove.work_backup, 'forget', return_value=True), \
                mock.patch.object(oci_remove.subprocess, 'run') as run:
            oci_remove.remove(self.root, 140, answers)
        return [arg for call in run.call_args_list for arg in call.args[0]]

    def test_remove_refuses_a_changed_container_that_lost_its_mark_without_an_answer(self):
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record()
        self.guest(None, hostname='zigbee', mac=OTHER_MAC)
        with mock.patch.object(oci_remove.subprocess, 'run') as run, \
                self.assertRaisesRegex(oci_remove.Unconfirmed, 'CT 140 lacks the ProxMenux mark'):
            oci_remove.remove(self.root, 140)
        self.assertNotIn('destroy', [arg for call in run.call_args_list for arg in call.args[0]])
        # The record still tells whose rule it is.
        self.assertTrue(usb.rule_path(140).exists())
        self.assertTrue((self.root / '140' / 'oci-compose.json').exists())

    def test_a_named_rule_its_container_still_uses_is_kept(self):
        # Notes edited and the container renamed in Proxmox: it still has the device lines.
        usb.write_rules(140, DEPLOYMENT, OWNER)
        self.record()
        self.guest(None, hostname='renamed', extra=usb.lines(DEPLOYMENT))
        self.sweep()
        self.assertTrue(usb.rule_path(140).exists())
        self.assertFalse(usb.release(140, OWNER, DEPLOYMENT, config(None, 'renamed', usb.lines(DEPLOYMENT))))
        self.assertTrue(usb.release(140, OWNER, DEPLOYMENT, config(None, 'renamed')))

    def test_remove_keeps_the_same_rule_an_ordinary_container_uses(self):
        usb.write_rules(140, DEPLOYMENT)
        self.record()
        self.guest(None, hostname='debian', extra=usb.lines(DEPLOYMENT), mac=OTHER_MAC)
        self.assertNotIn('destroy', self.remove_with(mock.Mock(), {140: False}))
        self.assertTrue(usb.rule_path(140).exists())

    def test_remove_keeps_the_rule_another_installation_wrote(self):
        usb.write_rules(140, DEPLOYMENT, OTHER)
        self.assertFalse(usb.release(140, OWNER, DEPLOYMENT))
        self.assertTrue(usb.rule_path(140).exists())
        self.assertTrue(usb.release(140, OTHER, DEPLOYMENT))
        self.assertFalse(usb.rule_path(140).exists())


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class RollbackRemovesTheRule(unittest.TestCase):
    def rollback(self, created):
        script = (ROOT / "remote" / "install_oci.sh").read_text()
        function = script[script.index("cleanup_failed_install() {"):script.index("\nensure_rootfs_directory()")]
        with tempfile.TemporaryDirectory() as temp:
            calls = Path(temp) / "calls"
            stubs = f"""
stop_spinner() {{ :; }}; cleanup_volume_seed_staging() {{ :; }}; cleanup_canonical_inputs() {{ :; }}
cleanup_runtime_console_log() {{ :; }}; oci_log() {{ :; }}; msg_info() {{ :; }}; msg_ok() {{ :; }}
msg_warn() {{ :; }}; msg_info2() {{ :; }}; translate() {{ printf '%s' "$1"; }}
oci_quiet() {{ "$@"; }}
pct() {{ echo "pct $*" >>"{calls}"; [[ $1 != config ]]; }}
python3() {{ echo "python3 $*" >>"{calls}"; }}
"""
            body = (stubs + function + f"""
VMID=150 SCRIPT_DIR=/engine CT_CREATED={created} INSTALL_COMPLETE=0 PRESERVE_FAILED_CT=0
SYSCTL_INCLUDE= SECCOMP_PROFILE_FILE= INSTANCE_ID=
(exit 3); cleanup_failed_install || true
""")
            subprocess.run(["bash", "-c", body], check=True, capture_output=True, text=True)
            return calls.read_text().splitlines() if calls.exists() else []

    def test_a_rolled_back_container_takes_its_udev_rule_with_it(self):
        self.assertIn("python3 /engine/oci_usb_passthrough.py remove 150", self.rollback(created=1))

    def test_nothing_is_removed_when_no_container_was_created(self):
        self.assertNotIn("python3 /engine/oci_usb_passthrough.py remove 150", self.rollback(created=0))


if __name__ == "__main__":
    unittest.main()
