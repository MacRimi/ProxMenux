"""The start hook of a multi-container application starts and checks a
dependency only when the container at its VMID still carries its
installation: a container that took the VMID of a removed dependency is
neither started nor entered. A contract written before dependencies named
their installation takes it from the registry record of the dependency, keeps
working without one, and names them on the next stack update."""
import copy
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_restore_recovery as recovery  # noqa: E402
import oci_stack_native as native  # noqa: E402

HOOK = ROOT / "remote" / "stack_dependency_hook.sh"
DB = "11111111-2222-4333-8444-555555555555"
CACHE = "66666666-7777-4888-9999-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"

PCT = r"""#!/bin/bash
state=$STUB_STATE
id=${2:-}
case $1 in
  status) echo "status: $(cat "$state/$id.status")" ;;
  config)
    [[ -f $state/$id.status ]] || { [[ -f $state/$id.error ]] && cat "$state/$id.error" >&2; exit 2; }
    [[ -f $state/$id.noise ]] && cat "$state/$id.noise" >&2
    echo "arch: amd64"
    [[ -f $state/$id.notes ]] && echo "description: $(cat "$state/$id.notes")"
    [[ -f $state/$id.hostname ]] && echo "hostname: $(cat "$state/$id.hostname")"
    [[ -f $state/$id.net ]] && echo "net0: name=eth0,bridge=vmbr15,ip=10.77.5.31/24,type=veth"
    # Proxmox lists the environment of an OCI container separated by NUL bytes.
    [[ -f $state/$id.env ]] && { printf 'env: '; tr '\n' '\0' <"$state/$id.env"; echo; }
    exit 0
    ;;
  start) echo "start $id" >>"$state/calls"; echo running >"$state/$id.status" ;;
  set) echo "set $*" >>"$state/calls" ;;
  exec) echo "exec $*" >>"$state/calls" ;;
  *) exit 0 ;;
esac
"""

