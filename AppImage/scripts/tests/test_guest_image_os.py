"""Image / OS guest-list metadata: shortening, OS label persistence and /api/vms."""

import ast
import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import lxc_apps  # noqa: E402
import managed_installs  # noqa: E402

SERVER_SOURCE = SCRIPTS / "flask_server.py"


def load_server_functions(*names):
    tree = ast.parse(SERVER_SOURCE.read_text(encoding="utf-8"))
    functions = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    }
    missing = set(names) - functions.keys()
    if missing:
        raise AssertionError(f"Missing production functions: {sorted(missing)}")
    module = ast.Module(body=[functions[name] for name in names], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {}
    exec(compile(module, str(SERVER_SOURCE), "exec"), namespace)
    return namespace


class ImageShorteningTests(unittest.TestCase):
    def test_strips_registry_namespace_and_digest_but_keeps_exact_tag(self):
        cases = {
            "wisdomsky/cloudflared-web:latest": "cloudflared-web:latest",
            "lscr.io/linuxserver/qbittorrent:5.3.1_v2.1.3-ls491@sha256:"
            + "a" * 64: "qbittorrent:5.3.1_v2.1.3-ls491",
            "ghcr.io/hotio/qbittorrent:latest": "qbittorrent:latest",
            "docker.io/library/nginx:1.27": "nginx:1.27",
            "localhost:5000/team/app:2.0": "app:2.0",
            "repo@sha256:" + "b" * 64: "repo",
        }
        for reference, expected in cases.items():
            with self.subTest(reference=reference):
                self.assertEqual(lxc_apps.shorten_image_reference(reference), expected)
        self.assertIsNone(lxc_apps.shorten_image_reference(""))
        self.assertIsNone(lxc_apps.shorten_image_reference("@sha256:" + "c" * 64))

    def test_guest_metadata_prefers_recorded_oci_image_and_falls_back_to_os_label(self):
        with patch.object(lxc_apps, "_oci_instance_meta", return_value={
                "image_reference": "lscr.io/linuxserver/qbittorrent:5.3.1_v2.1.3-ls491@sha256:x"}):
            payload = lxc_apps.guest_image_os_metadata(101, os_label="Debian 12")
        self.assertEqual(payload, {
            "kind": "image",
            "label": "qbittorrent:5.3.1_v2.1.3-ls491",
            "full": "lscr.io/linuxserver/qbittorrent:5.3.1_v2.1.3-ls491@sha256:x",
        })
        with patch.object(lxc_apps, "_oci_instance_meta", return_value=None):
            self.assertEqual(
                lxc_apps.guest_image_os_metadata(102, os_label="Debian 12"),
                {"kind": "os", "label": "Debian 12"},
            )
            self.assertIsNone(lxc_apps.guest_image_os_metadata(103))


class OsLabelTests(unittest.TestCase):
    def test_parse_os_release_keeps_family_and_adds_readable_label(self):
        parsed = managed_installs._parse_lxc_os_release(
            'ID=debian\nNAME="Debian GNU/Linux"\nVERSION_ID="13.7"\n'
            'PRETTY_NAME="Debian GNU/Linux 13"\n')
        self.assertEqual(parsed["family"], "debian")
        self.assertEqual(parsed["label"], "Debian 13.7")
        self.assertEqual(
            managed_installs._parse_lxc_os_release(
                'ID=ubuntu\nVERSION_ID="24.04"\n')["label"], "Ubuntu 24.04")
        self.assertEqual(
            managed_installs._parse_lxc_os_release(
                'ID=alpine\nVERSION_ID="3.20.2"\n')["label"], "Alpine 3.20.2")

    def test_probe_populates_details_from_the_same_guest_read(self):
        proc = subprocess.CompletedProcess([], 0, 'ID=ubuntu\nVERSION_ID="24.04"\n', "")
        details = {}
        with patch.object(managed_installs.subprocess, "run", return_value=proc) as run:
            family = managed_installs._probe_lxc_os("100", details=details)
        self.assertEqual(family, "ubuntu")
        self.assertEqual(details["label"], "Ubuntu 24.04")
        self.assertEqual(run.call_count, 1)

    def test_update_check_stores_readable_label_and_failed_read_keeps_it(self):
        entry = {"_vmid": "100", "_os_family": "debian", "_os_label": "Debian 13.7"}

        def fake_probe(_vmid, *, raise_on_read_error=False, details=None):
            details.update({"family": "ubuntu", "label": "Ubuntu 24.04"})
            return "ubuntu"

        with patch.object(managed_installs, "_probe_lxc_os", side_effect=fake_probe), \
             patch.object(managed_installs, "_refresh_lxc_pkg_cache_if_stale", return_value={}), \
             patch.object(managed_installs, "_run_pct_pkg_listing",
                          return_value=(True, "Listing...\n", "")):
            result = managed_installs._check_lxc_updates(entry)
        self.assertFalse(result["error"])
        self.assertEqual(entry["_os_family"], "ubuntu")
        self.assertEqual(entry["_os_label"], "Ubuntu 24.04")

        with patch.object(managed_installs, "_probe_lxc_os",
                          side_effect=OSError("unreadable")):
            result = managed_installs._check_lxc_updates(entry)
        self.assertTrue(result["error"])
        self.assertEqual(entry["_os_family"], "ubuntu")
        self.assertEqual(entry["_os_label"], "Ubuntu 24.04")

    def test_oci_checks_never_probe_os_label(self):
        entry = {"_vmid": "100", "_os_family": None, "_is_oci": True}
        with patch.object(managed_installs, "_probe_lxc_os",
                          side_effect=AssertionError("OCI OS probe forbidden")):
            result = managed_installs._check_lxc_updates(entry)
        self.assertEqual(result["_count"], 0)
        self.assertNotIn("_os_label", entry)


class ServerProjectionTests(unittest.TestCase):
    def test_update_status_projects_readable_os_label(self):
        source = ast.parse(SERVER_SOURCE.read_text(encoding="utf-8"))
        node = next(n for n in source.body if isinstance(n, ast.FunctionDef)
                    and n.name == "_get_lxc_update_status_map")
        scope = {"os": os}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SERVER_SOURCE), "exec"), scope)
        item = {"type": "lxc", "_vmid": "100", "_os_family": "debian",
                "_os_label": "Debian 13.7", "update_check": {}}
        with patch.object(managed_installs, "get_active_items", return_value=[item]):
            status = scope["_get_lxc_update_status_map"]()["100"]
        self.assertEqual(status["os_label"], "Debian 13.7")

    def test_qemu_guest_agent_osinfo_becomes_short_os_payload(self):
        scope = load_server_functions("_qemu_os_metadata")
        payload = scope["_qemu_os_metadata"]({
            "id": "debian",
            "name": "Debian GNU/Linux",
            "version-id": "13",
            "pretty-name": "Debian GNU/Linux 13 (trixie)",
        })
        self.assertEqual(payload, {
            "kind": "os",
            "label": "Debian 13",
            "full": "Debian GNU/Linux 13 (trixie)",
        })
        self.assertIsNone(scope["_qemu_os_metadata"](None))

    def test_vm_list_decorates_lxc_with_os_and_qemu_with_cached_agent_os(self):
        scope = load_server_functions("get_proxmox_vms")
        scope.update({
            "_get_lxc_update_status_map": lambda: {
                "100": {"is_oci_lxc": False, "os_label": "Debian 13.7"},
                "101": {"is_oci_lxc": True, "os_label": None},
            },
            "_get_lxc_app_watch_map": lambda: {},
            "_get_lxc_docker_inventory_map": lambda: {
                "100": {"available": True, "images": [{
                    "reference": "lscr.io/linuxserver/qbittorrent:latest", "used_by": ["qb"]}]},
            },
            "get_proxmox_node_name": lambda: "pve",
            "_fast_guest_status": lambda _vmid, _vm_type: "running",
            "_get_cached_vm_list_search_notes": lambda _resources, _node: {},
            "get_cached_vm_disk": lambda _vmid: None,
            "get_cached_vm_os": lambda vmid: {"kind": "os", "label": "Ubuntu 24.04"}
            if vmid == 200 else None,
            "_observe_guest_app_source": lambda _vmid: None,
            "_guest_lifecycle_lock": threading.RLock(),
            "_guest_modal_cache_revision": {},
            "_guest_modal_cache_epoch": 1,
            "_get_lxc_ip_info_cached": lambda _vmid: None,
            "_normalise_lxc_ips": lambda _info: [],
            "get_cached_pvesh_cluster_resources_vm": lambda: [
                {"type": "lxc", "node": "pve", "status": "running", "vmid": 100, "name": "ct"},
                {"type": "lxc", "node": "pve", "status": "running", "vmid": 101, "name": "oci"},
                {"type": "qemu", "node": "pve", "status": "running", "vmid": 200, "name": "vm"},
            ],
        })

        def oci_record(vmid):
            if vmid == 101:
                return {"image_reference": "wisdomsky/cloudflared-web:latest"}
            return None

        with patch.object(lxc_apps, "_oci_instance_meta", side_effect=oci_record):
            rows = scope["get_proxmox_vms"]()
        by_vmid = {row["vmid"]: row for row in rows}
        self.assertEqual(by_vmid[100]["image_os"], {"kind": "os", "label": "Debian 13.7"})
        self.assertEqual(by_vmid[101]["image_os"], {
            "kind": "image",
            "label": "cloudflared-web:latest",
            "full": "wisdomsky/cloudflared-web:latest",
        })
        self.assertEqual(by_vmid[200]["image_os"], {"kind": "os", "label": "Ubuntu 24.04"})


if __name__ == "__main__":
    unittest.main()
