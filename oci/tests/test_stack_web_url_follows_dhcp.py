"""The web check of a stack member asks the LAN address the member has now:
the one saved at install may belong to another machine after DHCP moved it."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_native_stack  # noqa: E402
import oci_stack_native as stack  # noqa: E402


class WebCheckFollowsTheMember(unittest.TestCase):
    def url(self, saved, now):
        with patch.object(oci_native_stack, "access_address", return_value=now) as asked:
            return stack.current_web_url(152, saved), asked

    def test_a_lan_address_moved_by_dhcp_is_asked_where_it_is_now(self):
        url, asked = self.url("http://192.168.0.73:3000/", "192.168.0.76")
        self.assertEqual(url, "http://192.168.0.76:3000/")
        asked.assert_called_once_with(152, wait=0)

    def test_scheme_default_port_and_path_are_kept(self):
        self.assertEqual(self.url("https://192.168.0.73/setup?x=1", "192.168.0.80")[0],
                         "https://192.168.0.80/setup?x=1")

    def test_private_stack_addresses_are_fixed(self):
        url, asked = self.url("http://10.77.9.30:3000/", "192.168.0.76")
        self.assertEqual(url, "http://10.77.9.30:3000/")
        asked.assert_not_called()

    def test_without_a_lan_address_yet_the_saved_one_is_kept(self):
        for now in ("", "10.77.9.30"):
            with self.subTest(now=now):
                self.assertEqual(self.url("http://192.168.0.73:3000/", now)[0], "http://192.168.0.73:3000/")

    def test_loopback_is_kept_and_a_failed_lookup_keeps_the_saved_address(self):
        url, asked = self.url("http://127.0.0.1:8080/", "192.168.0.76")
        self.assertEqual(url, "http://127.0.0.1:8080/")
        asked.assert_not_called()
        with patch.object(oci_native_stack, "access_address", side_effect=FileNotFoundError("lxc-info")):
            self.assertEqual(stack.current_web_url(152, "http://192.168.0.73:3000/"), "http://192.168.0.73:3000/")

    def test_a_host_name_is_kept(self):
        url, asked = self.url("http://sure.lan:3000/", "192.168.0.76")
        self.assertEqual(url, "http://sure.lan:3000/")
        asked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
