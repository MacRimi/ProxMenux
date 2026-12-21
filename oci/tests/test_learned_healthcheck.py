"""What is in the container decides how an operation checks it: the running
application is asked before it is stopped, and the new container is checked
the way it answered. What was learned is never saved in the record."""

import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "remote"), str(ROOT / "src")]

import oci_instance_transaction as transaction  # noqa: E402

CONFIG = b"arch: amd64\nnet0: name=eth0,bridge=vmbr0,ip=dhcp\n"
OPENCLOUD = {"scheme": "https", "port": 9200, "path": "/", "timeout_seconds": 240,
             "request_timeout_seconds": 15, "stability_seconds": 4, "verify_tls": False}


def answering(rule):
    """A probe_http that answers each request as rule(url, any_status) says."""
    calls = []

    def probe(args):
        calls.append(args)
        return rule(args[-1], "-w" in args)
    probe.calls = calls
    return probe


class Learning(unittest.TestCase):
    def learn(self, rule, check=OPENCLOUD, address=(["curl"], "192.0.2.15"), uptime=86400):
        probe = answering(rule)
        with patch.object(transaction, "probe_address", return_value=address), \
                patch.object(transaction, "probe_http", side_effect=probe), \
                patch.object(transaction, "container_uptime", return_value=uptime), \
                patch.object(transaction, "log"), patch.object(transaction, "LEARN_SECONDS", 0):
            return transaction.learn_healthcheck(120, dict(check), CONFIG), probe.calls

    def test_the_check_as_it_is_when_the_application_answers_it(self):
        (check, url, how), _ = self.learn(lambda url, any_status: (b"", 0))
        self.assertEqual((check, url, how), (OPENCLOUD, "https://192.0.2.15:9200/", "answered"))

    def test_the_other_scheme_when_tls_ends_in_front_of_it(self):
        (check, url, how), _ = self.learn(lambda url, any_status: (b"", 0 if url.startswith("http://") else 35))
        self.assertEqual(check, dict(OPENCLOUD, scheme="http"))
        self.assertEqual((url, how), ("http://192.0.2.15:9200/", "answered"))

    def test_any_status_for_an_answer_below_500(self):
        def rule(url, any_status):
            if url.startswith("https://"):
                return b"", 35
            return (b"400", 0) if any_status else (b"", 22)
        (check, _, how), _ = self.learn(rule)
        self.assertEqual(check, dict(OPENCLOUD, scheme="http", accept_any_status=True))
        self.assertEqual(how, "answered")

    def test_a_server_error_is_not_an_answer(self):
        (check, url, how), _ = self.learn(lambda url, any_status: (b"503", 0) if any_status else (b"", 22))
        self.assertEqual((check, url, how), (transaction.RUNNING_CHECK, None, "silent"))

    def test_a_status_over_the_own_scheme_is_not_traded_for_the_other_scheme(self):
        # A TLS listener asked over plain HTTP answers 400 or a redirect: that
        # only proves the listener, not the application behind it.
        def rule(url, any_status):
            if url.startswith("https://"):
                return (b"401", 0) if any_status else (b"", 22)
            return (b"400", 0) if any_status else (b"", 0)
        (check, url, how), calls = self.learn(rule)
        self.assertEqual((check, url), (dict(OPENCLOUD, accept_any_status=True), "https://192.0.2.15:9200/"))
        self.assertFalse(any(call[-1].startswith("http://") for call in calls))

    def test_an_application_started_recently_keeps_its_own_check(self):
        # It may still be starting: the time its own check gives it decides.
        for uptime in (10, 239, None):
            with self.subTest(uptime=uptime):
                (check, url, how), _ = self.learn(lambda url, any_status: (b"", 7), uptime=uptime)
                self.assertEqual((check, url, how), (OPENCLOUD, None, "kept"))
        (check, _, how), _ = self.learn(lambda url, any_status: (b"", 7), uptime=240)
        self.assertEqual((check, how), (transaction.RUNNING_CHECK, "silent"))

    def test_the_uptime_comes_from_proxmox(self):
        with patch.object(transaction, "run", return_value=b"cpus: 2\nstatus: running\nuptime: 4123\nvmid: 120\n") as run:
            self.assertEqual(transaction.container_uptime(120), 4123)
        run.assert_called_once_with("pct", "status", "120", "--verbose")
        for answer in (b"status: running\n", RuntimeError("pct failed")):
            with self.subTest(answer=answer), patch.object(transaction, "run", side_effect=[answer]):
                self.assertIsNone(transaction.container_uptime(120))

    def test_an_answer_in_another_protocol(self):
        (check, _, how), _ = self.learn(lambda url, any_status: (b"000", 52 if url.startswith("http://") else 35))
        self.assertEqual(check, dict(OPENCLOUD, scheme="http", accept_any_status=True, accept_non_http=True))

    def test_nothing_answering_leaves_only_the_container_running(self):
        (check, url, how), _ = self.learn(lambda url, any_status: (b"", 7))
        self.assertEqual((check, url, how), (transaction.RUNNING_CHECK, None, "silent"))

    def test_each_address_is_asked_once_for_each_way_of_asking_in_a_pass(self):
        _, calls = self.learn(lambda url, any_status: (b"", 7))
        # Two schemes, asked strictly and with any status.
        self.assertEqual(len(calls), 4)
        self.assertEqual(len({tuple(c) for c in calls}), 4)

    def test_without_an_address_nothing_is_waited_for(self):
        with patch.object(transaction, "time") as clock:
            (check, _, how), calls = self.learn(lambda url, any_status: (b"", 0), address=(["curl"], None))
        self.assertEqual((check, how), (transaction.RUNNING_CHECK, "silent"))
        self.assertEqual(calls, [])
        clock.sleep.assert_not_called()

    def test_a_few_passes_within_the_budget(self):
        seen = []

        def rule(url, any_status):
            seen.append(url)
            # The application answers on the second pass.
            return (b"", 0) if len(seen) > 4 else (b"", 7)
        probe = answering(rule)
        with patch.object(transaction, "probe_address", return_value=(["curl"], "192.0.2.15")), \
                patch.object(transaction, "probe_http", side_effect=probe), patch.object(transaction, "log"), \
                patch.object(transaction.time, "monotonic", side_effect=[0, 3, 6]), \
                patch.object(transaction.time, "sleep") as sleep:
            check, url, how = transaction.learn_healthcheck(120, dict(OPENCLOUD), CONFIG)
        self.assertEqual((check, how), (OPENCLOUD, "answered"))
        sleep.assert_called_once()

    def test_running_and_home_assistant_checks_are_left_as_they_are(self):
        for check in ({"type": "running", "timeout_seconds": 90, "stability_seconds": 20},
                      {"type": "haos", "timeout_seconds": 1200}):
            with self.subTest(check=check), patch.object(transaction, "probe_http") as probe:
                self.assertEqual(transaction.learn_healthcheck(120, check, CONFIG), (check, None, "kept"))
                probe.assert_not_called()

    def test_probe_errors_keep_the_own_check(self):
        # Only an application seen not answering is checked less.
        with patch.object(transaction, "probe_address", side_effect=RuntimeError("lxc-attach failed")), \
                patch.object(transaction, "container_uptime", return_value=86400), \
                patch.object(transaction, "log"), patch.object(transaction, "LEARN_SECONDS", 0):
            self.assertEqual(transaction.learn_healthcheck(120, dict(OPENCLOUD), CONFIG), (OPENCLOUD, None, "kept"))

    def test_a_probe_error_is_asked_again_within_the_budget(self):
        clock = iter(range(0, 1000, 3))
        with patch.object(transaction, "probe_address",
                          side_effect=[RuntimeError("pct config failed"), (["curl"], "192.0.2.15")]), \
                patch.object(transaction, "probe_http", return_value=(b"", 0)), \
                patch.object(transaction, "log"), \
                patch.object(transaction.time, "monotonic", side_effect=lambda: next(clock)), \
                patch.object(transaction.time, "sleep") as sleep:
            check, url, how = transaction.learn_healthcheck(120, dict(OPENCLOUD), CONFIG)
        self.assertEqual((check, how), (OPENCLOUD, "answered"))
        sleep.assert_called_once()

    def clocked(self, step, budget=30):
        """Each request takes step seconds of a fake clock."""
        now = [0]

        def probe(args):
            now[0] += step
            return b"", 28
        with patch.object(transaction, "probe_address", return_value=(["curl"], "192.0.2.15")), \
                patch.object(transaction, "probe_http", side_effect=probe) as asked, \
                patch.object(transaction, "container_uptime", return_value=86400), \
                patch.object(transaction, "log"), \
                patch.object(transaction.time, "monotonic", side_effect=lambda: now[0]), \
                patch.object(transaction.time, "sleep", side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)):
            result = transaction.learn_healthcheck(120, dict(OPENCLOUD), CONFIG, budget=budget)
        return result, asked.call_count

    def test_the_first_pass_asks_every_way_once_however_long_it_takes(self):
        (check, _, how), calls = self.clocked(step=20)
        self.assertEqual((check, how, calls), (transaction.RUNNING_CHECK, "silent", 4))

    def test_later_passes_stop_with_the_budget_before_each_request(self):
        # The first pass ends at 24 s, the second starts at 27 s and only
        # makes one request before the budget runs out.
        (_, _, how), calls = self.clocked(step=6)
        self.assertEqual((how, calls), ("silent", 5))


