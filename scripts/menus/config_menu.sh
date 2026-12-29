#!/bin/bash
# ==========================================================
# ProxMenux - Settings (Configuration Menu)
# ==========================================================
# Author       : MacRimi
# Contributors : cod378
# Copyright    : (c) 2024 MacRimi
# License      : GPL-3.0
#                https://github.com/MacRimi/ProxMenux/blob/main/LICENSE
# Version      : 1.2
# ==========================================================
# Description:
# ProxMenux configuration / settings menu. Options are shown
# conditionally based on the install type and current state:
#
#   - ProxMenux Monitor (Activate / Deactivate + Show Status)
#       Only if proxmenux-monitor.service is registered with
#       systemd. Toggles between active / inactive states.
#
#   - Change Release Channel
#       Switches between Stable (main branch) and Beta (develop
#       branch) by running the official installer for each channel.
#
#   - Change Language
#       Menu language and optional default language source for Monitor.
#
#   - Show Version Information
#       Always shown. Reports installed components, files,
#       virtual environment state and current language.
#
#   - Uninstall ProxMenux
#       Always shown. Interactive uninstall with optional
#       dependency removal (jq, dialog, python3-*, ...) and
#       restoration of /root/.bashrc + /etc/motd backups. The
#       records of the OCI applications (oci/instances) stay.
# ==========================================================

# Configuration ============================================
LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
CONFIG_FILE="$BASE_DIR/config.json"
UTILS_FILE="$BASE_DIR/utils.sh"
LOCAL_VERSION_FILE="$BASE_DIR/version.txt"
BETA_VERSION_FILE="$BASE_DIR/beta_version.txt"
INSTALL_DIR="/usr/local/bin"
MENU_SCRIPT="menu"
BACKTITLE="ProxMenux Configuration"

REPO_MAIN="https://raw.githubusercontent.com/MacRimi/ProxMenux/main"
REPO_DEVELOP="https://raw.githubusercontent.com/MacRimi/ProxMenux/develop"
STABLE_INSTALLER_URL="$REPO_MAIN/install_proxmenux.sh"
BETA_INSTALLER_URL="$REPO_DEVELOP/install_proxmenux_beta.sh"

MONITOR_SERVICE="proxmenux-monitor.service"
MONITOR_UNIT_FILE="/etc/systemd/system/${MONITOR_SERVICE}"
MONITOR_CONFIG_DIR="/root/.config/proxmenux-monitor"
MONITOR_RUNTIME_DIR="$BASE_DIR/monitor-app"
MONITOR_PORT=8008

if [[ -f "$UTILS_FILE" ]]; then
    source "$UTILS_FILE"
fi
if [[ -f "$LOCAL_SCRIPTS/global/pmx_journal.sh" ]]; then
    source "$LOCAL_SCRIPTS/global/pmx_journal.sh"
fi

load_language
initialize_cache
BACKTITLE="$(translate "$BACKTITLE")"

# ==========================================================

# Proxmox would keep sending every notification to a Monitor that is gone.
# Its own interface removes the target and the rule that feeds it; the copies
# of the settings that earlier versions left in /etc/pve are removed too.
remove_monitor_notification_target() {
    mountpoint -q /etc/pve || return 0
    pvesh delete /cluster/notifications/matchers/proxmenux-default > /dev/null 2>&1 || true
    pvesh delete /cluster/notifications/endpoints/webhook/proxmenux-webhook > /dev/null 2>&1 || true
    rm -f /etc/pve/notifications.cfg.proxmenux_backup_* /etc/pve/priv/notifications.cfg.proxmenux_backup_*
    echo " - Notification target removed from Proxmox"
}

# The logins to private image registries go with ProxMenux. /etc/pve is shared
# by the cluster, so the other nodes lose them too.
remove_registry_logins() {
    mountpoint -q /etc/pve || return 0
    [[ -f /etc/pve/priv/proxmenux/registry-auth.json ]] || return 0
    pmx_record_execution "Remove private registry logins" "rm -f /etc/pve/priv/proxmenux/registry-auth.json"
    rm -f /etc/pve/priv/proxmenux/registry-auth.json /etc/pve/priv/proxmenux/.registry-auth.json.proxmenux.lock
    rmdir /etc/pve/priv/proxmenux 2>/dev/null || true
}

# The copies of the app registrations the cluster keeps go with the Monitor.
# /etc/pve is shared by the cluster, so the other nodes lose them too.
remove_app_watch_copies() {
    mountpoint -q /etc/pve || return 0
    [[ -d /etc/pve/priv/proxmenux/apps ]] || return 0
    pmx_record_execution "Remove the cluster copies of app registrations" "rm -rf /etc/pve/priv/proxmenux/apps"
    rm -rf /etc/pve/priv/proxmenux/apps
    rmdir /etc/pve/priv/proxmenux 2>/dev/null || true
}

remove_usbip_sharing() {
    local manager="$BASE_DIR/scripts/devices/usbip_manager.py"
    local config="/etc/proxmenux/usbip/config.json" id unit
    if [[ -f "$manager" && -f "$config" ]] && command -v jq >/dev/null 2>&1; then
        for id in $(jq -r '.imports[]?.id' "$config" 2>/dev/null); do
            pmx_record_execution "Remove USB/IP client connection" "python3 $manager remove-import $id"
            python3 "$manager" remove-import "$id" >/dev/null 2>&1 || true
        done
        pmx_record_execution "Disable USB/IP server" "python3 $manager server-disable"
        python3 "$manager" server-disable >/dev/null 2>&1 || true
    fi
    for unit in /etc/systemd/system/proxmenux-usbip-*.service; do
        [[ -f "$unit" ]] && grep -q '^# Managed by ProxMenux USB/IP' "$unit" || continue
        systemctl disable --now "$(basename "$unit")" >/dev/null 2>&1 || true
        pmx_remove_file "$unit"
    done
    systemctl daemon-reload >/dev/null 2>&1 || true
    # The transport account holds the authorized client keys. Remove it only
    # when ProxMenux created it, so a reinstall does not revive old clients.
    local home=/var/lib/proxmenux-usbip
    if getent passwd proxmenux-usbip >/dev/null && [[ -f "$home/.proxmenux-owned" ]]; then
        pkill -KILL -u proxmenux-usbip >/dev/null 2>&1 || true
        pmx_record_execution "Remove USB/IP transport account" "userdel proxmenux-usbip"
        userdel proxmenux-usbip >/dev/null 2>&1 || true
        getent group proxmenux-usbip >/dev/null && groupdel proxmenux-usbip >/dev/null 2>&1
        rm -rf "$home"
    fi
    if [[ -d /etc/proxmenux/usbip ]]; then
        pmx_record_execution "Remove USB/IP configuration" "rm -rf /etc/proxmenux/usbip"
        rm -rf /etc/proxmenux/usbip
    fi
    rmdir /etc/proxmenux 2>/dev/null || true
}

# The OCI watchdog runs from the engine removed with ProxMenux.
remove_oci_watchdog() {
    local unit=/etc/systemd/system/proxmenux-oci-watchdog.service
    [[ -f "$unit" ]] || return 0
    systemctl disable --now proxmenux-oci-watchdog.service >/dev/null 2>&1 || true
    pmx_remove_file "$unit"
    systemctl daemon-reload >/dev/null 2>&1 || true
}