# The registry lock is held by another process while $STUB_STATE/registry-held exists.
FLOCK = r"""#!/bin/bash
if [[ $1 == -n && $* == *"instances/.lock"* && -e $STUB_STATE/registry-held ]]; then
  [[ $2 == -E ]] && exit "$3"
  exit 1
fi
exit 0
"""


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class HookChecksTheDependencyInstallation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "state"
        bin_dir = self.root / "bin"
        for directory in (self.state, bin_dir, self.root / "priv", self.root / "lock", self.root / "lxc"):
            directory.mkdir()
        stubs = {"pct": PCT, "sleep": "#!/bin/bash\nexit 0\n", "flock": FLOCK,
                 "install": '#!/bin/bash\ncp "${@: -2:1}" "${@: -1}"\n',
                 "lxc-info": "#!/bin/bash\necho 4242\n",
                 "nsenter": '#!/bin/bash\necho "nsenter $*" >>"$STUB_STATE/calls"\n',
                 "pvesm": ('#!/bin/bash\ncase $1 in\n  status) printf "Name Type Status\\nlocal dir active\\n" ;;\n'
                           '  path) echo "$STUB_STATE/hook.sh" ;;\nesac\n')}
        for name, body in stubs.items():
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        script = HOOK.read_text()
        for old, new in (("PATH=/usr/sbin:/usr/bin:/sbin:/bin", f"PATH={bin_dir}:{os.environ['PATH']}"),
                         ("/etc/pve/priv/", f"{self.root}/priv/"), ("/run/lock/", f"{self.root}/lock/"),
                         ("LXC_CONFIGS=/etc/pve/lxc", f"LXC_CONFIGS={self.root}/lxc")):
            script = script.replace(old, new)
        self.hook = self.root / "hook.sh"
        self.hook.write_text(script)
        for vmid in (110, 111, 112):
            (self.state / f"{vmid}.status").write_text("stopped\n")

    def contract(self, identities=True):
        dependencies = [
            {"vmid": 112, "label": "PostgreSQL", "healthcheck": {"type": "running", "timeout_seconds": 10}},
            {"vmid": 111, "label": "Valkey", "healthcheck": {"type": "running", "timeout_seconds": 10}}]
        if identities:
            dependencies[0]["installation_id"] = DB
            dependencies[1]["installation_id"] = CACHE
        return {"schema": 1, "dependencies": dependencies}

    def start(self, contract):
        (self.root / "priv" / "proxmenux-stack-110.json").write_text(json.dumps(contract))
        env = dict(os.environ, STUB_STATE=str(self.state), PROXMENUX_OCI_INSTANCE_ROOT=str(self.root / "instances"))
        return subprocess.run(["bash", str(self.hook), "110", "pre-start"], capture_output=True, text=True, env=env)

    def calls(self):
        path = self.state / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def notes(self, vmid, text):
        (self.state / f"{vmid}.notes").write_text(text + "\n")

    def test_dependencies_that_carry_their_installation_are_started(self):
        self.notes(112, f"proxmenux-instance={DB}")
        self.notes(111, f"Cache\nproxmenux-instance={CACHE} kept")
        result = self.start(self.contract())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["start 112", "start 111"])

    def test_a_container_that_took_the_vmid_is_not_started(self):
        self.notes(112, f"proxmenux-instance={DB}")
        for notes in (f"proxmenux-instance={OTHER}", "my own container", f"proxmenux-instance={CACHE}0"):
            with self.subTest(notes=notes):
                (self.state / "calls").unlink(missing_ok=True)
                (self.state / "112.status").write_text("stopped\n")
                self.notes(111, notes)
                result = self.start(self.contract())
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(result.stderr, r"Valkey \(CT 111\) (was replaced|is not confirmed)")
                self.assertNotIn("start 111", self.calls())

    def record(self, vmid, identity, hostname, primary=None, environment=None):
        directory = self.root / "instances" / str(vmid)
        directory.mkdir(parents=True)
        # The network device the stub gives a container with a "net" file.
        observed = (f"arch: amd64\ndescription: proxmenux-instance={identity}\nhostname: {hostname}\n"
                    "net0: name=eth0,bridge=vmbr15,ip=10.77.5.31/24,type=veth\n")
        if environment:
            observed += "env: " + "\0".join(environment) + "\n"
        record = {"schema_version": 1, "vmid": vmid, "installation_id": identity, "observed": {"config": observed}}
        if primary:
            record["stack_member"] = {"stack_id": OTHER, "primary_vmid": primary, "name": "cache"}
        (directory / "oci-compose.json").write_text(json.dumps(record))

    def test_a_dependency_whose_notes_lost_the_mark_is_still_started(self):
        # Notes edited in Proxmox: the registry still records the container as it is.
        self.notes(112, f"proxmenux-instance={DB}")
        self.notes(111, "Cache of the stack")
        (self.state / "111.net").touch()
        self.record(111, CACHE, "valkey")
        # Its name is the user's to change: its disks, network and image decide.
        for hostname in ("valkey", "renamed"):
            with self.subTest(hostname=hostname):
                (self.state / "calls").unlink(missing_ok=True)
                for vmid in (111, 112):
                    (self.state / f"{vmid}.status").write_text("stopped\n")
                (self.state / "111.hostname").write_text(hostname + "\n")
                result = self.start(self.contract())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.calls(), ["start 112", "start 111"])

    def test_an_unmarked_container_unlike_the_recorded_one_is_not_started(self):
        # Same name, but without the network device the record saw.
        self.notes(112, f"proxmenux-instance={DB}")
        (self.state / "111.hostname").write_text("valkey\n")
        self.record(111, CACHE, "valkey")
        result = self.start(self.contract())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Valkey (CT 111) is not confirmed: its Notes lost the proxmenux-instance mark", result.stderr)
        self.assertNotIn("start 111", self.calls())

    def test_a_marked_container_of_another_installation_is_replaced_even_with_a_record(self):
        self.notes(112, f"proxmenux-instance={DB}")
        self.notes(111, f"proxmenux-instance={OTHER}")
        (self.state / "111.hostname").write_text("valkey\n")
        self.record(111, CACHE, "valkey")
        result = self.start(self.contract())
        self.assertIn("Valkey (CT 111) was replaced: CT 111 carries another installation", result.stderr)
        self.assertNotIn("start 111", self.calls())

    def test_a_running_replacement_is_not_entered_for_its_check(self):
        self.notes(112, f"proxmenux-instance={DB}")
        (self.state / "111.status").write_text("running\n")
        (self.state / "111.net").touch()
        contract = self.contract()
        contract["dependencies"][1]["healthcheck"] = {"type": "tcp", "host": "10.77.5.31", "port": 6379,
                                                      "timeout_seconds": 10}
        result = self.start(contract)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(call.startswith("nsenter") for call in self.calls()))

    def test_a_contract_written_before_keeps_starting_its_dependencies(self):
        result = self.start(self.contract(identities=False))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["start 112", "start 111"])

    def test_a_contract_written_before_takes_the_installation_from_the_registry(self):
        self.record(111, CACHE, "valkey", primary=110)
        for notes, started in ((f"proxmenux-instance={CACHE}", True), (f"proxmenux-instance={OTHER}", False),
                               ("my own container", False)):
            with self.subTest(notes=notes):
                (self.state / "calls").unlink(missing_ok=True)
                for vmid in (111, 112):
                    (self.state / f"{vmid}.status").write_text("stopped\n")
                self.notes(111, notes)
                result = self.start(self.contract(identities=False))
                self.assertEqual(result.returncode == 0, started, result.stderr)
                self.assertEqual("start 111" in self.calls(), started)

    def test_a_record_of_another_stack_names_no_installation(self):
        self.record(111, CACHE, "valkey", primary=120)
        self.notes(111, "my own container")
        result = self.start(self.contract(identities=False))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["start 112", "start 111"])

    def test_the_copy_installed_before_these_checks_is_refreshed(self):
        self.assertIn("6f716096fd185affeb28f8e9502515a38456625602b606b863b6d40d36600f7c", HOOK.read_text())

    def test_the_copies_installed_before_the_installation_check_are_refreshed(self):
        for known in ("9305978dddce8726f1f119a29af208feadf6798a8e8cab74f887c30caa864d84",
                      "67e4eb4495bdf82eebc329759d329e7b3f1d5266a4d7e0ba845eba923a06b981"):
            self.assertIn(known, HOOK.read_text())

    def test_the_copy_with_the_installation_fallback_is_refreshed(self):
        self.assertIn("1821e4f07a3857d75aaa4019a2611ded907a08ada3912f64ace0e367f3e65d3a", HOOK.read_text())

    def test_an_unmarked_container_is_not_started_while_another_operation_holds_the_registry(self):
        # An installation killed before its rollback leaves its records installing;
        # the container the user later creates at a dependency VMID is not its member.
        for vmid, values in ((111, {"installation_id": CACHE}),
                             (110, {"installation_id": OTHER, "native_stack_intent": {"members": [
                                 {"name": "application", "vmid": 110}, {"name": "cache", "vmid": 111}]}})):
            directory = self.root / "instances" / str(vmid)
            directory.mkdir(parents=True)
            record = {"schema_version": 1, "vmid": vmid, "status": "installing", "observed": None, **values}
            (directory / "oci-compose.json").write_text(json.dumps(record))
        (self.root / "instances" / ".lock").touch()
        (self.state / "registry-held").touch()
        self.notes(112, f"proxmenux-instance={DB}")
        self.notes(111, "my own container")
        contract = self.contract()
        contract["dependencies"][1]["healthcheck"] = {"type": "exec", "argv": ["pg_isready"], "timeout_seconds": 10}
        result = self.start(contract)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Valkey (CT 111) is not confirmed", result.stderr)
        self.assertNotIn("start 111", self.calls())
        self.assertFalse(any(call.startswith("exec") for call in self.calls()))

    def test_the_environment_of_an_oci_container_is_read_without_a_warning(self):
        self.assertNotRegex(HOOK.read_text(), r"\$\(pct config")
        self.notes(112, f"proxmenux-instance={DB}")
        self.notes(111, "Cache of the stack")
        (self.state / "111.hostname").write_text("valkey\n")
        (self.state / "111.net").touch()
        for vmid in (111, 112):
            (self.state / f"{vmid}.env").write_text("PATH=/usr/bin:/bin\nHOME=/root")
        self.record(111, CACHE, "valkey", environment=["PATH=/usr/bin:/bin", "HOME=/root"])
        result = self.start(self.contract())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["start 112", "start 111"])
        self.assertEqual(result.stderr, "")

    def test_what_pct_writes_is_shown_only_when_it_fails(self):
        self.notes(112, f"proxmenux-instance={DB}")
        self.notes(111, f"proxmenux-instance={CACHE}")
        for vmid in (111, 112):
            (self.state / f"{vmid}.noise").write_text("WARNING: noise from pct\n")
        result = self.start(self.contract())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("noise from pct", result.stdout + result.stderr)
        (self.state / "111.status").unlink()
        (self.state / "111.error").write_text("ipcc_send_rec[1] failed: Connection refused\n")
        result = self.start(self.contract())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Valkey (CT 111) could not be read: ipcc_send_rec[1] failed: Connection refused", result.stderr)
        (self.state / "111.error").write_text("Configuration file 'nodes/pve/lxc/111.conf' does not exist\n")
        result = self.start(self.contract())
        self.assertIn("Dependency Valkey (CT 111) does not exist", result.stderr)

    def test_the_installed_contract_accepts_only_a_valid_installation(self):
        env = dict(os.environ, STUB_STATE=str(self.state))
        for identity, accepted in ((DB, True), ("x" * 36, False), (7, False)):
            with self.subTest(identity=identity):
                contract = self.contract()
                contract["dependencies"][0]["installation_id"] = identity
                spec = self.root / "spec.json"
                spec.write_text(json.dumps(contract))
                result = subprocess.run(["bash", str(self.hook), "--install", "110", str(spec)],
                                        capture_output=True, text=True, env=env)
                self.assertEqual(result.returncode == 0, accepted, result.stderr)