class Messages(unittest.TestCase):
    def test_what_was_learned_is_shown(self):
        template = {"proxmox": {"installer_profile": {"startup_healthcheck": dict(OPENCLOUD)}}}
        with patch.object(transaction, "learn_healthcheck",
                          return_value=(dict(OPENCLOUD, scheme="http"), "http://192.0.2.15:9200/", "answered")), \
                patch.object(transaction, "msg_info"), patch.object(transaction, "msg_ok") as ok, \
                patch.object(transaction, "log"):
            base, learned = transaction.learn_before_stop(120, template, CONFIG)
        self.assertEqual((base, learned), (OPENCLOUD, dict(OPENCLOUD, scheme="http")))
        self.assertIn("http://192.0.2.15:9200/", ok.call_args.args[0])
        with patch.object(transaction, "learn_healthcheck",
                          return_value=(dict(transaction.RUNNING_CHECK), None, "silent")), \
                patch.object(transaction, "msg_info"), patch.object(transaction, "msg_warn") as warn, \
                patch.object(transaction, "log"):
            transaction.learn_before_stop(120, template, CONFIG)
        self.assertIn("does not answer", warn.call_args.args[0])

    def test_the_live_variables_give_the_check_that_is_asked(self):
        template = {"container_contract": {"environment": [{"name": "PORT", "example": "5055"}]},
                    "proxmox": {"installer_profile": {"startup_healthcheck": dict(OPENCLOUD, port=5055)}}}
        config = CONFIG + b"lxc.environment.runtime: PORT=5056\n"
        with patch.object(transaction, "learn_healthcheck", return_value=(None, None, "silent")) as learn, \
                patch.object(transaction, "msg_info"), patch.object(transaction, "msg_warn"), \
                patch.object(transaction, "log"):
            transaction.learn_before_stop(120, template, config)
        self.assertEqual(learn.call_args.args[1]["port"], 5056)


