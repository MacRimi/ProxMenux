#!/usr/bin/env bash
# Helpers shared by the OCI installers: the look of the ProxMenux utils.sh
# messages, the same translation cache and the private log of each run.
# Safe under set -Eeuo pipefail.

PMX_BASE_DIR=${PMX_BASE_DIR:-/usr/local/share/proxmenux}
OCI_LOG_DIR=${OCI_LOG_DIR:-/var/log/proxmenux/oci}
OCI_LOG=${OCI_LOG:-}

_OCI_LANGUAGE=$(jq -r '.language // "en"' "$PMX_BASE_DIR/config.json" 2>/dev/null || true)
[[ -n $_OCI_LANGUAGE && $_OCI_LANGUAGE != null ]] || _OCI_LANGUAGE=en
_OCI_LANG_FILE="$PMX_BASE_DIR/lang/${_OCI_LANGUAGE}.json"

_OCI_MG=$'\033[1;35m'
_OCI_GN=$'\033[1;92m'
_OCI_RD=$'\033[01;31m'
_OCI_YW=$'\033[33m'
_OCI_YWB=$'\033[1;33m'
_OCI_BOLD=$'\033[1m'
_OCI_CL=$'\033[m'
_OCI_TAB="    "
_OCI_SPINNER_PID=""

translate() {
  if [[ $_OCI_LANGUAGE == en || ! -s $_OCI_LANG_FILE ]]; then
    printf '%s' "$1"
    return 0
  fi
  local value
  value=$(jq -r --arg text "$1" '.[$text] // empty' "$_OCI_LANG_FILE" 2>/dev/null || true)
  printf '%s' "${value:-$1}"
}