uninstall_proxmenux_monitor() {

    # 1. Stop service if it is running
    if systemctl is-active --quiet "${MONITOR_SERVICE}"; then
    echo " - Stoping service..."
    systemctl stop "${MONITOR_SERVICE}" > /dev/null 2>&1
    else
    echo " - Service is not running (ok)"
    fi

    remove_monitor_notification_target
    remove_app_watch_copies

    # 2. Disable service if enabled
    if systemctl is-enabled --quiet "${MONITOR_SERVICE}"; then
    echo " - Disabling service..."
    systemctl disable "${MONITOR_SERVICE}" > /dev/null 2>&1
    else
    echo " - Service is not enabled (ok)"
    fi

    # 3. Remove unit file
    if [ -f "${MONITOR_UNIT_FILE}" ]; then
    echo " - Removing unit file ${MONITOR_UNIT_FILE}..."
    rm -f "${MONITOR_UNIT_FILE}"
    else
    echo " - Unit file ${MONITOR_UNIT_FILE} does not exist (ok)"
    fi

    # 4. Remove config directory (~/.config/proxmenux-monitor)
    if [ -d "${MONITOR_CONFIG_DIR}" ]; then
    echo " - Removing config dir ${MONITOR_CONFIG_DIR}..."
    rm -rf "${MONITOR_CONFIG_DIR}"
    else
    echo " - Config dir ${MONITOR_CONFIG_DIR} does not exist (ok)"
    fi

    # 4b. Remove the manual console launcher installed with the Monitor and
    # the console's runtime files
    pmx_remove_file "/usr/local/bin/proxmenux-console"
    rm -f /run/proxmenux-monitor/console.json
    rm -rf /run/proxmenux-console

    # 5. Reload systemd
    echo " - Recargando systemd..."
    systemctl daemon-reload > /dev/null 2>&1
    systemctl reset-failed > /dev/null 2>&1 || true

    echo "==> Service ${MONITOR_SERVICE} uninstalled."

    
}

check_monitor_status() {
    if systemctl list-unit-files | grep -q "$MONITOR_SERVICE"; then
        if systemctl is-active --quiet "$MONITOR_SERVICE"; then
            echo "active"
        else
            echo "inactive"
        fi
    else
        echo "not_installed"
    fi
}

is_beta_program_active() {
    [[ -f "$CONFIG_FILE" ]] || return 1
    local flag
    flag=$(jq -r '.beta_program.status // empty' "$CONFIG_FILE" 2>/dev/null)
    [[ "$flag" == "active" ]]
}

get_release_channel() {
    if is_beta_program_active; then
        echo "beta"
    else
        echo "stable"
    fi
}

release_channel_label() {
    case "$1" in
        "beta")
            echo "$(translate "Beta (develop branch)")"
            ;;
        *)
            echo "$(translate "Stable (main branch)")"
            ;;
    esac
}

download_release_installer() {
    local channel="$1"
    local output_file="$2"
    local installer_url

    case "$channel" in
        "beta")
            installer_url="$BETA_INSTALLER_URL"
            ;;
        "stable")
            installer_url="$STABLE_INSTALLER_URL"
            ;;
        *)
            return 1
            ;;
    esac

    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$installer_url" -o "$output_file"
    else
        wget -qO "$output_file" "$installer_url"
    fi
}

set_stable_release_config() {
    local tmp

    mkdir -p "$BASE_DIR"
    if [ ! -f "$CONFIG_FILE" ] || ! jq empty "$CONFIG_FILE" >/dev/null 2>&1; then
        echo '{}' > "$CONFIG_FILE"
    fi

    tmp=$(mktemp)
    if jq 'del(.beta_program, .beta_version, .install_branch)
         | del(.update_available.beta, .update_available.beta_version)
         | if .proxmenux_monitor.status == "beta_updated" then .proxmenux_monitor.status = "updated" else . end
         | if (.update_available // {}) == {} then del(.update_available) else . end' \
        "$CONFIG_FILE" > "$tmp" 2>/dev/null; then
        mv "$tmp" "$CONFIG_FILE"
        rm -f "$BETA_VERSION_FILE" "$BASE_DIR/install_proxmenux_beta.sh"
        return 0
    fi

    rm -f "$tmp"
    return 1
}

normalize_stable_monitor_service() {
    local exec_path="$MONITOR_RUNTIME_DIR/AppRun"
    local was_active=false

    [ -x "$exec_path" ] || return 0
    [ -f "$MONITOR_UNIT_FILE" ] || return 0

    systemctl is-active --quiet "$MONITOR_SERVICE" && was_active=true

    msg_info "$(translate "Normalizing stable monitor service...")"
    cat > "$MONITOR_UNIT_FILE" << EOF
[Unit]
Description=ProxMenux Monitor - Web Dashboard
After=network.target pve-cluster.service

[Service]
Type=simple
User=root
WorkingDirectory=$MONITOR_RUNTIME_DIR
ExecStart=$exec_path
Restart=on-failure
RestartSec=10
Environment="PORT=$MONITOR_PORT"

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload
    systemctl enable "$MONITOR_SERVICE" >/dev/null 2>&1

    if [ "$was_active" = true ]; then
        if systemctl restart "$MONITOR_SERVICE" >/dev/null 2>&1; then
            msg_ok "$(translate "Stable monitor service normalized.")"
            return 0
        fi

        msg_error "$(translate "Could not restart ProxMenux Monitor service.")"
        return 1
    fi

    msg_ok "$(translate "Stable monitor service normalized.")"
    return 0
}

apply_release_channel() {
    local target_channel="$1"
    local current_channel installer_file installer_status installer_url

    current_channel=$(get_release_channel)

    if [ "$target_channel" = "beta" ]; then
        installer_url="$BETA_INSTALLER_URL"
    else
        installer_url="$STABLE_INSTALLER_URL"
    fi

    # Running inside the Monitor's WebSocket terminal: the installer stops
    # the Monitor service, which kills this shell mid-install and leaves
    # the channel switch broken. Inform and route to SSH / host console.
    if [[ "${PROXMENUX_TERMINAL:-}" == "monitor" ]]; then
        show_proxmenux_logo
        msg_title "$(translate "Changing Release Channel")"
        whiptail --title "$(translate "Release Channel")" --msgbox "\
$(translate "Switching to") $(release_channel_label "$target_channel") $(translate "requires running the official installer, which restarts the Monitor service.")

$(translate "This session is running in the Monitor terminal. Running it from here would cut the connection mid-install and leave the switch in a broken state.")

$(translate "Run the release-channel switch from an SSH session or the Proxmox host console with:")

  bash -c \"\$(wget -qLO - ${installer_url})\"

$(translate "You can keep using ProxMenux from this terminal.")" 22 78
        msg_success "$(translate "Press Enter to return to menu...")"
        read -r
        exec bash "$LOCAL_SCRIPTS/menus/config_menu.sh"
    fi

    installer_file=$(mktemp /tmp/proxmenux-${target_channel}-installer.XXXXXX) || return 1

    show_proxmenux_logo
    msg_title "$(translate "Changing Release Channel")"
    msg_ok "$(translate "Current channel:") $(release_channel_label "$current_channel")"
    msg_ok "$(translate "Target channel:") $(release_channel_label "$target_channel")"

    msg_info "$(translate "Downloading official installer...")"
    if download_release_installer "$target_channel" "$installer_file" >/dev/null 2>&1; then
        chmod +x "$installer_file"
        msg_ok "$(translate "Installer downloaded.")"
    else
        msg_error "$(translate "Could not download the installer.")"
        rm -f "$installer_file"
        msg_success "$(translate "Press Enter to return to menu...")"
        read -r
        return 1
    fi

    msg_info "$(translate "Starting installer...")"
    stop_spinner
    bash "$installer_file"
    installer_status=$?
    rm -f "$installer_file"

    if [ "$installer_status" -ne 0 ]; then
        msg_error "$(translate "Installer finished with errors.")"
        msg_success "$(translate "Press Enter to return to menu...")"
        read -r
        return 1
    fi

    if [ "$target_channel" = "stable" ]; then
        msg_info "$(translate "Updating release channel configuration...")"
        if set_stable_release_config; then
            msg_ok "$(translate "Release channel set to Stable.")"
            if ! normalize_stable_monitor_service; then
                msg_success "$(translate "Press Enter to return to menu...")"
                read -r
                return 1
            fi
        else
            msg_error "$(translate "Could not update config file.")"
            msg_success "$(translate "Press Enter to return to menu...")"
            read -r
            return 1
        fi
    else
        msg_ok "$(translate "Release channel set to Beta.")"
    fi

    msg_success "$(translate "Press Enter to return to menu...")"
    read -r
    exec bash "$LOCAL_SCRIPTS/menus/config_menu.sh"
}

change_release_channel() {
    local current_channel current_label selected_channel selected_label confirm_message

    current_channel=$(get_release_channel)
    current_label=$(release_channel_label "$current_channel")

    selected_channel=$(dialog --clear --backtitle "$BACKTITLE" \
                              --title "$(translate "Release Channel")" \
                              --default-item "$current_channel" \
                              --menu "$(translate "Current channel:") $current_label\n\n$(translate "Choose the release channel to use:")" 16 74 2 \
                              "stable" "$(translate "Stable (main branch)")" \
                              "beta" "$(translate "Beta (develop branch)")" 3>&1 1>&2 2>&3)

    [ -z "$selected_channel" ] && return

    if [ "$selected_channel" = "$current_channel" ]; then
        dialog --clear --backtitle "$BACKTITLE" \
               --title "$(translate "Release Channel")" \
               --msgbox "\n\n$(translate "This release channel is already active.")" 9 56
        return
    fi

    selected_label=$(release_channel_label "$selected_channel")

    case "$selected_channel" in
        "beta")
            confirm_message="$(translate "This will install the Beta version from the develop branch and enable beta update checks.\n\nBeta builds may contain bugs or incomplete features.\n\nContinue?")"
            ;;
        "stable")
            confirm_message="$(translate "This will reinstall the Stable version from the main branch and disable beta update checks.\n\nContinue?")"
            ;;
        *)
            return
            ;;
    esac

    if dialog --clear --backtitle "$BACKTITLE" \
              --title "$selected_label" \
              --yesno "\n$confirm_message" 14 72; then
        apply_release_channel "$selected_channel"
    fi
}

