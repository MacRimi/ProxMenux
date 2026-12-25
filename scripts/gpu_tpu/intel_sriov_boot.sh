#!/bin/bash
# ==========================================================
# ProxMenux - Intel iGPU SR-IOV boot helper
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : GPL-3.0
# Version     : 1.0
# ==========================================================
# Run by proxmenux-igpu-sriov.service before the guests start:
#   start        create the virtual functions recorded in the state file
#   status-json  print the current status as JSON
# Sourced by intel_igpu_sriov.sh for the same state and status logic.
# ==========================================================

SRIOV_BASE_DIR="/usr/local/share/proxmenux"
SRIOV_STATE_FILE="${PMX_SRIOV_STATE_FILE:-$SRIOV_BASE_DIR/igpu-sriov.conf}"
SRIOV_STATUS_FILE="${PMX_SRIOV_STATUS_FILE:-$SRIOV_BASE_DIR/igpu-sriov-status.json}"
SRIOV_PCI_SYSFS="${PMX_SRIOV_SYSFS:-/sys/bus/pci/devices}"
SRIOV_CMDLINE_FILE="${PMX_SRIOV_CMDLINE:-/proc/cmdline}"
SRIOV_PROC_STAT="${PMX_SRIOV_PROC_STAT:-/proc/stat}"
SRIOV_DRI_BYPATH="${PMX_SRIOV_DRI_BYPATH:-/dev/dri/by-path}"
SRIOV_PLATFORMS_FILE="${PMX_SRIOV_PLATFORMS:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/intel_sriov_platforms.json}"
SRIOV_DEFAULT_PF="0000:00:02.0"
SRIOV_UNIT_NAME="proxmenux-igpu-sriov.service"
SRIOV_UNIT_FILE="${PMX_SRIOV_UNIT_FILE:-/etc/systemd/system/$SRIOV_UNIT_NAME}"
SRIOV_BOOT_HELPER_PATH="$SRIOV_BASE_DIR/scripts/gpu_tpu/intel_sriov_boot.sh"
SRIOV_DRIVER_WAIT="${PMX_SRIOV_DRIVER_WAIT:-60}"

# Values of the state file, read as data and never sourced.
_sriov_state_get() {
    local key="$1" file="${2:-$SRIOV_STATE_FILE}" line value
    [[ -f "$file" ]] || return 1
    line=$(grep -m1 -E "^${key}=" "$file" 2>/dev/null) || return 1
    value="${line#*=}"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
    printf '%s\n' "$value"
}

_sriov_state_exists() {
    local pf="${1:-}" recorded
    [[ -f "$SRIOV_STATE_FILE" ]] || return 1
    [[ -z "$pf" ]] && return 0
    recorded=$(_sriov_state_get PF) || return 1
    [[ "$recorded" == "$pf" ]]
}

_sriov_pf_driver() {
    local link="$SRIOV_PCI_SYSFS/${1:-$SRIOV_DEFAULT_PF}/driver"
    if [[ -L "$link" ]]; then
        basename "$(readlink "$link")"
    else
        echo "none"
    fi
}

_sriov_device_id() {
    local id
    id=$(cat "$SRIOV_PCI_SYSFS/${1:-$SRIOV_DEFAULT_PF}/device" 2>/dev/null) || return 1
    id="${id#0x}"
    printf '%s\n' "${id,,}"
}

_sriov_total_vfs() {
    local n
    n=$(cat "$SRIOV_PCI_SYSFS/${1:-$SRIOV_DEFAULT_PF}/sriov_totalvfs" 2>/dev/null) || { echo 0; return; }
    [[ "$n" =~ ^[0-9]+$ ]] && echo "$n" || echo 0
}

_sriov_active_vfs() {
    local n
    n=$(cat "$SRIOV_PCI_SYSFS/${1:-$SRIOV_DEFAULT_PF}/sriov_numvfs" 2>/dev/null) || { echo 0; return; }
    [[ "$n" =~ ^[0-9]+$ ]] && echo "$n" || echo 0
}

# The virtual functions of a PF, one BDF per line, in VF order.
_sriov_list_vfs() {
    local pf="${1:-$SRIOV_DEFAULT_PF}" link
    local dir="$SRIOV_PCI_SYSFS/$pf"
    for link in "$dir"/virtfn*; do
        [[ -L "$link" ]] || continue
        printf '%s %s\n' "${link##*virtfn}" "$(basename "$(readlink "$link")")"
    done | sort -n | awk '{print $2}'
}

