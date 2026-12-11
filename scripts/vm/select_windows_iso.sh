#!/usr/bin/env bash

# ==========================================================
# ProxMenux - Windows ISO Selector
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : GPL-3.0
#               https://github.com/MacRimi/ProxMenux/blob/main/LICENSE
# Version     : 1.0
# ==========================================================
# Description:
# Windows installation source selector for the ProxMenux VM
# creator. Offers two paths to obtain the Windows ISO and then
# hands over to the generic VM wizard for CPU, RAM, storage and
# optional GPU passthrough.
#
# Features:
# - Build an up-to-date Windows ISO via the UUP Dump creator.
# - Pick a Windows ISO already present in any Proxmox ISO storage.
# - Auto-detects the latest ISO created by UUP Dump.
# - Exports ISO metadata (name, path, OS_TYPE) for the wizard.
# ==========================================================

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
UUP_REPO="$LOCAL_SCRIPTS/vm"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"
VENV_PATH="/opt/googletrans-env"
ISO_DIR="/var/lib/vz/template/iso"

[[ -f "$UTILS_FILE" ]] && source "$UTILS_FILE"
if [[ -f "$LOCAL_SCRIPTS/global/iso_storage_helpers.sh" ]]; then
  source "$LOCAL_SCRIPTS/global/iso_storage_helpers.sh"
fi
load_language
initialize_cache
mkdir -p "$ISO_DIR"

# The menu of Windows installations: where its heading starts, counted from the
# text above it, and what the dialog adds around its rows.
WINDOWS_MENU_INDENT=6
WINDOWS_MENU_MARGIN=12

function select_windows_iso() {
  local EXIT_FLAG="no"

  local preset=""
  case "${VM_PRESET:-}" in
    uupdump) preset="1" ;;
    iso) preset="2" ;;
    prepare) preset="3" ;;
    convert) preset="4" ;;
    template) preset="5" ;;
  esac
  VM_PRESET=""
  WINDOWS_TEMPLATE_REQUESTED="no"

  # Both columns are as wide as their longest text in this language, so the
  # heading lines up with the bar of each row, as in the Linux menu. The three
  # template options follow the order they are used in.
  local what=("$(translate "Install with ISO from UUP Dump")" "$(translate "Install with personal ISO")"
              "$(translate "Prepare VM as template")" "$(translate "Convert prepared VM into template")"
              "$(translate "Create VM from template")")
  local from=("UUP Dump ISO creator" "$(translate "ISO Storage")" "ISO + Cloudbase-Init" "Sysprep"
              "$(translate "Template (cloud-init)")")
  local c1=0 c2=0 w i header rows=()
  for i in 0 1 2 3 4; do
    w=$(_cell_width "${what[$i]}"); (( w > c1 )) && c1=$w
    w=$(_cell_width "${from[$i]}"); (( w > c2 )) && c2=$w
  done
  for i in 0 1 2 3 4; do
    rows+=("$(_pad_cell "${what[$i]}" $((c1 + 1)))│ $(_pad_cell "${from[$i]}" "$c2")")
  done
  header="$(_pad_cell "$(printf '%*s' "$WINDOWS_MENU_INDENT" '')$(translate "Description")" $((WINDOWS_MENU_INDENT + c1)))│ $(translate "Source")"

  local install rc
  while [[ "$EXIT_FLAG" != "yes" ]]; do
    if [[ -n "$preset" ]]; then
      CHOICE="$preset"
      preset=""
    else
      CHOICE=$(dialog --clear --colors \
        --backtitle "ProxMenux" \
        --title "$(translate "Windows Installation Options")" \
        --menu "\n$(translate "Select the type of Windows installation:")\n\n$header" \
        22 $((c1 + c2 + 3 + WINDOWS_MENU_MARGIN)) 11 \
        1 "${rows[0]}" \
        2 "${rows[1]}" \
        "" "" \
        "" "\Z4──────── $(translate "Windows templates with Cloudbase-Init") ────────\Zn" \
        "" "" \
        3 "${rows[2]}" \
        4 "${rows[3]}" \
        5 "${rows[4]}" \
        "" "" \
        6 "$(translate "Return to main menu")" \
        3>&1 1>&2 2>&3)
    fi

    if [[ $? -ne 0 || "$CHOICE" == "6" ]]; then
      unset ISO_NAME ISO_TYPE ISO_URL ISO_FILE ISO_PATH ISO_VOLID HN
      return 1
    fi

    install=""
    WINDOWS_TEMPLATE_REQUESTED="no"
    case "$CHOICE" in
      1) install="uupdump" ;;
      2) install="iso" ;;
      3)
        install=$(dialog --backtitle "ProxMenux" --no-tags --title "$(translate "Prepare VM as template")" \
          --menu "\n$(translate "Windows is installed as usual, with the ProxMenux disc attached. Once it is installed, run ProxMenux-Template.cmd from that disc: Windows shuts down ready to become a template.")\n\n$(translate "Where does the Windows ISO come from?")" \
          16 78 2 \
          "uupdump" "$(translate "Install with ISO from UUP Dump")" \
          "iso" "$(translate "Install with personal ISO")" \
          3>&1 1>&2 2>&3) || continue
        WINDOWS_TEMPLATE_REQUESTED="yes"
        ;;
      4|5)
        # Ends with 10 when there is nothing to convert or clone yet and the
        # user asks to prepare a Windows VM.
        if [[ "$CHOICE" == "4" ]]; then
          bash "$LOCAL_SCRIPTS/vm/cloud_template_vm.sh" --convert
        else
          bash "$LOCAL_SCRIPTS/vm/cloud_template_vm.sh" --os windows
        fi
        rc=$?
        [[ $rc -eq 10 ]] && preset="3"
        continue
        ;;
      *) continue ;;
    esac

    case "$install" in
      uupdump)
        if source "$UUP_REPO/uupdump_creator.sh"; then
          run_uupdump_creator || return 1
          detect_latest_iso_created || return 1
          EXIT_FLAG="yes"
        else
          msg_error "$(translate "UUP Dump script not found.")"
          return 1
        fi
        ;;
      iso)
        select_existing_iso || return 1
        EXIT_FLAG="yes"
        ;;
    esac
  done
}