toggle_monitor_service() {
    local status=$(check_monitor_status)
    
    if [ "$status" = "not_installed" ]; then
        dialog --clear --backtitle "$BACKTITLE" \
               --title "$(translate "ProxMenux Monitor")" \
               --msgbox "\n\n$(translate "ProxMenux Monitor is not installed.")" 10 50
        return
    fi
    
    if [ "$status" = "active" ]; then
        if dialog --clear --backtitle "$BACKTITLE" \
                  --title "$(translate "Deactivate Monitor")" \
                  --yesno "\n$(translate "Do you want to deactivate ProxMenux Monitor?")" 8 60; then
            systemctl stop "$MONITOR_SERVICE" 2>/dev/null
            systemctl disable "$MONITOR_SERVICE" 2>/dev/null
            dialog --clear --backtitle "$BACKTITLE" \
                   --title "$(translate "Monitor Deactivated")" \
                   --msgbox "\n\n$(translate "ProxMenux Monitor has been deactivated.")" 10 50
        fi
    else
        if dialog --clear --backtitle "$BACKTITLE" \
                  --title "$(translate "Activate Monitor")" \
                  --yesno "\n$(translate "Do you want to activate ProxMenux Monitor?")" 8 60; then
            systemctl enable "$MONITOR_SERVICE" 2>/dev/null
            systemctl start "$MONITOR_SERVICE" 2>/dev/null
            dialog --clear --backtitle "$BACKTITLE" \
                   --title "$(translate "Monitor Activated")" \
                   --msgbox "\n\n$(translate "ProxMenux Monitor has been activated.")" 10 50
        fi
    fi
}

# Where the Monitor accepts connections, kept in config.json as monitor_listen:
# absent for every interface, "localhost", or one IP address of this host. The
# Monitor keeps 127.0.0.1 too, which the ProxMenux scripts on the host call.
set_monitor_listen() {
    local current choice address label
    current=$(jq -r '.monitor_listen // empty' "$CONFIG_FILE" 2>/dev/null)
    case "$current" in
        "") label="$(translate "All interfaces")" ;;
        localhost) label="$(translate "This host only")" ;;
        *) label="$current" ;;
    esac
    choice=$(dialog --clear --backtitle "$BACKTITLE" \
                    --title "$(translate "Monitor Listen Address")" \
                    --menu "\n$(translate "Where ProxMenux Monitor accepts connections.") $(translate "Current:") $label" 14 76 3 \
                    "all" "$(translate "All interfaces (default)")" \
                    "address" "$(translate "One address of this host")" \
                    "localhost" "$(translate "This host only (behind a reverse proxy)")" \
                    3>&1 1>&2 2>&3) || return
    case "$choice" in
        all) address="" ;;
        localhost) address="localhost" ;;
        address)
            local options=() ip iface
            while read -r ip iface; do
                options+=("$ip" "$iface")
            done < <(ip -o addr show scope global 2>/dev/null | awk '{split($4, a, "/"); print a[1], $2}' | sort -u)
            if [[ ${#options[@]} -eq 0 ]]; then
                dialog --clear --backtitle "$BACKTITLE" \
                       --title "$(translate "Monitor Listen Address")" \
                       --msgbox "\n\n$(translate "No network address found on this host.")" 10 60
                return
            fi
            address=$(dialog --clear --backtitle "$BACKTITLE" \
                             --title "$(translate "Monitor Listen Address")" \
                             --menu "\n$(translate "Select the address:")" 18 70 8 \
                             "${options[@]}" 3>&1 1>&2 2>&3) || return
            ;;
        *) return ;;
    esac

    local tmp
    tmp=$(mktemp) || return
    if [[ -f "$CONFIG_FILE" ]]; then
        jq --arg value "$address" 'if $value == "" then del(.monitor_listen) else .monitor_listen = $value end' \
            "$CONFIG_FILE" > "$tmp" && mv "$tmp" "$CONFIG_FILE"
    else
        jq -n --arg value "$address" 'if $value == "" then {} else {monitor_listen: $value} end' > "$tmp" \
            && mv "$tmp" "$CONFIG_FILE"
    fi
    rm -f "$tmp"

    systemctl is-active --quiet "$MONITOR_SERVICE" && systemctl restart "$MONITOR_SERVICE" 2>/dev/null
    case "$address" in
        "") label="$(translate "All interfaces")" ;;
        localhost) label="$(translate "This host only")" ;;
        *) label="$address" ;;
    esac
    dialog --clear --backtitle "$BACKTITLE" \
           --title "$(translate "Monitor Listen Address")" \
           --msgbox "\n$(translate "ProxMenux Monitor now listens on:") $label" 9 60
}

