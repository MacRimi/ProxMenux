#!/bin/bash
# ==========================================================
# ProxMenux - Sprint 12B: re-run a single post-install function
# ==========================================================
# Invoked by the Monitor's "Update" buttons (Settings → ProxMenux
# Optimizations) and by the bash menu's update flow. Sources the
# appropriate post_install script and invokes one specific function so
# the user can update a single tool without re-running the whole flow.
#
# Two invocation modes:
#
#   SINGLE — set SOURCE_TYPE + FUNCTION_NAME (+ optionally TOOL_KEY):
#     SOURCE_TYPE=auto FUNCTION_NAME=install_log2ram_auto
#
#   BATCH  — set FUNCTIONS_BATCH to a newline-separated list of
#            "source:function:tool_key" triples (tool_key optional):
#     FUNCTIONS_BATCH="auto:install_log2ram_auto:log2ram
#     custom:install_ceph:ceph"
#
#   In batch mode the wrapper iterates the list, sourcing each flow once
#   and re-using its function definitions. Tools coming from the same
#   flow share a single source step so the terminal output stays clean.
# ==========================================================

set -e

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"

if [[ -f "$UTILS_FILE" ]]; then
    # shellcheck disable=SC1090
    source "$UTILS_FILE"
fi

if command -v load_language >/dev/null 2>&1; then
    load_language
fi
if command -v initialize_cache >/dev/null 2>&1; then
    initialize_cache
fi

# Keep standalone invocations usable when the shared utilities are unavailable.
if ! command -v translate >/dev/null 2>&1; then
    translate() { printf '%s\n' "$1"; }
fi

if command -v show_proxmenux_logo >/dev/null 2>&1; then
    show_proxmenux_logo
fi

SOURCE_TYPE="${SOURCE_TYPE:-}"
FUNCTION_NAME="${FUNCTION_NAME:-}"
TOOL_KEY="${TOOL_KEY:-${FUNCTION_NAME}}"
FUNCTIONS_BATCH="${FUNCTIONS_BATCH:-}"

# Build the list of (source, function, tool_key) tuples from either the
# single-mode env vars or the batch payload.
declare -a BATCH=()
if [[ -n "$FUNCTIONS_BATCH" ]]; then
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        BATCH+=("$line")
    done <<< "$FUNCTIONS_BATCH"
elif [[ -n "$SOURCE_TYPE" && -n "$FUNCTION_NAME" ]]; then
    BATCH+=("${SOURCE_TYPE}:${FUNCTION_NAME}:${TOOL_KEY}")
else
    echo "ERROR: $(translate "provide either SOURCE_TYPE+FUNCTION_NAME (single mode) or FUNCTIONS_BATCH (batch mode).")"
    exit 2
fi

# ----------------------------------------------------------------------
# Source the flow scripts on first use. Both auto and customizable
# guard their entry point with `if [[ "${BASH_SOURCE[0]}" == "${0}" ]]`,
# so sourcing loads function definitions without triggering the
# interactive menu or the extremeshok dialog.
# ----------------------------------------------------------------------
SOURCED_AUTO=0
SOURCED_CUSTOM=0
ensure_flow_loaded() {
    local source_type="$1"
    case "$source_type" in
        # `detected` is the synthetic source the registry assigns to a
        # tool when a legacy detector finds it on the host but the
        # entry was never written to installed_tools.json (e.g.
        # proxmox_repos on a pre-1.2.2 install). Treat it as `auto`
        # for the source-loading step — the legacy-tool's wrapper
        # function lives in auto_post_install.sh, and once the update
        # runs successfully `register_tool` overwrites the synthetic
        # entry with source="auto" so subsequent runs don't hit this
        # branch again.
        auto|detected)
            if [[ $SOURCED_AUTO -eq 0 ]]; then
                # shellcheck disable=SC1091
                source "$LOCAL_SCRIPTS/post_install/auto_post_install.sh"
                SOURCED_AUTO=1
            fi
            ;;
        custom)
            if [[ $SOURCED_CUSTOM -eq 0 ]]; then
                # shellcheck disable=SC1091
                source "$LOCAL_SCRIPTS/post_install/customizable_post_install.sh"
                SOURCED_CUSTOM=1
            fi
            ;;
        *)
            echo "ERROR: $(printf "$(translate "invalid source '%s' (must be 'auto', 'custom', or 'detected')")" "$source_type")"
            return 2
            ;;
    esac
}