class Adaptation(unittest.TestCase):
    def test_an_update_gets_what_was_learned(self):
        learned = dict(OPENCLOUD, scheme="http")
        self.assertEqual(transaction.adapted_healthcheck(learned, OPENCLOUD, OPENCLOUD), learned)
        self.assertEqual(transaction.adapted_healthcheck(OPENCLOUD, OPENCLOUD, OPENCLOUD), OPENCLOUD)

    def test_a_modification_keeps_its_own_port_and_path(self):
        learned = dict(OPENCLOUD, scheme="http", accept_any_status=True)
        target = dict(OPENCLOUD, port=9300, path="/status")
        self.assertEqual(transaction.adapted_healthcheck(learned, OPENCLOUD, target),
                         dict(target, accept_any_status=True))
        same_port = dict(OPENCLOUD, path="/status")
        self.assertEqual(transaction.adapted_healthcheck(learned, OPENCLOUD, same_port),
                         dict(same_port, scheme="http", accept_any_status=True))

    def test_only_running_is_carried_when_nothing_answered(self):
        target = dict(OPENCLOUD, port=9300)
        self.assertEqual(transaction.adapted_healthcheck(dict(transaction.RUNNING_CHECK), OPENCLOUD, target),
                         transaction.RUNNING_CHECK)

    def test_a_target_that_only_runs_stays_so(self):
        target = dict(transaction.RUNNING_CHECK)
        self.assertEqual(transaction.adapted_healthcheck(dict(OPENCLOUD, scheme="http"), OPENCLOUD, target), target)

    def operation(self, record_check, candidate_check, was_running=True, learned=None):
        record = {"template": {"proxmox": {"installer_profile": {"startup_healthcheck": record_check}}}}
        candidate = {"template": {"proxmox": {"installer_profile": {"startup_healthcheck": candidate_check}}},
                     "deployment": {}}
        with patch.object(transaction, "learn_healthcheck",
                          return_value=(learned, "http://192.0.2.15:9200/", "answered")) as learn, \
                patch.object(transaction, "msg_info"), patch.object(transaction, "msg_ok"), \
                patch.object(transaction, "msg_warn") as warn, patch.object(transaction, "log"):
            result = transaction.operation_healthchecks(120, record, candidate, CONFIG, was_running)
        return result, learn, warn

    def test_a_recreation_learns_on_the_old_container_and_keeps_the_candidate_port(self):
        learned = dict(OPENCLOUD, scheme="http")
        (probed, runtime), learn, _ = self.operation(dict(OPENCLOUD), dict(OPENCLOUD, port=9300),
                                                     learned=learned)
        self.assertEqual(learn.call_args.args[1], OPENCLOUD)
        self.assertEqual(probed, learned)
        self.assertEqual(runtime, dict(OPENCLOUD, port=9300))

    def test_a_stopped_container_gets_the_running_check(self):
        (probed, runtime), learn, warn = self.operation(dict(OPENCLOUD), dict(OPENCLOUD), was_running=False)
        learn.assert_not_called()
        # The recovery checks the restored installation the same way.
        self.assertEqual(probed, transaction.RUNNING_CHECK)
        self.assertEqual(runtime, transaction.RUNNING_CHECK)
        self.assertIn("stopped", warn.call_args.args[0])

    def test_home_assistant_keeps_its_own_check(self):
        record = {"template": {"proxmox": {"installer_profile": {"haos_healthcheck": {"timeout_seconds": 900}}}}}
        with patch.object(transaction, "learn_healthcheck") as learn, patch.object(transaction, "msg_warn"):
            probed, runtime = transaction.operation_healthchecks(
                120, record, dict(copy.deepcopy(record), deployment={}), CONFIG, False)
        learn.assert_not_called()
        self.assertEqual((probed, runtime), (transaction.RUNNING_CHECK, {"type": "haos", "timeout_seconds": 900}))


