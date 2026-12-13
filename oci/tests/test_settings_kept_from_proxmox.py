"""What the user set in Proxmox on an OCI container is what the rebuilt
container gets: a start command can be set and released again, the features
stay as they are, a user, working directory or stop signal takes the place of
the recipe's, and variables built from the address follow a new one."""

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src"), str(Path(__file__).resolve().parent)]

import oci_instances as instances  # noqa: E402
import oci_instance_reconcile as reconcile  # noqa: E402
import oci_instance_transaction as transaction  # noqa: E402
from oci_installation_state import parse_config  # noqa: E402
from test_start_command_check import BASE, build  # noqa: E402

BASE_CONFIG = ("arch: amd64\nhostname: app\nmemory: 1024\n"
               "net0: name=eth0,bridge=vmbr0,hwaddr=BC:24:11:00:00:01,ip=192.168.1.50/24,gw=192.168.1.1,type=veth\n"
               "ostype: debian\nrootfs: local-lvm:vm-900-disk-0,size=8G\nunprivileged: 1\n"
               "lxc.init.cwd: /app/backend\nlxc.init.uid: 0\nlxc.init.gid: 0\n")


TMPFS = {"container_path": "/run", "size_mb": 16, "owner_strategy": "image-user",
         "mount_options": ["rw", "nosuid", "nodev"]}


def record(config=BASE_CONFIG, deployment=None, template=None, archive=None):
    return {"vmid": 900, "installation_id": "id", "status": "installed",
            "template": template or {"proxmox": {"installer_profile": {}}},
            "deployment": deployment if deployment is not None else {},
            "observed": {"config": config, "config_sha256": transaction.sha(config.encode()),
                         "archive_path": archive}}


class StartCommandFollowsTheImageAgain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = Path(self.tmp.name, "image.tar")
        build(self.archive, [BASE])

    def changes(self, saved, added):
        return transaction.external_changes(saved, (BASE_CONFIG + added).encode())

    def test_a_command_deleted_in_proxmox_follows_the_image(self):
        before = BASE_CONFIG + "entrypoint: /usr/local/bin/custom\n"
        saved = record(before, {"custom_entrypoint": "/usr/local/bin/custom"}, archive=str(self.archive))
        self.assertEqual(transaction.external_changes(saved, BASE_CONFIG.encode()), {"entrypoint": None})

    def test_the_command_of_the_image_set_back_follows_the_image(self):
        before = BASE_CONFIG + "entrypoint: /usr/local/bin/custom\n"
        saved = record(before, {"custom_entrypoint": "/usr/local/bin/custom"}, archive=str(self.archive))
        # The image of the test runs "bash start.sh".
        for command in ("bash start.sh", "bash 'start.sh'"):
            with self.subTest(command=command):
                self.assertEqual(transaction.external_changes(saved, (BASE_CONFIG + f"entrypoint: {command}\n").encode()),
                                 {"entrypoint": None})

    def test_the_command_of_the_recipe_set_back_follows_the_image(self):
        template = {"proxmox": {"installer_profile": {"runtime": {"entrypoint": "/init --serve"}}}}
        saved = record(BASE_CONFIG + "entrypoint: /init --debug\n", {"custom_entrypoint": "/init --debug"},
                       template, archive=str(self.archive))
        self.assertEqual(self.changes(saved, "entrypoint: /init --serve\n"), {"entrypoint": None})
        template = {"proxmox": {"installer_profile": {"runtime": {"command": ["--port", "8080"]}}}}
        saved = record(deployment={}, template=template, archive=str(self.archive))
        # The image has no Entrypoint: the command of the recipe is all it runs.
        self.assertEqual(self.changes(saved, "entrypoint: --port 8080\n"), {"entrypoint": None})

    def test_another_command_is_kept_and_without_the_image_nothing_is_guessed(self):
        saved = record(archive=str(self.archive))
        self.assertEqual(self.changes(saved, "entrypoint: /bin/bash start.sh --verbose\n"),
                         {"entrypoint": "/bin/bash start.sh --verbose"})
        self.assertEqual(self.changes(record(archive=None), "entrypoint: bash start.sh\n"),
                         {"entrypoint": "bash start.sh"})
        self.assertEqual(self.changes(record(archive=str(Path(self.tmp.name, "gone.tar"))), "entrypoint: bash start.sh\n"),
                         {"entrypoint": "bash start.sh"})

    def test_adopting_the_release_stops_keeping_the_command(self):
        before = BASE_CONFIG + "entrypoint: /usr/local/bin/custom\n"
        saved = record(before, {"custom_entrypoint": "/usr/local/bin/custom"}, archive=str(self.archive))
        deployment = copy.deepcopy(saved["deployment"])
        reconcile.adopt_settings(saved, BASE_CONFIG.encode(), deployment)
        self.assertNotIn("custom_entrypoint", deployment)
        candidate = {"deployment": deployment}
        self.assertNotIn("entrypoint", transaction.kept_settings(saved, candidate, parse_config(b"entrypoint: /x\n")))

    def test_a_released_command_is_not_reported_as_kept(self):
        import oci_update_current as update_current
        self.assertEqual(update_current.kept_settings({"entrypoint": None}, {}), [])
        self.assertEqual(update_current.kept_settings({"entrypoint": "/x"}, {"custom_entrypoint": "/x"}),
                         ["Start command"])

    def test_the_preflight_releases_it_too(self):
        desired = {"custom_entrypoint": "/usr/local/bin/custom"}
        target = dict(desired)
        transaction.take_adopted(target, "custom_entrypoint", None)
        self.assertEqual(target, {})
        transaction.take_adopted(target, "custom_entrypoint", "/x")
        self.assertEqual(target, {"custom_entrypoint": "/x"})


