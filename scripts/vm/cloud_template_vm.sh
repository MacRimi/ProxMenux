#!/usr/bin/env bash

# ==========================================================
# ProxMenux - Virtual machines from cloud-init templates
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# ==========================================================
# Description:
# The console of "Create VM from template": a full clone of a template with a
# cloud-init drive, given its name, resources, user, password or SSH keys and
# network, and of "Convert prepared VM into template", which turns a Windows
# VM prepared with Cloudbase-Init into a template once Sysprep has shut it
# down. Both are run by the engine ProxMenux Monitor uses (cloud_vm.py).
#
# Usage: cloud_template_vm.sh [--os linux|windows] | --convert
# ==========================================================

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"

[[ -f "$UTILS_FILE" ]] && source "$UTILS_FILE"
load_language
initialize_cache

ENGINE="$LOCAL_SCRIPTS/vm/cloud_vm.py"
WORK_DIR=""

cleanup_work() {
  [[ -n "$WORK_DIR" && -d "$WORK_DIR" ]] && rm -rf -- "$WORK_DIR"
}
trap cleanup_work EXIT

valid_hostname() { [[ "$1" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]]; }
valid_number() { [[ "$1" =~ ^[0-9]+$ ]] && (( $1 >= $2 && $1 <= $3 )); }
valid_cidr() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/([0-9]|[12][0-9]|3[0-2])$ ]]; }
valid_ipv4() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

ask() {
  # ask TITLE TEXT DEFAULT -> the answer, or failure when cancelled
  dialog --backtitle "ProxMenux" --title "$1" --inputbox "\n$2" 10 70 "$3" 2>&1 >/dev/tty
}

notice() {
  dialog --backtitle "ProxMenux" --title "$1" --msgbox "\n$2" 12 78
}

# offer TITLE TEXT -> success when the user wants to start what TEXT explains
offer() {
  dialog --backtitle "ProxMenux" --title "$1" --yes-label "$(translate "Yes")" --no-label "$(translate "No")" \
    --yesno "\n$2" 17 78
}

windows_template_steps() {
  # dialog reads "\n" as a line break; a real newline would become a space.
  printf '%s\\n%s' "1. $(translate "Prepare VM as template: Windows is installed from an ISO with the ProxMenux disc attached.")" \
    "2. $(translate "Inside Windows, run ProxMenux-Template.cmd from that disc. Windows shuts down when it ends.")"
}

engine() {
  python3 -I "$ENGINE" "$@"
}

reply_value() {
  python3 -c 'import json, sys
value = json.load(sys.stdin)
for key in sys.argv[1].split("."):
    value = value.get(key) if isinstance(value, dict) else None
print(json.dumps(value) if isinstance(value, (list, dict)) else ("" if value is None else value))' "$1"
}

load_context() {
  CONTEXT=$(echo '{"schema_version":1,"action":"context"}' | engine)
  NODE=$(reply_value data.node <<<"$CONTEXT")
  if [[ -z "$NODE" ]]; then
    notice "$(translate "Templates")" "$(translate "The operation is not available right now. Try again.")"
    return 1
  fi
}

