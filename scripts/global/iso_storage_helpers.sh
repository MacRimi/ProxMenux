#!/usr/bin/env bash

# ==========================================================
# ProxMenux - ISO Storage Helpers
# ==========================================================
# Shared helpers for VM ISO selection. Proxmox identifies ISO media by
# volume ID (for example: local:iso/debian.iso or nas:iso/win11.iso);
# using the volid lets VMs boot ISOs stored on local, NFS, CIFS or any
# other storage that advertises content=iso.
# ==========================================================

ISO_FALLBACK_DIR="${ISO_FALLBACK_DIR:-/var/lib/vz/template/iso}"

iso_name_from_volid() {
  local volid="$1"
  local rel="${volid#*:}"
  basename "${rel#iso/}"
}

iso_storage_from_volid() {
  local volid="$1"
  echo "${volid%%:*}"
}

iso_volid_matches_filter() {
  local volid="$1"
  local filter="${2:-all}"
  local name lower

  name=$(iso_name_from_volid "$volid")
  lower=$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')
  [[ "$lower" == *.iso ]] || return 1

  case "$filter" in
    windows)
      [[ "$lower" != virtio*.iso ]]
      ;;
    virtio)
      [[ "$lower" == virtio*.iso ]]
      ;;
    all|*)
      return 0
      ;;
  esac
}