class StackUpdateKeepsTheInstallations(unittest.TestCase):
    def adapter(self):
        services = [{'vmid': 110, 'name': 'App', 'healthcheck': {'type': 'running', 'timeout_seconds': 10}},
                    {'vmid': 112, 'name': 'PostgreSQL', 'healthcheck': {'type': 'running', 'timeout_seconds': 10}},
                    {'vmid': 111, 'name': 'Valkey', 'healthcheck': {'type': 'running', 'timeout_seconds': 10}}]
        members = [{'vmid': 110, 'installation_id': OTHER, 'stack': {'deployment': {'services': services}}},
                   {'vmid': 112, 'installation_id': DB}, {'vmid': 111, 'installation_id': CACHE}]
        return native.NativeAdapter(Path('/registry/journal.json'), Path('/registry/journal.json'),
                                    {'primary_vmid': 110, 'members': members})

    def legacy(self):
        return {'schema': 1, 'stack': '', 'dependencies': [
            {'vmid': 112, 'label': 'PostgreSQL', 'healthcheck': {'type': 'running', 'timeout_seconds': 10}},
            {'vmid': 111, 'label': 'Valkey', 'healthcheck': {'type': 'running', 'timeout_seconds': 10}}]}

    def identified(self):
        contract = self.legacy()
        contract['dependencies'][0]['installation_id'] = DB
        contract['dependencies'][1]['installation_id'] = CACHE
        return contract

    def test_preflight_shape_accepts_both_and_nothing_else(self):
        adapter = self.adapter()
        expected = native.hook_dependencies(adapter.services.values(), 110, adapter.identities())
        self.assertEqual(expected, self.identified()['dependencies'])
        self.assertTrue(native.hook_contract_matches(self.legacy()['dependencies'], expected))
        self.assertTrue(native.hook_contract_matches(self.identified()['dependencies'], expected))
        wrong = self.identified()
        wrong['dependencies'][1]['installation_id'] = OTHER
        self.assertFalse(native.hook_contract_matches(wrong['dependencies'], expected))

    def write_contract(self, folder, value):
        path = Path(folder) / 'proxmenux-stack-110.json'
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        Path(folder).chmod(0o700)
        return path

    def test_an_older_contract_takes_the_installations(self):
        adapter = self.adapter()
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_contract(folder, self.legacy())
            with mock.patch.object(native, 'hook_contract_path', return_value=path):
                adapter.identify_hook_contract()
            self.assertEqual(json.loads(path.read_text()), self.identified())

    def test_a_contract_that_differs_otherwise_is_left_as_it_is(self):
        adapter = self.adapter()
        changed = self.legacy()
        changed['dependencies'][0]['label'] = 'Changed by hand'
        with tempfile.TemporaryDirectory() as folder:
            path = self.write_contract(folder, changed)
            with mock.patch.object(native, 'hook_contract_path', return_value=path):
                adapter.identify_hook_contract()
            self.assertEqual(json.loads(path.read_text()), changed)

    def test_the_contract_rebuilt_for_jobs_keeps_the_installations(self):
        adapter = self.adapter()
        adapter.services[111]['healthcheck'] = {'type': 'completed', 'timeout_seconds': 60, 'job': {}}
        legacy = self.legacy()
        legacy['dependencies'][1]['healthcheck'] = copy.deepcopy(adapter.services[111]['healthcheck'])
        adapter.plan['members'][0]['stack']['deployment']['services'] = list(copy.deepcopy(adapter.services).values())
        written = []
        path = SimpleNamespace(lstat=lambda: SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_uid=0),
                               read_text=lambda: json.dumps(legacy))
        with tempfile.TemporaryDirectory() as folder:
            adapter.journal = Path(folder) / 'journal.json'
            with mock.patch.object(native, 'hook_contract_path', return_value=path), \
                    mock.patch.object(adapter, 'state', return_value={'id': 'operation'}), \
                    mock.patch.object(native.instances, 'write'), \
                    mock.patch.object(native.instances, 'read', return_value={'installation_id': CACHE}), \
                    mock.patch.object(native.member_tx, 'owned', return_value=b'arch: amd64\n'), \
                    mock.patch.object(native.compose_jobs, 'job_spec_from_record', return_value={'bound': True}), \
                    mock.patch.object(native, 'write_hook_contract',
                                      side_effect=lambda target, value: written.append(value)):
                adapter._job_contract()
        self.assertEqual([item.get('installation_id') for item in written[-1]['dependencies']], [DB, CACHE])