# ==========================================================
# Clone
# ==========================================================
choose_template() {
  local vmid name os user disk items=()
  declare -gA T_NAME=() T_OS=() T_USER=() T_DISK=() T_CORES=() T_RAM=() T_BRIDGE=() T_VLAN=() T_STORAGE=()
  # Empty values travel as "-": read joins consecutive tabs.
  while IFS=$'\t' read -r vmid name os user disk cores ram bridge vlan storage; do
    [[ -n "$vmid" ]] || continue
    [[ "$user" == "-" ]] && user=""
    [[ "$bridge" == "-" ]] && bridge=""
    [[ "$vlan" == "-" ]] && vlan=""
    [[ -z "$OS_FILTER" || "$os" == "$OS_FILTER" ]] || continue
    T_NAME[$vmid]="$name"; T_OS[$vmid]="$os"; T_USER[$vmid]="$user"; T_DISK[$vmid]="$disk"
    T_CORES[$vmid]="$cores"; T_RAM[$vmid]="$ram"; T_BRIDGE[$vmid]="$bridge"; T_VLAN[$vmid]="$vlan"
    T_STORAGE[$vmid]="$storage"
    items+=("$vmid" "$name · $([[ "$os" == windows ]] && echo Windows || echo Linux) · ${user:-—} · ${disk} GB")
  done < <(python3 -c 'import json, sys
for t in json.load(sys.stdin)["data"]["templates"]:
    print("\t".join(str(t[k]) if t[k] not in (None, "") else "-" for k in
          ("vmid", "name", "os", "user", "disk_gib", "cores", "memory_mib", "bridge", "vlan", "storage")))' <<<"$CONTEXT")
  if [[ ${#items[@]} -eq 0 ]]; then
    if [[ "$OS_FILTER" == "windows" ]]; then
      offer "$(translate "Windows template")" \
        "$(translate "This host has no Windows template yet. Making one takes three steps:")\n\n$(windows_template_steps)\n3. $(translate "Convert prepared VM into template").\n\n$(translate "Prepare a Windows VM now?")" \
        && return 10
    elif [[ -z "$OS_FILTER" ]]; then
      notice "$(translate "Templates")" \
        "$(translate "This host has no template with a Cloud-Init drive yet.")\n\nLinux: $(translate "Create VM > Linux > Create from cloud image, choosing a template.")\nWindows: $(translate "Create VM > Windows > Prepare VM as template.")"
    else
      offer "$(translate "Templates")" \
        "$(translate "This host has no Linux template with a Cloud-Init drive. Create from cloud image makes one: choose a template instead of a virtual machine.")\n\n$(translate "Create a template from a cloud image now?")" \
        && return 10
    fi
    return 1
  fi
  TEMPLATE=$(dialog --backtitle "ProxMenux" --title "$(translate "Templates")" \
    --menu "\n$(translate "Select the template to clone:")" 20 84 10 "${items[@]}" 2>&1 >/dev/tty) || return 1
  WINDOWS="no"
  [[ "${T_OS[$TEMPLATE]}" == "windows" ]] && WINDOWS="yes"
  return 0
}

choose_settings() {
  local value
  VMID=$(reply_value data.next_vmid <<<"$CONTEXT")
  HN="${T_NAME[$TEMPLATE]#tpl-}-1"
  valid_hostname "$HN" || HN="vm-$VMID"
  CORES="${T_CORES[$TEMPLATE]}"; RAM="${T_RAM[$TEMPLATE]}"; DISK="${T_DISK[$TEMPLATE]}"
  BRIDGE="${T_BRIDGE[$TEMPLATE]:-vmbr0}"; VLAN="${T_VLAN[$TEMPLATE]}"
  while true; do
    value=$(ask "VM ID" "$(translate "Set Virtual Machine ID")" "$VMID") || return 1
    if ! valid_number "$value" 100 999999999; then
      dialog --backtitle "ProxMenux" --msgbox "\n$(translate "Invalid value")" 8 50; continue
    fi
    if qm status "$value" &>/dev/null || pct status "$value" &>/dev/null; then
      dialog --backtitle "ProxMenux" --msgbox "\n$(translate "ID already in use. Please choose another.")" 8 60; continue
    fi
    VMID="$value"; break
  done
  while true; do
    value=$(ask "$(translate "Hostname")" "$(translate "Set Hostname")" "$HN") || return 1
    valid_hostname "$value" && { HN="$value"; break; }
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "Invalid value")" 8 50
  done
  while true; do
    value=$(ask "$(translate "CPU Cores")" "$(translate "Number of CPU cores")" "$CORES") || return 1
    valid_number "$value" 1 512 && { CORES="$value"; break; }
  done
  while true; do
    value=$(ask "RAM" "$(translate "Amount of RAM in MiB")" "$RAM") || return 1
    valid_number "$value" 256 4194304 && { RAM="$value"; break; }
  done
  while true; do
    value=$(ask "$(translate "Disk")" "$(translate "Disk size in GB")" "$DISK") || return 1
    valid_number "$value" "${T_DISK[$TEMPLATE]}" 65536 && { DISK="$value"; break; }
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "The disk cannot be smaller than the disk of the template:") ${T_DISK[$TEMPLATE]} GB" 8 70
  done
  while true; do
    value=$(ask "$(translate "Network Bridge")" "$(translate "Set network bridge (default: vmbr0)")" "$BRIDGE") || return 1
    [[ "$value" =~ ^[A-Za-z0-9_.-]{1,15}$ ]] && ip link show "$value" &>/dev/null && { BRIDGE="$value"; break; }
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "Invalid value")" 8 50
  done
  while true; do
    value=$(ask "VLAN" "$(translate "Set VLAN (leave empty for none)")" "$VLAN") || return 1
    { [[ -z "$value" ]] || valid_number "$value" 1 4094; } && { VLAN="$value"; break; }
  done
  if dialog --backtitle "ProxMenux" --title "$(translate "Start VM")" --yesno "\n$(translate "Start VM after creation?")" 8 50; then
    START="yes"
  else
    START="no"
  fi
}

choose_storage() {
  local items=() name type avail
  while read -r name type _ _ _ avail _; do
    items+=("$name" "$type · $(numfmt --from-unit=K --to=iec "$avail" 2>/dev/null || echo "$avail")")
  done < <(pvesm status -content images 2>/dev/null | awk 'NR>1 && $3=="active"')
  if [[ ${#items[@]} -eq 0 ]]; then
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "No storage of this host holds virtual machine disks.")" 8 70
    return 1
  fi
  STORAGE=$(dialog --backtitle "ProxMenux" --title "$(translate "Storage")" --default-item "${T_STORAGE[$TEMPLATE]}" \
    --menu "\n$(translate "Select the storage for the disk of the virtual machine:")" 18 70 8 \
    "${items[@]}" 2>&1 >/dev/tty) || return 1
}

choose_access() {
  local value again choice items=()
  CI_USER="${T_USER[$TEMPLATE]}"
  SSH_KEYS=""
  if [[ "$WINDOWS" == "yes" ]]; then
    # Cloudbase-Init creates the user the template was prepared with.
    dialog --backtitle "ProxMenux" --title "$(translate "User")" --msgbox \
      "\n$(translate "Administrator user of the clones:") $CI_USER\n\n$(translate "Windows asks for a password of at least 8 characters with three of: lowercase, uppercase, digits and symbols.")" 11 74
  else
    while true; do
      value=$(ask "$(translate "User")" "$(translate "User of the virtual machine, created by cloud-init:")" "$CI_USER") || return 1
      [[ "$value" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$value" != "root" ]] && { CI_USER="$value"; break; }
      dialog --backtitle "ProxMenux" --msgbox "\n$(translate "Invalid value")" 8 50
    done
    if [[ -s /root/.ssh/authorized_keys ]]; then
      items+=("host" "$(translate "The keys of this host") (/root/.ssh/authorized_keys)")
    fi
    items+=("paste" "$(translate "Paste a public key")" "none" "$(translate "No SSH key, password only")")
    choice=$(dialog --backtitle "ProxMenux" --title "$(translate "SSH key")" \
      --menu "\n$(translate "Which SSH key can sign in to the virtual machine?")" 14 76 3 \
      "${items[@]}" 2>&1 >/dev/tty) || return 1
    case "$choice" in
      host) SSH_KEYS="/root/.ssh/authorized_keys" ;;
      paste)
        while true; do
          value=$(ask "$(translate "SSH key")" "$(translate "Public key (one line):")" "") || return 1
          if [[ "$value" =~ ^(ssh-(rsa|ed25519|dss)|ecdsa-sha2-[a-z0-9-]+|sk-[A-Za-z0-9@.-]+)\ [A-Za-z0-9+/=]+(\ .*)?$ ]]; then
            SSH_KEYS="$WORK_DIR/authorized_keys"
            printf '%s\n' "$value" > "$SSH_KEYS"
            break
          fi
          dialog --backtitle "ProxMenux" --msgbox "\n$(translate "This is not a public SSH key.")" 8 50
        done
        ;;
    esac
  fi

  CI_PASSWORD=""
  while true; do
    value=$(dialog --backtitle "ProxMenux" --title "$(translate "Password")" --insecure \
      --passwordbox "\n$(translate "Password of the user") ${CI_USER}$( [[ -n "$SSH_KEYS" ]] && printf ' %s' "$(translate "(leave empty for none)")"):" \
      11 70 2>&1 >/dev/tty) || return 1
    if [[ -z "$value" ]]; then
      [[ -n "$SSH_KEYS" ]] && break
      dialog --backtitle "ProxMenux" --msgbox "\n$(translate "Without an SSH key the user needs a password.")" 8 60; continue
    fi
    again=$(dialog --backtitle "ProxMenux" --title "$(translate "Password")" --insecure \
      --passwordbox "\n$(translate "Repeat the password:")" 10 70 2>&1 >/dev/tty) || return 1
    [[ "$value" == "$again" ]] && { CI_PASSWORD="$value"; break; }
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "The passwords do not match.")" 8 50
  done
}

choose_network() {
  local choice address gateway
  choice=$(dialog --backtitle "ProxMenux" --title "$(translate "Network")" \
    --menu "\n$(translate "How does the virtual machine get its address?")" 13 70 2 \
    "dhcp" "DHCP" \
    "static" "$(translate "Fixed address")" \
    2>&1 >/dev/tty) || return 1
  IPCONFIG="ip=dhcp"
  [[ "$choice" == "dhcp" ]] && return 0
  while true; do
    address=$(ask "$(translate "Fixed address")" "$(translate "Address with its prefix, such as 192.168.1.50/24:")" "") || return 1
    valid_cidr "$address" && break
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "Invalid value")" 8 50
  done
  while true; do
    gateway=$(ask "$(translate "Gateway")" "$(translate "Gateway, such as 192.168.1.1:")" "") || return 1
    valid_ipv4 "$gateway" && break
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "Invalid value")" 8 50
  done
  IPCONFIG="ip=$address,gw=$gateway"
}

