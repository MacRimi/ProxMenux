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

    # The host engine can be older than the Monitor.
    if hasattr(oci_catalog_installed, "installation_inventory"):
        installed, pending = oci_catalog_installed.installation_inventory()
    else:
        installed, pending = oci_catalog_installed.installed(), set()
    if any(not isinstance(group, set) or not all(isinstance(key, str) and key for key in group)
           for group in (installed, pending)):
        raise ValueError("Invalid OCI inventory")
    # Pin one snapshot and never ask load_index() to fetch a missing index.
    catalog = Catalog(engine)
    entries = json.loads(catalog.index_path.read_text(encoding="utf-8"))["applications"]
    if not isinstance(entries, list):
        raise ValueError("Invalid OCI catalog")
    # Older engines have the interactive wizard but no batch runner.
    try:
        from proxmenux_oci.install_queue import modes
    except ImportError:
        modes = None
    supported = {}
    selected = set(slugs)
    recipes = {}
    for entry in entries:
        slug = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(slug, str) or slug not in selected:
            continue
        if entry.get("hidden") or not entry.get("automatic_install_candidate"):
            continue
        try:
            # Like catalog validation, compose only the requested items. The
            # wizard reads the curated source and overlay, not just the index.
            template = catalog._compose_item(entry)
            ui = template["catalog_ui"]
            # The menu filters after applying overlays. Check the actual host
            # too, since the amd64 menu also lists ARM-only images.
            architectures = ui["architectures"]
            candidate = dict(ui, automatic_install_candidate=template["compatibility"]["automatic_install_candidate"])
            if (not isinstance(architectures, list) or not _installable([candidate])
                    or _host_architecture() not in architectures):
                continue
            profile = template["proxmox"].get("installer_profile") or {}
            if not is_multi_container(template) and unmet_gpu_requirement(profile):
                continue
            key = template["id"]
            if isinstance(key, str) and key:
                recipes[slug] = key
                if modes and slug.casefold() != "tailscale-gateway":
                    supported[slug] = modes(template)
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
        elif recipe in pending:
            # Retry on the next preview. An incomplete install cannot clear a queue item.
            states.append("unavailable")
        else:
            states.append("needs_input")  # Even the default wizard asks questions.
        if recipe:
            seen.add(recipe)
    return [{"status": state, "queue_modes": supported.get(slug, []) if state == "needs_input" else []}
            for slug, state in zip(slugs, states)]


if __name__ == "__main__":
    print(json.dumps(preview(Path(sys.argv[1]), sys.argv[2:])))
