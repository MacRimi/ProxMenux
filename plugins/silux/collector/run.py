#!/usr/bin/env python3
"""Collector of the Silux plugin: runs `silux --json` and keeps what the
Hardware page shows, in the result format of ProxMenux Monitor plugins."""
import json
import os
import subprocess
import sys
import tempfile

SILUX = "/opt/silux/AppRun"


def ghz(hz):
    return round(hz / 1e9, 2) if isinstance(hz, (int, float)) and hz else None


def one(value, digits=1):
    return round(value, digits) if isinstance(value, (int, float)) else None


def reading(value, unit):
    return f"{one(value)} {unit}".strip() if isinstance(value, (int, float)) else None


def main():
    if not os.path.exists(SILUX):
        print(json.dumps({"schema": 1, "status": "error", "message": "Silux is not installed in /opt/silux"}))
        return
    scratch = tempfile.mkdtemp()
    env = dict(os.environ, HOME=scratch, XDG_CACHE_HOME=scratch, XDG_CONFIG_HOME=scratch, LANG="C.UTF-8")
    output = subprocess.run([SILUX, "--json"], capture_output=True, text=True, timeout=25, env=env, check=True).stdout
    data = json.loads(output)
    cpu, board, platform = data.get("cpu") or {}, data.get("board") or {}, data.get("platform") or {}
    types = cpu.get("types") or [{}]
    main_type = types[0]
    clocks = main_type.get("clocks") or {}
    power = cpu.get("power") or {}
    cores = " + ".join(f"{t.get('cores')}{'P' if t.get('key') == 'performance' else 'E' if t.get('key') == 'efficiency' else ''}"
                       for t in types if t.get("cores")) if len(types) > 1 else str(cpu.get("total_cores") or "")
    limits = " / ".join(f"{one(power.get(k), 0):g} W" for k in ("limit_long_w", "limit_short_w") if isinstance(power.get(k), (int, float)))
    array = data.get("memory_array") or {}
    modules = [m for m in data.get("modules") or [] if m.get("populated")]
    values = {
        "cpu_model": (main_type.get("brand") or "").replace("(R)", "").replace("(TM)", "") or None,
        "cpu_codename": main_type.get("codename"),
        "cpu_technology": main_type.get("technology"),
        "cpu_cores": f"{cores} · {cpu.get('total_threads')} threads" if cpu.get("total_threads") else cores or None,
        "cpu_base_ghz": ghz(clocks.get("base_hz")),
        "cpu_turbo_ghz": ghz(clocks.get("max_turbo_hz") or clocks.get("max_hz")),
        "cpu_governor": clocks.get("governor"),
        "cpu_microcode": main_type.get("microcode"),
        "cpu_power_w": one(power.get("package_w")),
        "cpu_limits": limits or None,
        "cpu_temp_c": one(cpu.get("package_temp_c")),
        "cpu_usage": one(cpu.get("usage_percent")),
        "memory_slots": f"{len(modules)} / {array.get('slots')}" if array.get("slots") else None,
        "memory_max_bytes": array.get("max_capacity_bytes"),
        "bios": " ".join(v for v in (board.get("bios_vendor"), board.get("bios_version")) if v) or None,
        "bios_date": board.get("bios_date"),
        "uefi": board.get("firmware_uefi"),
        "secure_boot": board.get("secure_boot"),
        "tpm": board.get("tpm_version"),
        "chipset": board.get("chipset_full") or board.get("chipset"),
        "virtualization": " · ".join(v for v in (platform.get("virtualization_kind"), platform.get("virtualization")) if v) or None,
        "iommu_groups": platform.get("iommu_groups"),
    }
    rows = {
        "modules": [{
            "locator": m.get("locator"), "size": m.get("size_bytes"), "type": m.get("type"),
            "speed": m.get("configured_mts") or m.get("speed_mts"), "maker": m.get("maker") or m.get("manufacturer"),
            "part": m.get("part_number"),
            "voltage": one(m["voltage_configured_mv"] / 1000, 2) if isinstance(m.get("voltage_configured_mv"), (int, float)) else None,
        } for m in modules],
        "sensors": [{
            "device": s.get("device"), "sensor": s.get("label"), "reading": reading(s.get("value"), s.get("unit") or ""),
            "high": reading(s.get("high"), s.get("unit") or ""), "critical": reading(s.get("critical"), s.get("unit") or ""),
        } for s in data.get("sensors") or []
            if s.get("kind") in ("temperature", "power", "fan", "voltage")
            and s.get("plausible") and not s.get("placeholder") and not s.get("mirror_of")],
    }
    alarms = [f"{s.get('device')} {s.get('label')}" for s in data.get("sensors") or [] if s.get("alarm")]
    print(json.dumps({"schema": 1, "status": "warning" if alarms else "ok",
                      "message": ("Alarm: " + ", ".join(alarms[:3])) if alarms else "",
                      "values": values, "rows": rows}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # The Monitor shows the reason and keeps the last reading.
        print(f"silux: {exc.__class__.__name__}: {str(exc)[:200]}", file=sys.stderr)
        sys.exit(1)