# The platform name of an Intel device id, empty when SR-IOV is not listed for it.
_sriov_platform_name() {
    local id="${1,,}"
    [[ "$id" =~ ^[0-9a-f]{4}$ && -f "$SRIOV_PLATFORMS_FILE" ]] || return 0
    if command -v jq >/dev/null 2>&1; then
        jq -r --arg id "$id" 'first(.platforms[] | select(.device_ids | index($id)) | .name) // empty' \
            "$SRIOV_PLATFORMS_FILE" 2>/dev/null
    elif command -v python3 >/dev/null 2>&1; then
        python3 -I -c 'import json,sys
d=json.load(open(sys.argv[1]))
print(next((p["name"] for p in d["platforms"] if sys.argv[2] in p["device_ids"]), ""))' \
            "$SRIOV_PLATFORMS_FILE" "$id" 2>/dev/null
    fi
}

_sriov_platform_verified() {
    local id="${1,,}"
    command -v jq >/dev/null 2>&1 || return 1
    [[ "$(jq -r --arg id "$id" 'first(.platforms[] | select(.device_ids | index($id)) | .verified) // false' \
        "$SRIOV_PLATFORMS_FILE" 2>/dev/null)" == "true" ]]
}

# Whether every token is on the running kernel's command line.
_sriov_tokens_in_cmdline() {
    local token cmdline
    cmdline=" $(cat "$SRIOV_CMDLINE_FILE" 2>/dev/null) "
    for token in $1; do
        [[ "$cmdline" == *" $token "* ]] || return 1
    done
    return 0
}

# The DRM node of a PCI device (card or render), from its stable by-path link.
_sriov_drm_node() {
    local pf="$1" kind="$2" link="$SRIOV_DRI_BYPATH/pci-$1-$2"
    [[ -L "$link" ]] || return 1
    basename "$(readlink "$link")"
}

# Whether SR-IOV was enabled after the running kernel booted.
_sriov_enabled_this_boot() {
    local enabled booted
    enabled=$(_sriov_state_get ENABLED_AT) || return 1
    enabled=$(date -d "$enabled" +%s 2>/dev/null) || return 1
    booted=$(awk '$1 == "btime" {print $2; exit}' "$SRIOV_PROC_STAT" 2>/dev/null)
    [[ "$booted" =~ ^[0-9]+$ ]] && (( enabled > booted ))
}

# Health of the managed setup:
#   not_configured | pending_reboot | inactive_driver | vf_failed | active
# vf_failed: the iGPU is on xe but none of the configured VFs exist.
_sriov_health() {
    local pf tokens configured
    _sriov_state_exists || { echo "not_configured"; return; }
    pf=$(_sriov_state_get PF)
    tokens=$(_sriov_state_get TOKENS)
    configured=$(_sriov_state_get VFS)
    if ! _sriov_tokens_in_cmdline "$(_sriov_state_get REQUIRED_TOKENS || echo "$tokens")"; then
        echo "pending_reboot"
    elif [[ "$(_sriov_pf_driver "$pf")" != "xe" ]]; then
        echo "inactive_driver"
    elif [[ "$configured" =~ ^[1-9][0-9]*$ ]] && (( $(_sriov_active_vfs "$pf") == 0 )); then
        if _sriov_enabled_this_boot; then
            echo "pending_reboot"
        else
            echo "vf_failed"
        fi
    else
        echo "active"
    fi
}

_sriov_json_str() {
    local s="$1"
    s="${s//\\/\\\\}"; s="${s//\"/\\\"}"
    s="${s//$'\n'/ }"; s="${s//$'\r'/ }"; s="${s//$'\t'/ }"
    printf '"%s"' "$s"
}

_sriov_status_json() {
    local health="${1:-}" managed=false pf device platform supported=false configured=0 active driver
    if _sriov_state_exists; then
        managed=true
        pf=$(_sriov_state_get PF)
        device=$(_sriov_state_get DEVICE_ID)
        configured=$(_sriov_state_get VFS)
        [[ "$configured" =~ ^[0-9]+$ ]] || configured=0
    else
        pf="$SRIOV_DEFAULT_PF"
        device=$(_sriov_device_id "$pf" 2>/dev/null)
    fi
    [[ -n "$health" ]] || health=$(_sriov_health)
    platform=$(_sriov_platform_name "$device")
    [[ -n "$platform" ]] && supported=true
    active=$(_sriov_active_vfs "$pf")
    driver=$(_sriov_pf_driver "$pf")
    printf '{"managed": %s, "route": "xe", "pf": %s, "device_id": %s, "platform": %s, "supported": %s, ' \
        "$managed" "$(_sriov_json_str "$pf")" "$(_sriov_json_str "$device")" \
        "$(_sriov_json_str "$platform")" "$supported"
    printf '"configured_vfs": %d, "active_vfs": %d, "health": %s, "kernel": %s, "pf_driver": %s, "updated": %s}\n' \
        "$configured" "$active" "$(_sriov_json_str "$health")" "$(_sriov_json_str "$(uname -r)")" \
        "$(_sriov_json_str "$driver")" "$(_sriov_json_str "$(date -Iseconds)")"
}