MONITOR_SETUP_CODE_FILE="$BASE_DIR/monitor-setup-code"

# How the Monitor is reached, as the Monitor reads its auth.json: undecided,
# password, proxmox, read_only or open; unreadable when the file exists but
# cannot be read, which keeps the Monitor closed.
monitor_access_mode() {
    local auth_file="$MONITOR_CONFIG_DIR/auth.json"
    [ -e "$auth_file" ] || [ -L "$auth_file" ] || { echo "undecided"; return; }
    python3 - "$auth_file" <<'PY' 2>/dev/null || echo "unreadable"
import json, sys
config = json.load(open(sys.argv[1]))
if config.get("enabled"):
    print("password")
elif config.get("pve_auth"):
    print("proxmox")
elif config.get("access_mode") in ("read_only", "open"):
    print(config["access_mode"])
elif config.get("declined"):
    print("open")
else:
    print("undecided")
PY
}

# A one-time code: the Monitor asks for it before anyone can create its account
# or choose how it is reached, so nobody else on the network can do it first.
create_monitor_setup_code() {
    local raw
    raw=$(LC_ALL=C tr -dc 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789' </dev/urandom 2>/dev/null | head -c 12)
    [ ${#raw} -eq 12 ] || return 1
    ( umask 077; printf '%s\n' "${raw:0:4}-${raw:4:4}-${raw:8:4}" > "$MONITOR_SETUP_CODE_FILE" ) || return 1
    chmod 600 "$MONITOR_SETUP_CODE_FILE" 2>/dev/null || true
}

show_monitor_setup_code() {
    local mode server_ip code
    mode=$(monitor_access_mode)
    case "$mode" in
        password|proxmox)
            dialog --clear --backtitle "$BACKTITLE" \
                   --title "$(translate "Show Monitor Setup Code")" \
                   --msgbox "\n$(translate "ProxMenux Monitor already has an account: no setup code is needed.")\n\n$(translate "To start again without an account, use:") $(translate "Reset ProxMenux Monitor Password")" 12 70
            return
            ;;
        open)
            dialog --clear --backtitle "$BACKTITLE" \
                   --title "$(translate "Show Monitor Setup Code")" \
                   --msgbox "\n$(translate "ProxMenux Monitor is open without a password: no setup code is needed to add one.")" 10 70
            return
            ;;
        unreadable)
            dialog --clear --backtitle "$BACKTITLE" \
                   --title "$(translate "Show Monitor Setup Code")" \
                   --msgbox "\n$(translate "The authentication file of ProxMenux Monitor cannot be read, so nobody can sign in.")\n\n$(translate "To start again without an account, use:") $(translate "Reset ProxMenux Monitor Password")" 12 70
            return
            ;;
    esac

    if [ ! -s "$MONITOR_SETUP_CODE_FILE" ]; then
        if ! dialog --clear --backtitle "$BACKTITLE" \
                    --title "$(translate "Show Monitor Setup Code")" \
                    --yesno "\n$(translate "There is no setup code. Do you want to create a new one?")" 9 70; then
            return
        fi
        if ! create_monitor_setup_code; then
            dialog --clear --backtitle "$BACKTITLE" \
                   --title "$(translate "Show Monitor Setup Code")" \
                   --msgbox "\n\n$(translate "Could not create the setup code.")" 9 60
            return
        fi
    fi

    code=$(head -n 1 "$MONITOR_SETUP_CODE_FILE")
    server_ip=$(hostname -I | awk '{print $1}')
    # whiptail, so the code can be selected and copied from the screen.
    whiptail --backtitle "$BACKTITLE" \
           --title "$(translate "Show Monitor Setup Code")" \
           --msgbox "\n$(translate "Setup code:")  $code\n\n$(translate "Enter it in ProxMenux Monitor to create its account or choose how it is reached. It can be used once.")\n\nhttp://${server_ip:-<IP>}:8008" 14 74
}

# The Monitor reads this marker on each request. Keep credentials, OIDC,
# 2FA, tokens and sessions untouched, even if the provider is offline.
restore_monitor_password_sign_in() {
    local marker="$MONITOR_CONFIG_DIR/oidc-only" title message
    title=$(translate "Restore Monitor password sign-in")
    if [[ ! -e "$marker" && ! -L "$marker" ]]; then
        message=$(translate "The Monitor does not require OpenID Connect.")
    elif dialog --clear --backtitle "$BACKTITLE" --title "$title" --defaultno \
                --yesno "$(translate "Allow password sign-in again without resetting the local account? Previously enabled Proxmox accounts will also work again.")" 11 72; then
        if [[ -f "$marker" && ! -L "$marker" && ! -s "$marker" ]] && rm -- "$marker"; then
            message=$(translate "Password sign-in restored. Reload the Monitor login page.")
        else
            message=$(translate "Could not restore password sign-in.")
        fi
    else
        return 0
    fi
    dialog --clear --backtitle "$BACKTITLE" --title "$title" --msgbox "$message" 10 72
}

