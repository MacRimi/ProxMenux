#!/bin/bash
# Installs ProxDnx with its own installer, from its repository, and connects
# it to this ProxMenux Monitor with the read-only token the Monitor gives the
# plugin (PROXMENUX_MONITOR_URL and PROXMENUX_MONITOR_TOKEN).
#   (no argument)  install it
#   --update       run its installer again: it upgrades in place
#   --uninstall    remove it, and the packages this plugin installed
set -euo pipefail

RAW="https://raw.githubusercontent.com/macedot/ProxDnx/main"
CONF=/root/.config/proxdnx/config.yaml
# Packages the plugin installed itself, so uninstalling removes only those.
MARK=/root/.config/proxdnx/.proxmenux-packages
PACKAGES=(caddy avahi-daemon avahi-utils)

step() { printf '\n\033[1m» %s\033[0m\n' "$*"; }

run_script() {
    local script status=0
    script="$(mktemp)"
    curl -fsSL "$RAW/$1" -o "$script" && bash "$script" "${@:2}" || status=$?
    rm -f "$script"
    return "$status"
}

port_owner() {
    { ss -Hltnp "sport = :$1" 2>/dev/null | grep -o 'users:(("[^"]*"' | head -1 | cut -d'"' -f2; } || true
}

set_key() {
    if grep -q "^$1:" "$CONF"; then
        sed -i -E "s|^$1:.*|$1: \"$2\"|" "$CONF"
    else
        printf '%s: "%s"\n' "$1" "$2" >> "$CONF"
    fi
}

install_app() {
    step "Ports 80 and 443"
    for port in 80 443; do
        owner="$(port_owner "$port")"
        if [[ -n $owner && $owner != caddy ]]; then
            echo "Port $port is used by $owner. ProxDnx publishes the apps through Caddy on ports 80 and 443: free the port and run the installation again." >&2
            exit 1
        fi
    done
    echo "Free, or already used by Caddy."

    step "Packages"
    missing=()
    for package in "${PACKAGES[@]}"; do
        dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q "install ok installed" || missing+=("$package")
    done
    if (( ${#missing[@]} )); then
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}"
        mkdir -p "$(dirname "$MARK")"
        printf '%s\n' "${missing[@]}" >> "$MARK"
    else
        echo "Caddy and Avahi are already installed."
    fi
    systemctl enable --now caddy avahi-daemon >/dev/null 2>&1

    step "ProxDnx"
    run_script install.sh -y

    step "Connection to ProxMenux Monitor"
    if [[ -n ${PROXMENUX_MONITOR_URL:-} ]]; then
        set_key url "$PROXMENUX_MONITOR_URL"
        set_key token "${PROXMENUX_MONITOR_TOKEN:-}"
        echo "Monitor: $PROXMENUX_MONITOR_URL"
        [[ -n ${PROXMENUX_MONITOR_TOKEN:-} ]] && echo "Token: the read-only token \"Plugin proxdnx\" of the Monitor."
        if [[ $PROXMENUX_MONITOR_URL == https://* ]]; then
            # The certificate of Proxmox covers 127.0.0.1 and is signed by the
            # CA of the cluster, which ProxDnx trusts next to the system roots.
            set_key ca_file /etc/pve/pve-root-ca.pem
            [[ -f /etc/pve/local/pveproxy-ssl.pem ]] && echo "Warning: the Monitor uses the certificate uploaded to Proxmox, issued for the name of the host and not for 127.0.0.1, so ProxDnx may not accept it."
        fi
        systemctl restart proxdnx.service
    fi
    sleep 3
    systemctl is-active --quiet proxdnx.service || { journalctl -u proxdnx -n 20 --no-pager; exit 1; }
    token="$(sed -nE 's/^api_token: *"?([^"]*)"?$/\1/p' "$CONF")"
    echo
    echo "ProxDnx is running. Its portal asks for this token the first time:"
    echo "  $token"
}

remove_app() {
    step "ProxDnx"
    run_script uninstall.sh -y
    if [[ -f $MARK ]]; then
        step "Packages installed by the plugin"
        mapfile -t installed < "$MARK"
        DEBIAN_FRONTEND=noninteractive apt-get remove -y "${installed[@]}" || true
        rm -f "$MARK"
    fi
    echo "ProxDnx removed. Its configuration in /root/.config/proxdnx and its logs are kept."
}

case "${1:-}" in
    --uninstall) remove_app ;;
    ""|--update) install_app ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
esac
