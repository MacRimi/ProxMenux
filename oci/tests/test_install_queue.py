"""Plan before installing and recheck each recipe immediately before writing."""
from pathlib import Path
import os
import socket
import sys
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "remote")]

import oci_catalog_installed as inventory
import oci_instances
from proxmenux_oci import cli, install_queue as queue
from proxmenux_oci.catalog import Catalog
from proxmenux_oci.installer import InstallError


class InstallQueueTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog(ROOT, catalog_dir=ROOT / 'catalog')
        self.ui = Mock()
        self.ui.review.return_value = True
        self.events = []
        self.inventory = self.replace(inventory, 'installation_inventory', return_value=(set(), set()))
        self.replace(inventory, 'installing', side_effect=lambda key: nullcontext())
        self.replace(oci_instances, 'cluster_vmids', return_value=set())
        self.replace(oci_instances, 'next_free', return_value=101)
        self.replace(oci_instances, 'held_vmids', return_value={102})
        self.replace(oci_instances, 'guest_exists', return_value=False)
        self.replace(queue, 'checked_vmid', side_effect=lambda value: value)
        self.replace(cli, '_host_architecture', return_value='amd64')
        self.summary = cli._deployment_summary_text
        self.replace(cli, '_deployment_summary_text', return_value="summary")
        self.executor = cli._execute_template
        self.install = self.replace(cli, '_execute_template', side_effect=self.execute)
        self.replace(cli, '_prepare_template', side_effect=lambda ui, t, mode: (t, self.plan(t)))
        self.replace(queue, 'build_deployment', side_effect=lambda t, ui, mode, queue_resources: dict(self.plan(t), resources=queue_resources))

    def replace(self, module, name, **kwargs):
        replacement = patch.object(module, name, **kwargs)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def plan(self, template):
        self.events.append(('plan', template['id']))
        return {"vmid": None, "security": {"unprivileged": True, "relaxation_acknowledged": False}}

    def execute(self, ui, template, plan, slug, batch):
        self.assertTrue(batch)
        self.events.append(('run', template['id'], plan['vmid']))
        return {'vmid': plan['vmid']}

    def test_prompt_checkpoints_cover_only_custom_apps_and_final_confirmation(self):
        for batch, expected in (("unattended:it-tools,custom:cyberchef", b"WDWDBSBS"),
                                ("unattended:it-tools", b"WDBS")):
            with self.subTest(batch=batch):
                monitor, worker = socket.socketpair()
                env = {"PROXMENUX_QUEUE_FD": str(worker.detach()), "PROXMENUX_QUEUE_PROMPTS": "1"}
                with monitor, worker, patch.dict(os.environ, env):
                    monitor.settimeout(2)
                    monitor.sendall(b"Y" * len(batch.split(",")))
                    cli._deployment_summary_text.return_value = "private answer"
                    self.assertEqual(queue.run(self.catalog, self.ui, batch), 0)
                    with monitor.makefile("rb") as reader:
                        self.assertEqual(reader.read(), expected)

    def test_leaving_a_prompt_never_requests_an_install(self):
        for cancel, expected in (("escape", b"W"), ("error", b"W"), ("review", b"WDW")):
            with self.subTest(cancel=cancel):
                monitor, worker = socket.socketpair()
                env = {"PROXMENUX_QUEUE_FD": str(worker.detach()), "PROXMENUX_QUEUE_PROMPTS": "1"}
                with monitor, worker, patch.dict(os.environ, env):
                    monitor.settimeout(2)
                    self.ui.review.return_value = False
                    if cancel != "review":
                        cli._prepare_template.side_effect = [None if cancel == "escape" else InstallError("private")]
                    else:
                        cli._prepare_template.side_effect = lambda ui, t, mode: (t, self.plan(t))
                    with self.assertRaises(InstallError if cancel == "error" else queue.UserCancelled):
                        queue.run(self.catalog, self.ui, "custom:it-tools")
                    with monitor.makefile("rb") as reader:
                        self.assertEqual(reader.read(), expected)
        self.install.assert_not_called()

    def test_monitor_checkpoint_stops_before_next_app_without_approval(self):
        for response, outcome, expected in ((b"YN", True, b"BSB"), (b"Y", False, b"BF"),
                                            (b"Y", queue.UserCancelled(), b"BC")):
            with self.subTest(expected=expected):
                monitor, worker = socket.socketpair()
                with monitor, worker, patch.dict(os.environ, {"PROXMENUX_QUEUE_FD": str(worker.detach())}):
                    monitor.settimeout(2)
                    monitor.sendall(response)
                    self.install.reset_mock()
                    self.install.side_effect = [outcome]
                    if outcome is False:
                        self.assertEqual(queue.run(self.catalog, self.ui, "custom:cyberchef,custom:it-tools"), 1)
                    else:
                        with self.assertRaises(queue.UserCancelled):
                            queue.run(self.catalog, self.ui, "custom:cyberchef,custom:it-tools")
                    self.install.assert_called_once()
                    with monitor.makefile("rb") as reader:
                        self.assertEqual(reader.read(), expected)

    def test_changed_queue_stops_before_the_next_install(self):
        monitor, worker = socket.socketpair()
        with monitor, worker, patch.dict(os.environ, {"PROXMENUX_QUEUE_FD": str(worker.detach())}):
            monitor.sendall(b"YR")
            with self.assertRaisesRegex(InstallError, "it-tools"):
                queue.run(self.catalog, self.ui, "custom:cyberchef,custom:it-tools")
            self.install.assert_called_once()

    def test_real_installer_status_is_optional_and_independent_from_readiness(self):
        from proxmenux_oci import installer

        for code, enabled, expected in ((0, True, b"Bf\x00"), (43, True, b"Bf+"),
                                        (-15, True, b"BF"), (0, False, b"BF")):
            def execute(*args, **kwargs):
                try:
                    # No completion record, even on a clean exit.
                    cmd = f"raise SystemExit({code})" if code >= 0 else "import os; os.kill(os.getpid(), 15)"
                    return installer._stream_process([sys.executable, "-c", cmd])
                except InstallError:
                    return {}

            with self.subTest(code=code, enabled=enabled):
                monitor, worker = socket.socketpair()
                env = {"PROXMENUX_QUEUE_FD": str(worker.detach())}
                if enabled:
                    env["PROXMENUX_QUEUE_EXIT_CODES"] = "1"
                self.install.side_effect = execute
                with monitor, worker, patch.dict(os.environ, env):
                    monitor.settimeout(2)
                    monitor.sendall(b"Y")
                    self.assertEqual(queue.run(self.catalog, self.ui, "custom:it-tools"), 1)
                    with monitor.makefile("rb") as reader:
                        self.assertEqual(reader.read(), expected)

    def test_ctrl_c_while_an_installation_finishes_keeps_it_and_stops_the_queue(self):
        from proxmenux_oci import installer
        # The installer saves its records in spite of the signal and ends well.
        finishing = ("import os, signal; signal.signal(signal.SIGINT, signal.SIG_IGN);"
                     "os.kill(os.getppid(), signal.SIGINT); print('PROXMENUX_RESULT=e30=')")

        def execute(ui, template, plan, slug, batch):
            self.execute(ui, template, plan, slug, batch)
            installer._stream_process([sys.executable, "-c", finishing])
            return {"vmid": plan["vmid"]}

        self.install.side_effect = execute
        monitor, worker = socket.socketpair()
        with monitor, worker, patch.dict(os.environ, {"PROXMENUX_QUEUE_FD": str(worker.detach())}):
            monitor.settimeout(2)
            monitor.sendall(b"Y")
            with self.assertRaises(KeyboardInterrupt):
                queue.run(self.catalog, self.ui, "custom:cyberchef,custom:it-tools")
            with monitor.makefile("rb") as reader:
                self.assertEqual(reader.read(), b"BS")
        self.install.assert_called_once()
        # Nothing is left to stop after the last one.
        self.assertEqual(queue.run(self.catalog, self.ui, "custom:it-tools"), 0)

    def test_error_before_installer_has_no_exit_code(self):
        monitor, worker = socket.socketpair()
        env = {"PROXMENUX_QUEUE_FD": str(worker.detach()), "PROXMENUX_QUEUE_EXIT_CODES": "1"}
        with monitor, worker, patch.dict(os.environ, env):
            monitor.sendall(b"Y")
            self.install.side_effect = InstallError("private")
            with self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, "custom:it-tools")
            with monitor.makefile("rb") as reader:
                self.assertEqual(reader.read(), b"BF")

    def test_lost_monitor_does_not_launch_next_app(self):
        monitor, worker = socket.socketpair()
        with monitor, worker, patch.dict(os.environ, {"PROXMENUX_QUEUE_FD": str(worker.detach())}):
            monitor.sendall(b"Y")
            monitor.shutdown(socket.SHUT_WR)
            with self.assertRaises(queue.UserCancelled):
                queue.run(self.catalog, self.ui, "custom:cyberchef,custom:it-tools")
            self.install.assert_called_once()

    def test_saved_startup_is_reviewed_and_only_overrides_unattended(self):
        def summary(template, plan):
            return f"{plan.get('onboot')}/{plan.get('watchdog')}"

        cli._deployment_summary_text.side_effect = summary
        self.ui.review.return_value = False
        with self.assertRaises(queue.UserCancelled):
            queue.run(self.catalog, self.ui, "startup:01,unattended:it-tools,custom:cyberchef")
        self.install.assert_not_called()
        review = self.ui.review.call_args.args[0]
        self.assertIn("it-tools\nFalse/True", review)
        self.assertIn("cyberchef\nNone/None", review)
        self.ui.review.return_value = True
        with patch.object(cli, "watchdog_default", return_value=True):
            for flags, boot, watchdog in (("1-", True, True), ("-0", None, False), ("00", False, False)):
                self.assertEqual(queue.run(self.catalog, self.ui, "startup:" + flags + ",unattended:it-tools"), 0)
                plan = self.install.call_args.args[2]
                self.assertIs(plan.get("onboot"), boot)
                self.assertIs(plan["watchdog"], watchdog)

    def test_preferences_do_not_enable_other_answers_or_unsupported_apps(self):
        for batch in ("startup:1,unattended:it-tools", "startup:xx,unattended:it-tools",
                      "startup:11,custom:it-tools", "startup:11,unattended:oscam",
                      "startup:11,unattended:immich", "startup:11,unattended:tailscale-gateway",
                      "startup:11,startup:00,unattended:it-tools", "startup:11,password:secret"):
            with self.subTest(batch=batch), self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, batch)
        with patch.object(queue, "build_deployment", return_value={"execution_mode": "one-shot"}):
            with self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, "startup:11,unattended:it-tools")
        self.install.assert_not_called()
        self.ui.review.assert_not_called()

    def test_profile_only_follows_its_app_when_plans_are_reordered(self):
        def summary(template, plan):
            return str([plan.get(key) for key in ("onboot", "watchdog")] +
                       [plan.get("resources", {}).get(key) for key in ("cores", "memory_mb")])

        cli._deployment_summary_text.side_effect = summary
        self.ui.review.return_value = False
        with patch.object(queue.host, "cpu_count", return_value=8), \
                patch.object(queue.host, "memory_total_mb", return_value=8192), \
                self.assertRaises(queue.UserCancelled):
            queue.run(self.catalog, self.ui, "startup:01,unattended:it-tools:1:-:2:768,custom:cyberchef,"
                      "unattended:homepage")
        review = self.ui.review.call_args.args[0]
        self.assertIn("it-tools\n[True, True, 2, 768]", review)
        self.assertIn("homepage\n[False, True,", review)
        self.assertTrue(review.startswith("cyberchef"))
        self.install.assert_not_called()

    def test_invalid_or_unavailable_resources_reject_the_whole_batch(self):
        with patch.object(queue.host, "cpu_count", return_value=2), \
                patch.object(queue.host, "memory_total_mb", return_value=4096):
            for entry in ("custom:it-tools:1:0:1:768", "unattended:it-tools:a:1:1:512",
                          "unattended:it-tools:1:0:3:512", "unattended:it-tools:-:-:-:4097",
                          "unattended:it-tools:1:1:0:256", "unattended:it-tools:-:-:1:255",
                          "unattended:it-tools:-:-:-:512:extra", "unattended:it-tools:"):
                with self.subTest(entry=entry), self.assertRaises(InstallError):
                    queue.run(self.catalog, self.ui, "custom:cyberchef," + entry)
            for values, limit in (("3:512", "CPU cores: 1-2"), ("-:4097", "Memory in MB: 256-4096")):
                with self.subTest(limit=limit), self.assertRaises(InstallError) as rejected:
                    queue.run(self.catalog, self.ui, "unattended:it-tools:-:-:" + values)
                self.assertEqual(str(rejected.exception), "it-tools: " + limit)
        self.install.assert_not_called()
        self.ui.review.assert_not_called()

    def test_do_not_silently_drop_resource_answers(self):
        for plan in ({"resources": {"memory_mb": 512}},
                     {"execution_mode": "one-shot", "resources": {"memory_mb": 768}}):
            with patch.object(queue.host, "memory_total_mb", return_value=4096), \
                    patch.object(queue, "build_deployment", return_value=plan), \
                    self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, "unattended:it-tools:-:-:-:768")
        self.ui.review.assert_not_called()
        self.install.assert_not_called()

    def test_prepare_all_then_run_in_section_order(self):
        value = 'unattended:cyberchef,custom:it-tools,unattended:homepage,custom:stirling-pdf'
        self.assertEqual(queue.run(self.catalog, self.ui, value), 0)
        names = ['image-it-tools', 'image-stirling-pdf', 'image-cyberchef', 'image-homepage']
        self.assertEqual(self.events, [('plan', n) for n in names] +
                         [('run', n, v) for n, v in zip(names, [101, 103, 104, 105])])

    def test_stack_modes_require_review_for_dedicated_installers(self):
        for slug in ("immich", "nextcloud-stack", "paperless-ngx", "tandoor", "romm"):
            with self.subTest(slug=slug):
                template = self.catalog.compose(slug)
                self.assertEqual(queue.modes(template), ["custom"])
                template["proxmox"]["defaults"]["unprivileged"] = False
                self.assertEqual(queue.modes(template), [])
        self.assertEqual(queue.modes(self.catalog.compose("suite-arr")), [])
        for key in ("custom_compose_stack", "custom_definition"):
            template = self.catalog.compose("umami")
            template["proxmox"][key] = True
            self.assertEqual(queue.modes(template), [])

    def test_only_self_contained_catalog_stacks_offer_unattended(self):
        for slug in ("umami", "blinko", "linkwarden"):
            self.assertEqual(queue.modes(self.catalog.compose(slug)), ["custom", "unattended"])
        for key in ("security", "device_requests", "shared_directories", "external_services"):
            template = self.catalog.compose("umami")
            template["proxmox"]["installer_profile"][key] = True
            self.assertEqual(queue.modes(template), ["custom"])
        for slug in ("immich", "romm", "suite-arr"):
            with self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, "unattended:" + slug)
        self.install.assert_not_called()

    def test_real_default_stack_shares_a_queue_with_other_installations(self):
        self.replace(queue.host, "storages", side_effect=lambda content: [
            {"storage": "cache" if content == "vztmpl" else "data"}])
        self.replace(queue.host, "bridges", return_value=[{"iface": "vmbr2"}])
        self.replace(queue.host, "memory_total_mb", return_value=8192)
        self.replace(queue.host, "cpu_count", return_value=4)
        self.replace(queue.host, "timezone", return_value="UTC")
        self.install.side_effect = None
        self.install.return_value = {"vmid": 103}
        cli._deployment_summary_text.side_effect = self.summary
        self.ui.review.return_value = False
        raw = "startup:01,unattended:umami:1:0:3:1536"
        with self.assertRaises(queue.UserCancelled):
            queue.run(self.catalog, self.ui, raw)
        self.install.assert_not_called()
        summary = self.ui.review.call_args.args[0]
        self.assertIn("umami: CT 103", summary)
        self.assertIn("db: CT 104", summary)
        self.assertIn("umami: 3 CPU, 1536 MB RAM", summary)
        cli._deployment_summary_text.side_effect = lambda t, plan: self.summary(t, plan) if "services" in plan else "summary"
        self.ui.review.return_value = True
        self.assertEqual(queue.run(self.catalog, self.ui, raw + ",unattended:it-tools"), 0)
        summary = self.ui.review.call_args.args[0]
        self.assertEqual(self.install.call_count, 2)
        plan = self.install.call_args_list[0].args[2]
        self.assertEqual(plan["service_vmids"], {"umami": 103, "db": 104})
        self.assertEqual(self.install.call_args.args[2]["vmid"], 101)
        self.assertFalse(plan["watchdog"])
        self.assertTrue(plan["onboot"])
        self.assertEqual(plan["network"]["frontend_bridge"], "vmbr2")
        services = {s["name"]: s for s in plan["services"]}
        self.assertEqual(services["umami"]["frontend_ipv4"], "dhcp")
        for service in services.values():
            child = service["deployment"]
            self.assertTrue(child["onboot"])
            self.assertTrue(child["security"]["unprivileged"])
            self.assertTrue(all(m["type"] == "managed-volume" for m in child["mounts"]))
        self.assertNotEqual(services["db"]["deployment"]["resources"]["memory_mb"], 1536)
        env = {e["name"]: e["value"] for e in services["umami"]["deployment"]["environment"]}
        self.assertTrue(env["APP_SECRET"])
        self.assertNotIn(env["APP_SECRET"], summary)
        cli._prepare_template.assert_not_called()

    def test_unattended_rechecks_each_child_before_review(self):
        for change, selection in (({"mounts": [{"type": "host-bind"}]}, {}),
                                  ({"security": {"unprivileged": False}}, {}),
                                  ({"execution_mode": "one-shot"}, {}),
                                  ({}, {"vmid": 210}),
                                  ({}, {"base_vmid": 210}),
                                  ({}, {"service_vmids": {"umami": 210, "db": 211}})):
            plan = self.stack()
            plan.update(selection)
            for service in plan["services"]:
                service["deployment"]["mounts"] = []
            plan["services"][-1]["deployment"].update(change)
            plan["services"][0].update(main=True)
            plan["services"][0]["deployment"]["resources"] = {}
            with self.subTest(change=change, selection=selection), patch.object(queue, "build_stack", return_value=plan):
                with self.assertRaises(InstallError):
                    queue.run(self.catalog, self.ui, "unattended:umami")
                self.ui.review.assert_not_called()
                self.install.assert_not_called()

    def stack(self, base=None):
        return {"deployment_kind": "generic-multi-lxc-stack", "base_vmid": base,
                "services": [{"name": name, "offset": i, "deployment": self.plan({"id": name})}
                             for i, name in enumerate(("db", "umami"))]}

    def test_auto_stack_skips_held_cluster_and_later_explicit_ids(self):
        oci_instances.cluster_vmids.return_value = {104}
        single = dict(self.plan({"id": "single"}), vmid=105)
        stack = self.stack()
        dedicated = {"deployment_kind": "tandoor-two-lxc-stack", "base_vmid": None}
        cli._prepare_template.side_effect = [(self.catalog.compose(key), plan) for key, plan in
                                             (("umami", stack), ("it-tools", single), ("tandoor", dedicated))]
        self.install.side_effect = lambda *a, **k: {"vmid": 101}
        self.assertEqual(queue.run(self.catalog, self.ui,
                                   "custom:umami,custom:it-tools,custom:tandoor,unattended:homepage"), 0)
        self.assertEqual(stack["service_vmids"], {"db": 106, "umami": 107})
        self.assertEqual(dedicated["service_vmids"], {"web_recipes": 108, "db_recipes": 109})
        self.assertEqual(self.install.call_args.args[2]["vmid"], 101)
        self.assertEqual([c.args[3] for c in self.install.call_args_list],
                         ["umami", "it-tools", "tandoor", "homepage"])

    def test_stack_collision_reprompts_only_conflicting_item(self):
        first = self.catalog.compose("umami")
        second = self.catalog.compose("tandoor")
        answers = [(first, self.stack(200)),
                   (second, {"deployment_kind": "tandoor-two-lxc-stack", "base_vmid": 201}),
                   (second, {"deployment_kind": "tandoor-two-lxc-stack",
                             "service_vmids": {"web_recipes": 310, "db_recipes": 202}})]
        cli._prepare_template.side_effect = answers
        self.ui.review.return_value = False
        with self.assertRaises(queue.UserCancelled):
            queue.run(self.catalog, self.ui, "custom:umami,custom:tandoor")
        self.ui.message.assert_called_once()
        self.assertEqual(answers[0][1]["service_vmids"], {"db": 200, "umami": 201})
        summary = self.summary(second, answers[2][1])
        self.assertIn("web_recipes: CT 310", summary)
        self.assertIn("db_recipes: CT 202", summary)
        self.assertNotIn("base+", summary)
        self.install.assert_not_called()

    def test_late_claim_of_one_member_stops_the_stack_and_following_items(self):
        cli._prepare_template.side_effect = [(self.catalog.compose("umami"), self.stack(200))]
        def claimed(value):
            if value == 201:
                raise InstallError("claimed")
            return value
        queue.checked_vmid.side_effect = claimed
        with self.assertRaisesRegex(InstallError, "claimed"):
            queue.run(self.catalog, self.ui, "custom:umami,unattended:it-tools")
        self.ui.review.assert_called_once()
        self.install.assert_not_called()

    def test_unsafe_stack_member_aborts_before_any_write(self):
        for key, value in (("unprivileged", False), ("relaxation_acknowledged", True)):
            stack = self.stack()
            stack["services"][1]["deployment"]["security"][key] = value
            cli._prepare_template.side_effect = [(self.catalog.compose("umami"), stack)]
            with self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, "custom:umami")
        self.ui.review.assert_not_called()
        self.install.assert_not_called()

    def test_invalid_stacks_privileged_duplicates_and_gateway(self):
        for value in ('custom:it-tools,unattended:it-tools', 'unattended:immich', 'custom:tailscale-gateway',
                      'custom:netdata', 'custom:../etc', 'unattended:it-tools,', 'default:it-tools',
                      ','.join(['custom:it-tools']*51)):
            with self.subTest(value=value), self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, value)
        self.assertFalse(self.events)

    def test_cancel_end_or_during_wizard(self):
        self.ui.review.return_value = False
        with self.assertRaises(queue.UserCancelled):
            queue.run(self.catalog, self.ui, 'custom:cyberchef,unattended:it-tools')
        with patch.object(cli, '_prepare_template', return_value=None), self.assertRaises(queue.UserCancelled):
            queue.run(self.catalog, self.ui, 'custom:cyberchef')
        self.install.assert_not_called()

    def test_recheck_prevents_install_after_race(self):
        for after in [({'image-it-tools'}, set()), (set(), {'image-it-tools'})]:
            self.inventory.side_effect = [(set(), set()), after]
            with self.assertRaises(InstallError):
                queue.run(self.catalog, self.ui, 'custom:it-tools')
        self.install.assert_not_called()

    def test_no_second_attempt_after_failure(self):
        self.install.side_effect = None
        self.install.return_value = {}
        self.assertEqual(queue.run(self.catalog, self.ui, 'custom:cyberchef,custom:it-tools'), 1)
        self.assertEqual(self.install.call_count, 1)

    def test_missing_answer_blocks_unattended(self):
        ui = queue._Defaults()
        for call in (ui.confirm, ui.ask, ui.password, ui.checklist):
            with self.assertRaises(InstallError):
                call('question')

    def test_second_failure_preserves_completed_install_and_skips_third(self):
        self.install.side_effect = [{"vmid": 101}, {}]
        self.assertEqual(queue.run(self.catalog, self.ui,
                                   'custom:it-tools,custom:cyberchef,custom:homepage'), 1)
        self.assertEqual([call.args[3] for call in self.install.call_args_list], ["it-tools", "cyberchef"])

    def test_explicit_vmid_wins_even_when_earlier_item_used_next_free(self):
        def prepare(ui, template, mode):
            plan = self.plan(template)
            if template['id'] == 'image-it-tools':
                plan['vmid'] = 101
            return template, plan
        with patch.object(cli, '_prepare_template', side_effect=prepare):
            self.assertEqual(queue.run(self.catalog, self.ui, 'custom:cyberchef,custom:it-tools'), 0)
        self.assertEqual(self.events[-2:], [('run', 'image-cyberchef', 103), ('run', 'image-it-tools', 101)])

    def test_an_answer_the_queue_cannot_take_is_asked_again(self):
        def answer(vmid, unprivileged=True):
            return {"vmid": vmid, "security": {"unprivileged": unprivileged, "relaxation_acknowledged": False}}
        answers = iter([answer(150), answer(150), answer(151, unprivileged=False), answer(152)])
        with patch.object(cli, '_prepare_template', side_effect=lambda ui, t, mode: (t, next(answers))):
            self.assertEqual(queue.run(self.catalog, self.ui, 'custom:cyberchef,custom:it-tools'), 0)
        self.assertEqual(self.events, [('run', 'image-cyberchef', 150), ('run', 'image-it-tools', 152)])
        self.assertEqual(self.ui.message.call_count, 2)

    def test_example_does_not_authorize_unattended(self):
        template = self.catalog.compose('it-tools')
        template['container_contract']['environment'] = [
            {'name': 'CONTACT', 'required': True, 'example': 'user@example.invalid', 'sensitive': False}]
        self.assertEqual(queue.modes(template), ['custom'])

    def test_device_requests_are_not_unattended(self):
        template = self.catalog.compose('oscam')
        self.assertNotIn('unattended', queue.modes(template))

    def test_batch_has_no_interactive_steps_after_approval(self):
        from proxmenux_oci import management
        # Exercise the actual executor outside the plan-level mocks.
        template = self.catalog.compose('it-tools')
        with patch.object(cli, "run_remote_install", return_value={"vmid": 101}), \
                patch.object(management, "carry_records") as carry, \
                patch.object(cli.images, "offer_removal") as remove, \
                patch.object(cli.console, "wait_for_enter") as wait, \
                patch.object(cli.console, "show_logo") as logo, \
                patch.object(cli.console, "msg_title"), \
                patch.object(cli, "_print_installation_summary"), \
                patch.dict(cli.os.environ):
            self.assertEqual(self.executor(self.ui, template, {}, 'it-tools', batch=True), {"vmid": 101})
            carry.assert_called_once_with(ROOT, vmids=[101], shown=True)
            remove.assert_not_called()
            wait.assert_not_called()
            logo.assert_not_called()
