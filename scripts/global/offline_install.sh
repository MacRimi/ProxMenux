#!/bin/bash

# ==========================================================
# ProxMenux - Offline installation
# ==========================================================
# Author      : jcastro
# GitHub      : github.com/jcastro
# Maintainer  : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# Last Updated: 28/12/2026
# ==========================================================
# Description:
# Check dependencies, essential local files and the native Monitor
# checksum before either installer changes the node.
# ==========================================================
pmx_check_local_source() {
    local tool file image checksum actual
    for tool in jq dialog whiptail curl git python3 sha256sum; do
        if ! command -v "$tool" >/dev/null; then
            echo "Offline installation requires $tool. Install it first." >&2
            return 1
        fi
    done
    case "$TEMP_DIR/" in
        "$BASE_DIR/"*|"$INSTALL_DIR/"*|"$LEGACY_VENV_PATH/"*)
            echo "Run the offline installer from outside the installation directories." >&2
            return 1 ;;
    esac
    for file in menu version.txt install_proxmenux.sh scripts/utils.sh \
            scripts/menus/main_menu.sh plugins/README.md scripts/console/proxmenux-console AppImage/scripts/appimage_arch.sh \
            lang/{de,es,fr,it,pt,ru,sk,sv}.json oci/catalog/index.json \
            oci/remote/install_oci.sh oci/src/proxmenux_oci/cli.py "$@"; do
        if [[ ! -f "$TEMP_DIR/$file" || ! -s "$TEMP_DIR/$file" ]]; then
            echo "Incomplete offline source, missing $file." >&2
            return 1
        fi
    done
    select_monitor_appimage_arch || {
        echo "ProxMenux Monitor is not available for this architecture ($(uname -m))." >&2
        return 1
    }
    image=$(detect_latest_appimage) || {
        echo "Missing Monitor AppImage for $PMX_APPIMAGE_ARCH." >&2
        return 1
    }
    checksum="$TEMP_DIR/AppImage/ProxMenux-Monitor${PMX_APPIMAGE_SUFFIX}.AppImage.sha256"
    actual=$(cd "$TEMP_DIR/AppImage" && sha256sum -- "${image##*/}") || return 1
    if [[ ! -f "$checksum" || "$actual" != "$(cat "$checksum")" ]]; then
        echo "Missing or incorrect checksum for ${image##*/}." >&2
        return 1
    fi
}
