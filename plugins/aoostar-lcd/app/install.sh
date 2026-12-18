#!/bin/bash
# Installs aoostar-lcd-cards as its README describes for the machine with the
# LCD (one process): asterctl, the package in its own virtual environment, the
# configuration, the udev rule and the systemd service.
#   (no argument)  install it
#   --update       update the code, keeping the configuration
#   --uninstall    remove it, and the packages this plugin installed, keeping
#                  the configuration and the history
set -euo pipefail

REPO="https://github.com/phyrexia/aoostar-lcd-cards.git"
BASE=/opt/aoostar-lcd
SRC="$BASE/src"
VENV="$BASE/venv"
BIN=/usr/local/bin/aoostar-lcd
ASTERCTL=/usr/local/bin/asterctl
CONFIG=/etc/aoostar-lcd/config.yaml
UNIT=/etc/systemd/system/aoostar-lcd.service
RULE=/etc/udev/rules.d/99-aoostar-lcd.rules
# Packages the plugin installed itself, so uninstalling removes only those.
MARK=/etc/aoostar-lcd/.proxmenux-packages

step() { printf '\n\033[1m» %s\033[0m\n' "$*"; }

remove_app() {
    step "Stopping and removing the service"
    systemctl disable --now aoostar-lcd.service 2>/dev/null || true
    rm -f "$UNIT" "$RULE" "$BIN" "$ASTERCTL"
    systemctl daemon-reload
    udevadm control --reload 2>/dev/null || true
    rm -rf "$BASE"
    if [[ -f $MARK ]]; then
        step "Packages installed by the plugin"
        mapfile -t installed < "$MARK"
        DEBIAN_FRONTEND=noninteractive apt-get remove -y "${installed[@]}" || true
        rm -f "$MARK"
    fi
    echo "AOOSTAR LCD cards removed. The configuration in /etc/aoostar-lcd and the history in /var/lib/aoostar-lcd are kept."
}

install_app() {
    step "Packages"
    if ! python3 -c "import ensurepip, venv" 2>/dev/null; then
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv
        install -d -m 0755 /etc/aoostar-lcd
        grep -qx python3-venv "$MARK" 2>/dev/null || echo python3-venv >> "$MARK"
    else
        echo "python3-venv is already installed."
    fi

    step "Source code"
    if [[ -d "$SRC/.git" ]]; then
        git -C "$SRC" fetch --depth 1 -q origin
        git -C "$SRC" reset -q --hard FETCH_HEAD
    else
        rm -rf "$SRC"
        mkdir -p "$BASE"
        git clone -q --depth 1 "$REPO" "$SRC"
    fi
    git -C "$SRC" log -1 --format='%h %s'

    step "asterctl"
    sh "$SRC/scripts/install-asterctl.sh"

    step "Python package"
    [[ -x "$VENV/bin/python" ]] || python3 -m venv "$VENV"
    "$VENV/bin/pip" install -q --upgrade "$SRC"
    if ! "$VENV/bin/python" -c "import yaml, PIL, psutil, aoostar_lcd" 2>/dev/null; then
        echo "Some dependencies are missing: installing them again."
        "$VENV/bin/pip" install -q --upgrade --force-reinstall "$SRC"
        "$VENV/bin/python" -c "import yaml, PIL, psutil, aoostar_lcd"
    fi
    ln -sf "$VENV/bin/aoostar-lcd" "$BIN"
    "$BIN" --version

    step "Configuration"
    if [[ -f "$CONFIG" ]]; then
        echo "Keeping $CONFIG"
    else
        install -d -m 0755 /etc/aoostar-lcd
        install -m 0644 "$SRC/config.example.yaml" "$CONFIG"
        echo "Created $CONFIG from the example: edit it to choose the cards."
    fi
    "$BIN" check -c "$CONFIG"

    step "Device and service"
    install -m 0644 "$SRC/udev/99-aoostar-lcd.rules" "$RULE"
    udevadm control --reload
    udevadm trigger --subsystem-match=tty || true
    install -m 0644 "$SRC/systemd/aoostar-lcd.service" "$UNIT"
    systemctl daemon-reload
    systemctl enable aoostar-lcd.service >/dev/null 2>&1
    systemctl restart aoostar-lcd.service
    echo "AOOSTAR LCD cards running: journalctl -u aoostar-lcd -f"
}

case "${1:-}" in
    --uninstall) remove_app ;;
    ""|--update) install_app ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
esac
