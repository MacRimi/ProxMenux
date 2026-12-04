#!/bin/bash

# ==========================================================
# ProxMenux - Proxmox boot disks (ZFS)
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# ==========================================================
# Description:
# The console of the boot disk tool: it shows the ZFS root pool, how the host
# boots and its disks, and hands the operation chosen to the engine
# ProxMenux Monitor uses as well (zfs_boot_disk.py): replace a disk, add a
# mirror to a single-disk pool, or grow the pool after larger disks.
# ==========================================================

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"

[[ -f "$UTILS_FILE" ]] && source "$UTILS_FILE"
load_language
initialize_cache

ENGINE="$LOCAL_SCRIPTS/storage/zfs_boot_disk.py"
TITLE="$(translate "Proxmox boot disks (ZFS)")"
WORK_DIR=$(mktemp -d /var/tmp/proxmenux-bootdisk.XXXXXX) || exit 1
chmod 700 "$WORK_DIR"
trap 'rm -rf -- "$WORK_DIR"' EXIT

engine() {
  python3 -I "$ENGINE" "$@"
}

# The texts the Python snippets below show, translated here and passed to them
# as data, so that no translation can break the code it is shown by.
load_texts() {
  local pairs=(
    "mirror" "$(translate "mirror")"
    "single disk" "$(translate "single disk")"
    "Pool" "$(translate "Pool")"
    "Boot" "$(translate "Boot")"
    "boot" "$(translate "boot")"
    "missing disk" "$(translate "missing disk")"
    "Resilver in progress" "$(translate "Resilver in progress")"
    "The pool can grow by" "$(translate "The pool can grow by")"
    "The pool grows by" "$(translate "The pool grows by")"
    "New disk" "$(translate "New disk")"
    "Replaces" "$(translate "Replaces")"
    "Partitions copied from" "$(translate "Partitions copied from")"
    "Steps" "$(translate "Steps")"
    "Copy the partition table" "$(translate "Copy the partition table")"
    "and stretch the ZFS partition to the end of the disk" "$(translate "and stretch the ZFS partition to the end of the disk")"
    "Replace the disk in the pool (zpool replace)" "$(translate "Replace the disk in the pool (zpool replace)")"
    "Add the disk to the pool as a mirror (zpool attach)" "$(translate "Add the disk to the pool as a mirror (zpool attach)")"
    "Prepare its boot partition (proxmox-boot-tool)" "$(translate "Prepare its boot partition (proxmox-boot-tool)")"
    "Copy the pool to the new disk (resilver)" "$(translate "Copy the pool to the new disk (resilver)")"
    "Remove the boot entries of disks no longer in the pool" "$(translate "Remove the boot entries of disks no longer in the pool")"
    "Grow the pool to the size of its disks" "$(translate "Grow the pool to the size of its disks")"
    "The replaced disk keeps its data until it is wiped." "$(translate "The replaced disk keeps its data until it is wiped.")"
    "The new disk has larger physical sectors than the pool uses: it works, with lower write performance." "$(translate "The new disk has larger physical sectors than the pool uses: it works, with lower write performance.")"
    "All the content of the new disk is replaced." "$(translate "All the content of the new disk is replaced.")"
  )
  PMX_TEXTS=$(python3 -c 'import json, sys; a = sys.argv[1:]; print(json.dumps(dict(zip(a[0::2], a[1::2]))))' "${pairs[@]}")
  export PMX_TEXTS
}

# Runs the Python snippet $2 with the engine reply of file $1 as `r`, the
# translated texts through t() and a size formatter gib().
read_reply() {
  python3 -c '
import json, os, sys
r = json.loads(open(sys.argv[1]).read())
texts = json.loads(os.environ.get("PMX_TEXTS") or "{}")
t = lambda key: texts.get(key, key)
gib = lambda n: f"{n / 1024 ** 3:.1f} GiB"
exec(sys.argv[2])' "$1" "$2"
}

