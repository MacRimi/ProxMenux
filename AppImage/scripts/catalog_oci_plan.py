"""Read the host OCI engine in a separate process, as for the catalog itself."""
import json
from pathlib import Path
import sys


def preview(engine, slugs):
    sys.path[:0] = [str(engine / "remote"), str(engine / "src")]
    import oci_catalog_installed
    from proxmenux_oci.catalog import Catalog, is_multi_container
    from proxmenux_oci.cli import _host_architecture, _installable
    from proxmenux_oci.converter import ConversionError
    from proxmenux_oci.installer import unmet_gpu_requirement

    installed = oci_catalog_installed.installed()
    if not isinstance(installed, set) or not all(isinstance(key, str) and key for key in installed):
        raise ValueError("Invalid OCI inventory")
    # Pin one snapshot and never ask load_index() to fetch a missing index.
    catalog = Catalog(engine)
    entries = json.loads(catalog.index_path.read_text(encoding="utf-8"))["applications"]
    if not isinstance(entries, list):
        raise ValueError("Invalid OCI catalog")
    selected = set(slugs)
    recipes = {}
    for entry in _installable(entries):
        slug = entry["id"]
        if slug not in selected:
            continue
        try:
            # Like catalog validation, compose only the requested items. The
            # wizard reads the curated source and overlay, not just the index.
            template = catalog._compose_item(entry)
            ui = template["catalog_ui"]
            if (not template["compatibility"]["automatic_install_candidate"] or ui.get("hidden")
                    or _host_architecture() not in ui["architectures"]):
                continue
            profile = template["proxmox"].get("installer_profile") or {}
            if not is_multi_container(template) and unmet_gpu_requirement(profile):
                continue
            key = template["id"]
            if isinstance(key, str) and key:
                recipes[slug] = key
        except (ConversionError, FileNotFoundError, KeyError, TypeError, ValueError):
            continue  # A broken recipe must never appear in the interactive list.

    seen = set()
    states = []
    for slug in slugs:
        recipe = recipes.get(slug)
        if not recipe:
            states.append("unavailable")
        elif recipe in seen:
            states.append("duplicate")
        elif recipe in installed:
            states.append("installed")
        else:
            states.append("needs_input")  # Even the default wizard asks questions.
        if recipe:
            seen.add(recipe)
    return states


if __name__ == "__main__":
    print(json.dumps(preview(Path(sys.argv[1]), sys.argv[2:])))