class PortVariable(unittest.TestCase):
    TEMPLATE = {"id": "image-seerr",
                "container_contract": {"environment": [{"name": "TZ", "example": "Etc/UTC"},
                                                       {"name": "PORT", "example": "5055"}]},
                "first_run": {"endpoints": [{"scheme": "http", "port": 5055, "path": "/"}]},
                "proxmox": {"installer_profile": {"startup_healthcheck": {
                    "scheme": "http", "port": 5055, "path": "/api/v1/settings/public", "timeout_seconds": 360,
                    "request_timeout_seconds": 5, "verify_tls": False, "stability_seconds": 0}}}}

    def test_an_explicit_check_follows_the_port_variable(self):
        check = transaction.effective_healthcheck(self.TEMPLATE, {"PORT": "5056"})
        self.assertEqual((check["port"], check["path"]), (5056, "/api/v1/settings/public"))
        self.assertEqual(transaction.effective_healthcheck(self.TEMPLATE, {"PORT": "5055"})["port"], 5055)
        self.assertEqual(transaction.effective_healthcheck(self.TEMPLATE)["port"], 5055)

    def test_a_port_turned_off_only_needs_the_container_running(self):
        self.assertEqual(transaction.effective_healthcheck(self.TEMPLATE, {"PORT": "0"}), transaction.RUNNING_CHECK)

    def test_only_variables_named_after_a_port(self):
        for name in ("PORT", "WEBUI_PORT", "HTTP_PORT_1", "NETRONOME__PORT", "webUIPort", "httpPort"):
            with self.subTest(name=name):
                self.assertTrue(transaction.is_port_variable(name))
        for name in ("SUPPORT_EMAIL", "REPORT_INTERVAL", "EXPORT_DIR", "TRANSPORT", "Support", "PORTAINER_URL"):
            with self.subTest(name=name):
                self.assertFalse(transaction.is_port_variable(name))
        template = copy.deepcopy(self.TEMPLATE)
        template["container_contract"]["environment"] = [{"name": "REPORT_INTERVAL", "example": "5055"}]
        self.assertEqual(transaction.effective_healthcheck(template, {"REPORT_INTERVAL": "60"})["port"], 5055)

    def test_values_that_are_not_a_port_are_ignored(self):
        for value in ("abc", "70000", "", "-1"):
            with self.subTest(value=value):
                self.assertEqual(transaction.effective_healthcheck(self.TEMPLATE, {"PORT": value})["port"], 5055)

    def test_a_variable_whose_example_is_another_port_is_ignored(self):
        template = copy.deepcopy(self.TEMPLATE)
        template["container_contract"]["environment"].append({"name": "TORRENTING_PORT", "example": "6881"})
        self.assertEqual(transaction.effective_healthcheck(template, {"TORRENTING_PORT": "6882"})["port"], 5055)

    def test_a_derived_check_follows_it_too(self):
        template = copy.deepcopy(self.TEMPLATE)
        del template["proxmox"]["installer_profile"]["startup_healthcheck"]
        template["container_contract"]["environment"] = [{"name": "WEBUI_PORT", "example": "8080"}]
        template["first_run"]["endpoints"] = [{"scheme": "http", "port": 8080, "path": "/",
                                               "source": "compose-first-tcp-port-fallback"}]
        check = transaction.effective_healthcheck(template, {"WEBUI_PORT": "8090"})
        self.assertEqual((check["port"], check["accept_non_http"]), (8090, True))

    def test_adguard_sync_keeps_its_own_variable(self):
        template = {"id": "linuxserver-adguardhome-sync",
                    "first_run": {"endpoints": [{"scheme": "http", "port": 8080, "path": "/"}]},
                    "proxmox": {"installer_profile": {}}}
        self.assertEqual(transaction.effective_healthcheck(template, {"API_PORT": "9090"})["port"], 9090)
        self.assertEqual(transaction.effective_healthcheck(template, {"API_PORT": "0"})["type"], "running")


