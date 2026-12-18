"""The actual Flask route and Monitor guard, with the native PVE boundary simulated."""

import ast
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import urllib.parse
from unittest.mock import Mock, patch

from flask import Flask, g, jsonify, request

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import jwt_middleware
import permissions
import guest_firewall_reads
import pve_mirror
import pve_auth


class GuestFirewallReadTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.testing = True
        self.client = self.app.test_client()
        self.inventory = {"105": {"type": "qemu", "node": "test-node"},
                          "106": {"type": "lxc", "node": "test-node"}}
        self.read_inventory = Mock(return_value=self.inventory)
        self.read_config = Mock(side_effect=lambda node, vm_type, vmid:
                                "hostname: test-ct\n" if vm_type == "lxc" else "name: test-vm\n")
        self.stat = Mock(return_value=SimpleNamespace(st_ino=40, st_mtime_ns=500, st_size=200))
        self.process = Mock(side_effect=self.run_pvesh)
        self.ticket = "PVE:fixture@pve:00000000::fixture"
        self.pve = Mock(side_effect=self.pve_request)
        self.pve_create = Mock(side_effect=self.native_create)
        self.grants = {"VM.Audit": 0, "VM.Console": 0}
        self.guest_grants = {}
        self.monitor_config = {"enabled": True}
        self.profile = "admin"
        self.start = "/nodes/test-node"
        self.maps = {"/cluster/firewall/options": {"enable": 1},
                     "/cluster/firewall/groups": [],
                     "/cluster/firewall/macros": [{"macro": "SSH", "descr": "SSH"}, {"macro": "Ping"}],
                     self.start + "/firewall/options": {"enable": 0},
                     self.start + "/services/pve-firewall/state": {
                         "service": "pve-firewall", "state": "running", "active-state": "active"}}
        for guest in ("qemu/105", "lxc/106"):
            base = f"{self.start}/{guest}"
            self.maps.update({
                base + "/firewall/options": {"enable": 1, "digest": "a" * 40},
                base + "/config": {"digest": "b" * 40},
                base + "/pending": [{"key": "net1", "value": "bridge=vmbr0,firewall=1"},
                                    {"key": "net0", "value": "bridge=vmbr0,firewall=1"}],
                base + "/firewall/rules": [],
                base + "/firewall/refs": [],
                base + "/firewall/aliases": [],
                base + "/firewall/ipset": [],
                base + "/firewall/log": [{"n": 1, "t": "no content"}],
            })
        source = SCRIPTS / "flask_server.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        nodes = [item for item in tree.body if getattr(item, "name", "").startswith("_firewall_")
                 or getattr(item, "name", "") in ("_GuestFirewallError", "api_vm_firewall", "api_write_vm_firewall_rule",
                                                  "api_vm_firewall_settings", "api_vm_firewall_objects")
                 or isinstance(item, ast.Assign) and isinstance(item.targets[0], ast.Name)
                 and item.targets[0].id in ("_FIREWALL_WRITE_LOCKS", "_FIREWALL_LOG_LEVELS",
                                            "_FIREWALL_RULE_OPTIONAL", "_FIREWALL_PORT_PROTOCOLS", "_FIREWALL_ICMP_TYPES",
                                            "_FIREWALL_GUEST_OPTION_OVERRIDES")]
        scope = dict(app=self.app, require_auth=jwt_middleware.require_auth, jsonify=jsonify,
                     request=request, g=g, re=re, json=json, urllib=urllib,
                     time=SimpleNamespace(time=lambda: 1000),
                     os=SimpleNamespace(stat=self.stat, path=os.path), sys=sys, __file__=str(source),
                     hashlib=hashlib, threading=threading, guest_firewall_reads=guest_firewall_reads,
                     pve_mirror=SimpleNamespace(read_vmlist=self.read_inventory,
                                                guest_config_path=lambda *parts: parts,
                                                read_guest_config=self.read_config,
                                                config_properties=pve_mirror.config_properties),
                     pve_auth=SimpleNamespace(_request=self.pve, write_firewall_rule=self.pve_create,
                                              is_ticket=lambda value: value == self.ticket),
                     subprocess=SimpleNamespace(run=self.process, TimeoutExpired=subprocess.TimeoutExpired,
                                                CalledProcessError=subprocess.CalledProcessError))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), scope)
        config = patch.object(jwt_middleware, "load_auth_config", side_effect=lambda: self.monitor_config)
        self.verify_token = Mock(side_effect=lambda token, config=None:
                                 ("fixture@pve", "full_admin") if token in (self.ticket, "local") else (None, None))
        verify = patch.object(jwt_middleware, "verify_token_full", self.verify_token)
        profile_for = jwt_middleware.profile_for
        profile = patch.object(jwt_middleware, "profile_for", side_effect=lambda mode, *args:
                               self.profile if mode in ("password", "proxmox") else profile_for(mode, *args))
        refused = patch("access_log.refused")
        for replacement in (config, verify, profile, refused):
            replacement.start()
            self.addCleanup(replacement.stop)

    def native_data(self, path):
        value = self.maps[path]
        if isinstance(value, Exception):
            raise value
        return value

    def run_pvesh(self, command, **kwargs):
        if command[0] == "perl":
            node, guest_type, vmid, mode = command[-4:]
            self.assertEqual(mode, "settings")
            base = f"/nodes/{node}/{guest_type}/{vmid}"
            return SimpleNamespace(stdout=json.dumps({
                "options": self.native_data(base + "/firewall/options"),
                "config": self.native_data(base + "/config"),
                "pending": self.native_data(base + "/pending"),
            }))
        if command[0] == sys.executable:
            self.assertEqual(command[1:3], ["-I", "-B"])
            node, guest_type, vmid = command[-3:]
            node_path = f"/nodes/{node}"
            with patch.object(guest_firewall_reads, "subprocess", SimpleNamespace(
                    run=self.process, SubprocessError=subprocess.SubprocessError)):
                result = guest_firewall_reads.collect(f"{node_path}/{guest_type}/{vmid}", node_path,
                                                       guest_firewall_reads._pvesh_read)
            return SimpleNamespace(stdout=json.dumps(result))
        if command[0] == "pvesh" and command[1] in ("create", "set", "delete"):
            arguments = command[3:]
            self.assertTrue(len(arguments) % 2 == 0 and all(key.startswith("--") for key in arguments[::2]))
            # pvesh (Getopt::Long) rejects "--key=" with an empty value.
            options = {key[2:]: value for key, value in zip(arguments[::2], arguments[1::2])}
            if "enable" in options:
                options["enable"] = int(options["enable"])
            self.native_create(command[2], options, None, method={"create": "POST", "set": "PUT", "delete": "DELETE"}[command[1]])
            return SimpleNamespace(stdout="")
        self.assertEqual(command[:2], ["pvesh", "get"])
        self.assertEqual(command[3:5], ["--output-format", "json"])
        self.assertTrue(kwargs["check"])
        return SimpleNamespace(stdout=json.dumps(self.native_data(command[2])))

    def pve_request(self, method, url, ticket=None, **options):
        self.assertEqual((method, ticket), ("GET", self.ticket))
        path = urlsplit(url).path
        if options:
            self.assertTrue(path.endswith("/firewall/log"))
            self.assertEqual(options, {"max_response_bytes": 8 * 1024 * 1024})
        if path == "/access/permissions":
            guest_path, = parse_qs(urlsplit(url).query)["path"]
            return 200, {guest_path: self.guest_grants.get(guest_path, self.grants)}
        return 200, json.loads(json.dumps(self.native_data(path)))

    def native_create(self, path, parameters, ticket, *, method="POST"):
        if "/firewall/aliases" in path or "/firewall/ipset" in path:
            return self.native_object_write(path, parameters, method)
        if method == "PUT" and path.endswith("/firewall/options"):
            saved = self.maps[path]
            self.assertEqual(parameters["digest"], saved.pop("digest"))
            for key in filter(None, parameters.get("delete", "").split(",")):
                saved.pop(key, None)
            saved.update({key: value for key, value in parameters.items() if key not in ("digest", "delete")})
            saved["digest"] = hashlib.sha1(json.dumps(saved, sort_keys=True).encode()).hexdigest()
            return 200
        if method == "PUT" and path.endswith("/config"):
            self.assertEqual(parameters["digest"], self.maps[path]["digest"])
            pending = self.maps[path.rsplit("/", 1)[0] + "/pending"]
            for name, value in parameters.items():
                if name == "digest":
                    continue
                previous = next((row for row in pending if row["key"] == name), None)
                if previous is None:
                    pending.append({"key": name, "pending": value.replace("virtio,", "virtio=AA:BB:CC:DD:EE:FF,")})
                else:
                    previous["value"] = value
            self.maps[path]["digest"] = "e" * 40
            return 200
        if method in ("PUT", "DELETE"):
            parent, _, position = path.rpartition("/")
            row = self.maps[parent][int(position)]
            self.assertEqual(parameters["digest"], row["digest"])
            if "moveto" in parameters:
                self.assertEqual(set(parameters), {"digest", "moveto"})
                slot = int(parameters["moveto"])
                ordered = self.maps[parent]
                reordered = ordered[:slot] + [row] + ordered[slot:]
                del reordered[int(position) + int(slot <= int(position))]
                self.maps[parent] = [dict(rule, pos=i) for i, rule in enumerate(reordered)]
                return 200
            if method == "DELETE":
                del self.maps[parent][int(position)]
                for pos, remaining in enumerate(self.maps[parent]):
                    remaining["pos"] = pos
                return 200
            for field in filter(None, parameters.get("delete", "").split(",")):
                row.pop(field, None)
            row.update({key: value for key, value in parameters.items() if key not in ("delete", "digest")})
            return 200
        self.maps[path] = [{"pos": 0, **parameters}, *[
            dict(row, pos=row["pos"] + 1) for row in self.maps[path]
        ]]
        return 200

    def native_object_write(self, path, parameters, method):
        firewall, _, tail = path.partition("/firewall/")
        kind, _, remainder = tail.partition("/")
        base = f"{firewall}/firewall/{kind}"
        rows = self.maps[base]
        digest = "a" * 40
        if kind == "aliases":
            if method == "POST":
                rows.append(dict(parameters, digest=digest))
            else:
                self.assertEqual(parameters["digest"], digest)
                row = next(item for item in rows if item["name"].lower() == remainder.lower())
                if method == "DELETE":
                    rows.remove(row)
                else:
                    row.update(name=parameters.get("rename", remainder), cidr=parameters["cidr"],
                               comment=parameters["comment"])
        elif not remainder:
            name, rename = parameters["name"], parameters.get("rename")
            if rename:
                self.assertEqual(parameters["digest"], digest)
                row = next(item for item in rows if item["name"] == rename)
                row.update(name=name, comment=parameters["comment"])
                self.maps[f"{base}/{name}"] = self.maps.pop(f"{base}/{rename}")
            else:
                rows.append(dict(parameters, digest=digest))
                self.maps[f"{base}/{name}"] = []
        else:
            name, _, cidr = remainder.partition("/")
            entries = self.maps[f"{base}/{name}"]
            if not cidr and method == "DELETE":
                self.assertEqual(entries, [])
                rows[:] = [row for row in rows if row["name"] != name]
                del self.maps[f"{base}/{name}"]
            elif method == "POST":
                entries.insert(0, dict(parameters, nomatch=int(parameters["nomatch"]), digest=digest))
            else:
                self.assertEqual(parameters["digest"], digest)
                entry = next(row for row in entries if row["cidr"] == cidr)
                if method == "DELETE":
                    entries.remove(entry)
                else:
                    entry.update(nomatch=int(parameters["nomatch"]), comment=parameters["comment"])
        return 200

    def read(self, section, vmid=105, vm_type="qemu", node="test-node", token="local"):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = self.client.get(f"/api/vms/{vmid}/firewall/{section}",
                                   query_string={"type": vm_type, "node": node}, headers=headers)
        return response.status_code, response.get_json()

    def objects(self, vmid, vm_type, token, selected=""):
        return self.client.get(f"/api/vms/{vmid}/firewall/objects",
                               query_string={"node": "test-node", "type": vm_type, "selected": selected},
                               headers={"Authorization": f"Bearer {token}"} if token else {})

    def object_change(self, guest, snapshot, kind, action, target="", **data):
        vmid, vm_type, token = guest
        return self.client.post(f"/api/vms/{vmid}/firewall/objects",
                                headers={"Authorization": f"Bearer {token}"} if token else {}, json={
            "node": "test-node", "type": vm_type, "selected": snapshot["selected"], "revision": snapshot["revision"],
            "kind": kind, "action": action, "target": target, "data": data,
        })

    def test_guest_objects_crud_for_qemu_and_lxc(self):
        self.grants["VM.Config.Network"] = 0
        for vmid, kind, token in ((105, "qemu", "local"), (106, "lxc", self.ticket),
                                  (105, "qemu", None), (106, "lxc", None)):
            self.monitor_config = {"enabled": True} if token else {"access_mode": "open"}
            guest = (vmid, kind, token)
            with self.subTest(kind=kind, authenticated=bool(token)):
                initial = self.objects(*guest).get_json()

                def change(snapshot, kind, action, target="", **data):
                    response = self.object_change(guest, snapshot, kind, action, target, **data)
                    self.assertEqual(response.status_code, 200, response.get_json())
                    return response.get_json()

                result = change(initial, "alias", "create", name="lab-v6", cidr="2001:db8::3", comment="old")
                rejected = self.object_change(guest, initial, "alias", "create", name="stale", cidr="192.0.2.1", comment="")
                self.assertEqual(rejected.status_code, 409)
                result = change(result, "alias", "update", "lab-v6", name="edge-v6", cidr="2001:db8::4/128", comment="")
                self.assertEqual(result["aliases"], [{"name": "edge-v6", "cidr": "2001:db8::4", "comment": ""}])
                result = change(result, "alias", "update", "edge-v6", name="Edge-v6", cidr="2001:db8::4", comment="")
                self.assertEqual(result["aliases"][0]["name"], "Edge-v6")
                result = change(result, "ipset", "create", name="allowed", comment="initial")
                result = self.objects(*guest, selected="allowed").get_json()
                result = change(result, "entry", "create", cidr="192.0.2.24/24", comment="network", nomatch=False)
                result = change(result, "entry", "create", cidr="2001:db8:20::/64", comment="", nomatch=False)
                if token != self.ticket:
                    # pvesh rejects "--comment=": an empty value must be its own argument.
                    write = next(call.args[0] for call in reversed(self.process.call_args_list)
                                 if call.args[0][:2] == ["pvesh", "create"])
                    self.assertEqual(write[3:], ["--comment", "", "--cidr", "2001:db8:20::/64", "--nomatch", "0"])
                result = change(result, "entry", "update", "192.0.2.0/24", cidr="192.0.2.0/24", comment="exception", nomatch=True)
                self.assertIn({"cidr": "192.0.2.0/24", "comment": "exception", "nomatch": True}, result["entries"])
                result = change(result, "ipset", "update", "allowed", name="renamed", comment="kept entries")
                self.assertEqual(result["selected"], "renamed")
                self.assertEqual(len(result["entries"]), 2)
                rejected = self.object_change(guest, result, "ipset", "delete", "renamed")
                self.assertEqual(rejected.get_json(), {"error": "firewall_ipset_not_empty"})
                result = change(result, "entry", "delete", "192.0.2.0/24")
                result = change(result, "entry", "delete", "2001:db8:20::/64")
                result = change(result, "ipset", "delete", "renamed")
                result = change(result, "alias", "delete", "Edge-v6")
                self.assertEqual((result["aliases"], result["ipsets"], result["selected"]), ([], [], ""))

    def test_objects_refuse_unsafe_removal_duplicates_and_denied_write(self):
        self.grants["VM.Config.Network"] = 0
        guest = (106, "lxc", self.ticket)
        base = f"{self.start}/lxc/106/firewall"
        digest = "a" * 40
        self.maps[base + "/aliases"] = [{"name": "Demo", "cidr": "192.0.2.1", "digest": digest}]
        self.maps[base + "/ipset"] = [{"name": "my-set", "digest": digest}]
        self.maps[base + "/ipset/my-set"] = [{"cidr": "guest/demo", "digest": digest}]
        self.maps[base + "/rules"] = [{"pos": 0, "type": "in", "action": "ACCEPT", "source": "+guest/my-set", "enable": 1}]
        snapshot = self.objects(*guest).get_json()
        for kind, action, target, data, expected in (
            ("alias", "delete", "Demo", {}, "firewall_object_in_use"),
            ("alias", "update", "Demo", {"name": "renamed", "cidr": "192.0.2.1", "comment": ""}, "firewall_object_in_use"),
            ("ipset", "delete", "my-set", {}, "firewall_object_in_use"),
            ("alias", "create", "", {"name": "demo", "cidr": "192.0.2.2", "comment": ""}, "firewall_object_exists"),
        ):
            result = self.object_change(guest, snapshot, kind, action, target, **data)
            self.assertEqual((result.status_code, result.get_json()["error"]), (409, expected))
        invalid = self.object_change(guest, snapshot, "ipset", "create", name="dc/unsafe", comment="")
        self.assertEqual(invalid.status_code, 400)
        self.grants.pop("VM.Config.Network")
        self.assertIsNone(self.objects(*guest).get_json()["revision"])
        self.assertEqual(self.object_change(guest, snapshot, "alias", "delete", "Demo").status_code, 403)
        self.pve_create.assert_not_called()

    def settings(self, vmid, guest_type, token="local"):
        response = self.client.get(f"/api/vms/{vmid}/firewall/settings", query_string={
            "node": "test-node", "type": guest_type,
        }, headers={"Authorization": f"Bearer {token}"} if token else {})
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def save_settings(self, snapshot, token="local", **changes):
        return self.client.put(f"/api/vms/{snapshot['vmid']}/firewall/settings", json={
            **{key: snapshot[key] for key in ("node", "type", "revision")}, **changes,
        }, headers={"Authorization": f"Bearer {token}"} if token else {})

    def test_settings_preserve_rules_and_other_properties_and_disable_before_nic_change(self):
        self.grants["VM.Config.Network"] = 0
        base = self.start + "/qemu/105"
        self.maps[base + "/pending"] = [
            {"key": "net0", "value": "virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0,firewall=1,tag=8,mtu=1500"},
            {"key": "net1", "value": "e1000=AA:BB:CC:DD:EE:00,bridge=vmbr0,firewall=1"},
        ]
        self.maps[base + "/firewall/options"]["dhcp"] = 1
        self.maps[base + "/firewall/rules"] = [{"pos": 0, "type": "in", "action": "ACCEPT", "enable": 1}]
        view = self.settings(105, "qemu", self.ticket)
        self.assertEqual(view["settings"]["policy_in"], "DROP")
        self.assertNotIn("digest", view)
        response = self.save_settings(view, self.ticket, options={"enabled": False, "log_level_in": "info"},
                                      interfaces={"net0": False})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["applied"], ["settings", "interfaces"])
        self.assertEqual(self.maps[base + "/pending"][0]["value"],
                         "virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0,tag=8,mtu=1500,firewall=0")
        self.assertTrue(self.maps[base + "/pending"][1]["value"].endswith("firewall=1"))
        self.assertEqual(self.maps[base + "/firewall/rules"][0]["enable"], 1)
        self.assertEqual(self.maps[base + "/firewall/options"]["dhcp"], 1)
        repeated = self.save_settings(view, self.ticket, options={"enabled": False}, interfaces={})
        self.assertEqual(repeated.status_code, 409)
        self.assertEqual(self.pve_create.call_count, 2)

    def test_settings_reject_legacy_interface_creation_without_writing(self):
        self.grants["VM.Config.Network"] = 0
        for vmid, kind in ((106, "lxc"), (105, "qemu")):
            base = self.start + f"/{kind}/{vmid}"
            self.maps[base + "/firewall/options"]["enable"] = 0
            snapshot = self.settings(vmid, kind)
            self.assertEqual(snapshot["bridges"], [])
            original = json.dumps(self.maps)
            detail = {"bridge": "vmbr0", "vlan": 42, "firewall": True}
            detail.update({"mode": "static", "ip": "192.0.2.2/24", "gateway": "192.0.2.1"} if kind == "lxc"
                          else {"model": "virtio"})
            for token in ("local", self.ticket):
                with self.subTest(vmid=vmid, use_ticket=token == self.ticket):
                    self.process.reset_mock()
                    response = self.client.get(f"/api/vms/{vmid}/firewall/settings", query_string={
                        "node": "test-node", "type": kind, "network": "1",
                    }, headers={"Authorization": f"Bearer {token}"})
                    self.assertEqual(response.status_code, 400)
                    for changes in ({"network": detail}, {"network": detail, "interfaces": {"net0": False}},
                                    {"interfaces": {"net2": True}}):
                        response = self.save_settings(snapshot, token, options={"enabled": True}, **changes)
                        self.assertEqual(response.status_code, 400)
                        self.assertEqual(response.get_json(), {"applied": [], "error": "firewall_settings_invalid"})
                    # The bogus existing-interface request can read settings, but cannot write.
                    self.assertFalse(any(call.args[0][:2] == ["pvesh", "set"] for call in self.process.call_args_list))
                    self.pve_create.assert_not_called()
                    self.assertEqual(json.dumps(self.maps), original)

    def test_settings_change_only_existing_lxc_firewall_flag(self):
        path = self.start + "/lxc/106/pending"
        original = "name=eth0,bridge=vmbr0,firewall=1,ip=dhcp,tag=42"
        self.maps[path] = [{"key": "net0", "value": original}]
        view = self.settings(106, "lxc")
        for flag, expected in ((False, 0), (True, 1)):
            response = self.save_settings(view, options={}, interfaces={"net0": flag})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["applied"], ["interfaces"])
            self.assertEqual(response.get_json()["interface"], None)
            self.assertEqual(self.maps[path], [{
                "key": "net0", "value": f"name=eth0,bridge=vmbr0,ip=dhcp,tag=42,firewall={expected}",
            }])
            view = self.settings(106, "lxc")

    def test_guest_option_overrides_set_and_reset_only_requested_fields_for_vm_and_lxc(self):
        self.grants["VM.Config.Network"] = 0
        overrides = {"dhcp": False, "ndp": None, "radv": True, "macfilter": False, "ipfilter": True}
        for vmid, kind, token in ((105, "qemu", "local"), (106, "lxc", self.ticket)):
            with self.subTest(kind=kind):
                base = f"{self.start}/{kind}/{vmid}"
                path = base + "/firewall/options"
                self.maps[path].update(ndp="0", macfilter="1", policy_out="REJECT", log_level_out="warning")
                self.maps[base + "/firewall/rules"] = [{"pos": 0, "type": "out", "action": "DROP", "enable": 1}]
                original_rules = json.dumps(self.maps[base + "/firewall/rules"])
                original_nics = json.dumps(self.maps[base + "/pending"])
                view = self.settings(vmid, kind, token)
                self.assertEqual({key: view["settings"][key] for key in overrides},
                                 dict.fromkeys(overrides) | {"ndp": False, "macfilter": True})
                changes = self.save_settings(view, token, options=overrides, interfaces={})
                self.assertEqual(changes.status_code, 200, changes.get_json())
                self.assertEqual(changes.get_json()["applied"], ["settings"])
                params = {"dhcp": 0, "macfilter": 0, "radv": 1, "ipfilter": 1, "delete": "ndp", "digest": "a" * 40}
                if token == "local":
                    writes = [call.args[0] for call in self.process.call_args_list if call.args[0][:2] == ["pvesh", "set"]]
                    self.assertEqual(len(writes), 1)
                    self.assertEqual(writes[0][2], path)
                    self.assertEqual(dict(zip(writes[0][3::2], writes[0][4::2])), {f"--{key}": str(value) for key, value in params.items()})
                else:
                    self.pve_create.assert_called_once_with(path, params, token, method="PUT")
                self.assertNotIn("ndp", self.maps[path])
                self.assertEqual(self.maps[path]["dhcp"], 0 if token != "local" else "0")
                stale = self.save_settings(view, token, options={"dhcp": None}, interfaces={})
                self.assertEqual(stale.status_code, 409)
                current = self.settings(vmid, kind, token)
                self.assertEqual({key: current["settings"][key] for key in overrides}, overrides)
                response = self.save_settings(current, token, options=dict.fromkeys(overrides), interfaces={})
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertEqual(response.get_json()["applied"], ["settings"])
                current = self.settings(vmid, kind, token)
                self.assertEqual({key: current["settings"][key] for key in overrides}, dict.fromkeys(overrides))
                no_change = self.save_settings(current, token, options=dict.fromkeys(overrides), interfaces={})
                self.assertEqual(no_change.get_json()["applied"], [])
                self.assertEqual(set(self.maps[path]), {"digest", "enable", "policy_out", "log_level_out"})
                self.assertEqual((self.maps[path]["enable"], self.maps[path]["policy_out"], self.maps[path]["log_level_out"]),
                                 (1, "REJECT", "warning"))
                self.assertEqual(json.dumps(self.maps[base + "/firewall/rules"]), original_rules)
                self.assertEqual(json.dumps(self.maps[base + "/pending"]), original_nics)

    def test_guest_option_overrides_reject_invalid_values_and_failed_readback(self):
        vmid, kind = 106, "lxc"
        path = self.start + "/lxc/106/firewall/options"
        view = self.settings(vmid, kind)
        refused = self.save_settings(view, self.ticket, options={"dhcp": False}, interfaces={})
        self.assertEqual(refused.status_code, 403)
        self.grants["VM.Config.Network"] = 0
        for options in ({"dhcp": 0}, {"ipfilter": "1"}, {"ndp": []}, {"enabled": None},
                        {"delete": "dhcp"}, {"log_level_in": None}, {"radv": {"enabled": True}}):
            with self.subTest(options=options):
                invalid = self.save_settings(view, self.ticket, options=options, interfaces={})
                self.assertEqual((invalid.status_code, invalid.get_json()["applied"]), (400, []))
        self.pve_create.assert_not_called()
        self.maps[path]["dhcp"] = 0
        view = self.settings(vmid, kind, self.ticket)
        self.pve_create.side_effect = None
        self.pve_create.return_value = 200
        result = self.save_settings(view, self.ticket, options={"dhcp": None}, interfaces={})
        self.assertEqual((result.status_code, result.get_json()),
                         (502, {"error": "firewall_settings_uncertain", "applied": []}))
        self.pve_create.assert_called_once_with(path, {"delete": "dhcp", "digest": "a" * 40}, self.ticket, method="PUT")
        self.maps[path]["dhcp"] = "unknown"
        bad_read = self.client.get(f"/api/vms/{vmid}/firewall/settings", query_string={"node": "test-node", "type": kind},
                                   headers={"Authorization": f"Bearer {self.ticket}"})
        self.assertEqual((bad_read.status_code, bad_read.get_json()["error"]), (502, "firewall_read_failed"))
        self.assertEqual(self.pve_create.call_count, 1)

    def test_settings_refuse_unapproved_targets_and_partial_write_is_reported(self):
        view = self.settings(106, "lxc")
        self.assertEqual(self.save_settings(view, None, options={}, interfaces={}).status_code, 401)
        self.assertEqual(self.save_settings(view, self.ticket, options={}, interfaces={}).status_code, 403)
        self.grants["VM.Config.Network"] = 0
        base = self.start + "/lxc/106"
        self.maps[base + "/pending"][0]["pending"] = "name=eth0,bridge=vmbr0,firewall=0"
        view = self.settings(106, "lxc", self.ticket)
        self.assertEqual(self.save_settings(view, self.ticket, options={}, interfaces={"net1": False}).status_code, 400)
        self.assertEqual(self.save_settings(view, self.ticket, options={}, network={
            "bridge": "eth0", "vlan": None, "firewall": True, "mode": "dhcp", "ip": "", "gateway": "",
        }).status_code, 400)
        self.pve_create.assert_not_called()
        self.pve_create.side_effect = lambda path, *args, **kw: self.native_create(path, *args, **kw) \
            if path.endswith("/options") else 503
        result = self.save_settings(view, self.ticket, options={"enabled": False, "ndp": False}, interfaces={"net0": False})
        self.assertEqual(result.status_code, 502)
        self.assertEqual(result.get_json(), {"applied": ["settings"], "error": "firewall_settings_uncertain"})
        self.assertEqual(self.maps[base + "/firewall/options"]["enable"], 0)
        self.assertEqual(self.maps[base + "/firewall/options"]["ndp"], 0)
        self.assertTrue(self.maps[base + "/pending"][1]["value"].endswith("firewall=1"))

    def add_rule(self, vmid=105, guest_type="qemu", token="local", revision=None, *, enabled=None, position=None, **draft):
        return self.submit_rule(vmid, guest_type, token, revision, enabled=enabled, position=position,
                                rule={"direction": "IN", "action": "ACCEPT", "protocol": "tcp", "dport": "22", **draft})

    def submit_rule(self, vmid, guest_type, token, revision=None, *, enabled=None, position=None, rule):
        if revision is None:
            revision = self.read("rules", vmid, guest_type, token=token)[1].get("add_rule_revision")
        return self.client.open(f"/api/vms/{vmid}/firewall/rules", method="PUT" if position is not None else "POST", json={
            "node": "test-node", "type": guest_type, "revision": revision,
            "rule": rule,
            **({"enabled": enabled} if enabled is not None else {}),
            **({"pos": position} if position is not None else {}),
        }, headers={"Authorization": f"Bearer {token}"} if token else {})

    def test_add_disabled_to_both_guest_types_and_preserve_rule_order(self):
        self.grants["VM.Config.Network"] = 0
        for vmid, guest_type, token in ((105, "qemu", "local"), (106, "lxc", self.ticket)):
            with self.subTest(guest_type=guest_type):
                path = f"{self.start}/{guest_type}/{vmid}/firewall/rules"
                self.maps[path] = [{"pos": 0, "type": "out", "action": "DROP", "enable": 1, "comment": "existing"}]
                response = self.add_rule(vmid, guest_type, token, iface="net1", comment="draft")
                self.assertEqual(response.status_code, 201, response.get_json())
                rules = self.read("rules", vmid, guest_type, token=token)[1]["rules"]
                self.assertEqual([(row["pos"], row["enabled"], row["comment"]) for row in rules],
                                 [(0, False, "draft"), (1, True, "existing")])
        self.pve_create.assert_called_once_with(f"{self.start}/lxc/106/firewall/rules",
                                              {"type": "in", "action": "ACCEPT", "proto": "tcp", "enable": 0,
                                               "dport": "22", "iface": "net1", "comment": "draft"}, self.ticket,
                                              method="POST")

    def test_explicit_enabled_add_and_position_preserving_edit_for_vm_and_lxc(self):
        self.grants["VM.Config.Network"] = 0
        for vmid, guest_type, token, enable in ((105, "qemu", "local", 1), (106, "lxc", self.ticket, 0)):
            with self.subTest(guest_type=guest_type):
                path = f"{self.start}/{guest_type}/{vmid}/firewall/rules"
                self.maps[path] = [
                    {"pos": 0, "type": "group", "action": "keep", "enable": 1, "digest": "a" * 40},
                    {"pos": 1, "type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "80",
                     "enable": enable, "source": "192.0.2.0/24", "comment": "old", "digest": "a" * 40},
                ]
                before = self.read("rules", vmid, guest_type, token=token)[1]
                self.assertEqual(before["editable_rule_positions"], [0, 1])
                self.assertEqual(self.add_rule(vmid, guest_type, token, position=1, enabled=True).status_code, 400)
                self.assertEqual(self.add_rule(vmid, guest_type, token, position=0).status_code, 409)
                response = self.add_rule(vmid, guest_type, token, position=1, dport="443")
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertEqual(self.add_rule(vmid, guest_type, token, revision=before["add_rule_revision"],
                                               position=1).status_code, 409)
                row = self.maps[path][1]
                self.assertEqual((row["pos"], row["enable"], row["dport"]), (1, enable, "443"))
                self.assertNotIn("comment", row)
                self.assertNotIn("source", row)
                self.assertEqual(self.maps[path][0]["action"], "keep")
                self.assertEqual(self.add_rule(vmid, guest_type, token, enabled=True).status_code, 201)
                self.assertEqual(self.maps[path][0]["enable"], 1)
                self.assertEqual(self.maps[path][2]["enable"], enable)

    def test_group_rule_creates_and_edits_in_place_for_vm_and_lxc(self):
        self.grants["VM.Config.Network"] = 0
        self.maps["/cluster/firewall/groups"] = [{"group": "Web-Access"}, {"group": "admin-net", "digest": "private"}]
        for vmid, guest_type, token, enabled in ((105, "qemu", "local", False), (106, "lxc", self.ticket, True)):
            with self.subTest(guest_type=guest_type):
                guest = (vmid, guest_type, token)
                path = f"{self.start}/{guest_type}/{vmid}/firewall/rules"
                sibling = {"pos": 0, "type": "out", "action": "DROP", "enable": 1, "digest": "a" * 40}
                self.maps[path] = [sibling]
                code, options = self.read("rule-options", vmid, guest_type, token=token)
                self.assertEqual((code, options["security_groups"]), (200, ["admin-net", "Web-Access"]))
                draft = {"direction": "GROUP", "action": "Web-Access", "iface": "net1", "comment": " group rule "}
                response = self.submit_rule(*guest, rule=draft, enabled=enabled)
                self.assertEqual(response.status_code, 201, response.get_json())
                row = self.maps[path][0]
                self.assertEqual(row, {"pos": 0, "type": "group", "action": "Web-Access",
                                       "iface": "net1", "comment": "group rule", "enable": int(enabled)})
                row["digest"] = "a" * 40
                row["log"] = "info"  # Native field outside the group editor.
                before = self.read("rules", vmid, guest_type, token=token)[1]
                self.assertEqual(before["editable_rule_positions"], [0, 1])
                replacement = dict(draft, action="admin-net", iface="", comment="")
                response = self.submit_rule(*guest, position=0, rule=replacement)
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertEqual(row, {"pos": 0, "type": "group", "action": "admin-net",
                                       "enable": int(enabled), "digest": "a" * 40, "log": "info"})
                self.assertEqual(self.maps[path][1], dict(sibling, pos=1))
                self.assertEqual(self.submit_rule(*guest, before["add_rule_revision"],
                                                  position=0, rule=draft).status_code, 409)
        self.pve_create.assert_called_with(f"{self.start}/lxc/106/firewall/rules/0",
                                          {"action": "admin-net", "delete": "comment,iface", "digest": "a" * 40},
                                          self.ticket, method="PUT")

    def test_group_rule_rejects_missing_invalid_or_unavailable_group_without_writes(self):
        guest = (106, "lxc", self.ticket)
        path = f"{self.start}/lxc/106/firewall/rules"
        groups_path = "/cluster/firewall/groups"
        self.maps[groups_path] = [{"group": "Web-Access"}]
        draft = {"direction": "GROUP", "action": "Web-Access"}
        self.assertEqual(self.submit_rule(*guest, rule=draft).status_code, 403)
        self.grants["VM.Config.Network"] = 0
        for invalid in (dict(draft, action=""), dict(draft, action="dc/Web-Access"),
                        dict(draft, proto="tcp"), dict(draft, iface="net99")):
            with self.subTest(rule=invalid):
                self.assertEqual(self.submit_rule(*guest, rule=invalid).status_code, 400)
        self.maps[path] = [{"pos": 0, "type": "group", "action": "retired", "enable": 0, "digest": "a" * 40}]
        for position in (None, 0):
            denied = self.submit_rule(*guest, position=position, rule=dict(draft, action="retired", comment="changed"))
            self.assertEqual((denied.status_code, denied.get_json()["error"]), (409, "firewall_group_changed"))
        self.maps[groups_path] = [{"unexpected": "catalogue shape"}]
        self.assertIsNone(self.read("rule-options", *guest[:2], token=self.ticket)[1]["security_groups"])
        unavailable = self.submit_rule(*guest, rule=draft)
        self.assertEqual((unavailable.status_code, unavailable.get_json()["error"]), (502, "firewall_groups_unavailable"))
        self.pve_create.assert_not_called()
        self.assertEqual(self.add_rule(*guest).status_code, 201)

    def test_group_disappearing_during_write_is_uncertain_without_retry(self):
        self.grants["VM.Config.Network"] = 0
        groups_path = "/cluster/firewall/groups"
        self.maps[groups_path] = [{"group": "Web-Access"}]

        def concurrent_removal(path, parameters, token, *, method):
            result = self.native_create(path, parameters, token, method=method)
            self.maps[groups_path] = []
            return result

        self.pve_create.side_effect = concurrent_removal
        result = self.submit_rule(106, "lxc", self.ticket, rule={"direction": "GROUP", "action": "Web-Access"})
        self.assertEqual((result.status_code, result.get_json()["error"]), (502, "firewall_rule_uncertain"))
        self.pve_create.assert_called_once()

    def test_port_lists_with_spaces_and_udp_ranges_use_native_syntax(self):
        self.grants["VM.Config.Network"] = 0
        args = (106, "lxc", self.ticket)
        fifteen_ports = ", ".join(map(str, range(1, 16)))
        for invalid in ("4 43", "0, 443", "65536", "90 : 80", "22,", fifteen_ports + ": 16"):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.add_rule(*args, dport=invalid).status_code, 400)
        self.pve_create.assert_not_called()

        self.assertEqual(self.add_rule(*args, dport="22, 80, 443", enabled=True).status_code, 201)
        self.assertEqual(self.pve_create.call_args.args[1]["dport"], "22,80,443")
        result = self.add_rule(*args, direction="OUT", protocol="udp", dport="53, 5353 : 5355",
                               source="2001:db8:1::/64", enabled=True)
        self.assertEqual(result.status_code, 201, result.get_json())
        self.assertEqual(self.pve_create.call_args.args[1], {
            "type": "out", "action": "ACCEPT", "proto": "udp", "source": "2001:db8:1::/64",
            "dport": "53,5353:5355", "enable": 1,
        })
        self.assertEqual(self.add_rule(*args, dport=fifteen_ports, enabled=True).status_code, 201)

    def test_expanded_rule_transitions_preserve_native_fields_and_order(self):
        self.grants["VM.Config.Network"] = 0
        for vmid, guest_type, token, enabled in ((105, "qemu", "local", 0), (106, "lxc", self.ticket, 1)):
            with self.subTest(guest_type=guest_type):
                args = (vmid, guest_type, token)
                path = f"{self.start}/{guest_type}/{vmid}/firewall/rules"
                sibling = {"pos": 0, "type": "group", "action": "keep", "enable": 1, "digest": "a" * 40}
                self.maps[path] = [sibling]
                result = self.add_rule(*args, protocol="sctp", sport="10, 20 : 30", dport="1200",
                                       source="2001:db8:1::/64", dest="2001:db8:2::/64",
                                       iface="net1", comment="preserve", log="warning", enabled=bool(enabled))
                self.assertEqual(result.status_code, 201, result.get_json())
                row = self.maps[path][0]
                row['digest'] = "a" * 40
                self.assertEqual((row["proto"], row["sport"], row["dest"]), ("sctp", "10,20:30", "2001:db8:2::/64"))
                default = dict(source="2001:db8:1::/64", dest="2001:db8:2::/64", iface="net1",
                               comment="preserve", log="warning", dport="", sport="", macro="", **{"icmp-type": ""})
                revision = self.read("rules", vmid, guest_type, token=token)[1]["add_rule_revision"]
                updates = [
                    dict(default, protocol="", macro="ssh"),
                    dict(default, protocol="ipv6-icmp", **{"icmp-type": "packet-too-big"}),
                    dict(default, protocol=""),
                ]
                for draft in updates:
                    result = self.add_rule(*args, position=0, **draft)
                    self.assertEqual(result.status_code, 200, (draft, result.get_json()))
                    self.assertEqual((row["pos"], row["enable"], row["iface"], row["comment"], row["log"]),
                                     (0, enabled, "net1", "preserve", "warning"))
                    self.assertEqual(row["dest"], default["dest"])
                    self.assertEqual(self.maps[path][1], dict(sibling, pos=1))
                    self.assertNotIn("sport", row)
                    self.assertNotIn("dport", row)
                    self.assertEqual(row.get("proto", ""), draft["protocol"])
                    self.assertEqual(row.get("macro", ""), draft["macro"].upper())
                    self.assertEqual(row.get("icmp-type", ""), draft.get("icmp-type", ""))
                self.assertEqual(self.add_rule(*args, position=0, revision=revision, **updates[0]).status_code, 409)
                writes = (self.pve_create.call_count, sum(call.args[0][:2] == ["pvesh", "set"]
                                                         for call in self.process.call_args_list))
                self.assertEqual(self.add_rule(*args, position=0, **updates[-1]).status_code, 200)
                self.assertEqual(writes, (self.pve_create.call_count, sum(call.args[0][:2] == ["pvesh", "set"]
                                                                       for call in self.process.call_args_list)))

    def test_options_and_incompatible_rule_fields(self):
        self.grants["VM.Config.Network"] = 0
        args = (106, "lxc", self.ticket)
        code, options = self.read("rule-options", *args[:2], token=self.ticket)
        self.assertEqual(code, 200)
        self.assertEqual(options["macros"], ["Ping", "SSH"])
        self.assertIn({"value": "132", "number": 132, "ports": True}, options["protocols"])
        self.assertIn("packet-too-big", options["icmp_types"]["ipv6-icmp"])
        for changes in (dict(protocol="", sport="22"), dict(protocol="gre", dport="80"),
                        dict(macro="SSH", protocol="tcp"), dict(protocol="", macro="invented", dport=""),
                        dict(protocol="icmp", dport="", **{"icmp-type": "packet-too-big"}),
                        dict(protocol="ipv6-icmp", dport="", dest="192.0.2.1"),
                        dict(protocol="", dport="", source="192.0.2.4", dest="2001:db8::1")):
            with self.subTest(changes=changes):
                self.assertEqual(self.add_rule(*args, **changes).status_code, 400)
        self.pve_create.assert_not_called()
        self.grants.pop("VM.Config.Network")
        self.assertEqual(self.read("rule-options", *args[:2], token=self.ticket)[0], 403)

    def test_edit_legacy_numeric_icmp_without_rewriting_match(self):
        self.grants["VM.Config.Network"] = 0
        path = self.start + "/lxc/106/firewall/rules"
        self.maps[path] = [{"pos": 0, "type": "in", "action": "ACCEPT", "proto": "icmp",
                           "dport": "8", "enable": 1, "digest": "a" * 40}]
        response = self.add_rule(106, "lxc", self.ticket, position=0, protocol="icmp", dport="8",
                                 comment="rename only", **{"icmp-type": ""})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(self.pve_create.call_args.args[1], {"comment": "rename only", "digest": "a" * 40})
        self.assertEqual(self.maps[path][0]["dport"], "8")

    def test_edit_preserves_an_existing_native_macro_and_scoped_reference(self):
        self.grants["VM.Config.Network"] = 0
        path = self.start + "/lxc/106/firewall/rules"
        original = {"pos": 0, "type": "in", "action": "ACCEPT", "macro": "SSH", "proto": "tcp",
                    "dport": "22", "dest": "+sdn/vnet/example", "enable": 0, "digest": "a" * 40}
        self.maps[path] = [original.copy()]
        result = self.add_rule(106, "lxc", self.ticket, position=0, macro="SSH", dest=original["dest"],
                               comment="rename only")
        self.assertEqual(result.status_code, 200, result.get_json())
        self.assertEqual(self.pve_create.call_args.args[1], {"comment": "rename only", "digest": "a" * 40})
        self.assertEqual(self.maps[path][0], dict(original, comment="rename only"))

    def test_scoped_references_are_listed_and_preserved_for_vm_and_lxc(self):
        self.grants["VM.Config.Network"] = 0
        rows = [
            {"type": kind, "scope": scope, "name": "shared", "ref": prefix + "shared", "comment": "private"}
            for kind, prefix in (("alias", ""), ("ipset", "+")) for scope in ("guest", "dc")
        ] + [
            {"type": "ipset", "scope": "sdn", "name": "services", "ref": "+sdn/services"},
            {"type": "alias", "scope": "guest", "name": "bogus", "ref": "dc/other"},
        ]
        for vmid, guest_type, token in ((105, "qemu", "local"), (106, "lxc", self.ticket)):
            with self.subTest(guest_type=guest_type):
                args = (vmid, guest_type, token)
                base = f"{self.start}/{guest_type}/{vmid}/firewall"
                self.maps[base + "/refs"] = rows
                code, options = self.read("rule-options", *args[:2], token=token)
                self.assertEqual(code, 200)
                refs = options["address_references"]
                self.assertEqual({row["value"] for row in refs},
                                 {"guest/shared", "dc/shared", "+guest/shared", "+dc/shared", "+sdn/services"})
                self.assertTrue(all(set(row) == {"value", "type", "scope", "name"} for row in refs))
                result = self.add_rule(*args, source="dc/shared", dest="+guest/shared", enabled=True)
                self.assertEqual(result.status_code, 201)
                row = self.maps[base + "/rules"][0]
                self.assertEqual((row["source"], row["dest"]), ("dc/shared", "+guest/shared"))
                row["digest"] = "a" * 40
                result = self.add_rule(*args, position=0, source="guest/shared", dest="+dc/shared")
                self.assertEqual(result.status_code, 200)
                self.assertEqual((row["source"], row["dest"], row["enable"]), ("guest/shared", "+dc/shared", 1))

    def test_missing_scope_or_denied_reference_catalogue_never_writes(self):
        self.grants["VM.Config.Network"] = 0
        args = (106, "lxc", self.ticket)
        base = f"{self.start}/lxc/106/firewall"
        self.maps[base + "/refs"] = [{"type": "ipset", "scope": "dc", "name": "shared", "ref": "+shared"}]
        code, options = self.read("rule-options", *args[:2], token=self.ticket)
        self.assertEqual(code, 200)
        self.assertEqual(options["address_references"][0]["value"], "+dc/shared")
        for value in ("+guest/shared", "dc/shared", "+dc/missing"):
            result = self.add_rule(*args, source=value)
            self.assertEqual((result.status_code, result.get_json()["error"]), (409, "firewall_reference_changed"))

        def denied_refs(method, url, ticket=None, **options):
            if url == base + "/refs":
                return 403, None
            return self.pve_request(method, url, ticket, **options)

        self.pve.side_effect = denied_refs
        result = self.add_rule(*args, source="+dc/shared")
        self.assertEqual(result.status_code, 403)
        self.pve_create.assert_not_called()
        code, options = self.read("rule-options", *args[:2], token=self.ticket)
        self.assertEqual(code, 200)
        self.assertIsNone(options["address_references"])
        for address in ("192.0.2.0/24", "2001:db8::/64"):
            self.assertEqual(self.add_rule(*args, dest=address).status_code, 201)

    def test_reference_disappearing_during_write_is_uncertain_without_retry(self):
        self.grants["VM.Config.Network"] = 0
        args = (106, "lxc", self.ticket)
        base = f"{self.start}/lxc/106/firewall"
        self.maps[base + "/refs"] = [{"type": "alias", "scope": "guest", "name": "shared", "ref": "shared"}]

        def concurrent_removal(path, parameters, token, *, method):
            result = self.native_create(path, parameters, token, method=method)
            self.maps[base + "/refs"] = []
            return result

        self.pve_create.side_effect = concurrent_removal
        result = self.add_rule(*args, dest="guest/shared")
        self.assertEqual((result.status_code, result.get_json()["error"]), (502, "firewall_rule_uncertain"))
        self.pve_create.assert_called_once()

    def test_rule_log_level_can_be_set_preserved_and_cleared(self):
        self.grants["VM.Config.Network"] = 0
        path = self.start + "/lxc/106/firewall/rules"
        args = (106, "lxc", self.ticket)
        for invalid in ("verbose", "", 6, ["info", "warning"]):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.add_rule(*args, log=invalid).status_code, 400)
        self.pve_create.assert_not_called()
        self.assertEqual(self.add_rule(*args, log="warning").status_code, 201)
        self.maps[path][0]["digest"] = "a" * 40
        self.assertEqual(self.add_rule(*args, position=0, comment="legacy client").status_code, 200)
        self.assertEqual(self.maps[path][0]["log"], "warning")
        self.assertEqual(self.add_rule(*args, position=0, log="info").status_code, 200)
        self.assertEqual(self.read("rules", *args[:2], token=self.ticket)[1]["rules"][0]["log"], "info")
        self.assertEqual(self.add_rule(*args, position=0, log="nolog").status_code, 200)
        self.assertEqual(self.pve_create.call_args.args[1]["delete"], "log")
        self.assertNotIn("log", self.maps[path][0])
        self.assertFalse(self.read("rules", *args[:2], token=self.ticket)[1]["rules"][0]["enabled"])

    def test_state_change_and_delete_use_digest_and_preserve_other_rules(self):
        self.grants["VM.Config.Network"] = 0
        path = self.start + "/lxc/106/firewall/rules"
        self.maps[path] = [
            {"pos": 0, "type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "443", "enable": 0, "digest": "a" * 40},
            {"pos": 1, "type": "in", "action": "DROP", "proto": "tcp", "dport": "22", "enable": 1, "digest": "a" * 40},
        ]
        start = self.read("rules", 106, "lxc", token=self.ticket)[1]
        self.assertEqual(start["writable_rule_positions"], [0, 1])
        payload = {"node": "test-node", "type": "lxc", "revision": start["add_rule_revision"], "pos": 0}
        headers = {"Authorization": f"Bearer {self.ticket}"}
        self.assertEqual(self.client.patch("/api/vms/106/firewall/rules", json={**payload, "enabled": 1},
                                           headers=headers).status_code, 400)
        self.assertEqual(self.client.patch("/api/vms/106/firewall/rules", json={**payload, "enabled": True},
                                           headers=headers).status_code, 200)
        self.assertEqual(self.client.delete("/api/vms/106/firewall/rules", json=payload, headers=headers).status_code, 409)
        self.assertEqual(self.pve_create.call_count, 1)
        self.assertEqual(self.pve_create.call_args.kwargs["method"], "PUT")
        self.assertEqual(self.pve_create.call_args.args[1], {"enable": 1, "digest": "a" * 40})
        payload["revision"] = self.read("rules", 106, "lxc", token=self.ticket)[1]["add_rule_revision"]
        self.assertEqual(self.client.delete("/api/vms/106/firewall/rules", json=payload, headers=headers).status_code, 200)
        self.assertEqual(self.pve_create.call_args.kwargs["method"], "DELETE")
        self.assertEqual(self.pve_create.call_args.args[1], {"digest": "a" * 40})
        self.assertEqual([(row["pos"], row["action"], row["enable"]) for row in self.maps[path]], [(0, "DROP", 1)])

    def test_rule_move_uses_native_slots_and_preserves_rule_fields(self):
        self.grants["VM.Config.Network"] = 0
        for vmid, guest_type, token in ((105, "qemu", "local"), (106, "lxc", self.ticket)):
            with self.subTest(guest_type=guest_type):
                path = f"{self.start}/{guest_type}/{vmid}/firewall/rules"
                original = [
                    {"pos": 0, "type": "in", "action": "DROP", "proto": "tcp", "source": "0.0.0.0/0", "enable": 1},
                    {"pos": 1, "type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "22", "enable": 1},
                    {"pos": 2, "type": "group", "action": "web", "enable": 0},
                    {"pos": 3, "type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "443", "enable": 1},
                ]
                self.maps[path] = [dict(row, digest="a" * 40) for row in original]
                for source, target, slot, expected in ((0, 3, 4, [1, 2, 3, 0]), (3, 0, 0, [0, 1, 2, 3]), (0, 1, 2, [1, 0, 2, 3])):
                    revision = self.read("rules", vmid, guest_type, token=token)[1]["add_rule_revision"]
                    response = self.client.patch(f"/api/vms/{vmid}/firewall/rules", headers={"Authorization": f"Bearer {token}"},
                                                 json={"node": "test-node", "type": guest_type, "revision": revision,
                                                       "pos": source, "to": target})
                    self.assertEqual(response.status_code, 200)
                    result = response.get_json()
                    self.assertTrue(result["moved"])
                    self.assertNotEqual(result["rules_snapshot"]["add_rule_revision"], revision)
                    readback = self.read("rules", vmid, guest_type, token=token)[1]
                    self.assertEqual(result["rules_snapshot"], {key: value for key, value in readback.items()
                                                               if key not in ("vmid", "node", "type")})
                    self.assertEqual(self.maps[path], [dict(original[i], pos=pos, digest="a" * 40)
                                                       for pos, i in enumerate(expected)])
                    if token == self.ticket:
                        self.pve_create.assert_called_with(f"{path}/{source}", {"digest": "a" * 40, "moveto": slot},
                                                           self.ticket, method="PUT")
                    else:
                        self.assertTrue(any(call.args[0] == ["pvesh", "set", f"{path}/{source}",
                                                             "--digest", "a" * 40, "--moveto", str(slot)]
                                            for call in self.process.call_args_list))

    def test_rule_move_rejects_mixed_stale_or_missing_confirmation_results(self):
        self.grants["VM.Config.Network"] = 0
        path = f"{self.start}/lxc/106/firewall/rules"
        self.maps[path] = [
            {"pos": 0, "type": "in", "action": "DROP", "enable": 1, "digest": "a" * 40},
            {"pos": 1, "type": "in", "action": "ACCEPT", "enable": 1, "digest": "a" * 40},
        ]
        headers = {"Authorization": f"Bearer {self.ticket}"}
        revision = self.read("rules", 106, "lxc", token=self.ticket)[1]["add_rule_revision"]
        payload = {"node": "test-node", "type": "lxc", "revision": revision, "pos": 0, "to": 1}
        endpoint = "/api/vms/106/firewall/rules"
        for values in ({"to": True}, {"to": 0}, {"to": 2}, {"enabled": False}):
            self.assertEqual(self.client.patch(endpoint, headers=headers, json={**payload, **values}).status_code, 400)
        self.maps[path] = [dict(row, digest="b" * 40) for row in self.maps[path]]
        self.assertEqual(self.client.patch(endpoint, headers=headers, json=payload).status_code, 409)
        self.pve_create.assert_not_called()
        self.pve_create.side_effect = None
        self.pve_create.return_value = 200
        payload["revision"] = self.read("rules", 106, "lxc", token=self.ticket)[1]["add_rule_revision"]
        uncertain = self.client.patch(endpoint, headers=headers, json=payload)
        self.assertEqual(uncertain.status_code, 502)
        self.assertNotIn("rules_snapshot", uncertain.get_json())
        self.pve_create.assert_called_once()

    def test_native_overview_batch_and_older_installation_fallback(self):
        result = {"guest": {}, "host": {}, "cluster": None, "config": [], "service": None}
        with patch.object(guest_firewall_reads.socket, "gethostname", return_value="test-node.example"), \
             patch.object(guest_firewall_reads.subprocess, "run") as run, \
             patch.object(guest_firewall_reads, "collect") as fallback:
            run.return_value.stdout = json.dumps(result)
            self.assertEqual(guest_firewall_reads.read_overview("test-node", "lxc", "106"), result)
            self.assertEqual(run.call_args.args[0][-3:], ["test-node", "lxc", "106"])
            fallback.assert_not_called()
            run.return_value.stdout = "unsupported"
            self.assertIs(guest_firewall_reads.read_overview("test-node", "lxc", "106"), fallback.return_value)
            run.reset_mock()
            self.assertIs(guest_firewall_reads.read_overview("other-node", "lxc", "106"), fallback.return_value)
            run.assert_not_called()

    def test_write_refuses_permissions_identity_invalid_and_stale_forms(self):
        revision = self.read("rules")[1]["add_rule_revision"]
        self.assertEqual(self.add_rule(token=self.ticket, revision=revision).status_code, 403)
        self.assertEqual(self.add_rule(guest_type="lxc", revision=revision).status_code, 409)
        self.assertEqual(self.add_rule(revision=revision, iface="eth0").status_code, 400)
        self.assertEqual(self.add_rule(revision=revision, iface="net44").status_code, 400)
        self.assertEqual(self.add_rule(revision=revision, enable=1).status_code, 400)
        self.assertEqual(self.add_rule(revision=revision, dport="100:22").status_code, 400)
        self.assertEqual(self.add_rule(revision="old").status_code, 409)
        self.profile = "observer"
        self.assertIsNone(self.read("rules")[1]["add_rule_revision"])
        self.assertEqual(self.add_rule(revision=revision).status_code, 403)
        self.pve_create.assert_not_called()
        self.assertFalse(any(call.args[0][1] == "create" for call in self.process.call_args_list))

    def test_uncertain_rule_readback_never_retries_write(self):
        self.grants["VM.Config.Network"] = 0
        self.pve_create.side_effect = None
        self.pve_create.return_value = 200
        response = self.add_rule(token=self.ticket)
        self.assertEqual((response.status_code, response.get_json()["error"]), (502, "firewall_rule_uncertain"))
        self.assertEqual(self.pve_create.call_count, 1)

    def test_both_guest_types_use_current_interface_flags_and_ignore_host_enable(self):
        for vmid, vm_type in ((105, "qemu"), (106, "lxc")):
            with self.subTest(vm_type=vm_type):
                code, status = self.read("status", vmid, vm_type)
                self.assertEqual((code, status["status"], status["service"]), (200, "configured", "running"))
                self.assertEqual([item["name"] for item in status["interfaces"]], ["net0", "net1"])
                self.assertEqual((status["vmid"], status["type"], status["node"]), (vmid, vm_type, "test-node"))
        self.assertFalse(any("firewall/log" in call.args[0][2] for call in self.process.call_args_list))

    def test_overview_overlaps_independent_reads_and_selects_service_from_node_settings(self):
        host_path = self.start + "/firewall/options"
        cluster_path = "/cluster/firewall/options"
        guest_path = self.start + "/qemu/105/firewall/options"
        service_path = self.start + "/services/proxmox-firewall/state"
        self.maps[host_path] = {"nftables": 1}
        self.maps[service_path] = {"service": "proxmox-firewall", "active-state": "active"}
        rendezvous = threading.Barrier(3)
        host_ready = threading.Event()

        def overlapping_read(command, **kwargs):
            path = command[2]
            if path in (host_path, cluster_path, guest_path):
                rendezvous.wait(timeout=2)
            if path == service_path:
                self.assertTrue(host_ready.is_set())
            data = self.run_pvesh(command, **kwargs)
            if path == host_path:
                host_ready.set()
            return data

        self.process.side_effect = overlapping_read
        code, status = self.read("status")
        self.assertEqual((code, status["backend"], status["service"]), (200, "nftables", "running"))
        paths = [call.args[0][2] for call in self.process.call_args_list if call.args[0][:2] == ["pvesh", "get"]]
        self.assertCountEqual(paths, [host_path, cluster_path, guest_path, service_path,
                                      self.start + "/qemu/105/pending"])

    def test_partial_coverage_and_pending_add_change_remove(self):
        self.maps[self.start + "/lxc/106/pending"] = [
            {"key": "net0", "value": "bridge=vmbr0,firewall=1", "delete": 2},
            {"key": "net1", "value": "bridge=vmbr1", "pending": "bridge=vmbr1,firewall=1"},
            {"key": "net2", "pending": "bridge=vmbr0,firewall=1"},
            {"key": "irrelevant", "value": "do not transmit"},
        ]
        code, data = self.read("status", 106, "lxc")
        self.assertEqual((code, data["status"]), (200, "partial"))
        self.assertEqual([(row["coverage"], row["pending"], row["pending_flag"]) for row in data["interfaces"]],
                         [("configured", "remove", None), ("disabled", "change", True), ("absent", "add", True)])
        self.assertNotIn("do not transmit", str(data))

    def test_disabled_unknown_and_no_network_are_distinct(self):
        cluster = "/cluster/firewall/options"
        self.maps[cluster] = {"enable": 0}
        self.assertEqual(self.read("status")[1]["status"], "disabled")
        self.maps[cluster] = subprocess.TimeoutExpired([], 6)
        self.assertEqual(self.read("status")[1]["status"], "unknown")
        self.maps[cluster] = {"enable": 1}
        self.maps[self.start + "/qemu/105/pending"] = [{"key": "net0", "value": False}]
        self.assertEqual(self.read("status")[1]["status"], "unknown")
        self.maps[self.start + "/qemu/105/pending"] = []
        self.assertEqual(self.read("status")[1]["status"], "noInterfaces")
        self.maps[self.start + "/qemu/105/pending"] = [{"key": "net0", "value": "bridge=vmbr0,firewall=1"}]
        self.maps[self.start + "/firewall/options"] = {"nftables": 1}
        service = self.start + "/services/proxmox-firewall/state"
        self.maps[service] = {"service": "proxmox-firewall", "unit-state": "not-found"}
        self.assertEqual(self.read("status")[1]["status"], "unknown")
        self.maps[service] = {"service": "proxmox-firewall", "active-state": "inactive"}
        self.assertEqual(self.read("status")[1]["status"], "disabled")

    def test_native_timed_cluster_enable_boundary(self):
        for timestamp, enabled in ((941, True), (940, True), (939, False)):
            with self.subTest(timestamp=timestamp):
                self.maps["/cluster/firewall/options"] = {"enable": timestamp}
                self.assertIs(self.read("status")[1]["cluster_enabled"], enabled)

    def test_native_order_and_disabled_group_are_preserved(self):
        self.maps[self.start + "/qemu/105/firewall/rules"] = [
            {"pos": 0, "type": "in", "action": "ACCEPT", "enable": 1, "dport": "443", "digest": "private"},
            {"pos": 1, "type": "group", "action": "web-access", "enable": 0, "iface": "net1"},
            {"pos": 2, "type": "out", "action": "DROP", "enable": 1},
        ]
        code, data = self.read("rules")
        self.assertEqual(code, 200)
        self.assertEqual([(rule["pos"], rule["action"], rule["enabled"]) for rule in data["rules"]],
                         [(0, "ACCEPT", True), (1, "web-access", False), (2, "DROP", True)])
        self.assertNotIn("digest", data["rules"][0])

    def test_native_empty_log_file_error_and_foreign_line_are_distinct(self):
        log_path = self.start + "/qemu/105/firewall/log"
        self.assertEqual(self.read("log")[1]["logs"], [])
        for value in ([{"n": 1, "t": "unable to open file - No such file or directory"}],
                      [{"n": 1, "t": "106 IN ACCEPT"}], {"logs": []},
                      subprocess.CalledProcessError(404, [])):
            with self.subTest(value=value):
                self.maps[log_path] = value
                self.assertEqual(self.read("log"), (502, {"error": "firewall_read_failed"}))
        self.maps[log_path] = [{"n": 3, "t": "105 IN ACCEPT"}]
        self.assertEqual(self.read("log")[1], {"node": "test-node", "type": "qemu", "vmid": 105,
                                              "logs": self.maps[log_path], "log_lines": 1})
        self.read_config.assert_not_called()
        legacy = self.client.get("/api/vms/105/firewall/log?start=2&limit=5",
                                 headers={"Authorization": "Bearer local"})
        self.assertEqual(legacy.get_json(), {"node": "test-node", "type": "qemu", "vmid": 105,
                                             "logs": self.maps[log_path], "log_lines": 1,
                                             "name": "test-vm", "firewall_enabled": True})
        self.read_config.assert_called_once_with("test-node", "qemu", 105)
        self.assertEqual(self.process.call_args.args[0][-4:], ["--start", "2", "--limit", "5"])

    def test_ticket_log_reads_a_full_page_with_a_large_native_response(self):
        self.grants = {"VM.Console": 0}
        rows = [{"n": pos, "t": "105 4 tap105i0-IN " + ("SRC=192.0.2.42 DST=192.0.2.1 " * 12)}
                for pos in range(5000)]
        body = json.dumps({"data": rows}).encode()
        self.assertGreater(len(body), 1024 * 1024)

        class NativeResponse(io.BytesIO):
            status = 200

        def open_native(request, **kwargs):
            url = urlsplit(request.full_url)
            if url.path.endswith("/access/permissions"):
                return NativeResponse(b'{"data": {"/vms/105": {"VM.Console": 0}}}')
            self.assertTrue(url.path.endswith("/qemu/105/firewall/log"))
            self.assertEqual(parse_qs(url.query), {"start": ["0"], "limit": ["5000"]})
            return NativeResponse(body)

        self.pve.side_effect = pve_auth._request
        with patch.object(pve_auth.urllib.request, "urlopen", side_effect=open_native):
            response = self.client.get("/api/vms/105/firewall/log?node=test-node&type=qemu&limit=5000",
                                       headers={"Authorization": f"Bearer {self.ticket}"})
        self.assertEqual(response.status_code, 200, response.get_json().get("error"))
        self.assertEqual(response.get_json()["logs"], rows)
        self.process.assert_not_called()

    def test_monitor_guard_precedes_all_pve_reads_and_methods_are_read_only(self):
        self.assertEqual(self.read("status", token=None)[0], 401)
        self.profile = permissions.custom_profile(["node"], [])
        self.assertEqual(self.read("rules")[0], 403)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.client.open("/api/vms/105/firewall/log", method=method).status_code, 405)
        self.pve.assert_not_called()
        self.stat.assert_not_called()
        self.read_inventory.assert_not_called()
        self.process.assert_not_called()

    def test_explicit_open_mode_manages_firewall_without_an_account_on_vm_and_lxc(self):
        self.monitor_config = {"access_mode": "open"}
        self.maps["/cluster/firewall/groups"] = [{"group": "web-access"}, {"group": "admin-net"}]
        for vmid, kind in ((105, "qemu"), (106, "lxc")):
            with self.subTest(kind=kind):
                guest = (vmid, kind, None)
                base = f"{self.start}/{kind}/{vmid}/firewall"
                self.maps[base + "/rules"] = [
                    {"pos": 0, "type": "in", "action": "ACCEPT", "enable": 1, "digest": "a" * 40},
                    {"pos": 1, "type": "group", "action": "admin-net", "enable": 0, "digest": "a" * 40},
                ]
                self.assertTrue(self.read("status", *guest[:2], token=None)[1]["can_configure"])
                self.assertTrue(self.read("status", *guest[:2], token=self.ticket)[1]["can_configure"])
                self.assertEqual(self.read("log", *guest[:2], token=None), (200, {
                    "vmid": vmid, "node": "test-node", "type": kind, "logs": [], "log_lines": 0,
                }))
                self.assertEqual(self.read("rule-options", *guest[:2], token=None)[1]["security_groups"],
                                 ["admin-net", "web-access"])
                first = self.read("rules", *guest[:2], token=None)[1]
                self.assertEqual(first["editable_rule_positions"], [0, 1])
                self.assertEqual(self.add_rule(*guest, enabled=True).status_code, 201)
                group_draft = {"direction": "GROUP", "action": "web-access", "iface": "net1"}
                self.assertEqual(self.submit_rule(*guest, rule=group_draft).status_code, 201)
                stale = self.add_rule(*guest, revision=first["add_rule_revision"])
                self.assertEqual(stale.get_json()["error"], "firewall_rules_changed")
                self.assertEqual(self.add_rule(*guest, position=2, dport="443").status_code, 200)
                self.assertEqual(self.submit_rule(*guest, position=3, rule=group_draft).status_code, 200)
                self.assertEqual(self.maps[base + "/rules"][2]["dport"], "443")
                self.assertEqual(self.maps[base + "/rules"][3]["enable"], 0)
                self.assertEqual(self.maps[base + "/rules"][3]["action"], "web-access")

                def change_rule(method, position, **fields):
                    view = self.read("rules", *guest[:2], token=None)[1]
                    return self.client.open(f"/api/vms/{vmid}/firewall/rules", method=method, json={
                        "node": "test-node", "type": kind, "revision": view["add_rule_revision"], "pos": position, **fields,
                    })

                self.assertEqual(change_rule("PATCH", 3, enabled=True).status_code, 200)
                moved = change_rule("PATCH", 3, to=2)
                self.assertEqual(moved.status_code, 200, moved.get_json())
                self.assertEqual(moved.get_json()["rules_snapshot"]["rules"][2]["action"], "web-access")
                self.assertEqual(change_rule("DELETE", 2).status_code, 200)

                initial = self.settings(*guest)
                update = self.save_settings(initial, None, options={"dhcp": False, "radv": True},
                                            interfaces={"net0": False})
                self.assertEqual(update.status_code, 200, update.get_json())
                self.assertEqual(update.get_json()["applied"], ["interfaces", "settings"])
                saved = self.settings(*guest)
                self.assertIs(saved["settings"]["dhcp"], False)
                self.assertIs(saved["settings"]["radv"], True)
                self.assertIs(next(row["flag"] for row in saved["interfaces"] if row["name"] == "net0"), False)
                self.assertEqual(self.save_settings(initial, None, options={"dhcp": True}, interfaces={}).status_code, 409)
                resolved = self.save_settings(saved, None, options={"dhcp": None}, interfaces={})
                self.assertEqual(resolved.get_json()["applied"], ["settings"])
                self.assertIsNone(self.settings(*guest)["settings"]["dhcp"])
        self.verify_token.assert_not_called()
        self.pve.assert_not_called()
        self.pve_create.assert_not_called()
        self.assertTrue(any(call.args[0][:2] == ["pvesh", "set"] for call in self.process.call_args_list))

    def firewall_write_requests(self, vmid, kind, token):
        guest = {"node": "test-node", "type": kind, "revision": "stale"}
        options = {"options": {"dhcp": True}, "interfaces": {}}
        rule = {"rule": {"direction": "GROUP", "action": "web-access"}}
        objects = {"selected": "", "kind": "ipset", "action": "create", "target": "", "data": {"name": "sample"}}
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return [
            self.client.open(f"/api/vms/{vmid}/firewall/{section}", method=method, json={**guest, **body}, headers=headers)
            for section, method, body in (
                ("settings", "PUT", options), ("rules", "POST", rule), ("rules", "PUT", {"pos": 0, **rule}),
                ("rules", "PATCH", {"pos": 0, "enabled": False}), ("rules", "DELETE", {"pos": 0}),
                ("objects", "POST", objects),
            )
        ]

    def test_non_admin_and_non_authenticated_modes_block_direct_firewall_writes(self):
        original = json.dumps(self.maps)
        for config, token, profile, expected in (
            ({}, None, "admin", 403),
            ({"configured": True}, "local", "admin", 403),
            ({"access_mode": "read_only"}, None, "admin", 403),
            ({"access_mode": "read_only", "declined": True}, self.ticket, "admin", 403),
            ({"enabled": True, "access_mode": "open"}, None, "admin", 401),
            ({"enabled": True}, "expired", "admin", 401),
            ({"pve_auth": True, "access_mode": "open"}, None, "admin", 401),
            ({"pve_auth": True}, "expired", "admin", 401),
            ({"enabled": True}, "local", "observer", 403),
            ({"pve_auth": True}, self.ticket, "operator", 403),
        ):
            with self.subTest(mode=config, profile=profile, expected=expected):
                self.monitor_config, self.profile = config, profile
                for vmid, kind in ((105, "qemu"), (106, "lxc")):
                    self.assertEqual([result.status_code for result in self.firewall_write_requests(vmid, kind, token)],
                                     [expected] * 6)
        self.assertEqual(json.dumps(self.maps), original)
        self.pve.assert_not_called()
        self.pve_create.assert_not_called()
        self.read_inventory.assert_not_called()
        self.process.assert_not_called()

    def test_read_only_has_no_firewall_management_capabilities_even_with_a_ticket_header(self):
        self.monitor_config = {"access_mode": "read_only"}
        for vmid, kind in ((105, "qemu"), (106, "lxc")):
            with self.subTest(kind=kind):
                self.assertFalse(self.read("status", vmid, kind, token=self.ticket)[1]["can_configure"])
                rules = self.read("rules", vmid, kind, token=self.ticket)[1]
                self.assertIsNone(rules["add_rule_revision"])
                self.assertEqual(rules["editable_rule_positions"], [])
                self.assertEqual(rules["writable_rule_positions"], [])
                self.assertIsNone(self.objects(vmid, kind, self.ticket).get_json()["revision"])
                self.assertEqual(self.read("settings", vmid, kind, token=self.ticket)[0], 403)
                self.assertEqual(self.read("rule-options", vmid, kind, token=self.ticket)[0], 403)
                self.assertEqual(self.read("log", vmid, kind, token=self.ticket)[0], 200)
        self.verify_token.assert_not_called()
        self.pve.assert_not_called()
        self.pve_create.assert_not_called()
        self.assertFalse(any(call.args[0][0] == "pvesh" and call.args[0][1] != "get"
                             for call in self.process.call_args_list))

    def test_pve_admin_needs_the_network_privilege_on_the_requested_guest_for_every_write(self):
        self.monitor_config = {"pve_auth": True}
        for vmid, kind, other in ((105, "qemu", 106), (106, "lxc", 105)):
            with self.subTest(kind=kind):
                self.guest_grants = {
                    f"/vms/{vmid}": {"VM.Audit": 0, "VM.Console": 0},
                    f"/vms/{other}": {"VM.Audit": 0, "VM.Config.Network": 0},
                }
                self.assertFalse(self.read("status", vmid, kind, token=self.ticket)[1]["can_configure"])
                self.assertIsNone(self.read("rules", vmid, kind, token=self.ticket)[1]["add_rule_revision"])
                self.assertIsNone(self.objects(vmid, kind, self.ticket).get_json()["revision"])
                self.pve.reset_mock()
                self.assertEqual([result.status_code for result in self.firewall_write_requests(vmid, kind, self.ticket)],
                                 [403] * 6)
                self.assertEqual([call.args[1] for call in self.pve.call_args_list],
                                 [f"/access/permissions?path=%2Fvms%2F{vmid}"] * 6)
        self.pve_create.assert_not_called()
        self.process.assert_not_called()

    def test_native_audit_and_console_are_independent_and_precede_lookup(self):
        self.grants = {"VM.Audit": 0}
        self.assertEqual(self.read("log", token=self.ticket)[0], 403)
        self.read_inventory.assert_not_called()
        self.assertEqual(self.read("status", token=self.ticket)[0], 200)
        self.assertEqual(self.read("rules", token=self.ticket)[0], 200)
        self.grants = {"VM.Console": 0}
        self.read_inventory.reset_mock()
        self.assertEqual(self.read("status", token=self.ticket)[0], 403)
        self.assertEqual(self.read("rules", token=self.ticket)[0], 403)
        self.read_inventory.assert_not_called()
        self.assertEqual(self.read("log", token=self.ticket)[0], 200)
        self.process.assert_not_called()

    def test_wrong_target_and_concurrent_move_are_rejected(self):
        self.assertEqual(self.read("status", vm_type="lxc")[0], 409)
        self.assertEqual(self.read("rules", node="other-node")[0], 409)
        self.process.assert_not_called()
        self.read_inventory.side_effect = [
            self.inventory, {"105": {"type": "qemu", "node": "other-node"}},
        ]
        self.assertEqual(self.read("log"), (409, {"error": "guest_changed"}))

    def test_changed_configuration_signature_discards_result(self):
        self.stat.side_effect = [
            SimpleNamespace(st_ino=40, st_mtime_ns=500, st_size=200),
            SimpleNamespace(st_ino=41, st_mtime_ns=500, st_size=200),
        ]
        self.assertEqual(self.read("rules"), (409, {"error": "guest_changed"}))


if __name__ == "__main__":
    unittest.main()