class NewStacksWriteTheInstallations(unittest.TestCase):
    def test_the_contract_of_a_new_stack_names_each_dependency(self):
        text = (ROOT / "remote" / "install_generic_stack.py").read_text()
        spec = text[text.index("hook_spec = Path(tmp)/'lifecycle.json'"):text.index("stack_dependency_hook.sh','--install'")]
        self.assertIn("'installation_id':oci_instances.read(oci_instances.ROOT, s['vmid'])['installation_id']", spec)


class RestoredContractsKeepTheInstallations(unittest.TestCase):
    def contract(self, identity):
        return {'schema': 1, 'dependencies': [
            {'vmid': 120, 'label': 'DB', 'installation_id': identity,
             'healthcheck': {'type': 'running', 'timeout_seconds': 10}}]}

    def test_the_installation_must_be_the_one_restored_at_the_vmid(self):
        self.assertTrue(recovery.valid_contract(self.contract(DB), {120: DB}))
        self.assertFalse(recovery.valid_contract(self.contract(DB), {120: OTHER}))
        self.assertFalse(recovery.valid_contract(self.contract('not-a-uuid'), {120: DB}))
        # Only the VMIDs known: the shape is still checked.
        self.assertTrue(recovery.valid_contract(self.contract(DB), {120}))


