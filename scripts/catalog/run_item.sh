#!/bin/bash
# ==========================================================
# ProxMenux - Run an item of the Monitor's Catalog tab
# ==========================================================
# Called by the Monitor's terminal with:
#   KIND      oci (one app), oci-queue (batch), cs (a Community Scripts script),
#             pmx (an option of the ProxMenux menu) or plugin (a Monitor plugin)
#   ITEM      an id, a script slug, or a comma-separated list of mode:slug pairs
#   ADVANCED  1 for the advanced installation of an OCI application
#   ACTION    install, update or uninstall, for a plugin
# Each one runs the same flow as the menu.
# ==========================================================

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"

if [[ -f "$UTILS_FILE" ]]; then
    source "$UTILS_FILE"
fi
load_language
initialize_cache

if [[ ${KIND:-} != oci-queue && ! ${ITEM:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
    msg_error "$(translate "Invalid application")"
    exit 1
fi

# The item ends where its own flow does instead of going on to other menus
# (utils.sh ends any other menu it reaches), and the screen is cleared after
# it, so no menu is left drawn under the result. Nothing else is passed down:
# a variable bash reads on its own, such as BASH_ENV, would also reach `pct`
# and `qm`, whose taint mode then refuses to run any command.
export PROXMENUX_CATALOG=1

run() {
    "$@"
    local status=$?
    clear
    exit "$status"
}

case "${KIND:-}" in
    oci-queue)
        # Keep the final batch status visible. Validate again inside the engine.
        export PROXMENUX_CATALOG_TARGET="$LOCAL_SCRIPTS/oci/oci_manager_apps.sh"
        # Not exec: closing the terminal kills this shell, and the engine has to
        # outlive it to finish the rollback and delete its temporary files.
        bash "$PROXMENUX_CATALOG_TARGET" --install-queue "$ITEM"
        exit $?
        ;;
    oci)
        args=(install "$ITEM" --menu)
        [[ ${ADVANCED:-} == "1" ]] && args+=(--advanced)
        export PROXMENUX_CATALOG_TARGET="$LOCAL_SCRIPTS/oci/oci_manager_apps.sh"
        run bash "$PROXMENUX_CATALOG_TARGET" "${args[@]}"
        ;;
    cs)
        export PROXMENUX_CATALOG_TARGET="$LOCAL_SCRIPTS/menus/menu_Helper_Scripts.sh"
        run bash "$PROXMENUX_CATALOG_TARGET" "$ITEM"
        ;;
    pmx)
        # A ProxMenux option is opened by the menu search, which only opens
        # options of its own list and names the script it starts.
        run python3 "$LOCAL_SCRIPTS/menus/search_menu.py" --run "$ITEM"
        ;;
    plugin)
        # The command of the plugin manifest that installs, updates or
        # removes its app, run from the plugin folder with the mode the
        # Monitor recorded. In integrated mode it also gets the path the
        # Monitor serves the app under, the local address the app listens on
        # and the key that signs who opens it; a plugin that reads the
        # Monitor API gets the address of the Monitor and the token it was
        # given.
        PLUGIN_DIR="$BASE_DIR/plugins/$ITEM"
        if [[ ! ${ACTION:-} =~ ^(install|update|uninstall)$ || ! -f "$PLUGIN_DIR/plugin.json" ]]; then
            msg_error "$(translate "Invalid application")"
            exit 1
        fi
        mapfile -d '' -t command < <(python3 -I - "$PLUGIN_DIR" "$ACTION" <<'PY'
import json, os, sys
folder, action = os.path.realpath(sys.argv[1]), sys.argv[2]
with open(os.path.join(folder, "plugin.json")) as handle:
    app = json.load(handle).get("app") or {}
command = app.get(action)
if not isinstance(command, list) or not command or not all(isinstance(p, str) and p for p in command):
    sys.exit(1)
program = os.path.realpath(os.path.join(folder, command[0]))
if os.path.commonpath([program, folder]) != folder or not os.path.isfile(program):
    sys.exit(1)
try:
    with open(os.path.join(os.path.dirname(folder), "state.json")) as handle:
        entry = json.load(handle).get(os.path.basename(folder)) or {}
except (OSError, ValueError):
    entry = {}
context = [entry.get(key) or "" for key in ("mode", "monitor_url", "monitor_token")]
integrated = entry.get("mode") == "integrated" and isinstance(app.get("port"), int)
plugin_id = os.path.basename(folder)
context += [f"/plugins/{plugin_id}/" if integrated else "",
            f"127.0.0.1:{app['port']}" if integrated else "",
            (entry.get("app_secret") or "") if integrated else ""]
runner = {".sh": ["bash"], ".py": ["python3"]}.get(os.path.splitext(program)[1], [])
sys.stdout.write("\0".join(context + runner + [program] + command[1:]) + "\0")
PY
)
        if (( ${#command[@]} < 7 )); then
            msg_error "$(translate "Invalid application")"
            exit 1
        fi
        cd "$PLUGIN_DIR" || exit 1
        PROXMENUX_PLUGIN_ID="$ITEM" PROXMENUX_MODE="${command[0]}" PROXMENUX_MONITOR_URL="${command[1]}" \
            PROXMENUX_MONITOR_TOKEN="${command[2]}" PROXMENUX_BASE_PATH="${command[3]}" \
            PROXMENUX_LISTEN="${command[4]}" PROXMENUX_PLUGIN_SECRET="${command[5]}" "${command[@]:6}"
        exit $?
        ;;
    *)
        msg_error "$(translate "Invalid application")"
        exit 1
        ;;
esac