reset_monitor_password() {
    # Recovery path for operators who lost the Monitor login credentials.
    # Wipes only the identity claims from auth.json (username / password /
    # 2FA secret / backup codes) so the next visit to the dashboard
    # triggers the setup wizard with no password needed. Intentionally
    # KEEPS `jwt_secret`, `api_tokens` and `revoked_tokens` — that means
    # already-issued API tokens continue to work (Home Assistant /
    # custom scripts don't need to be reconfigured) and only the
    # interactive web login is reset. The operator chooses a new
    # username + password on the next visit.

    local auth_file="$MONITOR_CONFIG_DIR/auth.json"
    local unreadable=0

    if [ ! -e "$auth_file" ] && [ ! -L "$auth_file" ]; then
        dialog --clear --backtitle "$BACKTITLE" \
               --title "$(translate "Reset Monitor Password")" \
               --msgbox "\n\n$(translate "ProxMenux Monitor authentication is not configured on this host — there is no password to reset.")" 11 70
        return
    fi

    # A file the Monitor cannot read is set aside whole: there is nothing in
    # it to keep.
    if [ "$(monitor_access_mode)" = "unreadable" ]; then
        unreadable=1
        if ! dialog --clear --backtitle "$BACKTITLE" \
                    --title "$(translate "Reset Monitor Password")" \
                    --yesno "\n$(translate "The authentication file of ProxMenux Monitor cannot be read, so nobody can sign in.")\n\n  • $(translate "It will be set aside as a backup and the Monitor will start again without an account.")\n  • $(translate "API tokens (Home Assistant, scripts) will have to be created again.")\n  • $(translate "The next visit to the dashboard will show the initial setup wizard.")\n\n$(translate "Continue?")" 16 78; then
            return
        fi
    elif ! dialog --clear --backtitle "$BACKTITLE" \
                --title "$(translate "Reset Monitor Password")" \
                --yesno "\n$(translate "This will RESET the ProxMenux Monitor login credentials on this host:")\n\n  • $(translate "Username and password will be cleared.")\n  • $(translate "Two-factor authentication and backup codes will be removed.")\n  • $(translate "API tokens (Home Assistant, scripts) will keep working.")\n  • $(translate "The next visit to the dashboard will show the initial setup wizard.")\n\n$(translate "Continue?")" 16 78; then
        return
    fi

    if [ "$unreadable" = 0 ] && ! command -v jq >/dev/null 2>&1; then
        dialog --clear --backtitle "$BACKTITLE" \
               --title "$(translate "Reset Monitor Password")" \
               --msgbox "\n\n$(translate "jq is required for this operation but is not installed.")" 10 60
        return
    fi

    show_proxmenux_logo
    msg_title "$(translate "Reset Monitor Password")"

    # Timestamped backup so the operator can recover the previous state
    # if the reset was a mistake. Includes the secret material — keep
    # this file out of any shared location.
    local backup_file
    backup_file="${auth_file}.bak-$(date -u +%Y%m%d%H%M%S)"
    if ! cp -a "$auth_file" "$backup_file" 2>/dev/null; then
        msg_error "$(translate "Could not back up the existing auth.json")"
        msg_success "$(translate "Press Enter to return to menu...")"
        read -r
        return
    fi
    chmod 0600 "$backup_file" 2>/dev/null || true
    msg_ok "$(translate "Backup saved to:") $backup_file"

    msg_info "$(translate "Stopping ProxMenux Monitor service...")"
    systemctl stop "$MONITOR_SERVICE" >/dev/null 2>&1 || true
    msg_ok "$(translate "Service stopped.")"

    msg_info "$(translate "Clearing login credentials...")"
    local tmp
    tmp=$(mktemp)
    if [ "$unreadable" = 1 ]; then
        rm -f "$tmp" "$auth_file"
        msg_ok "$(translate "Unreadable authentication file set aside.")"
    # The next account set up takes over the main administrator's uid, so
    # its API tokens keep working (auth_manager.PREVIOUS_ADMIN).
    elif jq '
            .previous_admin = ((([.users[]? | select(.legacy == true)] + [.users[]? | select(.profile == "admin")])
                                | map(select(.uid)) | first
                                | if . then {uid: .uid, session_version: (.session_version // 0)} else null end)
                               // .previous_admin)
          | .enabled       = false
          | .configured    = false
          | .username      = ""
          | .password_hash = ""
          | .declined      = false
          | del(.access_mode)
          | .totp_enabled  = false
          | .totp_secret   = null
          | .backup_codes  = []
          | .users         = []
          | .pve_auth      = false
        ' "$auth_file" > "$tmp" 2>/dev/null; then
        chmod 0600 "$tmp" 2>/dev/null || true
        mv "$tmp" "$auth_file"
        msg_ok "$(translate "Credentials cleared. jwt_secret and API tokens preserved.")"
    else
        rm -f "$tmp"
        msg_error "$(translate "Failed to update auth.json — restoring backup.")"
        cp -a "$backup_file" "$auth_file"
        systemctl start "$MONITOR_SERVICE" >/dev/null 2>&1 || true
        msg_success "$(translate "Press Enter to return to menu...")"
        read -r
        return
    fi

    # A full account reset must not enforce the previous sign-in policy
    # when the next administrator completes setup.
    rm -f -- "$MONITOR_CONFIG_DIR/oidc-only" || msg_warn "$(translate "Could not restore password sign-in.")"
    msg_info "$(translate "Restarting ProxMenux Monitor service...")"
    if systemctl start "$MONITOR_SERVICE" >/dev/null 2>&1; then
        msg_ok "$(translate "Service restarted.")"
    else
        msg_warn "$(translate "Could not restart the service — start it manually with systemctl start") $MONITOR_SERVICE"
    fi

    # The next visit decides again: a new setup code keeps that decision to
    # whoever reset it from this console.
    local setup_code=""
    if create_monitor_setup_code; then
        setup_code=$(head -n 1 "$MONITOR_SETUP_CODE_FILE")
    fi

    local server_ip
    server_ip=$(hostname -I | awk '{print $1}')
    echo ""
    msg_success "$(translate "Password reset completed.")"
    echo ""
    if [ -n "$server_ip" ]; then
        msg_info2 "$(translate "Open the dashboard to create a new admin account:")"
        echo -e "${TAB}${BL}http://${server_ip}:8008${CL}"
    else
        msg_info2 "$(translate "Open the dashboard from this host on port 8008 to create a new admin account.")"
    fi
    if [ -n "$setup_code" ]; then
        echo -e "${TAB}$(translate "Setup code:") ${YWB}${setup_code}${CL}"
    fi
    echo ""
    msg_success "$(translate "Press Enter to return to menu...")"
    read -r
}

show_monitor_status() {
    clear
    show_proxmenux_logo
    msg_title "$(translate "ProxMenux Monitor Service Verification")"
    echo ""
    
    local status=$(check_monitor_status)
    
    if [ "$status" = "not_installed" ]; then
        msg_warn "$(translate "ProxMenux Monitor is not installed")"
        echo ""
        msg_info2 "$(translate "To install the monitor, reinstall ProxMenux with the latest version")"
    else
        msg_info2 "$(translate "Service Status"): $MONITOR_SERVICE"
        echo ""
        
        if [ "$status" = "active" ]; then
            msg_ok "$(translate "Service is active and running")"
            
            local server_ip=$(hostname -I | awk '{print $1}')
            if [ -n "$server_ip" ]; then
                echo -e "${TAB}${GN}🌐 $(translate "Monitor URL")${CL}: ${BL}http://${server_ip}:8008${CL}"
            fi
        else
            msg_warn "$(translate "Service is inactive")"
        fi
        
        echo ""
        msg_info2 "$(translate "Detailed service information"):"
        echo ""
        systemctl status "$MONITOR_SERVICE" --no-pager -l
    fi
    
    echo ""
    msg_success "$(translate "Press Enter to continue...")"
    read -r
}

# ==========================================================
show_config_menu() {
    while true; do
        local menu_options=()
        local option_actions=()
        
        local monitor_status=$(check_monitor_status)
        local option_num=1
        
        if [ "$monitor_status" != "not_installed" ]; then
            if [ "$monitor_status" = "active" ]; then
                menu_options+=("$option_num" "$(translate "Deactivate ProxMenux Monitor")")
                option_actions[$option_num]="toggle_monitor"
            else
                menu_options+=("$option_num" "$(translate "Activate ProxMenux Monitor")")
                option_actions[$option_num]="toggle_monitor"
            fi
            ((option_num++))
            
            menu_options+=("$option_num" "$(translate "Show Monitor Service Status")")
            option_actions[$option_num]="show_monitor_status"
            ((option_num++))

            menu_options+=("$option_num" "$(translate "Reset ProxMenux Monitor Password")")
            option_actions[$option_num]="reset_monitor_password"
            ((option_num++))

            if [[ -e "$MONITOR_CONFIG_DIR/oidc-only" || -L "$MONITOR_CONFIG_DIR/oidc-only" ]]; then
                menu_options+=("$option_num" "$(translate "Restore Monitor password sign-in")")
                option_actions[$option_num]="restore_monitor_password_sign_in"
                ((option_num++))
            fi

            menu_options+=("$option_num" "$(translate "Show Monitor Setup Code")")
            option_actions[$option_num]="show_monitor_setup_code"
            ((option_num++))

            menu_options+=("$option_num" "$(translate "Monitor Listen Address")")
            option_actions[$option_num]="set_monitor_listen"
            ((option_num++))
        fi

        menu_options+=("$option_num" "$(translate "Change Release Channel")")
        option_actions[$option_num]="change_release_channel"
        ((option_num++))

        # Translation/Normal split is gone — single menu now. Change Language
        # is always available since every install ships the lang/*.json cache.
        menu_options+=("$option_num" "$(translate "Change Language")")
        option_actions[$option_num]="change_language"
        ((option_num++))

        menu_options+=("$option_num" "$(translate "Show Version Information")")
        option_actions[$option_num]="show_version_info"
        ((option_num++))

        menu_options+=("$option_num" "$(translate "Uninstall ProxMenux")")
        option_actions[$option_num]="uninstall_proxmenu"
        ((option_num++))

        menu_options+=("$option_num" "$(translate "Return to Main Menu")")
        option_actions[$option_num]="return_main"
        
        # An action given as argument, as the menu search does, is opened
        # first; the menu follows.
        OPTION=""
        if [[ -n "$PRESELECTED_OPTION" ]]; then
            local index
            for index in "${!option_actions[@]}"; do
                [[ "${option_actions[$index]}" == "$PRESELECTED_OPTION" ]] && OPTION="$index"
            done
            PRESELECTED_OPTION=""
        fi
        # Show menu
        [[ -n "$OPTION" ]] || OPTION=$(dialog --clear --backtitle "$BACKTITLE" \
                        --title "$(translate "Configuration Menu")" \
                        --menu "$(translate "Select an option:")" 20 70 10 \
                        "${menu_options[@]}" 3>&1 1>&2 2>&3)
        
        # Execute selected action
        case "${option_actions[$OPTION]}" in
            "toggle_monitor")
                toggle_monitor_service
                ;;
            "show_monitor_status")
                show_monitor_status
                ;;
            "reset_monitor_password")
                reset_monitor_password
                ;;
            "restore_monitor_password_sign_in")
                restore_monitor_password_sign_in
                ;;
            "show_monitor_setup_code")
                show_monitor_setup_code
                ;;
            "set_monitor_listen")
                set_monitor_listen
                ;;
            "change_release_channel")
                change_release_channel
                ;;
            "change_language")
                change_language
                ;;
            "show_version_info")
                show_version_info
                ;;
            "uninstall_proxmenu")
                uninstall_proxmenu
                ;;
            "return_main"|"")
                exec bash "$LOCAL_SCRIPTS/menus/main_menu.sh"
                ;;
        esac
    done
}