error_text() {
  case "$1" in
    root_not_zfs) translate "The system of this host is not on ZFS: there is no boot pool to look after here." ;;
    boot_tool_not_used) translate "This host boots with GRUB reading ZFS directly, without proxmox-boot-tool. Its boot disks are not changed from here." ;;
    disk_too_small) translate "The new disk is smaller than the disk it copies its partitions from." ;;
    disk_unavailable) translate "That disk is no longer free." ;;
    sector_size_unsupported) translate "The sectors of the new disk are larger than the pool allows (ashift)." ;;
    operation_unavailable) translate "That operation is not available for this pool now." ;;
    pool_busy) translate "The pool is resilvering. Wait until it finishes." ;;
    no_healthy_disk) translate "No healthy disk of the pool can lend its partitions." ;;
    boot_mode_unknown) translate "The boot partitions of the pool are not all configured the same way." ;;
    plan_changed) translate "The pool changed since the review. Check it again." ;;
    confirmation_required) translate "The serial number typed does not match the new disk." ;;
    operation_running) translate "Another boot disk operation is running." ;;
    *) printf '%s (%s)' "$(translate "The operation could not be completed")" "$1" ;;
  esac
}

show_error() {
  dialog --backtitle "ProxMenux" --title "$TITLE" --msgbox "\n$(error_text "$1")" 10 74
}

load_context() {
  echo '{"schema_version":1,"action":"context"}' | engine > "$WORK_DIR/context.json"
  CTX_ERROR=$(read_reply "$WORK_DIR/context.json" 'print("" if r.get("ok") else r.get("error"))')
}

# ==========================================================
# Choices
# ==========================================================
summary_text() {
  read_reply "$WORK_DIR/context.json" '
c = r["data"]
mode = {"uefi": "UEFI", "grub": "GRUB (BIOS)"}.get(c["boot_mode"], "-")
layout = {"mirror": t("mirror"), "single": t("single disk")}.get(c["layout"], c["layout"])
print()
print(t("Pool") + ": " + c["pool"] + " · " + layout + " · " + c["state"])
print(t("Boot") + ": " + mode)
print()
for m in c["members"]:
    if m["present"]:
        print("  " + m["state"].ljust(9) + " " + m["name"] + " · " + (m["serial"] or "-") + " · " + gib(m["size"])
              + " · " + t("boot") + ": " + (m["boot"] or "-"))
    else:
        print("  " + m["state"].ljust(9) + " " + t("missing disk") + " (" + (m["was"] or m["id"]) + ")")
if c["resilvering"]:
    print()
    print(t("Resilver in progress") + ": " + str(c["progress"] or 0) + "%")
if c["grow_size"]:
    print()
    print(t("The pool can grow by") + " " + gib(c["grow_size"]))
'
}

choose_operation() {
  local items=() ops
  ops=$(read_reply "$WORK_DIR/context.json" 'print(" ".join(r["data"]["operations"]))')
  [[ " $ops " == *" replace "* ]] && items+=("replace" "$(translate "Replace a disk of the pool")")
  [[ " $ops " == *" attach "* ]] && items+=("attach" "$(translate "Add a mirror disk")")
  [[ " $ops " == *" grow "* ]] && items+=("grow" "$(translate "Grow the pool to its disks")")
  items+=("0" "$(translate "Return")")
  OPERATION=$(dialog --backtitle "ProxMenux" --title "$TITLE" --no-tags --cr-wrap --no-collapse \
    --menu "$(summary_text)\n\n$(translate "Select an option:")" 24 96 4 "${items[@]}" 2>&1 >/dev/tty) || return 1
  [[ "$OPERATION" != "0" ]]
}

