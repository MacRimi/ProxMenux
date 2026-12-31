"""Plan one local MenuX batch in memory before running the first installer."""
from __future__ import annotations

import copy
import os
import socket
import re
import sys

from . import cli, host, stack_vmids
from .catalog import is_multi_container
from .i18n import translate
from .installer import ADVANCED_MODE, DEFAULT_MODE, InstallError, build_deployment, checked_vmid, observe_installer_exits
from .stack import DefaultsUI, build_stack
from .ui import UserCancelled


def modes(template):
    """What the Monitor can offer without running any host probes."""
    pve = template["proxmox"]
    profile = pve.get("installer_profile") or {}
    defaults = pve["defaults"]
    if (template["id"] in {"image-rclone", "image-tailscale-gateway", "tailscale-gateway"}
            or not defaults.get("unprivileged", True)
            or profile.get("host_monitor") or profile.get("haos_healthcheck")
            or any(pve.get("security_profile", {}).get(key) for key in
                   ("requires_privileged_lxc", "requires_relaxed_confinement", "requires_host_pid_namespace"))):
        return []
    stack = is_multi_container(template)
    # Independent Arr members do not register as one installed recipe.
    if stack and (profile.get("stack_driver") == "arr-suite" or pve.get("custom_compose_stack")
                  or pve.get("custom_definition")):
        return []
    security = pve.get("security_profile") or {}
    if (any(profile.get(key) for key in ("image_choices", "security", "shared_directories",
                                        "external_services", "device_requests", "object_detector", "hardware_acceleration"))
            or security.get("optional_privileged_lxc") or defaults.get("ipv4") != "dhcp"):
        return ["custom"]
    if stack:
        # Only the generic driver has a uniform default plan for all members.
        if (profile.get("stack_driver") != "generic-multi-lxc-stack" or pve.get("stack_optional_environment")
                or security.get("optional_relaxed_confinement") or security.get("confirmation_required")):
            return ["custom"]
        return ["custom", "unattended"]
    contract = template["container_contract"]
    if (any(v["default"] not in ("managed-volume", "skip") for v in contract["volumes"])
            or any(e.get("sensitive") or e.get("choices") or e.get("enable_prompt")
                   or (e["required"] and not e.get("container_address"))
                   for e in contract["environment"])):
        return ["custom"]
    return ["custom", "unattended"]


class _Defaults(DefaultsUI):
    """Never accept a new confirmation or invent a missing required value."""
    def ask(self, text, default=None, required=True):
        if required and default in ("", None):
            raise InstallError(translate("Use the advanced installation for this application."))
        return super().ask(text, default, required)

    def choose(self, text, options, default=None):
        if default is None or default not in dict(options):
            raise InstallError(translate("Use the advanced installation for this application."))
        return default

    def confirm(self, *args, **kwargs):
        raise InstallError(translate("Use the advanced installation for this application."))

    password = checklist = confirm


def _selection(catalog, raw):
    items = raw.split(",")
    if len(items) > 50:
        raise InstallError(translate("Invalid installation queue"))
    selected = {}
    for pair in items:
        parts = pair.split(":", 2)
        pair = ":".join(parts[:2])
        if not re.fullmatch(r"(custom|unattended):[A-Za-z0-9][A-Za-z0-9._-]{0,127}", pair):
            raise InstallError(translate("Invalid installation queue"))
        mode, slug = pair.split(":")
        entry = catalog.find_item(slug)
        template = catalog.compose(slug)
        ui = template["catalog_ui"]
        key = template["id"]
        if (slug.casefold() == "tailscale-gateway" or key in selected or not cli._installable([entry])
                or ui.get("hidden") or cli._host_architecture() not in ui["architectures"]
                or not template["compatibility"]["automatic_install_candidate"] or mode not in modes(template)):
            raise InstallError(f"{slug}: {translate('Invalid installation queue')}")
        profile = {}
        if len(parts) == 3:
            match = re.fullmatch(r"([01-]):([01-]):(-|[1-9][0-9]{0,3}):(-|[1-9][0-9]{0,6})", parts[2])
            if mode != "unattended" or not match:
                raise InstallError(translate("Invalid installation queue"))
            for name, value in zip(("onboot", "watchdog", "cores", "memory_mb"), match.groups()):
                if value != "-":
                    profile[name] = value == "1" if name in ("onboot", "watchdog") else int(value)
            for name, label, low, high in (
                    ("cores", "CPU cores", 1, min(8192, host.cpu_count() or 0)),
                    ("memory_mb", "Memory in MB", 256, min(1048576, host.memory_total_mb() or 0))):
                if name in profile and not low <= profile[name] <= high:
                    raise InstallError(f"{slug}: {translate(label)}: {low}-{high}")
        selected[key] = (mode, slug, template, profile)
    return sorted(selected.values(), key=lambda row: row[0] != "custom")


