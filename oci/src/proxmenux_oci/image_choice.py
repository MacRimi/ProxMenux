"""Applications published as several images of one repository, such as the
desktops of Webtop: the installation asks which one, in every mode, and the
image reference of the installation keeps it for its updates.

The recipe declares them in proxmox.installer_profile.image_choices:

    {"prompt": "...", "default": "latest",
     "choices": [{"tag": "latest", "name": "..."},
                 {"tag": "alpine-xfce", "name": "...",
                  "hardware_profiles": ["none", "vaapi"],
                  "without_environment": ["PIXELFLUX_WAYLAND"]}]}

A choice can narrow the GPU profiles its image supports and leave out
variables of those profiles it does not understand.
"""
from __future__ import annotations

import copy
import re
from typing import Any

from .i18n import translate
from .ui import UserCancelled

TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


class ImageChoiceError(ValueError):
    pass


def offered(template: dict[str, Any]) -> dict[str, Any] | None:
    """The image choices of a recipe, checked, or None when it has none."""
    declared = template.get("proxmox", {}).get("installer_profile", {}).get("image_choices")
    if not declared:
        return None
    choices = declared.get("choices") if isinstance(declared, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ImageChoiceError("image_choices: no choices")
    tags = [item.get("tag") if isinstance(item, dict) else None for item in choices]
    if any(not isinstance(tag, str) or not TAG.fullmatch(tag) for tag in tags) or len(set(tags)) != len(tags):
        raise ImageChoiceError("image_choices: invalid or duplicate tags")
    if declared.get("default", tags[0]) not in tags:
        raise ImageChoiceError("image_choices: the default is not among the choices")
    return declared


def _image(template: dict[str, Any]) -> dict[str, Any]:
    return template["container_contract"]["image"]


def selected(template: dict[str, Any]) -> dict[str, Any] | None:
    """The choice the image reference of the template names."""
    declared = offered(template)
    if not declared:
        return None
    tag = _image(template).get("tag")
    return next((item for item in declared["choices"] if item["tag"] == tag), None)


def apply(template: dict[str, Any], tag: str) -> None:
    """Point the template at the image of one choice."""
    declared = offered(template)
    if not declared or not any(item["tag"] == tag for item in declared["choices"]):
        raise ImageChoiceError(f"image_choices: {tag} is not offered")
    image = _image(template)
    image["tag"] = tag
    image["reference"] = f"{image['repository']}:{tag}"


def ask(template: dict[str, Any], ui) -> str | None:
    """Ask which image to install and point the template at it."""
    declared = offered(template)
    if not declared:
        return None
    default = declared.get("default", declared["choices"][0]["tag"])
    label = translate(declared.get("prompt") or "Image to install")
    # The names are proper names, such as "XFCE · Alpine": shown as written.
    tag = ui.choose(label, [(item["tag"], item.get("name") or item["tag"])
                            for item in declared["choices"]], default)
    if tag is None:
        raise UserCancelled(label)
    apply(template, tag)
    return tag


def keep(previous: dict[str, Any], template: dict[str, Any]) -> None:
    """A newer recipe of an installed application keeps the image chosen."""
    if not offered(template):
        return
    tag = _image(previous).get("tag") if previous.get("container_contract", {}).get("image") else None
    if tag and any(item["tag"] == tag for item in offered(template)["choices"]):
        apply(template, tag)


def restrict(installer_profile: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    """The installer profile with only what the chosen image supports."""
    choice = selected(template)
    hardware = installer_profile.get("hardware_acceleration")
    if not choice or not hardware:
        return installer_profile
    allowed = choice.get("hardware_profiles")
    dropped = set(choice.get("without_environment") or [])
    if allowed is None and not dropped:
        return installer_profile
    profile = copy.deepcopy(installer_profile)
    profiles = [item for item in profile["hardware_acceleration"].get("profiles", [])
                if allowed is None or item.get("id") in allowed]
    for item in profiles:
        if "environment" in item:
            item["environment"] = [entry for entry in item["environment"] if entry.get("name") not in dropped]
    profile["hardware_acceleration"]["profiles"] = profiles
    if profile["hardware_acceleration"].get("default") not in {item.get("id") for item in profiles} and profiles:
        profile["hardware_acceleration"]["default"] = profiles[0]["id"]
    return profile
