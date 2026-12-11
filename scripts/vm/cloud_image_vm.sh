#!/usr/bin/env bash

# ==========================================================
# ProxMenux - Virtual machine from an official cloud image
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : GPL-3.0
#               https://github.com/MacRimi/ProxMenux/blob/main/LICENSE
# Version     : 1.0
# ==========================================================
# Description:
# The console of "Create VM from cloud image": it asks what to create and
# hands it to the engine ProxMenux Monitor uses as well (cloud_vm.py), which
# checks the plan, pins it to the checksum the distribution publishes and
# runs it as native Proxmox tasks: download, creation, and start or template.
# ==========================================================

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"

[[ -f "$UTILS_FILE" ]] && source "$UTILS_FILE"
load_language
initialize_cache

HELPER="$LOCAL_SCRIPTS/vm/cloud_images.py"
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

# One JSON request to the engine on stdin; its reply on stdout.
engine() {
  python3 -I "$ENGINE" "$@"
}

# A value of the engine's reply, read by a path such as data.plan.warnings.
reply_value() {
  python3 -c 'import json, sys
value = json.load(sys.stdin)
for key in sys.argv[1].split("."):
    value = value.get(key) if isinstance(value, dict) else None
print(json.dumps(value) if isinstance(value, (list, dict)) else ("" if value is None else value))' "$1"
}