clone_spec() {
  NODE="$NODE" VMID="$VMID" TEMPLATE="$TEMPLATE" HN="$HN" CORES="$CORES" RAM="$RAM" DISK="$DISK" \
  STORAGE="$STORAGE" BRIDGE="$BRIDGE" VLAN="$VLAN" IPCONFIG="$IPCONFIG" CI_USER="$CI_USER" SSH_KEYS="$SSH_KEYS" \
  ACCESS="$1" START="$START" python3 -c '
import json, os, re
e = os.environ
keys = []
if e["SSH_KEYS"]:
    pattern = r"(?:ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-[a-z0-9-]+|sk-[A-Za-z0-9@.-]+) [A-Za-z0-9+/=]+(?: .*)?"
    keys = [line.strip() for line in open(e["SSH_KEYS"]) if re.fullmatch(pattern, line.strip())][:10]
network = {"mode": "dhcp"}
if e["IPCONFIG"] != "ip=dhcp":
    address, gateway = e["IPCONFIG"][3:].split(",gw=")
    network = {"mode": "static", "cidr": address, "gateway": gateway}
print(json.dumps({"node": e["NODE"], "vmid": int(e["VMID"]), "template": int(e["TEMPLATE"]), "name": e["HN"],
    "cores": int(e["CORES"]), "memory_mib": int(e["RAM"]), "disk_gib": int(e["DISK"]), "storage": e["STORAGE"],
    "bridge": e["BRIDGE"], "vlan": int(e["VLAN"]) if e["VLAN"] else None, "network": network, "user": e["CI_USER"],
    "access": e["ACCESS"], "ssh_keys": keys if e["ACCESS"] != "password" else [], "start": e["START"] == "yes",
    "onboot": False}))'
}

