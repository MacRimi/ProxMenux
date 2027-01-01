"""OCI manager Apps: catalog menus, installation flow and maintenance commands."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
import locale as _locale
import os
import re
import sys
import textwrap
import unicodedata
from pathlib import Path
from typing import Any

from . import console, images
from .catalog import Catalog
from .converter import ConversionError
from .extra_devices import device_label
from .github_source import SourceError
from .i18n import N_, diagnostic, source_text, translate
from .installer import (
    ADDRESS_SHOWN,
    ADVANCED_MODE,
    CONTAINER_ADDRESS,
    DEFAULT_MODE,
    InstallError,
    build_deployment,
    build_rclone_mount_deployment,
    external_services_notice,
    redacted,
    run_remote_install,
    run_remote_rclone_mount,
)
from .ui import APP_TITLE, DETAIL_WINDOW_WIDTH, ReadableTags, UserCancelled, interactive_ui, menu_size


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DISPLAY_ARCHITECTURES = ("amd64", "arm64")
PUBLISHERS = {"linuxserver.io": "LinuxServer.io", "official": N_("Official image")}
STACK_LABELS = {
    "server": N_("Server"),
    "application": N_("Application"),
    "machine_learning": N_("Machine learning"),
    "database": "PostgreSQL",
    "valkey": "Valkey",
    "cache": "Redis",
    "paperless": "Paperless-ngx",
    "broker": "Valkey",
    "tandoor": "Tandoor",
}


def _display_architectures(item: dict[str, Any]) -> str:
    supported = [a for a in DISPLAY_ARCHITECTURES if a in item.get("architectures", [])]
    return "/".join(supported) or "?"


def publisher(item: dict[str, Any]) -> str:
    provider = str(item.get("provider") or "")
    app_id = str(item.get("id") or "").casefold()
    # A project that publishes its own image (immich, frigate, nextcloud...) is its official image.
    if provider == "official" or (provider and app_id.startswith(provider.casefold())):
        return translate(PUBLISHERS["official"])
    return PUBLISHERS.get(provider, provider or "?")


def is_tested(item: dict[str, Any]) -> bool:
    """Tested for real, in the ProxMenux lab or by the community."""
    return (item.get("template_status") == "laboratory-validated"
            or bool((item.get("community_tested") or {}).get("by")))


MENU_SIZE = menu_size()
MULTI_LABEL = r"\Z4MULTI\Zn"
TESTED_LABEL = r"\Z2✓\Zn"


def _host_architecture() -> str:
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64")


def _installable(applications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # On an ARM host only the applications whose image has ARM are offered:
    # any other would fail to install. An amd64 host keeps the whole catalog.
    arm = _host_architecture() == "arm64"
    return [item for item in applications if not item.get("hidden") and item.get("automatic_install_candidate")
            and (not arm or "arm64" in (item.get("architectures") or []))]


NAME_WIDTH, ARCH_WIDTH, SOURCE_WIDTH = 26, 12, 14
ROW_WIDTH = 72


def _app_menu(applications: list[dict[str, Any]], keep_order: bool = False
              ) -> tuple[list[tuple[str, str]], dict[str, dict[str, Any]], str]:
    """Numbered rows in the Helper Scripts layout (name, architecture, source,
    verified) and the column header aligned with them."""
    options: list[tuple[str, str]] = []
    index: dict[str, dict[str, Any]] = {}
    ordered = applications if keep_order else sorted(
        applications, key=lambda entry: str(entry.get("title") or entry["id"]).casefold())
    for number, item in enumerate(ordered, 1):
        title = str(item.get("title") or item["id"])
        name = " ".join("".join(ch for ch in title if unicodedata.category(ch) != "So").split())
        if item.get("multi_container"):
            name = name[:NAME_WIDTH - 6]
            cell = f"{name} {MULTI_LABEL}" + " " * (NAME_WIDTH - len(name) - 6)
        else:
            cell = f"{name[:NAME_WIDTH]:<{NAME_WIDTH}}"
        row = f"{cell} {_display_architectures(item):<{ARCH_WIDTH}} {publisher(item)[:SOURCE_WIDTH]:<{SOURCE_WIDTH}}"
        if is_tested(item):
            row += f" {TESTED_LABEL}"
        # Rows as wide as the list: dialog centers narrower lists, which would move them off the header.
        options.append((str(number), f"{row:<{ROW_WIDTH}}"))
        index[str(number)] = item
    # dialog draws the rows after the list border and the tag column.
    offset = " " * (len(str(len(ordered))) + 3)
    header = (f"{offset}{translate('Name')[:NAME_WIDTH]:<{NAME_WIDTH}} "
              f"{translate('Architecture')[:ARCH_WIDTH]:<{ARCH_WIDTH}} "
              f"{translate('Source')[:SOURCE_WIDTH]:<{SOURCE_WIDTH}} {translate('Verified')}")
    return options, index, header


def _yes_no(value: Any) -> str:
    return translate("yes") if value else translate("no")


# ---------------------------------------------------------------- summaries

# The description fits the page of the application, inside its borders.
DETAIL_WIDTH = DETAIL_WINDOW_WIDTH - 6
SERVICE_KINDS = (("postgres", "PostgreSQL"), ("valkey", "Valkey"), ("redis", "Redis"), ("mariadb", "MariaDB"),
                 ("mysql", "MySQL"), ("mongo", "MongoDB"), ("meilisearch", "Meilisearch"))


def _image_label(reference: str) -> str:
    return str(reference or "").split("@", 1)[0]


def _service_kind(service: dict[str, Any]) -> str:
    image = str(service.get("image") or "").casefold()
    name = str(service.get("name") or "").casefold()
    if service.get("is_main"):
        return translate("Application")
    if "machine-learning" in name or "machine-learning" in image:
        return translate("Machine learning")
    for key, label in SERVICE_KINDS:
        if key in image:
            return label
    return translate("Service")


def _recommended_storage(volume: dict[str, Any]) -> str:
    """What the installation uses for this path, and the alternative when the
    user can choose; the recommended one comes first."""
    choices = set(volume.get("installation_choice", []))
    default = volume.get("default")
    if {"managed-volume", "host-bind"} <= choices:
        both = f"{translate('Container volume')} / {translate('Host directory')}"
        if default == "host-bind":
            both = f"{translate('Host directory')} / {translate('Container volume')}"
        return f"{translate('Optional')}: {both}" if default == "skip" else both
    if default == "skip":
        return translate("Optional, not mounted by default")
    return translate("Host system path") if default == "host-bind" else translate("Container volume")


def _app_detail_text(catalog: Catalog, item: dict[str, Any], template: dict[str, Any]) -> str:
    ui = template["catalog_ui"]
    contract = template["container_contract"]
    profile = template.get("proxmox", {}).get("installer_profile", {})
    lines = [rf"\Zb{source_text(ui.get('title')) or item['id']}\Zn", ""]
    # The one-line tagline, not the full upstream description: it is what the
    # reader needs to know what this is, it survives translation without
    # drifting, and it goes through translate() like every other string.
    description = translate(source_text(ui.get("tagline")) or source_text(ui.get("description")))
    if description:
        wrapped = textwrap.wrap(description, DETAIL_WIDTH)
        if len(wrapped) > 8:
            wrapped = wrapped[:8]
            wrapped[-1] = wrapped[-1].rstrip(" .,;") + "…"
        lines += wrapped + [""]

    def row(label: str, value: str) -> None:
        lines.append(f"{label + ':':<17} {value}")

    row(translate("Source"), publisher(item))
    # Only a real test is shown; OCI manager Apps is a Technology Preview as a whole.
    if is_tested(item):
        row(translate("Status"), translate("Verified"))
    row(translate("Architectures"), _display_architectures(ui))
    endpoints = template.get("first_run", {}).get("endpoints", [])
    if endpoints:
        row(translate("Web access"), ", ".join(
            f"{e.get('scheme', 'http')}://<IP>:{e.get('port')}{e.get('path') or '/'}" for e in endpoints))

    if profile.get("stack_driver") == "arr-suite":
        row(translate("Type"), translate("Application suite: one independent LXC per selected application"))
        defaults = set(profile.get("default_applications") or ("prowlarr", "sonarr", "radarr", "qbittorrent"))
        lines += ["", translate("Applications you can choose:")]
        for app_id in profile.get("applications") or []:
            try:
                child = catalog.compose(app_id)
                image = child["container_contract"]["image"]["reference"]
                name = source_text(child["catalog_ui"]["title"]) or app_id
            except (ConversionError, OSError, ValueError, KeyError):
                image, name = "", app_id
            mark = f" ({translate('selected by default')})" if app_id in defaults else ""
            lines.append(f"  {name + mark:<34} {_image_label(image)}")
        lines.append(f"  {translate('Media server') + ':':<34} Jellyfin, Plex, Emby {translate('or none')}")
    elif item.get("multi_container"):
        services = template.get("compose_stack", {}).get("services", [])
        row(translate("Type"), translate("Multi-container application"))
        lines += ["", translate("Containers that will be created (one LXC per service, on a private network):")]
        for service in services:
            lines.append(f"  {_service_kind(service):<20} {_image_label(service.get('image'))}")
    else:
        row(translate("Image"), _image_label(contract["image"]["reference"]))
        external = profile.get("external_services") or []
        if external:
            row(translate("Needs"), f"{', '.join(external)} ({translate('external, already running')})")
        volumes = contract.get("volumes", [])
        if volumes:
            width = max(28, *(len(volume["container_path"]) + 2 for volume in volumes))
            lines += ["", f"{translate('Persistent data:'):<{width + 2}} {translate('Recommended')}"]
            for volume in volumes:
                lines.append(f"  {volume['container_path']:<{width}} {_recommended_storage(volume)}")
            if any({"managed-volume", "host-bind"} <= set(volume.get("installation_choice", []))
                   for volume in volumes):
                lines.append(translate("The installation asks which one to use for these paths."))

    hardware = profile.get("hardware_acceleration", {}).get("profiles", [])
    soc_profile = lambda item: any(request.get("gpu_capability") for request in item.get("device_requests", []))
    if any(soc_profile(item) for item in hardware):
        # The options for the GPU of a SoC are listed on a host that has one.
        from . import host
        if not host.soc_gpus():
            hardware = [item for item in hardware if not soc_profile(item)]
    encoder_profile = lambda item: any(request.get("v4l2_encoder") for request in item.get("device_requests", []))
    if any(encoder_profile(item) for item in hardware):
        from . import host
        if not host.h264_encoder():
            hardware = [item for item in hardware if not encoder_profile(item)]
    if hardware:
        lines += ["", translate("Hardware acceleration options:")]
        lines += [f"  {' '.join(translate(p.get('label', p['id'])).split())}" for p in hardware]
    security = template.get("proxmox", {}).get("security_profile", {})
    if security.get("requires_privileged_lxc"):
        lines += ["", f"{translate('Security') + ':':<17} {translate('needs a privileged LXC')}"]
    elif security.get("requires_relaxed_confinement"):
        lines += ["", f"{translate('Security') + ':':<17} {translate('needs a relaxed AppArmor or seccomp profile')}"]
    return "\n".join(lines)


# The text of the final summary fits the summary window of the installer.
SUMMARY_TEXT_WIDTH = 72
SUMMARY_RULE = 60


def _columns(items: list[str], indent: str = "  ") -> list[str]:
    """Items in two aligned columns when the widest pair fits, else one per line."""
    width = max((len(item) for item in items), default=0) + 3
    if len(indent) + 2 * width > SUMMARY_TEXT_WIDTH:
        return [f"{indent}{item}" for item in items]
    return [f"{indent}{items[i]:<{width}}{items[i + 1] if i + 1 < len(items) else ''}".rstrip()
            for i in range(0, len(items), 2)]


def _deployment_summary_text(template: dict[str, Any], deployment: dict[str, Any]) -> str:
    plan = redacted(deployment)
    title = source_text(template["catalog_ui"]["title"]) or template["id"]
    rule = "─" * max(len(title), SUMMARY_RULE)
    lines = [rule, title, rule, ""]

    def row(label: str, value: Any) -> None:
        lines.append((label, value))

    def gap() -> None:
        """One blank line between groups of the summary."""
        if lines and lines[-1] != "":
            lines.append("")

    def path_lines(indent: str, paths: list[tuple[str, str]]) -> None:
        """Each path and where it goes, on one line when every pair fits and
        otherwise with each target below its path, so the list reads alike."""
        if all(len(f"{indent}{path} → {target}") <= SUMMARY_TEXT_WIDTH for path, target in paths):
            lines.extend(f"{indent}{path} → {target}" for path, target in paths)
        else:
            for path, target in paths:
                lines.extend([f"{indent}{path}", f"{indent}    → {target}"])

    on = translate("on")
    if plan.get("suite_arr"):
        lines.append(translate("Independent applications, without a main container."))
    else:
        row(translate("Image"), template["container_contract"]["image"]["reference"])

    if plan.get("deployment_kind"):
        base_vmid = plan.get("base_vmid")
        row(translate("Stack"), plan.get("stack_name", title))
        if not plan.get("service_vmids"):
            row(translate("Base VMID"), base_vmid if base_vmid is not None else translate("next free block"))
        services = template.get("compose_stack", {}).get("services", [])
        if plan.get("deployment_kind") == "generic-multi-lxc-stack":
            services = [dict(s, vmid_offset=s["offset"]) for s in plan["services"]]
        for service in sorted(services, key=lambda item: item.get("vmid_offset", 0)):
            offset = service.get("vmid_offset", 0)
            vmid = plan.get("service_vmids", {}).get(service["name"])
            if vmid is None:
                vmid = base_vmid + offset if base_vmid is not None else f"base+{offset}"
            lines.append(f"  - {service['name']}: CT {vmid}")
        lines.append("")
        row("Rootfs", plan.get("rootfs_storage", "-"))
        row(translate("Image cache"), plan.get("template_storage", "-"))
        if plan.get("database_storage"):
            row("PostgreSQL", f"{plan.get('database_size_gb', '-')} GB {on} {plan['database_storage']}")
        for service in plan.get("services", []):
            child = service["deployment"]
            lines.append(f"  {service['name']}: {child['resources']['cores']} CPU, "
                         f"{child['resources']['memory_mb']} MB RAM")
            for mount in child.get('tmpfs_mounts', []):
                lines.append(f"    tmpfs {mount['container_path']} → {mount['size_mb']} MiB RAM")
            check = service.get('healthcheck', {}).get('type')
            if check:
                label = {'running': translate('Process running only (no health check declared)'),
                         'completed': translate('Must finish successfully (exit code 0)'),
                         'exec': translate('Command'), 'http': 'HTTP', 'tcp': 'TCP'}.get(check, check)
                lines.append(f"    {translate('Startup check')}: {label}")
            service_paths = []
            for mount in child["mounts"]:
                target = (f"{mount['size_gb']} GB {on} {mount['source']}"
                          if mount["type"] == "managed-volume" else
                          f"{translate('Host directory (not included in Proxmox backups)')}: {mount['source']}")
                if mount['type'] == 'managed-volume' and mount.get('backup'):
                    target += f" ({translate('in backups')})"
                if mount.get('idmap'):
                    target += f" · idmap={mount['idmap']}"
                service_paths.append((mount['container_path'], target))
            path_lines("    ", service_paths)
        for key, label in (("media", N_("Library")), ("application", N_("Application data")), ("transfer", N_("Consume/export"))):
            storage = plan.get(key)
            if isinstance(storage, dict) and "mode" in storage:
                if storage["mode"] == "host-bind":
                    row(translate(label), f"{translate('host directory')} {storage.get('host_path', '-')}")
                else:
                    row(translate(label), f"{storage.get('size_gb', '-')} GB {on} {storage.get('storage', '-')}")
        if plan.get("extra_mounts"):
            lines.append(f"{translate('Extra paths')}:")
            extra_paths = []
            for mount in plan["extra_mounts"]:
                target = (f"{translate('host directory')} {mount['source']}" if mount["type"] == "host-bind"
                          else f"{translate('Container volume')} {mount.get('size_gb', '-')} GB {on} {mount['source']}")
                if mount.get("read_only"):
                    target += f" ({translate('read-only')})"
                if mount.get('idmap'):
                    target += f" · idmap={mount['idmap']}"
                extra_paths.append((mount['container_path'], target))
            path_lines("  ", extra_paths)
        if plan.get("extra_devices"):
            row(translate("Devices"), ", ".join(device_label(device) for device in plan["extra_devices"]))
    else:
        row(translate("Container"), f"CT {plan.get('vmid') or translate('next free')} · {plan.get('hostname', '-')}")

    resources = plan.get("resources", {})
    if resources:
        row(translate("Resources"), f"{resources.get('cores', '-')} CPU · {resources.get('memory_mb', '-')} MB RAM · "
                                    f"{resources.get('swap_mb', '-')} MB swap")
    rootfs = plan.get("rootfs")
    if rootfs:
        row(translate("Storage"), f"rootfs {rootfs['size_gb']} GB {on} {rootfs['storage']} · "
                                  f"{translate('image cache on')} {plan.get('template_storage', '-')}")
    mounts = plan.get("mounts", [])
    for mount in plan.get('tmpfs_mounts', []):
        row('tmpfs', f"{mount['container_path']} → {mount['size_mb']} MiB RAM")
    if mounts:
        gap()
        lines.append(f"{translate('Data')}:")
        data_paths = []
        for mount in mounts:
            if mount["type"] == "host-bind":
                target = f"{translate('host directory')} {mount['source']}"
            else:
                target = f"{translate('Container volume')} {mount.get('size_gb', '-')} GB {on} {mount['source']}"
                if mount.get("backup"):
                    target += f" ({translate('in backups')})"
            if mount.get("read_only"):
                target += f" ({translate('read-only')})"
            if mount.get('idmap'):
                target += f" · idmap={mount['idmap']}"
            data_paths.append((mount['container_path'], target))
        path_lines("  ", data_paths)
    network = plan.get("network", {})
    gap()
    if plan.get("host_monitor"):
        row(translate("Network"), translate("IP address and firewall of the host"))
        firewall = plan.get("host_firewall")
        if firewall:
            row(translate("Host firewall"),
                translate("allow TCP {port} from {subnet} via {bridge}").format(
                    port=firewall["port"], subnet=firewall["source"], bridge=firewall["bridge"]
                ))
        else:
            row(translate("Host firewall"), translate("not changed"))
    elif "frontend_bridge" in network:
        addresses = [network[key] for key in ("frontend_ipv4", "machine_learning_frontend_ipv4") if network.get(key)]
        addresses += [service["frontend_ipv4"] for service in plan.get("services", []) if service.get("frontend_ipv4")]
        static = [address for address in addresses if address != "dhcp"]
        row(translate("Network"), f"{network['frontend_bridge']} · {', '.join(static) if static else 'DHCP'}"
                                  + (f" · gw {network['frontend_gateway']}" if network.get("frontend_gateway") else "")
                                  + (f" · VLAN {network['frontend_vlan_tag']}" if network.get("frontend_vlan_tag") else "")
                                  + f" · {translate('private network assigned automatically')}")
    elif network:
        ipv4 = network.get("ipv4", "dhcp")
        row(translate("Network"), f"{network.get('bridge', '-')} · {'DHCP' if ipv4 == 'dhcp' else ipv4}"
                                  + (f" · gw {network['gateway']}" if network.get("gateway") else "")
                                  + (f" · VLAN {network['vlan_tag']}" if network.get("vlan_tag") else ""))
    devices = plan.get("devices", [])
    if plan.get("hardware_profile") or devices:
        profiles = (template.get("proxmox", {}).get("installer_profile", {})
                    .get("hardware_acceleration", {}).get("profiles", []))
        selected = next((p for p in profiles if p["id"] == plan.get("hardware_profile")), None)
        profile_label = (translate(selected["label"]).split("  ")[0] if selected
                         else plan.get("hardware_profile") or translate("custom"))
        row(translate("Acceleration"),
            ", ".join([profile_label, *[device_label(d) for d in devices]]))
    security = plan.get("security")
    if security:
        row(translate("Security"),
            translate("unprivileged LXC") if security.get("unprivileged") else translate("privileged LXC"))
    environment = plan.get("environment", [])
    if environment:
        gap()
        lines.append(f"{translate('Variables')}:")
        lines += _columns([f"{item['name']}={item['value'].replace(CONTAINER_ADDRESS, ADDRESS_SHOWN)}"
                           for item in environment])
    if plan.get("suite_arr"):
        lines += ["", *[translate(note) for note in plan.get("completion_notes", [])]]
    gap()
    row(translate("Start"), f"{translate('when finished')}: {_yes_no(plan.get('start_after_create'))} · "
                            f"{translate('with Proxmox')}: {_yes_no(plan.get('onboot'))}")
    if "watchdog" in plan:
        row(translate("Watchdog"), _yes_no(plan["watchdog"]))
    width = min(max((len(line[0]) for line in lines if isinstance(line, tuple)), default=0) + 1, 22)
    return "\n".join(f"{line[0] + ':':<{width}}  {line[1]}" if isinstance(line, tuple) else line for line in lines)


def _print_installation_summary(result: dict[str, Any], images_removed: str | None = None) -> None:
    console.msg_title(translate("Installation completed"))
    if result.get("suite_arr"):
        console.msg_ok(translate("Independent LXC applications installed"))
    else:
        console.msg_ok(f"CT {result['vmid']} · {translate('IP address')}: "
                       f"{result.get('ip') or translate('not available yet')}")
    for name, vmid in (result.get("stack_vmids") or {}).items():
        console.msg_ok(f"{translate(STACK_LABELS.get(name, name))}: CT {vmid}")
    for item in result.get("urls") or []:
        console.msg_ok(f"{translate(item['label'])}: {item['url']}")
    for address in result.get("service_addresses") or []:
        console.msg_ok(f"{translate('Service:')} {address}")
    for item in result.get("credentials") or []:
        console.msg_info2(translate(item["label"]))
        username = str(item["username"])
        console.msg_ok(f"{translate('User')}: {translate(username) if ' ' in username else username}")
        if item.get("password") is not None:
            console.msg_ok(f"{translate('Password')}: {item['password'] or translate('(empty)')}")
        else:
            console.msg_warn(translate("The password could not be retrieved automatically"))
        if item.get("change_required"):
            console.msg_warn(translate("Change it after the first login."))
    if images_removed:
        console.msg_ok(images_removed)
    for note in result.get("completion_notes") or []:
        console.msg_note(translate(note))
    if result.get("log"):
        console.msg_note(f"{translate('Installation log:')} {result['log']}")
    print()
    console.msg_note(translate("OCI manager Apps is a Technology Preview: if something does not work as expected, "
                               "please report it on GitHub with the application name."))


# ---------------------------------------------------------------- menus

def watchdog_default(template: dict[str, Any]) -> bool:
    """Whether the recipe of the application asks Docker to restart it."""
    policies = [template.get("container_contract", {}).get("restart")]
    policies += [service.get("compose", {}).get("restart")
                 for service in template.get("compose_stack", {}).get("services", []) if isinstance(service, dict)]
    return any(policy in ("always", "unless-stopped", "on-failure") for policy in policies)


def _install(catalog: Catalog, ui, item: dict[str, Any], mode: str) -> None:
    install_template(ui, catalog.compose(item["id"]), item["id"], mode)


def install_template(ui, template: dict[str, Any], identifier: str, mode: str, *, before_install=None) -> dict[str, Any] | None:
    """Configures and installs one template, from the catalog or written from a
    definition the user gave. Returns None only when the user does not approve
    the installation; a failed one returns an empty result."""
    prepared = _prepare_template(ui, template, mode)
    if prepared is None:
        return None
    if before_install:
        before_install()
    return _execute_template(ui, *prepared, identifier)


def _prepare_template(ui, template, mode):
    from .ui import BacktrackUI, RestartWizard
    wizard = BacktrackUI(ui)
    try:
        while True:
            candidate = copy.deepcopy(template)
            try:
                deployment = build_deployment(candidate, wizard, mode)
                # Every installation decides it, the default one as well.
                deployment["watchdog"] = wizard.confirm(
                    translate("Put this application under watchdog? It is restarted automatically when it crashes."),
                    watchdog_default(candidate))
                approved = wizard.review(_deployment_summary_text(candidate, deployment),
                                         translate("Installation summary"),
                                         question=translate("Install with this configuration?"))
                break
            except RestartWizard:
                wizard.restart()
            except (ValueError, InstallError) as error:
                # A mistyped value asks that question again instead of
                # sending the user back to the start of the wizard.
                if wizard.retry_last(error):
                    continue
                if mode != DEFAULT_MODE:
                    raise
                # What the default plan cannot do on this host may be chosen
                # by hand in the advanced installation.
                if not ui.confirm(f"{error}\n\n{translate('Continue with the advanced installation?')}", True):
                    return None
                mode = ADVANCED_MODE
                wizard.answers.clear()
                wizard.restart()
    finally:
        wizard.close()
    if not approved:
        return None
    return candidate, deployment


def _execute_template(ui, template, deployment, identifier, *, batch=False):
    # The engine installs the application; the watchdog is turned on once it is there.
    watchdog = bool(deployment.pop("watchdog", False))
    if not batch:
        console.show_logo()
    console.msg_title(f"{source_text(template['catalog_ui']['title']) or identifier} · {APP_TITLE}")
    # A container kept when its start check runs out of time remembers the
    # watchdog asked for, for when it is checked again.
    import os
    os.environ["PROXMENUX_OCI_WATCHDOG_REQUESTED"] = "1" if watchdog else "0"
    try:
        result = run_remote_install(PROJECT_ROOT, template, deployment, "auto")
    except InstallError as exc:
        console.msg_error(str(exc))
        if not batch:
            console.wait_for_enter(translate("Press Enter to return to the menu..."))
        return {}
    if result:
        from .management import carry_records
        vmids = {int(v) for v in [result.get("vmid"), *(result.get("stack_vmids") or {}).values()] if v}
        if batch:
            carry_records(PROJECT_ROOT, vmids=sorted(vmids), shown=True)
            removed = None
        else:
            carry_records(PROJECT_ROOT, shown=True)
            _, removed = images.offer_removal(ui, sorted(vmids))
        _print_installation_summary(result, removed)
        if watchdog:
            from .management import set_watchdog
            job_names = {service['name'] for service in deployment.get('services', [])
                         if service.get('deployment', {}).get('execution_mode') == 'one-shot'}
            job_vmids = {int(vmid) for name, vmid in (result.get('stack_vmids') or {}).items() if name in job_names}
            if set_watchdog(PROJECT_ROOT, sorted(vmids-job_vmids), True):
                console.msg_ok(translate("Watchdog enabled: the application is restarted when it crashes."))
            else:
                console.msg_warn(translate("The watchdog could not be enabled. Turn it on from Manage installed OCI applications."))
    if not batch:
        console.wait_for_enter(translate("Press Enter to return to the menu..."))
    return result or {}


def _rclone_mount(catalog: Catalog, ui) -> None:
    template = catalog.compose("rclone")
    deployment = build_rclone_mount_deployment(template, ui)
    console.show_logo()
    console.msg_title(translate("Rclone mount"))
    result = run_remote_rclone_mount(PROJECT_ROOT, template, deployment, "auto")
    if result:
        from .management import carry_records
        carry_records(PROJECT_ROOT, shown=True)
        console.msg_ok(f"{translate('Rclone remote')}: {result['remote']}:")
        console.msg_ok(f"{translate('Read/write')}: {result['read_write_path']}")
        console.msg_ok(f"{translate('Read-only')}: {result['read_only_path']}")
    console.wait_for_enter(translate("Press Enter to return to the menu..."))


def _app_detail(catalog: Catalog, ui, item: dict[str, Any]) -> None:
    template = catalog.compose(item["id"])
    # Said first, before anything of the application is shown or asked.
    notice = external_services_notice(template)
    if notice and not ui.confirm(f"{notice}\n\n{translate('Continue?')}", False,
                                 title=source_text(template["catalog_ui"]["title"]) or item["id"]):
        return
    actions = []
    actions += [("default", translate("Install with default settings")),
                ("advanced", translate("Install with advanced settings"))]
    if item["id"] == "rclone":
        actions.append(("mount", translate("Enable a mount on an existing Rclone OCI container")))
    numbered = {str(number): action for number, (action, _) in enumerate(actions, 1)}
    options = [(str(number), label) for number, (_, label) in enumerate(actions, 1)]
    title = source_text(template["catalog_ui"]["title"]) or item["id"]
    selection = ui.detail_menu(_app_detail_text(catalog, item, template), options, "1", title=title)
    action = numbered.get(selection or "")
    if action is None:
        return
    if action == "mount":
        _rclone_mount(catalog, ui)
        return
    _install(catalog, ui, item, DEFAULT_MODE if action == "default" else ADVANCED_MODE)


def _app_list(catalog: Catalog, ui, applications: list[dict[str, Any]], title: str,
              keep_order: bool = False) -> None:
    options, index, header = _app_menu(applications, keep_order)
    selection = None
    while True:
        selection = ui.choose(header, options, selection, title=title, size=MENU_SIZE, colors=True)
        if selection is None:
            return
        if selection in index:
            _app_detail(catalog, ui, index[selection])


def _short_date_format() -> str:
    """The reduced date order of the current system locale."""
    try:
        current = _locale.setlocale(_locale.LC_TIME, None)
        try:
            _locale.setlocale(_locale.LC_TIME, "")
            pattern = _locale.nl_langinfo(_locale.D_FMT)
        finally:
            if current:
                try:
                    _locale.setlocale(_locale.LC_TIME, current)
                except _locale.Error:
                    pass
        if pattern and "%" in pattern:
            pattern = pattern.replace("%Y", "%y")
            return pattern if "%y" in pattern else "%d/%m/%y"
    except (_locale.Error, AttributeError, ValueError):
        pass
    name = os.environ.get("LC_TIME") or os.environ.get("LC_ALL") or os.environ.get("LANG") or ""
    code = name.split(".", 1)[0]
    if code in ("en_US", "en_CA"):
        return "%m/%d/%y"
    if code == "sv_SE":
        return "%y-%m-%d"
    if code in ("de_DE", "ru_RU"):
        return "%d.%m.%y"
    return "%d/%m/%y"


def _short_update_time(value: Any) -> str:
    """The last successful check in local time, with the system locale's date order."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return when.astimezone().strftime(f"{_short_date_format()}, %H:%M")
    except (TypeError, ValueError, OverflowError):
        return ""