function select_existing_iso() {
  local volid
  local name display_name tag storage
  local selected_tag
  declare -A ISO_VOLID_BY_TAG=()
  ISO_LIST=()
  while read -r volid; do
    [[ -z "$volid" ]] && continue
    name=$(iso_name_from_volid "$volid")
    display_name=$(iso_display_name "$name" 58)
    storage=$(iso_storage_from_volid "$volid")
    tag="$display_name"
    if [[ -n "${ISO_VOLID_BY_TAG[$tag]:-}" ]]; then
      tag="$(iso_display_name "$name ($storage)" 58)"
    fi
    ISO_VOLID_BY_TAG["$tag"]="$volid"
    ISO_LIST+=("$tag" "$(iso_dialog_description "$volid")")
  done < <(iso_list_volids "windows")

  if [[ ${#ISO_LIST[@]} -eq 0 ]]; then
    header_info
    msg_error "$(translate "No ISO images found in Proxmox ISO storages.")"
    sleep 2
    return 1
  fi

  selected_tag=$(dialog --backtitle "ProxMenux" --title "$(translate "Available ISO Images")" \
    --menu "$(translate "Choose a Windows ISO to use:")\n\n$(printf '%-58s %-10s %s' "$(translate "ISO")" "$(translate "Storage")" "$(translate "Size")")" 22 86 12 \
    "${ISO_LIST[@]}" 3>&1 1>&2 2>&3)

  [[ -z "$selected_tag" ]] && msg_warn "$(translate "No ISO selected.")" && return 1
  ISO_VOLID="${ISO_VOLID_BY_TAG[$selected_tag]}"

  ISO_FILE=$(iso_name_from_volid "$ISO_VOLID")
  ISO_PATH=$(iso_volid_to_path "$ISO_VOLID")
  ISO_NAME="$ISO_FILE"

  export ISO_PATH ISO_FILE ISO_NAME ISO_VOLID
  export OS_TYPE="2"
  
  return 0
}

function detect_latest_iso_created() {
  ISO_FILE=$(find "$ISO_DIR" -maxdepth 1 -type f -iname "*.iso" ! -iname "virtio*" -printf "%T@ %p\n" | sort -n | awk '{print $2}' | tail -n 1)

  if [[ -z "$ISO_FILE" ]]; then
    msg_error "$(translate "No ISO file detected after UUP Dump process.")"
    sleep 2
    return 1
  fi

  ISO_NAME=$(basename "$ISO_FILE")
  ISO_PATH="$ISO_FILE"
  ISO_VOLID="local:iso/$ISO_NAME"

  export ISO_PATH ISO_FILE ISO_NAME ISO_VOLID
  export OS_TYPE="2"

  return 0
}