# One plan request; the reply is kept for the confirmed request.
check_plan() {
  local action="$1" spec="$2" reply error
  reply=$(python3 -c 'import json, sys; print(json.dumps({"schema_version": 1, "action": sys.argv[1], "spec": json.loads(sys.argv[2])}))' \
    "$action" "$spec" | engine)
  error=$(reply_value error <<<"$reply")
  if [[ -n "$error" ]]; then
    notice "$(translate "Summary")" "$(translate "The plan was not accepted:") $(error_text "$error") $(reply_value field <<<"$reply")"
    return 1
  fi
  printf '%s' "$reply" > "$WORK_DIR/plan.json"
}

error_text() {
  case "$1" in
    password_too_weak) translate "Windows asks for a password of at least 8 characters with three of: lowercase, uppercase, digits and symbols." ;;
    disk_too_small) translate "The disk cannot be smaller than the disk of the template:" ;;
    vm_running) translate "The VM is still running: let Sysprep shut it down first." ;;
    vm_not_prepared) translate "The VM is not a Windows VM prepared as a template." ;;
    *) printf '%s' "$1" ;;
  esac
}

confirm_clone() {
  local auth="" warning=""
  [[ -n "$SSH_KEYS" ]] && auth="$(translate "SSH key")"
  [[ -n "$CI_PASSWORD" ]] && auth="${auth:+$auth + }$(translate "Password")"
  [[ "$(reply_value data.plan.warnings < "$WORK_DIR/plan.json")" == *password_kept_in_config* ]] && \
    warning="\n\n$(translate "Proxmox keeps the password of a Windows clone as it is in the configuration of the VM: Cloudbase-Init needs it that way.")"
  dialog --backtitle "ProxMenux" --title "$(translate "Summary")" --yesno "\n\
$(translate "Template"): ${T_NAME[$TEMPLATE]} ($TEMPLATE)\n\
VM ID: $VMID   $(translate "Hostname"): $HN\n\
$(translate "CPU Cores"): $CORES   RAM: $RAM MiB   $(translate "Disk"): $DISK GB\n\
$(translate "Storage"): $STORAGE   $(translate "Network Bridge"): $BRIDGE${VLAN:+ (VLAN $VLAN)}\n\
$(translate "Network"): ${IPCONFIG}\n\
$(translate "User"): $CI_USER ($auth)${warning}\n\n\
$(translate "Create it?")" 20 80
}

