#!/bin/bash
# ==========================================================
# ProxMenux - Disc that prepares a Windows VM as a template
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# ==========================================================
# Description:
# Builds the small ISO a Windows VM mounts while it is prepared as a template
# with Cloudbase-Init: the preparation script, its settings and the current
# stable installer of Cloudbase-Init, downloaded from its publisher. The
# script checks the installer's signature inside Windows before running it.
# Sourced by vm_creator.sh; needs utils.sh (translate, msg_*).
# ==========================================================

WINDOWS_TEMPLATE_SOURCE="${LOCAL_SCRIPTS:-/usr/local/share/proxmenux/scripts}/vm/windows_template"
WINDOWS_TEMPLATE_ISO_DIR="/var/lib/vz/template/iso"
CLOUDBASE_INIT_URL="https://cloudbase.it/downloads/CloudbaseInitSetup_Stable_x64.msi"

# windows_template_iso_name VMID
windows_template_iso_name() {
  printf 'proxmenux-windows-template-%s.iso' "$1"
}

# build_windows_template_iso VMID USER -> prints the ISO volume (local:iso/...)
build_windows_template_iso() {
  local vmid="$1" user="$2" work name
  [[ "$vmid" =~ ^[1-9][0-9]{2,8}$ && "$user" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,19}$ ]] || return 1
  command -v genisoimage >/dev/null 2>&1 || return 1
  work=$(mktemp -d /var/tmp/proxmenux-windows-template.XXXXXX) || return 1
  name=$(windows_template_iso_name "$vmid")
  if cp "$WINDOWS_TEMPLATE_SOURCE/prepare-template.ps1" "$work/" \
    && sed 's/$/\r/' "$WINDOWS_TEMPLATE_SOURCE/ProxMenux-Template.cmd" > "$work/ProxMenux-Template.cmd" \
    && sed 's/$/\r/' "$WINDOWS_TEMPLATE_SOURCE/README.txt" > "$work/README.txt" \
    && printf '{"username": "%s"}\r\n' "$user" > "$work/settings.json" \
    && curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$work/CloudbaseInitSetup_x64.msi" "$CLOUDBASE_INIT_URL" \
    && [[ -s "$work/CloudbaseInitSetup_x64.msi" ]] \
    && mkdir -p "$WINDOWS_TEMPLATE_ISO_DIR" \
    && genisoimage -quiet -J -R -V PROXMENUX -o "$WINDOWS_TEMPLATE_ISO_DIR/$name.part" "$work" \
    && mv -f "$WINDOWS_TEMPLATE_ISO_DIR/$name.part" "$WINDOWS_TEMPLATE_ISO_DIR/$name"; then
    rm -rf -- "$work"
    printf 'local:iso/%s\n' "$name"
    return 0
  fi
  rm -rf -- "$work"
  rm -f -- "$WINDOWS_TEMPLATE_ISO_DIR/$name.part"
  return 1
}

# The first CD slot the VM leaves free, away from the installer and VirtIO discs.
windows_template_free_slot() {
  local vmid="$1" slot config
  config=$(qm config "$vmid" 2>/dev/null) || return 1
  for slot in ide0 ide1 sata4 sata5; do
    grep -q "^${slot}:" <<<"$config" || { printf '%s\n' "$slot"; return 0; }
  done
  return 1
}