def _new_applications(catalog: Catalog, ui, applications: list[dict[str, Any]], catalog_refresh) -> bool:
    """The applications added since the user last opened this list, the ones
    new in the last days and the catalog refresh. Returns whether a catalog
    refresh was asked for."""
    from .catalog_news import WINDOW_DAYS, recent
    unseen_ids = set(catalog_refresh.new_ids())
    unseen = [item for item in applications if item["id"] in unseen_ids]
    pairs = recent(catalog_refresh.root, applications)
    recent_label = translate("Added in the last {days} days ({count})").format(days=WINDOW_DAYS, count=len(pairs))
    updated = _short_update_time(catalog_refresh.updated_at())
    refresh_label = (translate("Refresh catalog (updated {date})").format(date=updated)
                     if updated else translate("Refresh catalog"))
    # As wide as the rows of applications: dialog centers narrower lists.
    options = [("refresh", f"{refresh_label:<{ROW_WIDTH}}"), ("recent", f"{recent_label:<{ROW_WIDTH}}")]
    index: dict[str, dict[str, Any]] = {}
    if unseen:
        rows, index, text = _app_menu(unseen)
        options += [("", "")] + rows
        title = translate("New applications ({count})").format(count=len(unseen))
        # Opening the list makes them known: the entry stops counting them.
        catalog_refresh.mark_seen()
    else:
        text = translate("No applications were added since you last opened this list.")
        title = translate("New applications")
    selection = None
    while True:
        selection = ui.choose(text, options, selection, title=title, size=MENU_SIZE, colors=True)
        if selection is None:
            return False
        if selection == "refresh":
            return True
        if selection == "recent":
            if pairs:
                # Newest first; each one leaves the list once its days are over.
                _app_list(catalog, ui, [item for item, _ in pairs], recent_label, keep_order=True)
            else:
                ui.message(translate("No applications were added in the last {days} days.").format(days=WINDOW_DAYS))
        elif selection in index:
            _app_detail(catalog, ui, index[selection])


