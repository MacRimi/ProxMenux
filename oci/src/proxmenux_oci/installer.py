from __future__ import annotations

import base64
import copy
import io
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from . import host
from . import network as access
from . import password_hash
from .i18n import source_text, translate
from .ui import AnswerError, DialogUI, ReadableTags, TerminalUI, UserCancelled
from .custom_mounts import ask_custom_mounts
from .host_paths import ask_host_path, offer_host_access
from .extra_devices import device_permissions


class InstallError(RuntimeError):
    pass


class PlanError(InstallError):
    """A plan this host cannot carry out that no answer of the wizard caused,
    so asking the last question again does not help."""


DEFAULT_MODE = "default"
ADVANCED_MODE = "advanced"


# Stands for the address of the container in a variable that holds the
# application's own address, until the installation knows it.
CONTAINER_ADDRESS = "@CONTAINER_ADDRESS@"
ADDRESS_SHOWN = "<IP>"


def own_address_value(pattern: str, ipv4: str) -> str:
    """The application's own address for a container with this network: the
    fixed address when it has one, its mark when DHCP is still to give it."""
    if ipv4 in ("dhcp", "host"):
        return pattern
    return pattern.replace(CONTAINER_ADDRESS, ipv4.split("/", 1)[0])


def generated_secret(name: str, generated: dict[str, Any]) -> str:
    """A random secret: hexadecimal, or base64 for an application that wants
    a key of an exact number of bytes in that form."""
    size = int(generated.get("bytes", 16))
    if generated.get("strategy") == "token-hex":
        return secrets.token_hex(size)
    if generated.get("strategy") == "token-base64":
        return base64.b64encode(secrets.token_bytes(size)).decode()
    raise InstallError(f"{name}: {translate('unsupported credential generator')}")


def hashed_password(name: str, spec: dict[str, Any], environment: list[dict[str, Any]]) -> str:
    """The hash of a password set before it, for an application that takes
    only the hash of its login password: the password is the one the
    installation shows. Its own key in the profile keeps it from an engine
    that cannot make it (see catalog_refresh.filter_compatible_recipes)."""
    password = next((item["value"] for item in environment if item["name"] == spec.get("of")), "")
    if not password or spec.get("algorithm") != "argon2id":
        raise InstallError(f"{name}: {translate('unsupported credential generator')}")
    try:
        return password_hash.argon2id(password)
    except RuntimeError as error:
        raise InstallError(f"{name}: {error}") from None


def _example_default(name: str, example: str | None, timezone: str | None = None) -> str | None:
    defaults = {"PUID": "1000", "PGID": "1000", "TZ": timezone or host.timezone()}
    if name in defaults:
        return defaults[name]
    if not example:
        return None
    variable = re.fullmatch(r"\$\{?[A-Za-z_][A-Za-z0-9_]*(?::-(.*?))?\}?", example)
    if variable:
        return variable.group(1)
    return example


# The share of the node's RAM a proposed default may take; the user can still
# set any value, since a Proxmox memory limit reserves nothing.
HOST_MEMORY_SHARE = 0.75


def fit_memory_to_host(memory_mb: int, host_mb: int | None) -> tuple[int, str | None]:
    """The proposed RAM, lowered to what this node can give, with the reason."""
    limit = int(host_mb * HOST_MEMORY_SHARE) // 256 * 256 if host_mb else 0
    if not limit or memory_mb <= limit:
        return memory_mb, None
    fitted = max(512, limit)
    return fitted, translate("This node has {host} MB of RAM, so {fitted} MB are proposed instead of {wanted} MB.").format(
        host=host_mb, fitted=fitted, wanted=memory_mb)