def _check(inventory, key):
    installed, pending = inventory.installation_inventory()
    if key in installed:
        raise InstallError(translate("This application is already installed on this node."))
    if key in pending:
        raise InstallError(translate("An OCI application operation is in progress. Wait for it to finish and try again."))


def _startup(raw):
    """Optional account defaults for the unattended section only.

    An older engine rejects the prefix as an invalid mode before planning.
    Keep the original syntax when there are no saved choices.
    """
    if not raw.startswith("startup:"):
        return {}, raw
    prefix, _, batch = raw.partition(",")
    match = re.fullmatch(r"startup:([01-])([01-])", prefix)
    if not match or not any(pair.startswith("unattended:") for pair in batch.split(",")):
        raise InstallError(translate("Invalid installation queue"))
    return {key: flag == "1" for key, flag in zip(("onboot", "watchdog"), match.groups())
            if flag != "-"}, batch


def _prompt(channel, event):
    if channel is not None:
        try:
            channel.sendall(event)
        except OSError:
            raise UserCancelled() from None


def _safe(plan):
    security = plan["security"]
    return security["unprivileged"] and not security["relaxation_acknowledged"]


def _stack_ids(template, plan, taken, next_id):
    services = stack_vmids.stack_services(template, plan)
    if not services or (plan["deployment_kind"] == "generic-multi-lxc-stack"
                        and not all(_safe(service["deployment"]) for service in services)):
        raise InstallError(translate("Use the advanced installation for this application."))
    # Pin the complete mapping. The native installer checks it again under
    # its allocation lock, without substituting a different block.
    plan["service_vmids"] = stack_vmids.backend().resolve(plan, services, taken, next_id)
    taken.update(plan["service_vmids"].values())


def _plans(catalog, ui, raw, inventory, prompts):
    import oci_instances

    startup, raw = _startup(raw)
    plans = []
    used = set()
    cluster_checked = False
    for mode, slug, original, profile in _selection(catalog, raw):
        _check(inventory, original["id"])
        if is_multi_container(original) and not cluster_checked:
            used.update(oci_instances.cluster_vmids() | oci_instances.held_vmids(oci_instances.ROOT))
            cluster_checked = True
        if mode == "custom":
            _prompt(prompts, b"W")
            notice = cli.external_services_notice(original)
            if notice and not ui.confirm(notice + "\n\n" + translate("Continue?"), False):
                raise UserCancelled()
            while True:
                prepared = cli._prepare_template(ui, original, ADVANCED_MODE)
                if not prepared:
                    raise UserCancelled()
                template, plan = prepared
                # Ask this application again and keep the answers of the others.
                if is_multi_container(template):
                    if "service_vmids" in plan or plan.get("base_vmid") is not None:
                        try:
                            _stack_ids(template, plan, used, None)
                        except ValueError as error:
                            ui.message(str(error))
                            continue
                    break
                if not _safe(plan):
                    ui.message(translate("Use the advanced installation for this application."))
                elif plan["vmid"] is not None and plan["vmid"] in used:
                    ui.message(f"{translate('This VMID is already in use in the cluster.')} {plan['vmid']}")
                else:
                    break
            _prompt(prompts, b"D")
        else:
            template = copy.deepcopy(original)
            resources = {k: profile.pop(k) for k in ("cores", "memory_mb") if k in profile}
            if is_multi_container(template):
                onboot = profile.get("onboot", startup.get("onboot", False))
                plan = build_stack(template, _Defaults(), DEFAULT_MODE, queue_onboot=onboot,
                                   queue_resources=resources)
                # Unattended stacks must go through the shared allocation and
                # security checks below, never trust IDs supplied by a recipe.
                if (plan.get("deployment_kind") != "generic-multi-lxc-stack"
                        or plan.get("vmid") is not None or plan.get("base_vmid") is not None
                        or "service_vmids" in plan):
                    raise InstallError(f"{slug}: {translate('Invalid installation queue')}")
                for member in plan["services"]:
                    child = member["deployment"]
                    if (member.get("frontend_ipv4", "dhcp") != "dhcp"
                            or any(m["type"] != "managed-volume" for m in child["mounts"])
                            or child.get("execution_mode") == "one-shot"):
                        raise InstallError(f"{slug}: {translate('Invalid installation queue')}")
                actual = next(s["deployment"]["resources"] for s in plan["services"] if s["main"])
            else:
                plan = build_deployment(template, _Defaults(), DEFAULT_MODE, queue_resources=resources)
                actual = plan.get("resources", {})
            plan["watchdog"] = cli.watchdog_default(template)
            if ((startup or profile or resources) and plan.get("execution_mode") == "one-shot"
                    or any(actual.get(key) != value for key, value in resources.items())):
                raise InstallError(f"{slug}: {translate('Invalid installation queue')}")
            plan.update(startup)
            plan.update(profile)
        plans.append((slug, template, plan))
        if is_multi_container(template):
            continue
        if not _safe(plan):
            raise InstallError(f"{slug}: {translate('Invalid installation queue')}")
        if plan["vmid"] is not None:
            if plan["vmid"] in used:
                raise InstallError(f"{slug}: {translate('Invalid installation queue')} (VMID {plan['vmid']})")
            used.add(plan["vmid"])

    # Allocate after all explicit VMIDs are known. Check again at installation
    # time because another terminal can still consume a free ID during review.
    if any(plan.get("vmid") is None and "service_vmids" not in plan for _, _, plan in plans):
        vmid = oci_instances.next_free(oci_instances.ROOT)
        taken = used | oci_instances.held_vmids(oci_instances.ROOT)
        for _, template, plan in plans:
            if is_multi_container(template):
                if "service_vmids" not in plan:
                    _stack_ids(template, plan, taken, lambda: vmid)
            elif plan["vmid"] is None:
                while vmid in taken or oci_instances.guest_exists(vmid):
                    vmid += 1
                plan["vmid"] = checked_vmid(vmid)
                vmid += 1

    summary = "\n\n".join(f"{slug}\n{cli._deployment_summary_text(template, plan)}"
                            for slug, template, plan in plans)
    _prompt(prompts, b"W")
    if not ui.review(summary, translate("Installation summary"),
                     question=translate("Install with this configuration?"), default=False):
        raise UserCancelled()
    _prompt(prompts, b"D")
    return plans