class HookSharesTheIdentifyingConfiguration(unittest.TestCase):
    """The start hook decides whether an unmarked dependency is its container
    on the same configuration as the engine: disks, mount points, network
    and image, never Notes or hostname."""

    CONFIGS = (
        "arch: amd64\nhostname: db\nostype: debian\nrootfs: local-lvm:vm-111-disk-0,size=8G\n"
        "mp0: local-lvm:vm-111-disk-1,mp=/var/lib/postgresql/data,backup=1,size=8G\n"
        "mp1: /srv/media,mp=/media,ro=1\nunused0: local-lvm:vm-111-disk-2\n"
        "net0: name=eth0,bridge=vmbr15,gw=10.77.5.1,hwaddr=BC:24:11:AA:BB:CC,ip=10.77.5.31/24,type=veth\n"
        "net1: bridge=vmbr0,name=eth1,hwaddr=bc:24:11:00:00:01,ip=dhcp\n"
        "description: notes%0A\n[snapshot]\nrootfs: local-lvm:vm-111-disk-9\n",
        "arch: arm64\nhostname: other\nrootfs: local:111/vm-111-disk-0.raw,size=2G   \n",
    )

    def awk(self, config):
        script = HOOK.read_text()
        start = script.index("identifying() {")
        function = script[start:script.index("\n}\n", start) + 3]
        result = subprocess.run(["bash", "-c", function + "identifying"], input=config, capture_output=True,
                                text=True, env=dict(os.environ, LC_ALL="C"), check=True)
        return result.stdout.splitlines()

    def test_the_hook_reads_what_the_engine_reads(self):
        import oci_instances as instances
        for config in self.CONFIGS:
            with self.subTest(config=config):
                expected = sorted(f"{key}={value}" for key, value in instances._identifying(config).items())
                self.assertEqual(self.awk(config), expected)
                self.assertNotIn("hostname", " ".join(expected))


if __name__ == "__main__":
    unittest.main()