class FeaturesStayAsTheUserLeftThem(unittest.TestCase):
    def kept(self, cfg, saved_features=("nesting=1", "keyctl=1"), new_features=None, security_changed=True):
        saved = {"deployment": {"features": list(saved_features), "security": {"sysctls": []}}}
        new = {"deployment": {"features": list(new_features or saved_features),
                              "security": {"sysctls": [{"name": "net.core.somaxconn"}]} if security_changed else {"sysctls": []}}}
        return transaction.kept_settings(saved, new, parse_config(cfg))["features"]

    def test_catalog_options_in_modify_keep_the_live_features(self):
        self.assertEqual(self.kept(b"features: fuse=1,mount=nfs;cifs,nesting=0\n"), "fuse=1,mount=nfs;cifs,nesting=0")

    def test_features_removed_in_proxmox_stay_removed(self):
        self.assertEqual(self.kept(b"memory: 512\n"), "")

    def test_a_newer_recipe_only_adds_what_it_needs(self):
        self.assertEqual(self.kept(b"features: nesting=0,fuse=1\n", new_features=("nesting=1", "keyctl=1", "mknod=1")),
                         "nesting=0,fuse=1,mknod=1")
        self.assertEqual(transaction.with_features("keyctl=0,fuse=1", ["keyctl=1"]), "fuse=1,keyctl=1")

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
    def test_the_installer_deletes_the_features_when_there_were_none(self):
        installer = (ROOT / "remote/install_oci.sh").read_text()
        import re
        function = re.search(r"^apply_kept_settings\(\) \{\n.*?^\}\n", installer, re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as name:
            deployment, calls = Path(name, "deployment.json"), Path(name, "calls")
            deployment.write_text(json.dumps({"kept_proxmox_settings": {"features": ""}}))
            script = ("pct() { printf '%s ' \"$@\" >> \"$CALLS\"; printf '\\n' >> \"$CALLS\"; }\n"
                      "oci_quiet() { \"$@\"; }\ntranslate() { printf '%s' \"$1\"; }\n"
                      "die() { printf '%s\\n' \"$*\" >&2; exit 1; }\n")
            done = subprocess.run(["bash", "-euc", script + function + "\napply_kept_settings"],
                                  env=dict(os.environ, VMID="900", DEPLOYMENT_FILE=str(deployment), CALLS=str(calls)),
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(calls.read_text().split(), ["set", "900", "--delete", "features"])

    def test_a_stack_member_deletes_them_the_same_way(self):
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        self.assertIn("if key in ('tags', 'features') and not value:", source)


class UserGroupDirectoryAndSignalSetInProxmox(unittest.TestCase):
    def test_the_lines_changed_by_the_user_are_kept_and_the_recipe_ones_are_not(self):
        saved = record()
        config = BASE_CONFIG.replace("lxc.init.uid: 0", "lxc.init.uid: 1001").replace(
            "lxc.init.cwd: /app/backend", "lxc.init.cwd: /srv") + "lxc.signal.halt: SIGTERM\nlxc.hook.mount: /x\n"
        self.assertEqual(transaction.custom_lxc(saved, config.encode()),
                         ["lxc.init.cwd: /srv", "lxc.init.uid: 1001", "lxc.signal.halt: SIGTERM"])

    def test_the_change_is_adopted_instead_of_refused(self):
        saved = record()
        config = BASE_CONFIG.replace("lxc.init.uid: 0", "lxc.init.uid: 1001").encode()
        deployment = {}
        reconcile.adopt_settings(saved, config, deployment)
        self.assertEqual(deployment["custom_lxc"], ["lxc.init.uid: 1001"])

    def test_a_value_the_installer_would_refuse_stops_before_anything_is_stopped(self):
        for line in ("lxc.init.uid: root", "lxc.init.groups: wheel", "lxc.init.cwd: relative",
                     "lxc.signal.halt: TERM"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                transaction.check_lxc_overrides({"custom_lxc": [line]})
        transaction.check_lxc_overrides({"custom_lxc": ["lxc.init.uid: 1001", "lxc.init.groups: 44,993",
                                                        "lxc.init.cwd: /srv", "lxc.signal.halt: SIGINT",
                                                        "lxc.cgroup2.devices.allow: c 1:1 rwm"]})

    def test_a_user_or_group_the_installer_cannot_give_stops_before_anything_is_stopped(self):
        for line in ("lxc.init.uid: 65536", "lxc.init.gid: 100000"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                transaction.check_lxc_overrides({"custom_lxc": [line]})
        # Groups an unprivileged container does not map.
        with self.assertRaises(ValueError):
            transaction.check_lxc_overrides({"custom_lxc": ["lxc.init.groups: 44,70000"]})
        transaction.check_lxc_overrides({"custom_lxc": ["lxc.init.groups: 44,70000"],
                                         "security": {"unprivileged": False}})
        transaction.check_lxc_overrides({"custom_lxc": ["lxc.init.uid: 65535"]})

    def test_the_application_user_is_checked_once_every_setting_is_applied(self):
        import oci_mount_idmap as idmap
        config = b"lxc.init.uid: 70000\nlxc.init.gid: 70000\n"
        puid = {"environment": [{"name": "PUID", "value": "1000"}, {"name": "PGID", "value": "1000"}]}
        self.assertEqual(idmap.application_ids(puid, None, config), (1000, 1000))
        with self.assertRaises(ValueError):
            idmap.application_ids({}, None, config)
        owner = {"proxmox": {"installer_profile": {"volume_owner": {"uid": 70000}}}}
        with self.assertRaises(ValueError):
            idmap.application_ids(puid, owner, None)

    def test_a_container_idmap_points_to_modify(self):
        config = (BASE_CONFIG + "lxc.idmap: u 0 100000 65536\n").encode()
        with self.assertRaises(ValueError) as refused:
            transaction.external_changes(record(), config)
        self.assertIn("Mount user mapping (idmap)", str(refused.exception))
        with self.assertRaises(ValueError) as refused:
            transaction.refuse_container_idmap(["lxc.idmap"])
        self.assertIn("lxc.idmap", str(refused.exception))
        transaction.refuse_container_idmap(["lxc.mount.auto"])

    def test_the_tmpfs_of_the_image_user_follows_the_user_set_in_proxmox(self):
        deployment = {"vmid": 900, "rootfs": {"storage": "local-lvm", "size_gb": 8}, "mounts": [],
                      "tmpfs_mounts": [TMPFS], "custom_lxc": ["lxc.init.uid: 1500"]}
        rebuilt = (b"rootfs: local-lvm:vm-900-disk-0,size=8G\nunprivileged: 1\n"
                   b"lxc.init.uid: 1500\nlxc.init.gid: 1000\n"
                   b"lxc.mount.entry: tmpfs run tmpfs rw,nosuid,nodev,uid=1500,gid=1000,size=16M,create=dir 0 0\n")
        # The rebuilt container, rendered after the user line took the place
        # of the recipe's.
        transaction.check_runtime_mounts(rebuilt, deployment)
        transaction.gpu_devices.check(rebuilt, deployment)
        # Before that rebuild, the tmpfs still has the owner of the saved
        # configuration while the user in Proxmox is already another one.
        live = rebuilt.replace(b"uid=1500", b"uid=1000").replace(b"lxc.init.uid: 1500", b"lxc.init.uid: 1600")
        stripped = transaction.runtime_settings.without_custom_lxc(live, deployment)
        with self.assertRaises(ValueError):
            transaction.runtime_settings.check(stripped, deployment, 900)
        rendered = transaction.runtime_settings.rendered_ids(stripped)
        self.assertEqual(rendered, [b"lxc.init.uid: 1000\nlxc.init.gid: 1000\n"])
        transaction.runtime_settings.check(stripped, deployment, 900, *rendered)
        transaction.gpu_devices.check(stripped, deployment, *rendered)
        # The rest of a tmpfs line is still checked.
        changed = stripped.replace(b"size=16M", b"size=64M")
        with self.assertRaises(ValueError):
            transaction.runtime_settings.check(changed, deployment, 900, *transaction.runtime_settings.rendered_ids(changed))

    def test_a_restored_container_keeps_the_tmpfs_owner_it_had_before_the_operation(self):
        deployment = {"vmid": 900, "rootfs": {"storage": "local-lvm", "size_gb": 8}, "mounts": [],
                      "tmpfs_mounts": [TMPFS], "custom_lxc": ["lxc.init.uid: 1600"]}
        before = (b"rootfs: local-lvm:vm-900-disk-0,size=8G\nunprivileged: 1\n"
                  b"lxc.init.uid: 1600\nlxc.init.gid: 1000\n"
                  b"lxc.mount.entry: tmpfs run tmpfs rw,nosuid,nodev,uid=1000,gid=1000,size=16M,create=dir 0 0\n")
        state = {"before_config": before.decode()}
        ids = transaction.runtime_settings.recovery_ids(state)
        transaction.check_runtime_mounts(before, deployment, *ids)
        transaction.gpu_devices.check(before, deployment, *ids)
        with self.assertRaises(ValueError):
            transaction.check_runtime_mounts(before, deployment)
        source = (ROOT / "remote/oci_instance_transaction.py").read_text()
        self.assertIn("check_runtime_mounts(config, record['deployment'], *restored_ids)", source)

    def test_only_the_lines_added_by_the_user_are_taken_out_of_what_is_checked(self):
        deployment = {"custom_lxc": ["lxc.init.uid: 1500", "lxc.cgroup2.devices.allow: c 1:1 rwm"]}
        config = b"lxc.init.uid: 1500\nlxc.cgroup2.devices.allow: c 1:1 rwm\n"
        self.assertEqual(transaction.runtime_settings.without_custom_lxc(config, deployment), b"lxc.init.uid: 1500\n")

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq are needed")
    def test_the_installer_replaces_the_recipe_line_instead_of_adding_another(self):
        installer = (ROOT / "remote/install_oci.sh").read_text()
        import re
        functions = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", installer, re.M | re.S).group(0)
                            for name in ("set_lxc_directive", "is_lxc_override", "apply_lxc_overrides",
                                         "apply_kept_settings"))
        with tempfile.TemporaryDirectory() as name:
            conf, deployment = Path(name, "900.conf"), Path(name, "deployment.json")
            conf.write_text("arch: amd64\nlxc.init.uid: 0\nlxc.init.cwd: /app\nlxc.signal.halt: SIGPWR\n")
            deployment.write_text(json.dumps({"custom_lxc": [
                "lxc.init.uid: 1001", "lxc.init.cwd: /srv", "lxc.cgroup2.devices.allow: c 1:1 rwm"]}))
            script = ("oci_quiet() { \"$@\"; }\ntranslate() { printf '%s' \"$1\"; }\n"
                      "die() { printf '%s\\n' \"$*\" >&2; exit 1; }\n")
            done = subprocess.run(["bash", "-euc", script + functions + "\napply_lxc_overrides\napply_kept_settings"],
                                  env=dict(os.environ, VMID="900", CONF=str(conf), DEPLOYMENT_FILE=str(deployment)),
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            lines = conf.read_text().splitlines()
        self.assertEqual(sorted(lines), sorted(["arch: amd64", "lxc.signal.halt: SIGPWR", "lxc.init.uid: 1001",
                                                "lxc.init.cwd: /srv", "lxc.cgroup2.devices.allow: c 1:1 rwm"]))


class ManageAndUpdateAdoptThem(unittest.TestCase):
    """The same changes through the adoption OCI Manage and an update run."""

    def propose(self, saved, config, check=False):
        from test_update_adopts_proxmox_changes import MARKER
        patches = [patch.object(reconcile.instances, "identity", return_value=MARKER),
                   patch.object(reconcile.instances, "location", return_value=Path(__file__)),
                   patch.object(reconcile.accelerators, "capture", return_value={}),
                   patch.object(reconcile.host_mounts, "capture_sources", return_value={})]
        if not check:
            patches.append(patch.object(reconcile.transaction, "preflight"))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return reconcile.propose(saved, config)

    def saved(self, extra=b""):
        from test_update_adopts_proxmox_changes import SAVED, record as n8n
        saved = n8n()
        config = SAVED + b"net0: name=eth0,bridge=vmbr0,hwaddr=BC:24:11:00:00:01,ip=dhcp,type=veth\nunprivileged: 1\nlxc.init.uid: 1000\nlxc.init.gid: 1000\nlxc.signal.halt: SIGTERM\n" + extra
        saved["observed"].update(config=config.decode(), config_sha256=transaction.sha(config))
        saved["observed"]["image"]["defaults"] = {}
        saved["deployment"]["network"] = {"bridge": "vmbr0", "ipv4": "dhcp", "gateway": None, "firewall": False}
        return saved, config

    def test_a_user_set_in_proxmox_is_adopted_and_checked(self):
        saved, config = self.saved()
        changed = config.replace(b"lxc.init.uid: 1000", b"lxc.init.uid: 1500")
        proposal = self.propose(saved, changed, check=True)
        self.assertEqual(proposal["candidate"]["deployment"]["custom_lxc"], ["lxc.init.uid: 1500"])
        with self.assertRaises(ValueError):
            self.propose(saved, config.replace(b"lxc.init.uid: 1000", b"lxc.init.uid: nobody"), check=True)

    def test_a_user_set_in_proxmox_passes_the_check_of_a_tmpfs_owned_by_the_image_user(self):
        run = b"lxc.mount.entry: tmpfs run tmpfs rw,nosuid,nodev,uid=1000,gid=1000,size=16M,create=dir 0 0\n"
        saved, config = self.saved(run)
        saved["deployment"]["tmpfs_mounts"] = [TMPFS]
        changed = config.replace(b"lxc.init.uid: 1000", b"lxc.init.uid: 1500")
        proposal = self.propose(saved, changed, check=True)
        self.assertEqual(proposal["candidate"]["deployment"]["custom_lxc"], ["lxc.init.uid: 1500"])

    def test_the_review_names_the_raw_lines_taken(self):
        saved, config = self.saved()
        changed = config.replace(b"lxc.init.uid: 1000", b"lxc.init.uid: 1500") + b"lxc.cgroup2.devices.allow: c 1:1 rwm\n"
        proposal = self.propose(saved, changed)
        self.assertEqual(proposal["details"], ["lxc.init.uid: 1500 (added in Proxmox)",
                                               "lxc.cgroup2.devices.allow: c 1:1 rwm (added in Proxmox)"])
        saved["deployment"]["custom_lxc"] = ["lxc.init.uid: 1500", "lxc.cgroup2.devices.allow: c 1:1 rwm"]
        saved["observed"].update(config=changed.decode(), config_sha256=transaction.sha(changed))
        again = changed.replace(b"lxc.init.uid: 1500", b"lxc.init.uid: 1600").replace(
            b"lxc.cgroup2.devices.allow: c 1:1 rwm\n", b"")
        self.assertEqual(self.propose(saved, again)["details"], [
            "lxc.init.uid: 1600 (value changed in Proxmox)",
            "lxc.cgroup2.devices.allow: c 1:1 rwm (removed in Proxmox)"])

    def test_a_user_or_stop_signal_deleted_in_proxmox_follows_the_oci_compose_again(self):
        saved, config = self.saved()
        proposal = self.propose(saved, config.replace(b"lxc.signal.halt: SIGTERM\n", b""), check=True)
        self.assertNotIn("custom_lxc", proposal["candidate"]["deployment"])
        self.assertEqual(proposal["details"], ["lxc.signal.halt: removed in Proxmox; the value of the oci-compose is used again"])
        # The same through a member whose settings are adopted as they are.
        self.assertEqual(transaction.external_changes(saved, config.replace(b"lxc.signal.halt: SIGTERM\n", b"")), {})
        saved["deployment"]["custom_lxc"] = ["lxc.init.uid: 1500"]
        overridden = config.replace(b"lxc.init.uid: 1000", b"lxc.init.uid: 1500")
        saved["observed"].update(config=overridden.decode(), config_sha256=transaction.sha(overridden))
        released = self.propose(saved, overridden.replace(b"lxc.init.uid: 1500\n", b""), check=True)
        self.assertNotIn("custom_lxc", released["candidate"]["deployment"])
        self.assertEqual(released["details"], ["lxc.init.uid: removed in Proxmox; the value of the oci-compose is used again"])

    def test_a_container_idmap_is_refused_with_the_way_to_do_it(self):
        saved, config = self.saved()
        with self.assertRaises(ValueError) as refused:
            self.propose(saved, config + b"lxc.idmap: u 0 100000 65536\nlxc.idmap: g 0 100000 65536\n")
        self.assertIn("OCI Modify", str(refused.exception))

    def test_a_start_command_deleted_in_proxmox_is_released(self):
        saved, config = self.saved(b"entrypoint: /usr/local/bin/custom\n")
        saved["deployment"]["custom_entrypoint"] = "/usr/local/bin/custom"
        proposal = self.propose(saved, config.replace(b"entrypoint: /usr/local/bin/custom\n", b""))
        self.assertNotIn("custom_entrypoint", proposal["candidate"]["deployment"])


class VariablesFollowTheAddress(unittest.TestCase):
    TEMPLATE = "@CONTAINER_ADDRESS@:3000"

    def deployment(self, value="192.168.1.50:3000", ipv4="192.168.1.60/24"):
        return {"network": {"ipv4": ipv4},
                "environment": [{"name": "HOMEPAGE_ALLOWED_HOSTS", "value": value, "sensitive": False,
                                 "address_template": self.TEMPLATE, "address": "192.168.1.50"},
                                {"name": "TZ", "value": "Europe/Madrid"}]}

    def test_a_new_fixed_address_is_taken(self):
        deployment = self.deployment()
        self.assertEqual(instances.follow_address(deployment), ["HOMEPAGE_ALLOWED_HOSTS"])
        self.assertEqual(deployment["environment"][0]["value"], "192.168.1.60:3000")
        self.assertEqual(deployment["environment"][0]["address"], "192.168.1.60")
        self.assertEqual(deployment["environment"][1], {"name": "TZ", "value": "Europe/Madrid"})
        # Once followed there is nothing more to do.
        self.assertEqual(instances.follow_address(deployment), [])

    def test_a_value_changed_by_hand_is_left_as_the_user_wrote_it(self):
        deployment = self.deployment("home.example.org,192.168.1.50:3000")
        self.assertEqual(instances.follow_address(deployment), [])
        self.assertEqual(deployment["environment"][0]["value"], "home.example.org,192.168.1.50:3000")

    def test_dhcp_or_no_template_changes_nothing(self):
        for deployment in (self.deployment(ipv4="dhcp"), {"network": {"ipv4": "192.168.1.60/24"},
                                                          "environment": [{"name": "A", "value": "192.168.1.50"}]}):
            before = copy.deepcopy(deployment)
            self.assertEqual(instances.follow_address(deployment), [])
            self.assertEqual(deployment, before)

    def test_a_value_set_to_the_new_address_by_hand_goes_on_following(self):
        deployment = self.deployment("192.168.1.60:3000")
        self.assertEqual(instances.follow_address(deployment), [])
        self.assertEqual(deployment["environment"][0]["address"], "192.168.1.60")
        deployment["network"]["ipv4"] = "192.168.1.70/24"
        self.assertEqual(instances.follow_address(deployment), ["HOMEPAGE_ALLOWED_HOSTS"])
        self.assertEqual(deployment["environment"][0]["value"], "192.168.1.70:3000")

    def earlier(self, value="192.168.1.50:3000", net="ip=192.168.1.50/24"):
        """An installation made before the pattern of its variables was recorded."""
        template = {"container_contract": {"environment": [
            {"name": "HOMEPAGE_ALLOWED_HOSTS", "container_address": self.TEMPLATE}]}, "proxmox": {"installer_profile": {}}}
        deployment = {"network": {"bridge": "vmbr0", "ipv4": net.split("=", 1)[1], "gateway": "192.168.1.1"},
                      "environment": [{"name": "HOMEPAGE_ALLOWED_HOSTS", "value": value, "sensitive": False}]}
        return record(BASE_CONFIG.replace("ip=192.168.1.50/24", net), deployment, template)

    def test_an_earlier_installation_follows_an_address_changed_in_proxmox(self):
        saved = self.earlier()
        config = BASE_CONFIG.replace("ip=192.168.1.50/24", "ip=192.168.1.60/24").encode()
        deployment = copy.deepcopy(saved["deployment"])
        reconcile.adopt_settings(saved, config, deployment)
        item = deployment["environment"][0]
        self.assertEqual((item["value"], item["address_template"], item["address"]),
                         ("192.168.1.50:3000", self.TEMPLATE, "192.168.1.50"))
        # The adopted record no longer shows the address it had; what it
        # recorded is enough for the update.
        adopted = dict(saved, deployment=deployment,
                       observed=dict(saved["observed"], config=config.decode()))
        with patch.object(transaction.usb_passthrough, "migrated", side_effect=lambda devices: devices):
            candidate = transaction.candidate_contract(adopted, "update")
        self.assertEqual(candidate["deployment"]["environment"][0]["value"], "192.168.1.60:3000")

    def test_an_earlier_installation_follows_an_address_changed_in_modify(self):
        saved = self.earlier()
        desired = copy.deepcopy(saved["deployment"])
        desired["network"]["ipv4"] = "192.168.1.60/24"
        self.assertEqual(instances.follow_address(desired, saved["template"], saved), ["HOMEPAGE_ALLOWED_HOSTS"])
        self.assertEqual(desired["environment"][0]["value"], "192.168.1.60:3000")

    def test_an_earlier_value_typed_by_hand_or_given_by_dhcp_is_left_as_it_is(self):
        for saved in (self.earlier("192.168.1.99:3000"), self.earlier("192.168.1.80:3000", "ip=dhcp")):
            with self.subTest(value=saved["deployment"]["environment"][0]["value"]):
                desired = copy.deepcopy(saved["deployment"])
                desired["network"]["ipv4"] = "192.168.1.60/24"
                before = copy.deepcopy(desired["environment"])
                self.assertEqual(instances.follow_address(desired, saved["template"], saved), [])
                self.assertEqual(desired["environment"], before)

    def test_only_the_variables_that_followed_are_named(self):
        import oci_update_current as update_current
        saved = {"deployment": self.deployment()}
        desired = {"deployment": self.deployment()}
        instances.follow_address(desired["deployment"])
        edited = {"deployment": self.deployment("home.example.org:3000")}
        with patch.object(update_current, "msg_info2") as shown:
            update_current.report_own_address(saved, edited)
            shown.assert_not_called()
            update_current.report_own_address(saved, desired)
            self.assertIn("HOMEPAGE_ALLOWED_HOSTS", shown.call_args[0][0])

    def test_the_address_given_at_the_end_of_the_installation_is_recorded_with_its_template(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = instances.location(root, 900)
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"schema_version": 1, "vmid": 900, "installation_id": "00000000-0000-4000-8000-000000000000", "status": "installing", "deployment": {
                "environment": [{"name": "HOMEPAGE_ALLOWED_HOSTS", "value": self.TEMPLATE}]}}))
            with patch.object(instances, "observe", return_value={"config": ""}):
                instances.finish(root, 900, "archive", "digest", "192.168.1.70")
            saved = json.loads(path.read_text())["deployment"]["environment"][0]
        self.assertEqual(saved, {"name": "HOMEPAGE_ALLOWED_HOSTS", "value": "192.168.1.70:3000",
                                 "address_template": self.TEMPLATE, "address": "192.168.1.70"})

    def test_an_address_adopted_from_proxmox_reaches_the_new_container(self):
        saved = record(deployment=self.deployment(ipv4="192.168.1.50/24"),
                       template={"container_contract": {}, "proxmox": {"installer_profile": {}}})
        saved["deployment"]["network"].update(bridge="vmbr0", gateway="192.168.1.1")
        config = BASE_CONFIG.replace("ip=192.168.1.50/24", "ip=192.168.1.60/24").encode()
        deployment = copy.deepcopy(saved["deployment"])
        reconcile.adopt_settings(saved, config, deployment)
        self.assertEqual(deployment["network"]["ipv4"], "192.168.1.60/24")
        adopted = dict(saved, deployment=deployment)
        with patch.object(transaction.usb_passthrough, "migrated", side_effect=lambda devices: devices):
            candidate = transaction.candidate_contract(adopted, "update")
        self.assertEqual(candidate["deployment"]["environment"][0]["value"], "192.168.1.60:3000")
        # The record is not changed until the operation applies it.
        self.assertEqual(adopted["deployment"]["environment"][0]["value"], "192.168.1.50:3000")

    def test_a_fixed_address_chosen_at_installation_is_recorded_with_its_template(self):
        from proxmenux_oci.catalog import Catalog
        from proxmenux_oci.installer import DEFAULT_MODE, build_deployment
        from test_advanced_flow_order import RecordingUI, addresses, storages
        with patch("proxmenux_oci.i18n.language", return_value="en"), \
                patch("proxmenux_oci.installer.host.storages", side_effect=storages), \
                patch("proxmenux_oci.installer.host.bridges", return_value=[{"iface": "vmbr0", "cidr": "192.168.1.10/24"}]), \
                patch("proxmenux_oci.installer.host.timezone", return_value="Europe/Madrid"), \
                patch("proxmenux_oci.installer.host.gpus", return_value={"intel": [], "amd": [], "nvidia": False}), \
                patch("proxmenux_oci.installer.access.ask_ipv4", return_value=("192.168.1.50/24", "192.168.1.1")), \
                patch("proxmenux_oci.installer.access.ask_addresses", side_effect=addresses):
            plan = build_deployment(Catalog(ROOT).compose("homepage"), RecordingUI(), DEFAULT_MODE)
        item = next(e for e in plan["environment"] if e["name"] == "HOMEPAGE_ALLOWED_HOSTS")
        self.assertEqual(item["value"], "192.168.1.50:3000")
        self.assertEqual((item["address_template"], item["address"]), (self.TEMPLATE, "192.168.1.50"))


if __name__ == "__main__":
    unittest.main()
