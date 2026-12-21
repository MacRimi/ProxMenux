"""An image whose os-release names a distribution Proxmox VE does not set up
(#783, Docker Hardened Images: ID=dhi) is created as an unmanaged container,
the only kind PVE does not detect itself."""

import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_runtime

DHI = 'NAME="Docker Hardened Images (Alpine)"\nID="dhi"\nID_LIKE="alpine"\nVERSION_ID="3.24"\n'


def tar_bytes(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in files.items():
            if content is None:
                info = tarfile.TarInfo(name)
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
                continue
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def oci_archive(path, layers):
    blobs = {}
    def blob(data):
        digest = hashlib.sha256(data).hexdigest()
        blobs[f"blobs/sha256/{digest}"] = data
        return {"digest": f"sha256:{digest}", "size": len(data)}
    config = blob(json.dumps({"config": {}}).encode())
    descriptors = [dict(blob(tar_bytes(files)), mediaType="application/vnd.oci.image.layer.v1.tar") for files in layers]
    manifest = blob(json.dumps({"config": config, "layers": descriptors}).encode())
    with tarfile.open(path, "w") as archive:
        for name, data in {"index.json": json.dumps({"manifests": [manifest]}).encode(), **blobs}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


class Choice(unittest.TestCase):
    def test_only_a_distribution_pve_cannot_detect_is_unmanaged(self):
        choose = oci_runtime.choose_pve_ostype
        self.assertEqual(choose(DHI, {"lib/apk/db/installed"}), "unmanaged")
        self.assertEqual(choose('ID="alpine"\n', set()), "")
        self.assertEqual(choose('ID=rocky\n', set()), "")
        # PVE's own fallback finds a marker file, or there is no os-release.
        self.assertEqual(choose(DHI, {"etc/alpine-release"}), "")
        self.assertEqual(choose(None, set()), "")


class Archive(unittest.TestCase):
    def ostype(self, layers):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "image.tar"
            oci_archive(path, layers)
            return oci_runtime.image_pve_ostype(path)

    def test_a_docker_hardened_image_is_unmanaged(self):
        self.assertEqual(self.ostype([{"etc": None, "etc/os-release": DHI, "lib/apk/db/installed": "P:musl\n"}]),
                         "unmanaged")

    def test_the_top_layer_decides_and_a_marker_lets_pve_detect_it(self):
        self.assertEqual(self.ostype([{"etc/os-release": 'ID="alpine"\n'}, {"etc/os-release": DHI}]), "unmanaged")
        self.assertEqual(self.ostype([{"etc/os-release": DHI}, {"etc/alpine-release": "3.24\n"}]), "")
        self.assertEqual(self.ostype([{"etc/os-release": 'ID=debian\n'}]), "")


if __name__ == "__main__":
    unittest.main()