# ==========================================================
change_language() {
    local new_language current selected key value tmp
    current=$(jq -r '.monitor_language_source // "browser"' "$CONFIG_FILE" 2>/dev/null)
    [[ "$current" == tui ]] || current=browser
    new_language=$(dialog --clear --backtitle "$BACKTITLE" \
                          --title "$(translate "Change Language")" \
                          --menu "$(translate "Select a new language for the menu:")" 23 72 10 \
                          "en" "$(translate "English")" \
                          "de" "$(translate "German")" \
                          "es" "$(translate "Spanish")" \
                          "fr" "$(translate "French")" \
                          "it" "$(translate "Italian")" \
                          "pt" "$(translate "Portuguese")" \
                          "sk" "Slovenčina" \
                          "sv" "Svenska" \
                          "ru" "Русский" \
                          "Monitor" "$(translate "Monitor language source")" 3>&1 1>&2 2>&3) || return 0
    case "$new_language" in
        Monitor)
            selected=$(dialog --clear --backtitle "$BACKTITLE" \
                       --title "$(translate "Monitor language source")" \
                       --default-item "$current" \
                       --menu "$(translate "Used on page load unless a language was selected in Monitor.")" 14 72 2 \
                       "browser" "$(translate "Browser language")" \
                       "tui" "$(translate "ProxMenux menu language")" 3>&1 1>&2 2>&3) || return 0
            [[ "$selected" == browser || "$selected" == tui ]] || return 0
            [[ "$selected" != "$current" ]] || return 0
            key=monitor_language_source
            value=$selected
            ;;
        en|de|es|fr|it|pt|sk|sv|ru)
            key=language
            value=$new_language
            ;;
        *) return 0 ;;
    esac

    if ! save_language_setting "$key" "$value"; then
        dialog --clear --backtitle "$BACKTITLE" --msgbox "$(translate "Could not save language settings.")" 9 60
        return 0
    fi
    [[ "$key" == language ]] || return 0
    dialog --clear --backtitle "$BACKTITLE" \
           --title "$(translate "Language Change")" \
           --msgbox "\n\n$(translate "Language changed to") $new_language" 10 50
    exec bash "$LOCAL_SCRIPTS/menus/config_menu.sh"
}

save_language_setting() (
    local key=$1 value=$2 tmp
    tmp=$(mktemp "${CONFIG_FILE}.XXXXXX") || return 1
    trap 'rm -f -- "$tmp"' EXIT
    if [[ -e "$CONFIG_FILE" ]]; then
        [[ -f "$CONFIG_FILE" && ! -L "$CONFIG_FILE" ]] || return 1
        cp -p -- "$CONFIG_FILE" "$tmp" || return 1
        jq -es --arg key "$key" --arg value "$value" \
            'select(length == 1 and (.[0] | type) == "object") | .[0] | .[$key] = $value' \
            "$CONFIG_FILE" > "$tmp" || return 1
        cmp -s "$tmp" "$CONFIG_FILE" && return 0
    else
        jq -n --arg key "$key" --arg value "$value" '{($key): $value}' > "$tmp" || return 1
    fi
    mv -f -- "$tmp" "$CONFIG_FILE"
)