_oci_spinner() {
  local frames=('⠋' '⠙' '⠹' '⠸' '⠼' '⠴' '⠦' '⠧' '⠇' '⠏') i=0
  printf '\033[?25l'
  while :; do
    printf '\r %s%s%s' "$_OCI_MG" "${frames[i]}" "$_OCI_CL"
    i=$(( (i + 1) % ${#frames[@]} ))
    sleep 0.1
  done
}

# SIGKILL: a rollback that ignores the terminal signals passes that on to the
# spinner it starts.
stop_spinner() {
  if [[ -n $_OCI_SPINNER_PID ]]; then
    kill -KILL "$_OCI_SPINNER_PID" 2>/dev/null || true
    wait "$_OCI_SPINNER_PID" 2>/dev/null || true
    _OCI_SPINNER_PID=""
  fi
  printf '\033[?25h'
}

# The spinner is shown when the caller's terminal is interactive; OCI_SPINNER=1
# is set by the Python front end, which relays this output to a terminal.
msg_info() {
  stop_spinner
  printf '\r\033[K%s%s-%s%s' "$_OCI_TAB" "$_OCI_MG" "$1" "$_OCI_CL"
  if [[ -t 1 || ${OCI_SPINNER:-0} == 1 ]]; then
    _oci_spinner &
    _OCI_SPINNER_PID=$!
  else
    printf '\n'
  fi
}

# One line rewritten in place, for progress counters (no spinner).
msg_progress() {
  stop_spinner
  printf '\r\033[K%s%s-%s%s' "$_OCI_TAB" "$_OCI_MG" "$1" "$_OCI_CL"
}

msg_ok() {
  stop_spinner
  printf '\r\033[K%s%s✓ %s%s%s%s\n' "$_OCI_TAB" "$_OCI_GN" "$_OCI_CL" "$_OCI_GN" "$1" "$_OCI_CL"
}

msg_warn() {
  stop_spinner
  printf '\r\033[K%s%s %s%s%s\n' "$_OCI_TAB" "$_OCI_CL" "$_OCI_YWB" "$1" "$_OCI_CL"
}

msg_error() {
  stop_spinner
  printf '\r\033[K%s%s[ERROR] %s%s\n' "$_OCI_TAB" "$_OCI_RD" "$1" "$_OCI_CL"
}

msg_info2() {
  stop_spinner
  printf '\r\033[K%s%s%s- %s%s\n' "$_OCI_TAB" "$_OCI_BOLD" "$_OCI_YW" "$1" "$_OCI_CL"
}

# Starts the private log of one run; every quiet command writes into it.
oci_log_init() {
  local name=${1:-oci}
  [[ -n $OCI_LOG ]] && return 0
  mkdir -p "$OCI_LOG_DIR"
  chmod 0700 "$OCI_LOG_DIR" 2>/dev/null || true
  OCI_LOG="$OCI_LOG_DIR/${name//[^A-Za-z0-9._-]/_}-$(date +%Y%m%d-%H%M%S).log"
  : >"$OCI_LOG"
  chmod 0600 "$OCI_LOG"
  export OCI_LOG
}

oci_log() {
  [[ -n $OCI_LOG ]] && printf '%s\n' "$*" >>"$OCI_LOG"
  return 0
}

# $1: VMID. What an s6-overlay image printed inside the container while its
# console is a terminal, into the log before a recovery destroys it.
oci_uncaught_output() {
  python3 "${SCRIPT_DIR}/oci_uncaught_log.py" "$1" >>"${OCI_LOG:-/dev/stderr}" 2>/dev/null || true
}

# Runs a command with its output in the log instead of the terminal.
oci_quiet() {
  if [[ -n $OCI_LOG ]]; then
    "$@" >>"$OCI_LOG" 2>&1
  else
    "$@" >/dev/null 2>&1
  fi
}

# Verifies an OCI archive with VERIFY_OCI_ARCHIVE, showing how much of it is
# already checked; the detail of each blob goes to the private log.
# Returns the status of the verifier.
oci_verify_archive() {
  local path=$1 status_file pid status=0 elapsed=0 checked total
  status_file=$(mktemp) || return 1
  msg_info "$(translate "Verifying the image integrity...")"
  OCI_VERIFY_STATUS=$status_file python3 "$VERIFY_OCI_ARCHIVE" "$path" >>"${OCI_LOG:-/dev/null}" 2>&1 &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    elapsed=$((elapsed + 1))
    read -r checked total _ <"$status_file" 2>/dev/null || continue
    [[ $checked =~ ^[0-9]+$ && $total =~ ^[0-9]+$ && $total -gt 0 ]] || continue
    msg_progress "$(translate "Verifying the image integrity:") $((checked / 1048576)) / $(( (total + 1048575) / 1048576 )) MiB ($((checked * 100 / total))%), ${elapsed}s"
  done
  wait "$pid" || status=$?
  rm -f "$status_file" "${status_file}.tmp"
  return "$status"
}

# `pct create` of an OCI archive, showing how much of the image is already
# unpacked into the rootfs. Arguments: VMID ARCHIVE [pct create options...]
oci_create_container() {
  local vmid=$1 archive=$2
  shift 2
  local path=$archive rootfs="/var/lib/lxc/${vmid}/rootfs" log=${OCI_LOG:-/dev/null}
  local total_mib=0 base_mib="" used_mib extracted_mib percentage pid status=0 elapsed=0 mounted=0 extracting=0
  if [[ ${OCI_NATIVE_ACTIVE:-0} == 1 ]]; then
    oci_native_create_options "$vmid" "$archive" "$@" || return 1
    set -- "${OCI_NATIVE_OPTIONS[@]}"
  fi
  [[ $path == /* ]] || path=$(pvesm path "$archive" 2>/dev/null || true)
  if [[ -n ${VERIFY_OCI_ARCHIVE:-} && -f $path ]]; then
    total_mib=$(python3 "$VERIFY_OCI_ARCHIVE" --extracted-mib "$path" 2>/dev/null || printf '0')
    [[ $total_mib =~ ^[0-9]+$ ]] || total_mib=0
  fi
  python3 "${SCRIPT_DIR}/oci_native_import.py" "$vmid" "$archive" "$path" "$@" >>"$log" 2>&1 &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    # Proxmox unmounts the rootfs when it finishes: nothing here may keep it
    # open, so the mount is read from mountinfo and the size with one statfs.
    if awk -v point="$rootfs" '$5 == point { found = 1 } END { exit !found }' /proc/self/mountinfo 2>/dev/null; then
      mounted=1
      used_mib=$(stat -f -c '%b %f %S' "$rootfs" 2>/dev/null \
        | awk '{ if ($3 > 0) printf "%d", ($1 - $2) * $3 / 1048576 }' || true)
      [[ $used_mib =~ ^[0-9]+$ ]] || used_mib=0
      base_mib=${base_mib:-$used_mib}
      extracted_mib=$(( used_mib > base_mib ? used_mib - base_mib : 0 ))
      (( extracted_mib > 0 )) && extracting=1
      if (( ! extracting )); then
        msg_progress "$(translate "Creating the container: reading the image...") ${elapsed}s"
      elif (( total_mib > 0 )); then
        (( extracted_mib < total_mib )) || extracted_mib=$(( total_mib * 99 / 100 ))
        percentage=$(( extracted_mib * 100 / total_mib ))
        msg_progress "$(translate "Creating the container: extracting the image") ${extracted_mib} / ${total_mib} MiB (${percentage}%), ${elapsed}s"
      else
        msg_progress "$(translate "Creating the container: extracting the image") ${extracted_mib} MiB, ${elapsed}s"
      fi
    elif (( mounted )); then
      msg_progress "$(translate "Creating the container: applying the image configuration...") ${elapsed}s"
    else
      msg_progress "$(translate "Creating the container: preparing its disk...") ${elapsed}s"
    fi
    sleep 1
    elapsed=$((elapsed + 1))
  done
  wait "$pid" || status=$?
  return "$status"
}

# Creates a host directory and gives it to the application. A share of a NAS
# can keep an owner of its own: the directory stays as the share made it, and
# 3 is returned. Arguments: PATH UID GID MODE.
oci_create_directory() {
  local path=$1 owner=$2:$3 mode=$4
  mkdir -p -- "$path" 2>>"${OCI_LOG:-/dev/null}" \
    || die "$(translate "Could not create the host directory:") $path"
  if chown -- "$owner" "$path" 2>>"${OCI_LOG:-/dev/null}" \
    && [[ $(stat -L -c %u:%g -- "$path") == "$owner" ]]; then
    chmod -- "$mode" "$path" || die "$(translate "Could not create the host directory:") $path"
    return 0
  fi
  oci_log "The share keeps its own owner: $path ($(stat -L -c '%u:%g %a' -- "$path"))"
  return 3
}

# The same, with a warning when the application cannot write to it as a
# directory of the share.
oci_application_directory() {
  local warning
  oci_create_directory "$@" && return 0
  if warning=$(python3 "${SCRIPT_DIR}/oci_host_mounts.py" unwritable "$1" "" "$2" "$3" \
    2>>"${OCI_LOG:-/dev/null}"); then
    oci_log "$warning"
    msg_warn "$warning"
  fi
  return 0
}

# The extra paths the user added to the application container of a
# multi-container application, from `.extra_mounts` of the deployment.
# Argument: VMID. A path on the host is created for the root of the container.
oci_apply_extra_mounts() {
  local vmid=$1 type target source size read_only index value count=0
  while IFS=$'\t' read -r type target source size read_only; do
    [[ -n $type ]] || continue
    [[ $target == /* && $target != *","* && $target != *[[:space:]]* ]] \
      || die "$(translate "Invalid container path:") $target"
    index=0
    while pct config "$vmid" | grep -q "^mp${index}:"; do index=$((index + 1)); done
    if [[ $type == managed-volume ]]; then
      [[ $size =~ ^[0-9]+$ && $size -ge 1 && $source != /* && $source != *","* ]] \
        || die "$(translate "Invalid volume size:") $target"
      value="${source}:${size},mp=${target},backup=1"
    elif [[ $type == host-bind ]]; then
      [[ $source == /* && $source != *","* ]] || die "$(translate "Invalid host path:") $source"
      if [[ ! -e $source ]]; then
        if [[ $read_only == true ]]; then
          oci_create_directory "$source" 100000 100000 0775 || true
        else
          oci_application_directory "$source" 100000 100000 0775
        fi
        oci_log "Shared directory created: $source (uid=100000 gid=100000)"
      fi
      [[ -d $source ]] || die "$(translate "The host bind source is not a regular file or directory:") $source"
      value="${source},mp=${target},backup=0"
    else
      die "$(translate "Unsupported mount type:") $type"
    fi
    [[ $read_only == true ]] && value="${value},ro=1"
    oci_quiet pct set "$vmid" "--mp${index}" "$value" \
      || die "$(translate "Could not add the mount point:") $target"
    count=$((count + 1))
  done < <(jq -r '.extra_mounts[]? | [.type, .container_path, .source, (.size_gb // "-"), (.read_only // false)] | @tsv' "$DEPLOYMENT_FILE")
  if (( count > 0 )); then
    python3 "${SCRIPT_DIR}/oci_nested_mounts.py" follow "$vmid" \
      || die "$(translate "Could not add the mount point:") CT $vmid"
    msg_ok "$(translate "Mount points added:") $count"
  fi
  return 0
}

# The USB, serial or GPU nodes the user added to the application container of
# a multi-container application, from `.extra_devices` of the deployment.
# Arguments: VMID and the installation of the container, which the udev rule
# of its USB devices names. Each node keeps its path, with the group it has on
# the host.
oci_apply_extra_devices() {
  local vmid=$1 instance=${2:-} path mode deny_write gid index count=0
  while IFS=$'\t' read -r path mode deny_write; do
    [[ -n $path ]] || continue
    [[ $path == /dev/* && $path != *","* && $path != *[[:space:]]* && $path != *".."* ]] \
      || die "$(translate "Invalid device path:") $path"
    [[ -c $path ]] || die "$(translate "The character device does not exist:") $path"
    [[ $mode =~ ^0?[0-7]{3}$ ]] || die "$(translate "Invalid device mode:") $mode"
    # Proxmox may write the path without `path=` when it was added from its interface.
    pct config "$vmid" | grep -Eq "^dev[0-9]+: ((.*,)?path=)?${path}(,|$)" && continue
    index=0
    while pct config "$vmid" | grep -q "^dev${index}:"; do index=$((index + 1)); done
    gid=$(stat -c '%g' "$path")
    oci_quiet pct set "$vmid" "--dev${index}" "path=${path},mode=${mode},deny-write=${deny_write},gid=${gid}" \
      || die "$(translate "Could not add the device to the container:") $path"
    count=$((count + 1))
  done < <(jq -r '.extra_devices[]? | select(.kind == "character-device") | [.host_path, (.mode // "0660"), (if .deny_write then 1 else 0 end)] | @tsv' "$DEPLOYMENT_FILE")
  # USB devices recorded by their identity: the lines of the container and
  # the udev rule that lets it write to them, whatever number they get.
  local usb_count usb_file
  usb_count=$(jq '[.extra_devices[]? | select(.kind == "usb")] | length' "$DEPLOYMENT_FILE")
  if (( usb_count > 0 )); then
    usb_file=$(mktemp)
    jq '{devices: [.extra_devices[] | select(.kind == "usb")]}' "$DEPLOYMENT_FILE" >"$usb_file"
    if ! oci_quiet python3 "${SCRIPT_DIR}/oci_usb_passthrough.py" apply "$vmid" "$usb_file" \
        ${instance:+--instance "$instance"}; then
      rm -f "$usb_file"
      die "$(translate "Could not add the USB devices to the container")"
    fi
    rm -f "$usb_file"
    count=$((count + usb_count))
  fi
  if (( count > 0 )); then
    msg_ok "$(translate "Devices added:") $count"
  fi
  return 0
}

# Last lines of the log, for the error report.
oci_log_tail() {
  [[ -n $OCI_LOG && -s $OCI_LOG ]] || return 0
  tail -n "${1:-15}" "$OCI_LOG" | sed "s/^/${_OCI_TAB}  /"
}

# A container with an interface of Proxmox is asked from inside its own
# network: the host may have no route to its VLAN or zone, and its firewall
# filters what comes from the host. Otherwise curl runs on the host.
oci_curl() {
  local vmid=$1 pid=""
  shift
  if grep -Eq '^net[0-9]+:' "/etc/pve/lxc/${vmid}.conf" 2>/dev/null; then
    pid=$(lxc-info -n "$vmid" -pH 2>/dev/null) || pid=""
  fi
  if [[ $pid =~ ^[0-9]+$ ]]; then
    nsenter --net="/proc/${pid}/ns/net" curl "$@"
  else
    curl "$@"
  fi
}

# tag= option of an access interface from the given network key of the
# deployment, in OCI_VLAN_OPTION. Returns 1 when the tag is not valid.
oci_vlan_option() {
  local tag
  OCI_VLAN_OPTION=""
  tag=$(jq -r --arg key "$1" '.network[$key] // empty' "$DEPLOYMENT_FILE")
  [[ -z $tag ]] && return 0
  [[ $tag =~ ^[0-9]+$ ]] && (( tag >= 1 && tag <= 4094 )) || return 1
  OCI_VLAN_OPTION=",tag=${tag}"
}

# ip= and gw= options of an access interface, DHCP or a static IPv4 with an
# optional gateway, in OCI_ACCESS_NET. Returns 1 when a value is not valid.
oci_access_net() {
  local octet='(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])'
  OCI_ACCESS_NET=""
  if [[ $1 == dhcp ]]; then
    OCI_ACCESS_NET="ip=dhcp"
    return 0
  fi
  [[ $1 =~ ^($octet\.){3}$octet/([89]|[12][0-9]|3[0-2])$ ]] || return 1
  [[ -z ${2:-} || $2 =~ ^($octet\.){3}$octet$ ]] || return 1
  OCI_ACCESS_NET="ip=$1${2:+,gw=$2}"
}
