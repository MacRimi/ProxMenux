"""The App status of a standalone OCI application says when its second
network device is not host-managed, the mistake that leaves it without an
address; Modify offers the fix."""
import json
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
ENGINE = SCRIPTS.parents[1] / "oci" / "remote"
sys.path.insert(0, str(SCRIPTS))
import oci_instance_info

APP = "83e373f2-5ccc-4548-9b89-22d0956d1c77"
NET0 = "net0: name=eth0,bridge=vmbr0,host-managed=1,ip=dhcp,type=veth"


class UnmanagedNetworkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target, value in (("ROOT", str(self.root)), ("ENGINE_REMOTE", str(ENGINE))):
            patcher = patch.object(oci_instance_info, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(oci_instance_info.oci_console_logs, "configured_log", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def info(self, config, **record):
        folder = self.root / "120"
        folder.mkdir(exist_ok=True)
        (folder / "oci-compose.json").write_text(json.dumps(
            {"vmid": 120, "installation_id": APP, "status": "installed", "deployment": {}, **record}))
        with patch.object(oci_instance_info, "_installation", return_value=APP), \
                patch.object(oci_instance_info, "_config", return_value=config):
            return oci_instance_info.info(120)

    def test_a_second_device_without_host_managed_is_reported(self):
        result = self.info(f"{NET0}\nnet1: name=eth1,bridge=vmbr5,ip=10.20.0.5/24,type=veth\n")
        self.assertTrue(result["unmanaged_network"])

    def test_a_host_managed_device_or_none_is_not(self):
        for config in (f"{NET0}\n", f"{NET0}\nnet1: name=eth1,bridge=vmbr5,host-managed=1,ip=10.20.0.5/24\n"):
            self.assertNotIn("unmanaged_network", self.info(config))

    def test_a_suite_member_gets_its_device_from_its_installer(self):
        config = f"{NET0}\nnet1: name=eth1,bridge=vmbr5,ip=10.20.0.5/24\n"
        self.assertNotIn("unmanaged_network", self.info(config, deployment={"stack_managed": False}))


if __name__ == "__main__":
    unittest.main()