choose_old() {
  local items=() id label
  while IFS=$'\t' read -r id label; do
    items+=("$id" "$label")
  done < <(read_reply "$WORK_DIR/context.json" '
for m in r["data"]["members"]:
    label = m["state"] + " · " + (m["name"] + " · " + (m["serial"] or "-") if m["present"] else t("missing disk"))
    print(m["id"] + "\t" + label)
')
  OLD=$(dialog --backtitle "ProxMenux" --title "$TITLE" --no-tags \
    --menu "\n$(translate "Which disk of the pool is replaced?")" 16 96 6 "${items[@]}" 2>&1 >/dev/tty)
}

choose_new() {
  local items=() name label
  while IFS=$'\t' read -r name label; do
    items+=("$name" "$label")
  done < <(read_reply "$WORK_DIR/context.json" '
for d in r["data"]["candidates"]:
    print(d["name"] + "\t" + (d["serial"] or "-") + " · " + (d["model"] or "-") + " · " + gib(d["size"]))
')
  if [[ ${#items[@]} -eq 0 ]]; then
    dialog --backtitle "ProxMenux" --title "$TITLE" --msgbox "\n$(translate "There is no empty disk to use. A disk is offered when it has no partitions, no file system and no use in Proxmox; Format / Wipe Physical Disk (Safe) can empty one.")" 11 74
    return 1
  fi
  NEW=$(dialog --backtitle "ProxMenux" --title "$TITLE" \
    --menu "\n$(translate "Select the new disk. All its content is replaced:")" 18 110 8 "${items[@]}" 2>&1 >/dev/tty)
}

# ==========================================================
# Plan and run
# ==========================================================
check_plan() {
  local error
  python3 -c 'import json, sys
print(json.dumps({"schema_version": 1, "action": "plan",
                  "spec": {"operation": sys.argv[1], "old": sys.argv[2], "new": sys.argv[3]}}))' \
    "$OPERATION" "${OLD:-}" "${NEW:-}" | engine > "$WORK_DIR/plan.json"
  error=$(read_reply "$WORK_DIR/plan.json" 'print("" if r.get("ok") else r.get("error"))')
  if [[ -n "$error" ]]; then
    show_error "$error"
    return 1
  fi
}

review_text() {
  read_reply "$WORK_DIR/plan.json" '
p = r["data"]["plan"]
print()
if p["operation"] == "grow":
    print(t("The pool grows by") + " " + gib(p["grow_size"]) + ".")
    raise SystemExit
new = p["new"]
print(t("New disk") + ": " + new["name"])
print("  " + (new["serial"] or "-") + " · " + (new["model"] or "-") + " · " + gib(new["size"]))
if p["old"]:
    print(t("Replaces") + ": " + (p["old"]["name"] or p["old"]["id"]) + " (" + p["old"]["state"] + ")")
print(t("Partitions copied from") + ": " + p["source"]["name"])
print()
print(t("Steps") + ":")
copy = t("Copy the partition table")
if p["grow_partition"]:
    copy += " " + t("and stretch the ZFS partition to the end of the disk")
steps = {"partition": copy,
         "replace": t("Replace the disk in the pool (zpool replace)"),
         "attach": t("Add the disk to the pool as a mirror (zpool attach)"),
         "boot": t("Prepare its boot partition (proxmox-boot-tool)") + (" · UEFI" if p["boot_mode"] == "uefi" else " · GRUB"),
         "resilver": t("Copy the pool to the new disk (resilver)"),
         "clean": t("Remove the boot entries of disks no longer in the pool"),
         "grow": t("Grow the pool to the size of its disks")}
for step in p["steps"]:
    print("  - " + steps[step])
notes = {"old_disk_stays_readable": t("The replaced disk keeps its data until it is wiped."),
         "sector_size_slow": t("The new disk has larger physical sectors than the pool uses: it works, with lower write performance.")}
for warning in p["warnings"]:
    print()
    print(notes.get(warning, warning))
print()
print(t("All the content of the new disk is replaced."))
'
}

confirm_plan() {
  local serial typed
  dialog --backtitle "ProxMenux" --title "$TITLE" --cr-wrap --no-collapse --yesno "$(review_text)" 26 100 || return 1
  CONFIRM=""
  [[ "$OPERATION" == "grow" ]] && return 0
  serial=$(read_reply "$WORK_DIR/plan.json" 'n = r["data"]["plan"]["new"]; print(n["serial"] or n["name"])')
  typed=$(dialog --backtitle "ProxMenux" --title "$TITLE" \
    --inputbox "\n$(translate "Type the serial number of the new disk to confirm:")\n\n  $serial" 12 74 2>&1 >/dev/tty) || return 1
  if [[ "$typed" != "$serial" ]]; then
    show_error confirmation_required
    return 1
  fi
  CONFIRM="$typed"
}

phase_text() {
  case "$1" in
    partition) translate "Copying the partition table..." ;;
    replace) translate "Replacing the disk in the pool..." ;;
    attach) translate "Adding the disk as a mirror..." ;;
    boot) translate "Preparing the boot partition..." ;;
    resilver) translate "Copying the pool to the new disk (resilver)..." ;;
    clean) translate "Cleaning the boot entries..." ;;
    grow) translate "Growing the pool..." ;;
  esac
}