def _search(catalog: Catalog, ui, applications: list[dict[str, Any]]) -> None:
    query = ui.ask(translate("Name or part of the description of the application"), required=False).strip()
    if not query:
        return
    folded = query.casefold()

    def rank(item: dict[str, Any]) -> int | None:
        names = (item["id"].casefold(), str(item.get("title") or "").casefold())
        if folded in names:
            return 0
        if any(name.startswith(folded) for name in names):
            return 1
        if any(folded in name for name in names):
            return 2
        return 3 if folded in str(item.get("description") or "").casefold() else None

    ranked = sorted(((rank(item), str(item.get("title") or item["id"]).casefold(), item) for item in applications
                     if rank(item) is not None), key=lambda entry: entry[:2])
    matches = [item for _, _, item in ranked]
    if not matches:
        ui.message(f"{translate('No applications match')}: '{query}'")
        return
    _app_list(catalog, ui, matches, f"{translate('Search results for:')} '{query}' ({len(matches)})",
              keep_order=True)


COUNTED_LABEL = re.compile(r"^(.*\S) \((\d+)\)$")


def _aligned(entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The counts of the menu in one column, two spaces past the longest entry
    that has one, whatever the language: "Updates available (28)" lines up
    with "(554)"."""
    counted = [COUNTED_LABEL.match(label) for _, label in entries]
    width = max((len(match[1]) for match in counted if match), default=0) + 2
    return [(tag, f"{match[1]:<{width}}({int(match[2]):>3})" if match else label)
            for (tag, label), match in zip(entries, counted)]


def _installed_count() -> int | None:
    """How many OCI containers the manage list shows, read from their saved
    records. None while another operation holds the registry."""
    from .management import saved_inventory
    try:
        return len(saved_inventory(PROJECT_ROOT, wait=False))
    except (BlockingIOError, OSError, ValueError):
        return None


def _catalog_options(catalog, payload=None):
    applications = _installable((catalog.load_index() if payload is None else payload)["applications"])
    categories: dict[str, list[dict[str, Any]]] = {}
    labels: dict[str, str] = {}
    for item in applications:
        key = item.get("category") or "misc"
        categories.setdefault(key, []).append(item)
        labels[key] = item.get("category_label") or key
    order = sorted(categories, key=lambda key: (key == "misc", translate(labels[key]).casefold()))
    category_by_index = {str(number): key for number, key in enumerate(order, 1)}
    options = [
        ("search", translate("Search applications")),
        ("all", f"{translate('All applications')} ({len(applications)})"),
        ("manage", translate("Manage installed OCI applications")),
        ("refresh", translate("Refresh catalog")),
        ("registries", translate("Registry accounts")),
        ("custom", translate("Install an image that is not in the catalog")),
        ("", ""),
    ] + [(number, f"{translate(labels[key])} ({len(categories[key])})")
         for number, key in category_by_index.items()]
    return applications, categories, labels, category_by_index, options


def _menu_snapshot(catalog):
    """Count only recipes the host can display, keeping the shared cache complete."""
    from .catalog_refresh import menu_catalog
    payload, recipes = menu_catalog(catalog)
    options = _catalog_options(catalog, payload)
    visible = {app["id"] for app in options[0]}
    return options, {key: value for key, value in recipes.items() if key in visible}


def interactive(catalog: Catalog) -> int:
    from .ui import MenuRefresh
    from .catalog_refresh import CatalogRefresh
    from .updates import UpdateCheck, select_updates
    ui = interactive_ui()
    if not catalog.index_path.exists():
        ui.message(translate("The OCI catalog is not installed. Update ProxMenux and try again."))
        return 1
    menu, recipes = _menu_snapshot(catalog)
    applications, categories, labels, category_by_index, options = menu
    selection = "search"
    refresh_requested = False
    with CatalogRefresh(PROJECT_ROOT, catalog, applications, recipes) as catalog_refresh, UpdateCheck(PROJECT_ROOT) as updates:
        while True:
            if catalog_refresh.consume():
                catalog = Catalog(PROJECT_ROOT)
                menu, recipes = _menu_snapshot(catalog)
                applications, categories, labels, category_by_index, options = menu
                catalog_refresh.recipes = recipes
            if refresh_requested:
                # Only a refresh the user asked for says that it failed.
                refresh_requested = False
                if catalog_refresh.failed:
                    ui.message(translate("Catalog refresh unavailable; using the local catalog."))
            state = updates.status()
            # The catalog entry names the new applications when there are some.
            installed = _installed_count()
            shown = []
            for tag, label in options:
                if tag == "refresh":
                    label = catalog_refresh.label()
                elif tag == "manage" and installed:
                    label = f"{label} ({installed})"
                shown.append((tag, label))
            entries = ReadableTags(_aligned(shown[:3] + [('updates', updates.label(state))] + shown[3:]))
            text = translate("Select a category or search for applications:")
            if notice := updates.notice(state):
                text += '\n\n' + notice
            if updates.active and not getattr(ui, 'live_refresh', False):
                ui.info(translate('Checking for updates...'))
                updates.wait()
                continue
            try:
                # The catalog downloads behind the open menu without closing it:
                # a new catalog is shown the next time the menu is drawn.
                kwargs = {'refresh': updates.changed} if updates.active else {}
                selected = ui.choose(text, entries, selection, size=MENU_SIZE, **kwargs)
            except MenuRefresh:
                continue
            if selected is None:
                return 0
            selection = selected
            try:
                if selection == "search":
                    _search(catalog, ui, applications)
                elif selection == "all":
                    _app_list(catalog, ui, applications,
                              f"{translate('All applications')} ({len(applications)})")
                elif selection == "manage":
                    from .management import interactive_management
                    interactive_management(PROJECT_ROOT, ui)
                elif selection == "refresh":
                    if _new_applications(catalog, ui, applications, catalog_refresh):
                        # Asked for: wait for it and say if it could not be done.
                        catalog_refresh.start(force=True)
                        ui.gauge(catalog_refresh.progress, translate("Refresh catalog"))
                        catalog_refresh.wait()
                        refresh_requested = True
                elif selection == "updates":
                    if not updates.active:
                        if state['available']:
                            select_updates(PROJECT_ROOT, ui, state['available'])
                        else:
                            updates.start()
                elif selection == "registries":
                    from .registry_accounts import open_registry_accounts
                    open_registry_accounts(ui)
                elif selection == "custom":
                    from .custom import explore
                    explore(ui)
                elif selection in category_by_index:
                    key = category_by_index[selection]
                    _app_list(catalog, ui, categories[key], translate(labels[key]))
            except UserCancelled:
                continue
            except (ConversionError, InstallError, OSError, ValueError) as exc:
                console.stop_spinner()
                ui.message(f"{translate('The operation could not be completed')}:\n\n{diagnostic(exc)}")


# ---------------------------------------------------------------- maintenance CLI

def _template_summary_text(template: dict[str, Any]) -> str:
    contract = template["container_contract"]
    lines = [
        source_text(template["catalog_ui"]["title"]),
        f"{translate('Image')}: {contract['image']['reference']}",
        f"{translate('Status')}: {template['status']}",
        translate("Ports") + ": " + (", ".join(f"{p['container_port']}/{p['protocol']}" for p in contract["ports"]) or translate("none")),
        translate("Volumes") + ": " + (", ".join(v["container_path"] for v in contract["volumes"]) or translate("none")),
    ]
    blockers = template["compatibility"]["untranslated_blockers"]
    if blockers:
        lines.append(f"{translate('Blockers')}: {', '.join(blockers)}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oci_manager_apps.sh",
                                     description=translate("ProxMenux OCI manager Apps (Technology Preview)"))
    parser.add_argument("--install-queue", metavar="MODE:APP,...", help=translate("Install selected OCI applications in sequence"))
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("sync", help=translate("Refresh the index from the image sources"))
    list_parser = subparsers.add_parser("list", help=translate("List applications"))
    list_parser.add_argument("--filter", default="")
    generate_parser = subparsers.add_parser("generate", help=translate("Regenerate the template of one application"))
    generate_parser.add_argument("app")
    generate_all_parser = subparsers.add_parser("generate-all", help=translate("Regenerate the catalog templates"))
    generate_all_parser.add_argument("--provider", choices=["all", "linuxserver.io", "imported", "curated"],
                                     default="all")
    subparsers.add_parser("apply-icons", help=translate("Resolve catalog icons against the jsdelivr icon sets"))
    show_parser = subparsers.add_parser("show", help=translate("Show the summary of a template"))
    show_parser.add_argument("app")
    open_parser = subparsers.add_parser("open", help=translate("Open the page of an application in the menu"))
    open_parser.add_argument("app")
    install_parser = subparsers.add_parser("install", help=translate("Configure and install an application"))
    install_parser.add_argument("app")
    install_parser.add_argument("--host", default="auto", help=translate("'auto'/'local', or root@IP for development"))
    install_parser.add_argument("--advanced", action="store_true")
    install_parser.add_argument("--dry-run", action="store_true")
    install_parser.add_argument("--menu", action="store_true",
                                help=translate("Ask with the dialogs of the menu, as its page of the application does"))
    rclone_parser = subparsers.add_parser("rclone-mount", help=translate("Enable a mount on an installed Rclone OCI"))
    rclone_parser.add_argument("--host", default="auto")
    rclone_parser.add_argument("--dry-run", action="store_true")
    subparsers.add_parser("recover", help=translate("Register again the OCI applications restored from a backup"))
    manage_parser = subparsers.add_parser("manage", help=translate("Update, modify, recreate or remove one installed OCI instance"))
    manage_parser.add_argument("vmid", type=int)
    manage_parser.add_argument("--action", choices=("update", "modify", "recreate", "remove", "check",
                                                   "upgrade-database",
                                                   "block-updates", "unblock-updates"), required=True)
    manage_parser.add_argument("--keep-backup", metavar="STORAGE",
                               help=translate("Keep the backup taken before the update in this Proxmox storage"))
    manage_parser.add_argument("--unattended", action="store_true",
                               help=translate("Scheduled run: no questions; stops where a person has to decide"))
    manage_parser.add_argument("--acknowledge-external-data", action="store_true",
                               help=translate("Host directories are not reverted by the backup (confirmed beforehand)"))
    manage_parser.add_argument("--min-image-age-days", type=int, default=0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    catalog = Catalog(PROJECT_ROOT)
    try:
        if args.install_queue is not None:
            if args.command:
                raise InstallError(translate("Invalid installation queue"))
            from .install_queue import run
            return run(catalog, interactive_ui(), args.install_queue)
        if not args.command:
            return interactive(catalog)
        if args.command == "sync":
            payload = catalog.sync_index()
            print(translate('Index updated: {count} candidate applications').format(count=len(payload['applications'])))
            return 0
        if args.command == "list":
            query = args.filter.casefold()
            for item in catalog.load_index()["applications"]:
                if not item.get("hidden", False) and query in item["id"].casefold():
                    candidate = item.get("automatic_install_candidate")
                    status = (translate("installable") if candidate else translate("pending adaptation") if candidate is False
                              else item.get("template_status") or translate("not generated"))
                    print(f"{item['id']:<30} {_display_architectures(item):<12} {publisher(item):<14} {status}")
            return 0
        if args.command == "generate":
            path, template = catalog.generate(args.app)
            print(f"{_template_summary_text(template)}\n\n{path}")
            return 0
        if args.command == "generate-all":
            def progress(current: int, total: int, app_id: str, outcome: str) -> None:
                marker = "OK" if outcome == "ok" else "ERROR"
                print(f"\r[{current:3}/{total}] {marker:<5} {app_id:<32}", end="", flush=True)

            report = catalog.generate_all(progress=progress, provider=args.provider)
            print('\n' + translate('Generated: {generated}; failed: {failed}; family: {provider}').format(
                generated=report['generated_count'], failed=report['failed_count'], provider=args.provider))
            return 0 if not report["failed"] else 2
        if args.command == "apply-icons":
            report = catalog.apply_icons()
            print(translate('Icons resolved: {resolved}; cleared: {cleared}; unchanged: {unchanged}; with a theme variant: {themed}').format(**report))
            if report["dark"] < 0:
                print(translate('Pillow is not installed: the dark theme icons were left as they were.'))
            else:
                print(translate('Black icons with a version for the dark theme: {dark}').format(**report))
            return 0
        if args.command == "show":
            print(_template_summary_text(catalog.compose(args.app)))
            return 0
        if args.command == "open":
            item = next((item for item in _installable(catalog.load_index()["applications"])
                         if item["id"] == args.app), None)
            ui = interactive_ui()
            if item is None:
                ui.message(translate("This application is not in the OCI catalog."))
                return 1
            try:
                _app_detail(catalog, ui, item)
            except UserCancelled:
                pass
            return 0
        if args.command == "install":
            template = catalog.compose(args.app)
            if not template["compatibility"]["automatic_install_candidate"]:
                raise InstallError(translate("Installation blocked:") + " " + ", ".join(template["compatibility"]["untranslated_blockers"]))
            notice = external_services_notice(template)
            if args.menu:
                # The same steps as the page of the application in the menu,
                # which the Monitor's Catalog tab opens straight away.
                ui = interactive_ui()
                if notice and not ui.confirm(f"{notice}\n\n{translate('Continue?')}", False,
                                             title=source_text(template["catalog_ui"]["title"]) or args.app):
                    return 130
                mode = ADVANCED_MODE if args.advanced else DEFAULT_MODE
                if os.environ.get("PROXMENUX_CATALOG") == "1":
                    sys.path.insert(0, str(PROJECT_ROOT / "remote"))
                    from oci_catalog_installed import installing
                    try:
                        with installing(template["id"]) as check:
                            result = install_template(ui, template, args.app, mode, before_install=check)
                    except (OSError, ValueError) as error:
                        ui.message(diagnostic(error))
                        return 1
                else:
                    result = install_template(ui, template, args.app, mode)
                return 130 if result is None else 0 if result else 1
            if notice:
                print(notice + "\n")
            deployment = build_deployment(template, None, ADVANCED_MODE if args.advanced else DEFAULT_MODE)
            print(_deployment_summary_text(template, deployment))
            # Enter installs, as in the menu: the summary above is the review.
            if not args.dry_run and input('\n' + translate('Install? [Y/n]:') + ' ').strip().casefold() not in {"", "y", "yes", "s", "si", "sí"}:
                print(translate("Installation cancelled."))
                return 0
            result = run_remote_install(PROJECT_ROOT, template, deployment, args.host, args.dry_run)
            if result:
                if not args.dry_run:
                    from .management import carry_records
                    carry_records(PROJECT_ROOT)
                _print_installation_summary(result)
            return 0
        if args.command == "recover":
            from .management import direct_recovery
            return direct_recovery(PROJECT_ROOT)
        if args.command == "manage":
            from .management import direct_management
            lifecycle_args = []
            if args.keep_backup:
                if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", args.keep_backup):
                    raise InstallError(translate("Invalid storage name"))
                lifecycle_args += ["--keep-backup", args.keep_backup]
            if args.acknowledge_external_data:
                lifecycle_args.append("--acknowledge-external-data")
            return direct_management(PROJECT_ROOT, args.vmid, args.action, lifecycle_args,
                                     args.unattended, max(0, args.min_image_age_days))
        if args.command == "rclone-mount":
            template = catalog.compose("rclone")
            deployment = build_rclone_mount_deployment(template)
            print(json.dumps(deployment, ensure_ascii=False, indent=2))
            result = run_remote_rclone_mount(PROJECT_ROOT, template, deployment, args.host, args.dry_run)
            if result:
                print(f"{translate('Read/write')}: {result['read_write_path']}\n{translate('Read-only')}: {result['read_only_path']}")
            return 0
        return 1
    except (KeyboardInterrupt, UserCancelled):
        console.stop_spinner()
        print(f"\n{translate('Operation cancelled.')}")
        return 130
    except (ConversionError, SourceError, InstallError, OSError, ValueError) as exc:
        console.stop_spinner()
        print(f"ERROR: {diagnostic(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