# ==========================================================
# Choices
# ==========================================================
choose_image() {
  local id name user cpu items=()
  declare -gA IMAGE_NAMES=() IMAGE_USERS=() IMAGE_CPUS=()
  while IFS=$'\t' read -r id name user cpu; do
    [[ -n "$id" ]] || continue
    items+=("$id" "$name")
    IMAGE_NAMES[$id]="$name"
    IMAGE_USERS[$id]="$user"
    IMAGE_CPUS[$id]="$cpu"
  done < <(python3 "$HELPER" list --arch "$ARCH")
  if [[ ${#items[@]} -eq 0 ]]; then
    dialog --backtitle "ProxMenux" --title "$(translate "Cloud images")" \
      --msgbox "\n$(translate "There is no cloud image for the architecture of this host:") $ARCH" 9 70
    return 1
  fi
  IMAGE_ID=$(dialog --backtitle "ProxMenux" --title "$(translate "Cloud images")" \
    --menu "\n$(translate "Select the system of the virtual machine:")" 22 70 14 \
    "${items[@]}" 2>&1 >/dev/tty) || return 1
  IMAGE_NAME="${IMAGE_NAMES[$IMAGE_ID]}"
  CI_USER="${IMAGE_USERS[$IMAGE_ID]}"
  # Some systems need a newer CPU model: RHEL 10 and its rebuilds, x86-64-v3.
  IMAGE_CPU="${IMAGE_CPUS[$IMAGE_ID]}"
}

choose_mode() {
  MODE=$(dialog --backtitle "ProxMenux" --title "$IMAGE_NAME" --default-item "${CLOUD_IMAGE_MODE:-vm}" \
    --menu "\n$(translate "What do you want to create?")" 13 76 2 \
    "vm" "$(translate "A virtual machine")" \
    "template" "$(translate "A template to clone virtual machines from")" \
    2>&1 >/dev/tty) || return 1
}

defaults() {
  VMID=$(pvesh get /cluster/nextid 2>/dev/null || echo 100)
  HN="${IMAGE_ID//./-}"
  [[ "$MODE" == "template" ]] && HN="tpl-$HN"
  CORES=2
  RAM=2048
  DISK=16
  BRIDGE=vmbr0
  VLAN=""
  CPU_TYPE=""
  [[ "$ARCH" == "amd64" ]] && CPU_TYPE="${IMAGE_CPU:-x86-64-v2-AES}"
  START="yes"
  [[ "$MODE" == "template" ]] && START="no"
}

choose_settings() {
  local choice value
  choice=$(dialog --backtitle "ProxMenux" --title "$IMAGE_NAME" \
    --menu "\n$(translate "Select the configuration:")" 13 70 2 \
    "default" "$(translate "Default settings")" \
    "advanced" "$(translate "Advanced settings")" \
    2>&1 >/dev/tty) || return 1
  [[ "$choice" == "default" ]] && return 0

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
    valid_number "$value" 4 65536 && { DISK="$value"; break; }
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
  if [[ "$ARCH" == "amd64" ]]; then
    local cpus=()
    [[ "$IMAGE_CPU" != "x86-64-v3" ]] && cpus+=("x86-64-v2-AES" "$(translate "Compatible with every node of a cluster")")
    cpus+=("x86-64-v3" "Haswell-class (x86-64-v3)" "host" "$(translate "All the features of this host's CPU")")
    CPU_TYPE=$(dialog --backtitle "ProxMenux" --title "$(translate "CPU Model")" \
      --default-item "$CPU_TYPE" --menu "\n$(translate "Select CPU model")" 16 72 5 \
      "${cpus[@]}" 2>&1 >/dev/tty) || return 1
  fi
  if [[ "$MODE" == "vm" ]]; then
    if dialog --backtitle "ProxMenux" --title "$(translate "Start VM")" --yesno "\n$(translate "Start VM after creation?")" 8 50; then
      START="yes"
    else
      START="no"
    fi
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
  if [[ ${#items[@]} -eq 2 ]]; then
    STORAGE="${items[0]}"
    return 0
  fi
  STORAGE=$(dialog --backtitle "ProxMenux" --title "$(translate "Storage")" \
    --menu "\n$(translate "Select the storage for the disk of the virtual machine:")" 18 70 8 \
    "${items[@]}" 2>&1 >/dev/tty) || return 1
}

choose_access() {
  local value again choice items=()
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
  SSH_KEYS=""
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
  local choice value
  choice=$(dialog --backtitle "ProxMenux" --title "$(translate "Network")" \
    --menu "\n$(translate "How does the virtual machine get its address?")" 13 70 2 \
    "dhcp" "DHCP" \
    "static" "$(translate "Fixed address")" \
    2>&1 >/dev/tty) || return 1
  IPCONFIG="ip=dhcp"
  [[ "$choice" == "dhcp" ]] && return 0
  local address gateway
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


# Where the image is downloaded to and where the cloud-init file of the guest
# agent is kept: storages with "import" and "snippets" content, which the
# local storage takes when no storage has them.
choose_content() {
  local context import snippets can_add
  context=$(echo '{"schema_version":1,"action":"context"}' | engine)
  NODE=$(reply_value data.node <<<"$context")
  import=$(reply_value data.import_storage <<<"$context")
  snippets=$(reply_value data.snippet_storage <<<"$context")
  can_add=$(reply_value data.can_add_content <<<"$context")
  ADD_CONTENT=()
  AGENT="true"
  if [[ -z "$NODE" ]]; then
    dialog --backtitle "ProxMenux" --msgbox "\n$(translate "The operation is not available right now. Try again.")" 8 60
    return 1
  fi
  if [[ -z "$import" ]]; then
    if [[ "$can_add" != "True" ]] || ! dialog --backtitle "ProxMenux" --title "$(translate "Cloud images")" --yesno \
      "\n$(translate "Proxmox downloads the image to a storage with imported disks, and no storage of this host has them.")\n\n$(translate "Add imported disks to the local storage?")" 12 74; then
      return 1
    fi
    ADD_CONTENT+=("import")
  fi
  if [[ -z "$snippets" ]]; then
    if [[ "$can_add" == "True" ]] && dialog --backtitle "ProxMenux" --title "$(translate "QEMU guest agent")" --yesno \
      "\n$(translate "The cloud image does not include the QEMU guest agent. ProxMenux installs it at the first boot with a cloud-init file, which Proxmox keeps on a storage with snippets, and no storage of this host has them.")\n\n$(translate "Add snippets to the local storage?")" 14 74; then
      ADD_CONTENT+=("snippets")
    else
      AGENT="false"
    fi
  fi
}

build_spec() {
  NODE="$NODE" VMID="$VMID" IMAGE_ID="$IMAGE_ID" MODE="$MODE" HN="$HN" CORES="$CORES" RAM="$RAM" DISK="$DISK" \
  CPU_TYPE="$CPU_TYPE" STORAGE="$STORAGE" BRIDGE="$BRIDGE" VLAN="$VLAN" IPCONFIG="$IPCONFIG" CI_USER="$CI_USER" \
  SSH_KEYS="$SSH_KEYS" ACCESS="$1" AGENT="$AGENT" START="$START" ADD_CONTENT="${ADD_CONTENT[*]}" python3 -c '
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
print(json.dumps({"node": e["NODE"], "vmid": int(e["VMID"]), "image": e["IMAGE_ID"], "mode": e["MODE"], "name": e["HN"],
    "cores": int(e["CORES"]), "memory_mib": int(e["RAM"]), "disk_gib": int(e["DISK"]), "cpu": e["CPU_TYPE"],
    "storage": e["STORAGE"], "bridge": e["BRIDGE"], "vlan": int(e["VLAN"]) if e["VLAN"] else None, "network": network,
    "user": e["CI_USER"], "access": e["ACCESS"], "ssh_keys": keys if e["ACCESS"] != "password" else [],
    "agent": e["AGENT"] == "true", "start": e["START"] == "yes", "onboot": False,
    "add_content": sorted(set(e["ADD_CONTENT"].split()))}))'
}

# The engine checks the plan; its reply is kept for the confirmed request.
check_plan() {
  local access="ssh_key" reply error
  [[ -n "$CI_PASSWORD" && -n "$SSH_KEYS" ]] && access="both"
  [[ -n "$CI_PASSWORD" && -z "$SSH_KEYS" ]] && access="password"
  reply=$(python3 -c 'import json, sys; print(json.dumps({"schema_version": 1, "action": "plan", "spec": json.loads(sys.argv[1])}))' \
    "$(build_spec "$access")" | engine)
  error=$(reply_value error <<<"$reply")
  if [[ -n "$error" ]]; then
    dialog --backtitle "ProxMenux" --title "$(translate "Summary")" --msgbox \
      "\n$(translate "The plan was not accepted:") $error $(reply_value field <<<"$reply")" 9 74
    return 1
  fi
  printf '%s' "$reply" > "$WORK_DIR/plan.json"
}

confirm() {
  local auth="" warnings file
  [[ -n "$SSH_KEYS" ]] && auth="$(translate "SSH key")"
  [[ -n "$CI_PASSWORD" ]] && auth="${auth:+$auth + }$(translate "Password")"
  file=$(reply_value data.plan.image.file < "$WORK_DIR/plan.json")
  warnings=$(reply_value data.plan.warnings < "$WORK_DIR/plan.json")
  dialog --backtitle "ProxMenux" --title "$(translate "Summary")" --yesno "\n\
$(translate "System"): $IMAGE_NAME ($ARCH)\n\
$(translate "Image"): $file\n\
$(translate "Create"): $( [[ "$MODE" == "template" ]] && translate "Template" || translate "Virtual machine")\n\
VM ID: $VMID   $(translate "Hostname"): $HN\n\
$(translate "CPU Cores"): $CORES   RAM: $RAM MiB   $(translate "Disk"): $DISK GB\n\
$(translate "Storage"): $STORAGE   $(translate "Network Bridge"): $BRIDGE${VLAN:+ (VLAN $VLAN)}\n\
$(translate "Network"): ${IPCONFIG}\n\
$(translate "User"): $CI_USER ($auth)\n\
$(translate "QEMU guest agent"): $( [[ "$AGENT" == "true" && "$warnings" != *agent_not_installed* ]] && translate "installed at the first boot" || translate "not installed")\n\n\
$(translate "Create it?")" 19 78
}

# ==========================================================
# Creation
# ==========================================================
phase_text() {
  case "$1" in
    download) translate "Downloading the image and checking its checksum..." ;;
    create) translate "Creating the virtual machine..." ;;
    template) translate "Converting it into a template..." ;;
    start) translate "Starting the virtual machine..." ;;
  esac
}

create() {
  local request result line phase="" status reason
  show_proxmenux_logo
  msg_title "$(translate "Create VM from cloud image")"
  request=$(CI_PASSWORD="$CI_PASSWORD" python3 -c 'import json, os, secrets, sys
plan = json.load(open(sys.argv[1]))["data"]
request = {"schema_version": 1, "action": "create", "request_id": secrets.token_hex(16), "plan": plan["plan"],
           "plan_hash": plan["plan_hash"], "accepted_warnings": plan["plan"]["warnings"], "confirmed": True}
if os.environ["CI_PASSWORD"]:
    request["secret"] = {"password": os.environ["CI_PASSWORD"]}
print(json.dumps(request))' "$WORK_DIR/plan.json")
  while IFS= read -r line; do
    if [[ "$line" == '{"event": "phase"'* ]]; then
      [[ -n "$phase" ]] && msg_ok "$(phase_text "$phase" | sed 's/\.\.\.$//')"
      phase=$(reply_value phase <<<"$line")
      msg_info "$(phase_text "$phase")"
    else
      result="$line"
    fi
  done < <(printf '%s' "$request" | engine --progress)
  status=$(reply_value data.status <<<"$result")
  reason=$(reply_value data.reason <<<"$result")
  if [[ "$status" == "succeeded" ]]; then
    msg_ok "$(phase_text "$phase" | sed 's/\.\.\.$//')"
    if [[ "$MODE" == "template" ]]; then
      msg_ok "$(translate "Template created:") $VMID ($HN)"
      msg_info2 "$(translate "Create VMs from it, each with its own name, user and network: Create VM > Linux > Create VM from template.")"
    else
      msg_ok "$(translate "Virtual machine created:") $VMID ($HN)"
      msg_info2 "$(translate "Sign in:") ssh ${CI_USER}@<IP>  ·  $(translate "or the console of the virtual machine in Proxmox")"
      [[ "$IPCONFIG" == "ip=dhcp" ]] && msg_info2 "$(translate "Its DHCP address shows in the Summary of the virtual machine once the guest agent runs.")"
    fi
  elif [[ "$status" == "partial" ]]; then
    msg_warn "$(translate "The virtual machine was created but did not start") (${reason:-$phase})"
  else
    msg_error "$(translate "The virtual machine could not be created") (${reason:-$(reply_value error <<<"$result")})"
  fi
  [[ "$AGENT" != "true" ]] && msg_info2 "$(translate "The QEMU guest agent is not installed: install the qemu-guest-agent package inside the virtual machine.")"
  echo ""
  msg_success "$(translate "Press Enter to return to menu...")"
  read -r
}

# ==========================================================
# Main
# ==========================================================
ARCH=$(dpkg --print-architecture 2>/dev/null || echo amd64)
WORK_DIR=$(mktemp -d /var/tmp/proxmenux-cloud.XXXXXX) || exit 1
chmod 700 "$WORK_DIR"

choose_image || exit 0
choose_mode || exit 0
defaults
choose_settings || exit 0
choose_storage || exit 0
choose_access || exit 0
choose_network || exit 0
choose_content || exit 0
check_plan || exit 0
confirm || exit 0
create