iso_path_to_volid() {
  local path="$1"
  local rest storage file

  case "$path" in
    /var/lib/vz/template/iso/*)
      echo "local:iso/$(basename "$path")"
      return 0
      ;;
    /mnt/pve/*/template/iso/*)
      rest="${path#/mnt/pve/}"
      storage="${rest%%/*}"
      file="$(basename "$path")"
      echo "${storage}:iso/${file}"
      return 0
      ;;
  esac

  return 1
}

iso_volid_to_path() {
  local volid="$1"
  local storage rel file path

  if command -v pvesm >/dev/null 2>&1; then
    path=$(pvesm path "$volid" 2>/dev/null || true)
    if [[ -n "$path" ]]; then
      echo "$path"
      return 0
    fi
  fi

  storage=$(iso_storage_from_volid "$volid")
  rel="${volid#*:}"
  file="$(basename "${rel#iso/}")"

  if [[ "$storage" == "local" ]]; then
    echo "/var/lib/vz/template/iso/$file"
  else
    echo "/mnt/pve/$storage/template/iso/$file"
  fi
}

# The picker of existing media and new downloads see the same active stores.
# A store need not contain an ISO yet. pvesm reports available space in KiB.
iso_active_storages() {
  local status
  status=$(pvesm status -content iso 2>/dev/null) || return 1
  awk 'NR > 1 && $3 == "active" {print $1, $2, $6}' <<<"$status"
}

iso_choose_storage() {
  local name type available selected details free_label
  free_label=$(translate "Free:")
  local -a choices=()
  while read -r name type available; do
    [[ -n "$name" ]] || continue
    details="$type"
    if [[ "$available" =~ ^[0-9]+$ ]]; then
      details=$(awk -v type="$type" -v label="$free_label" -v kib="$available" \
        'BEGIN {printf "%-10s %s %.1f GiB", type, label, kib / 1048576}')
    fi
    choices+=("$name" "$details")
  done < <(iso_active_storages)

  # Only the standalone UUP utility also accepts a non-PVE output folder.
  if [[ "${2:-}" == include-directory ]]; then
    choices+=("@" "$(translate "Enter destination path for ISO file")")
  fi

  case "${#choices[@]}" in
    0) dialog --backtitle "ProxMenux" --msgbox "$(translate "No active ISO storage is available.")" 8 70 >&2; return 1 ;;
    2) printf '%s\n' "${choices[0]}"; return 0 ;;
  esac

  selected=$(dialog --backtitle "ProxMenux" --title "$(translate "ISO Storage")" \
    --menu "$(translate "Where should the ISO be saved?")\n$1" \
    19 76 9 "${choices[@]}" 3>&1 1>&2 2>&3) || return 1
  local i
  for ((i=0; i<${#choices[@]}; i+=2)); do
    if [[ "$selected" == "${choices[i]}" ]]; then
      printf '%s\n' "$selected"
      return 0
    fi
  done
  return 1
}

# For writes never guess a local directory from the storage name. An empty
# store can use a custom path or content-dirs, and a mount can go offline.
iso_download_path() {
  local volid="$1" path file="${1#*:iso/}"
  if [[ "$volid" == *:iso/* && "$file" != */* && "$file" == *.[iI][sS][oO] ]] \
    && path=$(pvesm path "$volid" 2>/dev/null) \
    && [[ "$path" == /* && "${path##*/}" == "$file" && -d "${path%/*}" \
          && ! -L "$path" && ( ! -e "$path" || -f "$path" ) \
          && ( -s "$path" || -w "${path%/*}" ) ]]; then
    printf '%s\n' "$path"
    return 0
  fi
  msg_error "$(translate "Could not determine a valid ISO storage directory.") $volid" >&2
  return 1
}

iso_select_download() {
  local store path
  store=$(iso_choose_storage "$1") || return 1
  path=$(iso_download_path "$store:iso/$1") || return 1
  printf -v "$2" '%s' "$store:iso/$1"
  printf -v "$3" '%s' "$path"
}

iso_check_destination() {
  local store="${1%%:*}"
  if iso_active_storages | awk -v id="$store" '$1 == id {found=1} END {exit !found}' \
    && [[ "$(iso_download_path "$1")" == "$2" ]]; then
    return 0
  fi
  msg_error "$(translate "ISO storage is unavailable or has changed.") $1" >&2
  return 1
}

iso_list_volids() {
  local filter="${1:-all}"
  local storage volid path
  local -a volids=()

  if command -v pvesm >/dev/null 2>&1; then
    while read -r storage; do
      [[ -z "$storage" ]] && continue
      while read -r volid; do
        [[ -z "$volid" ]] && continue
        if iso_volid_matches_filter "$volid" "$filter"; then
          volids+=("$volid")
        fi
      done < <(pvesm list "$storage" --content iso 2>/dev/null | awk 'NR>1 {print $1}')
    done < <(iso_active_storages | awk '{print $1}')
  fi

  if [[ ${#volids[@]} -eq 0 && -d "$ISO_FALLBACK_DIR" ]]; then
    while read -r path; do
      volid=$(iso_path_to_volid "$path" 2>/dev/null || true)
      [[ -z "$volid" ]] && continue
      if iso_volid_matches_filter "$volid" "$filter"; then
        volids+=("$volid")
      fi
    done < <(find "$ISO_FALLBACK_DIR" -maxdepth 1 -type f -iname "*.iso" | sort)
  fi

  [[ ${#volids[@]} -gt 0 ]] && printf '%s\n' "${volids[@]}" | sort -u
}

iso_human_size() {
  local path="$1"
  local bytes

  [[ -f "$path" ]] || { echo "-"; return 0; }

  if command -v du >/dev/null 2>&1; then
    du -h "$path" 2>/dev/null | awk '{print $1}'
    return 0
  fi

  bytes=$(wc -c < "$path" 2>/dev/null || echo "")
  [[ -n "$bytes" ]] && echo "${bytes}B" || echo "-"
}

iso_fast_path_from_volid() {
  local volid="$1"
  local storage rel file

  storage=$(iso_storage_from_volid "$volid")
  rel="${volid#*:}"
  file="$(basename "${rel#iso/}")"

  if [[ "$storage" == "local" ]]; then
    echo "/var/lib/vz/template/iso/$file"
  else
    echo "/mnt/pve/$storage/template/iso/$file"
  fi
}

iso_display_name() {
  local name="$1"
  local max_length="${2:-54}"

  if [ ${#name} -gt "$max_length" ]; then
    printf '%s...' "${name:0:$((max_length - 3))}"
  else
    printf '%-*s' "$max_length" "$name"
  fi
}

iso_dialog_description() {
  local volid="$1"
  local storage path size

  storage=$(iso_storage_from_volid "$volid")
  path=$(iso_fast_path_from_volid "$volid")
  size=$(iso_human_size "$path")
  printf '%-10s | %s' "$storage" "$size"
  return 0

  printf '%-42s │ %-14s │ %s' "$name" "$storage" "$size"
}