def run(catalog, ui, raw):
    sys.path.insert(0, str(cli.PROJECT_ROOT / "remote"))
    import oci_catalog_installed as inventory

    # Monitor owns the other end of this private socket. Do not copy answers,
    # terminal output or exception text into the history. An older Monitor
    # supplies no descriptor and runs the same batch without checkpoints.
    fd = os.environ.pop("PROXMENUX_QUEUE_FD", None)
    report_exit = os.environ.pop("PROXMENUX_QUEUE_EXIT_CODES", None) == "1"
    report_prompts = os.environ.pop("PROXMENUX_QUEUE_PROMPTS", None) == "1"
    channel = socket.socket(fileno=int(fd)) if fd else None
    try:
        if channel is not None:
            channel.set_inheritable(False)
            channel.settimeout(15)
        plans = _plans(catalog, ui, raw, inventory, channel if report_prompts else None)
        for index, (slug, template, plan) in enumerate(plans, 1):
            if channel is not None:
                # A pause or lost Monitor must stop before another install.
                try:
                    channel.sendall(b"B")
                    approval = channel.recv(1)
                    if approval == b"R":
                        raise InstallError(f"{slug}: {translate('Invalid installation queue')}")
                    if approval != b"Y":
                        raise UserCancelled()
                except OSError:
                    raise UserCancelled() from None
            print(f"[{index}/{len(plans)}] {slug}", flush=True)
            exits = []
            interruptions = []
            result = b"F"
            try:
                with inventory.installing(template["id"]):
                    _check(inventory, template["id"])
                    if is_multi_container(template):
                        for vmid in plan["service_vmids"].values():
                            checked_vmid(vmid)
                    else:
                        checked_vmid(plan["vmid"])
                    with observe_installer_exits(interruptions) as exits:
                        if not cli._execute_template(ui, template, plan, slug, batch=True):
                            return 1
                result = b"S"
            except (UserCancelled, KeyboardInterrupt):
                result = b"C"
                raise
            finally:
                if channel is not None:
                    try:
                        # Lowercase announces one unsigned exit byte. A signal,
                        # no process or multiple subprocesses have no unique
                        # shell exit code. Older Monitors get the original byte.
                        if report_exit and len(exits) == 1 and 0 <= exits[0] <= 255:
                            result = result.lower() + bytes(exits)
                        channel.sendall(result)
                    except OSError:
                        # Keep the original outcome. No next item can start
                        # without another positive acknowledgment.
                        channel.close()
            # A stop asked while an installation finishes keeps it, and the
            # next one does not start.
            if interruptions and index < len(plans):
                raise KeyboardInterrupt()
        return 0
    finally:
        if channel is not None:
            channel.close()
