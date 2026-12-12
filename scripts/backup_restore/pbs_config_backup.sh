#!/bin/bash

# ==========================================================
# ProxMenux - Proxmox Backup Server configuration backup
# ==========================================================
# Author      : Jonatan Castro
# GitHub      : github.com/jcastro
# Maintainer  : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# Last Updated: 12/12/2026
# ==========================================================
# Description:
# Encrypt /etc/proxmox-backup with age and verify the archive
# before saving it in /root. Run as root on PBS 3 or 4 in a
# private terminal. Datastores need separate backups.
# See scripts/backup_restore/PBS.md for an isolated recovery check.
# ==========================================================

pbs_export_config() (
    set -o pipefail
    umask 077
    local etc_dir="$1" destination="$2" partial
    local config="$etc_dir/proxmox-backup"
    [[ -d "$config" && ! -L "$config" && -d "$destination" ]] || return 1
    [[ -n "$(find "$config" -xdev -type f -print -quit)" ]] || return 1

    # Refuse a datastore inside the configuration tree, even on the same filesystem.
    local chunks
    chunks=$(find "$config" -xdev -name .chunks -print -quit) || return 1
    [[ -z "$chunks" ]] || return 1

    partial=$(mktemp "$destination/pbs-config-$(date +%Y%m%d-%H%M%S)-XXXXXXXX") || return 1
    trap 'rm -f -- "$partial"' EXIT
    trap 'exit 1' HUP INT TERM
    # age handles the passphrase on the terminal. Neither the passphrase nor a
    # plaintext archive passes through a shell variable or temporary file.
    tar --one-file-system --numeric-owner -czf - -C "$etc_dir" proxmox-backup \
        | age -p > "$partial" || return 1
    age -d "$partial" | tar -tzf - > /dev/null || return 1
    ln "$partial" "$partial.tar.gz.age" || return 1
    printf '%s\n' "$partial.tar.gz.age"
)

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    BASE_DIR="/usr/local/share/proxmenux"
    BACKTITLE="ProxMenux"
    UI_MSG_H=10
    UI_MSG_W=72
    UI_YESNO_H=12
    UI_YESNO_W=76
    source "$BASE_DIR/utils.sh"
    source "$BASE_DIR/scripts/global/platform-functions.sh"
    load_language
    initialize_cache

    # Phase 1. Verify prerequisites and ask before creating a file.
    title=$(translate 'Back up PBS configuration')
    pbs_backup_error() {
        dialog --backtitle "$BACKTITLE" --title "$title" --msgbox "$1" "$UI_MSG_H" "$UI_MSG_W"
        exit 1
    }
    if ! pmx_is_pbs || [[ "$(pmx_platform_field supported)" != true ]]; then
        pbs_backup_error "$(translate 'This operation supports PBS 3 on Debian 12 and PBS 4 on Debian 13.')"
    elif [[ $EUID -ne 0 ]]; then
        pbs_backup_error "$(translate 'Run this operation as root.')"
    elif ! command -v age > /dev/null; then
        pbs_backup_error "$(translate 'Install the Debian package age to encrypt the backup. No files were created.')"
    fi
    dialog --clear --defaultno --backtitle "$BACKTITLE" --title "$title" --yesno \
        "$(translate 'Encrypt /etc/proxmox-backup in /root? This includes secrets but excludes datastore contents. Choose a passphrase in age and enter it again to verify the backup. Keep it separately.')" \
        "$UI_YESNO_H" "$UI_YESNO_W" || exit 0

    # Phase 2. Keep the terminal free for age's own hidden passphrase prompts.
    show_proxmenux_logo
    msg_title "$title"
    msg_ok "$(translate 'Source')  /etc/proxmox-backup"
    msg_ok "$(translate 'Destination Directory')  /root"
    msg_info2 "$(translate 'Choose a passphrase in age, confirm it and enter it again to verify the backup.')"
    status=0
    if archive=$(pbs_export_config /etc /root); then
        msg_ok "$(translate 'Backup verified. Copy this encrypted file off the server. Keep the passphrase separately.')"
        msg_info2 "$archive"
    else
        msg_error "$(translate 'PBS configuration backup failed or was cancelled. No new backup was saved.')"
        status=1
    fi
    msg_success "$(translate 'Press Enter to return to menu...')"
    read -r
    exit "$status"
fi