run_plan() {
  local request line phase="" shown="" value status reason detail pool
  show_proxmenux_logo
  msg_title "$TITLE"
  request=$(CONFIRM="$CONFIRM" python3 -c 'import json, os, sys
d = json.load(open(sys.argv[1]))["data"]
print(json.dumps({"schema_version": 1, "action": "run", "plan": d["plan"], "plan_hash": d["plan_hash"],
                  "confirm": os.environ["CONFIRM"]}))' "$WORK_DIR/plan.json")
  while IFS= read -r line; do
    case "$line" in
      '{"event": "phase"'*)
        [[ -n "$phase" ]] && msg_ok "$(phase_text "$phase" | sed 's/\.\.\.$//')"
        phase=$(python3 -c 'import json, sys; print(json.loads(sys.argv[1])["phase"])' "$line")
        shown=""
        msg_info "$(phase_text "$phase")"
        ;;
      '{"event": "progress"'*)
        value=$(python3 -c 'import json, sys; v = json.loads(sys.argv[1])["value"]; print("" if v is None else int(v) // 10 * 10)' "$line")
        if [[ -n "$value" && "$value" != "$shown" ]]; then
          shown="$value"
          stop_spinner
          msg_info "$(phase_text "$phase" | sed 's/\.\.\.$//') ${value}%..."
        fi
        ;;
      *) printf '%s' "$line" > "$WORK_DIR/result.json" ;;
    esac
  done < <(printf '%s' "$request" | engine --progress)
  status=$(read_reply "$WORK_DIR/result.json" 'print((r.get("data") or {}).get("status") or "")')
  reason=$(read_reply "$WORK_DIR/result.json" 'print((r.get("data") or {}).get("reason") or r.get("error") or "")')
  detail=$(read_reply "$WORK_DIR/result.json" 'print((r.get("data") or {}).get("detail") or "")')
  pool=$(read_reply "$WORK_DIR/plan.json" 'print(r["data"]["plan"]["pool"])')
  if [[ "$status" == "succeeded" ]]; then
    msg_ok "$(phase_text "$phase" | sed 's/\.\.\.$//')"
    msg_ok "$(translate "Done: every disk of the pool can boot the host.")"
  else
    msg_error "$(error_text "$reason")${detail:+ · $detail}"
    msg_info2 "$(translate "The pool and its disks are left as they are now; review them before trying again.")"
  fi
  echo ""
  zpool status "$pool" 2>/dev/null | sed -n '/config:/,/errors:/p'
  proxmox-boot-tool status 2>/dev/null | grep -v 'Re-executing'
  echo ""
  msg_success "$(translate "Press Enter to return to menu...")"
  read -r
}

# ==========================================================
# Main
# ==========================================================
load_texts
while true; do
  load_context
  if [[ -n "$CTX_ERROR" ]]; then
    show_error "$CTX_ERROR"
    exit 0
  fi
  OLD="" NEW="" CONFIRM=""
  choose_operation || exit 0
  case "$OPERATION" in
    replace) choose_old || continue; choose_new || continue ;;
    attach) choose_new || continue ;;
  esac
  check_plan || continue
  confirm_plan || continue
  run_plan
done
