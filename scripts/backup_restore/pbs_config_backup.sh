#!/bin/bash
# Local, encrypted PBS configuration export. No PVE or remote PBS credentials.
# See scripts/backup_restore/PBS.md for an isolated recovery check.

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
    source "$BASE_DIR/utils.sh"
    source "$BASE_DIR/scripts/global/platform-functions.sh"
    load_language
    initialize_cache
    title=$(translate 'Back up PBS configuration')
    if ! pmx_is_pbs || [[ "$(pmx_platform_field supported)" != true ]]; then
        msg_error "$(translate 'This operation supports PBS 3 on Debian 12 and PBS 4 on Debian 13.')"
        exit 1
    fi
    [[ $EUID -eq 0 ]] || { msg_error "$(translate 'Run this operation as root.')"; exit 1; }
    if ! command -v age > /dev/null; then
        dialog --title "$title" --msgbox "$(translate 'Install the Debian package age to encrypt the backup. No files were created.')" 9 72
        exit 1
    fi
    dialog --clear --defaultno --title "$title" --yesno \
        "$(translate 'Encrypt /etc/proxmox-backup in /root? This includes secrets but excludes datastore contents. Choose a passphrase in age and enter it again to verify the backup. Keep it separately.')" 12 76 || exit 0
    if archive=$(pbs_export_config /etc /root); then
        dialog --title "$title" --msgbox "$(translate 'Backup verified. Copy this encrypted file off the server. Keep the passphrase separately.')"$'\n\n'"$archive" 11 76
    else
        dialog --title "$title" --msgbox "$(translate 'PBS configuration backup failed or was cancelled. No new backup was saved.')" 9 72
        exit 1
    fi
fi
