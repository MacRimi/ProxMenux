"""The official cloud images ProxMenux creates virtual machines from: every
image names an https source and a checksum its distribution publishes, and
the checksum is found in each form the distributions write it."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "vm"))

import cloud_images  # noqa: E402

SHA256 = "a" * 64
SHA512 = "b" * 128


class Catalog(unittest.TestCase):
    def test_every_image_names_an_https_source_and_its_checksum(self):
        ids = [image["id"] for image in cloud_images.images()]
        self.assertEqual(len(ids), len(set(ids)))
        for image in cloud_images.images():
            with self.subTest(image=image["id"]):
                self.assertIn("amd64", image["arch"])
                self.assertRegex(image["user"], r"^[a-z_][a-z0-9_-]*$")
                for spec in image["arch"].values():
                    self.assertIn(spec["algo"], cloud_images.ALGORITHMS)
                    source = spec.get("url") or spec.get("index")
                    self.assertTrue(source.startswith("https://"), source)
                    self.assertTrue(any(key in spec for key in ("sums", "sums_suffix", "sums_pattern")))
                    if "sums" in spec:
                        self.assertTrue(spec["sums"].startswith("https://"))
                    if "index" in spec:
                        self.assertIn("pattern", spec)


class Checksums(unittest.TestCase):
    def test_gnu_bsd_and_bare_forms(self):
        gnu = f"{SHA512}  debian-13-genericcloud-amd64.qcow2\n{'c' * 128}  other.qcow2\n"
        self.assertEqual(cloud_images.expected_hash(gnu, "debian-13-genericcloud-amd64.qcow2", "sha512"), SHA512)
        binary = f"{SHA256} *ubuntu-24.04-server-cloudimg-amd64.img\n"
        self.assertEqual(cloud_images.expected_hash(binary, "ubuntu-24.04-server-cloudimg-amd64.img", "sha256"), SHA256)
        bsd = f"# Rocky: 649199616 bytes\nSHA256 (Rocky-9.qcow2) = {SHA256.upper()}\n"
        self.assertEqual(cloud_images.expected_hash(bsd, "Rocky-9.qcow2", "sha256"), SHA256)
        self.assertEqual(cloud_images.expected_hash(SHA512 + "\n", "alpine.qcow2", "sha512"), SHA512)

    def test_a_missing_wrong_or_ambiguous_checksum_is_refused(self):
        for text, name, algo in ((f"{SHA256}  other.qcow2\n", "image.qcow2", "sha256"),
                                 (f"{SHA256}  image.qcow2\n", "image.qcow2", "sha512"),
                                 (f"{SHA256}  image.qcow2\n{'d' * 64}  image.qcow2\n", "image.qcow2", "sha256")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                cloud_images.expected_hash(text, name, algo)


class Resolution(unittest.TestCase):
    def test_the_newest_build_of_a_listing_is_taken(self):
        listing = ('<a href="generic_alpine-3.23.4-x86_64-bios-cloudinit-r0.qcow2">'
                   '<a href="generic_alpine-3.23.10-x86_64-bios-cloudinit-r0.qcow2">'
                   '<a href="generic_alpine-3.23.5-x86_64-bios-cloudinit-r0.qcow2">')
        self.assertEqual(cloud_images.newest(listing, r"generic_alpine-3\.23\.[0-9]+-x86_64-bios-cloudinit-r[0-9]+\.qcow2"),
                         "generic_alpine-3.23.10-x86_64-bios-cloudinit-r0.qcow2")

    def test_each_kind_of_source_resolves_to_its_file_and_checksum(self):
        pages = {
            "https://download.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/":
                '<a href="Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2"><a href="Fedora-Cloud-45-1.4-x86_64-CHECKSUM">',
            "https://download.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-45-1.4-x86_64-CHECKSUM":
                f"SHA256 (Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2) = {SHA256}\n",
            "https://download.rockylinux.org/pub/rocky/10/images/x86_64/Rocky-10-GenericCloud-Base.latest.x86_64.qcow2.CHECKSUM":
                f"SHA256 (Rocky-10-GenericCloud-Base.latest.x86_64.qcow2) = {SHA256}\n",
            "https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS":
                f"{SHA512}  debian-13-genericcloud-amd64.qcow2\n",
        }
        get = pages.__getitem__
        fedora = cloud_images.resolve("fedora-45", "amd64", get)
        self.assertEqual(fedora["file"], "Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2")
        self.assertEqual((fedora["hash"], fedora["firmware"]), (SHA256, "bios"))
        self.assertEqual(cloud_images.resolve("rocky-10", "amd64", get)["hash"], SHA256)
        debian = cloud_images.resolve("debian-13", "amd64", get)
        self.assertEqual((debian["algo"], debian["user"]), ("sha512", "debian"))

    def test_an_image_without_the_architecture_is_refused(self):
        with self.assertRaises(ValueError):
            cloud_images.resolve("arch", "arm64", lambda url: "")


class Menu(unittest.TestCase):
    def test_the_linux_menu_and_the_search_index_open_it(self):
        menu = (ROOT / "scripts" / "vm" / "select_linux_iso.sh").read_text()
        self.assertIn('bash "$LOCAL_SCRIPTS/vm/cloud_image_vm.sh"', menu)
        index = (ROOT / "scripts" / "menus" / "search_index.json").read_text()
        self.assertIn('"script": "vm/cloud_image_vm.sh"', index)


if __name__ == "__main__":
    unittest.main()