phase_text() {
  case "$1" in
    clone) translate "Cloning the template..." ;;
    configure) translate "Applying the settings..." ;;
    resize) translate "Growing the disk..." ;;
    start) translate "Starting the virtual machine..." ;;
    template) translate "Converting it into a template..." ;;
  esac
}

# run_plan ACTION [PASSWORD] -> runs the confirmed plan, showing its phases
run_plan() {
  local action="$1" request line phase="" result
  request=$(CI_PASSWORD="${2:-}" python3 -c 'import json, os, secrets, sys
plan = json.load(open(sys.argv[2]))["data"]
request = {"schema_version": 1, "action": sys.argv[1], "request_id": secrets.token_hex(16), "plan": plan["plan"],
           "plan_hash": plan["plan_hash"], "accepted_warnings": plan["plan"]["warnings"], "confirmed": True}
if os.environ["CI_PASSWORD"]:
    request["secret"] = {"password": os.environ["CI_PASSWORD"]}
print(json.dumps(request))' "$action" "$WORK_DIR/plan.json")
  while IFS= read -r line; do
    if [[ "$line" == '{"event": "phase"'* ]]; then
      [[ -n "$phase" ]] && msg_ok "$(phase_text "$phase" | sed 's/\.\.\.$//')"
      phase=$(reply_value phase <<<"$line")
      msg_info "$(phase_text "$phase")"
    else
      result="$line"
    fi
  done < <(printf '%s' "$request" | engine --progress)
  RUN_STATUS=$(reply_value data.status <<<"$result")
  RUN_REASON=$(reply_value data.reason <<<"$result")
  [[ -z "$RUN_STATUS" ]] && RUN_REASON=$(reply_value error <<<"$result")
  [[ "$RUN_STATUS" == "succeeded" && -n "$phase" ]] && msg_ok "$(phase_text "$phase" | sed 's/\.\.\.$//')"
}

clone() {
  local access="ssh_key"
  [[ -n "$CI_PASSWORD" && -n "$SSH_KEYS" ]] && access="both"
  [[ -n "$CI_PASSWORD" && -z "$SSH_KEYS" ]] && access="password"
  check_plan clone_plan "$(clone_spec "$access")" || return 1
  confirm_clone || return 1
  show_proxmenux_logo
  msg_title "$(translate "Create VM from template")"
  run_plan clone "$CI_PASSWORD"
  CI_PASSWORD=""
  if [[ "$RUN_STATUS" == "succeeded" ]]; then
    msg_ok "$(translate "Virtual machine created:") $VMID ($HN)"
    if [[ "$WINDOWS" == "yes" ]]; then
      msg_info2 "$(translate "Its first boot restarts once to apply its name. Sign in as") $CI_USER $(translate "with the password you set.")"
    else
      msg_info2 "$(translate "Sign in:") ssh ${CI_USER}@<IP>  ·  $(translate "or the console of the virtual machine in Proxmox")"
    fi
  elif [[ "$RUN_STATUS" == "partial" ]]; then
    msg_warn "$(translate "The virtual machine was created but not all its settings were applied") (${RUN_REASON})"
  else
    msg_error "$(translate "The virtual machine could not be created") (${RUN_REASON})"
  fi
}

# ==========================================================
# Convert a prepared Windows VM
# ==========================================================
convert() {
  local vmid name status items=() ready=0
  while IFS=$'\t' read -r vmid name status; do
    [[ -n "$vmid" ]] || continue
    if [[ "$status" == "stopped" ]]; then
      items+=("$vmid" "$name")
      ready=1
    else
      items+=("$vmid" "$name · $(translate "running: run the script inside Windows first")")
    fi
  done < <(python3 -c 'import json, sys
for v in json.load(sys.stdin)["data"]["prepared"]:
    print("\t".join(str(v[k]) or "-" for k in ("vmid", "name", "status")))' <<<"$CONTEXT")
  if [[ ${#items[@]} -eq 0 ]]; then
    offer "$(translate "Windows template")" \
      "$(translate "No Windows VM is prepared as a template yet. Preparing one takes two steps:")\n\n$(windows_template_steps)\n\n$(translate "Prepare a Windows VM now?")" \
      && return 10
    return 1
  fi
  vmid=$(dialog --backtitle "ProxMenux" --title "$(translate "Windows template")" \
    --menu "\n$(translate "Select the prepared VM to turn into a template:")" 18 84 8 "${items[@]}" 2>&1 >/dev/tty) || return 1
  check_plan convert_plan "{\"node\": \"$NODE\", \"vmid\": $vmid}" || return 1
  dialog --backtitle "ProxMenux" --title "$(translate "Windows template")" --yesno \
    "\n$(translate "VM") $vmid $(translate "becomes a template: its installation, VirtIO and ProxMenux discs are removed and a Cloud-Init drive is added.")\n\n$(translate "Continue?")" 12 76 || return 1
  show_proxmenux_logo
  msg_title "$(translate "Convert prepared VM into template")"
  run_plan convert
  if [[ "$RUN_STATUS" == "succeeded" ]]; then
    msg_ok "$(translate "Template created:") $vmid"
    msg_info2 "$(translate "Create VMs from it: Create VM > Windows > Create VM from template.")"
  else
    msg_error "$(translate "The VM could not be turned into a template") (${RUN_REASON})"
  fi
}

# ==========================================================
# Main
# ==========================================================
WORK_DIR=$(mktemp -d /var/tmp/proxmenux-template.XXXXXX) || exit 1
chmod 700 "$WORK_DIR"
OS_FILTER=""
MODE="clone"
case "${1:-}" in
  --convert) MODE="convert" ;;
  --os) OS_FILTER="${2:-}" ;;
esac

load_context || exit 0
# 10: nothing to convert or clone yet, and the user wants to make it now.
if [[ "$MODE" == "convert" ]]; then
  convert || exit $(( $? == 10 ? 10 : 0 ))
else
  choose_template || exit $(( $? == 10 ? 10 : 0 ))
  choose_settings || exit 0
  choose_storage || exit 0
  choose_access || exit 0
  choose_network || exit 0
  clone || exit 0
fi
echo ""
msg_success "$(translate "Press Enter to return to menu...")"
read -r