class DerivedCheck(unittest.TestCase):
    TEMPLATE = {"id": "linuxserver-adguardhome-sync",
                "first_run": {"endpoints": [{"scheme": "http", "port": 8080, "path": "/"}]},
                "proxmox": {"installer_profile": {}}}

    def contract(self, template, environment):
        return {"template": copy.deepcopy(template),
                "deployment": {"environment": [{"name": k, "value": v} for k, v in environment.items()]}}

    def test_a_derived_check_is_saved_marked_and_derived_again(self):
        saved = transaction.with_default_healthcheck(self.contract(self.TEMPLATE, {"API_PORT": "0"}))["template"]
        stored = saved["proxmox"]["installer_profile"]["startup_healthcheck"]
        self.assertEqual((stored["type"], stored["derived"]), ("running", True))
        # The port comes back on, and the next operation checks it there.
        self.assertEqual(transaction.effective_healthcheck(saved, {"API_PORT": "9090"})["port"], 9090)
        again = transaction.with_default_healthcheck(self.contract(saved, {"API_PORT": "9090"}))["template"]
        self.assertEqual(again["proxmox"]["installer_profile"]["startup_healthcheck"]["port"], 9090)

    def test_records_saved_before_the_mark_are_recognised(self):
        for stored, environment, port in (
                ({"scheme": "http", "port": 8080, "path": "/", "timeout_seconds": 300,
                  "request_timeout_seconds": 10, "stability_seconds": 4, "verify_tls": False,
                  "accept_any_status": True}, {"API_PORT": "9090"}, 9090),
                ({"scheme": "http", "port": 9090, "path": "/", "timeout_seconds": 300,
                  "request_timeout_seconds": 10, "stability_seconds": 4, "verify_tls": False,
                  "accept_any_status": True}, {}, 8080),
                (dict(transaction.RUNNING_CHECK), {"API_PORT": "9091"}, 9091)):
            with self.subTest(stored=stored):
                template = copy.deepcopy(self.TEMPLATE)
                template["proxmox"]["installer_profile"]["startup_healthcheck"] = stored
                self.assertTrue(transaction.is_derived_healthcheck(template, stored))
                self.assertEqual(transaction.effective_healthcheck(template, environment)["port"], port)

    def test_the_recipe_check_is_never_taken_for_a_derived_one(self):
        selkies = {"first_run": {"endpoints": [{"scheme": "https", "port": 8080, "path": "/"}]},
                   "proxmox": {"installer_profile": {"startup_healthcheck": {
                       "type": "http", "scheme": "https", "port": 8080, "path": "/", "timeout_seconds": 300,
                       "request_timeout_seconds": 10, "stability_seconds": 4, "verify_tls": False,
                       "accept_any_status": True, "required": True, "source": "upstream-documentation"}}}}
        check = selkies["proxmox"]["installer_profile"]["startup_healthcheck"]
        self.assertFalse(transaction.is_derived_healthcheck(selkies, check))
        contract = transaction.with_default_healthcheck({"template": copy.deepcopy(selkies), "deployment": {}})
        self.assertEqual(contract["template"], selkies)
        moved_elsewhere = dict(transaction.derived_healthcheck(selkies), port=8443)
        self.assertFalse(transaction.is_derived_healthcheck(selkies, moved_elsewhere))

    def test_a_running_recipe_with_a_web_address_stays_explicit(self):
        template = {"id": "image-other", "first_run": {"endpoints": [{"scheme": "http", "port": 80, "path": "/"}]},
                    "proxmox": {"installer_profile": {"startup_healthcheck": dict(transaction.RUNNING_CHECK)}}}
        self.assertFalse(transaction.is_derived_healthcheck(
            template, template["proxmox"]["installer_profile"]["startup_healthcheck"]))
        self.assertEqual(transaction.effective_healthcheck(template)["type"], "running")