# Suppress the Monitor's `service_fail` notifications while this
# wrapper runs. Some post-install functions legitimately restart their
# services, and systemd can expose a transient "failed" state before the
# fresh unit starts — same class of noise as PVE services restarting
# during an apt full-upgrade. Shared markers with
# scripts/utilities/proxmox_update.sh; consumed by
# AppImage/scripts/notification_events.py::is_apt_active_on_host.
_PROXMENUX_UPDATE_MARKER="/var/run/proxmenux-update-in-progress"
_PROXMENUX_UPDATE_FINISHED_MARKER="/var/run/proxmenux-update-just-finished"
_proxmenux_postinstall_cleanup() {
    rm -f "$_PROXMENUX_UPDATE_MARKER"
    touch "$_PROXMENUX_UPDATE_FINISHED_MARKER"
}
trap _proxmenux_postinstall_cleanup EXIT
touch "$_PROXMENUX_UPDATE_MARKER"

# ----------------------------------------------------------------------
# Run each tool. We don't bail on the first failure — the user marked a
# multi-select, they expect every chosen tool to be attempted. RCs are
# collected and the wrapper exits non-zero if any failed.
# ----------------------------------------------------------------------
TOTAL=${#BATCH[@]}
FAILED=0
INDEX=0
# The tools whose update only takes effect at the next boot.
REBOOT_TOOLS=()
for entry in "${BATCH[@]}"; do
    INDEX=$((INDEX + 1))
    IFS=':' read -r src fn tkey <<< "$entry"
    [[ -z "$tkey" ]] && tkey="$fn"

    if command -v msg_info2 >/dev/null 2>&1; then
        msg_info2 "[$INDEX/$TOTAL] $(printf "$(translate "Updating %s (running %s from %s flow)...")" "$tkey" "$fn" "$src")"
    else
        echo "[ProxMenux] [$INDEX/$TOTAL] $(printf "$(translate "Updating %s (running %s from %s flow)...")" "$tkey" "$fn" "$src")"
    fi

    if ! ensure_flow_loaded "$src"; then
        FAILED=$((FAILED + 1))
        continue
    fi

    if ! declare -F "$fn" >/dev/null 2>&1; then
        if command -v msg_error >/dev/null 2>&1; then
            msg_error "$(printf "$(translate "Function '%s' is not defined in the %s flow.")" "$fn" "$src")"
        else
            echo "ERROR: $(printf "$(translate "function '%s' is not defined in the %s flow.")" "$fn" "$src")"
        fi
        FAILED=$((FAILED + 1))
        continue
    fi

    NECESSARY_REBOOT=0
    set +e
    "$fn"
    RC=$?
    set -e
    [[ $RC -eq 0 && "${NECESSARY_REBOOT:-0}" -eq 1 ]] && REBOOT_TOOLS+=("$tkey")

    if [[ $RC -eq 0 ]]; then
        if command -v msg_ok >/dev/null 2>&1; then
            msg_ok "$(printf "$(translate "Update for %s completed.")" "$tkey")"
        else
            echo "[ProxMenux] $(printf "$(translate "Update for %s completed.")" "$tkey")"
        fi
    else
        if command -v msg_error >/dev/null 2>&1; then
            msg_error "$(printf "$(translate "Update for %s exited with status %s.")" "$tkey" "$RC")"
        else
            echo "ERROR: $(printf "$(translate "update for %s exited with status %s.")" "$tkey" "$RC")"
        fi
        FAILED=$((FAILED + 1))
    fi
done

if [[ $FAILED -eq 0 ]]; then
    if command -v msg_success >/dev/null 2>&1; then
        msg_success "$(printf "$(translate "All %s update(s) completed successfully.")" "$TOTAL")"
    else
        echo "[ProxMenux] $(printf "$(translate "All %s update(s) completed successfully.")" "$TOTAL")"
    fi
else
    if command -v msg_warn >/dev/null 2>&1; then
        msg_warn "$(printf "$(translate "%s of %s updates failed — see the messages above.")" "$FAILED" "$TOTAL")"
    else
        echo "WARNING: $(printf "$(translate "%s of %s updates failed.")" "$FAILED" "$TOTAL")"
    fi
fi

if [[ ${#REBOOT_TOOLS[@]} -gt 0 ]] && command -v pmx_offer_reboot >/dev/null 2>&1; then
    pmx_offer_reboot "$(IFS=,; echo "${REBOOT_TOOLS[*]}" | sed 's/,/, /g')"
fi

if command -v msg_success >/dev/null 2>&1; then
    msg_success "$(translate "Press Enter to close this terminal...")"
else
    echo "$(translate "Press Enter to close this terminal...")"
fi
read -r 2>/dev/null || true

[[ $FAILED -eq 0 ]] && exit 0 || exit 1