_sriov_write_status() {
    local tmp
    tmp=$(mktemp "${SRIOV_STATUS_FILE}.XXXXXX" 2>/dev/null) || return 1
    if _sriov_status_json "${1:-}" > "$tmp"; then
        chmod 644 "$tmp" 2>/dev/null
        mv -f "$tmp" "$SRIOV_STATUS_FILE"
    else
        rm -f "$tmp"
        return 1
    fi
}

# Creates N virtual functions with no host driver. With autoprobe off the
# kernel binds a VF only to the driver named in driver_override, so each VF
# gets vfio-pci there and a VM can take it at start.
_sriov_apply_vfs() {
    local pf="$1" count="$2" dir="$SRIOV_PCI_SYSFS/$1" current total vf
    [[ "$count" =~ ^[0-9]+$ ]] || return 1
    total=$(_sriov_total_vfs "$pf")
    (( count <= total )) || return 1
    current=$(_sriov_active_vfs "$pf")
    if (( current != count )); then
        if (( current > 0 )); then
            echo 0 > "$dir/sriov_numvfs" || return 1
        fi
        echo 0 > "$dir/sriov_drivers_autoprobe" 2>/dev/null || return 1
        if (( count > 0 )); then
            echo "$count" > "$dir/sriov_numvfs" || return 1
        fi
    else
        echo 0 > "$dir/sriov_drivers_autoprobe" 2>/dev/null || true
    fi
    while read -r vf; do
        [[ -n "$vf" ]] || continue
        echo vfio-pci > "$SRIOV_PCI_SYSFS/$vf/driver_override" 2>/dev/null || return 1
    done < <(_sriov_list_vfs "$pf")
    return 0
}

_sriov_boot_start() {
    local pf device vfs tokens waited=0
    if ! _sriov_state_exists; then
        echo "intel-igpu-sriov: no state file, nothing to do" >&2
        return 0
    fi
    pf=$(_sriov_state_get PF)
    device=$(_sriov_state_get DEVICE_ID)
    vfs=$(_sriov_state_get VFS)
    tokens=$(_sriov_state_get REQUIRED_TOKENS || _sriov_state_get TOKENS)
    if [[ ! "$pf" =~ ^0000:00:02\.0$ || ! "$vfs" =~ ^[0-9]+$ ]]; then
        echo "intel-igpu-sriov: invalid state file" >&2
        _sriov_write_status "inactive_driver"
        return 1
    fi
    if [[ "$(_sriov_device_id "$pf")" != "${device,,}" ]]; then
        echo "intel-igpu-sriov: $pf is no longer device $device" >&2
        _sriov_write_status "inactive_driver"
        return 1
    fi
    if ! _sriov_tokens_in_cmdline "$tokens"; then
        echo "intel-igpu-sriov: kernel parameters not active yet, reboot pending" >&2
        _sriov_write_status "pending_reboot"
        return 0
    fi
    while [[ "$(_sriov_pf_driver "$pf")" != "xe" ]] && (( waited < SRIOV_DRIVER_WAIT )); do
        sleep 1
        waited=$((waited + 1))
    done
    if [[ "$(_sriov_pf_driver "$pf")" != "xe" ]]; then
        echo "intel-igpu-sriov: $pf is driven by $(_sriov_pf_driver "$pf"), not xe; no VFs created" >&2
        _sriov_write_status "inactive_driver"
        return 0
    fi
    if ! _sriov_apply_vfs "$pf" "$vfs"; then
        echo "intel-igpu-sriov: could not create $vfs VFs on $pf" >&2
        _sriov_write_status "vf_failed"
        return 1
    fi
    echo "intel-igpu-sriov: $(_sriov_active_vfs "$pf") VFs on $pf"
    _sriov_write_status "active"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    case "${1:-}" in
        start) _sriov_boot_start ;;
        status-json) _sriov_status_json ;;
        *) echo "Usage: $0 {start|status-json}" >&2; exit 2 ;;
    esac
fi