def proportional_cores(cores: int, memory_mb: int, host_cpus: int | None) -> int:
    """One core for every 2 GiB of RAM, between the template's own and 8, and
    never more than the node has."""
    wanted = max(int(cores), min(8, -(-int(memory_mb) // 2048)))
    return max(1, min(wanted, host_cpus)) if host_cpus else wanted


# Below this, an AMD GPU's own memory is the carve-out of an integrated GPU.
INTEGRATED_GPU_VRAM_MB = 4096
# An Intel integrated GPU allocates the model inside the container's memory,
# next to what the CPU keeps of it.
INTEGRATED_GPU_MEMORY_MB = 12288


def context_budget(memory_mb: int, gpu: dict[str, Any] | None) -> int:
    """The memory that holds a model and its context window: the GPU's own,
    the system memory an AMD integrated GPU maps, or the container's."""
    gpu = gpu or {}
    dedicated = int(gpu.get("dedicated_mb") or 0)
    if gpu.get("vendor") == "intel" and not dedicated:
        # Measured: the GPU buffers count in the container, about a third more.
        return int(memory_mb) * 2 // 3
    if gpu.get("vendor") == "amd" and dedicated < INTEGRATED_GPU_VRAM_MB:
        return int(gpu.get("shared_mb") or 0) or int(memory_mb)
    return max(int(memory_mb), dedicated)


# Bytes per value of each context cache type.
CACHE_TYPE_BYTES = {"f32": 4, "f16": 2, "bf16": 2, "q8_0": 1, "q5_1": 0.69, "q5_0": 0.69,
                    "q4_1": 0.56, "q4_0": 0.56, "iq4_nl": 0.56}


def cache_size_factor(variable: str, environment: list[dict[str, Any]]) -> float:
    """How large the context cache is next to the 8-bit one the context
    tables are measured with: 2 uncompressed, 1.5 with only keys compressed."""
    values = {entry["name"]: str(entry.get("value") or "").lower() for entry in environment}
    if variable.startswith("OLLAMA_"):
        keys = vals = values.get("OLLAMA_KV_CACHE_TYPE") or "f16"
    else:
        keys = values.get("LLAMA_ARG_CACHE_TYPE_K") or "f16"
        vals = values.get("LLAMA_ARG_CACHE_TYPE_V") or "f16"
    return (CACHE_TYPE_BYTES.get(keys, 2) + CACHE_TYPE_BYTES.get(vals, 2)) / 2


def value_for_memory(table: Any, memory_mb: int) -> str | None:
    """The value of a variable that depends on the container's RAM, from
    [[minimum MiB, value], ...] in ascending order."""
    if not isinstance(table, list):
        return None
    selected = None
    for row in table:
        if (not isinstance(row, list) or len(row) != 2 or isinstance(row[0], bool)
                or not isinstance(row[0], int) or not isinstance(row[1], str)):
            raise InstallError(translate("Invalid memory-dependent default"))
        if memory_mb >= row[0]:
            selected = row[1]
    return selected


def _compose_example(template: dict[str, Any], name: str) -> str | None:
    """The value the image's own Compose file shows for a variable, as a hint."""
    try:
        import yaml
        compose = yaml.safe_load(template["container_contract"].get("original_compose") or "") or {}
    except Exception:
        return None
    for service in (compose.get("services") or {}).values():
        environment = (service or {}).get("environment") or {}
        if isinstance(environment, list):
            environment = dict(str(entry).split("=", 1) for entry in environment if "=" in str(entry))
        value = environment.get(name) if isinstance(environment, dict) else None
        if value in (None, "") or re.search(r"\$\{?[A-Za-z_]", str(value)):
            continue
        value = " ".join(str(value).split())
        return value if len(value) <= 60 else value[:57] + "..."
    return None


def choose_environment_value(item: dict[str, Any], ui, default: str | None) -> str:
    """Select a declared value using the same menu as the rest of the installer.

    Values are image arguments, not shell commands. Labels can be translated,
    but the value saved in the deployment must remain exactly as declared.
    """
    choices = item["choices"]
    values = [choice["value"] for choice in choices]
    if not values or len(set(values)) != len(values) or any(not value for value in values):
        raise InstallError(f"{item['name']}: invalid or duplicate choices")
    if item.get("sensitive") or item.get("container_address") or item.get("prompt_user") is False:
        raise InstallError(f"{item['name']}: choices require an interactive, non-secret variable")
    if default not in (None, "") and default not in values:
        raise InstallError(f"{item['name']}: default is not among the declared choices")
    label = translate(item["prompt"]) if item.get("prompt") else f"{translate('Value for')} {item['name']}"
    selected = ui.choose(label, [(choice["value"], translate(choice["label"])) for choice in choices],
                         default if default in values else values[0])
    if selected is None:
        raise UserCancelled(label)
    if selected not in values:
        raise InstallError(f"{item['name']}: selected value is not among the declared choices")
    return selected


def _image_documentation(template: dict[str, Any]) -> str | None:
    ui = template.get("catalog_ui", {})
    return next((ui[key] for key in ("documentation", "repository", "website")
                 if str(ui.get(key) or "").startswith(("http://", "https://"))), None)


def ups_device_request(item: dict[str, Any], advanced: bool) -> dict[str, Any]:
    """The UPS proposed is the one the host sees on USB: its bus node changes
    with the port and the order of connection. Without one, only the advanced
    installation goes on, to type the node by hand."""
    found = [row["path"] for row in host.usb_devices() if row["kind"] == "UPS"]
    if found:
        return {**item, "host_path_default": found[0]}
    if not advanced:
        raise UserCancelled(translate("No UPS was found on a USB port of this host. "
                                      "Connect it and start the installation again."))
    return item


def default_serial_paths(item: dict[str, Any], ui, attached=()) -> list[str]:
    """The node of a serial or user-chosen device in a default installation:
    the declared one when this host has it, otherwise the only USB serial
    adapter connected that no guest and no other device of this plan uses,
    once the user accepts it. Without one, a device the application can run
    without is left out with a notice; a required one stops the plan."""
    path = str(item.get("host_path_default") or "")
    if path and os.path.exists(path):
        return [path]
    from .extra_devices import usb_passthrough
    found = [row for row in host.usb_devices() if row["path"].startswith("/dev/tty") and row["path"] not in attached]
    missing = f"{translate('The USB device is not connected')}: {path or item['id']}"
    if len(found) == 1 and not usb_passthrough().guests_using(found[0]["path"]):
        adapter = found[0]
        if ui.confirm(f"{missing}\n\n{translate('Use this USB serial adapter instead?')}\n"
                      f"{adapter['name']} · {adapter['path']}", False):
            return [adapter["path"]]
    if item.get("required_for_runtime"):
        raise PlanError(missing)
    ui.message(f"{missing}\n\n{translate('The application is installed without it; it can be added later with Modify.')}")
    return []


def _nut_config():
    from .extra_devices import usb_passthrough
    usb_passthrough()
    import oci_nut_config
    return oci_nut_config


def ups_paths(item: dict[str, Any], advanced: bool, ui, attached) -> list[str]:
    """The UPS the NUT server watches: every UPS the host has on USB, and in
    the advanced installation the ones chosen among them."""
    found = [row for row in host.usb_devices() if row["kind"] == "UPS" and row["path"] not in attached]
    if not advanced:
        return [row["path"] for row in found] or [item["host_path_default"]]
    if len(found) > 1:
        chosen = ui.checklist(translate("UPS monitored by the NUT server"),
                              [(row["path"], row["name"]) for row in found], [row["path"] for row in found])
        if not chosen:
            raise AnswerError(translate("Choose at least one UPS"))
        return list(chosen)
    from .extra_devices import choose_usb_device
    return [choose_usb_device(ui, translate(item["path_prompt"]), item.get("host_path_default") or None, attached)]


def ups_driver(device: dict[str, Any], advanced: bool, ui) -> str:
    """The NUT driver of a UPS: the one its vendor needs, or in the advanced
    installation the one chosen."""
    nut = _nut_config()
    proposed = nut.driver_for(device["usb"])
    if not advanced:
        return proposed
    options = [(driver, driver) for driver in (proposed, *[d for d in nut.KNOWN_DRIVERS if d != proposed])]
    chosen = ui.choose(f"{translate('NUT driver for the UPS')} {device['usb']['vendor']}:{device['usb']['product']}",
                       options, proposed)
    if chosen is None:
        raise UserCancelled(translate("Device configuration cancelled"))
    return chosen


def ups_environment(devices: list[dict[str, Any]], environment: list[dict[str, Any]], ui) -> list[dict[str, Any]]:
    """The DRIVER variable shows the driver of the first UPS, and two UPS that
    NUT could not tell apart are said before installing."""
    nut = _nut_config()
    ups = nut.ups_devices({"devices": devices})
    if not ups:
        return environment
    for first, second in nut.ambiguous(ups):
        ui.message(translate("Two UPS of the same model without a serial number of their own are on USB ports "
                             "with the same number, so NUT could swap them. Connect one of them to a port "
                             "with another number.") + f"\n\n{first['usb']['port']} · {second['usb']['port']}")
    driver = ups[0].get("nut_driver") or nut.driver_for(ups[0]["usb"])
    return [*[entry for entry in environment if entry["name"] != "DRIVER"],
            {"name": "DRIVER", "value": driver, "sensitive": False}]


def external_services_notice(template: dict[str, Any]) -> str | None:
    """What an application needs already running on the network, as a database
    of its own. Said before its installation asks how to reach it, so it can be
    left for when that is ready."""
    services = template.get("proxmox", {}).get("installer_profile", {}).get("external_services") or []
    if not services:
        return None
    lines = [f"{source_text(template['catalog_ui']['title'])} {translate('needs these external services, already running:')} {', '.join(services)}",
             translate("ProxMenux does not install them. The installation asks how to connect to them.")]
    documentation = _image_documentation(template)
    if documentation:
        lines.append(f"{translate('They are described in the image documentation:')} {documentation}")
    return "\n\n".join(lines)


HOSTNAME_LABEL = r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"


def checked_vmid(text: Any) -> int | None:
    """A VMID typed in the wizard: free on every node, VMs included, and not
    held by a record of the OCI registry. None for the next free one."""
    text = str(text or "").strip()
    if not text:
        return None
    import oci_instances
    import oci_stack_vmids
    try:
        vmid = oci_stack_vmids.vmid(text)
    except ValueError as error:
        raise AnswerError(str(error)) from None
    if oci_instances.guest_exists(vmid):
        raise AnswerError(f"{translate('This VMID is already in use in the cluster.')} {vmid}")
    if vmid in oci_instances.held_vmids(oci_instances.ROOT):
        raise AnswerError(f"VMID {vmid} {translate('belongs to another OCI installation')}")
    return vmid


def checked_hostname(value: Any) -> str:
    """A hostname Proxmox accepts: RFC 1123 labels, optionally joined by dots."""
    value = str(value or "").strip()
    if len(value) > 253 or not re.fullmatch(rf"({HOSTNAME_LABEL}\.)*{HOSTNAME_LABEL}", value):
        raise AnswerError(f"{translate('Invalid hostname (letters, digits and hyphens; each part up to 63 characters, not starting or ending with a hyphen):')} {value}")
    return value


def ask_whole_number(ui, prompt: str, default: Any, minimum: int, maximum: int | None = None) -> int:
    """A whole number checked as soon as it is answered, so a value out of
    range asks that same question again."""
    value = int(ui.ask(prompt, str(default)))
    if value < minimum or (maximum is not None and value > maximum):
        limits = f"{minimum}-{maximum}" if maximum is not None else f"{translate('minimum')} {minimum}"
        raise AnswerError(f"{prompt}: {limits}")
    return value


def _hostname_default(value: str) -> str:
    hostname = re.sub(r"[^a-z0-9-]+", "-", value.casefold()).strip("-")[:63].rstrip("-")
    return hostname or "oci-app"


def _cpu_units_default(cpu_shares: int) -> int:
    # Docker uses 1024 and modern Proxmox uses 100 as their neutral relative weight.
    return max(8, min(10000, round(cpu_shares * 100 / 1024)))


def _is_system_bind(item: dict[str, Any]) -> bool:
    target = item["container_path"]
    source = str(item.get("compose_source_example") or "")
    exact_system_files = {"/etc/localtime", "/etc/timezone", "/etc/hosts", "/etc/resolv.conf"}
    system_prefixes = ("/dev/", "/proc/", "/sys/", "/run/", "/var/run/")
    return target in exact_system_files or target.startswith(system_prefixes) or source.startswith(system_prefixes)


def _shared_host_path_default(template: dict[str, Any], item: dict[str, Any], root: str | None = None) -> str:
    if _is_system_bind(item):
        return str(item.get("compose_source_example") or item["container_path"])
    volume_name = re.sub(r"[^a-z0-9]+", "-", item["container_path"].casefold()).strip("-")
    return f"{root or _shared_app_root(template)}/{volume_name or 'data'}"


def _shared_app_root(template: dict[str, Any]) -> str:
    app_id = template["id"].removeprefix("image-")
    app_id = app_id.removeprefix("linuxserver-")
    return f"{host.SHARED_ROOT}/{app_id}"


def _free_shared_app_root(template: dict[str, Any], hostname: str) -> str:
    """The directory below which the host directories of a new installation
    are proposed: the one of the application, unless another container
    already mounts it or something inside it, as a second installation of the
    same application does. One mounting a directory above it, as a file
    share of the shared root, does not count."""
    base = _shared_app_root(template)
    if not host.host_bind_users(base, within=True):
        return base
    name = _hostname_default(hostname)
    candidates = ([f"{base}-{name}"] if not base.endswith(f"/{name}") else []) + [f"{base}-{n}" for n in range(2, 100)]
    return next((path for path in candidates
                 if not host.host_bind_users(path, within=True) and not os.path.exists(path)), base)


def _ask_size(ui, container_path: str, default: int) -> int:
    """Size in whole GB of a container volume."""
    while True:
        answer = str(ui.ask(f"{translate('Size in GB of')} {container_path}", str(default))).strip()
        if answer.isdigit() and int(answer) >= 1:
            return int(answer)
        ui.message(f"{translate('Enter the size in whole GB, for example')} {default}.")


def ask_storage(ui, text: str, content: str, default: str, mode: str = ADVANCED_MODE) -> str:
    """A storage of this node that accepts `content`, picked from a list unless
    it is the only one; in default mode the preferred one when it exists,
    otherwise the one with most free space."""
    if mode == DEFAULT_MODE:
        return host.default_storage(content, default)
    rows = host.storages(content)
    if not rows:
        return ui.ask(text, default)
    if len(rows) == 1:
        return rows[0]["storage"]
    options = [(row["storage"], f"{row.get('type', '')}  {host.gib(row.get('avail'))} GB {translate('free')}")
               for row in rows]
    names = [name for name, _ in options]
    selected = ui.choose(text, ReadableTags(options), default if default in names else names[0])
    if selected is None:
        raise UserCancelled(text)
    return selected


def essential_ui(ui):
    """The interface for what every installation decides — its storage, its
    address and how it starts — which a default installation asks as well."""
    return getattr(ui, "real", None) or ui


def _answers_from_recipe(ui) -> bool:
    """Whether this container is being planned as a member of a stack, which
    has already asked what the user decides."""
    from .stack import DefaultsUI
    return isinstance(ui, DefaultsUI)


SHARED_DIRECTORY_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def ask_shared_directories(ui, template: dict[str, Any], mounts: list[dict[str, Any]], storage: str,
                           advanced: bool, optional: bool = False, unprivileged: bool = True) -> list[dict[str, Any]]:
    """The directories an application exists to share. Its profile declares one
    container directory, and each directory the user names is mounted below
    it, on a container volume or from a directory of the host. A new
    installation asks for the first one and then for more until the user says
    no; `optional` is for an installed application, which may add none."""
    profile = template["proxmox"]["installer_profile"]
    declared = profile["shared_directories"]
    root = declared["container_root"].rstrip("/")
    reserved = set(declared.get("reserved_names", []))
    taken = {mount["container_path"] for mount in mounts}
    app_id = template["id"].removeprefix("image-")
    labels = [("managed-volume", translate("Container volume (included in backups)")),
              ("host-bind", translate("Host directory (not included in Proxmox backups)"))]
    added: list[dict[str, Any]] = []
    if optional and not ui.confirm(translate("Add a directory to share"), False):
        return added
    while True:
        name = str(ui.ask(translate("Name of the directory to share (lowercase letters, digits, - or _)"))).strip()
        target = f"{root}/{name}"
        if not SHARED_DIRECTORY_NAME.fullmatch(name) or name in reserved:
            raise AnswerError(translate("The name must start with a lowercase letter and use only lowercase "
                                        "letters, digits, - or _"))
        if target in taken:
            raise AnswerError(f"{translate('This directory is already shared:')} {target}")
        location = ui.choose(f"{translate('Where to store')} {target}", labels, "managed-volume")
        if location is None:
            raise UserCancelled(translate("Volume configuration cancelled"))
        mount = {"type": location, "container_path": target, "custom": True, "source": storage,
                 "size_gb": None, "backup": location == "managed-volume", "read_only": False,
                 "create_if_missing": location == "host-bind"}
        if location == "managed-volume":
            if advanced:
                mount["source"] = ask_storage(ui, f"{translate('Storage for')} {target}", "rootdir", storage)
            mount["size_gb"] = _ask_size(ui, target, int(declared.get("default_size_gb", 32)))
            # The application writes to it as its own user, not as root, and
            # its group writes too: what is created inside keeps that group.
            preparation = {"container_path": target, "remove_lost_found": True,
                           "owner_strategy": "mapped-application-user", "mode": "2775",
                           "only_when_mount_type": "managed-volume"}
            if preparation not in profile.setdefault("volume_preparations", []):
                profile["volume_preparations"].append(preparation)
        else:
            # Whether the application can write to a directory that is already
            # there is asked once its identity is known (offer_host_access).
            mount["source"] = ask_host_path(ui, f"{translate('Host path for')} {target}",
                                            f"{host.SHARED_ROOT}/{app_id}/{name}")
        from .custom_mounts import validate_mount
        mount["container_path"] = validate_mount(mount, [*mounts, *added])
        added.append(mount)
        taken.add(target)
        if not ui.confirm(translate("Add another directory to share?"), False):
            return added


def _review_existing_data(ui, template: dict[str, Any], profile: dict[str, Any],
                          mounts: list[dict[str, Any]]) -> bool:
    """A writable host directory that already holds data, in an installation
    that generates passwords or keys: the data may need the values it was
    written with. True when the user enters them instead of generating them."""
    generated = profile.get("generated_sensitive_environment") or {}
    names = [item["name"] for item in template["container_contract"]["environment"]
             if item.get("sensitive") and item["name"] in generated]
    if not names or _answers_from_recipe(ui):
        return False
    from .host_paths import system_path
    title = source_text(template["catalog_ui"]["title"]) or template["id"].removeprefix("image-")
    while True:
        filled = [mount for mount in mounts if mount["type"] == "host-bind" and not mount.get("read_only")
                  and not system_path(str(mount["source"])) and host.holds_entries(str(mount["source"]))]
        if not filled:
            return False
        text = translate("These host directories already hold data: {paths}\n\nThe installation generates new "
                         "values for {names}. If {app} saved the earlier ones with its data, such as an "
                         "encryption key or a database password, it may not open that data with new ones.").format(
            paths=", ".join(mount["source"] for mount in filled), names=", ".join(names), app=title)
        choice = ui.choose(text, [("previous", translate("Enter the previous values")),
                                  ("another", translate("Choose other host directories")),
                                  ("continue", translate("Continue with new values"))], "previous")
        if choice is None:
            raise UserCancelled(translate("Volume configuration cancelled"))
        if choice != "another":
            return choice == "previous"
        for mount in filled:
            mount["source"] = ask_host_path(ui, f"{translate('Host path for')} {mount['container_path']}",
                                            mount["source"])


def ask_application_extra_paths(ui, existing: list[str], storage: str) -> list[dict[str, Any]]:
    """Extra paths for the application container of a multi-container
    application. An advanced installation asks them; a default one does not."""
    if _answers_from_recipe(ui):
        return []
    planned = [{"type": "managed-volume", "container_path": path} for path in existing]
    return [mount for mount in ask_custom_mounts(ui, planned, storage) if mount.get("custom")]


def ask_application_extra_devices(ui, kinds: tuple[str, ...] = ("gpu", "usb")) -> list[dict[str, Any]]:
    """USB, serial or GPU nodes for the application container of a
    multi-container application; asked in an advanced installation only."""
    if _answers_from_recipe(ui):
        return []
    from .extra_devices import ask_extra_devices, by_identity
    try:
        return [by_identity(device) for device in ask_extra_devices(ui, [], True, kinds=kinds)]
    except ValueError as error:
        raise InstallError(str(error)) from None


def ask_application_resources(ui, cores: int, memory_mb: int, swap_mb: int) -> dict[str, int]:
    """CPU and memory of the application container of a multi-container
    application. An advanced installation asks them; a default one does not."""
    if not _answers_from_recipe(ui):
        cores = ask_whole_number(ui, translate("CPU cores"), cores, 1)
        memory_mb = ask_whole_number(ui, translate("Memory in MB"), memory_mb, 256)
    if cores < 1 or memory_mb < 256:
        raise InstallError(translate("Invalid resources"))
    return {"cores": cores, "memory_mb": memory_mb, "swap_mb": swap_mb}


def ask_default_storage(ui, preferred: str) -> str | None:
    """In a default installation, the one storage that holds the containers and
    their data; None in an advanced one, which asks each storage separately."""
    real = getattr(ui, "real", None)
    if real is None:
        return None
    return ask_storage(real, translate("Storage for the containers and their data"), "rootdir", preferred)


def ask_bridge(ui, text: str, default: str, mode: str = ADVANCED_MODE) -> str:
    if mode == DEFAULT_MODE:
        return host.default_bridge(default)
    rows = host.bridges()
    if not rows:
        return ui.ask(text, default)
    options = [(row["iface"], row.get("cidr") or (row.get("comments") or "").strip() or "-") for row in rows]
    names = [name for name, _ in options]
    selected = ui.choose(text, ReadableTags(options), default if default in names else names[0])
    if selected is None:
        raise UserCancelled(text)
    return selected


def host_monitor_firewall_plan(template: dict[str, Any], bridge: str) -> dict[str, Any] | None:
    """Build the narrow firewall change a host-monitor profile explicitly declares.

    Profiles without this opt-in declaration never propose a host firewall
    change.  The source network comes from the selected Proxmox bridge, not
    from a catalog constant or the address of a particular test lab.
    """
    profile = template.get("proxmox", {}).get("installer_profile", {})
    declared = profile.get("host_monitor_firewall")
    if declared is None:
        return None
    if not isinstance(declared, dict) or declared.get("protocol") != "tcp":
        raise InstallError(translate("The host-monitor firewall declaration is invalid"))
    port = declared.get("web_port")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise InstallError(translate("The host-monitor firewall port is invalid"))
    subnet = host.ipv4_subnet(bridge)
    if not subnet:
        raise InstallError(translate("The selected bridge has no IPv4 subnet for the host-monitor firewall"))
    return {"bridge": bridge, "source": subnet, "protocol": "tcp", "port": port,
            "confirmed": True}


def confirm_host_monitor_firewall(ui, template: dict[str, Any], bridge: str) -> dict[str, Any] | None:
    """Ask separately before allowing a narrowly-scoped host firewall rule."""
    plan = host_monitor_firewall_plan(template, bridge)
    if plan is None:
        return None
    summary = translate("The host-monitor web interface uses the host network.")
    question = translate("Allow TCP port {port} from {subnet} through the host firewall? Existing firewall rules are not changed.").format(
        port=plan["port"], subnet=plan["source"]
    )
    if ui.confirm(f"{summary}\n\n{translate('Selected bridge:')} {plan['bridge']}\n"
                  f"{translate('Allowed source subnet:')} {plan['source']}\n"
                  f"{translate('Allowed web port:')} TCP {plan['port']}\n\n{question}", False):
        return plan
    return None


def _confirm_warning(ui, warning: str | None, fallback: str, question: str) -> bool:
    return ui.confirm(f"{translate(warning) if warning else translate(fallback)}\n\n{translate(question)}", False)


def build_deployment(
    template: dict[str, Any],
    ui: TerminalUI | DialogUI | None = None,
    mode: str = ADVANCED_MODE,
    *, queue_resources: dict[str, int] | None = None,
) -> dict[str, Any]:
    ui = ui or TerminalUI()
    if template.get('proxmox', {}).get('installer_profile', {}).get('stack_driver') == 'arr-suite':
        from .arr_suite import build_suite
        return build_suite(template, ui, mode)
    if template.get('proxmox', {}).get('installer_profile', {}).get('stack_driver') == 'generic-multi-lxc-stack':
        from .stack import build_stack
        return build_stack(template, ui, mode)
    if mode == DEFAULT_MODE and template.get('id') in {
        'image-immich', 'image-nextcloud-stack', 'image-paperless-ngx', 'image-tandoor'
    }:
        from .stack import DefaultsUI
        ui = DefaultsUI(ui)
    if template.get("id") == "image-immich":
        return _build_immich_deployment(template, ui, mode)
    if template.get("id") == "image-nextcloud-stack":
        return _build_nextcloud_stack_deployment(template, ui, mode)
    if template.get("id") == "image-paperless-ngx":
        return _build_paperless_stack_deployment(template, ui, mode)
    if template.get("id") == "image-tandoor":
        return _build_tandoor_stack_deployment(template, ui, mode)
    if template.get("id") == "image-rclone":
        return _build_rclone_deployment(template, ui)
    advanced = mode != DEFAULT_MODE
    defaults = template["proxmox"]["defaults"]
    # An application published as several images asks which one in every
    # mode; the GPU profiles are the ones that image supports.
    from . import image_choice
    image_choice.ask(template, ui)
    installer_profile = image_choice.restrict(template["proxmox"].get("installer_profile", {}), template)
    # An application that only runs on a GPU says so before any other question.
    if missing_gpu := unmet_gpu_requirement(installer_profile):
        raise InstallError(missing_gpu)
    security_profile = template["proxmox"].get("security_profile", {})
    host_monitor = installer_profile.get("host_monitor")
    monitor_scope = "host" if host_monitor else None
    if host_monitor:
        expected = {"image-glances": "glances", "image-netdata": "netdata"}
        if host_monitor != expected.get(template.get("id")):
            raise InstallError(translate("Unrecognized host monitor profile"))
        fallback = host_monitor == "glances" and installer_profile.get("host_monitor_optional", False)
        alternative = ("\n\n" + translate("If you answer No, Glances is installed without privileges and "
                                          "monitors ONLY its own LXC, not Proxmox.") if fallback else "")
        if not ui.confirm(translate("This monitor uses a privileged LXC, shares processes and network with "
                                    "Proxmox and disables AppArmor in the CT. It uses the IP address and "
                                    "firewall of the host. A compromised image could affect the host; do not "
                                    "expose its web UI to the Internet.")
                          + alternative + "\n\n" + translate("Accept this host monitoring profile?"), False):
            if not fallback:
                raise UserCancelled(translate("Host monitoring declined"))
            host_monitor = None
            monitor_scope = "container"
            defaults = {**defaults, "unprivileged": True}
            security_profile = {}
            installer_profile = {**installer_profile, "security": {},
                                 "host_monitor": None, "host_monitor_mounts": []}
    if installer_profile.get("haos_healthcheck"):
        if not ui.confirm(translate("HAOS One is a community image that runs Docker inside the container. The "
                                    "LXC stays unprivileged, but the inner AppArmor profiles may not be "
                                    "available. The first start downloads Home Assistant Core and its add-ons. "
                                    "If the check fails, the CT and /mnt/data are kept for diagnosis.")
                          + "\n\n" + translate("Continue with the experimental HAOS One profile?"), False):
            raise UserCancelled(translate("HAOS One profile declined"))
    unprivileged = False if host_monitor else bool(defaults.get("unprivileged", True))
    privileged_acknowledged = bool(host_monitor)
    security_relaxation_acknowledged = bool(host_monitor)
    if security_profile.get("requires_host_pid_namespace") and not host_monitor:
        raise InstallError(translate("This template requests the host PID namespace, which has no validated "
                                     "safe LXC translation yet"))
    if security_profile.get("optional_privileged_lxc") and not host_monitor:
        if _confirm_warning(ui, security_profile.get("warning"),
                            "The source Compose requests privileged mode as a compatibility option.",
                            "Use the optional privileged mode requested by the source Compose?"):
            unprivileged = False
            privileged_acknowledged = True
    if security_profile.get("requires_privileged_lxc") and not host_monitor:
        if not _confirm_warning(ui, security_profile.get("warning"),
                                "This image requests a configuration with less isolation from the host.",
                                "Create this LXC in privileged mode?"):
            raise UserCancelled(translate("Privileged installation declined"))
        unprivileged = False
        privileged_acknowledged = True
    if security_profile.get("requires_relaxed_confinement") and not host_monitor:
        if not _confirm_warning(ui, security_profile.get("warning"),
                                "This image needs to reduce the AppArmor or seccomp confinement.",
                                "Apply this required security relaxation?"):
            raise UserCancelled(translate("Security relaxation declined"))
        security_relaxation_acknowledged = True

    selected_security_options = dict(
        installer_profile.get("security", {}).get("options", {})
    )
    for item in installer_profile.get("security", {}).get("optional_relaxations", []):
        enabled = (ui.confirm(translate(item["enable_prompt"]), item.get("enabled_default", False))
                   if advanced else item.get("enabled_default", False))
        if enabled:
            selected_security_options.update(item.get("options", {}))
            security_relaxation_acknowledged = True
            if item.get("privileged"):
                unprivileged = False
                privileged_acknowledged = True
    runtime_profile = installer_profile.get("runtime", {})
    hostname_default = _hostname_default(runtime_profile.get("hostname")
                                         or template["container_contract"]["container_name"])
    cpu_shares = installer_profile.get("resources", {}).get("cpu_shares")
    memory_default, memory_note = fit_memory_to_host(
        int(installer_profile.get('resources', {}).get('memory_default_mb', defaults['memory_mb'])),
        host.memory_total_mb())
    # Apply validated queue answers before deriving tmpfs and environment
    # defaults from RAM, just as the interactive wizard does.
    cores_default = proportional_cores(int(defaults["cores"]), memory_default, host.cpu_count())
    if queue_resources:
        memory_default = queue_resources.get("memory_mb", memory_default)
        cores_default = queue_resources.get("cores", cores_default)
    if memory_note and not _answers_from_recipe(ui):
        ui.info(memory_note)
    mac_address = installer_profile.get("network", {}).get("mac_address")
    timezone = host.timezone()
    # A default installation still asks its storage, its address and how it
    # starts, unless a stack is planning this container and asked them itself.
    silent = not advanced and _answers_from_recipe(ui)
    if advanced:
        vmid = checked_vmid(ui.ask(translate("VMID (empty = next free)"), "", required=False))
        hostname = checked_hostname(ui.ask(translate("Hostname"), hostname_default))
        cores = ask_whole_number(ui, translate("CPU cores"), cores_default, 1, host.cpu_count())
        cpu_units = (int(ui.ask(translate("Relative CPU priority (cpuunits)"),
                                str(_cpu_units_default(int(cpu_shares)))))
                     if cpu_shares is not None else None)
        memory = ask_whole_number(ui, translate("Memory in MB"), memory_default, 16)
        swap = ask_whole_number(ui, translate("Swap in MB"), defaults["swap_mb"], 0)
        rootfs_storage = ask_storage(ui, translate("Storage for rootfs"), "rootdir", defaults["rootfs_storage"])
        rootfs_size = ask_whole_number(ui, translate("Rootfs size in GB"), defaults["rootfs_size_gb"], 1)
        template_storage = ask_storage(ui, translate("Storage for the OCI image cache"), "vztmpl",
                                       defaults["template_storage"])
        # Each container volume asks for its own storage; this is the first one proposed.
        volume_storage = rootfs_storage
    else:
        vmid = None
        hostname = hostname_default
        if silent:
            rootfs_storage = ask_storage(ui, "", "rootdir", defaults["rootfs_storage"], DEFAULT_MODE)
            volume_storage = ask_storage(ui, "", "rootdir", defaults["volume_storage"], DEFAULT_MODE)
        else:
            # One storage for the container and its data; the advanced
            # installation is where each one is chosen separately.
            rootfs_storage = ask_storage(ui, translate("Storage for the container and its data"), "rootdir",
                                         defaults["rootfs_storage"])
            volume_storage = rootfs_storage
        template_storage = ask_storage(ui, "", "vztmpl", defaults["template_storage"], DEFAULT_MODE)
        rootfs_size = int(defaults["rootfs_size_gb"])
        cores = cores_default
        cpu_units = _cpu_units_default(int(cpu_shares)) if cpu_shares is not None else None
        memory = int(memory_default)
        swap = int(defaults["swap_mb"])

    mounts: list[dict[str, Any]] = []
    shared_root: str | None = None
    host_bind_policies = installer_profile.get("host_bind_policies", {})
    required_host_path_prompts = set(installer_profile.get("required_host_path_prompts", []))
    labels = {"managed-volume": translate("Container volume (included in backups)"),
              "host-bind": translate("Host directory (not included in Proxmox backups)"),
              "skip": translate("Do not mount")}
    for item in template["container_contract"]["volumes"]:
        choices = item["installation_choice"]
        # A path that holds content of the user accepts a container volume or a
        # host directory, and that decision is the user's in both modes; a path
        # with a single option is never offered as a choice.
        offered = list(choices)
        chosen = advanced or {"managed-volume", "host-bind"} <= set(choices)
        if chosen and len(offered) > 1:
            # The answer is the user's; the choice of the oci-compose is proposed.
            proposed = item["default"]
            volume_mode = ui.choose(f"{translate('Where to store')} {item['container_path']}",
                                    [(choice, labels[choice]) for choice in offered], proposed)
            if volume_mode is None:
                raise UserCancelled(translate("Volume configuration cancelled"))
        else:
            volume_mode = item["default"]
        if volume_mode == "skip":
            continue
        if volume_mode == "managed-volume":
            size = item["managed_volume"]["default_size_gb"]
            if advanced:
                volume_storage = ask_storage(ui, f"{translate('Storage for')} {item['container_path']}",
                                             "rootdir", volume_storage)
            # Whoever chooses a container volume also chooses how big it is.
            if advanced or chosen:
                size = _ask_size(ui, item["container_path"], size)
            source = volume_storage
            backup = item["managed_volume"]["backup"]
        else:
            if shared_root is None and not _is_system_bind(item):
                # A second installation of the application gets directories
                # of its own instead of those the first one writes to.
                shared_root = (_shared_app_root(template) if _answers_from_recipe(ui)
                               else _free_shared_app_root(template, hostname))
            source = _shared_host_path_default(template, item, shared_root)
            # A directory that is not offered is still asked when it would land
            # below a mount point that is not mounted now.
            prompted = (chosen or item["container_path"] in required_host_path_prompts
                        or (not _answers_from_recipe(ui) and host.unmounted_mountpoint(source) is not None))
            if prompted and not _is_system_bind(item):
                source = ask_host_path(ui, f"{translate('Host path for')} {item['container_path']}", source,
                                       alternative=source)
            size = None
            backup = False
        policy = host_bind_policies.get(item["container_path"], {})
        mounts.append(
            {
                "type": volume_mode,
                "container_path": item["container_path"],
                "source": source,
                "size_gb": size,
                "backup": backup,
                # Read-only is for a host directory that already holds the
                # content. A container volume starts empty, and read-only
                # nothing could ever be put in it.
                "read_only": item["read_only"] and volume_mode != "managed-volume",
                "create_if_missing": bool(
                    policy.get("create_if_missing", not _is_system_bind(item))
                ),
            }
        )

    if installer_profile.get("shared_directories"):
        mounts += ask_shared_directories(ui, template, mounts, volume_storage, advanced,
                                         unprivileged=unprivileged)

    if advanced:
        mounts = ask_custom_mounts(ui, mounts, volume_storage)

    if host_monitor:
        for item in installer_profile.get("host_monitor_mounts", []):
            mounts.append({"type": "host-bind", "container_path": item["target"],
                           "source": item["source"], "size_gb": None, "backup": False,
                           "read_only": True, "create_if_missing": False})
    previous_secrets = _review_existing_data(ui, template, installer_profile, mounts)

    tmpfs_mounts: list[dict[str, Any]] = []
    for item in installer_profile.get("tmpfs_mounts", []):
        size_mb = max(1, memory // 2) if item.get("size_from_memory") else int(item["default_size_mb"])
        if advanced and item.get("prompt_size", True):
            size_prompt = (translate(item["size_prompt"]) if item.get("size_prompt")
                           else f"{translate('tmpfs size in MB for')} {item['container_path']}")
            size_mb = int(ui.ask(size_prompt, str(size_mb)))
        if size_mb < int(item.get("minimum_size_mb", 1)):
            raise InstallError(f"{translate('tmpfs size too small for')} {item['container_path']}")
        tmpfs_mounts.append(
            {
                "container_path": item["container_path"],
                "size_mb": size_mb,
                "mount_options": item.get("mount_options", ["rw", "nosuid", "nodev"]),
                **({"owner_strategy": item["owner_strategy"]} if item.get("owner_strategy") else {}),
                **({"mode": item["mode"]} if item.get("mode") is not None else {}),
                **({"uid": item["uid"]} if item.get("uid") is not None else {}),
                **({"gid": item["gid"]} if item.get("gid") is not None else {}),
            }
        )
        if item.get("owner_strategy") == "mapped-application-user":
            for key in ("uid", "gid"):
                if key not in tmpfs_mounts[-1] and installer_profile.get("volume_owner", {}).get(key) is not None:
                    tmpfs_mounts[-1][key] = installer_profile["volume_owner"][key]

    vlan_tag = None
    if advanced:
        bridge = ask_bridge(ui, translate("Network bridge"), defaults["bridge"])
        if mac_address:
            mac_address = ui.ask(translate("MAC address"), mac_address)
        if host_monitor:
            ipv4, gateway = "host", None
        else:
            ipv4, gateway = access.ask_ipv4(ui, bridge)
            vlan_tag = access.ask_vlan_tag(ui)
    else:
        bridge = ask_bridge(ui, "", defaults["bridge"], DEFAULT_MODE)
        if host_monitor:
            ipv4, gateway = "host", None
        elif silent:
            ipv4, gateway = defaults["ipv4"], None
        else:
            ipv4, gateway = access.ask_ipv4(ui, bridge)

    host_firewall = confirm_host_monitor_firewall(ui, template, bridge) if host_monitor else None

    environment: list[dict[str, str]] = []
    memory_dependent: list[tuple[dict[str, Any], str, str | None]] = []
    choice_defaults: dict[str, str] = {}
    optional_explained = False
    for environment_index, item in enumerate(template["container_contract"]["environment"]):
        name = item["name"]
        if item.get("prompt"):
            label = translate(item["prompt"])
        elif item["sensitive"]:
            label = f"{translate('Password or secret')} ({name})"
        else:
            label = f"{translate('Value for')} {name}"
        default = _example_default(name, choice_defaults.get(name, item["example"]), timezone)
        # A setting that grows with the memory the model will use, such as its
        # context window, is decided once the GPU is chosen.
        if item.get("default_by_memory_mb"):
            memory_dependent.append((item, label, default))
            continue
        generated = installer_profile.get("generated_sensitive_environment", {}).get(name)
        hashed = installer_profile.get("generated_password_hashes", {}).get(name)
        if hashed:
            environment.append({"name": name, "value": hashed_password(name, hashed, environment),
                                "sensitive": True})
            continue
        if "choices" in item:
            value = choose_environment_value(item, ui, default)
            selected_choice = next(choice for choice in item["choices"] if choice["value"] == value)
            suggested = selected_choice.get("environment_defaults", {})
            subsequent = {entry["name"]: entry for entry in template["container_contract"]["environment"][
                environment_index + 1:]}
            for target, example in suggested.items():
                entry = subsequent.get(target)
                if (entry is None or entry.get("sensitive") or entry.get("container_address")
                        or entry.get("prompt_user") is False or "choices" in entry or not isinstance(example, str)):
                    raise InstallError(f"{name}: invalid choice default for {target}")
            choice_defaults.update(suggested)
            environment.append({"name": name, "value": value, "sensitive": False})
            continue
        if item.get("container_address"):
            # The address of the container is known or will be: nothing to ask.
            # The advanced installation shows it, for a name or a proxy in front.
            value = own_address_value(item["container_address"], ipv4)
            if advanced:
                shown = ui.ask(label, value.replace(CONTAINER_ADDRESS, ADDRESS_SHOWN), required=True)
                value = shown.replace(ADDRESS_SHOWN, CONTAINER_ADDRESS)
            entry = {"name": name, "value": value, "sensitive": False}
            # What the value is built from, so it follows a new fixed address
            # of the container. DHCP gives the address at the end of the
            # installation, which records it then.
            if (CONTAINER_ADDRESS in item["container_address"] and CONTAINER_ADDRESS not in value
                    and value == own_address_value(item["container_address"], ipv4)):
                entry.update(address_template=item["container_address"], address=ipv4.split("/", 1)[0])
            environment.append(entry)
            continue
        if item.get("prompt_user", True) is False:
            if default in (None, "") and item["required"]:
                raise InstallError(f"{name}: {translate('no declarative value')}")
            if default not in (None, "") or item["required"]:
                environment.append({"name": name, "value": default or "", "sensitive": item["sensitive"]})
            continue
        required = item["required"]
        if item.get("enable_prompt"):
            if not ui.confirm(translate(item["enable_prompt"]), False):
                continue
            required = True
        elif not required:
            # The image keeps its own default for every optional setting.
            if not advanced:
                continue
            if default in (None, ""):
                question = f"{translate('Configure the optional variable')} {name}?"
                if item.get("prompt"):
                    question = f"{translate(item['prompt'])}\n\n{question}"
                example = _compose_example(template, name)
                if example:
                    question += f"\n\n{translate('Example value:')} {example}"
                if not optional_explained:
                    # Said once, with the first optional variable.
                    notice = translate("If you do not know what a variable does, answer No: the image keeps "
                                       "its own value.")
                    documentation = _image_documentation(template)
                    if documentation:
                        notice += f"\n{translate('The image documentation describes them:')} {documentation}"
                    question = f"{notice}\n\n{question}"
                    optional_explained = True
                if not ui.confirm(question, False):
                    continue
        if item["sensitive"]:
            if generated and (not advanced or not generated.get("prompt", True)) and not previous_secrets:
                value = ""
            else:
                prompt = f"{label} ({translate('empty = generate')})" if generated else label
                ask = ui.password if item.get("mask_input", True) else ui.ask
                value = ask(prompt, required=required and not generated)
            if not value and generated:
                value = generated_secret(name, generated)
            if not value and required:
                raise InstallError(f"{name}: {translate('a value is required')}")
            minimum = installer_profile.get("minimum_secret_length", {}).get(name)
            if minimum and len(value) < int(minimum):
                raise InstallError(f"{name}: {translate('the minimum number of characters is')} {minimum}")
        elif not advanced and default not in (None, ""):
            value = default
        else:
            value = ui.ask(label, default, required=required)
        if value or required:
            environment.append({"name": name, "value": value, "sensitive": item["sensitive"]})

    devices, selected_hardware_profile, post_start_configurations, environment = configure_acceleration(
        installer_profile, environment, unprivileged, ui, mode)
    hardware_profile = next((profile for profile in installer_profile.get("hardware_acceleration", {}).get("profiles", [])
                             if profile.get("id") == selected_hardware_profile), {})
    # Some GPU images are several times larger than the CPU one: give the
    # container the disk its image needs instead of failing to unpack it.
    minimum_rootfs = int(hardware_profile.get("rootfs_minimum_gb") or 0)
    if rootfs_size < minimum_rootfs:
        ui.info(translate("The image for this acceleration needs a larger disk: {size} GB are used instead of {previous} GB.").format(
            size=minimum_rootfs, previous=rootfs_size))
        rootfs_size = minimum_rootfs
    if memory_dependent:
        gpu = host.gpu_memory(selected_hardware_profile, devices)
        if gpu.get("vendor") == "intel" and not gpu.get("dedicated_mb") and not advanced:
            # An Intel integrated GPU allocates inside the container: give it
            # room for the model, its context and what the CPU keeps of it.
            raised, note = fit_memory_to_host(max(memory, INTEGRATED_GPU_MEMORY_MB), host.memory_total_mb())
            if raised > memory:
                ui.info(translate("The integrated GPU uses the container's memory: {memory} MB are proposed.").format(
                    memory=raised))
                memory = raised
                cores = proportional_cores(cores, memory, host.cpu_count())
        budget = context_budget(memory, gpu)
        chosen = {entry["name"] for entry in environment}
        for item, label, fallback in memory_dependent:
            if item["name"] in chosen:
                continue  # the acceleration profile sets it
            effective = int(budget / cache_size_factor(item["name"], environment))
            default = value_for_memory(item["default_by_memory_mb"], effective) or fallback
            value = ui.ask(label, default, required=item["required"]) if advanced else default
            if value or item["required"]:
                environment.append({"name": item["name"], "value": value or "", "sensitive": False})
    devices, completion_notes = configure_detector(installer_profile, devices, ui)
    # What the selected acceleration profile leaves for the user to set.
    completion_notes = [*next((profile.get("completion_notes", [])
                               for profile in installer_profile.get("hardware_acceleration", {}).get("profiles", [])
                               if profile["id"] == selected_hardware_profile), []), *completion_notes]

    if advanced:
        from .extra_devices import ask_extra_devices, by_identity
        reference = template['container_contract']['image']['reference']
        repository = reference.split('@', 1)[0].rsplit(':', 1)[0]
        devices = ask_extra_devices(
            ui, devices, unprivileged,
            allow_coral=repository in ('ghcr.io/blakeblackshear/frigate',
                                        'codeproject/ai-server', 'docker.io/codeproject/ai-server'))
        try:
            devices = [by_identity(device) for device in devices]
        except ValueError as error:
            raise InstallError(str(error)) from None

    from .gpu import apply_profile_image
    apply_profile_image(template, selected_hardware_profile)

    host_modules: list[str] = []
    for item in installer_profile.get("security", {}).get("host_modules", []):
        enabled = (ui.confirm(translate(item["enable_prompt"]), item.get("enabled_default", True))
                   if advanced else item.get("enabled_default", True) or item.get("required_by_compose"))
        if not enabled:
            if item.get("required_by_compose"):
                raise UserCancelled(f"{translate('This image requires the host module')} {item['name']}")
            continue
        host_modules.append(item["name"])

    if advanced:
        onboot = ui.confirm(translate("Start with Proxmox"), defaults["onboot"])
        start_after = ui.confirm(translate("Start when finished"), True)
    elif silent:
        onboot = bool(defaults["onboot"])
        start_after = True
    else:
        onboot = ui.confirm(translate("Start with Proxmox"), defaults["onboot"])
        start_after = ui.confirm(translate("Start when finished"), True)

    if post_start_configurations and not start_after:
        if not ui.confirm(translate("The application configuration needs a first start to complete.")
                          + "\n\n" + translate("Start the LXC when finished to apply the selected configuration?"),
                          True):
            raise UserCancelled(translate("The post-start configuration cannot be applied with the LXC stopped"))
        start_after = True

    if installer_profile.get("haos_healthcheck"):
        data = [m for m in mounts if m['container_path'] == '/mnt/data']
        if (not unprivileged or defaults.get('ostype') != 'unmanaged'
                or not {'nesting=1', 'keyctl=1'}.issubset(defaults.get('features', []))
                or len(data) != 1 or data[0]['type'] != 'managed-volume'
                or not data[0]['backup'] or data[0]['size_gb'] < 16
                or memory < 2048 or cores < 2 or rootfs_size < 12):
            raise InstallError(translate("HAOS One requires an unprivileged unmanaged LXC with nesting and "
                                         "keyctl, 2 cores, 2048 MB RAM, rootfs of at least 12 GB and /mnt/data "
                                         "of at least 16 GB on a container volume included in backups"))

    deployment = {
        "host_monitor": host_monitor,
        "monitor_scope": monitor_scope,
        "host_firewall": host_firewall,
        "vmid": vmid,
        "ostype": defaults.get("ostype", "auto-from-image"),
        "hostname": hostname,
        "template_storage": template_storage,
        "rootfs": {"storage": rootfs_storage, "size_gb": rootfs_size},
        "resources": {
            "cores": cores,
            "memory_mb": memory,
            "swap_mb": swap,
            "cpu_units": cpu_units,
            "rlimits": installer_profile.get('resources', {}).get('rlimits', []),
        },
        "network": {
            "bridge": bridge,
            "ipv4": ipv4,
            "gateway": gateway,
            "firewall": defaults["firewall"],
            "host_managed": defaults["host_managed_network"],
            "mac_address": mac_address,
            **({"vlan_tag": vlan_tag} if vlan_tag else {}),
        },
        "features": defaults.get("features", []),
        "security": {
            "unprivileged": unprivileged,
            "privileged_acknowledged": privileged_acknowledged,
            "relaxation_acknowledged": (
                security_relaxation_acknowledged or privileged_acknowledged
            ),
            "required_capabilities": installer_profile.get("security", {}).get(
                "required_capabilities", []
            ),
            "sysctls": installer_profile.get("security", {}).get("sysctls", []),
            "options": selected_security_options,
            "host_modules": host_modules,
        },
        "shutdown_timeout_seconds": defaults.get("shutdown_timeout_seconds", 30),
        "onboot": onboot,
        "start_after_create": start_after,
        "environment": environment,
        "mounts": mounts,
        "tmpfs_mounts": tmpfs_mounts,
        "devices": devices,
        **({"completion_notes": completion_notes} if completion_notes else {}),
        "hardware_profile": selected_hardware_profile,
        "device_permissions": (device_permissions(template['container_contract']['image']['reference'],
                                                   devices, installer_profile.get('device_permissions'))
                               if devices else None),
        "post_start_configurations": post_start_configurations,
        "extra_hosts": installer_profile.get("extra_hosts", []),
    }
    if advanced and not _answers_from_recipe(ui):
        from . import mount_idmap
        if mount_idmap.eligible(deployment) and mount_idmap.backend().supported():
            mount_idmap.configure(ui, deployment, installer_profile, ask=True)
    offer_host_access(ui, template, deployment, installer_profile)
    return deployment



def _build_rclone_deployment(
    template: dict[str, Any],
    ui: TerminalUI | DialogUI,
) -> dict[str, Any]:
    schema = template["proxmox"]["laboratory_contract"]["configuration_schema"]
    defaults = template["proxmox"]["defaults"]
    if not ui.confirm(translate("Rclone mount needs a privileged LXC with FUSE access. The container is "
                                "dedicated to Rclone and its web UI must not be exposed to untrusted networks.")
                      + "\n\n" + translate("Create this LXC in privileged mode?"), False):
        raise UserCancelled(translate("Privileged installation declined"))

    vmid = checked_vmid(ui.ask(translate("VMID (empty = next free)"), "", required=False))
    hostname = checked_hostname(ui.ask(translate("Hostname"), schema["hostname"]["default"]))
    cores = ask_whole_number(ui, translate("CPU cores"), defaults["cores"], 1, host.cpu_count())
    memory = ask_whole_number(ui, translate("Memory in MB"), defaults["memory_mb"], 256)
    rootfs_storage = ask_storage(ui, translate("Storage for rootfs"), "rootdir", schema["rootfs_storage"]["default"])
    config_storage = ask_storage(ui, translate("Storage for the persistent configuration"), "rootdir",
                                 schema["config_storage"]["default"])
    template_storage = ask_storage(ui, translate("Storage for the OCI image cache"), "vztmpl",
                                   defaults["template_storage"])
    rootfs_size = int(ui.ask(translate("Rootfs size in GB"), str(schema["rootfs_size_gb"]["default"])))
    config_size = int(ui.ask(translate("Configuration size in GB"), str(schema["config_size_gb"]["default"])))
    if rootfs_size < schema["rootfs_size_gb"]["minimum"]:
        raise InstallError(translate("The Rclone rootfs needs at least 2 GB"))
    if config_size < schema["config_size_gb"]["minimum"]:
        raise InstallError(translate("The Rclone configuration needs at least 1 GB"))
    data_host_path = ask_host_path(ui, translate("Shared directory for copy/sync operations"),
                                   schema["data_host_path"]["default"])
    username = ui.ask(translate("Web UI user"), schema["webui_username"]["default"])
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", username):
        raise InstallError(translate("The web UI user contains characters that are not allowed"))
    password = ui.password(f"{translate('Web UI password')} ({translate('empty = generate')})", required=False)
    if not password:
        password = secrets.token_hex(16)
    if len(password) < 24:
        raise InstallError(translate("The web UI password must have at least 24 characters"))
    bridge = ask_bridge(ui, translate("Network bridge"), schema["bridge"]["default"])
    ipv4, gateway = access.ask_ipv4(ui, bridge)
    vlan_tag = access.ask_vlan_tag(ui)

    return {
        "vmid": vmid,
        "hostname": hostname,
        "template_storage": template_storage,
        "rootfs": {"storage": rootfs_storage, "size_gb": rootfs_size},
        "resources": {
            "cores": cores,
            "memory_mb": memory,
            "swap_mb": defaults["swap_mb"],
            "cpu_units": None,
        },
        "network": {
            "bridge": bridge,
            "ipv4": ipv4,
            "gateway": gateway,
            "firewall": defaults["firewall"],
            "host_managed": defaults["host_managed_network"],
            "mac_address": None,
            **({"vlan_tag": vlan_tag} if vlan_tag else {}),
        },
        "features": defaults["features"],
        "security": {
            "unprivileged": False,
            "privileged_acknowledged": True,
            "relaxation_acknowledged": True,
            "required_capabilities": ["SYS_ADMIN"],
            "sysctls": [],
            "options": {},
            "host_modules": [],
        },
        "shutdown_timeout_seconds": defaults["shutdown_timeout_seconds"],
        "onboot": ui.confirm(translate("Start with Proxmox"), defaults["onboot"]),
        "start_after_create": ui.confirm(translate("Start when finished"), True),
        "environment": [
            {"name": "XDG_CONFIG_HOME", "value": "/config", "sensitive": False},
            {"name": "RCLONE_RC_USER", "value": username, "sensitive": False},
            {"name": "RCLONE_RC_PASS", "value": password, "sensitive": True},
        ],
        "mounts": [
            {
                "type": "managed-volume",
                "container_path": "/config/rclone",
                "source": config_storage,
                "size_gb": config_size,
                "backup": True,
                "read_only": False,
                "create_if_missing": False,
            },
            {
                "type": "host-bind",
                "container_path": "/data",
                "source": data_host_path,
                "size_gb": None,
                "backup": False,
                "read_only": False,
                "create_if_missing": True,
            },
        ],
        "tmpfs_mounts": [],
        "devices": [],
        "extra_hosts": [],
    }


def build_rclone_mount_deployment(
    template: dict[str, Any],
    ui: TerminalUI | DialogUI | None = None,
) -> dict[str, Any]:
    ui = ui or TerminalUI()
    schema = template["proxmox"]["laboratory_contract"]["configuration_schema"]
    ui.message(translate("Configure the remote in the Rclone Web UI first. Checking its name may start a "
                         "stopped CT, even in a dry run. Applying the mount restarts the CT and attempts "
                         "to publish two FUSE views on the host; a dry run does not publish them."))
    vmid = int(ui.ask(translate("VMID of the Rclone OCI container")))
    remote_name = ui.ask(translate("Exact name of the remote"))
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", remote_name):
        raise InstallError(translate("Invalid remote name"))
    remote_path = ui.ask(translate("Path inside the remote (empty = root)"), "", required=False)
    if "\n" in remote_path or "\r" in remote_path or remote_path.startswith("/"):
        raise InstallError(translate("The remote path must be relative and cannot contain line breaks"))
    mount_name = ui.ask(translate("Mount name"), remote_name)
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", mount_name):
        raise InstallError(translate("Invalid mount name"))
    vfs_cache_mode = ui.choose(
        translate("VFS cache mode"),
        [(value, value) for value in schema["vfs_cache_mode"]["options"]],
        schema["vfs_cache_mode"]["default"],
    )
    if vfs_cache_mode is None:
        raise UserCancelled(translate("Mount configuration cancelled"))
    shared_parent = ui.ask(translate("Common root for the published views"),
                           schema["shared_mount_root_parent"]["default"])
    shared_rw = ui.ask(translate("Directory for the read/write view"), schema["shared_mount_root"]["default"])
    shared_ro = ui.ask(translate("Directory for the read-only view"),
                       schema["shared_mount_read_only_root"]["default"])
    if not ui.confirm(translate("Enable this FUSE mount now and restart the CT?"), False):
        raise UserCancelled(translate("Mount activation cancelled"))
    return {
        "deployment_kind": "rclone-mount-activation",
        "vmid": vmid,
        "remote_name": remote_name,
        "remote_path": remote_path,
        "mount_name": mount_name,
        "vfs_cache_mode": vfs_cache_mode,
        "shared_mount_root_parent": shared_parent,
        "shared_mount_root": shared_rw,
        "shared_mount_read_only_root": shared_ro,
    }


def _ask_immich_acceleration(ui, rootfs_storage: str | None = None) -> tuple[str, str | None, str, str, str | None]:
    """What runs Immich's video transcoding (the server) and its recognition
    (the Machine learning container), asked in one menu in both modes. Each
    usable GPU of the host can take both, or only one of them, and the CPU is
    always there."""
    software = ("cpu", None, "auto", "cpu", None)
    real = essential_ui(ui)
    found = host.gpus()
    names = {"intel": "Intel", "amd": "AMD", "nvidia": "NVIDIA"}
    vendors = [vendor for vendor in names if found[vendor]]
    if not vendors:
        if found.get("soc"):
            real.message(translate("The GPU of this host, {gpus}, is not supported by Immich for video transcoding "
                                   "or recognition. Immich will be installed on the CPU.").format(
                gpus=host.soc_gpu_names(found)))
        else:
            real.message(translate("No usable GPU was found on this host. Immich will be installed on the CPU."))
        return software
    # Recognition on an AMD GPU depends on ROCm: it is offered when the host
    # can run it, marked as experimental on a GPU ROCm does not support
    # officially, and left out when it cannot. A GPU of a generation ROCm does
    # not run is simply not offered; what the host can fix is explained.
    amd_blocker = host.rocm_blocker(rootfs_storage) if found["amd"] else None
    amd_experimental = (found["amd"] and not amd_blocker
                        and host.rocm_support(found.get("amd_gfx_target")) == "experimental")
    if amd_blocker in ("kfd", "space"):
        reason = (translate("The AMD driver does not offer its compute interface (/dev/kfd) on this host.")
                  if amd_blocker == "kfd" else
                  translate("The storage has less than 40 GB free for the ROCm image."))
        real.message(f"{reason}\n\n{translate('Recognition is not offered on the AMD GPU; video transcoding is.')}")
    mark = f" — {translate('experimental on this GPU')}" if amd_experimental else ""
    options = [("cpu", translate("No acceleration (CPU)"))]
    for vendor in vendors:
        recognition = vendor != "amd" or not amd_blocker
        suffix = mark if vendor == "amd" else ""
        if recognition:
            options.append((vendor, f"{names[vendor]}: {translate('video + recognition')}{suffix}"))
        options.append((f"{vendor}-video", f"{names[vendor]}: {translate('video only')}"))
        if recognition:
            options.append((f"{vendor}-ml", f"{names[vendor]}: {translate('recognition only')}{suffix}"))
    if found["nvidia"]:
        options += [(f"{vendor}+nvidia", f"{names[vendor]}: {translate('video')} · NVIDIA: {translate('recognition')}")
                    for vendor in ("intel", "amd") if found[vendor]]
    # The GPU matters for Immich, so the first one is proposed whole; what is
    # experimental or missing is never the proposal.
    proposed = vendors[0]
    if proposed == "amd" and (amd_blocker or amd_experimental):
        proposed = "amd-video"
    while True:
        selected = real.choose(translate("Hardware acceleration for Immich"), options, proposed)
        if selected is None:
            raise UserCancelled(translate("Immich configuration cancelled"))
        if selected == "cpu":
            return software
        if not (amd_experimental and selected in ("amd", "amd-ml")) or confirm_experimental_rocm(real):
            break
    if "+" in selected:
        video_vendor, ml_vendor = selected.split("+", 1)
    else:
        vendor, _, use = selected.partition("-")
        video_vendor = vendor if use in ("", "video") else None
        ml_vendor = vendor if use in ("", "ml") else None

    video_acceleration, render_device, vaapi_driver = "cpu", None, "auto"
    if video_vendor == "nvidia":
        video_acceleration = "nvenc"
    elif video_vendor:
        nodes = found[video_vendor]
        render_device = nodes[0]
        if len(nodes) > 1:
            render_device = ui.choose(translate("VA-API render device"), [(node, node) for node in nodes], nodes[0])
        drivers = ([("auto", translate("Automatic detection")), ("iHD", "Intel iHD"), ("i965", "Intel i965")]
                   if video_vendor == "intel" else
                   [("auto", translate("Automatic detection")), ("radeonsi", "AMD radeonsi")])
        vaapi_driver = ui.choose(translate("VA-API driver"), drivers, "auto")
        if render_device is None or vaapi_driver is None:
            raise UserCancelled(translate("Immich configuration cancelled"))
        video_acceleration = "vaapi"

    ml_acceleration, ml_render = "cpu", None
    if ml_vendor == "nvidia":
        ml_acceleration = "cuda"
    elif ml_vendor == "intel":
        ml_acceleration, ml_render = "openvino", render_device or found["intel"][0]
    elif ml_vendor == "amd":
        ml_acceleration, ml_render = "rocm", render_device or found["amd"][0]
    if ml_acceleration == "rocm" and not amd_experimental:
        real.message(translate("Recognition on AMD uses ROCm. Its image is several times larger than the others, "
                               "so the first installation takes longer."))
    if ml_acceleration != "cpu":
        ui.message(translate("GPU recognition uses 8 GB of RAM and a limit of 4 CPU equivalents. These resources "
                             "were tested in the lab and are not a universal minimum. Compatibility depends on the "
                             "GPU, the models and the kernel. NVIDIA uses the GPUs of the Toolkit inventory; Intel "
                             "keeps the CPU topology."))
    return video_acceleration, render_device, vaapi_driver, ml_acceleration, ml_render


def _build_immich_deployment(
    template: dict[str, Any],
    ui: TerminalUI | DialogUI,
    mode: str = ADVANCED_MODE,
) -> dict[str, Any]:
    defaults = template["proxmox"]["laboratory_contract"]["defaults"]
    pve_defaults = template["proxmox"]["defaults"]
    vmid_text = ui.ask(translate("Base VMID of the server (empty = next free block)"), "", required=False)
    stack_name = ui.ask(translate("Stack name"), defaults["stack_name"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", stack_name):
        raise InstallError(translate("The stack name only accepts lowercase letters, numbers and hyphens"))
    resources = ask_application_resources(ui, 4, 4096, 1024)
    chosen_storage = ask_default_storage(ui, defaults["rootfs_storage"])
    rootfs_storage = ask_storage(ui, translate("Storage for rootfs"), "rootdir",
                                 chosen_storage or defaults["rootfs_storage"])
    template_storage = ask_storage(ui, translate("Storage for the OCI image cache"), "vztmpl", pve_defaults["template_storage"])
    media_mode = essential_ui(ui).choose(
        translate("Where to store the Immich library"),
        [
            ("managed-volume", translate("Dedicated container volume (included in backups)")),
            ("host-bind", translate("Shared host directory (not included in Proxmox backups)")),
        ],
        "managed-volume",
    )
    if media_mode is None:
        raise UserCancelled(translate("Immich configuration cancelled"))
    if media_mode == "managed-volume":
        media_storage = ask_storage(ui, translate("Storage for the Immich library"), "rootdir", chosen_storage or pve_defaults["volume_storage"])
        media_size = int(essential_ui(ui).ask(translate("Library size in GB"), "100"))
        if media_size < 8:
            raise InstallError(translate("The Immich library needs at least 8 GB"))
        media_root = None
    else:
        media_default = defaults["shared_media_root"].replace("${stack_name}", stack_name)
        media_root = ask_host_path(essential_ui(ui), translate("Shared host directory"), media_default)
        media_storage = None
        media_size = None
    database_storage = ask_storage(ui, translate("Local storage for PostgreSQL"), "rootdir", chosen_storage or defaults["database_storage"])
    database_size = int(
        ui.ask(translate("PostgreSQL volume size in GB"), str(defaults["database_size_gb"]))
    )
    if database_size < 8:
        raise InstallError(translate("The PostgreSQL volume needs at least 8 GB"))
    extra_mounts = ask_application_extra_paths(ui, ["/data"], media_storage or rootfs_storage)
    frontend_bridge = ask_bridge(ui, translate("Access bridge for Immich"), defaults["frontend_network"]["bridge"])
    addresses, frontend_gateway = access.ask_addresses(
        essential_ui(ui), frontend_bridge, [translate("Immich server"), "Immich Machine learning"])
    server_ipv4, ml_ipv4 = addresses.values()
    frontend_vlan_tag = access.ask_vlan_tag(ui)
    timezone = ui.ask(translate("Timezone"), host.timezone())
    (video_acceleration, render_device, vaapi_driver,
     ml_acceleration, ml_render) = _ask_immich_acceleration(ui, rootfs_storage)
    extra_devices = ask_application_extra_devices(ui, ("usb",))
    from .stack_vmids import ask_service_vmids
    selection = ask_service_vmids(ui, template, int(vmid_text) if vmid_text else None, mode)
    return {
        **selection,
        "deployment_kind": "immich-four-lxc-stack",
        "base_vmid": int(vmid_text) if vmid_text else None,
        "stack_name": stack_name,
        "resources": resources,
        "extra_mounts": extra_mounts,
        "extra_devices": extra_devices,
        "template_storage": template_storage,
        "rootfs_storage": rootfs_storage,
        "database_storage": database_storage,
        "database_size_gb": database_size,
        "media": {
            "mode": media_mode,
            "storage": media_storage,
            "size_gb": media_size,
            "host_path": media_root,
            "backup": media_mode == "managed-volume",
        },
        "timezone": timezone,
        "onboot": essential_ui(ui).confirm(translate("Start the stack with Proxmox"), pve_defaults["onboot"]),
        "start_after_create": essential_ui(ui).confirm(translate("Start when finished"), True),
        "network": {
            "frontend_bridge": frontend_bridge,
            "frontend_ipv4": server_ipv4,
            "machine_learning_frontend_ipv4": ml_ipv4,
            "frontend_gateway": frontend_gateway,
            **({"frontend_vlan_tag": frontend_vlan_tag} if frontend_vlan_tag else {}),
            "private_allocation": "automatic",
            "private_bridge": defaults["private_network"]["bridge"],
            "private_subnet": defaults["private_network"]["subnet"],
            "private_host_address": defaults["private_network"]["host_address"],
            "server_address": defaults["private_network"]["server_address"],
            "machine_learning_address": defaults["private_network"]["machine_learning_address"],
            "database_address": defaults["private_network"]["database_address"],
            "valkey_address": defaults["private_network"]["valkey_address"],
        },
        "video_transcoding": {
            "acceleration": video_acceleration,
            "render_device": render_device,
            "driver": vaapi_driver,
        },
        "machine_learning": {"acceleration": ml_acceleration, "render_device": ml_render,
                             # The generation ROCm is told to use on a GPU of a
                             # family its image supports, such as the 680M.
                             "gfx_override": (host.rocm_override(host.gpus().get("amd_gfx_target"))
                                              if ml_acceleration == "rocm" else None),
                             "model_cache_size_gb": 8,
                             "resources": {"cores": 4,
                                           "memory_mb": 4096 if ml_acceleration == "cpu" else 8192,
                                           "swap_mb": 1024,
                                           "cpu_allocation": "quota" if ml_acceleration == "openvino" else "cpuset"}},
    }


def _build_nextcloud_stack_deployment(
    template: dict[str, Any],
    ui: TerminalUI | DialogUI,
    mode: str = ADVANCED_MODE,
) -> dict[str, Any]:
    defaults = template["proxmox"]["laboratory_contract"]["defaults"]
    pve_defaults = template["proxmox"]["defaults"]
    vmid_text = ui.ask(
        translate("Base VMID of Nextcloud (empty = next free block)"), "", required=False
    )
    stack_name = ui.ask(translate("Stack name"), defaults["stack_name"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", stack_name):
        raise InstallError(translate("The stack name only accepts lowercase letters, numbers and hyphens"))
    resources = ask_application_resources(ui, 2, 2048, 1024)

    chosen_storage = ask_default_storage(ui, defaults["rootfs_storage"])
    rootfs_storage = ask_storage(ui, translate("Storage for rootfs"), "rootdir",
                                 chosen_storage or defaults["rootfs_storage"])
    template_storage = ask_storage(ui, translate("Storage for the OCI image cache"), "vztmpl", pve_defaults["template_storage"])
    application_mode = essential_ui(ui).choose(
        translate("Where to store the Nextcloud files, configuration and data"),
        [
            ("managed-volume", translate("Dedicated container volume (included in backups)")),
            ("host-bind", translate("Shared host directory (not included in Proxmox backups)")),
        ],
        "managed-volume",
    )
    if application_mode is None:
        raise UserCancelled(translate("Nextcloud configuration cancelled"))
    if application_mode == "managed-volume":
        application_storage = ask_storage(ui, translate("Storage for the Nextcloud data"), "rootdir", chosen_storage or defaults["application_storage"])
        application_size = int(
            essential_ui(ui).ask(
                translate("Nextcloud volume size in GB"),
                str(defaults["application_volume_size_gb"]),
            )
        )
        if application_size < 8:
            raise InstallError(translate("The Nextcloud volume needs at least 8 GB"))
        application_root = None
    else:
        shared_default = defaults["shared_application_root"].replace(
            "${stack_name}", stack_name
        )
        application_root = ask_host_path(essential_ui(ui), translate("Shared host directory"), shared_default)
        application_storage = None
        application_size = None

    database_storage = ask_storage(ui, translate("Local storage for PostgreSQL"), "rootdir", chosen_storage or defaults["database_storage"])
    database_size = int(
        ui.ask(
            translate("PostgreSQL volume size in GB"),
            str(defaults["database_volume_size_gb"]),
        )
    )
    if database_size < 8:
        raise InstallError(translate("The PostgreSQL volume needs at least 8 GB"))

    extra_mounts = ask_application_extra_paths(ui, ["/var/www/html"], application_storage or rootfs_storage)
    frontend_bridge = ask_bridge(ui, translate("Access bridge for Nextcloud"), defaults["frontend_network"]["bridge"])
    addresses, frontend_gateway = access.ask_addresses(essential_ui(ui), frontend_bridge, [""])
    frontend_vlan_tag = access.ask_vlan_tag(ui)
    timezone = ui.ask(translate("Timezone"), host.timezone())
    admin_username = ui.ask(
        translate("Initial administrator user"), defaults["application"]["admin_username"]
    )
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+", admin_username):
        raise InstallError(translate("The administrator user contains characters that are not allowed"))

    extra_devices = ask_application_extra_devices(ui)
    private = defaults["private_network"]
    from .stack_vmids import ask_service_vmids
    selection = ask_service_vmids(ui, template, int(vmid_text) if vmid_text else None, mode)
    return {
        **selection,
        "deployment_kind": "nextcloud-three-lxc-stack",
        "base_vmid": int(vmid_text) if vmid_text else None,
        "stack_name": stack_name,
        "resources": resources,
        "extra_mounts": extra_mounts,
        "extra_devices": extra_devices,
        "template_storage": template_storage,
        "rootfs_storage": rootfs_storage,
        "application": {
            "mode": application_mode,
            "storage": application_storage,
            "size_gb": application_size,
            "host_path": application_root,
            "backup": application_mode == "managed-volume",
            "admin_username": admin_username,
            "php_memory_limit": defaults["application"]["php_memory_limit"],
            "php_upload_limit": defaults["application"]["php_upload_limit"],
            "apache_body_limit": defaults["application"]["apache_body_limit"],
        },
        "database_storage": database_storage,
        "database_size_gb": database_size,
        "timezone": timezone,
        "maintenance_window_start_utc": defaults["maintenance_window_start_utc"],
        "default_phone_region": defaults["default_phone_region"],
        "onboot": essential_ui(ui).confirm(translate("Start the stack with Proxmox"), pve_defaults["onboot"]),
        "start_after_create": essential_ui(ui).confirm(translate("Start when finished"), True),
        "network": {
            "frontend_bridge": frontend_bridge,
            "frontend_ipv4": addresses[""],
            "frontend_gateway": frontend_gateway,
            **({"frontend_vlan_tag": frontend_vlan_tag} if frontend_vlan_tag else {}),
            "private_allocation": "automatic",
            "private_bridge": private["bridge"],
            "private_subnet": private["subnet"],
            "private_host_address": private["host_address"],
            "application_address": private["application_address"],
            "database_address": private["database_address"],
            "cache_address": private["cache_address"],
        },
    }


def _build_paperless_stack_deployment(
    template: dict[str, Any],
    ui: TerminalUI | DialogUI,
    mode: str = ADVANCED_MODE,
) -> dict[str, Any]:
    defaults = template["proxmox"]["laboratory_contract"]["defaults"]
    pve_defaults = template["proxmox"]["defaults"]
    vmid_text = ui.ask(
        translate("Base VMID of Paperless (empty = next free block)"), "", required=False
    )
    stack_name = ui.ask(translate("Stack name"), defaults["stack_name"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", stack_name):
        raise InstallError(translate("The stack name only accepts lowercase letters, numbers and hyphens"))
    resources = ask_application_resources(ui, 2, 2048, 1024)

    chosen_storage = ask_default_storage(ui, defaults["rootfs_storage"])
    rootfs_storage = ask_storage(ui, translate("Storage for rootfs"), "rootdir",
                                 chosen_storage or defaults["rootfs_storage"])
    template_storage = ask_storage(ui, translate("Storage for the OCI image cache"), "vztmpl", pve_defaults["template_storage"])

    application_storage = ask_storage(ui, translate("Storage for Paperless data and documents"), "rootdir", chosen_storage or defaults["application_storage"])
    data_size = int(
        ui.ask(translate("Data volume size in GB"), str(defaults["data_volume_size_gb"]))
    )
    media_size = int(
        essential_ui(ui).ask(
            translate("Documents volume size in GB"),
            str(defaults["media_volume_size_gb"]),
        )
    )
    database_storage = ask_storage(ui, translate("Local storage for PostgreSQL"), "rootdir", chosen_storage or defaults["database_storage"])
    database_size = int(
        ui.ask(
            translate("PostgreSQL volume size in GB"),
            str(defaults["database_volume_size_gb"]),
        )
    )
    if min(data_size, database_size) < 8 or media_size < 8:
        raise InstallError(translate("The Paperless persistent volumes need at least 8 GB"))

    transfer_mode = essential_ui(ui).choose(
        translate("Where to store the consume and export folders"),
        [
            ("host-bind", translate("Shared host directories (not included in Proxmox backups)")),
            ("managed-volume", translate("Dedicated container volumes (included in backups)")),
        ],
        "host-bind",
    )
    if transfer_mode is None:
        raise UserCancelled(translate("Paperless configuration cancelled"))
    transfer_size = None
    transfer_root = None
    if transfer_mode == "managed-volume":
        transfer_size = int(
            essential_ui(ui).ask(
                translate("Size of each consume/export volume in GB"),
                str(defaults["transfer_volume_size_gb"]),
            )
        )
        if transfer_size < 1:
            raise InstallError(translate("The consume/export volumes need at least 1 GB"))
    else:
        transfer_default = defaults["shared_transfer_root"].replace(
            "${stack_name}", stack_name
        )
        transfer_root = ask_host_path(
            essential_ui(ui), translate("Shared directory for consume and export"), transfer_default
        )

    extra_mounts = ask_application_extra_paths(
        ui, ["/usr/src/paperless/data", "/usr/src/paperless/media", "/usr/src/paperless/consume",
             "/usr/src/paperless/export"], application_storage)
    frontend_bridge = ask_bridge(ui, translate("Access bridge for Paperless"), defaults["frontend_network"]["bridge"])
    addresses, frontend_gateway = access.ask_addresses(essential_ui(ui), frontend_bridge, [""])
    frontend_vlan_tag = access.ask_vlan_tag(ui)
    timezone = ui.ask(translate("Timezone"), host.timezone())
    ocr_language = ui.ask(translate("OCR language (Tesseract code)"), defaults["ocr_language"])
    if not re.fullmatch(r"[a-z]{3}(?:\+[a-z]{3})*", ocr_language):
        raise InstallError(translate("The OCR language must use Tesseract codes, for example eng or eng+spa"))
    admin_username = ui.ask(
        translate("Initial administrator user"), defaults["application"]["admin_username"]
    )
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+", admin_username):
        raise InstallError(translate("The administrator user contains characters that are not allowed"))

    extra_devices = ask_application_extra_devices(ui)
    private = defaults["private_network"]
    from .stack_vmids import ask_service_vmids
    selection = ask_service_vmids(ui, template, int(vmid_text) if vmid_text else None, mode)
    return {
        **selection,
        "deployment_kind": "paperless-three-lxc-stack",
        "base_vmid": int(vmid_text) if vmid_text else None,
        "stack_name": stack_name,
        "resources": resources,
        "extra_mounts": extra_mounts,
        "extra_devices": extra_devices,
        "template_storage": template_storage,
        "rootfs_storage": rootfs_storage,
        "application_storage": application_storage,
        "data_size_gb": data_size,
        "media_size_gb": media_size,
        "database_storage": database_storage,
        "database_size_gb": database_size,
        "broker_size_gb": defaults["broker_volume_size_gb"],
        "transfer": {
            "mode": transfer_mode,
            "storage": application_storage if transfer_mode == "managed-volume" else None,
            "size_gb": transfer_size,
            "host_path": transfer_root,
            "backup": transfer_mode == "managed-volume",
        },
        "application": {
            "admin_username": admin_username,
            "ocr_language": ocr_language,
        },
        "timezone": timezone,
        "onboot": essential_ui(ui).confirm(translate("Start the stack with Proxmox"), pve_defaults["onboot"]),
        "start_after_create": essential_ui(ui).confirm(translate("Start when finished"), True),
        "network": {
            "frontend_bridge": frontend_bridge,
            "frontend_ipv4": addresses[""],
            "frontend_gateway": frontend_gateway,
            **({"frontend_vlan_tag": frontend_vlan_tag} if frontend_vlan_tag else {}),
            "private_allocation": "automatic",
            "private_bridge": private["bridge"],
            "private_subnet": private["subnet"],
            "private_host_address": private["host_address"],
            "application_address": private["application_address"],
            "database_address": private["database_address"],
            "broker_address": private["broker_address"],
        },
    }


def _build_tandoor_stack_deployment(
    template: dict[str, Any],
    ui: TerminalUI | DialogUI,
    mode: str = ADVANCED_MODE,
) -> dict[str, Any]:
    defaults = template["proxmox"]["laboratory_contract"]["defaults"]
    pve_defaults = template["proxmox"]["defaults"]
    vmid_text = ui.ask(
        translate("Base VMID of Tandoor (empty = next free block)"), "", required=False
    )
    stack_name = ui.ask(translate("Stack name"), defaults["stack_name"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", stack_name):
        raise InstallError(translate("The stack name only accepts lowercase letters, numbers and hyphens"))
    resources = ask_application_resources(ui, 2, 2048, 512)

    chosen_storage = ask_default_storage(ui, defaults["rootfs_storage"])
    rootfs_storage = ask_storage(ui, translate("Storage for rootfs"), "rootdir",
                                 chosen_storage or defaults["rootfs_storage"])
    template_storage = ask_storage(ui, translate("Storage for the OCI image cache"), "vztmpl", pve_defaults["template_storage"])

    media_mode = essential_ui(ui).choose(
        translate("Where to store the recipe images and files"),
        [
            ("managed-volume", translate("Dedicated container volume (included in backups)")),
            ("host-bind", translate("Shared host directory (not included in Proxmox backups)")),
        ],
        "managed-volume",
    )
    if media_mode is None:
        raise UserCancelled(translate("Tandoor configuration cancelled"))
    if media_mode == "managed-volume":
        media_storage = ask_storage(ui, translate("Storage for Tandoor files"), "rootdir", chosen_storage or defaults["application_storage"])
        media_size = int(
            essential_ui(ui).ask(
                translate("Files volume size in GB"),
                str(defaults["media_volume_size_gb"]),
            )
        )
        if media_size < 2:
            raise InstallError(translate("The Tandoor files volume needs at least 2 GB"))
        media_root = None
    else:
        media_default = defaults["shared_media_root"].replace(
            "${stack_name}", stack_name
        )
        media_root = ask_host_path(essential_ui(ui), translate("Shared host directory"), media_default)
        media_storage = None
        media_size = None

    static_storage = ask_storage(ui, translate("Storage for staticfiles"), "rootdir", chosen_storage or defaults["application_storage"])
    static_size = int(
        ui.ask(
            translate("staticfiles volume size in GB"),
            str(defaults["static_volume_size_gb"]),
        )
    )
    database_storage = ask_storage(ui, translate("Local storage for PostgreSQL"), "rootdir", chosen_storage or defaults["database_storage"])
    database_size = int(
        ui.ask(
            translate("PostgreSQL volume size in GB"),
            str(defaults["database_volume_size_gb"]),
        )
    )
    if static_size < 1 or database_size < 4:
        raise InstallError(
            translate("Tandoor needs at least 1 GB for staticfiles and 4 GB for PostgreSQL")
        )

    extra_mounts = ask_application_extra_paths(
        ui, ["/opt/recipes/mediafiles", "/opt/recipes/staticfiles"], static_storage)
    frontend_bridge = ask_bridge(ui, translate("Access bridge for Tandoor"), defaults["frontend_network"]["bridge"])
    addresses, frontend_gateway = access.ask_addresses(essential_ui(ui), frontend_bridge, [""])
    frontend_vlan_tag = access.ask_vlan_tag(ui)
    timezone = ui.ask(translate("Timezone"), host.timezone())
    allowed_hosts = ui.ask(
        translate("Allowed hosts (comma separated; * allows access through the assigned IP)"),
        defaults["allowed_hosts"],
    )
    if any(character in allowed_hosts for character in "\r\n"):
        raise InstallError(translate("ALLOWED_HOSTS cannot contain line breaks"))
    admin_username = ui.ask(
        translate("Initial administrator user"), defaults["application"]["admin_username"]
    )
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+", admin_username):
        raise InstallError(translate("The administrator user contains characters that are not allowed"))
    admin_email = ui.ask(
        translate("Administrator email"), defaults["application"]["admin_email"]
    )
    if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", admin_email):
        raise InstallError(translate("The administrator email is not valid"))

    extra_devices = ask_application_extra_devices(ui)
    from .stack_vmids import ask_service_vmids
    selection = ask_service_vmids(ui, template, int(vmid_text) if vmid_text else None, mode)
    onboot = essential_ui(ui).confirm(translate("Start the stack with Proxmox"), pve_defaults["onboot"])
    # The first start creates the administrator, so a default installation does not ask it.
    start_after = ui.confirm(translate("Start when finished"), True)
    if not start_after:
        raise UserCancelled(
            translate("Tandoor needs to complete its first start to create the initial administrator")
        )

    private = defaults["private_network"]
    return {
        **selection,
        "deployment_kind": "tandoor-two-lxc-stack",
        "base_vmid": int(vmid_text) if vmid_text else None,
        "stack_name": stack_name,
        "resources": resources,
        "extra_mounts": extra_mounts,
        "extra_devices": extra_devices,
        "template_storage": template_storage,
        "rootfs_storage": rootfs_storage,
        "application_storage": static_storage,
        "static_size_gb": static_size,
        "database_storage": database_storage,
        "database_size_gb": database_size,
        "media": {
            "mode": media_mode,
            "storage": media_storage,
            "size_gb": media_size,
            "host_path": media_root,
            "backup": media_mode == "managed-volume",
        },
        "application": {
            "allowed_hosts": allowed_hosts,
            "admin_username": admin_username,
            "admin_email": admin_email,
        },
        "timezone": timezone,
        "onboot": onboot,
        "start_after_create": start_after,
        "network": {
            "frontend_bridge": frontend_bridge,
            "frontend_ipv4": addresses[""],
            "frontend_gateway": frontend_gateway,
            **({"frontend_vlan_tag": frontend_vlan_tag} if frontend_vlan_tag else {}),
            "private_allocation": "automatic",
            "private_bridge": private["bridge"],
            "private_subnet": private["subnet"],
            "private_host_address": private["host_address"],
            "application_address": private["application_address"],
            "database_address": private["database_address"],
        },
    }


def redacted(deployment: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(json.dumps(deployment))
    for item in payload.get("environment", []):
        if item.pop("sensitive", False):
            item["value"] = "********"
    for service in payload.get('services', []):
        if 'setup_credentials' in service:
            service['setup_credentials']['password'] = '********'
        if 'deployment' in service:
            service['deployment'] = redacted(service['deployment'])
        if 'template' in service:
            service['template'] = {'id':service['template'].get('id')}
    return payload


def run_remote_install(project_root, template_source, deployment, ssh_target, dry_run=False):
    from .gpu import apply_profile_image
    template = (copy.deepcopy(template_source) if isinstance(template_source, dict)
                else json.loads(template_source.read_text()))
    apply_profile_image(template, deployment.get('hardware_profile'))
    with tempfile.TemporaryDirectory() as directory:
        effective = Path(directory) / 'template.json'
        effective.write_text(json.dumps(template))
        return _run_remote_install(project_root, effective, deployment, ssh_target, dry_run)


def _run_remote_install(
    project_root: Path,
    template_path: Path,
    deployment: dict[str, Any],
    ssh_target: str,
    dry_run: bool = False,
) -> dict[str, Any] | None:
    deployment_kind = deployment.get("deployment_kind")
    stack_installers = {
        "generic-multi-lxc-stack": "install_generic_stack.sh",
        "immich-four-lxc-stack": "install_immich_stack.sh",
        "nextcloud-three-lxc-stack": "install_nextcloud_stack.sh",
        "paperless-three-lxc-stack": "install_paperless_stack.sh",
        "tandoor-two-lxc-stack": "install_tandoor_stack.sh",
    }
    remote_script = project_root / "remote" / stack_installers.get(
        deployment_kind, "install_oci.sh"
    )
    archive_verifier = project_root / "remote" / "verify_oci_archive.py"
    runtime_resolver = project_root / "remote" / "oci_runtime.py"
    rootfs_unshifter = project_root / "remote" / "unshift_oci_rootfs.py"
    jellyfin_configurator = project_root / "remote" / "configure_jellyfin_encoding.py"
    private_network_allocator = project_root / "remote" / "allocate_private_network.py"
    stack_dependency_hook = project_root / "remote" / "stack_dependency_hook.sh"
    deployment_bytes = (json.dumps(deployment, ensure_ascii=True, indent=2) + "\n").encode()
    if ssh_target == "auto":
        if os.geteuid() != 0 or not shutil.which("pct"):
            raise InstallError(translate("The installation runs on the Proxmox node itself, as root"))
        ssh_target = "local"
    if ssh_target == "local":
        with tempfile.TemporaryDirectory(prefix="proxmenux-oci-") as directory:
            temporary = Path(directory)
            script_copy = temporary / remote_script.name
            verifier_copy = temporary / "verify_oci_archive.py"
            resolver_copy = temporary / "oci_runtime.py"
            unshifter_copy = temporary / "unshift_oci_rootfs.py"
            jellyfin_configurator_copy = temporary / "configure_jellyfin_encoding.py"
            private_network_allocator_copy = temporary / "allocate_private_network.py"
            stack_dependency_hook_copy = temporary / "stack_dependency_hook.sh"
            template_copy = temporary / "template.json"
            deployment_copy = temporary / "deployment.json"
            shutil.copy2(remote_script, script_copy)
            shutil.copy2(archive_verifier, verifier_copy)
            shutil.copy2(runtime_resolver, resolver_copy)
            shutil.copy2(rootfs_unshifter, unshifter_copy)
            shutil.copy2(jellyfin_configurator, jellyfin_configurator_copy)
            shutil.copy2(private_network_allocator, private_network_allocator_copy)
            shutil.copy2(stack_dependency_hook, stack_dependency_hook_copy)
            shutil.copy2(project_root / 'remote' / 'haos_healthcheck.py', temporary / 'haos_healthcheck.py')
            shutil.copy2(project_root / 'remote' / 'oci_installation_state.py', temporary / 'oci_installation_state.py')
            shutil.copy2(project_root / 'remote' / 'oci_instances.py', temporary / 'oci_instances.py')
            shutil.copy2(project_root / 'remote' / 'oci_image_mountpoints.py', temporary / 'oci_image_mountpoints.py')
            for helper in ('oci_layer_paths.py', 'oci_rootfs_carry.py', 'oci_volume_files.py', 'oci_layer_cache.py', 'oci_zfs_recovery.py', 'oci_native_reads.py', 'oci_native_reads.pl', 'oci_carried_record.py', 'oci_compose_jobs.py', 'oci_stack_public_routes.py', 'oci_ui.sh', 'oci_ui.py', 'oci_native_import.py', 'oci_description.py', 'oci_console.py', 'oci_native_stack.py', 'oci_native_stack.sh', 'oci_remove.py', 'oci_extra_network.py', 'oci_instance_transaction.py', 'oci_managed_volumes.py', 'oci_network_files.py', 'oci_rootfs_paths.py', 'oci_uncaught_log.py', 'oci_halt_relay.py', 'oci_operation_notice.py', 'oci_host_mounts.py', 'oci_mount_idmap.py', 'oci_nested_mounts.py', 'oci_usb_passthrough.py', 'oci_acl_snapshot.py', 'oci_nut_config.py', 'oci_mount_lock.py', 'oci_work_backup.py', 'oci_stack_adapters.py', 'oci_database_upgrade.py', 'oci_copy_progress.py', 'oci_runtime_settings.py', 'oci_gpu_devices.py', 'oci_accelerators.py', 'oci_nvidia_runtime.py', 'oci_nvidia_refresh.py', 'oci_nvidia_dynamic.py', 'oci_update_current.py', 'oci_resource_modify.py', 'oci_native_modify.py', 'oci_stack_replay.py', 'oci_stack_plan.py', 'oci_stack_transaction.py', 'oci_stack_native.py', 'oci_stack_modify.py', 'oci_instance_reconcile.py', 'oci_image_cache.py', 'oci_image_names.py', 'lxc_hardware.py', 'lxc_nvidia_setup.sh', 'nvidia_lxc_mount_lab.sh', 'oci_nvidia_setup.sh', 'oci_immich_ml.sh', 'oci_rocm_check.py'):
                shutil.copy2(project_root / 'remote' / helper, temporary / helper)
            if deployment_kind in stack_installers:
                shutil.copy2(project_root / "remote" / "oci_stack_vmids.py", temporary / "oci_stack_vmids.py")
            if deployment_kind == 'generic-multi-lxc-stack':
                shutil.copy2(project_root / 'remote' / 'install_generic_stack.py', temporary / 'install_generic_stack.py')
                shutil.copy2(project_root / 'remote' / 'install_oci.sh', temporary / 'install_oci.sh')
            shutil.copy2(template_path, template_copy)
            deployment_copy.write_bytes(deployment_bytes)
            deployment_copy.chmod(0o600)
            result = _stream_process(
                [
                    "bash",
                    str(script_copy),
                    str(template_copy),
                    str(deployment_copy),
                    "1" if dry_run else "0",
                ]
            )
            if result is not None and not dry_run:
                subprocess.run([sys.executable, str(temporary / "oci_image_cache.py")],
                               capture_output=True, check=False)
            return result

    with io.BytesIO() as buffer:
        with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.GNU_FORMAT) as archive:
            archive.add(remote_script, arcname=remote_script.name)
            archive.add(archive_verifier, arcname="verify_oci_archive.py")
            archive.add(runtime_resolver, arcname="oci_runtime.py")
            archive.add(rootfs_unshifter, arcname="unshift_oci_rootfs.py")
            archive.add(
                jellyfin_configurator,
                arcname="configure_jellyfin_encoding.py",
            )
            archive.add(private_network_allocator, arcname="allocate_private_network.py")
            archive.add(stack_dependency_hook, arcname="stack_dependency_hook.sh")
            archive.add(project_root / 'remote' / 'haos_healthcheck.py', arcname='haos_healthcheck.py')
            archive.add(project_root / 'remote' / 'oci_installation_state.py', arcname='oci_installation_state.py')
            archive.add(project_root / 'remote' / 'oci_instances.py', arcname='oci_instances.py')
            for helper in ('oci_layer_paths.py', 'oci_rootfs_carry.py', 'oci_volume_files.py', 'oci_layer_cache.py', 'oci_zfs_recovery.py', 'oci_native_reads.py', 'oci_native_reads.pl', 'oci_carried_record.py', 'oci_compose_jobs.py', 'oci_stack_public_routes.py', 'oci_ui.sh', 'oci_ui.py', 'oci_native_import.py', 'oci_description.py', 'oci_console.py', 'oci_native_stack.py', 'oci_native_stack.sh', 'oci_remove.py', 'oci_extra_network.py', 'oci_instance_transaction.py', 'oci_managed_volumes.py', 'oci_network_files.py', 'oci_rootfs_paths.py', 'oci_uncaught_log.py', 'oci_halt_relay.py', 'oci_operation_notice.py', 'oci_image_mountpoints.py', 'oci_host_mounts.py', 'oci_mount_idmap.py', 'oci_nested_mounts.py', 'oci_usb_passthrough.py', 'oci_acl_snapshot.py', 'oci_nut_config.py', 'oci_mount_lock.py', 'oci_work_backup.py', 'oci_stack_adapters.py', 'oci_database_upgrade.py', 'oci_copy_progress.py', 'oci_runtime_settings.py', 'oci_gpu_devices.py', 'oci_accelerators.py', 'oci_nvidia_runtime.py', 'oci_nvidia_refresh.py', 'oci_nvidia_dynamic.py', 'oci_update_current.py', 'oci_resource_modify.py', 'oci_native_modify.py', 'oci_stack_replay.py', 'oci_stack_plan.py', 'oci_stack_transaction.py', 'oci_stack_native.py', 'oci_stack_modify.py', 'oci_instance_reconcile.py', 'oci_image_cache.py', 'oci_image_names.py', 'lxc_hardware.py', 'lxc_nvidia_setup.sh', 'nvidia_lxc_mount_lab.sh', 'oci_nvidia_setup.sh', 'oci_immich_ml.sh', 'oci_rocm_check.py'):
                archive.add(project_root / 'remote' / helper, arcname=helper)
            if deployment_kind in stack_installers:
                archive.add(project_root / "remote" / "oci_stack_vmids.py", arcname="oci_stack_vmids.py")
            if deployment_kind == 'generic-multi-lxc-stack':
                archive.add(project_root / 'remote' / 'install_generic_stack.py', arcname='install_generic_stack.py')
                archive.add(project_root / 'remote' / 'install_oci.sh', arcname='install_oci.sh')
            archive.add(template_path, arcname="template.json")
            info = tarfile.TarInfo("deployment.json")
            info.size = len(deployment_bytes)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(deployment_bytes))
        archive_bytes = buffer.getvalue()

    command = [
        "ssh",
        "-o",
        "StrictHostKeyChecking=accept-new",
        ssh_target,
        "tmp=$(mktemp -d /tmp/proxmenux-oci.XXXXXX); trap 'rm -rf \"$tmp\"' EXIT; "
        f"tar -xzf - -C \"$tmp\"; bash \"$tmp/{remote_script.name}\" \"$tmp/template.json\" "
        f"\"$tmp/deployment.json\" {'1' if dry_run else '0'}; status=$?; "
        + ("" if dry_run else "[ $status -ne 0 ] || python3 \"$tmp/oci_image_cache.py\" >/dev/null 2>&1; ")
        + "exit $status",
    ]
    return _stream_process(command, archive_bytes)


def run_remote_rclone_mount(project_root, template_source, deployment, ssh_target, dry_run=False):
    if not isinstance(template_source, dict):
        return _run_remote_rclone_mount(project_root, template_source, deployment, ssh_target, dry_run)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'template.json'
        path.write_text(json.dumps(template_source))
        return _run_remote_rclone_mount(project_root, path, deployment, ssh_target, dry_run)


def _run_remote_rclone_mount(
    project_root: Path,
    template_path: Path,
    deployment: dict[str, Any],
    ssh_target: str,
    dry_run: bool = False,
) -> dict[str, Any] | None:
    remote_script = project_root / "remote" / "configure_rclone_mount.sh"
    publisher = project_root / "remote" / "rclone_mount_publish.py"
    deployment_bytes = (json.dumps(deployment, ensure_ascii=True, indent=2) + "\n").encode()
    if ssh_target == "auto":
        if os.geteuid() != 0 or not shutil.which("pct"):
            raise InstallError(translate("The installation runs on the Proxmox node itself, as root"))
        ssh_target = "local"
    if ssh_target == "local":
        with tempfile.TemporaryDirectory(prefix="proxmenux-rclone-") as directory:
            temporary = Path(directory)
            script_copy = temporary / remote_script.name
            publisher_copy = temporary / publisher.name
            template_copy = temporary / "template.json"
            deployment_copy = temporary / "deployment.json"
            shutil.copy2(remote_script, script_copy)
            shutil.copy2(publisher, publisher_copy)
            for helper in ('oci_ui.sh', 'oci_ui.py'):
                shutil.copy2(project_root / 'remote' / helper, temporary / helper)
            shutil.copy2(template_path, template_copy)
            deployment_copy.write_bytes(deployment_bytes)
            deployment_copy.chmod(0o600)
            return _stream_process(
                [
                    "bash",
                    str(script_copy),
                    str(template_copy),
                    str(deployment_copy),
                    "1" if dry_run else "0",
                ]
            )

    with io.BytesIO() as buffer:
        with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.GNU_FORMAT) as archive:
            archive.add(remote_script, arcname=remote_script.name)
            archive.add(publisher, arcname=publisher.name)
            for helper in ('oci_ui.sh', 'oci_ui.py'):
                archive.add(project_root / 'remote' / helper, arcname=helper)
            archive.add(template_path, arcname="template.json")
            info = tarfile.TarInfo("deployment.json")
            info.size = len(deployment_bytes)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(deployment_bytes))
        archive_bytes = buffer.getvalue()
    command = [
        "ssh",
        "-o",
        "StrictHostKeyChecking=accept-new",
        ssh_target,
        "tmp=$(mktemp -d /tmp/proxmenux-rclone.XXXXXX); trap 'rm -rf \"$tmp\"' EXIT; "
        f"tar -xzf - -C \"$tmp\"; bash \"$tmp/{remote_script.name}\" "
        f"\"$tmp/template.json\" \"$tmp/deployment.json\" {'1' if dry_run else '0'}",
    ]
    return _stream_process(command, archive_bytes)


# Only an explicitly observed installation reports its shell status. Keep it
# separate from the deployment and from the engine's application result.
_observed_exits = ContextVar("installer_exits", default=None)


@contextmanager
def observe_installer_exits(interruptions: list | None = None):
    """The signals received while the installer runs are added to
    `interruptions`, also when it finishes in spite of them."""
    exits = []
    token = _observed_exits.set((exits, [] if interruptions is None else interruptions))
    try:
        yield exits
    finally:
        _observed_exits.reset(token)


def _stream_process(command: list[str], standard_input: bytes | None = None) -> dict[str, Any] | None:
    """Relay the installer's output until it exits. Ctrl-C, a closed terminal
    or a stop request reach the installer, which rolls back what it created:
    this front end keeps reading until then, so the rollback is neither cut
    short by a closed pipe nor left without its files."""
    environment = os.environ.copy()
    environment["OCI_SPINNER"] = "1" if sys.stdout.isatty() else "0"
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE if standard_input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=False,
        env=environment,
    )
    interrupted: list[int] = []
    previous = {}

    def interrupt(number, _frame):
        interrupted.append(number)
        # The terminal signals the whole foreground group; a stop request
        # sent to this process alone is passed on.
        if number == signal.SIGTERM and process.poll() is None:
            try:
                process.send_signal(signal.SIGTERM)
            except OSError:
                pass

    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            previous[number] = signal.signal(number, interrupt)
    try:
        result = _relay_process(process, standard_input)
        return_code = process.wait()
        observed = _observed_exits.get()
        if observed is not None:
            observed[0].append(return_code)
            observed[1].extend(interrupted)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    if return_code != 0:
        if signal.SIGINT in interrupted:
            raise KeyboardInterrupt()
        raise InstallError(f"{translate('The installation ended with exit code')} {return_code}")
    return result


def _relay_process(process: subprocess.Popen, standard_input: bytes | None) -> dict[str, Any] | None:
    if standard_input is not None:
        assert process.stdin is not None
        try:
            process.stdin.write(standard_input)
            process.stdin.close()
        except BrokenPipeError:
            pass
    result: dict[str, Any] | None = None
    assert process.stdout is not None
    pending = b""
    binary_output = getattr(sys.stdout, "buffer", None)
    relaying = [True]

    def emit(data: bytes) -> None:
        if not relaying[0]:
            return
        try:
            if binary_output is not None:
                binary_output.write(data)
                binary_output.flush()
            else:
                sys.stdout.write(data.decode("utf-8", errors="replace"))
                sys.stdout.flush()
        except (OSError, ValueError):
            # The terminal is gone: the installer is still followed to its end.
            relaying[0] = False
            _silence_output()

    while True:
        chunk = os.read(process.stdout.fileno(), 1024)
        if not chunk:
            break
        pending += chunk
        while True:
            newline = pending.find(b"\n")
            carriage = pending.find(b"\r")
            separators = [position for position in (newline, carriage) if position >= 0]
            if not separators:
                break
            position = min(separators)
            raw_line = pending[:position]
            if pending[position : position + 2] == b"\r\n":
                separator = b"\n"
                pending = pending[position + 2 :]
            else:
                separator = pending[position : position + 1]
                pending = pending[position + 1 :]
            if raw_line.startswith(b"PROXMENUX_RESULT="):
                encoded = raw_line.split(b"=", 1)[1]
                result = json.loads(base64.b64decode(encoded).decode("utf-8"))
            else:
                emit(raw_line + separator)
    if pending:
        if pending.startswith(b"PROXMENUX_RESULT="):
            encoded = pending.split(b"=", 1)[1]
            result = json.loads(base64.b64decode(encoded).decode("utf-8"))
        else:
            emit(pending)
    process.stdout.close()
    return result


def _silence_output() -> None:
    try:
        null = os.open(os.devnull, os.O_WRONLY)
        for fd in (1, 2):
            os.dup2(null, fd)
        os.close(null)
    except OSError:
        pass

def detected_detector_devices(installer_profile, root=Path("/")):
    """Object detection devices the template accepts and this host has.

    A device is offered only when its node exists and, when the template names
    a vendor, the device behind it is from that vendor: an AMD NPU is also
    /dev/accel/accel0, and Frigate runs on Intel's only.
    """
    found = []
    for item in (installer_profile.get("object_detector") or {}).get("devices", []):
        pattern = re.compile(item["path_pattern"])
        for node in sorted((root / "dev").glob(item["host_glob"].removeprefix("/dev/"))):
            path = "/" + str(node.relative_to(root))
            if not pattern.fullmatch(path) or not node.is_char_device():
                continue
            vendor = item.get("sysfs_vendor")
            if vendor:
                sysfs = root / "sys/class" / item["sysfs_class"] / node.name / "device/vendor"
                try:
                    if sysfs.read_text().strip() != vendor:
                        continue
                except OSError:
                    continue
            found.append({**item, "host_path": path})
    return found


def configure_detector(installer_profile, devices, ui, root=Path("/")):
    """Offer the object detection devices found on the host; ask nothing when
    there are none. Returns the devices and the note that tells how to use it."""
    from .extra_devices import device_node
    attached = {device_node(item) for item in devices}
    candidates = [item for item in detected_detector_devices(installer_profile, root)
                  if item["host_path"] not in attached]
    if not candidates or any(item.get("id", "").startswith("detector-") for item in devices):
        return devices, []
    options = [("none", translate("No detector device (CPU)"))] + [
        (item["host_path"], f"{translate(item['label'])} ({item['host_path']})") for item in candidates]
    selected = ui.choose(translate(installer_profile["object_detector"].get("prompt", "Object detector")), options, "none")
    if selected is None:
        raise UserCancelled(translate("Device configuration cancelled"))
    chosen = next((item for item in candidates if item["host_path"] == selected), None)
    if chosen is None:
        return devices, []
    device = {"id": f"detector-{chosen['id']}", "kind": "character-device",
              "host_path": chosen["host_path"], "container_path": chosen["host_path"],
              "mode": "0660", "deny_write": False, "gid_strategy": "host-device-gid"}
    return [*devices, device], list(chosen.get("completion_notes", []))


def _profile_usable(profile: dict[str, Any], found: dict[str, Any]) -> bool:
    """Whether the host has what an acceleration profile needs: the NVIDIA
    runtime, a GPU of the vendor it is written for, a SoC GPU with the
    capability it asks for, the video encoder of a Raspberry Pi 4, or ROCm's
    compute device."""
    vendors = {"0x8086": "intel", "0x1002": "amd"}
    # An image published for some architectures only.
    architectures = profile.get("architectures")
    if architectures and found.get("arch") and found["arch"] not in architectures:
        return False
    # An image built for ROCm carries the kernels of some GPU generations
    # only; on an older one its compute process aborts.
    targets = profile.get("amd_gfx_targets")
    if targets and host.rocm_support(found.get("amd_gfx_target"), tuple(targets)) is None:
        return False
    # The same for a CUDA image built for newer NVIDIA generations only.
    if host.nvidia_below(profile.get("nvidia_min_compute_capability"), found.get("nvidia_gpus")):
        return False
    for request in profile.get("device_requests", []):
        if request.get("kind") == "nvidia-runtime":
            if not found["nvidia"]:
                return False
            continue
        if request.get("v4l2_encoder"):
            if not found.get("h264_encoder"):
                return False
            continue
        path = str(request.get("host_path_default") or "")
        if path == "/dev/kfd":
            if not Path(path).is_char_device():
                return False
        elif path.startswith("/dev/dri/"):
            if request.get("gpu_capability"):
                if not _soc_nodes(request, found):
                    return False
                continue
            wanted = [vendors[item] for item in request.get("drm_vendor_ids", []) if item in vendors] or list(vendors.values())
            if not any(found[vendor] for vendor in wanted):
                return False
    return True


def _gpu_profile(profile: dict[str, Any]) -> bool:
    """An acceleration profile that needs a GPU: the CPU one passes no device."""
    return bool(profile.get("device_requests"))


def unmet_gpu_requirement(installer_profile: dict[str, Any], found: dict[str, Any] | None = None) -> str | None:
    """Why this host cannot run an application that only runs on a GPU, or
    None. Read from the recipe: acceleration profiles without a CPU one, or
    a GPU device the application needs to start."""
    hardware = installer_profile.get("hardware_acceleration") or {}
    profiles = hardware.get("profiles") or []
    required = [item for item in installer_profile.get("device_requests", []) if item.get("required_for_runtime")]
    if not (profiles and all(_gpu_profile(item) for item in profiles)) and not required:
        return None
    found = found if found is not None else host.gpus()
    if profiles and all(_gpu_profile(item) for item in profiles) and not any(
            _profile_usable(item, found) for item in profiles):
        warning = (hardware.get("unsupported_gpu") or {}).get("warning")
        if warning:
            return translate(warning)
        return translate("This application only runs on a GPU, and this host has none of the ones it "
                         "supports: {gpus}.").format(gpus=", ".join(translate(item["label"]) for item in profiles))
    missing = [item for item in required if not _profile_usable({"device_requests": [item]}, found)]
    if missing:
        return translate("This application needs a device this host does not have: {devices}.").format(
            devices=", ".join(f"{translate(item.get('path_prompt') or item['id'])} "
                              f"({item.get('host_path_default') or item.get('kind')})" for item in missing))
    return None


def _profiles_for_other_architectures(profiles: list[dict[str, Any]], usable: list[dict[str, Any]],
                                      found: dict[str, Any]) -> list[str]:
    """The architectures of the profiles the GPU of the host could use but whose
    images are not published for the architecture of the host."""
    offered = {item["id"] for item in usable}
    left_out = [item for item in profiles if item["id"] not in offered and item.get("architectures")
                and _profile_usable({**item, "architectures": None}, found)]
    return sorted({architecture for item in left_out for architecture in item["architectures"]})


def _soc_nodes(request: dict[str, Any], found: dict[str, Any]) -> list[str]:
    """The render nodes of the SoC GPUs with the capability a request asks for."""
    capability = request.get("gpu_capability")
    return [gpu["render"] for gpu in found.get("soc") or [] if capability in gpu.get("capabilities", [])]


def nvidia_too_old_note(profiles: list[dict[str, Any]], usable: list[dict[str, Any]],
                        found: dict[str, Any]) -> str | None:
    """Why an NVIDIA profile is not offered when the GPU of the host is of an
    older generation than its image needs, or None."""
    offered = {item["id"] for item in usable}
    unknown = {**found, "nvidia_gpus": []}
    left_out = [item for item in profiles if item["id"] not in offered
                and item.get("nvidia_min_compute_capability") and _profile_usable(item, unknown)]
    if not left_out:
        return None
    minimum = min(host.compute_capability(item["nvidia_min_compute_capability"]) or (0, 0) for item in left_out)
    gpus = ", ".join(f"{item['name']} ({item['compute_capability']})" for item in found.get("nvidia_gpus") or [])
    return translate("The NVIDIA acceleration of this application needs a GPU with CUDA compute capability "
                     "{minimum} or newer, and this host has {gpus}, so it is not offered.").format(
        minimum=f"{minimum[0]}.{minimum[1]}", gpus=gpus)


def confirm_experimental_rocm(ui) -> bool:
    """What using ROCm means on a GPU it does not support officially, said
    before the larger image is downloaded."""
    return ui.confirm(
        f"{host.amd_gpu_name()}\n\n"
        + translate("ROCm does not support this GPU officially. The application can use it by presenting it as "
                    "another generation of its family: it is faster than the CPU, but under load the GPU can stop "
                    "responding, and then the application does not answer until its container is restarted. The "
                    "ROCm image is also larger than the others.")
        + "\n\n" + translate("If it does not work well, the acceleration can be changed back from Manage installed "
                               "OCI applications, without reinstalling.")
        + "\n\n" + translate("Use the GPU with ROCm anyway?"), False)


def drm_nodes(request: dict[str, Any], found: dict[str, Any]) -> list[str]:
    """The render nodes of the host a request accepts, by the vendor of their
    GPU or by what the GPU of a SoC can do."""
    if request.get("gpu_capability"):
        return _soc_nodes(request, found)
    return [node for vendor_id, vendor in (("0x8086", "intel"), ("0x1002", "amd"))
            if vendor_id in request.get("drm_vendor_ids", []) for node in found[vendor]]


def choose_render_nodes(item, available, attached_nodes, found, ui) -> list[str]:
    """The GPUs an application gets, chosen among those of the host: the ones
    it has now, or all of them when it has none."""
    names = host.drm_gpu_labels(available)
    options = ReadableTags((node, names.get(node) or ("Intel" if node in found["intel"] else "AMD"))
                           for node in available)
    chosen = ui.checklist(translate(item["path_prompt"]), options,
                          [node for node in available if node in attached_nodes] or available)
    if not chosen:
        raise AnswerError(translate("Choose at least one GPU"))
    return chosen


def configure_acceleration(installer_profile, environment, unprivileged, ui, mode=ADVANCED_MODE,
                           found=None, attached_nodes=()):
    """The devices and variables of the acceleration the user chooses. A
    container that already exists passes the GPUs of the host it was compared
    with and the render nodes it has, which are the ones proposed."""
    advanced = mode != DEFAULT_MODE
    devices: list[dict[str, Any]] = []
    selected_hardware_profile: str | None = None
    selected_profile: dict[str, Any] | None = None
    profile_device_requests: list[dict[str, Any]] = []
    post_start_configurations: list[dict[str, Any]] = []
    hardware = installer_profile.get("hardware_acceleration")
    if hardware:
        profiles = hardware.get("profiles", [])
        default_profile = hardware.get("default", profiles[0]["id"] if profiles else None)
        # Only what this host can run is offered; the profile already in use
        # stays in the list so a recreation never loses it.
        found = host.gpus() if found is None else found
        # A recipe can ask to come with the GPU of the host already chosen,
        # the first of its list the host can run, instead of the CPU.
        for wanted in hardware.get("preselect_detected", []):
            profile = next((item for item in profiles if item["id"] == wanted), None)
            if profile and _profile_usable(profile, found):
                default_profile = wanted
                break
        usable = [item for item in profiles
                  if item["id"] == default_profile or _profile_usable(item, found)]
        experimental = {item["id"] for item in usable if item.get("amd_gfx_targets") and host.rocm_support(
            found.get("amd_gfx_target"), tuple(item["amd_gfx_targets"])) == "experimental"}
        options = [(item["id"], item["label"]) for item in usable]
        # A Selkies application keeps the CPU in the default installation,
        # unless its recipe asks for the GPU choice there too.
        asked = (advanced or not installer_profile.get("selkies")
                 or installer_profile["selkies"].get("gpu_prompt") == "every-mode")
        too_old = nvidia_too_old_note(profiles, usable, found)
        if asked and len(usable) < len(profiles) and len(usable) == 1 and not _gpu_profile(usable[0]):
            # Nothing but the CPU is left: say why there is nothing to choose.
            # A recipe whose image cannot use the AMD or Intel GPU the host
            # has says so, and what to install for it instead.
            unsupported = (hardware.get("unsupported_gpu") or {}).get("warning")
            if unsupported and (found.get("amd") or found.get("intel") or too_old):
                text = translate(unsupported)
            elif too_old:
                # The note already names the GPU the host has; "no usable GPU" would contradict it.
                text = ""
            elif other_architecture := _profiles_for_other_architectures(profiles, usable, found):
                text = translate("The GPU of this host, {gpus}, needs images of this application that are "
                                 "published for {architectures} only, not for {architecture}. The application "
                                 "will be installed without hardware acceleration.").format(
                    gpus=", ".join(name for vendor, name in (("intel", "Intel"), ("amd", "AMD"),
                                                             ("nvidia", "NVIDIA")) if found.get(vendor)),
                    architectures=", ".join(other_architecture), architecture=found["arch"])
            elif found.get("soc"):
                text = translate("The GPU of this host, {gpus}, renders graphics, but none of the GPU options of "
                                 "this application supports it. The application will be installed without "
                                 "hardware acceleration.").format(gpus=host.soc_gpu_names(found))
            else:
                text = translate("No usable GPU was found on this host. The application will be installed "
                                 "without hardware acceleration.")
            ui.message("\n\n".join(part for part in (too_old, text) if part))
            asked = False
        elif asked and too_old:
            ui.message(too_old)
            # The one GPU option left is the one this host can run: nothing to choose.
            asked = len(usable) > 1
        while True:
            selected_hardware_profile = (
                ui.choose(
                    translate(hardware.get("prompt", "Hardware acceleration")),
                    [(tag, translate(label) + (f" — {translate('experimental on this GPU')}" if tag in experimental else ""))
                     for tag, label in options],
                    default_profile,
                ) if asked else default_profile
            )
            if selected_hardware_profile is None:
                raise UserCancelled(translate("Acceleration configuration cancelled"))
            # The profile an application already uses is not asked about again.
            if (selected_hardware_profile not in experimental or not asked
                    or selected_hardware_profile == default_profile or confirm_experimental_rocm(ui)):
                break
        selected_profile = next(
            (item for item in profiles if item["id"] == selected_hardware_profile),
            None,
        )
        if selected_profile is None:
            raise InstallError(translate("Invalid acceleration profile"))
        profile_device_requests = [
            {**item, "selected_by_hardware_profile": True}
            for item in selected_profile.get("device_requests", [])
        ]
        profile_environment = list(selected_profile.get("environment", []))
        if selected_hardware_profile in experimental:
            profile_environment.append({"name": "HSA_OVERRIDE_GFX_VERSION",
                                        "value": host.rocm_override(found.get("amd_gfx_target"))})
        for env_item in profile_environment:
            environment = [
                entry for entry in environment if entry["name"] != env_item["name"]
            ]
            environment.append(
                {
                    "name": env_item["name"],
                    "value": str(env_item["value"]),
                    "sensitive": bool(env_item.get("sensitive", False)),
                }
            )
        for configuration in selected_profile.get("post_start_configurations", []):
            prompt = (translate(configuration["enable_prompt"]) if configuration.get("enable_prompt")
                      else f"{translate('Apply configuration')} {configuration['id']}")
            enabled = (ui.confirm(prompt, configuration.get("enabled_default", True)) if advanced
                       else configuration.get("enabled_default", True))
            if enabled:
                post_start_configurations.append(copy.deepcopy(configuration))

    device_requests = [
        *installer_profile.get("optional_devices", []),
        *installer_profile.get("device_requests", []),
        *profile_device_requests,
    ]
    for item in device_requests:
        if (not item.get("selected_by_hardware_profile") and not item.get("required_for_runtime")
                and not item.get("drm_vendor_ids") and not item.get("gpu_capability")
                and str(item.get("host_path_default", "")).startswith("/dev/dri/renderD")):
            # A render node with no GPU named is for VA-API, which the GPU of a
            # SoC does not have: it is not offered when that is the only GPU.
            found = host.gpus() if found is None else found
            if found.get("soc") and not found["intel"] and not found["amd"]:
                continue
        enabled = item.get("selected_by_hardware_profile", False) or (
            ui.confirm(translate(item["enable_prompt"]), item.get("enabled_default", False)) if advanced
            else item.get("enabled_default", False) or item.get("required_for_runtime", False))
        if not enabled:
            if item.get("required_for_runtime"):
                raise UserCancelled(f"{translate('This variant requires the device')} {item['id']}")
            continue
        kind = item.get("kind", "character-device")
        if kind == "nvidia-runtime":
            device = {
                "id": item["id"],
                "kind": kind,
                "device_selection": item.get("device_selection", "all-requested-by-compose"),
                "runtime_mode": "dynamic" if unprivileged else "static",
            }
            if not unprivileged:
                ui.message(translate("Dynamic NVIDIA is only validated for unprivileged containers. This profile "
                                     "uses static mounts and must be recreated after the host driver changes."))
            if item.get("append_host_device_gid_to_environment"):
                device["append_host_device_gid_to_environment"] = item[
                    "append_host_device_gid_to_environment"
                ]
            devices.append(device)
        else:
            # The render node proposed is one of the GPU the profile is for;
            # renderD128 is not always it on a host with two GPUs.
            if found is None and (item.get("drm_vendor_ids") or item.get("gpu_capability")):
                found = host.gpus()
            nodes = drm_nodes(item, found) if found else []
            if str(item.get("host_path_default", "")).startswith("/dev/dri/renderD"):
                current = next((node for node in attached_nodes if node in nodes or not nodes), None)
                if current:
                    item = {**item, "host_path_default": current}
            if nodes and item["host_path_default"] not in nodes:
                item = {**item, "host_path_default": nodes[0]}
            from .extra_devices import by_identity, choose_usb_device, device_node
            attached = {device_node(device) for device in devices}
            if item.get("select_render_nodes"):
                available = sorted(set(nodes) - attached)
                if not available:
                    raise ValueError(translate("No Intel or AMD GPU was found on this host. Choose another "
                                               "acceleration option."))
                host_paths = (choose_render_nodes(item, available, attached_nodes, found, ui)
                              if advanced and len(available) > 1 else available)
                if not set(host_paths) <= set(available):
                    raise InstallError(translate("Invalid acceleration profile"))
            elif item.get("v4l2_encoder"):
                # One node, found by its driver: there is nothing to choose.
                host_paths = [(found or {}).get("h264_encoder") or item["host_path_default"]]
            elif item.get("purpose") == "ups":
                item = ups_device_request(item, advanced)
                host_paths = ups_paths(item, advanced, ui, attached)
            elif not advanced and item.get("purpose") in ("serial", "user-selected-device"):
                host_paths = default_serial_paths(item, ui, attached)
            elif not advanced:
                host_paths = [item["host_path_default"]]
            elif item.get("purpose") in ("serial", "user-selected-device"):
                host_paths = [choose_usb_device(ui, translate(item["path_prompt"]), item["host_path_default"], attached)]
            else:
                host_paths = [ui.ask(translate(item["path_prompt"]), item["host_path_default"])]
            for number, host_path in enumerate(host_paths, 1):
                container_path = (
                    host_path
                    if item.get("container_path_strategy") == "same-as-host"
                    else item.get("container_path", host_path)
                )
                device = {
                    "id": item["id"] if number == 1 else f'{item["id"]}-{number}',
                    "kind": kind,
                    "host_path": host_path,
                    "container_path": container_path,
                    "mode": item.get("mode", "0660"),
                    "deny_write": item.get("deny_write", False),
                    "gid_strategy": item.get("gid_strategy", "host-device-gid"),
                }
                if item.get("append_host_device_gid_to_environment"):
                    device["append_host_device_gid_to_environment"] = item[
                        "append_host_device_gid_to_environment"
                    ]
                if item.get("drm_vendor_ids"):
                    device["drm_vendor_ids"] = item["drm_vendor_ids"]
                if item.get("gpu_capability"):
                    # The GPU of a SoC is identified by the kernel driver of the node chosen.
                    gpus = [gpu for gpu in found.get("soc") or []
                            if item["gpu_capability"] in gpu.get("capabilities", [])]
                    device["drm_drivers"] = sorted({gpu["driver"] for gpu in gpus if gpu["render"] == host_path}
                                                   or {gpu["driver"] for gpu in gpus})
                if item.get("uid_from_environment"):
                    name = item["uid_from_environment"]
                    uid = next((entry["value"] for entry in environment if entry["name"] == name), "")
                    if not re.fullmatch(r"[0-9]+", str(uid)) or int(uid) >= 4294967295:
                        raise InstallError(f"{name}: {translate('must contain a valid numeric UID for the GPU')}")
                    device["uid"] = int(uid)
                elif "uid" in item:
                    # An image whose application runs as one fixed user.
                    uid = item["uid"]
                    if isinstance(uid, bool) or not isinstance(uid, int) or not 0 <= uid < 4294967295:
                        raise InstallError(f"{item['id']}: {translate('must contain a valid numeric UID for the GPU')}")
                    device["uid"] = uid
                try:
                    device = by_identity(device)
                except ValueError as error:
                    raise InstallError(str(error)) from None
                if item.get("purpose") == "ups" and device.get("kind") == "usb":
                    device["nut_driver"] = ups_driver(device, advanced, ui)
                devices.append(device)
            if item.get("purpose") == "ups":
                environment = ups_environment(devices, environment, ui)
        for env_item in item.get("environment", []):
            selected = (ui.choose(translate(env_item["prompt"]),
                                  [(value, value) for value in env_item["choices"]],
                                  env_item.get("default")) if advanced else env_item.get("default"))
            if selected is None:
                raise UserCancelled(translate("Device configuration cancelled"))
            if selected in env_item.get("omit_values", []):
                continue
            environment = [entry for entry in environment if entry["name"] != env_item["name"]]
            environment.append(
                {"name": env_item["name"], "value": selected, "sensitive": False}
            )

    device_paths = {
        item["id"]: item.get("container_path")
        for item in devices
        if item.get("container_path")
    }
    # LSIO's native permission init needs explicit paths for PVE devN mounts:
    # recursive find -type c can see the regular-file mountpoint d_type instead.
    for name, identifiers in (selected_profile or {}).get("environment_from_devices", {}).items():
        paths = [device_paths.get(identifier) for identifier in identifiers]
        if not paths or any(
            not path or not re.fullmatch(r"/dev/[A-Za-z0-9_/.-]+", path)
            or ".." in path.split("/") for path in paths
        ):
            raise InstallError(f"{translate('Invalid device paths for')} {name}")
        environment = [entry for entry in environment if entry["name"] != name]
        environment.append({"name": name, "value": " ".join(paths), "sensitive": False})
    for configuration in post_start_configurations:
        for setting, value in list(configuration.get("settings", {}).items()):
            if not isinstance(value, dict) or "device_path_from" not in value:
                continue
            device_id = value["device_path_from"]
            device_path = device_paths.get(device_id)
            if not device_path:
                raise InstallError(
                    f"{configuration['id']}: {translate('this configuration needs the device')} {device_id}"
                )
            configuration["settings"][setting] = device_path

    return devices, selected_hardware_profile, post_start_configurations, environment