# ==========================================================
show_version_info() {
    local version info_message release_channel beta_version
    release_channel=$(get_release_channel)
    
    if [ -f "$LOCAL_VERSION_FILE" ]; then
        version=$(<"$LOCAL_VERSION_FILE")
    else
        version="Unknown"
    fi
    
    info_message+="$(translate "Current ProxMenux version:") $version\n"
    info_message+="$(translate "Release channel:") $(release_channel_label "$release_channel")\n"
    if [ "$release_channel" = "beta" ] && [ -f "$BETA_VERSION_FILE" ]; then
        beta_version=$(head -n 1 "$BETA_VERSION_FILE" 2>/dev/null)
        [ -n "$beta_version" ] && info_message+="$(translate "Beta version:") $beta_version\n"
    fi
    info_message+="\n"
    
    # Translation/Normal split is gone — single install path now.
    # Translation support is always present via the lang/*.json cache.
    info_message+="$(translate "Installed components:")\n"
    if [ -f "$CONFIG_FILE" ]; then
        while IFS=': ' read -r component value; do
            case "$component" in
                "language"|"monitor_language_source"|"monitor_listen"|"snippets_storage"|"beta_program"|"beta_version"|"install_branch"|"update_available")
                    continue
                    ;;
            esac
            local status
            if echo "$value" | jq -e '.status' >/dev/null 2>&1; then
                status=$(echo "$value" | jq -r '.status')
            else
                status="$value"
            fi
            local translated_status=$(translate "$status")
            case "$status" in
                "installed"|"already_installed"|"installed_from_github"|"created"|"already_exists"|"upgraded"|"updated")
                    info_message+="✓ $component: $translated_status\n"
                    ;;
                *)
                    info_message+="✗ $component: $translated_status\n"
                    ;;
            esac
        done < <(jq -r 'to_entries[] | "\(.key): \(.value)"' "$CONFIG_FILE")
    else
        info_message+="$(translate "No installation information available.")\n"
    fi
    
    info_message+="\n$(translate "ProxMenux files:")\n"
    [ -f "$INSTALL_DIR/$MENU_SCRIPT" ] && info_message+="✓ $MENU_SCRIPT → $INSTALL_DIR/$MENU_SCRIPT\n" || info_message+="✗ $MENU_SCRIPT\n"
    [ -f "$UTILS_FILE" ] && info_message+="✓ utils.sh → $UTILS_FILE\n" || info_message+="✗ utils.sh\n"
    [ -f "$CONFIG_FILE" ] && info_message+="✓ config.json → $CONFIG_FILE\n" || info_message+="✗ config.json\n"
    [ -f "$LOCAL_VERSION_FILE" ] && info_message+="✓ version.txt → $LOCAL_VERSION_FILE\n" || info_message+="✗ version.txt\n"
    
    # Language section: always present now that translations are static
    # JSON lookups. Show the configured language and the lang/ directory
    # so the operator can verify the cache is in place.
    current_language=$(jq -r '.language // "en"' "$CONFIG_FILE" 2>/dev/null)
    [[ -z "$current_language" || "$current_language" == "null" ]] && current_language="en"
    info_message+="\n$(translate "Current language:")\n${current_language}\n"
    if [ -d "$BASE_DIR/lang" ]; then
        info_message+="✓ $(translate "Translation files:") $BASE_DIR/lang/\n"
    else
        info_message+="✗ $(translate "Translation files:") $(translate "missing")\n"
    fi
    
    # Display information in a scrollable text box
    tmpfile=$(mktemp)
    echo -e "$info_message" > "$tmpfile"
    dialog --clear --backtitle "$BACKTITLE" \
           --title "$(translate "ProxMenux Information")" \
           --textbox "$tmpfile" 25 80
    rm -f "$tmpfile"
}