class Address(unittest.TestCase):
    def address(self, config, interfaces=b"", pid=b"4321\n", ips=b""):
        def run(*args):
            if args[:2] == ("pct", "config"):
                return config
            if args[0] == "lxc-attach":
                return interfaces
            if args[0] == "lxc-info":
                return pid if "-pH" in args else ips
            raise AssertionError(args)
        with patch.object(transaction, "run", side_effect=run):
            return transaction.probe_address(120, transaction.parse_config(config))

    def test_an_untagged_interface_is_asked_from_inside_the_container(self):
        curl, ip = self.address(b"net0: name=eth0,bridge=vmbr0,ip=dhcp\n",
                                b"2: eth0 inet 192.0.2.30/24 scope global eth0\n")
        self.assertEqual((curl, ip), (["nsenter", "--net=/proc/4321/ns/net", "curl"], "192.0.2.30"))

    def test_the_loopback_of_the_container_without_an_address(self):
        curl, ip = self.address(b"net0: name=eth0,bridge=vmbr0,ip=manual\n")
        self.assertEqual((curl[0], ip), ("nsenter", "127.0.0.1"))
        # Without its namespace there is nothing to ask.
        self.assertEqual(self.address(b"net0: name=eth0,bridge=vmbr0,ip=manual\n", pid=b""), (["curl"], None))

    def test_a_monitor_of_the_host_answers_on_the_host(self):
        self.assertEqual(self.address(b"lxc.net.0.type: none\n"), (["curl"], "127.0.0.1"))

    def test_the_recovery_check_runs_inside_the_container_network(self):
        check = dict(OPENCLOUD, scheme="http", timeout_seconds=6, stability_seconds=0)

        def run(*args):
            if args[:2] == ("pct", "status"):
                return b"status: running\n"
            if args[:2] == ("pct", "config"):
                return b"net0: name=eth0,bridge=vmbr0,ip=dhcp\n"
            if args[0] == "lxc-attach":
                return b"2: eth0 inet 192.0.2.30/24 scope global eth0\n"
            if args[0] == "lxc-info":
                return b"4321\n"
            raise AssertionError(args)
        with patch.object(transaction, "run", side_effect=run), \
                patch.object(transaction, "probe_http", return_value=(b"", 0)) as probe, \
                patch.object(transaction, "log"):
            # The template's own https check is not used: the given one is.
            url = transaction.healthcheck(120, {"proxmox": {"installer_profile": {
                "startup_healthcheck": dict(OPENCLOUD)}}}, check=check)
        self.assertEqual(url, "http://192.0.2.30:9200/")
        self.assertEqual(probe.call_args.args[0][:3], ["nsenter", "--net=/proc/4321/ns/net", "curl"])

    def test_the_installer_curl_enters_the_container_network_without_a_tag(self):
        source = (ROOT / "remote/oci_ui.sh").read_text()
        start = source.index("oci_curl() {")
        function = source[start:source.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            function = function.replace("/etc/pve/lxc/", f"{folder}/")
            for name, body in (("lxc-info", 'printf "%s\\n" "$PID"'), ("nsenter", 'echo "nsenter $1"'),
                               ("curl", 'echo curl')):
                tool = folder / name
                tool.write_text(f"#!/bin/sh\n{body}\n")
                tool.chmod(0o755)
            (folder / "120.conf").write_text("arch: amd64\nnet0: name=eth0,bridge=vmbr0,ip=dhcp\n")
            (folder / "121.conf").write_text("arch: amd64\nlxc.net.0.type: none\n")
            env = {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"}

            def call(vmid, pid):
                return subprocess.run(["bash", "-c", f"{function}\noci_curl {vmid} -fsS http://x/"],
                                      env=dict(env, PID=pid), capture_output=True, text=True).stdout.strip()
            self.assertEqual(call(120, "4321"), "nsenter --net=/proc/4321/ns/net")
            self.assertEqual(call(120, ""), "curl")
            self.assertEqual(call(121, "4321"), "curl")


if __name__ == "__main__":
    unittest.main()
