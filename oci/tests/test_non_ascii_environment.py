"""Variables with accents (#790): a container configuration reads the same
whether its lines are UTF-8, as ProxMenux writes them, or Latin-1, as PVE
stores decoded characters; and Modify hands PVE the UTF-8 bytes."""

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_native_reads as native_reads
import oci_native_modify as native_modify

UTF8 = "lxc.environment.runtime: PROMPT=Que horas são?".encode()
LATIN1 = "lxc.environment.runtime: PROMPT=Que horas são?".encode("latin-1")


class ConfigText(unittest.TestCase):
    def test_utf8_stays_and_latin1_is_read_as_latin1(self):
        config = b"arch: amd64\n" + LATIN1 + b"\n" + UTF8 + b"\n"
        self.assertEqual(native_reads.pve_config_bytes(config), b"arch: amd64\n" + UTF8 + b"\n" + UTF8 + b"\n")
        self.assertEqual(native_reads.pve_config_bytes(UTF8), UTF8)


class FakeHelper:
    """A helper that answers one request with the configuration as the Perl
    worker sends it: one JSON character per byte."""
    def __init__(self, config):
        read, write = os.pipe()
        reply = {"id": 1, "ok": True, "result": config.decode("latin-1")}
        os.write(write, json.dumps(reply).encode() + b"\n")
        os.close(write)
        self.stdout = os.fdopen(read, "rb", buffering=0)
        self.stdin = open(os.devnull, "wb")

    def wait(self, timeout=None):
        return 0


class NativeRead(unittest.TestCase):
    def read(self, config):
        reader = native_reads.Reader()
        with patch.object(native_reads.subprocess, "Popen", return_value=FakeHelper(config)):
            return reader.read({"op": "config", "vmid": 112})

    def test_a_utf8_configuration_is_not_encoded_twice(self):
        self.assertEqual(self.read(b"arch: amd64\n" + UTF8 + b"\n"), b"arch: amd64\n" + UTF8 + b"\n")

    def test_a_latin1_line_comes_back_as_utf8(self):
        self.assertEqual(self.read(LATIN1 + b"\n"), UTF8 + b"\n")


class ModifyPayload(unittest.TestCase):
    def test_modify_sends_the_utf8_bytes_and_perl_keeps_them(self):
        sent = {}
        def run(command, input=None, **_):
            sent["input"] = input
            return type("Done", (), {"returncode": 0})()
        expected = b"arch: amd64\n"
        with patch.object(native_modify.resources, "CONFIG_DIR", Path("/nonexistent")), \
                patch.object(Path, "read_bytes", return_value=b"raw"), \
                patch.object(native_modify.instances, "command", return_value=expected), \
                patch.object(native_modify.instances, "identity", return_value="id"), \
                patch.object(native_modify.transaction, "log"), \
                patch.object(native_modify.subprocess, "run", side_effect=run):
            native_modify.set_config(112, "id", expected, {"env": "PROMPT=Que horas são?"})
        self.assertIn("PROMPT=Que horas são?".encode(), sent["input"])
        self.assertIn("JSON::PP->new->decode", native_modify.PERL_UPDATE)
        self.assertNotIn("decode_json", native_modify.PERL_UPDATE)


if __name__ == "__main__":
    unittest.main()