# ==========================================================
uninstall_proxmenu() {
    local FUNC_VERSION="1.0"
    # Pending native tasks outlive the console. Do not erase their operation
    # journal or permit reinstall to forget a reservation.
    if [[ -f "$BASE_DIR/scripts/lxc/plain_lxc.py" ]] && ! /usr/bin/python3 -I -B \
        "$BASE_DIR/scripts/lxc/plain_lxc.py" --check-uninstall >/dev/null; then
        dialog --msgbox "$(translate "Check pending plain LXC operations before uninstalling ProxMenux.")" 10 70
        return 1
    fi
    # The records of the OCI applications stay for a later installation. One
    # whose update or recovery stopped halfway is recovered first: its record
    # and backup are what brings the application back.
    local oci_registry="$BASE_DIR/oci/instances" oci_pending=""
    local oci_pending_check='
import sys
from pathlib import Path
registry = Path(sys.argv[1])
sys.path.insert(0, sys.argv[2])
try:
    import oci_instances as instances
    names = sorted((path.name for path in registry.iterdir() if path.name.isdecimal()), key=int)
except Exception:
    sys.exit(0)
pending = []
for name in names:
    try:
        if instances.operation_pending(instances.read(registry, int(name))):
            pending.append("CT " + name)
    except Exception:
        continue
print(", ".join(pending))
'
    if [[ -d "$oci_registry" ]]; then
        oci_pending=$(/usr/bin/python3 -I -B -c "$oci_pending_check" "$oci_registry" "$BASE_DIR/oci/engine/remote" 2>/dev/null)
    fi
    if [[ -n "$oci_pending" ]]; then
        dialog --msgbox "$(translate "An update or recovery of these OCI applications stopped halfway. Before uninstalling ProxMenux, open each one in the OCI management menu and recover it:")\n\n$oci_pending" 14 70
        return 1
    fi
    # The optimizations stay after the uninstall, and so does nothing that reverts them.
    local tools_json="$BASE_DIR/installed_tools.json" applied_tools=""
    if [[ -f "$tools_json" ]] && command -v jq >/dev/null 2>&1; then
        applied_tools=$(jq -r 'to_entries | map(select(.value==true or .value.installed?==true)) | .[].key' \
            "$tools_json" 2>/dev/null | paste -sd, - | sed 's/,/, /g')
    fi
    if [[ -n "$applied_tools" ]] && ! dialog --clear --backtitle "$BACKTITLE" \
                --title "Uninstall ProxMenux" \
                --yesno "\n$(translate "These optimizations are still applied:")\n\n$applied_tools\n\n$(translate "Uninstalling ProxMenux leaves them in place, with no menu left to revert them. To revert them first, use Post-Install > Uninstall optimizations.")\n\n$(translate "Uninstall ProxMenux anyway?")" 18 76; then
        return
    fi

    pmx_journal_context "uninstall_proxmenu" "$FUNC_VERSION"
    if ! dialog --clear --backtitle "$BACKTITLE" \
                --title "Uninstall ProxMenux" \
                --yesno "\n$(translate "Are you sure you want to uninstall ProxMenux?")" 8 60; then
        return
    fi
    
    local deps_to_remove=""

    deps_to_remove=$(dialog --clear --backtitle "$BACKTITLE" \
                           --title "Remove Dependencies" \
                           --checklist "Select dependencies to remove:" 12 60 2 \
                           "dialog" "Interactive dialog boxes" OFF \
                           "jq" "JSON processor" OFF \
                           3>&1 1>&2 2>&3)

    # Share the CLI's ephemeral lock, outside the tree being removed. Holding
    # it through the whole uninstall closes the check/delete/new-admission race.
    local plain_lxc_lock_fd=""
    if [[ -f "$BASE_DIR/scripts/lxc/plain_lxc.py" ]]; then
        install -d -m 0700 /run/proxmenux-plain-lxc || return 1
        (umask 077; : >> /run/proxmenux-plain-lxc/controller.lock) || return 1
        exec {plain_lxc_lock_fd}<> /run/proxmenux-plain-lxc/controller.lock || return 1
        if ! flock -n "$plain_lxc_lock_fd"; then
            exec {plain_lxc_lock_fd}>&-
            dialog --msgbox "$(translate "Check pending plain LXC operations before uninstalling ProxMenux.")" 10 70
            return 1
        fi
    fi

    # Members of multi-container applications keep their route hook after
    # ProxMenux is gone: it must be the form that does nothing without it.
    local public_routes="$BASE_DIR/oci/engine/remote/oci_stack_public_routes.py"
    if [[ -f "$public_routes" ]] && ! /usr/bin/python3 -I -B "$public_routes" refresh >/dev/null 2>&1; then
        [[ -n "$plain_lxc_lock_fd" ]] && exec {plain_lxc_lock_fd}>&-
        dialog --msgbox "$(translate "The network routes of multi-container applications could not be updated. Check that the cluster has quorum and try again.")" 10 70
        return 1
    fi

    # The OCI registry lock is held to the end, so no OCI operation starts
    # between the check below and the removal.
    local oci_lock_fd="" keep_oci_records=0 oci_kept_note=""
    if [[ -d "$oci_registry" && ! -L "$BASE_DIR/oci" && ! -L "$oci_registry" && ! -L "$oci_registry/.lock" ]]; then
        if ! exec {oci_lock_fd}>> "$oci_registry/.lock"; then
            [[ -n "$plain_lxc_lock_fd" ]] && exec {plain_lxc_lock_fd}>&-
            dialog --msgbox "$(translate "Uninstallation stopped. Review pending operations before trying again.")" 10 70
            return 1
        fi
        chmod 600 "$oci_registry/.lock" 2>/dev/null
        if ! flock -n "$oci_lock_fd"; then
            dialog --infobox "$(translate "Waiting for the OCI operation in progress to finish...")" 5 70
            if ! flock -w 30 "$oci_lock_fd"; then
                exec {oci_lock_fd}>&-
                [[ -n "$plain_lxc_lock_fd" ]] && exec {plain_lxc_lock_fd}>&-
                dialog --msgbox "$(translate "An OCI application operation is in progress. Wait for it to finish and try again.")" 10 70
                return 1
            fi
        fi
        oci_pending=$(/usr/bin/python3 -I -B -c "$oci_pending_check" "$oci_registry" "$BASE_DIR/oci/engine/remote" 2>/dev/null)
        if [[ -n "$oci_pending" ]]; then
            exec {oci_lock_fd}>&-
            [[ -n "$plain_lxc_lock_fd" ]] && exec {plain_lxc_lock_fd}>&-
            dialog --msgbox "$(translate "An update or recovery of these OCI applications stopped halfway. Before uninstalling ProxMenux, open each one in the OCI management menu and recover it:")\n\n$oci_pending" 14 70
            return 1
        fi
        if [[ -n "$(find "$oci_registry" -mindepth 1 -maxdepth 1 ! -name .lock -print -quit 2>/dev/null)" ]]; then
            keep_oci_records=1
            # Translated now: the translations go with ProxMenux.
            oci_kept_note="$(translate "The records of the OCI applications were kept, so reinstalling ProxMenux finds them again:")"
        fi
    fi

    # Perform uninstallation with progress bar
    (
        # The lock stays with this shell, never with a process started below.
        [[ -n "$oci_lock_fd" ]] && exec {oci_lock_fd}>&-
        if [[ -f "$BASE_DIR/scripts/lxc/plain_lxc.py" ]] && ! /usr/bin/python3 -I -B \
            "$BASE_DIR/scripts/lxc/plain_lxc.py" --check-uninstall >/dev/null; then
            echo "100" ; echo "$(translate "Plain LXC state needs review; uninstallation stopped.")"
            exit 1
        fi
        echo "10" ; echo "Removing ProxMenu files..."
        sleep 1

        # Purge the legacy googletrans virtualenv if it was left over from
        # a pre-static-translations install. Cheap idempotent check.
        if [ -d "/opt/googletrans-env" ]; then
            echo "30" ; echo "Removing legacy googletrans virtualenv..."
            pmx_record_execution "Remove legacy googletrans virtual environment" "rm -rf /opt/googletrans-env"
            rm -rf "/opt/googletrans-env"
        fi

        echo "50" ; echo "Removing ProxMenu files..."
        remove_usbip_sharing
        remove_oci_watchdog
        pmx_remove_file "$INSTALL_DIR/$MENU_SCRIPT"
        pmx_remove_file "/usr/local/bin/proxmenux-console"
        if [[ "$keep_oci_records" == 1 ]]; then
            pmx_record_execution "Remove ProxMenux application directory (OCI records kept)" \
                "find $BASE_DIR -mindepth 1 -maxdepth 1 ! -name oci -exec rm -rf {} +; find $BASE_DIR/oci -mindepth 1 -maxdepth 1 ! -name instances -exec rm -rf {} +"
            find "$BASE_DIR" -mindepth 1 -maxdepth 1 ! -name oci -exec rm -rf {} +
            find "$BASE_DIR/oci" -mindepth 1 -maxdepth 1 ! -name instances -exec rm -rf {} +
        else
            pmx_record_execution "Remove ProxMenux application directory" "rm -rf $BASE_DIR"
            rm -rf "$BASE_DIR"
        fi
        remove_registry_logins
        
        # Remove selected dependencies
        if [ -n "$deps_to_remove" ]; then
            echo "70" ; echo "Removing selected dependencies..."
            read -r -a DEPS_ARRAY <<< "$(echo "$deps_to_remove" | tr -d '"')"
            for dep in "${DEPS_ARRAY[@]}"; do
                pmx_record_execution "Mark ProxMenux dependency as automatic" "apt-mark auto $dep"
                apt-mark auto "$dep" >/dev/null 2>&1
                pmx_record_execution "Remove selected ProxMenux dependency" "apt-get -y --purge autoremove $dep"
                apt-get -y --purge autoremove "$dep" >/dev/null 2>&1
            done
            pmx_record_execution "Remove unused ProxMenux dependencies" "apt-get autoremove -y --purge"
            apt-get autoremove -y --purge >/dev/null 2>&1
        fi

        echo "80" ; echo "Removing ProxMenux Monitor..."
        pmx_record_execution "Uninstall ProxMenux Monitor" "uninstall_proxmenux_monitor"
        uninstall_proxmenux_monitor
        
        echo "90" ; echo "Restoring system files..."
        # Restore .bashrc and motd
        if [ -f /root/.bashrc.bak ]; then
            pmx_write_file /root/.bashrc < /root/.bashrc.bak
            pmx_remove_file /root/.bashrc.bak
        fi
        if [ -f /etc/motd.bak ]; then
            pmx_write_file /etc/motd < /etc/motd.bak
            pmx_remove_file /etc/motd.bak
        else
            pmx_edit_file /etc/motd '/This system is optimised by: ProxMenux/d'
        fi

        # The change journal above writes under BASE_DIR again.
        if [[ "$keep_oci_records" == 1 ]]; then
            find "$BASE_DIR" -mindepth 1 -maxdepth 1 ! -name oci -exec rm -rf {} +
            find "$BASE_DIR/oci" -mindepth 1 -maxdepth 1 ! -name instances -exec rm -rf {} +
        else
            rm -rf "$BASE_DIR"
        fi
        
        echo "100" ; echo "Uninstallation complete!"
        sleep 1
        
    ) | dialog --clear --backtitle "$BACKTITLE" \
               --title "Uninstalling ProxMenux" \
               --gauge "Starting uninstallation..." 10 60 0

    local uninstall_worker_status="${PIPESTATUS[0]}"
    if [[ "$uninstall_worker_status" != 0 ]]; then
        [[ -n "$oci_lock_fd" ]] && exec {oci_lock_fd}>&-
        [[ -n "$plain_lxc_lock_fd" ]] && exec {plain_lxc_lock_fd}>&-
        dialog --msgbox "$(translate "Uninstallation stopped. Review pending operations before trying again.")" 10 70
        return 1
    fi
    
    # Show completion message
    local final_message="ProxMenux has been uninstalled successfully.\n\n"
    if [ -n "$deps_to_remove" ]; then
        final_message+="The following dependencies were removed:\n$deps_to_remove\n\n"
    fi
    local final_height=12 final_width=60
    if [[ -n "$oci_kept_note" ]]; then
        final_message+="$oci_kept_note\n$oci_registry\n\n"
        final_height=16 final_width=72
    fi
    final_message+="Thank you for using ProxMenux!"
    
    dialog --clear --backtitle "$BACKTITLE" \
           --title "Uninstallation Complete" \
           --msgbox "$final_message" "$final_height" "$final_width"
    clear    
    exit 0
}

# ==========================================================
# Main execution
PRESELECTED_OPTION="${1:-}"
show_config_menu
