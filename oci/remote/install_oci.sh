#!/usr/bin/env bash
set -Eeuo pipefail
# A registry login saved by ProxMenux lets skopeo read private images.
if [[ -z ${REGISTRY_AUTH_FILE:-} && -f /etc/pve/priv/proxmenux/registry-auth.json ]]; then
  export REGISTRY_AUTH_FILE=/etc/pve/priv/proxmenux/registry-auth.json
fi

TEMPLATE_FILE=${1:?template JSON required}
DEPLOYMENT_FILE=${2:?deployment JSON required}
DRY_RUN=${3:-0}

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source "$SCRIPT_DIR/oci_ui.sh"
# An installation kept when its start check ran out of time, checked again:
# its container exists, and the installation goes on from that check.
RESUME_STATE=${PROXMENUX_OCI_RESUME:-}
RESUME_CHANGED=""
# A transaction captures this output in a private file: no spinner there.
[[ -z ${PROXMENUX_OCI_TRANSACTION:-} ]] || OCI_SPINNER=0

die() {
  stop_spinner
  msg_error "$*"
  if [[ -n ${OCI_LOG:-} && -s ${OCI_LOG:-} ]]; then
    oci_log_tail 12 >&2
    printf '    %s %s\n' "$(translate "Full log:")" "$OCI_LOG" >&2
  fi
  exit 1
}

# Proxmox may still report a container as running while LXC stops it, once
# its application has ended. LXC saying so twice, a second apart, is the
# end of the application: a check stops waiting for it at once.
container_init_ended() {
  local state attempt
  for (( attempt=1; attempt<=2; attempt++ )); do
    state=$(lxc-info -n "$VMID" -sH 2>/dev/null) || return 1
    [[ $state == STOPPING || $state == STOPPED || $state == ABORTING ]] || return 1
    (( attempt < 2 )) && sleep 1
  done
  oci_log "LXC reports CT $VMID as $state although Proxmox still lists it as running"
  return 0
}

container_is_running() {
  local status attempt
  for (( attempt=1; attempt<=3; attempt++ )); do
    if status=$(pct status "$VMID" 2>/dev/null); then
      case "$status" in
        'status: running') ! container_init_ended; return ;;
        'status: stopped') return 1 ;;
      esac
    fi
    # A failed pct probe must not be mistaken for a stopped container.
    oci_log "pct status could not confirm CT $VMID (attempt $attempt); checking lxc-info"
    if status=$(lxc-info -n "$VMID" -sH 2>/dev/null); then
      case "$status" in
        RUNNING) return 0 ;;
        STOPPED) return 1 ;;
      esac
    fi
    (( attempt < 3 )) && sleep 1
  done
  return 1
}

mount_ct_rootfs() {
  oci_quiet pct mount "$VMID" || die "$(translate "Could not mount the container filesystem:") CT $VMID"
}

# $1: the mounted rootfs, $2: a path inside the container, [$3: --no-follow-last].
# The host path it names, with any link of the image followed inside the
# rootfs, never out of it.
rootfs_path() {
  python3 "${SCRIPT_DIR}/oci_rootfs_paths.py" resolve "$@" 2>>"${OCI_LOG:-/dev/stderr}"
}

merge_json_defaults() {
  jq -n --slurpfile existing "$1" --slurpfile defaults "$2" '
    def fill($d):
      if type != "object" then error("Existing JSON section is not an object")
      else reduce ($d | keys_unsorted[]) as $key (.;
        if has($key) then
          if ($d[$key] | type) == "object" then .[$key] |= fill($d[$key]) else . end
        else .[$key] = $d[$key] end)
      end;
    if ($existing | length) != 1 or ($defaults | length) != 1
       or ($defaults[0] | type) != "object"
    then error("Expected one JSON object per file")
    else $existing[0] | fill($defaults[0]) end'
}

gpu_vendor_name() {
  case "$1" in
    0x1002) printf 'AMD' ;;
    0x8086) printf 'Intel' ;;
    0x10de) printf 'NVIDIA' ;;
    *) printf '%s' "$1" ;;
  esac
}

validate_gpu_vendors() {
  local device path node vendor
  while IFS= read -r device; do
    path=$(jq -er '.host_path' <<<"$device")
    [[ $path =~ ^/dev/dri/renderD[0-9]+$ && -c $path ]] \
      || die "$(translate "The selected render device does not exist:") $path"
    node=${path##*/}
    vendor=$(cat "/sys/class/drm/${node}/device/vendor" 2>/dev/null) \
      || die "$(translate "Cannot identify the vendor of the device:") $path"
    jq -e --arg vendor "$vendor" '.drm_vendor_ids | index($vendor) != null' <<<"$device" >/dev/null \
      || die "$(translate "The GPU vendor does not match the selected GPU profile:") $path ($vendor)"
    msg_ok "$(translate "GPU verified:") $path ($(gpu_vendor_name "$vendor"), GID $(stat -c '%g' "$path"))"
  done < <(jq -c '.devices[]? | select(.drm_vendor_ids != null)' "$DEPLOYMENT_FILE")
  # The GPU of a SoC has no PCI vendor: its kernel driver identifies it.
  local driver
  while IFS= read -r device; do
    path=$(jq -er '.host_path' <<<"$device")
    [[ $path =~ ^/dev/dri/renderD[0-9]+$ && -c $path ]] \
      || die "$(translate "The selected render device does not exist:") $path"
    node=${path##*/}
    driver=$(readlink -e "/sys/class/drm/${node}/device/driver" 2>/dev/null) \
      || die "$(translate "Cannot identify the driver of the device:") $path"
    driver=${driver##*/}
    jq -e --arg driver "$driver" '.drm_drivers | index($driver) != null' <<<"$device" >/dev/null \
      || die "$(translate "The GPU driver does not match the selected GPU profile:") $path ($driver)"
    msg_ok "$(translate "GPU verified:") $path ($driver, GID $(stat -c '%g' "$path"))"
  done < <(jq -c '.devices[]? | select(.drm_drivers != null)' "$DEPLOYMENT_FILE")
}

show_gpu_inventory() {
  jq -e '.devices[]? | select(.kind == "nvidia-runtime" or
    ((.host_path // "") | startswith("/dev/dri")) or .host_path == "/dev/kfd")' \
    "$DEPLOYMENT_FILE" >/dev/null || return 0
  local node vendor kind driver identity
  oci_log "Host DRM inventory (additional GPUs are not passed through automatically):"
  for node in /dev/dri/renderD*; do
    [[ -c $node ]] || continue
    vendor=$(cat "/sys/class/drm/${node##*/}/device/vendor" 2>/dev/null || true)
    identity="vendor=${vendor:-unknown}"
    if [[ -z $vendor ]]; then
      # The GPU of a SoC is named by its kernel driver.
      driver=$(readlink -e "/sys/class/drm/${node##*/}/device/driver" 2>/dev/null || true)
      [[ -n $driver ]] && identity="driver=${driver##*/}"
    fi
    oci_log "  $node $identity uid=$(stat -c '%u' "$node") gid=$(stat -c '%g' "$node") mode=$(stat -c '%a' "$node")"
  done
  while IFS=$'\t' read -r node kind; do
    if [[ $kind == character-device-tree ]]; then
      [[ -d $node ]] || die "$(translate "The selected GPU directory does not exist:") $node"
    else
      [[ -c $node ]] || die "$(translate "The selected GPU device does not exist:") $node"
    fi
  done < <(jq -r '.devices[]? | select(
    ((.host_path // "") | startswith("/dev/dri")) or .host_path == "/dev/kfd") |
    [.host_path, (.kind // "character-device")] | @tsv' "$DEPLOYMENT_FILE")
}

apply_native_device_permissions() {
  [[ $(jq -r '.device_permissions.strategy // empty' "$DEPLOYMENT_FILE") == linuxserver-native-init ]] || return 0
  (( ${#RESOLVED_CHARACTER_DEVICES[@]} > 0 )) || return 0
  # Expand after NVIDIA/DVB discovery: directories and fixed renderD128 miss devices.
  local value temporary
  value=$(IFS=' '; printf '%s' "${RESOLVED_CHARACTER_DEVICES[*]}")
  temporary=$(mktemp)
  jq --arg value "$value" '.environment =
    ([.environment[] | select(.name != "ATTACHED_DEVICES_PERMS")] +
    [{name:"ATTACHED_DEVICES_PERMS", value:$value, sensitive:false}])' \
    "$DEPLOYMENT_FILE" >"$temporary"
  cat "$temporary" >"$DEPLOYMENT_FILE"
  rm -f "$temporary"
}

# Runs once the installation is complete: what it finds is told, and the
# application stays installed and manageable.
check_native_device_permissions() {
  [[ $(jq -r '.device_permissions.strategy // empty' "$DEPLOYMENT_FILE") == linuxserver-native-init ]] || return 0
  (( ${#RESOLVED_CHARACTER_DEVICES[@]} > 0 )) || return 0
  local attempt
  msg_info "$(translate "Checking the device permissions for the application user...")"
  oci_log "Checking device access as abc (this is not a codec test)."
  for (( attempt=0; attempt<60; attempt++ )); do
    if ! container_is_running; then
      msg_warn "$(translate "The container stopped before the GPU permissions were verified:") CT $VMID"
      return 0
    fi
    if pct exec "$VMID" -- s6-setuidgid abc sh -c \
      'for path do test -r "$path" && test -w "$path" || exit 1; done' \
      check "${RESOLVED_CHARACTER_DEVICES[@]}" >/dev/null 2>&1; then
      msg_ok "$(translate "Device permissions verified for the application user")"
      return 0
    fi
    sleep 2
  done
  msg_warn "$(translate "The image did not grant the application user access to the devices; check its native init. Host permissions were not relaxed.")"
}

configure_cpu_allocation() {
  local mode
  mode=$(jq -er '.proxmox.installer_profile.cpu_allocation // "cpuset"' "$TEMPLATE_FILE")
  case "$mode" in
    cpuset|quota) ;;
    *) die "$(translate "Unsupported CPU allocation mode:") $mode" ;;
  esac
  if [[ $mode == quota || -n ${HOST_MONITOR:-} ]]; then
    CPU_CREATE_ARGS=(--cpulimit "$CORES")
  else
    CPU_CREATE_ARGS=(--cores "$CORES")
  fi
}

validate_rlimits() {
  local name soft hard
  jq -e '(.resources.rlimits // []) | type == "array" and
    (all(.[]; type == "object" and (.name|type)=="string" and
      (.soft|type)=="string" and (.hard|type)=="string")) and
    ((map(.name)|unique|length) == length)' "$DEPLOYMENT_FILE" >/dev/null \
    || die "$(translate "Invalid process limits format")"
  while IFS=$'\t' read -r name soft hard; do
    [[ $name =~ ^(as|core|cpu|data|fsize|locks|memlock|msgqueue|nice|nofile|nproc|rss|rtprio|rttime|sigpending|stack)$ ]] \
      || die "$(translate "Unsupported prlimit resource")"
    [[ $soft =~ ^(unlimited|0|[1-9][0-9]{0,17})$ && $hard =~ ^(unlimited|0|[1-9][0-9]{0,17})$ ]] \
      || die "$(translate "Invalid prlimit value")"
    if [[ $hard != unlimited ]]; then
      [[ $soft != unlimited ]] && (( soft <= hard )) || die "$(translate "The prlimit soft value exceeds the hard value")"
    fi
  done < <(jq -r '.resources.rlimits[]? | [.name,.soft,.hard] | @tsv' "$DEPLOYMENT_FILE")
}

apply_rlimits() {
  local name soft hard
  while IFS=$'\t' read -r name soft hard; do
    set_lxc_directive "lxc.prlimit.${name}" "${soft}:${hard}"
  done < <(jq -r '.resources.rlimits[]? | [.name,.soft,.hard] | @tsv' "$DEPLOYMENT_FILE")
}

validate_host_monitor() {
  HOST_MONITOR=$(jq -r '.host_monitor // empty' "$DEPLOYMENT_FILE")
  [[ -n $HOST_MONITOR ]] || return 0
  local expected port
  case "$HOST_MONITOR" in
    glances) expected=nicolargo/glances:latest; port=61208 ;;
    netdata) expected=netdata/netdata:latest; port=19999 ;;
    *) die "$(translate "Unknown host monitor")" ;;
  esac
  [[ $APP_ID == "image-${HOST_MONITOR}" && $IMAGE_REF == "$expected" ]] \
    || die "$(translate "Image not allowed for the host monitor profile")"
  [[ $(jq -r '.proxmox.installer_profile.host_monitor // empty' "$TEMPLATE_FILE") == "$HOST_MONITOR" ]] \
    || die "$(translate "Inconsistent host monitor profile")"
  jq -e '.security.unprivileged == false and .security.privileged_acknowledged == true' "$DEPLOYMENT_FILE" >/dev/null \
    || die "$(translate "The host monitor needs consent for privileged access to the host")"
  [[ $IPV4 == host && -z $MAC_ADDRESS && -z $GATEWAY ]] \
    || die "$(translate "The host monitor uses the host network, without DHCP or its own gateway")"
  HOST_MONITOR_IP=$(ip -4 -o addr show dev "$BRIDGE" scope global | awk 'NR==1 {split($4,a,"/"); print a[1]}')
  [[ -n $HOST_MONITOR_IP ]] || die "$(translate "The host has no IPv4 address on the selected bridge")"
  # Checked before an update stops the container, the port is still the one
  # of the running monitor, as it is when a kept monitor is checked again.
  [[ $DRY_RUN == check || -n ${RESUME_STATE:-} ]] && return 0
  require_command ss
  [[ -z $(ss -H -ltn "sport = :${port}") ]] || die "$(translate "The host port is already in use:") ${port}"
}

validate_host_monitor_firewall() {
  HOST_FIREWALL_ENABLED=0
  HOST_FIREWALL_BRIDGE=""
  HOST_FIREWALL_SOURCE=""
  HOST_FIREWALL_PORT=""
  [[ $(jq -r '.host_firewall == null or .host_firewall == {}' "$DEPLOYMENT_FILE") == true ]] && return 0
  [[ -n ${HOST_MONITOR:-} ]] || die "$(translate "A host firewall rule is only valid for a host-monitor profile")"
  jq -e '.host_firewall | type == "object"
    and (.confirmed == true)
    and (.bridge | type == "string" and test("^[A-Za-z0-9_.-]+$"))
    and (.source | type == "string" and test("^[0-9./]+$"))
    and (.protocol == "tcp")
    and (.port | type == "number" and floor == . and . >= 1 and . <= 65535)' \
    "$DEPLOYMENT_FILE" >/dev/null \
    || die "$(translate "Invalid host-monitor firewall plan")"
  HOST_FIREWALL_BRIDGE=$(jq -r '.host_firewall.bridge' "$DEPLOYMENT_FILE")
  HOST_FIREWALL_SOURCE=$(jq -r '.host_firewall.source' "$DEPLOYMENT_FILE")
  HOST_FIREWALL_PORT=$(jq -r '.host_firewall.port' "$DEPLOYMENT_FILE")
  local cidr subnet declared_port contract_count
  declared_port=$(jq -r '.proxmox.installer_profile.host_monitor_firewall.web_port // empty' "$TEMPLATE_FILE")
  [[ $declared_port == "$HOST_FIREWALL_PORT" ]] \
    || die "$(translate "The host-monitor firewall port is not declared by this profile")"
  contract_count=$(jq --argjson port "$HOST_FIREWALL_PORT" '[.container_contract.ports[]? | select(
    .protocol == "tcp" and .container_port == $port)] | length' "$TEMPLATE_FILE")
  [[ $contract_count == 1 ]] \
    || die "$(translate "The host-monitor firewall port does not match exactly one TCP port in the container contract")"
  HOST_FIREWALL_ENABLED=1
  # An update or recreation adds no rule, so the rule of the installation is
  # kept as it is when the bridge or its subnet changed since.
  if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} || $DRY_RUN == check ]]; then
    [[ $HOST_FIREWALL_BRIDGE == "$BRIDGE" ]] \
      || oci_log "Host-monitor firewall plan kept for bridge $HOST_FIREWALL_BRIDGE; the container uses $BRIDGE"
    return 0
  fi
  [[ $HOST_FIREWALL_BRIDGE == "$BRIDGE" ]] \
    || die "$(translate "The host-monitor firewall bridge does not match the selected bridge")"
  cidr=$(ip -4 -o addr show dev "$BRIDGE" scope global | awk 'NR==1 {print $4}')
  [[ -n $cidr ]] || die "$(translate "The selected bridge has no IPv4 subnet for the host-monitor firewall")"
  subnet=$(python3 - "$cidr" <<'PY'
import ipaddress
import sys
try:
    print(ipaddress.ip_interface(sys.argv[1]).network)
except ValueError:
    raise SystemExit(1)
PY
) || die "$(translate "The selected bridge has no IPv4 subnet for the host-monitor firewall")"
  [[ $HOST_FIREWALL_SOURCE == "$subnet" ]] \
    || die "$(translate "The host-monitor firewall subnet changed; no firewall rule was added")"
}

# eth0 takes a fixed IPv4 in CIDR form, dhcp, manual (Proxmox VE sets no
# address) or, for a monitor of the host, host. STATIC_IPV4 is the fixed one.
validate_ipv4_setting() {
  STATIC_IPV4=""
  case "$IPV4" in
    dhcp|manual) return 0 ;;
    host) [[ -n ${HOST_MONITOR:-} ]] && return 0 ;;
  esac
  if [[ $IPV4 =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})/([0-9]{1,2})$ ]] \
      && (( 10#${BASH_REMATCH[1]} <= 255 && 10#${BASH_REMATCH[2]} <= 255 && 10#${BASH_REMATCH[3]} <= 255
            && 10#${BASH_REMATCH[4]} <= 255 && 10#${BASH_REMATCH[5]} <= 32 )); then
    STATIC_IPV4=${IPV4%%/*}
    return 0
  fi
  die "$(translate "The IPv4 setting of the container network cannot be used:") ${IPV4:-none}"
}

# What the installation needs of the host network. An update asks for it
# with the check mode before it stops the container.
validate_host_network() {
  BRIDGE=$(json_value '.network.bridge' "$DEPLOYMENT_FILE")
  IPV4=$(jq -r '.network.ipv4 // empty' "$DEPLOYMENT_FILE")
  MAC_ADDRESS=$(jq -r '.network.mac_address // empty' "$DEPLOYMENT_FILE")
  GATEWAY=$(jq -r '.network.gateway // empty' "$DEPLOYMENT_FILE")
  FIREWALL=$(json_value '.network.firewall | if . then 1 else 0 end' "$DEPLOYMENT_FILE")
  validate_host_monitor
  validate_ipv4_setting
  validate_host_monitor_firewall
  validate_extra_hosts
}

apply_host_monitor_firewall() {
  [[ ${HOST_FIREWALL_ENABLED:-0} == 1 ]] || return 0
  # Updates/recreates use a saved plan non-interactively.  They never add a
  # missing host rule; only the original, separately confirmed installation
  # may modify the host firewall.
  if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]]; then
    oci_log "Host firewall plan retained without changing firewall during an OCI transaction"
    return 0
  fi
  local node=localhost comment rules existing=""
  # This UUID makes removal safe even after a VMID is reused.  Only a rule
  # carrying this exact marker belongs to this installation.
  comment="ProxMenux OCI firewall ${INSTANCE_ID}"
  # The container is complete by now: a rule that cannot be added is told,
  # never a reason to roll the installation back.
  # Only an enabled rule with no other restriction already lets the subnet in;
  # a disabled or narrower one does not, and the confirmed rule is added.
  if rules=$(pvesh get "/nodes/${node}/firewall/rules" --output-format json); then
    existing=$(jq -r --arg source "$HOST_FIREWALL_SOURCE" --arg port "$HOST_FIREWALL_PORT" '
      [.[]? | select(((.type // "") | ascii_downcase) == "in" and ((.action // "") | ascii_upcase) == "ACCEPT"
        and ((.proto // "") | ascii_downcase) == "tcp" and (.source // "") == $source
        and ((.dport | tostring) == $port) and ((.enable // 0) | tostring) == "1"
        and (.iface // "") == "" and (.dest // "") == "" and (.sport // "") == "")] | length' <<<"$rules" 2>/dev/null) || existing=""
  fi
  if [[ ! $existing =~ ^[0-9]+$ ]]; then
    oci_log "Could not read the host firewall rules"
    msg_warn "$(translate "Could not add the confirmed host firewall rule")"
    return 0
  fi
  if (( existing > 0 )); then
    msg_ok "$(translate "Host firewall already allows:") TCP ${HOST_FIREWALL_PORT} $(translate "from") ${HOST_FIREWALL_SOURCE}"
    return 0
  fi
  if ! pvesh create "/nodes/${node}/firewall/rules" --type in --action ACCEPT --proto tcp \
    --dport "$HOST_FIREWALL_PORT" --source "$HOST_FIREWALL_SOURCE" --enable 1 --comment "$comment"; then
    # The CT and its saved contract are already complete.  Do not destroy a
    # usable installation merely because the optional network exposure failed.
    msg_warn "$(translate "Could not add the confirmed host firewall rule")"
    return 0
  fi
  msg_ok "$(translate "Host firewall rule added:") TCP ${HOST_FIREWALL_PORT} $(translate "from") ${HOST_FIREWALL_SOURCE}"
}

apply_host_monitor() {
  [[ -n ${HOST_MONITOR:-} ]] || return 0
  # PVE permits lxc.include but not namespace keys directly in the CT config.
  # This static, cluster-persistent companion is written again by the recovery
  # of a container restored on another host.
  # /etc/pve/proxmenux is the same on every node of a cluster; /etc/pve/lxc
  # is the folder of this node only.
  local include=/etc/pve/proxmenux/host-monitor native
  native=$'lxc.namespace.share.pid = 1\nlxc.namespace.share.net = 1'
  mkdir -p /etc/pve/proxmenux || die "$(translate "Could not create the ProxMenux folder in /etc/pve")"
  if [[ -e $include ]]; then
    [[ $(cat "$include") == "$native" ]] || die "$(translate "A different host monitor include already exists; it is not overwritten:") $include"
  else
    printf '%s\n' "$native" >"$include"
  fi
  [[ -z ${SYSCTL_INCLUDE:-} ]] || die "$(translate "The host monitor profile does not support another sysctl include")"
  set_lxc_directive lxc.include "$include"
  set_lxc_directive lxc.net.0.type none
  # LXCFS reports cgroup-limited values, which would misrepresent the monitored host.
  # Do not remove the Proxmox pre-start, autodev or post-stop hooks.
  set_lxc_directive lxc.hook.mount ""
  msg_ok "$(translate "Host monitor configured: shared PID and network namespaces, LXCFS disabled in this container")"
  msg_info2 "$(translate "Every node of this cluster already has this file. A backup of the container does not include it: on another Proxmox host it is written again when the application is recovered from Manage installed OCI applications:") $include"
}

verify_host_monitor() {
  [[ -n ${HOST_MONITOR:-} ]] || return 0
  local pid namespace actual
  pid=$(lxc-info -n "$VMID" -pH)
  [[ $pid =~ ^[0-9]+$ && $pid -gt 1 ]] || die "$(translate "Invalid host monitor PID")"
  for namespace in pid net; do
    actual=$(readlink "/proc/$pid/ns/$namespace")
    [[ $actual == "$(readlink "/proc/1/ns/$namespace")" ]] \
      || die "$(translate "The host monitor does not share this host namespace:") $namespace"
  done
  [[ $(pct exec "$VMID" -- cat /proc/meminfo | sed -n '/^MemTotal:/p') == "$(sed -n '/^MemTotal:/p' /proc/meminfo)" ]] \
    || die "$(translate "The host monitor does not see the real host memory")"
  msg_ok "$(translate "Host monitor verified: PID and network namespaces and memory match the host")"
}

RUNTIME_CONSOLE_LOG=""
SYSCTL_INCLUDE=""
SECCOMP_PROFILE_FILE=""
CT_CREATED=0
INSTALL_COMPLETE=0
PRESERVE_FAILED_CT=0
# Set once the container is created and started: from here on, a kept
# container can be checked again.
READINESS_STAGE=0
VOLUME_SEED_STAGE_ROOT=""
VOLUME_SEED_TARGETS=()
# The volumes that have just been filled with what the image has at their path.
VOLUME_SEEDED_NOW=()
VOLUME_SEED_STAGES=()
VOLUME_SEED_MOUNT_TYPES=()
CANONICAL_INPUT_DIR=""

# The image download runs in the background, where a signal from the terminal
# does not reach it: stop it and remove what it wrote, including the private
# directory where skopeo assembles the archive.
DOWNLOAD_PID=""
DOWNLOAD_PARTIAL=""
DOWNLOAD_TMPDIR=""
stop_image_download() {
  local waited=0
  if [[ -n $DOWNLOAD_PID ]]; then
    kill "$DOWNLOAD_PID" 2>/dev/null || true
    while kill -0 "$DOWNLOAD_PID" 2>/dev/null && (( waited < 20 )); do
      sleep 0.5
      waited=$((waited + 1))
    done
    kill -9 "$DOWNLOAD_PID" 2>/dev/null || true
    wait "$DOWNLOAD_PID" 2>/dev/null || true
    DOWNLOAD_PID=""
  fi
  if [[ -n $DOWNLOAD_PARTIAL ]]; then
    rm -f -- "$DOWNLOAD_PARTIAL" "${DOWNLOAD_PARTIAL}.log"
    DOWNLOAD_PARTIAL=""
  fi
  if [[ -n $DOWNLOAD_TMPDIR ]]; then
    rm -rf -- "$DOWNLOAD_TMPDIR"
    DOWNLOAD_TMPDIR=""
  fi
}

cleanup_runtime_console_log() {
  # The console log is the container's own log from here on, and its line in
  # the configuration stays with it: there is nothing to undo. A failed
  # installation keeps the file too, since it holds why the application did
  # not come up.
  RUNTIME_CONSOLE_LOG=""
}

cleanup_canonical_inputs() {
  [[ -n ${CANONICAL_INPUT_DIR:-} ]] || return 0
  [[ $CANONICAL_INPUT_DIR == "/var/tmp/proxmenux-oci-inputs-${VMID}."* && -d $CANONICAL_INPUT_DIR && ! -L $CANONICAL_INPUT_DIR ]] \
    || { oci_log "Refusing to remove an unexpected canonical input directory: ${CANONICAL_INPUT_DIR}"; return 1; }
  rm -rf -- "$CANONICAL_INPUT_DIR" || return 1
  CANONICAL_INPUT_DIR=""
}

# A derived check accepts any HTTP answer below 500: the application is up,
# even when its first page is a redirect or asks for a login.
healthcheck_probe_url() {
  local url=$1 code status=0 left limit=()
  # No request runs past the time the check has left.
  if [[ -n ${HC_DEADLINE:-} ]]; then
    left=$((HC_DEADLINE - SECONDS))
    (( left >= HC_REQUEST_TIMEOUT )) || limit=(--max-time "$(( left > 1 ? left : 1 ))")
  fi
  if [[ ${HC_ANY_STATUS:-false} == true ]]; then
    code=$(oci_curl "$VMID" "${CURL_ARGS[@]}" ${limit[@]+"${limit[@]}"} "$url" 2>/dev/null) || status=$?
    (( status == 0 )) && [[ $code =~ ^[1-4][0-9][0-9]$ ]] && return 0
  else
    oci_curl "$VMID" "${CURL_ARGS[@]}" ${limit[@]+"${limit[@]}"} "$url" >/dev/null 2>&1 || status=$?
    (( status == 0 )) && return 0
  fi
  # A port taken from the compose file may serve a database or SSH: an answer
  # in another protocol (HTTP/0.9, weird or empty reply, reset) means it is up.
  [[ ${HC_ACCEPT_NON_HTTP:-false} == true ]] \
    && (( status == 1 || status == 8 || status == 52 || status == 56 ))
}

# The address of the check, without the default port of its scheme: an
# application that records its first request, like Nextcloud's trusted domain,
# then sees the same host a browser sends.
healthcheck_url() {
  local port=$1
  if [[ ( $HC_SCHEME == https && $port == 443 ) || ( $HC_SCHEME == http && $port == 80 ) ]]; then
    printf '%s://%s%s' "$HC_SCHEME" "${HC_HOST:-$IP}" "$HC_PATH"
  else
    printf '%s://%s:%s%s' "$HC_SCHEME" "${HC_HOST:-$IP}" "$port" "$HC_PATH"
  fi
}

# With HC_LEARN=1, the check is first asked every way an update learns how a
# running application answers: the first way that answers becomes the check.
HC_LEARN=0
HC_DEADLINE=""
healthcheck_learn() {
  local found limit=()
  [[ -z ${HC_DEADLINE:-} ]] || limit=(timeout "$(( HC_DEADLINE - SECONDS > 1 ? HC_DEADLINE - SECONDS : 1 ))")
  found=$(${limit[@]+"${limit[@]}"} python3 "${SCRIPT_DIR}/oci_halt_relay.py" answer "$VMID" \
    --check "$STARTUP_HEALTHCHECK" </dev/null 2>>"${OCI_LOG:-/dev/stderr}") || return 1
  [[ -n $found ]] || return 1
  oci_log "The application answers the check as: $found"
  STARTUP_HEALTHCHECK=$found
  prepare_startup_healthcheck
  HC_LEARN=0
}

# Any of the addresses answering means the application is up; HC_URL keeps the
# one that answered.
healthcheck_probe() {
  local url
  if [[ $HC_LEARN == 1 ]]; then
    healthcheck_learn || return 1
  fi
  for url in "${HC_URLS[@]}"; do
    if healthcheck_probe_url "$url"; then
      HC_URL=$url
      return 0
    fi
  done
  return 1
}

# What a new installation changes on the host, undone by its rollback once
# its container is gone: the directories it created, while they are empty,
# the access rules it added to existing ones and the ACL setting it turned on
# in ZFS datasets.
HOST_UNDO_DIR=""
CREATED_HOST_DIRECTORIES=()
ACL_SNAPSHOTS=()
ACL_SNAPSHOT_SOURCES=()
ZFS_ACL_SETTINGS=()

# $1: a host directory about to be created, with its missing parents.
note_created_directories() {
  local path=$1
  [[ -z ${PROXMENUX_OCI_TRANSACTION:-} ]] || return 0
  while [[ $path == /?* && ! -e $path && ! -L $path ]]; do
    CREATED_HOST_DIRECTORIES+=("$path")
    path=$(dirname -- "$path")
  done
  return 0
}

created_by_this_install() {
  local path
  for path in ${CREATED_HOST_DIRECTORIES[@]+"${CREATED_HOST_DIRECTORIES[@]}"}; do
    [[ ${path%/} == "${1%/}" ]] && return 0
  done
  return 1
}

# $1: an existing directory about to get the access rules of the application.
snapshot_access_rules() {
  local source=$1 snapshot
  [[ -z ${PROXMENUX_OCI_TRANSACTION:-} ]] || return 0
  created_by_this_install "$source" && return 0
  if [[ -z $HOST_UNDO_DIR ]]; then
    HOST_UNDO_DIR=$(mktemp -d "/var/tmp/proxmenux-oci-host-${VMID}.XXXXXX") || { HOST_UNDO_DIR=""; return 1; }
  fi
  snapshot="${HOST_UNDO_DIR}/acl-${#ACL_SNAPSHOTS[@]}.gz"
  # Owners stay out: a rollback puts back only the access rules, and only on
  # the files they were saved from.
  if getfacl -R -P -p -n -- "$source" 2>>"${OCI_LOG:-/dev/null}" \
      | python3 "${SCRIPT_DIR}/oci_acl_snapshot.py" save "$source" "$snapshot" 2>>"${OCI_LOG:-/dev/null}"; then
    ACL_SNAPSHOTS+=("$snapshot")
    ACL_SNAPSHOT_SOURCES+=("$source")
    return 0
  fi
  rm -f -- "$snapshot"
  return 1
}

# $1: a ZFS dataset whose ACL setting is about to be turned on.
note_zfs_acl_setting() {
  local property value source
  [[ -z ${PROXMENUX_OCI_TRANSACTION:-} ]] || return 0
  while IFS=$'\t' read -r property value source; do
    [[ -z $property ]] || ZFS_ACL_SETTINGS+=("$1"$'\t'"$property"$'\t'"$value"$'\t'"$source")
  done < <(zfs get -H -o property,value,source acltype,xattr "$1" 2>/dev/null)
  return 0
}

undo_host_changes() {
  local index dataset property value source path
  for (( index=${#ACL_SNAPSHOTS[@]}-1; index>=0; index-- )); do
    python3 "${SCRIPT_DIR}/oci_acl_snapshot.py" restore "${ACL_SNAPSHOT_SOURCES[index]}" \
      "${ACL_SNAPSHOTS[index]}" 2>>"${OCI_LOG:-/dev/null}" \
      || oci_log "Some access rules could not be put back from ${ACL_SNAPSHOTS[index]}"
  done
  for (( index=${#ZFS_ACL_SETTINGS[@]}-1; index>=0; index-- )); do
    IFS=$'\t' read -r dataset property value source <<<"${ZFS_ACL_SETTINGS[index]}"
    case "$source" in
      local) zfs set "${property}=${value}" "$dataset" ;;
      received) zfs inherit -S "$property" "$dataset" ;;
      *) zfs inherit "$property" "$dataset" ;;
    esac >>"${OCI_LOG:-/dev/null}" 2>&1 \
      || oci_log "The $property setting of the ZFS dataset $dataset could not be put back"
  done
  # Deepest first; a directory something was written to stays.
  while IFS= read -r path; do
    [[ -n $path && -d $path && ! -L $path ]] || continue
    if rmdir -- "$path" 2>/dev/null; then
      oci_log "Directory created by the installation removed: $path"
    else
      oci_log "Directory created by the installation kept, it is not empty: $path"
    fi
  done < <(printf '%s\n' ${CREATED_HOST_DIRECTORIES[@]+"${CREATED_HOST_DIRECTORIES[@]}"} | LC_ALL=C sort -r -u)
  ACL_SNAPSHOTS=()
  ACL_SNAPSHOT_SOURCES=()
  ZFS_ACL_SETTINGS=()
  CREATED_HOST_DIRECTORIES=()
}

discard_host_undo() {
  [[ -n $HOST_UNDO_DIR ]] || return 0
  if [[ $HOST_UNDO_DIR == "/var/tmp/proxmenux-oci-host-${VMID}."* && -d $HOST_UNDO_DIR && ! -L $HOST_UNDO_DIR ]]; then
    rm -rf -- "$HOST_UNDO_DIR"
  fi
  HOST_UNDO_DIR=""
}

# What a check of the kept container needs to finish the installation as
# this run would have: the inputs, the image and what the start learned.
save_resume_state() {
  (( ${READINESS_STAGE:-0} == 1 )) && [[ -n ${INSTANCE_ID:-} && -z ${PROXMENUX_OCI_TRANSACTION:-} ]] || return 1
  [[ $(jq -r '.stack_managed // false' "$DEPLOYMENT_FILE" 2>/dev/null) != true ]] || return 1
  local state
  state=$(jq -cn --arg installation_id "$INSTANCE_ID" --arg archive "${ARCHIVE_PATH:-}" \
    --arg digest "${DIGEST:-}" --arg created "${CREATED:-}" --arg image_version "${IMAGE_VERSION:-}" \
    --arg halt_relay "${HALT_RELAY_STATE:-}" --argjson credentials "${CREDENTIALS:-[]}" \
    --arg password_state "${PASSWORD_STATE:-}" --arg own_address "${OWN_ADDRESS:-}" \
    --arg console_log "${RUNTIME_CONSOLE_LOG:-}" \
    --argjson watchdog "$([[ ${PROXMENUX_OCI_WATCHDOG_REQUESTED:-0} == 1 ]] && echo true || echo false)" \
    '{installation_id:$installation_id, archive:$archive, digest:$digest, created:$created,
      image_version:$image_version, halt_relay:$halt_relay, credentials:$credentials,
      password_state:$password_state, own_address:$own_address, console_log:$console_log,
      watchdog:$watchdog, character_devices:$ARGS.positional}' \
    --args ${RESOLVED_CHARACTER_DEVICES[@]+"${RESOLVED_CHARACTER_DEVICES[@]}"}) || return 1
  printf '%s' "$state" | python3 "${SCRIPT_DIR}/oci_instances.py" --root "${INSTANCE_ROOT:-/usr/local/share/proxmenux/oci/instances}" \
    keep-resume "$VMID" --instance "$INSTANCE_ID" --template "$TEMPLATE_FILE" --deployment "$DEPLOYMENT_FILE" \
    >>"${OCI_LOG:-/dev/null}" 2>&1
}

# The inputs and the state the kept installation saved, read back.
resume_inputs() {
  local saved inputs
  INSTANCE_ID=$(jq -er '.installation_id' "$RESUME_STATE") || die "$(translate "The saved state of this installation cannot be read")"
  # Settings changed in Proxmox since it was kept stay as they are.
  RESUME_CHANGED=$(python3 "${SCRIPT_DIR}/oci_instances.py" --root "$INSTANCE_ROOT" resumable "$VMID" \
    --instance "$INSTANCE_ID" 2>>"${OCI_LOG:-/dev/null}") \
    || die "$(translate "This installation can no longer be checked again; its container was not modified.")"
  inputs=$(mktemp -d "/var/tmp/proxmenux-oci-inputs-${VMID}.XXXXXX") \
    || die "$(translate "Could not prepare canonical installation inputs")"
  CANONICAL_INPUT_DIR=$inputs
  cp -- "$TEMPLATE_FILE" "${CANONICAL_INPUT_DIR}/template.json"
  cp -- "$DEPLOYMENT_FILE" "${CANONICAL_INPUT_DIR}/deployment.json"
  TEMPLATE_FILE="${CANONICAL_INPUT_DIR}/template.json"
  DEPLOYMENT_FILE="${CANONICAL_INPUT_DIR}/deployment.json"
  ARCHIVE_PATH=$(jq -r '.archive' "$RESUME_STATE")
  DIGEST=$(jq -er '.digest' "$RESUME_STATE") || die "$(translate "The saved state of this installation cannot be read")"
  CREATED=$(jq -r '.created // empty' "$RESUME_STATE")
  IMAGE_VERSION=$(jq -r '.image_version // empty' "$RESUME_STATE")
  HALT_RELAY_STATE=$(jq -r '.halt_relay // empty' "$RESUME_STATE")
  CREDENTIALS=$(jq -c '.credentials // []' "$RESUME_STATE")
  PASSWORD_STATE=$(jq -r '.password_state // empty' "$RESUME_STATE")
  OWN_ADDRESS=$(jq -r '.own_address // empty' "$RESUME_STATE")
  RUNTIME_CONSOLE_LOG=$(jq -r '.console_log // empty' "$RESUME_STATE")
  # Kept for a check that fails again.
  PROXMENUX_OCI_WATCHDOG_REQUESTED=$([[ $(jq -r '.watchdog // false' "$RESUME_STATE") == true ]] && echo 1 || echo 0)
  RESOLVED_CHARACTER_DEVICES=()
  while IFS= read -r saved; do
    [[ -z $saved ]] || RESOLVED_CHARACTER_DEVICES+=("$saved")
  done < <(jq -r '.character_devices[]?' "$RESUME_STATE")
}

# The kept container, started again when it was stopped since, and its address.
resume_start() {
  pct config "$VMID" 2>/dev/null | grep -F "proxmenux-instance=${INSTANCE_ID}" >/dev/null \
    || die "$(translate "The container at this VMID is no longer this installation; it was not modified.")"
  [[ -z ${RESUME_CHANGED:-} ]] \
    || msg_info2 "$(translate "Settings changed in Proxmox while the installation was kept; they stay as they are, and the next update or Modify keeps them:") $RESUME_CHANGED"
  if ! container_is_running; then
    msg_info "$(translate "Starting the kept container...")"
    oci_quiet pct start "$VMID" || die "$(translate "The container could not be started:") CT $VMID"
  fi
  IP=""
  if [[ $START_AFTER == 1 ]]; then
    detect_container_ipv4 "$(translate "Container running")"
  fi
  if [[ -z $IP && -n $STATIC_IPV4 ]]; then
    IP=$STATIC_IPV4
  fi
}

cleanup_failed_install() {
  local status=$?
  # The rollback runs to its end: a second Ctrl-C, a closed terminal or a
  # front end that is gone must not cut it short.
  trap '' PIPE INT HUP TERM
  set +e
  stop_spinner
  stop_image_download
  cleanup_volume_seed_staging || true
  # A kept container saves its inputs to be checked again first.
  (( status != 0 && CT_CREATED == 1 && INSTALL_COMPLETE == 0 && PRESERVE_FAILED_CT == 1 )) \
    || cleanup_canonical_inputs || true
  [[ -z ${USER_DATABASES_ARCHIVE:-} ]] || rm -f "$USER_DATABASES_ARCHIVE" "${USER_DATABASES_ARCHIVE}.partial"
  if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]]; then
    # The transaction owns recovery. Destroying this CT could destroy reused data.
    cleanup_runtime_console_log || true
    return "$status"
  fi
  # A complete installation keeps its record whatever stops the run after it.
  if (( status != 0 && INSTALL_COMPLETE == 0 )) && [[ -n ${INSTANCE_ID:-} ]]; then
    # A container never created leaves the VMID to the guest that took it meanwhile.
    local failed_args=(--root "${INSTANCE_ROOT:-/usr/local/share/proxmenux/oci/instances}" failed "$VMID" --instance "$INSTANCE_ID")
    (( CT_CREATED == 1 )) || failed_args+=(--not-created)
    oci_quiet python3 "${SCRIPT_DIR}/oci_instances.py" "${failed_args[@]}" || true
  fi
  # A step may fail while the rootfs is mounted; the mount lock would block
  # both keeping the CT usable and destroying it.
  if (( status != 0 && CT_CREATED == 1 )); then
    pct unmount "$VMID" >/dev/null 2>&1 || true
  fi
  if (( status != 0 && CT_CREATED == 1 && INSTALL_COMPLETE == 0 && PRESERVE_FAILED_CT == 1 )); then
    oci_log "Container kept for inspection; console log: $RUNTIME_CONSOLE_LOG"
    msg_warn "$(translate "Container kept with its data; the installation was not validated:") CT $VMID · $(translate "Full log:") ${OCI_LOG:-$RUNTIME_CONSOLE_LOG}"
    [[ -z $RUNTIME_CONSOLE_LOG ]] || msg_info2 "$(translate "Console log:") $RUNTIME_CONSOLE_LOG"
    if save_resume_state; then
      msg_info2 "$(translate "To check whether the application answers now and finish the installation, select it in Manage installed OCI applications and choose Check again.")"
    fi
    cleanup_canonical_inputs || true
    msg_info2 "$(translate "To remove it, select it in Manage installed OCI applications and choose Remove.")"
    discard_host_undo
    return "$status"
  fi
  cleanup_runtime_console_log || true
  if (( status != 0 && CT_CREATED == 1 && INSTALL_COMPLETE == 0 )); then
    msg_info "$(translate "Rolling back the incomplete container") CT $VMID..."
    oci_quiet pct stop "$VMID" || true
    if oci_quiet pct destroy "$VMID" --purge 1 || oci_quiet pct destroy "$VMID"; then
      msg_ok "$(translate "Incomplete container removed:") CT $VMID"
    else
      msg_warn "$(translate "The container could not be removed automatically:") CT $VMID"
    fi
  fi
  # The include files belong to the CT: only remove them once it is gone. A
  # guest at the VMID that this run did not create is not this installation's.
  if (( status != 0 )) && ! { (( CT_CREATED == 1 )) && [[ -n ${VMID:-} ]] && pct config "$VMID" >/dev/null 2>&1; }; then
    [[ -z $SYSCTL_INCLUDE ]] || rm -f "$SYSCTL_INCLUDE"
    [[ -z $SECCOMP_PROFILE_FILE ]] || rm -f "$SECCOMP_PROFILE_FILE"
    # The udev rule of its USB devices would act on the next container given this VMID.
    if (( CT_CREATED == 1 )); then
      oci_quiet python3 "${SCRIPT_DIR}/oci_usb_passthrough.py" remove "$VMID" || true
    fi
    undo_host_changes
  fi
  discard_host_undo
  return "$status"
}

ensure_rootfs_directory() {
  local rootfs=$1 directory=$2 current parent i
  local -a missing=()
  [[ $directory == "$rootfs" || $directory == "$rootfs"/* ]] \
    || die "$(translate "The prepared directory escapes the rootfs:") $directory"
  current=$directory
  while [[ ! -e $current ]]; do
    missing+=("$current")
    current=$(dirname "$current")
  done
  [[ -d $current ]] || die "$(translate "The parent of the target is not a directory:") $current"
  for ((i = ${#missing[@]} - 1; i >= 0; i--)); do
    parent=$(dirname "${missing[$i]}")
    mkdir "${missing[$i]}"
    chown --reference="$parent" "${missing[$i]}"
    chmod 0755 "${missing[$i]}"
  done
}

is_reused_managed_mount() {
  local target=$1
  [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]] || return 1
  jq -e --arg path "$target" \
    '[.transaction_reuse_mounts[]? | select(.container_path == $path)] | length > 0' \
    "$DEPLOYMENT_FILE" >/dev/null
}

# A new volume an update fills with what the old container kept at its path
# in the rootfs: it is not filled from the image, and that content keeps its
# owners, as a reused volume does.
is_carried_volume() {
  local target=$1
  [[ -n ${PROXMENUX_OCI_TRANSACTION:-} && -n $target ]] || return 1
  jq -e --arg path "$target" \
    'any(.transaction_rootfs_carry.paths[]?; . == $path) and any(.mounts[]?; .container_path == $path)' \
    "$DEPLOYMENT_FILE" >/dev/null
}

# The host uid and gid of the previous application user, which the operation
# passes when that user changed.
previous_application_host_ids() {
  local previous uid gid
  previous=$(jq -r '.transaction_application_ids // [] | map(tostring) | join(" ")' "$DEPLOYMENT_FILE") || return 1
  read -r uid gid <<<"$previous"
  [[ $uid =~ ^[0-9]+$ && $gid =~ ^[0-9]+$ ]] || return 1
  [[ "$uid:$gid" != "$CONTAINER_PUID:$CONTAINER_PGID" ]] || return 1
  if [[ $UNPRIVILEGED_FLAG == 1 ]]; then
    uid=$((100000 + uid))
    gid=$((100000 + gid))
  fi
  echo "$uid $gid"
}

# Whether a path still has the owner the previous container gave its
# application user.
owned_by_previous_application_user() {
  local path=$1 uid gid
  read -r uid gid < <(previous_application_host_ids) || return 1
  [[ $(stat -c '%u:%g' -- "$path") == "$uid:$gid" ]]
}

# $1: a directory. The mount points below it, NUL-separated, as find patterns
# that match them literally. A bind mount of the same filesystem keeps its
# device, so -xdev alone does not stop at it.
mount_points_below() {
  local root=$1 mount_point
  while read -r _ _ _ _ mount_point _; do
    printf -v mount_point '%b' "${mount_point//\\/\\0}"
    [[ $mount_point == "$root"/* ]] || continue
    printf '%s\0' "$(sed 's/[][\\*?]/\\&/g' <<<"$mount_point")"
  done <"${MOUNTINFO:-/proc/self/mountinfo}"
}

# $1: volume path on the host; $2: its path in the container.
# What the previous application user still owns in the volume follows the new
# one. Other owners stay, links are changed and not followed, and other
# mounts below it are not entered.
follow_previous_application_user() {
  local root uid gid owners=0 groups=0 pattern
  local -a skip=()
  read -r uid gid < <(previous_application_host_ids) || return 1
  # A link on the way would lead out of the container.
  root=$(cd -P -- "$1" && pwd -P) || return 1
  if [[ $root != "$(cd -P -- "${1%"$2"}" && pwd -P)$2" ]]; then
    oci_log "Keeping the owner of the reused volume: $2 (its path is a link)"
    return 0
  fi
  while IFS= read -r -d '' pattern; do
    (( ${#skip[@]} )) && skip+=(-o)
    skip+=(-path "$pattern")
  done < <(mount_points_below "$root")
  (( ${#skip[@]} )) && skip=(\( "${skip[@]}" \) -prune -o)
  if [[ $uid != "$HOST_BIND_UID" ]]; then
    owners=$(find "$root" -xdev ${skip[@]+"${skip[@]}"} -uid "$uid" -exec chown -h -- "$HOST_BIND_UID" {} + -print0 \
      | tr -cd '\0' | wc -c) || return 1
  fi
  if [[ $gid != "$HOST_BIND_GID" ]]; then
    groups=$(find "$root" -xdev ${skip[@]+"${skip[@]}"} -gid "$gid" -exec chgrp -h -- "$HOST_BIND_GID" {} + -print0 \
      | tr -cd '\0' | wc -c) || return 1
  fi
  oci_log "The reused volume follows the new application user: $2 ($((owners)) owners, $((groups)) groups changed)"
}

cleanup_volume_seed_staging() {
  [[ -n ${VOLUME_SEED_STAGE_ROOT:-} ]] || return 0
  [[ $VOLUME_SEED_STAGE_ROOT == "/var/tmp/proxmenux-oci-seed-${VMID}."* && -d $VOLUME_SEED_STAGE_ROOT && ! -L $VOLUME_SEED_STAGE_ROOT ]] \
    || { oci_log "Refusing to remove an unexpected image-volume staging directory: ${VOLUME_SEED_STAGE_ROOT}"; return 1; }
  rm -rf -- "$VOLUME_SEED_STAGE_ROOT" || return 1
  VOLUME_SEED_STAGE_ROOT=""
}

capture_volume_seeds() {
  local seed_count=0 volume_count=0 rootfs="/var/lib/lxc/${VMID}/rootfs"
  local encoded item target source_path selected_mount_type mount_types source stage index=0 mounted=0 failed=0
  local -A declared_seeds=()

  seed_count=$(jq '.proxmox.installer_profile.volume_seeds? // [] | length' "$TEMPLATE_FILE")
  volume_count=$(jq '[.mounts[]? | select(.type == "managed-volume")] | length' "$DEPLOYMENT_FILE")
  (( seed_count > 0 || volume_count > 0 )) || return 0

  mount_ct_rootfs
  mounted=1
  VOLUME_SEED_STAGE_ROOT=$(mktemp -d "/var/tmp/proxmenux-oci-seed-${VMID}.XXXXXX") || failed=1
  while (( failed == 0 )) && IFS= read -r encoded; do
    [[ -n $encoded ]] || continue
    item=$(printf '%s' "$encoded" | base64 -d)
    target=$(jq -er '.container_path' <<<"$item")
    declared_seeds[$target]=1
    source_path=$(jq -er '.source_path' <<<"$item")
    mount_types=$(jq -c '.mount_types // ["managed-volume"]' <<<"$item")
    selected_mount_type=$(jq -r --arg target "$target" \
      '[.mounts[]? | select(.container_path == $target) | .type] | first // empty' \
      "$DEPLOYMENT_FILE")
    [[ $target == /* && $target != *[[:space:]]* && $target != *","* ]] \
      || { oci_log "Invalid volume seed target: $target"; failed=1; break; }
    [[ $source_path == /* && $source_path != *[[:space:]]* && $source_path != *","* ]] \
      || { oci_log "Invalid image volume seed source: $source_path"; failed=1; break; }
    jq -e --arg type "$selected_mount_type" '
      type == "array" and length > 0
      and all(.[]; . == "managed-volume" or . == "host-bind")
      and index($type) != null' <<<"$mount_types" >/dev/null \
      || { oci_log "Skipping image volume seed for $target: the selected mount type is not allowed"; continue; }
    if [[ $selected_mount_type != managed-volume && $selected_mount_type != host-bind ]]; then
      oci_log "Skipping image volume seed for $target: unsupported mount type ${selected_mount_type:-none}"
      continue
    fi
    if [[ $selected_mount_type == managed-volume ]] && is_reused_managed_mount "$target"; then
      oci_log "Keeping the reused persistent disk without seeding it: $target"
      continue
    fi
    if is_carried_volume "$target"; then
      oci_log "Filling the new volume with the data of the previous container: $target"
      continue
    fi
    [[ ! -L "${rootfs}${source_path}" ]] \
      || { oci_log "The image volume seed source must not be a link: $source_path"; failed=1; break; }
    source=$(readlink -e -- "${rootfs}${source_path}") \
      || { oci_log "The image volume seed source does not exist: $source_path"; failed=1; break; }
    [[ $source == "${rootfs}"/* && -d $source ]] \
      || { oci_log "The image volume seed source escapes the rootfs or is not a directory: $source_path"; failed=1; break; }
    stage="${VOLUME_SEED_STAGE_ROOT}/${index}"
    install -d -m 0700 "$stage" && cp -a -- "${source}/." "${stage}/" || { failed=1; break; }
    VOLUME_SEED_TARGETS+=("$target")
    VOLUME_SEED_STAGES+=("$stage")
    VOLUME_SEED_MOUNT_TYPES+=("$selected_mount_type")
    index=$((index + 1))
  done < <(jq -r '.proxmox.installer_profile.volume_seeds[]? | @base64' "$TEMPLATE_FILE")

  # Docker fills a new volume with what the image has at that path, with its
  # owner and permissions. Every new container volume gets the same here, so
  # an image that runs as a user of its own finds its data directory its own.
  while (( failed == 0 )) && IFS= read -r target; do
    [[ -n $target && -z ${declared_seeds[$target]:-} ]] || continue
    [[ $target == /* && $target != *[[:space:]]* && $target != *","* ]] || continue
    is_reused_managed_mount "$target" && continue
    is_carried_volume "$target" && continue
    [[ -d "${rootfs}${target}" && ! -L "${rootfs}${target}" ]] || continue
    source=$(readlink -e -- "${rootfs}${target}") || continue
    [[ $source == "${rootfs}"/* ]] || continue
    stage="${VOLUME_SEED_STAGE_ROOT}/${index}"
    install -d -m 0700 "$stage" && cp -a -- "${source}/." "${stage}/" || { failed=1; break; }
    VOLUME_SEED_TARGETS+=("$target")
    VOLUME_SEED_STAGES+=("$stage")
    VOLUME_SEED_MOUNT_TYPES+=("managed-volume")
    index=$((index + 1))
  done < <(jq -r '.mounts[]? | select(.type == "managed-volume") | .container_path' "$DEPLOYMENT_FILE")

  if (( failed == 0 )); then
    # Data seeds were captured first; prepare the raw image even when the
    # transaction will reuse a persistent disk and therefore skipped seeding.
    # The helper changes nothing when it refuses a path (a link, another
    # filesystem); the image then installs as it did before.
    oci_quiet python3 "$SCRIPT_DIR/oci_image_mountpoints.py" "$rootfs" "$DEPLOYMENT_FILE" \
      || oci_log "Image defaults left in place: a volume mountpoint of the image is not a plain directory"
  fi
  if (( mounted == 1 )); then
    oci_quiet pct unmount "$VMID" || failed=1
  fi
  if (( failed != 0 )); then
    oci_log "Could not capture the image data for a persistent volume"
    die "$(translate "Could not apply the installer profile")"
  fi
  if (( ${#VOLUME_SEED_TARGETS[@]} == 0 )); then
    cleanup_volume_seed_staging || die "$(translate "Could not apply the installer profile")"
  fi
}

apply_volume_seeds() {
  local rootfs="/var/lib/lxc/${VMID}/rootfs" index target stage mount_type destination existing failed=0
  (( ${#VOLUME_SEED_TARGETS[@]} > 0 )) || return 0

  for index in "${!VOLUME_SEED_TARGETS[@]}"; do
    target=${VOLUME_SEED_TARGETS[$index]}
    stage=${VOLUME_SEED_STAGES[$index]}
    mount_type=${VOLUME_SEED_MOUNT_TYPES[$index]}
    [[ -d $stage && ! -L $stage ]] \
      || { oci_log "The prepared image data is not available for the persistent volume: $target"; failed=1; break; }
    [[ ! -L "${rootfs}${target}" ]] \
      || { oci_log "The persistent volume target must not be a link: $target"; failed=1; break; }
    destination=$(readlink -e -- "${rootfs}${target}") \
      || { oci_log "The persistent volume target does not exist: $target"; failed=1; break; }
    [[ $destination == "${rootfs}"/* && -d $destination ]] \
      || { oci_log "The persistent volume target escapes the rootfs or is not a directory: $target"; failed=1; break; }
    existing=$(find "$destination" -mindepth 1 -maxdepth 1 ! -name lost+found -print -quit)
    if [[ -n $existing ]]; then
      if [[ $mount_type == host-bind ]]; then
        oci_log "Keeping existing host data without seeding it: $target"
        rm -rf -- "$stage" || { failed=1; break; }
        continue
      fi
      oci_log "Refusing to seed a persistent volume that already contains data: $target"
      failed=1
      break
    fi
    cp -a -- "${stage}/." "${destination}/" \
      || { oci_log "Could not seed the persistent volume from the image: $target"; failed=1; break; }
    rm -rf -- "$stage" \
      || { oci_log "Could not remove the temporary image data: $target"; failed=1; break; }
    VOLUME_SEEDED_NOW+=("$target")
    oci_log "Image data copied into the new persistent volume: $target"
  done
  cleanup_volume_seed_staging || { oci_log "Could not remove the temporary image-volume staging directory"; failed=1; }
  (( failed == 0 ))
}

# Whether a path sits in a volume that has just been filled from the image.
# What is there is the copy the image ships, not a file the user kept.
filled_from_the_image() {
  local path=$1 target
  for target in "${VOLUME_SEEDED_NOW[@]}"; do
    [[ $path == "$target"/* ]] && return 0
  done
  return 1
}

# $1: the mounted rootfs, $2: the path of a generated file inside the container,
# $3: its host path, $4: the host uid:gid of the file. The folders the file
# needs belong to its owner: `install -D` gives them to the root of the host,
# which an unprivileged container sees as nobody and cannot write to. Those
# an earlier installation left like that in a managed volume are corrected.
prepare_generated_parents() {
  local rootfs=$1 path=$2 directory=${3%/*} owner=$4 volume
  local -a missing=()
  while [[ $directory != "$rootfs" && $directory == /*/* && ! -e $directory ]]; do
    missing=("$directory" ${missing[@]+"${missing[@]}"})
    directory=${directory%/*}
  done
  if (( ${#missing[@]} > 0 )); then
    install -d -m 0755 -- "${missing[@]}" && chown -- "$owner" "${missing[@]}"
    return
  fi
  [[ $HOST_ROOT_UID != 0 && $directory == "$rootfs${path%/*}" ]] || return 0
  volume=$(jq -r --arg path "$path" '
    [.mounts[]? | select(.container_path as $mount | $path | startswith($mount + "/"))]
    | sort_by(.container_path | length) | last
    | select(.type == "managed-volume" and (.idmap | not) and (.read_only | not)) | .container_path // empty' \
    "$DEPLOYMENT_FILE") || return 1
  [[ -n $volume ]] || return 0
  path=${path%/*}
  while [[ $path == "$volume"/* && $directory == "$rootfs"/* ]]; do
    if [[ ! -L $directory && $(stat -c '%u:%g' -- "$directory") == 0:0 ]]; then
      chown -- "$owner" "$directory" || return 1
      oci_log "The folder of the generated file belongs to its owner again: $path"
    fi
    path=${path%/*}
    directory=${directory%/*}
  done
}

prepare_file_mount_target() {
  local requested_target=$1
  local rootfs="/var/lib/lxc/${VMID}/rootfs"
  local requested_parent resolved_parent target_path
  local failed=0

  mount_ct_rootfs
  requested_parent=$(dirname "$requested_target")
  resolved_parent=$(readlink -m "${rootfs}${requested_parent}")
  if [[ $resolved_parent != "$rootfs" && $resolved_parent != "$rootfs"/* ]]; then
    oci_quiet pct unmount "$VMID" || true
    die "$(translate "The bind mount target escapes the rootfs:") $requested_target"
  fi
  target_path="${resolved_parent}/$(basename "$requested_target")"
  PREPARED_FILE_TARGET="/${target_path#"${rootfs}/"}"
  ensure_rootfs_directory "$rootfs" "$(dirname "$target_path")"
  if [[ -L $target_path ]]; then
    rm -f "$target_path" || failed=1
  elif [[ -e $target_path && ! -f $target_path ]]; then
    oci_log "The file bind mount target cannot be replaced: $requested_target"
    failed=1
  fi
  if (( failed == 0 )) && [[ ! -e $target_path ]]; then
    : >"$target_path" || failed=1
    chown --reference="$(dirname "$target_path")" "$target_path" || failed=1
    chmod 0644 "$target_path" || failed=1
  fi
  oci_quiet pct unmount "$VMID" || failed=1
  (( failed == 0 )) \
    || die "$(translate "Could not prepare the file bind mount target:") $requested_target"
}

run_pre_start_repair() {
  local repair_json=$1
  local repair_id check_type python_path module check_package minimum_version
  local repair_type package index_url target_version break_system_packages no_dependencies
  local rootfs="/var/lib/lxc/${VMID}/rootfs"
  local check_passed=0 failed=0 repaired=0
  local -a pip_args

  repair_id=$(jq -er '.id' <<<"$repair_json")
  if ! jq -e --arg architecture "$ARCH" '.architectures | index($architecture) != null' \
    <<<"$repair_json" >/dev/null; then
    oci_log "Skipping repair $repair_id for architecture $ARCH"
    return 0
  fi
  check_type=$(jq -er '.check.type' <<<"$repair_json")
  python_path=$(jq -er '.check.python_path' <<<"$repair_json")
  repair_type=$(jq -er '.repair.type' <<<"$repair_json")
  package=$(jq -er '.repair.package' <<<"$repair_json")
  index_url=$(jq -er '.repair.index' <<<"$repair_json")
  break_system_packages=$(jq -r '.repair.break_system_packages // false' <<<"$repair_json")
  no_dependencies=$(jq -r '.repair.no_dependencies // false' <<<"$repair_json")
  [[ $python_path == /* && $python_path != *[[:space:]]* ]] \
    || die "$(translate "Invalid Python path in the repair:") $repair_id"
  [[ $package =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "$(translate "Invalid Python package:") $package"
  [[ $index_url == https://* && $index_url != *[[:space:]]* ]] \
    || die "$(translate "Invalid Python index:") $index_url"
  [[ $break_system_packages == true && $no_dependencies == true ]] \
    || die "$(translate "The repair must preserve the image dependencies:") $repair_id"

  case "$check_type" in
    python-import)
      module=$(jq -er '.check.module' <<<"$repair_json")
      [[ $module =~ ^[A-Za-z_][A-Za-z0-9_.]*$ ]] || die "$(translate "Invalid Python module:") $module"
      ;;
    python-package-minimum-version)
      check_package=$(jq -er '.check.package' <<<"$repair_json")
      minimum_version=$(jq -er '.check.minimum_version' <<<"$repair_json")
      [[ $check_package =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] \
        || die "$(translate "Invalid check package:") $check_package"
      [[ $minimum_version =~ ^[0-9]+([.][0-9]+)*$ ]] \
        || die "$(translate "Invalid minimum version:") $minimum_version"
      ;;
    *) die "$(translate "Unsupported pre-start check:") $check_type" ;;
  esac

  case "$repair_type" in
    pip-reinstall-installed-version) ;;
    pip-install-exact-version)
      target_version=$(jq -er '.repair.version' <<<"$repair_json")
      [[ $target_version =~ ^[A-Za-z0-9][A-Za-z0-9.+_-]*$ ]] \
        || die "$(translate "Invalid repair version:") $target_version"
      ;;
    *) die "$(translate "Unsupported pre-start repair:") $repair_type" ;;
  esac

  mount_ct_rootfs
  msg_info "$(translate "Checking the image compatibility:") $repair_id..."
  case "$check_type" in
    python-import)
      chroot "$rootfs" "$python_path" -c "import ${module}" >/dev/null 2>&1 \
        && check_passed=1
      ;;
    python-package-minimum-version)
      chroot "$rootfs" "$python_path" -c \
        'from importlib.metadata import version; from packaging.version import Version; import sys; sys.exit(0 if Version(version(sys.argv[1])) >= Version(sys.argv[2]) else 1)' \
        "$check_package" "$minimum_version" >/dev/null 2>&1 && check_passed=1
      ;;
  esac

  if (( check_passed == 1 )); then
    oci_log "Compatibility check passed for $repair_id; no changes applied"
  else
    if [[ $repair_type == pip-reinstall-installed-version ]]; then
      target_version=$(chroot "$rootfs" "$python_path" -c \
        'import importlib.metadata,sys; print(importlib.metadata.version(sys.argv[1]))' \
        "$package" 2>/dev/null) || failed=1
      if (( failed == 0 )) && [[ ! $target_version =~ ^[A-Za-z0-9][A-Za-z0-9.+_-]*$ ]]; then
        oci_log "Invalid package version for $package: $target_version"
        failed=1
      fi
    fi
    if (( failed == 0 )); then
      oci_log "Compatibility check failed; installing ${package}==${target_version} without changing dependencies"
      pip_args=(--disable-pip-version-check --no-cache-dir --force-reinstall)
      [[ $break_system_packages == true ]] && pip_args+=(--break-system-packages)
      [[ $no_dependencies == true ]] && pip_args+=(--no-deps)
      oci_quiet chroot "$rootfs" "$python_path" -m pip install "${pip_args[@]}" \
        --index-url "$index_url" "${package}==${target_version}" || failed=1
    fi
    if (( failed == 0 )); then
      check_passed=0
      case "$check_type" in
        python-import)
          chroot "$rootfs" "$python_path" -c "import ${module}" >/dev/null 2>&1 \
            && check_passed=1
          ;;
        python-package-minimum-version)
          chroot "$rootfs" "$python_path" -c \
            'from importlib.metadata import version; from packaging.version import Version; import sys; sys.exit(0 if Version(version(sys.argv[1])) >= Version(sys.argv[2]) else 1)' \
            "$check_package" "$minimum_version" >/dev/null 2>&1 && check_passed=1
          ;;
      esac
      (( check_passed == 1 )) || failed=1
      repaired=1
    fi
  fi
  oci_quiet pct unmount "$VMID" || failed=1
  (( failed == 0 )) || die "$(translate "Could not apply the pre-start repair:") $repair_id"
  if (( repaired == 1 )); then
    msg_ok "$(translate "Image compatibility restored:") ${package}==${target_version}"
  else
    msg_ok "$(translate "Image compatibility verified:") $repair_id"
  fi
}

apply_post_start_configuration() {
  local configuration=$1 type configuration_id timeout required path found=0 elapsed=0 started
  local rootfs="/var/lib/lxc/${VMID}/rootfs" mounted=0 failed=0
  configuration_id=$(jq -er '.id' <<<"$configuration")
  type=$(jq -er '.type' <<<"$configuration")
  timeout=$(jq -r '.timeout_seconds // 120' <<<"$configuration")
  required=$(jq -r '.required // true' <<<"$configuration")
  [[ $timeout =~ ^[0-9]+$ && $timeout -gt 0 ]] \
    || die "$(translate "Invalid post-start timeout in the configuration:") $configuration_id"

  case "$type" in
    jellyfin-encoding-xml)
      msg_info "$(translate "Waiting for the initial Jellyfin configuration...")"
      started=$SECONDS
      while (( elapsed < timeout )); do
        while IFS= read -r path; do
          [[ $path == /* && $path != *[[:space:]]* ]] \
            || die "$(translate "Invalid Jellyfin path:") $path"
          if pct exec "$VMID" -- test -f "$path" >/dev/null 2>&1; then
            found=1
            break
          fi
        done < <(jq -r '.candidate_paths[]?' <<<"$configuration")
        (( found == 1 )) && break
        sleep 2
        elapsed=$((SECONDS - started))
        msg_progress "$(translate "Waiting for the initial Jellyfin configuration...") ${elapsed}/${timeout} s"
      done
      if (( found == 0 )); then
        if [[ $required == true ]]; then
          die "$(translate "Jellyfin did not create encoding.xml before the timeout")"
        fi
        msg_warn "$(translate "Skipped because Jellyfin did not create encoding.xml:") $configuration_id"
        return 0
      fi

      msg_info "$(translate "Applying the Jellyfin configuration:") $configuration_id..."
      oci_quiet python3 "${SCRIPT_DIR}/oci_halt_relay.py" stop "$VMID" --timeout "$SHUTDOWN_TIMEOUT" \
        || die "$(translate "The container did not stop to update its persistent configuration:") CT $VMID"
      [[ $(pct status "$VMID" 2>/dev/null || true) == "status: stopped" ]] \
        || die "$(translate "The container did not stop to update its persistent configuration:") CT $VMID"
      mount_ct_rootfs
      mounted=1
      oci_quiet python3 "$JELLYFIN_CONFIGURATOR" "$rootfs" "$configuration" || failed=1
      oci_quiet pct unmount "$VMID" || failed=1
      mounted=0
      if (( failed != 0 )); then
        (( mounted == 0 )) || pct unmount "$VMID" >/dev/null 2>&1 || true
        die "$(translate "Could not apply the Jellyfin configuration:") $configuration_id"
      fi
      oci_quiet pct start "$VMID" || die "$(translate "The container could not be started:") CT $VMID"
      msg_ok "$(translate "Jellyfin configuration applied:") $configuration_id"
      ;;
    *) die "$(translate "Unsupported post-start configuration:") $type" ;;
  esac
}

# The first address of the container on an interface Proxmox gave it. A
# container that runs Docker inside also lists the ones of its inner bridges.
# Fails when the interfaces cannot be read, so the caller takes what is listed.
own_ipv4() {
  local name listed found own="" looked=0
  listed=$(lxc-info -n "$VMID" -iH 2>/dev/null | grep -E '^[0-9]+\.') || return 1
  for name in $(pct config "$VMID" 2>/dev/null | sed -n 's/^net[0-9]*: .*name=\([A-Za-z0-9_.-]*\).*/\1/p'); do
    found=$(lxc-attach -n "$VMID" -s NETWORK -- ip -4 -o addr show dev "$name" scope global 2>/dev/null) || continue
    looked=1
    own+=$(sed -n 's/.* inet \([0-9.]*\)\/.*/\1/p' <<<"$found")$'\n'
  done
  (( looked == 1 )) || return 1
  grep -m1 -Fx -f <(sed '/^$/d' <<<"$own") <<<"$listed" || true
}

# $1: the error. The last console messages go to the log first.
die_container_stopped() {
  oci_log "The container stopped during its first start. Last console messages:"
  [[ -s ${RUNTIME_CONSOLE_LOG:-} ]] && tr -d '\r' <"$RUNTIME_CONSOLE_LOG" | tail -n 100 >>"${OCI_LOG:-/dev/stderr}"
  oci_uncaught_output "$VMID"
  die "$1"
}

# The checks of the first start, run again when the application is restarted
# behind its init. Each returns 1 with READY_ERROR set, READY_STOPPED=1 when
# the container stopped and READY_TIMED_OUT=1 when the application did not
# answer in time.
READY_ERROR=""
READY_STOPPED=0
READY_TIMED_OUT=0
ready_failed() {
  if (( READY_STOPPED == 1 )); then
    die_container_stopped "$READY_ERROR"
  fi
  # Still running when its check ran out of time, the application may only be
  # slow: its container is kept for the user, not destroyed. A stack rolls
  # back its own containers.
  if (( READY_TIMED_OUT == 1 )) && [[ $(jq -r '.stack_managed // false' "$DEPLOYMENT_FILE") != true ]] \
      && container_is_running; then
    PRESERVE_FAILED_CT=1
  fi
  die "$READY_ERROR"
}

first_start_steady() {
  local attempt
  READY_TIMED_OUT=0
  for attempt in 0 1 2 3 4 5; do
    (( attempt == 0 )) || sleep 1
    if ! container_is_running; then
      READY_STOPPED=1
      READY_ERROR="$(translate "The application stopped during its first start:") CT $VMID"
      return 1
    fi
  done
}

startup_healthcheck() {
  local started=$SECONDS
  READY_TIMED_OUT=0
  HC_OK=0
  HC_ELAPSED=0
  HC_STABLE_ELAPSED=0
  HC_STABLE_SINCE=""
  HC_DEADLINE=$((started + HC_TIMEOUT))
  oci_log "Waiting for the service: $HC_URL"
  msg_info "$(translate "Waiting for the application to respond...")"
  while (( HC_ELAPSED < HC_TIMEOUT )); do
    if ! container_is_running; then
      HC_DEADLINE=""
      READY_STOPPED=1
      READY_ERROR="$(translate "The container stopped before the application responded:") CT $VMID"
      return 1
    fi
    if healthcheck_probe; then
      if (( HC_STABILITY == 0 )); then
        HC_OK=1
        break
      fi
      HC_NOW=$SECONDS
      [[ -n $HC_STABLE_SINCE ]] || HC_STABLE_SINCE=$HC_NOW
      HC_STABLE_ELAPSED=$((HC_NOW - HC_STABLE_SINCE))
      if (( HC_STABLE_ELAPSED >= HC_STABILITY )); then
        HC_OK=1
        break
      fi
    else
      HC_STABLE_ELAPSED=0
      HC_STABLE_SINCE=""
    fi
    HC_ELAPSED=$((SECONDS - started))
    (( HC_ELAPSED < HC_TIMEOUT )) || break
    sleep $(( HC_TIMEOUT - HC_ELAPSED < 2 ? HC_TIMEOUT - HC_ELAPSED : 2 ))
    HC_ELAPSED=$((SECONDS - started))
    if (( HC_STABLE_ELAPSED > 0 )); then
      msg_progress "$(translate "Application responding; checking its stability...") ${HC_STABLE_ELAPSED}/${HC_STABILITY} s"
    else
      msg_progress "$(translate "Waiting for the application to respond...") ${HC_ELAPSED}/${HC_TIMEOUT} s"
    fi
  done
  HC_DEADLINE=""
  if [[ $HC_OK != 1 ]]; then
    oci_log "The service did not pass the healthcheck. Last console messages:"
    [[ -s $RUNTIME_CONSOLE_LOG ]] && tr -d '\r' <"$RUNTIME_CONSOLE_LOG" | tail -n 100 >>"${OCI_LOG:-/dev/stderr}"
    oci_uncaught_output "$VMID"
    READY_STOPPED=0
    READY_TIMED_OUT=1
    READY_ERROR="$(translate "The application did not respond in time:") $HC_URL"
    return 1
  fi
}

# The check in STARTUP_HEALTHCHECK, asked on the address of the container.
prepare_startup_healthcheck() {
  require_command curl
  HC_SCHEME=$(jq -er '.scheme' <<<"$STARTUP_HEALTHCHECK")
  HC_PORT=$(jq -er '.port' <<<"$STARTUP_HEALTHCHECK")
  HC_PATH=$(jq -er '.path' <<<"$STARTUP_HEALTHCHECK")
  HC_TIMEOUT=$(jq -er '.timeout_seconds' <<<"$STARTUP_HEALTHCHECK")
  HC_REQUEST_TIMEOUT=$(jq -r '.request_timeout_seconds // 5' <<<"$STARTUP_HEALTHCHECK")
  HC_STABILITY=$(jq -r '.stability_seconds // 0' <<<"$STARTUP_HEALTHCHECK")
  HC_VERIFY_TLS=$(jq -r '.verify_tls // false' <<<"$STARTUP_HEALTHCHECK")
  [[ $HC_SCHEME == http || $HC_SCHEME == https ]] || die "$(translate "Invalid healthcheck scheme")"
  [[ $HC_PORT =~ ^[0-9]+$ && $HC_PORT -ge 1 && $HC_PORT -le 65535 ]] \
    || die "$(translate "Invalid healthcheck port")"
  [[ $HC_PATH == /* && $HC_PATH != *[[:space:]]* ]] || die "$(translate "Invalid healthcheck path")"
  [[ $HC_TIMEOUT =~ ^[0-9]+$ && $HC_TIMEOUT -gt 0 ]] || die "$(translate "Invalid healthcheck timeout")"
  [[ $HC_REQUEST_TIMEOUT =~ ^[0-9]+$ && $HC_REQUEST_TIMEOUT -gt 0 ]] \
    || die "$(translate "Invalid healthcheck request timeout")"
  [[ $HC_STABILITY =~ ^[0-9]+$ ]] || die "$(translate "Invalid healthcheck stability period")"
  (( HC_STABILITY < HC_TIMEOUT )) \
    || die "$(translate "The stability period must be shorter than the healthcheck timeout")"
  # Without a usable address, the check asks the loopback of the container
  # from inside its network. Only the check uses it: the notes and the result
  # keep the address of the container.
  HC_HOST=$IP
  if [[ ! $IP =~ ^[0-9]+(\.[0-9]+){3}$ ]] && grep -Eq '^net[0-9]+:' "/etc/pve/lxc/${VMID}.conf" 2>/dev/null \
      && [[ $(lxc-info -n "$VMID" -pH 2>/dev/null) =~ ^[0-9]+$ ]]; then
    HC_HOST=127.0.0.1
  fi
  [[ -n $HC_HOST ]] || die "$(translate "The healthcheck cannot run without an IP address")"
  HC_URL=$(healthcheck_url "$HC_PORT")
  HC_URLS=("$HC_URL")
  while IFS= read -r HC_ALT_PORT; do
    [[ $HC_ALT_PORT =~ ^[0-9]+$ && $HC_ALT_PORT -ge 1 && $HC_ALT_PORT -le 65535 ]] \
      || die "$(translate "Invalid healthcheck port")"
    HC_URLS+=("$(healthcheck_url "$HC_ALT_PORT")")
  done < <(jq -r '.alternative_ports[]? | tostring' <<<"$STARTUP_HEALTHCHECK")
  HC_ANY_STATUS=$(jq -r '.accept_any_status // false' <<<"$STARTUP_HEALTHCHECK")
  HC_ACCEPT_NON_HTTP=$(jq -r '.accept_non_http // false' <<<"$STARTUP_HEALTHCHECK")
  if [[ $HC_ANY_STATUS == true ]]; then
    CURL_ARGS=(-sS --noproxy '*' -o /dev/null -w '%{http_code}' --max-time "$HC_REQUEST_TIMEOUT")
  else
    CURL_ARGS=(-fsS --noproxy '*' -o /dev/null --max-time "$HC_REQUEST_TIMEOUT")
  fi
  [[ $HC_VERIFY_TLS == true ]] || CURL_ARGS+=(-k)
}

prepare_running_check() {
  RC_STABILITY=$(jq -r '.stability_seconds // 20' <<<"$STARTUP_HEALTHCHECK")
  [[ $RC_STABILITY =~ ^[0-9]+$ && $RC_STABILITY -le 600 ]] || die "$(translate "Invalid healthcheck stability period")"
}

running_check() {
  local deadline left
  READY_TIMED_OUT=0
  msg_info "$(translate "Checking that the container keeps running...")"
  deadline=$((SECONDS + RC_STABILITY))
  # Check again after the last sleep, even for an odd or zero interval.
  while :; do
    if ! container_is_running; then
      oci_log "The container stopped after starting. Last console messages:"
      [[ -s $RUNTIME_CONSOLE_LOG ]] && tr -d '\r' <"$RUNTIME_CONSOLE_LOG" | tail -n 100 >>"${OCI_LOG:-/dev/stderr}"
      oci_uncaught_output "$VMID"
      READY_STOPPED=0
      READY_ERROR="$(translate "The container stopped after starting:") CT $VMID"
      return 1
    fi
    left=$((deadline - SECONDS))
    (( left > 0 )) || return 0
    sleep "$((left < 2 ? left : 2))"
  done
}

# A first start behind the stop signal init that does not come up goes back
# to the own start command of the application, and the checks passed so far
# are run again.
READY_PASSED=()
halt_relay_fallback() {
  HALT_RELAY_STATE=fallback
  msg_info "$(translate "Restarting container...")"
  oci_quiet python3 "${SCRIPT_DIR}/oci_halt_relay.py" switch "$VMID" --unwrap --timeout "$SHUTDOWN_TIMEOUT" \
    || die "$(translate "The container could not be started:") CT $VMID"
}

ready_step() {
  if "$1"; then
    READY_PASSED+=("$1")
    return 0
  fi
  halt_relay_retry "$1"
}

ready_passed() {
  [[ " ${READY_PASSED[*]-} " == *" $1 "* ]]
}

# $@: the failed check, if any, to run after those passed so far.
halt_relay_retry() {
  local step
  [[ $HALT_RELAY_STATE == wrapped ]] || ready_failed
  oci_log "The application did not come up behind the init: $READY_ERROR"
  halt_relay_fallback
  for step in ${READY_PASSED[@]+"${READY_PASSED[@]}"} "$@"; do
    "$step" || ready_failed
  done
  (( $# == 0 )) || READY_PASSED+=("$@")
}

wait_until_ready() {
  READY_ERROR=""
  READY_STOPPED=0
  if [[ $HAS_STARTUP_HEALTHCHECK == 1 ]]; then
    startup_healthcheck || return 1
    msg_ok "$(translate "Application responding:") $HC_URL"
  else
    first_start_steady || return 1
  fi
  if [[ $HAS_RUNNING_CHECK == 1 ]]; then
    running_check || return 1
    msg_ok "$(translate "Container running steadily")"
  fi
}

# $1: optional result label shown before the address.
detect_container_ipv4() {
  local addresses label=${1:-} started paused
  if [[ -n ${HOST_MONITOR:-} ]]; then
    IP=$HOST_MONITOR_IP
    msg_ok "${label:+$label · }$(translate "IP address:") $IP"
    return 0
  fi
  IP=""
  started=$SECONDS
  while :; do
    if ! container_is_running; then
      READY_STOPPED=1
      READY_ERROR="$(translate "The application stopped during its first start:") CT $VMID"
      paused=$SECONDS
      halt_relay_retry
      started=$((started + SECONDS - paused))
    fi
    if ! IP=$(own_ipv4); then
      IP=$(lxc-info -n "$VMID" -iH 2>/dev/null | grep -m1 -E '^[0-9]+\.' || true)
      if [[ -z $IP ]]; then
        addresses=$(pct exec "$VMID" -- hostname -I 2>/dev/null || true)
        IP=$(tr ' ' '\n' <<<"$addresses" | grep -m1 -E '^[0-9]+\.' || true)
      fi
    fi
    [[ -n $IP ]] && break
    (( SECONDS - started < 30 )) || break
    sleep 2
    msg_progress "$(translate "Waiting for the network address...") $((SECONDS - started))/30 s"
  done
  if [[ -n $IP ]]; then
    msg_ok "${label:+$label · }$(translate "IP address:") $IP"
  else
    [[ -z $label ]] || msg_ok "$label"
    msg_warn "$(translate "No IPv4 address was detected after 30 seconds.")"
  fi
}

trap cleanup_failed_install EXIT
# A signal ends the run with its own status, so the rollback above sees a
# failure instead of the status of the last command.
trap 'exit 130' INT
trap 'exit 129' HUP
trap 'exit 143' TERM

# A credential the image prints on its boot console, captured with the regular
# expression of the template (one capture group, the last match wins).
capture_console_credential() {
  local logfile=$1 pattern=$2 timeout=$3
  local elapsed=0 password="" started=$SECONDS
  while (( elapsed < timeout )); do
    if [[ -s $logfile ]]; then
      password=$(tr -d '\r' <"$logfile" | python3 -c 'import re, sys
matches = re.findall(sys.argv[1], sys.stdin.read())
print(matches[-1] if matches else "")' "$pattern")
      [[ -n $password ]] && break
    fi
    sleep 1
    elapsed=$((SECONDS - started))
    msg_progress "$(translate "Waiting for the temporary password...") ${elapsed}/${timeout} s" >&2
  done
  printf '%s' "$password"
}

# A credential that the application writes into a file of its own container.
capture_container_file_credential() {
  local vmid=$1 path=$2 pattern=$3 timeout=$4
  local elapsed=0 content="" value="" started=$SECONDS
  while (( elapsed < timeout )); do
    content=$(pct exec "$vmid" -- cat "$path" 2>/dev/null) || content=""
    if [[ -n $content ]]; then
      if [[ -n $pattern ]]; then
        value=$(printf '%s' "$content" | python3 -c 'import re, sys
match = re.search(sys.argv[1], sys.stdin.read(), re.M)
print(match.group(1) if match else "")' "$pattern")
      else
        value=$(head -n 1 <<<"$content")
      fi
      value=$(tr -d '\r\n' <<<"$value")
      [[ -n $value ]] && { printf '%s' "$value"; return 0; }
    fi
    sleep 3
    elapsed=$((SECONDS - started))
    msg_progress "$(translate "Waiting for the password of the application...") ${elapsed}/${timeout} s" >&2
  done
  return 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "$(translate "Required command not found:") $1"
}

json_value() {
  jq -er "$1" "$2"
}

# Whether a guest of the cluster holds the VMID: a VM, or a container on any node.
vmid_taken() {
  local status=0
  python3 "${SCRIPT_DIR}/oci_instances.py" in-use "$1" || status=$?
  (( status == 3 )) && return 0
  (( status == 0 )) && return 1
  die "$(translate "Could not read the cluster VMIDs")"
}

# The values a new installation asks for, checked before anything is
# downloaded. Updates carry what the container already runs with.
validate_requested_settings() {
  [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]] && return 0
  local label='[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
  [[ ${#HOSTNAME} -le 253 && $HOSTNAME =~ ^($label\.)*$label$ ]] \
    || die "$(translate "Invalid hostname (letters, digits and hyphens; each part up to 63 characters, not starting or ending with a hyphen):") $HOSTNAME"
  [[ $CORES =~ ^[1-9][0-9]{0,3}$ ]] || die "$(translate "CPU cores"): $CORES"
  [[ $MEMORY =~ ^[1-9][0-9]*$ ]] && (( MEMORY >= 16 )) || die "$(translate "Memory in MB"): $MEMORY"
  [[ $SWAP =~ ^[0-9]+$ ]] || die "$(translate "Swap in MB"): $SWAP"
  [[ $ROOTFS_SIZE =~ ^[1-9][0-9]*$ ]] || die "$(translate "Rootfs size in GB"): $ROOTFS_SIZE"
}

append_deployment_environment_csv() {
  local name=$1 value=$2 temporary
  temporary=$(mktemp)
  jq --arg name "$name" --arg value "$value" '
    .environment = ((.environment // []) as $environment |
      if ($environment | any(.name == $name)) then
        $environment | map(
          if .name == $name then
            .value = (((.value // "") | split(",")) + [$value]
              | map(select(length > 0)) | unique | join(","))
          else . end
        )
      else
        $environment + [{name: $name, value: $value, sensitive: false}]
      end)
  ' "$DEPLOYMENT_FILE" >"$temporary"
  cat "$temporary" >"$DEPLOYMENT_FILE"
  rm -f "$temporary"
}

set_lxc_directive() {
  local key=$1 value=$2 escaped_key temporary_conf
  escaped_key=${key//./\.}
  temporary_conf=$(mktemp)
  sed -E "/^${escaped_key}:/d" "$CONF" >"$temporary_conf"
  printf '%s: %s\n' "$key" "$value" >>"$temporary_conf"
  cat "$temporary_conf" >"$CONF"
  rm -f "$temporary_conf"
}

# The options Proxmox alone uses of a disk or mount (acl, quota, replicate,
# shared, mountoptions), from their JSON object, as they go after its volume.
proxmox_mount_options() {
  local options_json=$1 key value suffix=""
  local mount_option='(noatime|lazytime|nodev|noexec|nosuid|discard)'
  local mount_options="^${mount_option}(;${mount_option})*\$"
  while IFS=$'\t' read -r key value; do
    [[ -n $key ]] || continue
    case "$key" in
      acl|quota|replicate|shared) [[ $value == 0 || $value == 1 ]] || return 1 ;;
      mountoptions) [[ $value =~ $mount_options ]] || return 1 ;;
      *) return 1 ;;
    esac
    suffix+=",${key}=${value}"
  done < <(jq -r 'to_entries[] | [.key, .value] | @tsv' <<<"$options_json")
  printf '%s' "$suffix"
}

add_device() {
  local host_path=$1 expected_type=$2 mode_spec=$3 gid_strategy=$4 deny_write=$5
  local device_uid=${6:-} container_gid=${7:-}
  local mode gid dev_value
  [[ $host_path == /dev/* && $host_path != *[[:space:]]* && $host_path != *","* ]] \
    || die "$(translate "Invalid device path:") $host_path"
  if [[ $expected_type == character ]]; then
    [[ -c $host_path ]] || die "$(translate "The character device does not exist:") $host_path"
  elif [[ $expected_type == block ]]; then
    [[ -b $host_path ]] || die "$(translate "The block device does not exist:") $host_path"
  else
    die "$(translate "Unsupported native device type:") $expected_type"
  fi
  if [[ $mode_spec == preserve-host ]]; then
    mode=$(stat -c '%a' "$host_path")
    mode="0${mode}"
  else
    mode=$mode_spec
  fi
  [[ $mode =~ ^0?[0-7]{3}$ ]] || die "$(translate "Invalid device mode:") $mode"
  dev_value="path=${host_path},mode=${mode},deny-write=${deny_write}"
  if [[ -n $device_uid ]]; then
    [[ $device_uid =~ ^[0-9]{1,10}$ ]] && (( device_uid < 4294967295 )) \
      || die "$(translate "Invalid device UID:") $device_uid"
    dev_value="${dev_value},uid=${device_uid}"
  fi
  if [[ -n $container_gid ]]; then
    [[ $container_gid =~ ^[0-9]{1,10}$ ]] && (( container_gid < 4294967295 )) \
      || die "$(translate "Invalid container device GID"): $container_gid"
    gid=$container_gid
    dev_value="${dev_value},gid=${gid}"
  elif [[ $gid_strategy == host-device-gid ]]; then
    gid=$(stat -c '%g' "$host_path")
    dev_value="${dev_value},gid=${gid}"
  elif [[ $gid_strategy != none ]]; then
    die "$(translate "Unsupported GID strategy:") $gid_strategy"
  fi
  oci_quiet pct set "$VMID" "--dev${DEVICE_INDEX}" "$dev_value" \
    || die "$(translate "Could not add the device to the container:") $host_path"
  if [[ $expected_type == character ]]; then
    RESOLVED_CHARACTER_DEVICES+=("$host_path")
  fi
  DEVICE_INDEX=$((DEVICE_INDEX + 1))
}

add_character_device() {
  add_device "$1" character "$2" "$3" "$4" "${5:-}" "${6:-}"
}

prepare_nvidia_driver_links() {
  local source=$1 target=$2
  local rootfs="/var/lib/lxc/${VMID}/rootfs"
  local host_link link_target container_link failed=0
  [[ $target == /usr/lib/* ]] || return 0

  mount_ct_rootfs
  while IFS= read -r host_link; do
    [[ $(readlink -f "$host_link") == "$source" ]] || continue
    link_target=$(readlink "$host_link")
    container_link="${rootfs}${host_link}"
    if [[ -e $container_link && ! -f $container_link && ! -L $container_link ]]; then
      oci_log "The NVIDIA link cannot replace this target: $host_link"
      failed=1
      break
    fi
    ensure_rootfs_directory "$rootfs" "$(dirname "$container_link")" || failed=1
    rm -f "$container_link" || failed=1
    ln -s "$link_target" "$container_link" || failed=1
  done < <(find "$(dirname "$target")" -maxdepth 1 -type l -print 2>/dev/null | sort)
  oci_quiet pct unmount "$VMID" || failed=1
  (( failed == 0 )) || die "$(translate "Could not prepare the NVIDIA driver links")"
}

source "$SCRIPT_DIR/oci_nvidia_setup.sh"

oci_valid_extra_hostname() {
  # Compose network aliases may contain underscores; each entry stays one hosts-file token.
  [[ ${#1} -le 253 && $1 =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]]
}

prepare_unmanaged_network_files() {
  [[ $(sed -n 's/^ostype: //p' "$CONF") == unmanaged ]] || return 0
  local rootfs="/var/lib/lxc/${VMID}/rootfs" failed=0
  mount_ct_rootfs
  oci_quiet python3 "${SCRIPT_DIR}/oci_network_files.py" "$rootfs" "$CONF" "$DEPLOYMENT_FILE" \
    || failed=1
  oci_quiet pct unmount "$VMID" || failed=1
  (( failed == 0 )) || die "$(translate "Could not prepare the container DNS and hosts files")"
}

# host-gateway in the Compose extra hosts is the IPv4 address of the bridge.
host_gateway_address() {
  ip -4 -o addr show dev "$BRIDGE" 2>/dev/null | awk '{split($4, parts, "/"); print parts[1]; exit}'
}

validate_extra_hosts() {
  jq -e 'any(.extra_hosts[]?; .address == "host-gateway")' "$DEPLOYMENT_FILE" >/dev/null || return 0
  [[ -n $(host_gateway_address) ]] \
    || die "$(translate "The bridge has no IPv4 address for the host-gateway entry of the Compose extra hosts:") $BRIDGE"
}

apply_extra_hosts() {
  local count rootfs hosts_file temporary address hostname bridge_address failed=0
  count=$(jq '.extra_hosts? // [] | length' "$DEPLOYMENT_FILE")
  (( count > 0 )) || return 0
  rootfs="/var/lib/lxc/${VMID}/rootfs"
  bridge_address=$(host_gateway_address)
  mount_ct_rootfs
  hosts_file=$(rootfs_path "$rootfs" /etc/hosts) || failed=1
  if (( failed == 0 )) && [[ ! -e $hosts_file ]]; then
    install -D -m 0644 /dev/null "$hosts_file" || failed=1
  fi
  temporary=$(mktemp)
  (( failed == 0 )) && awk '
    $0 == "# BEGIN PROXMENUX EXTRA HOSTS" {skip=1; next}
    $0 == "# END PROXMENUX EXTRA HOSTS" {skip=0; next}
    !skip {print}
  ' "$hosts_file" >"$temporary" || failed=1
  if (( failed == 0 )); then
    printf '\n# BEGIN PROXMENUX EXTRA HOSTS\n' >>"$temporary"
    while IFS=$'\t' read -r hostname address; do
      [[ -n $hostname ]] || continue
      if [[ $address == host-gateway ]]; then
        [[ -n $bridge_address ]] \
          || { oci_log "Could not resolve host-gateway on $BRIDGE"; failed=1; break; }
        address=$bridge_address
      fi
      oci_valid_extra_hostname "$hostname" \
        || { oci_log "Invalid extra hostname: $hostname"; failed=1; break; }
      [[ $address =~ ^[0-9A-Fa-f:.]+$ ]] \
        || { oci_log "Invalid extra host address: $address"; failed=1; break; }
      printf '%s %s\n' "$address" "$hostname" >>"$temporary"
    done < <(jq -r '.extra_hosts[]? | [.hostname,.address] | @tsv' "$DEPLOYMENT_FILE")
    printf '# END PROXMENUX EXTRA HOSTS\n' >>"$temporary"
  fi
  if (( failed == 0 )); then
    cat "$temporary" >"$hosts_file" || failed=1
    chown "$HOST_ROOT_UID:$HOST_ROOT_GID" "$hosts_file" || failed=1
  fi
  rm -f "$temporary"
  oci_quiet pct unmount "$VMID" || failed=1
  (( failed == 0 )) || die "$(translate "Could not apply the Compose extra hosts")"
}

# Settings an update gives back to the rebuilt container before it starts:
# the LAN leg of a suite or stack member, any other network device the user
# added, its start order and current tags, and what the user set in Proxmox.
apply_kept_settings() {
  local key value
  while IFS=$'\t' read -r key value; do
    [[ -n $key ]] || continue
    [[ $key =~ ^(net(0|[1-9][0-9]?)|startup|tags|features|nameserver|searchdomain|timezone|cpulimit|cmode|console|tty|hookscript|entrypoint)$ ]] \
      || die "$(translate "Unsupported kept setting:") $key"
    if [[ ( $key == tags || $key == features ) && -z $value ]]; then
      oci_quiet pct set "$VMID" --delete "$key"
    else
      oci_quiet pct set "$VMID" "--$key" "$value"
    fi || die "$(translate "Could not restore the container setting:") $key"
  done < <(jq -r '.kept_proxmox_settings // {} | to_entries[] | [.key, .value] | @tsv' "$DEPLOYMENT_FILE")
  # Raw lines the user added in Proxmox, hooks and includes among them, taken
  # from the live configuration (a recovered copy keeps only those Proxmox
  # restored), so any kind is written back: refusing one would undo a change
  # the user made.
  while IFS= read -r value; do
    [[ -n $value ]] || continue
    [[ $value =~ ^lxc\.[A-Za-z0-9._-]+:\  ]] \
      || die "$(translate "Unsupported kept setting:") $value"
    is_lxc_override "$value" && continue
    printf '%s\n' "$value" >>"$CONF" \
      || die "$(translate "Could not restore the container setting:") $value"
  done < <(jq -r '.custom_lxc // [] | .[]' "$DEPLOYMENT_FILE")
}

# A user, group, working directory or stop signal the user set in Proxmox, in
# place of the one of the recipe.
is_lxc_override() {
  [[ ${1%%: *} =~ ^lxc\.(init\.(uid|gid|groups|cwd)|signal\.halt)$ ]]
}

# Applied right after the installer profile, so the tmpfs owners and HOME
# follow the user the application really runs as.
apply_lxc_overrides() {
  local value
  while IFS= read -r value; do
    is_lxc_override "$value" || continue
    set_lxc_directive "${value%%: *}" "${value#*: }"
  done < <(jq -r '.custom_lxc // [] | .[]' "$DEPLOYMENT_FILE")
}

apply_runtime_user() {
  local user_spec=$1 rootfs passwd_file group_file user_part group_part uid gid failed=0
  rootfs="/var/lib/lxc/${VMID}/rootfs"
  passwd_file="${rootfs}/etc/passwd"
  group_file="${rootfs}/etc/group"
  user_part=${user_spec%%:*}
  group_part=""
  [[ $user_spec == *:* ]] && group_part=${user_spec#*:}
  mount_ct_rootfs
  if [[ $user_part =~ ^[0-9]+$ ]]; then
    uid=$user_part
    gid=$(awk -F: -v id="$uid" '$3 == id {print $4; exit}' "$passwd_file" 2>/dev/null || true)
  else
    uid=$(awk -F: -v name="$user_part" '$1 == name {print $3; exit}' "$passwd_file" 2>/dev/null || true)
    gid=$(awk -F: -v name="$user_part" '$1 == name {print $4; exit}' "$passwd_file" 2>/dev/null || true)
  fi
  if [[ -n $group_part ]]; then
    if [[ $group_part =~ ^[0-9]+$ ]]; then
      gid=$group_part
    else
      gid=$(awk -F: -v name="$group_part" '$1 == name {print $3; exit}' "$group_file" 2>/dev/null || true)
    fi
  fi
  oci_quiet pct unmount "$VMID" || failed=1
  [[ $uid =~ ^[0-9]+$ && $gid =~ ^[0-9]+$ ]] || failed=1
  (( failed == 0 )) || die "$(translate "Could not resolve the Compose user:") $user_spec"
  set_lxc_directive lxc.init.uid "$uid"
  set_lxc_directive lxc.init.gid "$gid"
}

set_runtime_environment() {
  local name=$1 value=$2 temporary
  [[ $name =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || die "$(translate "Invalid variable name:") $name"
  [[ $value != *$'\n'* && $value != *$'\r'* ]] || die "$(translate "The variable contains line breaks:") $name"
  if LC_ALL=C grep -q '[[:cntrl:]]' <<<"$value"; then
    die "$(translate "The variable contains control characters:") $name"
  fi
  temporary=$(mktemp)
  awk -v prefix="lxc.environment.runtime: ${name}=" 'index($0, prefix) != 1' "$CONF" >"$temporary"
  printf 'lxc.environment.runtime: %s=%s\n' "$name" "$value" >>"$temporary"
  cat "$temporary" >"$CONF"
  rm -f "$temporary"
}

ensure_runtime_home() {
  local uid home rootfs passwd_file
  grep -q '^lxc.environment.runtime: HOME=' "$CONF" && return 0
  uid=$(awk -F': ' '$1 == "lxc.init.uid" {print $2; exit}' "$CONF" 2>/dev/null || true)
  uid=${uid:-0}
  [[ $uid =~ ^[0-9]+$ ]] || return 0
  rootfs="/var/lib/lxc/${VMID}/rootfs"
  passwd_file="${rootfs}/etc/passwd"
  mount_ct_rootfs
  if ! home=$(python3 "$OCI_RUNTIME_RESOLVER" --home "$passwd_file" "$uid" 2>>"${OCI_LOG:-/dev/stderr}"); then
    oci_quiet pct unmount "$VMID" || die "$(translate "Could not unmount the container filesystem")"
    return 0
  fi
  oci_quiet pct unmount "$VMID" || die "$(translate "Could not unmount the container filesystem")"
  set_runtime_environment HOME "$home"
}

apply_runtime_groups() {
  local groups_csv=$1 rootfs="/var/lib/lxc/${VMID}/rootfs"
  local group_file="${rootfs}/etc/group" existing resolved group failed=0
  local combined=""
  existing=$(awk -F': ' '$1 == "lxc.init.groups" {print $2; exit}' "$CONF" 2>/dev/null || true)
  [[ -n $existing ]] && combined=$existing
  mount_ct_rootfs
  IFS=',' read -ra GROUP_SPECS <<<"$groups_csv"
  for group in "${GROUP_SPECS[@]}"; do
    [[ -n $group ]] || continue
    if [[ $group =~ ^[0-9]+$ ]]; then
      resolved=$group
    else
      resolved=$(awk -F: -v name="$group" '$1 == name {print $3; exit}' "$group_file" 2>/dev/null || true)
    fi
    if [[ ! $resolved =~ ^[0-9]+$ ]]; then
      oci_log "Could not resolve the Compose supplementary group: $group"
      failed=1
      break
    fi
    if [[ ",${combined}," != *",${resolved},"* ]]; then
      combined="${combined:+${combined},}${resolved}"
    fi
  done
  oci_quiet pct unmount "$VMID" || failed=1
  (( failed == 0 )) || die "$(translate "Could not apply the Compose supplementary groups")"
  [[ -n $combined ]] && set_lxc_directive lxc.init.groups "$combined"
}

apply_installer_profile() {
  local generated_count preparation_count tls_count seeded_volumes mounted=0 failed=0
  local rootfs="/var/lib/lxc/${VMID}/rootfs"
  local encoded item path mode owner destination target remove_lost_found owner_strategy
  local only_when_mount_type selected_mount_type preparation_mode target_path
  local preparation_mount_type preparation_mount_source preparation_created created_source preparation_mount_path
  local entrypoint working_directory halt_signal command_json compose_entrypoint_json user_spec
  local supplemental_groups tls_config cert_path key_path cert_destination key_destination
  local tls_directory valid_days common_name san
  local file_owner
  local generated_created=0 volumes_prepared=0 tls_state="" nut_configuration

  generated_count=$(jq '.proxmox.installer_profile.generated_files? // [] | length' "$TEMPLATE_FILE")
  preparation_count=$(jq '.proxmox.installer_profile.volume_preparations? // [] | length' "$TEMPLATE_FILE")
  tls_count=$(jq 'if .proxmox.installer_profile.self_signed_tls? then 1 else 0 end' "$TEMPLATE_FILE")
  nut_configuration=$(jq -r '.proxmox.installer_profile.nut_configuration // false' "$TEMPLATE_FILE")
  seeded_volumes=${#VOLUME_SEED_TARGETS[@]}
  if (( generated_count > 0 || preparation_count > 0 || tls_count > 0 || seeded_volumes > 0 )) \
    || [[ $nut_configuration == true ]]; then
    mount_ct_rootfs
    mounted=1
  fi

  if (( seeded_volumes > 0 )); then
    apply_volume_seeds || failed=1
  fi

  while IFS= read -r encoded; do
    [[ -n $encoded ]] || continue
    item=$(printf '%s' "$encoded" | base64 -d)
    path=$(jq -er '.container_path' <<<"$item")
    mode=$(jq -er '.mode' <<<"$item")
    owner=$(jq -er '.owner' <<<"$item")
    [[ $path == /* && $path != *[[:space:]]* && $path != *","* ]] \
      || { oci_log "Invalid generated file path: $path"; failed=1; break; }
    [[ $mode =~ ^0?[0-7]{3}$ ]] \
      || { oci_log "Invalid generated file mode: $mode"; failed=1; break; }
    destination=$(rootfs_path "$rootfs" "$path" --no-follow-last) \
      || { oci_log "Invalid generated file path: $path"; failed=1; break; }
    [[ ! -L $destination ]] \
      || { oci_log "A generated file is not written over a link: $path"; failed=1; break; }
    [[ ! -e $destination || -f $destination ]] \
      || { oci_log "The generated file target is not a regular file: $path"; failed=1; break; }
    case "$owner" in
      mapped-root) file_owner="$HOST_ROOT_UID:$HOST_ROOT_GID" ;;
      mapped-application-user) file_owner="$HOST_BIND_UID:$HOST_BIND_GID" ;;
      *) oci_log "Unsupported generated file owner: $owner"; failed=1; break ;;
    esac
    prepare_generated_parents "$rootfs" "$path" "$destination" "$file_owner" \
      || { oci_log "Cannot prepare the folder of the generated file: $path"; failed=1; break; }
    if [[ $(jq -r '.json_defaults // false' <<<"$item") == true ]]; then
      local merged_file
      merged_file=$(mktemp)
      if ! merge_json_defaults \
        <(if [[ -e $destination ]]; then cat "$destination"; else printf '{}'; fi) \
        <(jq -er '.content' <<<"$item") >"$merged_file" 2>>"${OCI_LOG:-/dev/stderr}"; then
        rm -f "$merged_file"
        oci_log "Cannot merge the default JSON values: $path"
        failed=1; break
      fi
      item=$(jq --rawfile content "$merged_file" '.content=$content | .only_if_missing=false' <<<"$item")
      rm -f "$merged_file"
    fi
    if [[ $(jq -r '.only_if_missing // false' <<<"$item") == true && -e $destination ]]; then
      if ! filled_from_the_image "$path"; then
        oci_log "Keeping the existing persistent file: $path"
        continue
      fi
      # The file of the recipe is the starting configuration: it takes the
      # place of the one the image ships, never of one the user already had.
      oci_log "The generated file replaces the one of the image: $path"
    fi
    install -m "$mode" /dev/null "$destination" || { failed=1; break; }
    jq -er '.content' <<<"$item" >"$destination" || { failed=1; break; }
    chown "$file_owner" "$destination" || { failed=1; break; }
    oci_log "Generated file created: $path"
    generated_created=$((generated_created + 1))
  done < <(jq -r '.proxmox.installer_profile.generated_files[]? | @base64' "$TEMPLATE_FILE")

  # The NUT server gets the configuration of every UPS passed to it, written
  # again each time the container is created.
  if (( failed == 0 )) && [[ $nut_configuration == true ]]; then
    if oci_quiet python3 "${SCRIPT_DIR}/oci_nut_config.py" write "$rootfs" "$DEPLOYMENT_FILE" \
        "$HOST_ROOT_UID"; then
      oci_log "NUT configuration written for the UPS of the container"
    else
      oci_log "Cannot write the NUT configuration"
      failed=1
    fi
  fi

  # For a generic-multi-lxc-stack service (stack_managed: true in
  # DEPLOYMENT_FILE), create_service() invokes this script per-service
  # with an always-empty DEPLOYMENT_FILE.mounts (the real mount is
  # attached afterwards, in Python, by attach_mounts()) — so
  # only_when_mount_type here would never match, and this loop would
  # always print a misleading "for mount type none" and skip. The stack
  # path applies volume_preparations itself, after the real mount is
  # attached (see apply_volume_preparation() in install_generic_stack.py).
  # generated_files, self_signed_tls and everything else in this
  # function are unaffected by this condition.
  if (( failed == 0 )) && [[ $(jq -r '.stack_managed // false' "$DEPLOYMENT_FILE") != true ]]; then
    while IFS= read -r encoded; do
      [[ -n $encoded ]] || continue
      item=$(printf '%s' "$encoded" | base64 -d)
      target=$(jq -er '.container_path' <<<"$item")
      remove_lost_found=$(jq -r '.remove_lost_found // false' <<<"$item")
      owner_strategy=$(jq -er '.owner_strategy' <<<"$item")
      only_when_mount_type=$(jq -r '.only_when_mount_type // empty' <<<"$item")
      [[ $target == /* && $target != *[[:space:]]* && $target != *","* ]] \
        || { oci_log "Invalid volume preparation path: $target"; failed=1; break; }
      if [[ -n $only_when_mount_type ]]; then
        selected_mount_type=$(jq -r --arg target "$target" \
          '[.mounts[]? | select(.container_path == $target) | .type] | first // empty' \
          "$DEPLOYMENT_FILE")
        if [[ $selected_mount_type != "$only_when_mount_type" ]]; then
          oci_log "Skipping the preparation of $target for mount type ${selected_mount_type:-none}"
          continue
        fi
      fi
      target_path=$(rootfs_path "$rootfs" "$target") \
        || { oci_log "Invalid volume preparation path: $target"; failed=1; break; }
      [[ -d $target_path ]] \
        || { oci_log "The volume to prepare does not exist: $target"; failed=1; break; }
      # A reused volume may intentionally be mounted read-only (for example,
      # /run/secrets). Do not remove files or change ownership/mode on it.
      # Use the most specific containing mount: an RW child can override RO.
      if [[ $(jq -r --arg target "$target" '
        [.mounts[]? | select(.container_path as $path |
          $target == $path or ($target | startswith($path + "/")))]
        | sort_by(.container_path | length) | last | .read_only // false' \
        "$DEPLOYMENT_FILE") == true ]]; then
        oci_log "Skipping preparation of read-only volume: $target"
        continue
      fi
      # A host directory that was there before this installation belongs to
      # the user: its owner, its mode and what is in it stay. Only an owner
      # still the one of the previous application user follows a new one.
      read -r preparation_mount_type preparation_mount_source < <(jq -r --arg target "$target" '
        [.mounts[]? | select(.container_path as $path |
          $target == $path or ($target | startswith($path + "/")))]
        | sort_by(.container_path | length) | last
        | [(.type // "none"), (.source // "")] | @tsv' "$DEPLOYMENT_FILE")
      if [[ $preparation_mount_type == host-bind ]]; then
        preparation_created=0
        for created_source in ${CREATED_HOST_SOURCES[@]+"${CREATED_HOST_SOURCES[@]}"}; do
          [[ $created_source == "$preparation_mount_source" ]] && preparation_created=1
        done
        if (( preparation_created == 0 )); then
          if [[ $owner_strategy == mapped-application-user ]] && owned_by_previous_application_user "$target_path"; then
            chown "$HOST_BIND_UID:$HOST_BIND_GID" "$target_path" || { failed=1; break; }
            oci_log "The host directory follows the new application user: $target"
          else
            oci_log "Keeping the owner of the existing host directory: $target"
          fi
          continue
        fi
      fi
      if [[ $remove_lost_found == true ]]; then
        oci_quiet python3 "${SCRIPT_DIR}/oci_managed_volumes.py" prepare \
          "$rootfs" "$DEPLOYMENT_FILE" --target "$target" || { failed=1; break; }
      fi
      # A volume the new container takes over from the old one keeps the
      # owner and mode it has: it was prepared when it was created, and may
      # have been changed since by the user or the application. Only an owner
      # still the one of the previous application user follows a new one.
      preparation_mount_path=$(jq -r --arg target "$target" '
        [.mounts[]? | select(.container_path as $path |
          $target == $path or ($target | startswith($path + "/")))]
        | sort_by(.container_path | length) | last | .container_path // empty' \
        "$DEPLOYMENT_FILE")
      if is_reused_managed_mount "$preparation_mount_path" || is_carried_volume "$preparation_mount_path"; then
        if [[ $owner_strategy == mapped-application-user ]] && owned_by_previous_application_user "${rootfs}${target}"; then
          follow_previous_application_user "${rootfs}${target}" "$target" || { failed=1; break; }
        else
          oci_log "Keeping the owner of the reused volume: $target"
        fi
        continue
      fi
      case "$owner_strategy" in
        mapped-root) chown "$HOST_ROOT_UID:$HOST_ROOT_GID" "$target_path" || failed=1 ;;
        mapped-application-user)
          chown "$HOST_BIND_UID:$HOST_BIND_GID" "$target_path" || failed=1
          ;;
        *) oci_log "Unsupported owner strategy: $owner_strategy"; failed=1 ;;
      esac
      (( failed == 0 )) || break
      # A mode the preparation states, for a directory several users write to.
      preparation_mode=$(jq -r '.mode // empty' <<<"$item")
      if [[ -n $preparation_mode ]]; then
        [[ $preparation_mode =~ ^[0-7]{3,4}$ ]] \
          || { oci_log "Invalid volume preparation mode: $preparation_mode"; failed=1; break; }
        chmod "$preparation_mode" "$target_path" || { failed=1; break; }
      fi
      oci_log "Volume prepared before the first start: $target"
      volumes_prepared=$((volumes_prepared + 1))
    done < <(jq -r '.proxmox.installer_profile.volume_preparations[]? | @base64' "$TEMPLATE_FILE")
  fi

  if (( failed == 0 && tls_count == 1 )); then
    require_command openssl
    tls_config=$(jq -c '.proxmox.installer_profile.self_signed_tls' "$TEMPLATE_FILE")
    cert_path=$(jq -er '.certificate_path' <<<"$tls_config")
    key_path=$(jq -er '.private_key_path' <<<"$tls_config")
    valid_days=$(jq -er '.valid_days' <<<"$tls_config")
    [[ $cert_path == /* && $key_path == /* ]] \
      || { oci_log "The TLS paths must be absolute"; failed=1; }
    [[ $valid_days =~ ^[0-9]+$ && $valid_days -ge 1 ]] \
      || { oci_log "Invalid TLS validity"; failed=1; }
    if (( failed == 0 )); then
      cert_destination=$(rootfs_path "$rootfs" "$cert_path") || failed=1
      key_destination=$(rootfs_path "$rootfs" "$key_path") || failed=1
    fi
    tls_directory=$(dirname "$cert_destination")
    (( failed == 0 )) && install -d -m 0700 "$tls_directory" || failed=1
    if (( failed == 0 )); then
      chown "$HOST_ROOT_UID:$HOST_ROOT_GID" "$tls_directory" || failed=1
    fi
    if (( failed == 0 )) && [[ ! -s $cert_destination || ! -s $key_destination ]]; then
      common_name=$HOSTNAME
      san="DNS:${HOSTNAME},DNS:${HOSTNAME}.local"
      if [[ -n $STATIC_IPV4 ]]; then
        san="${san},IP:${STATIC_IPV4}"
      fi
      if (( failed == 0 )); then
        openssl req -x509 -newkey rsa:3072 -sha256 -nodes \
          -days "$valid_days" -subj "/CN=${common_name}" \
          -addext "subjectAltName=${san}" \
          -keyout "$key_destination" -out "$cert_destination" >/dev/null 2>&1 \
          || failed=1
      fi
      (( failed != 0 )) || tls_state=created
    else
      tls_state=reused
    fi
    if (( failed == 0 )); then
      chmod 0600 "$key_destination"
      chmod 0644 "$cert_destination"
      chown "$HOST_ROOT_UID:$HOST_ROOT_GID" "$key_destination" "$cert_destination"
    fi
  fi

  if (( mounted == 1 )); then
    oci_quiet pct unmount "$VMID" || failed=1
  fi
  (( failed == 0 )) || die "$(translate "Could not apply the installer profile")"
  if (( generated_created > 0 )); then
    msg_ok "$(translate "Configuration files generated:") $generated_created"
  fi
  if (( volumes_prepared > 0 )); then
    msg_ok "$(translate "Volumes prepared for the first start:") $volumes_prepared"
  fi
  case "$tls_state" in
    created) msg_ok "$(translate "Self-signed TLS certificate created:") $cert_path" ;;
    reused) msg_ok "$(translate "Existing TLS certificate reused:") $cert_path" ;;
  esac

  entrypoint=$(jq -r '.proxmox.installer_profile.runtime.entrypoint // empty' "$TEMPLATE_FILE")
  # An empty Compose command is no command at all: the image keeps its own.
  command_json=$(jq -c '(.proxmox.installer_profile.runtime? // {}) as $runtime
    | if ($runtime | has("command")) and ($runtime.command != null)
        and ((($runtime.command | type) != "array") or (($runtime.command | length) > 0))
      then $runtime.command else null end' "$TEMPLATE_FILE")
  compose_entrypoint_json=$(jq -c 'if (.proxmox.installer_profile.runtime? // {}) | has("compose_entrypoint") then .proxmox.installer_profile.runtime.compose_entrypoint else null end' "$TEMPLATE_FILE")
  working_directory=$(jq -r '.proxmox.installer_profile.runtime.working_directory // empty' "$TEMPLATE_FILE")
  user_spec=$(jq -r '.proxmox.installer_profile.runtime.user // empty' "$TEMPLATE_FILE")
  supplemental_groups=$(jq -r '.proxmox.installer_profile.runtime.supplemental_groups? // [] | join(",")' "$TEMPLATE_FILE")
  halt_signal=$(jq -r '.proxmox.installer_profile.runtime.halt_signal // empty' "$TEMPLATE_FILE")
  if [[ -n $entrypoint ]]; then
    [[ $entrypoint == /* && $entrypoint != *$'\n'* ]] || die "$(translate "Invalid declarative entrypoint")"
    oci_quiet pct set "$VMID" --entrypoint "$entrypoint" \
      || die "$(translate "Could not set the container entrypoint")"
  elif [[ $command_json != null || $compose_entrypoint_json != null ]]; then
    entrypoint=$(python3 "$OCI_RUNTIME_RESOLVER" "$ARCHIVE_PATH" \
      "$command_json" "$compose_entrypoint_json" 2>>"${OCI_LOG:-/dev/stderr}") \
      || die "$(translate "Could not translate the Compose command/entrypoint")"
    oci_quiet pct set "$VMID" --entrypoint "$entrypoint" \
      || die "$(translate "Could not set the container entrypoint")"
  fi
  if [[ -n $working_directory ]]; then
    [[ $working_directory == /* && $working_directory != *[[:space:]]* ]] \
      || die "$(translate "Invalid declarative working directory")"
    set_lxc_directive lxc.init.cwd "$working_directory"
  fi
  if [[ -n $user_spec ]]; then
    apply_runtime_user "$user_spec"
  fi
  if [[ -n $supplemental_groups ]]; then
    apply_runtime_groups "$supplemental_groups"
  fi
  if [[ -n $halt_signal ]]; then
    [[ $halt_signal =~ ^SIG[A-Z0-9]+$ ]] || die "$(translate "Invalid declarative stop signal")"
    set_lxc_directive lxc.signal.halt "$halt_signal"
  fi
}

[[ $EUID -eq 0 ]] || die "$(translate "The remote installer must run as root on Proxmox VE")"
for command in pct pvesh pvesm skopeo jq sha256sum python3 mktemp flock; do
  require_command "$command"
done

VERIFY_OCI_ARCHIVE="${SCRIPT_DIR}/verify_oci_archive.py"
OCI_RUNTIME_RESOLVER="${SCRIPT_DIR}/oci_runtime.py"
OCI_ROOTFS_UNSHIFTER="${SCRIPT_DIR}/unshift_oci_rootfs.py"
JELLYFIN_CONFIGURATOR="${SCRIPT_DIR}/configure_jellyfin_encoding.py"
[[ -r $VERIFY_OCI_ARCHIVE ]] || die "$(translate "Installer file not found:") $VERIFY_OCI_ARCHIVE"
[[ -r $OCI_RUNTIME_RESOLVER ]] || die "$(translate "Installer file not found:") $OCI_RUNTIME_RESOLVER"
[[ -r $OCI_ROOTFS_UNSHIFTER ]] || die "$(translate "Installer file not found:") $OCI_ROOTFS_UNSHIFTER"
[[ -r $JELLYFIN_CONFIGURATOR ]] || die "$(translate "Installer file not found:") $JELLYFIN_CONFIGURATOR"

APP_ID=$(json_value '.id' "$TEMPLATE_FILE")
IMAGE_REF=$(json_value '.container_contract.image.reference' "$TEMPLATE_FILE")
# Check mode: what the host network must offer, asked by an update or
# recreation while the current container still runs. Nothing is changed.
if [[ $DRY_RUN == check ]]; then
  trap - EXIT
  validate_host_network
  exit 0
fi
LOG_NAME=${APP_ID#image-}
oci_log_init "${LOG_NAME#linuxserver-}"
oci_log "OCI install: $APP_ID (dry run: $DRY_RUN)"
STATUS=$(json_value '.status' "$TEMPLATE_FILE")
REVISION=$(json_value '.source.revision' "$TEMPLATE_FILE")
PROVIDER=$(jq -r '.source.provider // "unknown"' "$TEMPLATE_FILE")
CATEGORY=$(jq -r '.catalog_ui.category // "misc"' "$TEMPLATE_FILE")
CATEGORY=$(tr '[:upper:]' '[:lower:]' <<<"$CATEGORY" | tr -cs 'a-z0-9_.-' '-')
CATEGORY=${CATEGORY#-}
CATEGORY=${CATEGORY%-}
[[ -n $CATEGORY && $CATEGORY != linuxserver ]] || CATEGORY="misc"
STARTUP_HEALTHCHECK=$(jq -c '.proxmox.installer_profile.startup_healthcheck? // null' "$TEMPLATE_FILE")
HAOS_HEALTHCHECK=$(jq -r '.proxmox.installer_profile.haos_healthcheck.timeout_seconds? // 0' "$TEMPLATE_FILE")
if [[ $HAOS_HEALTHCHECK != 0 ]]; then
  [[ $HAOS_HEALTHCHECK =~ ^[0-9]+$ && $HAOS_HEALTHCHECK -ge 60 && $HAOS_HEALTHCHECK -le 3600 ]] || die "$(translate "Invalid Home Assistant OS check timeout")"
  [[ -r ${SCRIPT_DIR}/haos_healthcheck.py ]] || die "$(translate "Installer file not found:") ${SCRIPT_DIR}/haos_healthcheck.py"
fi
HAS_STARTUP_HEALTHCHECK=$(jq -r 'if . == null then 0 else 1 end' <<<"$STARTUP_HEALTHCHECK")
HAS_RUNNING_CHECK=0
if [[ $HAS_STARTUP_HEALTHCHECK == 1 && $(jq -r '.type // "http"' <<<"$STARTUP_HEALTHCHECK") == running ]]; then
  HAS_STARTUP_HEALTHCHECK=0
  HAS_RUNNING_CHECK=1
fi
if [[ $HAS_STARTUP_HEALTHCHECK == 1 ]]; then
  require_command curl
fi
HOST_MODULE_COUNT=$(jq '.security.host_modules? // [] | length' "$DEPLOYMENT_FILE")
if (( HOST_MODULE_COUNT > 0 )); then
  require_command modprobe
  while IFS= read -r HOST_MODULE; do
    [[ $HOST_MODULE =~ ^[A-Za-z0-9_-]+$ ]] \
      || die "$(translate "Invalid host kernel module name:") $HOST_MODULE"
    # A dry run only checks that the module can be found; nothing is loaded.
    if [[ $DRY_RUN == 1 ]]; then
      oci_quiet modprobe --dry-run "$HOST_MODULE" || die "$(translate "Could not load the host kernel module:") $HOST_MODULE"
      continue
    fi
    msg_info "$(translate "Loading the host kernel module:") $HOST_MODULE..."
    oci_quiet modprobe "$HOST_MODULE" || die "$(translate "Could not load the host kernel module:") $HOST_MODULE"
    MODULE_SYSFS=${HOST_MODULE//-/_}
    [[ -d /sys/module/$MODULE_SYSFS ]] \
      || die "$(translate "The kernel module is not active:") $HOST_MODULE"
    msg_ok "$(translate "Host kernel module loaded:") $HOST_MODULE"
  done < <(jq -r '.security.host_modules[]?' "$DEPLOYMENT_FILE")
fi
INSTANCE_ROOT=${PROXMENUX_OCI_INSTANCE_ROOT:-/usr/local/share/proxmenux/oci/instances}
VMID=$(jq -r '.vmid // empty' "$DEPLOYMENT_FILE")
if [[ -z $VMID ]]; then
  # The first VMID free in the whole cluster that no record still holds.
  VMID=$(python3 "${SCRIPT_DIR}/oci_instances.py" --root "$INSTANCE_ROOT" next-free) \
    || die "$(translate "Could not read the cluster VMIDs")"
fi
[[ $VMID =~ ^[0-9]+$ ]] || die "$(translate "Invalid VMID:") $VMID"
[[ -n $RESUME_STATE ]] || ! vmid_taken "$VMID" || die "$(translate "This VMID is already in use in the cluster.") $VMID"

HOSTNAME=$(json_value '.hostname' "$DEPLOYMENT_FILE")
ROOTFS_STORAGE=$(json_value '.rootfs.storage' "$DEPLOYMENT_FILE")
ROOTFS_SIZE=$(json_value '.rootfs.size_gb' "$DEPLOYMENT_FILE")
TEMPLATE_STORAGE=$(json_value '.template_storage' "$DEPLOYMENT_FILE")
CORES=$(json_value '.resources.cores' "$DEPLOYMENT_FILE")
CPU_UNITS=$(jq -r '.resources.cpu_units // empty' "$DEPLOYMENT_FILE")
MEMORY=$(json_value '.resources.memory_mb' "$DEPLOYMENT_FILE")
validate_rlimits
SWAP=$(json_value '.resources.swap_mb' "$DEPLOYMENT_FILE")
validate_requested_settings
validate_host_network
ONBOOT=$(json_value '.onboot | if . then 1 else 0 end' "$DEPLOYMENT_FILE")
START_AFTER=$(json_value '.start_after_create | if . then 1 else 0 end' "$DEPLOYMENT_FILE")
SHUTDOWN_TIMEOUT=$(json_value '.shutdown_timeout_seconds' "$DEPLOYMENT_FILE")
[[ $SHUTDOWN_TIMEOUT =~ ^[0-9]+$ && $SHUTDOWN_TIMEOUT -gt 0 ]] \
  || die "$(translate "Invalid shutdown timeout")"
ARCH=$(dpkg --print-architecture)
case "$ARCH" in
  amd64|arm64) ;;
  *) die "$(translate "Unsupported architecture:") $ARCH" ;;
esac
jq -e --arg architecture "$ARCH" '.catalog_ui.architectures | index($architecture) != null' \
  "$TEMPLATE_FILE" >/dev/null || die "$(translate "The image does not declare support for this architecture:") $ARCH"
SELECTED_HARDWARE_PROFILE=$(jq -r '.hardware_profile // empty' "$DEPLOYMENT_FILE")
if [[ -n $SELECTED_HARDWARE_PROFILE ]]; then
  jq -e --arg profile "$SELECTED_HARDWARE_PROFILE" --arg architecture "$ARCH" '
    [.proxmox.installer_profile.hardware_acceleration.profiles[]?
      | select(.id == $profile)]
    | if length == 1 then
        ((.[0].architectures // ["amd64", "arm64"]) | index($architecture) != null)
      else false end
  ' "$TEMPLATE_FILE" >/dev/null \
    || die "$(translate "The acceleration profile does not support this architecture:") $SELECTED_HARDWARE_PROFILE ($ARCH)"
fi

show_gpu_inventory
validate_gpu_vendors
oci_log "Application: $APP_ID; image: $IMAGE_REF; CT $VMID ($HOSTNAME); architecture: $ARCH"

if [[ $DRY_RUN == 1 ]]; then
  msg_info2 "$(translate "Application:") $APP_ID"
  msg_info2 "$(translate "Image:") $IMAGE_REF"
  msg_info2 "CT $VMID ($HOSTNAME)"
  msg_info2 "$(translate "Architecture:") $ARCH"
  msg_ok "$(translate "Remote dry run completed; no container was created.")"
  exit 0
fi

# Hold the registry lock through installation so reconciliation cannot race it.
if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} && -n $RESUME_STATE ]]; then
  die "$(translate "An installation is checked again outside any update")"
fi
if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]]; then
  INSTANCE_ID=$(python3 "${SCRIPT_DIR}/oci_instance_transaction.py" --root "$INSTANCE_ROOT" \
    authorize-candidate "$VMID" --journal "$PROXMENUX_OCI_TRANSACTION" \
    --template "$TEMPLATE_FILE" --deployment "$DEPLOYMENT_FILE")
else
[[ ! -L $INSTANCE_ROOT && ! -L $INSTANCE_ROOT/.lock ]] || die "$(translate "The instance registry is not safe")"
install -d -m 0700 "$INSTANCE_ROOT"
exec 9>>"$INSTANCE_ROOT/.lock"
chmod 600 "$INSTANCE_ROOT/.lock"
flock -n 9 || die "$(translate "Another OCI operation is using the instance registry")"
export PROXMENUX_INSTANCE_LOCK_FD=9
export PROXMENUX_INSTANCE_LOCK_OWNER=$$
# pct start spawns long-lived monitors; they must not retain our registry lock.
pct() { command pct "$@" 9>&-; }
if [[ -n $RESUME_STATE ]]; then
  # The kept container is never removed by a check that fails again.
  CT_CREATED=1
  PRESERVE_FAILED_CT=1
  resume_inputs
else
SWEEP_LEFTOVERS=1
python3 "${SCRIPT_DIR}/oci_image_cache.py" leftovers >>"${OCI_LOG:-/dev/null}" 2>&1 || true
INSTANCE_ID=$(python3 "${SCRIPT_DIR}/oci_instances.py" prepare "$VMID" \
  --template "$TEMPLATE_FILE" --deployment "$DEPLOYMENT_FILE")
INSTANCE_CONTRACT="$INSTANCE_ROOT/$VMID/oci-compose.json"
# The persisted contract is the source for the actual installation inputs.
# Do not rewrite caller-owned files, notably a regular user's file in sticky /tmp.
CANONICAL_INPUT_DIR=$(mktemp -d "/var/tmp/proxmenux-oci-inputs-${VMID}.XXXXXX") \
  || die "$(translate "Could not prepare canonical installation inputs")"
jq '.template' "$INSTANCE_CONTRACT" >"${CANONICAL_INPUT_DIR}/template.json"
jq '.deployment' "$INSTANCE_CONTRACT" >"${CANONICAL_INPUT_DIR}/deployment.json"
TEMPLATE_FILE="${CANONICAL_INPUT_DIR}/template.json"
DEPLOYMENT_FILE="${CANONICAL_INPUT_DIR}/deployment.json"
fi
fi

skopeo_transport_reference() {
  local reference=$1 name digest
  if [[ $reference == *@sha256:* ]]; then
    name=${reference%@sha256:*}
    digest="sha256:${reference##*@sha256:}"
    [[ ${name##*/} == *:* ]] && name=${name%:*}
    printf '%s@%s' "$name" "$digest"
  else
    printf '%s' "$reference"
  fi
}

resolve_image_manifest() {
  local image=$1 errors_copy=${2:-} manifest_file error_file pid elapsed=0 status=0
  manifest_file=$(mktemp /tmp/proxmenux-oci-inspect.XXXXXX)
  error_file="${manifest_file}.err"
  oci_log "Querying the registry for ${image} (${ARCH})"
  skopeo inspect --no-tags --override-os linux --override-arch "$ARCH" \
    "docker://${image}" >"$manifest_file" 2>"$error_file" &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep 2
    elapsed=$((elapsed + 2))
  done
  wait "$pid" || status=$?
  if (( status != 0 )); then
    [[ -z ${OCI_LOG:-} ]] || cat "$error_file" >>"$OCI_LOG"
    [[ -z $errors_copy ]] || cat "$error_file" >"$errors_copy"
    rm -f "$manifest_file" "$error_file"
    return "$status"
  fi
  oci_log "Manifest resolved in ${elapsed}s"
  cat "$manifest_file"
  rm -f "$manifest_file" "$error_file"
}

if [[ -n $RESUME_STATE ]]; then
  resume_start
else
if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]]; then
  ARCHIVE_PATH=$(jq -er '.archive' "$PROXMENUX_OCI_TRANSACTION")
  ARCHIVE_VOLUME=$ARCHIVE_PATH
  DIGEST=$(jq -er '.registry_digest' "$PROXMENUX_OCI_TRANSACTION")
  CREATED=""
  IMAGE_VERSION=""
  msg_ok "$(translate "Using the image verified by the transaction")"
else
SKOPEO_IMAGE_REF=$(skopeo_transport_reference "$IMAGE_REF")
if [[ $SKOPEO_IMAGE_REF != "$IMAGE_REF" ]]; then
  oci_log "Digest-pinned reference; Skopeo-compatible form: $SKOPEO_IMAGE_REF"
fi
msg_info "$(translate "Checking the image in the registry...")"
SAFE_APP=$(tr -cs 'a-zA-Z0-9._-' '_' <<<"$APP_ID" | sed 's/_$//')
SAVED_IMAGE=0
INSPECT_ERRORS=$(mktemp /tmp/proxmenux-oci-inspect-errors.XXXXXX)
if INSPECT=$(resolve_image_manifest "$SKOPEO_IMAGE_REF" "$INSPECT_ERRORS"); then
  rm -f "$INSPECT_ERRORS"
  DIGEST=$(jq -er '.Digest' <<<"$INSPECT")
  CREATED=$(jq -r '.Created // empty' <<<"$INSPECT")
  IMAGE_VERSION=$(jq -r '.Labels["org.opencontainers.image.version"] // .Labels.build_version // empty' <<<"$INSPECT")
  TOTAL_LAYER_BYTES=$(jq -r '[.LayersData[]?.Size] | add // 0' <<<"$INSPECT")
  TOTAL_LAYER_COUNT=$(jq -r '[.LayersData[]?] | length' <<<"$INSPECT")
else
  # A registry that answered and refused the image is reported as it is; only
  # one that cannot be reached lets a kept image stand in for it.
  REGISTRY_REFUSAL=""
  REGISTRY_REFUSAL=$(python3 "${SCRIPT_DIR}/oci_image_cache.py" registry-refusal "$INSPECT_ERRORS" \
    2>>"${OCI_LOG:-/dev/null}") || REGISTRY_REFUSAL=""
  rm -f "$INSPECT_ERRORS"
  [[ -z $REGISTRY_REFUSAL ]] \
    || die "$(translate "Could not resolve the OCI manifest of the image:") $IMAGE_REF. $REGISTRY_REFUSAL"
  # Without the registry, the image kept from an earlier installation of this
  # application and reference is installed, if there is one.
  PINNED_DIGEST=""
  [[ $SKOPEO_IMAGE_REF != *@sha256:* ]] || PINNED_DIGEST="sha256:${SKOPEO_IMAGE_REF##*@sha256:}"
  ARCHIVE_DIR=$(dirname "$(pvesm path "${TEMPLATE_STORAGE}:vztmpl/${SAFE_APP}_${ARCH}_0000000000000000.tar")")
  SAVED=$(python3 "${SCRIPT_DIR}/oci_image_cache.py" saved "$ARCHIVE_DIR" "$APP_ID" "$ARCH" "$IMAGE_REF" \
    ${PINNED_DIGEST:+"$PINNED_DIGEST"} 2>>"${OCI_LOG:-/dev/null}") \
    || die "$(translate "Could not resolve the OCI manifest of the image:") $IMAGE_REF"
  SAVED_IMAGE=1
  DIGEST=$(jq -er '.digest' <<<"$SAVED")
  CREATED=$(jq -r '.created' <<<"$SAVED")
  IMAGE_VERSION=""
  TOTAL_LAYER_BYTES=0
  TOTAL_LAYER_COUNT=0
  msg_warn "$(translate "The registry could not be reached; the image kept from an earlier installation is used.")"
fi
oci_log "Selected digest: $DIGEST"
DIGEST_SHORT=${DIGEST#sha256:}
DIGEST_SHORT=${DIGEST_SHORT:0:16}
msg_ok "$(translate "Image:") $IMAGE_REF (${IMAGE_VERSION:-sha256:${DIGEST_SHORT:0:12}})"
if [[ $SAVED_IMAGE == 1 ]]; then
  ARCHIVE_NAME=$(basename "$(jq -er '.archive' <<<"$SAVED")")
else
  ARCHIVE_NAME="${SAFE_APP}_${ARCH}_${DIGEST_SHORT}.tar"
fi
ARCHIVE_VOLUME="${TEMPLATE_STORAGE}:vztmpl/${ARCHIVE_NAME}"
ARCHIVE_PATH=$(pvesm path "$ARCHIVE_VOLUME")
mkdir -p "$(dirname "$ARCHIVE_PATH")"
# A killed installation that saved no record names no folder to the sweep:
# the folder this one uses is swept as well.
[[ ${SWEEP_LEFTOVERS:-0} != 1 ]] \
  || python3 "${SCRIPT_DIR}/oci_image_cache.py" leftovers "$(dirname "$ARCHIVE_PATH")" >>"${OCI_LOG:-/dev/null}" 2>&1 || true
# The image is copied by the digest that was inspected, never by a tag that
# may have moved since.
PULL_NAME=${SKOPEO_IMAGE_REF%@sha256:*}
[[ ${PULL_NAME##*/} != *:* ]] || PULL_NAME=${PULL_NAME%:*}

archive_is_inspected_image() {
  python3 "${SCRIPT_DIR}/oci_image_cache.py" matches "$1" "$ARCH" <<<"$INSPECT" 2>>"${OCI_LOG:-/dev/null}"
}

download_and_verify_archive() {
  local attempt=$1
  local partial_path="${ARCHIVE_PATH}.partial.$$"
  local download_log="${partial_path}.log"
  local copy_pid elapsed current_bytes process_bytes display_bytes current_mib total_mib
  local percentage copy_status started_layers last_bytes=-1 stalled_seconds=0
  local stall_timeout_seconds=180

  rm -f "$partial_path" "$download_log"
  oci_log "Downloading $IMAGE_REF by digest $DIGEST (attempt $attempt/2)"
  DOWNLOAD_PARTIAL=$partial_path
  DOWNLOAD_TMPDIR=$(mktemp -d "/var/tmp/proxmenux-oci-download-${VMID}.XXXXXX") || return 1
  TMPDIR=$DOWNLOAD_TMPDIR skopeo copy --override-os linux --override-arch "$ARCH" \
    --retry-times 3 --retry-delay 5s --image-parallel-copies 1 \
    "docker://${PULL_NAME}@${DIGEST}" "oci-archive:${partial_path}:${APP_ID}" \
    >"$download_log" 2>&1 &
  copy_pid=$!
  DOWNLOAD_PID=$copy_pid
  elapsed=0
  total_mib=$(( (TOTAL_LAYER_BYTES + 1048575) / 1048576 ))
  while kill -0 "$copy_pid" 2>/dev/null; do
    current_bytes=$(stat -c %s "$partial_path" 2>/dev/null || printf '0')
    process_bytes=$(awk '$1 == "rchar:" { print $2 }' "/proc/${copy_pid}/io" 2>/dev/null || printf '0')
    if (( process_bytes > current_bytes )); then
      current_bytes=$process_bytes
    fi
    if (( current_bytes > last_bytes )); then
      last_bytes=$current_bytes
      stalled_seconds=0
    else
      stalled_seconds=$((stalled_seconds + 2))
    fi
    started_layers=$(awk '/^Copying blob / { count++ } END { print count + 0 }' "$download_log" 2>/dev/null || printf '0')
    if (( TOTAL_LAYER_BYTES > 0 )); then
      display_bytes=$current_bytes
      if (( display_bytes >= TOTAL_LAYER_BYTES )); then
        display_bytes=$((TOTAL_LAYER_BYTES * 99 / 100))
      fi
      current_mib=$(( display_bytes / 1048576 ))
      percentage=$(( display_bytes * 100 / TOTAL_LAYER_BYTES ))
      if (( started_layers > TOTAL_LAYER_COUNT )); then
        started_layers=$TOTAL_LAYER_COUNT
      fi
      if (( percentage > 99 )); then
        percentage=99
      fi
      msg_progress "$(translate "Downloading the image:") ${current_mib} / ${total_mib} MiB (${percentage}%), $(translate "layers") ${started_layers}/${TOTAL_LAYER_COUNT}, ${elapsed}s"
    else
      current_mib=$(( current_bytes / 1048576 ))
      msg_progress "$(translate "Downloading the image:") ${current_mib} MiB, ${elapsed}s"
    fi
    if (( stalled_seconds >= stall_timeout_seconds )); then
      oci_log "The download made no progress for ${stall_timeout_seconds}s; cancelling this attempt"
      msg_warn "$(translate "The download stopped progressing; cancelling this attempt.")"
      kill "$copy_pid" 2>/dev/null || true
      sleep 2
      kill -9 "$copy_pid" 2>/dev/null || true
      break
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done

  copy_status=0
  wait "$copy_pid" || copy_status=$?
  DOWNLOAD_PID=""
  rm -rf -- "$DOWNLOAD_TMPDIR"
  DOWNLOAD_TMPDIR=""
  if (( copy_status != 0 )); then
    [[ -z ${OCI_LOG:-} ]] || cat "$download_log" >>"$OCI_LOG"
    rm -f "$partial_path" "$download_log"
    oci_log "The image download failed (exit code $copy_status)"
    return 1
  fi
  [[ -z ${OCI_LOG:-} ]] || cat "$download_log" >>"$OCI_LOG"
  rm -f "$download_log"
  msg_ok "$(translate "Image downloaded") ($(( ($(stat -c %s "$partial_path") + 1048575) / 1048576 )) MiB)"
  if ! archive_is_inspected_image "$partial_path"; then
    oci_log "The downloaded archive is not the inspected image $DIGEST"
    rm -f "$partial_path"
    return 1
  fi
  if ! oci_verify_archive "$partial_path"; then
    rm -f "$partial_path"
    return 1
  fi
  mv -f "$partial_path" "$ARCHIVE_PATH"
  DOWNLOAD_PARTIAL=""
  msg_ok "$(translate "Image integrity verified")"
  return 0
}

if [[ -s $ARCHIVE_PATH ]]; then
  oci_log "Verifying the cached image: $ARCHIVE_VOLUME"
  if [[ $SAVED_IMAGE == 0 ]] && ! archive_is_inspected_image "$ARCHIVE_PATH"; then
    oci_log "The cached archive is not the inspected image $DIGEST"
    msg_warn "$(translate "The cached image is damaged; it will be downloaded again.")"
    rm -f "$ARCHIVE_PATH"
  elif oci_verify_archive "$ARCHIVE_PATH"; then
    msg_ok "$(translate "Using the verified image from the cache")"
  else
    msg_warn "$(translate "The cached image is damaged; it will be downloaded again.")"
    rm -f "$ARCHIVE_PATH"
  fi
fi

if [[ ! -s $ARCHIVE_PATH ]]; then
  [[ $SAVED_IMAGE == 0 ]] \
    || die "$(translate "The kept image is damaged and the registry cannot be reached:") $IMAGE_REF"
  for attempt in 1 2; do
    download_and_verify_archive "$attempt" && break
    if (( attempt == 2 )); then
      die "$(translate "Could not obtain an intact image after two attempts")"
    fi
    msg_warn "$(translate "The image download did not complete correctly; downloading it again...")"
  done
fi
python3 "${SCRIPT_DIR}/oci_image_cache.py" note "$ARCHIVE_PATH" "$IMAGE_REF" 2>>"${OCI_LOG:-/dev/null}" \
  || oci_log "The image reference of the archive could not be noted"
fi

DESCRIPTION="proxmenux-instance=${INSTANCE_ID}"
UNPRIVILEGED=$(jq -r 'if .security | has("unprivileged") then .security.unprivileged else true end' "$DEPLOYMENT_FILE")
case "$UNPRIVILEGED" in
  true) UNPRIVILEGED_FLAG=1 ;;
  false) UNPRIVILEGED_FLAG=0 ;;
  *) die "$(translate "Invalid security.unprivileged value:") $UNPRIVILEGED" ;;
esac
if [[ $UNPRIVILEGED_FLAG == 0 ]] && \
   [[ $(jq -r '.security.privileged_acknowledged // false' "$DEPLOYMENT_FILE") != true ]]; then
  die "$(translate "The privileged deployment does not include the required explicit consent")"
fi
PVE_TAGS="${CATEGORY};oci"
if [[ $PROVIDER == linuxserver.io ]]; then
  PVE_TAGS="linuxserver;${PVE_TAGS}"
fi
PVE_TAGS="${PVE_TAGS};proxmenux"
NET="name=eth0,bridge=${BRIDGE},firewall=${FIREWALL},host-managed=1,ip=${IPV4},type=veth"
if [[ -n $GATEWAY ]]; then
  NET="${NET},gw=${GATEWAY}"
fi
oci_vlan_option vlan_tag || die "$(translate "The VLAN tag must be a number from 1 to 4094")"
NET="${NET}${OCI_VLAN_OPTION}"
if [[ -n $MAC_ADDRESS ]]; then
  [[ $MAC_ADDRESS =~ ^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$ ]] \
    || die "$(translate "Invalid MAC address:") $MAC_ADDRESS"
  NET="${NET},hwaddr=${MAC_ADDRESS}"
fi

CREATE_UNPRIVILEGED_FLAG=$UNPRIVILEGED_FLAG
if [[ $UNPRIVILEGED_FLAG == 0 ]]; then
  # Proxmox 9.2 cannot extract OCI archives directly as privileged LXCs.
  # Import with the standard idmap, unshift once while stopped, then switch the config.
  CREATE_UNPRIVILEGED_FLAG=1
fi
# Files kept in a volume are checked before anything is made.
if jq -e '(.proxmox.installer_profile.volume_files // []) | length > 0' "$TEMPLATE_FILE" >/dev/null; then
  oci_quiet python3 "$SCRIPT_DIR/oci_volume_files.py" check "$TEMPLATE_FILE" "$DEPLOYMENT_FILE" \
    || die "$(translate "Could not keep the files of the application in its data volume")"
fi
if jq -e 'any(.mounts[]?; .idmap != null and .idmap != "")' "$DEPLOYMENT_FILE" >/dev/null; then
  oci_quiet python3 "$SCRIPT_DIR/oci_mount_idmap.py" validate --deployment "$DEPLOYMENT_FILE" --template "$TEMPLATE_FILE" --archive "$ARCHIVE_PATH" \
    || die "$(translate "Could not validate the mount ID mapping")"
fi
CREATE_ARGS=(
  "$VMID" "$ARCHIVE_VOLUME"
  --hostname "$HOSTNAME"
  --rootfs "${ROOTFS_STORAGE}:${ROOTFS_SIZE}"
  --memory "$MEMORY"
  --swap "$SWAP"
  --unprivileged "$CREATE_UNPRIVILEGED_FLAG"
  --onboot "$ONBOOT"
  --description "$DESCRIPTION"
  --tags "$PVE_TAGS"
)
configure_cpu_allocation
CREATE_ARGS+=("${CPU_CREATE_ARGS[@]}")
if [[ -z $HOST_MONITOR ]]; then
  CREATE_ARGS+=(--net0 "$NET")
fi

OSTYPE=$(jq -r '.ostype // "auto-from-image"' "$DEPLOYMENT_FILE")
case "$OSTYPE" in
  auto-from-image) ;;
  unmanaged) CREATE_ARGS+=(--ostype unmanaged) ;;
  *) die "$(translate "Unsupported declarative ostype:") $OSTYPE" ;;
esac

if [[ -n $CPU_UNITS ]]; then
  [[ $CPU_UNITS =~ ^[0-9]+$ && $CPU_UNITS -ge 8 && $CPU_UNITS -le 10000 ]] \
    || die "$(translate "cpuunits must be between 8 and 10000")"
  CREATE_ARGS+=(--cpuunits "$CPU_UNITS")
fi

FEATURES=$(jq -r '.features | join(",")' "$DEPLOYMENT_FILE")
if [[ -n $FEATURES ]]; then
  CREATE_ARGS+=(--features "$FEATURES")
fi

# A guest created elsewhere while the image was downloaded takes the VMID first.
vmid_taken "$VMID" && die "$(translate "The VMID was taken during the installation:") $VMID"
# pct keeps the OCI Entrypoint/Cmd/Env/User/WorkingDir/StopSignal metadata.
msg_info "$(translate "Creating the container...")"
# Proxmox resolves the image User through /etc/passwd and /etc/group, even a
# numeric one, and cannot create the container from an image without them.
# Import compatibility is prepared before downtime by update/stack transactions.
# Fresh installs create their own short-lived copy; the registry archive stays intact.
CREATE_IMAGE_PATH=$ARCHIVE_PATH
if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]]; then
  CREATE_IMAGE_PATH=$(python3 "$SCRIPT_DIR/oci_layer_paths.py" journal "$ARCHIVE_PATH" "$PROXMENUX_OCI_TRANSACTION" 2>>"${OCI_LOG:-/dev/stderr}") \
    || die "$(translate "Cannot prepare the OCI archive:")"

fi
CREATE_ARGS[1]=$CREATE_IMAGE_PATH
# Active, prepared transactions reach the common wrapper with this exact
# validated source. It handles any numeric-user files without scanning paths
# again. Keep the legacy/fresh-install flow for callers without that proof.
if [[ -z ${PROXMENUX_OCI_TRANSACTION:-} ]] || ! jq -e 'has("import_image")' "$PROXMENUX_OCI_TRANSACTION" >/dev/null; then
  user_databases_rc=0
  missing_user_databases=$(python3 "$OCI_RUNTIME_RESOLVER" --user-databases "$CREATE_IMAGE_PATH" \
    2>>"${OCI_LOG:-/dev/stderr}") || user_databases_rc=$?
  if (( user_databases_rc == 3 )); then
    oci_log "The image declares a user but lacks: ${missing_user_databases}"
    # A numeric User is created from a copy with those files; the cached image
    # and its digest stay as they were downloaded.
    USER_DATABASES_ARCHIVE="${ARCHIVE_PATH%.tar}.user-databases.$$.tar"
    python3 "$OCI_RUNTIME_RESOLVER" --add-user-databases "$CREATE_IMAGE_PATH" "$USER_DATABASES_ARCHIVE" \
      >>"${OCI_LOG:-/dev/null}" 2>&1 \
      || die "$(translate "Proxmox VE cannot create a container from this image: it declares a user but does not include /etc/passwd and /etc/group. Nothing was created.")"
    CREATE_ARGS[1]=$USER_DATABASES_ARCHIVE
  fi
fi
create_status=0
oci_create_container "${CREATE_ARGS[@]}" || create_status=$?
# Proxmox gives up on an image whose os-release names a distribution it does
# not set up, such as a Docker Hardened Image (ID=dhi), and an explicit
# ostype does not stop its detection: only an unmanaged container skips it.
# Such an image is created once more as unmanaged, whose DNS and hosts files
# ProxMenux prepares itself.
if (( create_status != 0 )) && [[ $OSTYPE == auto-from-image ]] && [[ ! -e /etc/pve/lxc/${VMID}.conf ]]; then
  DETECTED_OSTYPE=$(python3 "$OCI_RUNTIME_RESOLVER" --pve-ostype "$CREATE_IMAGE_PATH" 2>>"${OCI_LOG:-/dev/stderr}") \
    || DETECTED_OSTYPE=""
  if [[ $DETECTED_OSTYPE =~ ^[a-z]+$ ]]; then
    oci_log "Proxmox could not detect the distribution of the image; creating it as: $DETECTED_OSTYPE"
    create_status=0
    oci_create_container "${CREATE_ARGS[@]}" --ostype "$DETECTED_OSTYPE" || create_status=$?
  fi
fi
[[ -z ${USER_DATABASES_ARCHIVE:-} ]] || rm -f "$USER_DATABASES_ARCHIVE"
(( create_status == 0 )) || die "$(translate "Could not create the container:") CT $VMID"
CT_CREATED=1
msg_ok "$(translate "Container created:") CT $VMID ($HOSTNAME)"

# pct destroy removed the guest firewall of the container this one replaces:
# it is back before anything starts, the check of the application included.
restore_transaction_firewall() {
  [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]] || return 0
  jq -e '.firewall_config | type == "string"' "$PROXMENUX_OCI_TRANSACTION" >/dev/null 2>&1 || return 0
  jq -j '.firewall_config' "$PROXMENUX_OCI_TRANSACTION" >"/etc/pve/firewall/${VMID}.fw" \
    || die "$(translate "Could not restore the container setting:") firewall"
  oci_log "Guest firewall of CT $VMID restored before its first start"
}
restore_transaction_firewall

CONF="/etc/pve/lxc/${VMID}.conf"
if [[ $UNPRIVILEGED_FLAG == 0 ]]; then
  msg_info "$(translate "Converting the container to privileged...")"
  mount_ct_rootfs
  oci_quiet python3 "$OCI_ROOTFS_UNSHIFTER" "/var/lib/lxc/${VMID}/rootfs" || {
    pct unmount "$VMID" >/dev/null 2>&1 || true
    die "$(translate "Could not convert the OCI rootfs to privileged")"
  }
  oci_quiet pct unmount "$VMID" \
    || die "$(translate "Could not unmount the container filesystem:") CT $VMID"
  sed -i -E 's/^unprivileged: 1$/unprivileged: 0/' "$CONF"
  grep -q '^unprivileged: 0$' "$CONF" \
    || die "$(translate "Could not enable the privileged profile before the first start")"
  msg_ok "$(translate "Container converted to privileged")"
fi
# What the user set in Proxmox on the root disk. A quota needs the privileged
# mode above.
ROOTFS_OPTIONS=$(proxmox_mount_options "$(jq -c '.rootfs.proxmox_options // {}' "$DEPLOYMENT_FILE")") \
  || die "$(translate "Unsupported mount options"): rootfs"
if [[ -n $ROOTFS_OPTIONS ]]; then
  ROOTFS_VALUE=$(pct config "$VMID" | awk 'index($0,"rootfs: ")==1 { print substr($0,9) }')
  [[ -n $ROOTFS_VALUE ]] || die "$(translate "Could not restore the container setting:") rootfs"
  oci_quiet pct set "$VMID" --rootfs "${ROOTFS_VALUE}${ROOTFS_OPTIONS}" \
    || die "$(translate "Could not restore the container setting:") rootfs"
fi
capture_volume_seeds
MOUNT_INDEX=0
# The application user starts as the image user and can be replaced by the
# oci-compose user, volume_owner, a user or group set in Proxmox and
# PUID/PGID-style variables, in that order.
APPLICATION_IDS=$(python3 "${SCRIPT_DIR}/oci_mount_idmap.py" application-ids \
  --deployment "$DEPLOYMENT_FILE" --template "$TEMPLATE_FILE" --config "$CONF" 2>>"${OCI_LOG:-/dev/stderr}") \
  || die "$(translate "Could not resolve the application user")"
IFS=$'\t' read -r CONTAINER_PUID CONTAINER_PGID <<<"$APPLICATION_IDS"
[[ $CONTAINER_PUID =~ ^[0-9]+$ && $CONTAINER_PGID =~ ^[0-9]+$ ]] \
  || die "$(translate "Could not resolve the application user")"
if [[ $UNPRIVILEGED_FLAG == 1 ]]; then
  HOST_ROOT_UID=100000
  HOST_ROOT_GID=100000
  HOST_BIND_UID=$((100000 + CONTAINER_PUID))
  HOST_BIND_GID=$((100000 + CONTAINER_PGID))
else
  HOST_ROOT_UID=0
  HOST_ROOT_GID=0
  HOST_BIND_UID=$CONTAINER_PUID
  HOST_BIND_GID=$CONTAINER_PGID
fi

SYSCTL_COUNT=$(jq '.security.sysctls? // [] | length' "$DEPLOYMENT_FILE")
NO_NEW_PRIVILEGES=$(jq -r '.security.options.no_new_privileges? // false' "$DEPLOYMENT_FILE")
if (( SYSCTL_COUNT > 0 )) || [[ $NO_NEW_PRIVILEGES == true ]]; then
  SYSCTL_INCLUDE="/etc/pve/proxmenux/${VMID}.sysctls"
  mkdir -p /etc/pve/proxmenux || die "$(translate "Could not create the ProxMenux folder in /etc/pve")"
  SYSCTL_TEMP=$(mktemp)
  while IFS=$'\t' read -r SYSCTL_NAME SYSCTL_VALUE; do
    [[ -n $SYSCTL_NAME ]] || continue
    [[ $SYSCTL_NAME =~ ^net\.(ipv4|ipv6)\.[A-Za-z0-9_.-]+$ ]] \
      || die "$(translate "Sysctl not namespaced or not valid:") $SYSCTL_NAME"
    [[ -n $SYSCTL_VALUE && $SYSCTL_VALUE != *$'\n'* && $SYSCTL_VALUE != *$'\r'* ]] \
      || die "$(translate "Invalid sysctl value:") $SYSCTL_NAME"
    printf 'lxc.sysctl.%s = %s\n' "$SYSCTL_NAME" "$SYSCTL_VALUE" >>"$SYSCTL_TEMP"
    oci_log "Network sysctl prepared: ${SYSCTL_NAME}=${SYSCTL_VALUE}"
  done < <(jq -r '.security.sysctls[]? | [.name,.value] | @tsv' "$DEPLOYMENT_FILE")
  # Proxmox does not take this setting in the configuration of a container.
  [[ $NO_NEW_PRIVILEGES != true ]] || printf 'lxc.no_new_privs = 1\n' >>"$SYSCTL_TEMP"
  [[ ! -L $SYSCTL_INCLUDE ]] || die "$(translate "The sysctl include is a link:") $SYSCTL_INCLUDE"
  # pmxcfs assigns its own permissions and rejects chmod.
  cat "$SYSCTL_TEMP" >"$SYSCTL_INCLUDE"
  rm -f "$SYSCTL_TEMP"
  set_lxc_directive "lxc.include" "$SYSCTL_INCLUDE"
  (( SYSCTL_COUNT == 0 )) || msg_ok "$(translate "Network sysctls prepared:") $SYSCTL_COUNT"
fi

REQUIRED_CAPABILITIES=$(jq -r '.security.required_capabilities? // [] | join(",")' "$DEPLOYMENT_FILE")
if [[ -n $REQUIRED_CAPABILITIES ]]; then
  msg_ok "$(translate "Compose capabilities validated in the LXC user namespace:") $REQUIRED_CAPABILITIES"
fi

APPARMOR_PROFILE=$(jq -r '.security.options.apparmor_profile? // empty' "$DEPLOYMENT_FILE")
SECCOMP_PROFILE=$(jq -r '.security.options.seccomp_profile? // empty' "$DEPLOYMENT_FILE")
SELINUX_LABEL_DISABLED=$(jq -r '.security.options.selinux_label_disabled? // false' "$DEPLOYMENT_FILE")
if [[ $(jq -r '.security.options.drop_all_capabilities? // false' "$DEPLOYMENT_FILE") == true ]]; then
  [[ -z $REQUIRED_CAPABILITIES ]] || die "$(translate "Capabilities cannot be kept and all dropped at the same time")"
  set_lxc_directive "lxc.cap.drop" ""
  set_lxc_directive "lxc.cap.keep" "none"
fi
if [[ -n $APPARMOR_PROFILE || -n $SECCOMP_PROFILE ]]; then
  [[ $(jq -r '.security.relaxation_acknowledged // false' "$DEPLOYMENT_FILE") == true ]] \
    || die "$(translate "The AppArmor/seccomp relaxation does not include the required consent")"
fi
if [[ -n $APPARMOR_PROFILE ]]; then
  [[ $APPARMOR_PROFILE == unconfined ]] \
    || die "$(translate "Unsupported OCI-LXC AppArmor profile:") $APPARMOR_PROFILE"
  set_lxc_directive "lxc.apparmor.profile" "unconfined"
fi
if [[ -n $SECCOMP_PROFILE ]]; then
  [[ $SECCOMP_PROFILE == unconfined ]] \
    || die "$(translate "Unsupported OCI-LXC seccomp profile:") $SECCOMP_PROFILE"
  # Every node reads this folder: a migrated container still finds its profile.
  SECCOMP_PROFILE_FILE="/etc/pve/proxmenux/${VMID}.seccomp"
  mkdir -p /etc/pve/proxmenux || die "$(translate "Could not create the ProxMenux folder in /etc/pve")"
  # pmxcfs assigns its own permissions.
  printf '2\ndenylist\n[all]\n' >"$SECCOMP_PROFILE_FILE"
  set_lxc_directive "lxc.seccomp.profile" "$SECCOMP_PROFILE_FILE"
fi
if [[ $SELINUX_LABEL_DISABLED == true ]]; then
  oci_log "label:disable kept as metadata; Proxmox uses AppArmor, not SELinux, for this LXC"
fi
# Gives the application access to a host directory that belongs to someone
# else, with an ACL: the owner and the permissions of what is there stay as
# they are, and the owner of the directory keeps access to what the
# application creates in it. The rule names the identity the application
# writes with and, in an unprivileged container, its root user as well, which
# is who lists the folders and answers the access checks of an NFS client.
# The ZFS datasets under a directory that do not keep POSIX ACLs: the one
# that holds it and those mounted inside it. Nothing off ZFS.
zfs_datasets_without_acl() {
  local source=$1 dataset name mountpoint acltype
  command -v zfs >/dev/null 2>&1 || return 0
  [[ $(findmnt -n -o FSTYPE -T "$source" 2>/dev/null) == zfs ]] || return 0
  dataset=$(findmnt -n -o SOURCE -T "$source" 2>/dev/null)
  [[ -n $dataset ]] || return 0
  while IFS=$'\t' read -r name mountpoint acltype; do
    [[ $name == "$dataset" || $mountpoint == "$source" || $mountpoint == "${source%/}"/* ]] || continue
    [[ $acltype == off || $acltype == noacl ]] && printf '%s\n' "$name"
  done < <(zfs list -H -r -t filesystem -o name,mountpoint,acltype "$dataset" 2>/dev/null)
  return 0
}

ACL_DATASETS=()
grant_shared_access() {
  local source=$1 owner group triplet spec default_spec dataset
  if ! command -v setfacl >/dev/null 2>&1 || ! command -v getfacl >/dev/null 2>&1; then
    # A host installed on ZFS does not bring the ACL tools.
    oci_log "Installing the acl package to grant access to $source"
    DEBIAN_FRONTEND=noninteractive apt-get install -y acl >>"${OCI_LOG:-/dev/null}" 2>&1 || return 1
  fi
  spec="u:${HOST_BIND_UID}:rwX,g:${HOST_BIND_GID}:rwX"
  default_spec="d:u:${HOST_BIND_UID}:rwx,d:g:${HOST_BIND_GID}:rwx"
  if [[ $HOST_ROOT_UID != 0 ]]; then
    spec="${spec},u:${HOST_ROOT_UID}:rwX,g:${HOST_ROOT_GID}:rwX"
    default_spec="${default_spec},d:u:${HOST_ROOT_UID}:rwx,d:g:${HOST_ROOT_GID}:rwx"
  fi
  # Granted already: an update or a modification installs the container again.
  if getfacl -cpn "$source" 2>/dev/null | grep -q "^user:${HOST_BIND_UID}:rwx" \
     && getfacl -cpn "$source" 2>/dev/null | grep -q "^default:user:${HOST_BIND_UID}:rwx" \
     && { [[ $HOST_ROOT_UID == 0 ]] || getfacl -cpn "$source" 2>/dev/null | grep -q "^user:${HOST_ROOT_UID}:rwx"; }; then
    return 0
  fi
  # A ZFS dataset keeps no ACL until it is told to; the installer said so
  # before the user granted the access. The modes of its files stay. Access
  # granted already leaves the datasets as they are.
  snapshot_access_rules "$source" \
    || oci_log "The access rules of $source could not be saved; a rollback cannot put them back"
  while IFS= read -r dataset; do
    [[ -n $dataset ]] || continue
    oci_log "Turning on POSIX ACLs on the ZFS dataset $dataset"
    note_zfs_acl_setting "$dataset"
    zfs set acltype=posixacl xattr=sa "$dataset" >>"${OCI_LOG:-/dev/null}" 2>&1 || return 1
    ACL_DATASETS+=("$dataset")
  done < <(zfs_datasets_without_acl "$source")
  owner=$(stat -c '%u' "$source") || return 1
  group=$(stat -c '%g' "$source") || return 1
  if [[ $owner != 0 && $owner != "$HOST_BIND_UID" ]]; then
    default_spec="${default_spec},d:u:${owner}:rwx"
  fi
  if [[ $group != 0 && $group != "$HOST_BIND_GID" ]]; then
    triplet=$(stat -c '%A' "$source")
    triplet=${triplet:4:3}
    triplet=${triplet//s/x}
    triplet=${triplet//S/-}
    default_spec="${default_spec},d:g:${group}:${triplet}"
  fi
  setfacl -R -P -m "$spec" "$source" 2>>"${OCI_LOG:-/dev/null}" || return 1
  find "$source" -xdev -type d -exec setfacl -m "$default_spec" {} + 2>>"${OCI_LOG:-/dev/null}" || return 1
}

MOUNT_ENTRIES=$(jq '.mounts | if type == "array" then length else 0 end' "$DEPLOYMENT_FILE")
MOUNT_NOTES=()
MOUNT_WARNINGS=()
# Host directories this run creates: only these take the owner and mode of a
# volume preparation. One that was there keeps its own.
CREATED_HOST_SOURCES=()
if (( MOUNT_ENTRIES > 0 )); then
  msg_info "$(translate "Adding the mount points...")"
fi
while IFS=$'\t' read -r TYPE TARGET SOURCE SIZE BACKUP READ_ONLY CREATE_IF_MISSING GRANT_ACCESS; do
  [[ -n $TYPE ]] || continue
  [[ $TARGET == /* && $TARGET != *","* ]] || die "$(translate "Invalid container path:") $TARGET"
  IDMAP=$(jq -r --arg target "$TARGET" '[.mounts[] | select(.container_path == $target) | .idmap] | first // empty' "$DEPLOYMENT_FILE")
  IDMAP_OPT=""
  [[ -z $IDMAP ]] || IDMAP_OPT=",idmap=${IDMAP}"
  # What the user set in Proxmox on this mount, as it was set.
  PROXMOX_OPT=$(proxmox_mount_options "$(jq -c --arg target "$TARGET" \
    '[.mounts[] | select(.container_path == $target)] | first | .proxmox_options // {}' "$DEPLOYMENT_FILE")") \
    || die "$(translate "Unsupported mount options"): $TARGET"
  MOUNT_BIND_UID=$HOST_BIND_UID
  MOUNT_BIND_GID=$HOST_BIND_GID
  if [[ -n $IDMAP && ! -e $SOURCE && $CREATE_IF_MISSING == true ]]; then
    OWNERS=$(python3 "$SCRIPT_DIR/oci_mount_idmap.py" owners --deployment "$DEPLOYMENT_FILE" --template "$TEMPLATE_FILE" --config "$CONF" --target "$TARGET") \
      || die "$(translate "Could not validate the mount ID mapping")"
    IFS=$'\t' read -r MOUNT_BIND_UID MOUNT_BIND_GID <<<"$OWNERS"
  fi
  RO_OPT=""
  [[ $READ_ONLY == true ]] && RO_OPT=",ro=1"
  if [[ $TYPE == managed-volume ]]; then
    if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]]; then
      REUSE_KEY=$(jq -r --arg path "$TARGET" \
        '.transaction_reuse_mounts[]? | select(.container_path == $path) | .key' "$DEPLOYMENT_FILE")
      if [[ -n $REUSE_KEY ]]; then
        REUSE_VMID=$(jq -er '.transaction_source_vmid' "$DEPLOYMENT_FILE")
        oci_quiet pct move-volume "$REUSE_VMID" "$REUSE_KEY" --target-vmid "$VMID" \
          --target-volume "mp${MOUNT_INDEX}" \
          || die "$(translate "Could not reuse the persistent disk:") $TARGET"
        MP_VALUE=$(pct config "$VMID" | awk -v key="mp${MOUNT_INDEX}: " \
          'index($0,key)==1 { print substr($0,length(key)+1) }')
        REUSED_VOLUME=${MP_VALUE%%,*}
        [[ -n $REUSED_VOLUME ]] || die "$(translate "Cannot verify the reused disk:") $TARGET"
        oci_quiet pct set "$VMID" "--mp${MOUNT_INDEX}" \
          "${REUSED_VOLUME},mp=${TARGET},backup=${BACKUP}${RO_OPT}${PROXMOX_OPT}" \
          || die "$(translate "Could not add the mount point:") $TARGET"
        oci_log "Persistent disk reused: $TARGET"
        MOUNT_NOTES+=("$(translate "Persistent disk reused:") $TARGET")
        MOUNT_INDEX=$((MOUNT_INDEX + 1))
        continue
      fi
    fi
    # A disk reused above keeps its size; one created new takes whole GiB.
    [[ $SIZE =~ ^[0-9]+$ ]] || die "$(translate "Invalid volume size:") $TARGET"
    MP_VALUE="${SOURCE}:${SIZE},mp=${TARGET},backup=${BACKUP}${RO_OPT}${PROXMOX_OPT}"
  elif [[ $TYPE == host-bind ]]; then
    [[ $SOURCE == /* && $SOURCE != *","* ]] || die "$(translate "Invalid host path:") $SOURCE"
    SOURCE_CREATED=0
    if [[ ! -e $SOURCE && $CREATE_IF_MISSING == true ]]; then
      REFUSAL=$(python3 "${SCRIPT_DIR}/oci_host_mounts.py" refuse-unmounted "$SOURCE" 2>&1) \
        || die "${REFUSAL:-$(translate "Could not check the host directory:") $SOURCE}"
      note_created_directories "$SOURCE"
      install -d -m 0775 -o "$MOUNT_BIND_UID" -g "$MOUNT_BIND_GID" "$SOURCE"
      CREATED_HOST_SOURCES+=("$SOURCE")
      SOURCE_CREATED=1
      oci_log "Shared directory created: $SOURCE (uid=$MOUNT_BIND_UID gid=$MOUNT_BIND_GID)"
      MOUNT_NOTES+=("$(translate "Shared directory created:") $SOURCE")
    fi
    [[ -e $SOURCE ]] || die "$(translate "The host bind source does not exist:") $SOURCE"
    if [[ -d $SOURCE && $GRANT_ACCESS == true ]]; then
      if grant_shared_access "$SOURCE"; then
        oci_log "Access granted with an ACL: $SOURCE (uid=$HOST_BIND_UID gid=$HOST_BIND_GID)"
        MOUNT_NOTES+=("$(translate "Access granted to the application on:") $SOURCE")
      else
        oci_log "Could not grant access with an ACL: $SOURCE"
        MOUNT_WARNINGS+=("$(translate "Access could not be granted completely; the application may be unable to write to:") $SOURCE")
      fi
      if (( ${#ACL_DATASETS[@]} )); then
        MOUNT_NOTES+=("$(translate "ACL support turned on for the ZFS dataset:") ${ACL_DATASETS[*]}")
        ACL_DATASETS=()
      fi
    elif [[ -d $SOURCE && $SOURCE_CREATED == 0 && $READ_ONLY != true && -z $IDMAP ]]; then
      # An existing directory keeps its owner: tell when the application
      # cannot write to it as the user it runs as, known only here.
      WRITE_UID=$HOST_BIND_UID
      WRITE_GID=$HOST_BIND_GID
      WRITE_STRATEGY=$(jq -r --arg target "$TARGET" '[.proxmox.installer_profile.volume_preparations[]?
          | select(.container_path == $target and ((.only_when_mount_type // "host-bind") == "host-bind"))
          | .owner_strategy] | first // empty' "$TEMPLATE_FILE")
      if [[ $WRITE_STRATEGY == mapped-root ]]; then
        WRITE_UID=$HOST_ROOT_UID
        WRITE_GID=$HOST_ROOT_GID
      fi
      # One the previous application user owns follows the new one with its
      # volume preparation.
      if ! { [[ $WRITE_STRATEGY == mapped-application-user ]] && owned_by_previous_application_user "$SOURCE"; } \
          && WRITE_WARNING=$(python3 "${SCRIPT_DIR}/oci_host_mounts.py" unwritable "$SOURCE" "$TARGET" \
          "$WRITE_UID" "$WRITE_GID" 2>>"${OCI_LOG:-/dev/null}"); then
        oci_log "The application cannot write to the existing host directory: $SOURCE (uid=$WRITE_UID gid=$WRITE_GID)"
        MOUNT_WARNINGS+=("$WRITE_WARNING")
      fi
    fi
    if [[ -d $SOURCE ]]; then
      if [[ -n ${PROXMENUX_OCI_TRANSACTION:-} ]]; then
        python3 "${SCRIPT_DIR}/oci_instance_transaction.py" --root "$INSTANCE_ROOT" \
          pin-host-source "$VMID" --journal "$PROXMENUX_OCI_TRANSACTION" --source "$SOURCE"
      fi
      MP_VALUE="${SOURCE},mp=${TARGET},backup=0${RO_OPT}${IDMAP_OPT}${PROXMOX_OPT}"
    elif [[ -f $SOURCE ]]; then
      [[ $SOURCE != *[[:space:]]* && $TARGET != *[[:space:]]* ]] \
        || die "$(translate "File bind mounts do not support spaces:") $SOURCE -> $TARGET"
      prepare_file_mount_target "$TARGET"
      TARGET=$PREPARED_FILE_TARGET
      TARGET_RELATIVE=${TARGET#/}
      FILE_OPTIONS="bind,create=file"
      [[ $READ_ONLY == true ]] && FILE_OPTIONS="${FILE_OPTIONS},ro"
      printf 'lxc.mount.entry: %s %s none %s 0 0\n' \
        "$SOURCE" "$TARGET_RELATIVE" "$FILE_OPTIONS" >>"$CONF"
      continue
    else
      die "$(translate "The host bind source is not a regular file or directory:") $SOURCE"
    fi
  else
    die "$(translate "Unsupported mount type:") $TYPE"
  fi
  oci_quiet pct set "$VMID" "--mp${MOUNT_INDEX}" "$MP_VALUE" \
    || die "$(translate "Could not add the mount point:") $TARGET"
  MOUNT_INDEX=$((MOUNT_INDEX + 1))
done < <(jq -r '.mounts[] | [.type,.container_path,.source,(.size_gb // "-"),(.backup | if . then 1 else 0 end),.read_only,(.create_if_missing // false),(.grant_access // false)] | @tsv' "$DEPLOYMENT_FILE")
if (( MOUNT_ENTRIES > 0 )); then
  msg_ok "$(translate "Mount points added:") $MOUNT_ENTRIES"
fi
for MOUNT_NOTE in ${MOUNT_NOTES[@]+"${MOUNT_NOTES[@]}"}; do
  msg_ok "$MOUNT_NOTE"
done
for MOUNT_WARNING in ${MOUNT_WARNINGS[@]+"${MOUNT_WARNINGS[@]}"}; do
  msg_warn "$MOUNT_WARNING"
done

DEVICE_INDEX=0
RESOLVED_CHARACTER_DEVICES=()
NVIDIA_RUNTIME_CONFIGURED=0
NVIDIA_GID_ENV=""
NVIDIA_DEVICE_COUNT=0
USB_DEVICE_COUNT=0
while IFS= read -r DEVICE_ENCODED; do
  [[ -n $DEVICE_ENCODED ]] || continue
  DEVICE=$(printf '%s' "$DEVICE_ENCODED" | base64 -d)
  DEVICE_KIND=$(jq -r '.kind // "character-device"' <<<"$DEVICE")
  DEVICE_GID_ENV=$(jq -r '.append_host_device_gid_to_environment // empty' <<<"$DEVICE")
  CONTAINER_GID=$(jq -r '.container_gid // empty' <<<"$DEVICE")
  if [[ $DEVICE_KIND == nvidia-runtime ]]; then
    NVIDIA_GID_ENV=$DEVICE_GID_ENV
    if (( NVIDIA_RUNTIME_CONFIGURED == 0 )); then
      NVIDIA_FIRST_INDEX=$DEVICE_INDEX
      configure_nvidia_runtime
      NVIDIA_DEVICE_COUNT=$((DEVICE_INDEX - NVIDIA_FIRST_INDEX))
    fi
    continue
  fi
  if [[ $DEVICE_KIND == usb ]]; then
    # Found by its identity, not by its node: written after the loop.
    USB_DEVICE_COUNT=$((USB_DEVICE_COUNT + 1))
    continue
  fi
  HOST_PATH=$(jq -er '.host_path' <<<"$DEVICE")
  CONTAINER_PATH=$(jq -er '.container_path' <<<"$DEVICE")
  MODE=$(jq -er '.mode' <<<"$DEVICE")
  DENY_WRITE=$(jq -r '.deny_write | if . then 1 else 0 end' <<<"$DEVICE")
  GID_STRATEGY=$(jq -er '.gid_strategy' <<<"$DEVICE")
  [[ $HOST_PATH == /dev/* && $HOST_PATH == "$CONTAINER_PATH" ]] \
    || die "$(translate "The device must keep its /dev path inside the LXC:") $HOST_PATH"
  case "$DEVICE_KIND" in
    character-device)
      DEVICE_UID=$(jq -r '.uid // empty' <<<"$DEVICE")
      add_character_device "$HOST_PATH" "$MODE" "$GID_STRATEGY" "$DENY_WRITE" "$DEVICE_UID" "$CONTAINER_GID"
      if [[ -n $DEVICE_GID_ENV ]]; then
        append_deployment_environment_csv "$DEVICE_GID_ENV" "$(stat -c '%g' "$HOST_PATH")"
      fi
      ;;
    block-device)
      DEVICE_UID=$(jq -r '.uid // empty' <<<"$DEVICE")
      add_device "$HOST_PATH" block "$MODE" "$GID_STRATEGY" "$DENY_WRITE" "$DEVICE_UID" "$CONTAINER_GID"
      if [[ -n $DEVICE_GID_ENV ]]; then
        append_deployment_environment_csv "$DEVICE_GID_ENV" "$(stat -c '%g' "$HOST_PATH")"
      fi
      ;;
    character-device-tree)
      [[ -d $HOST_PATH ]] || die "$(translate "The device directory does not exist:") $HOST_PATH"
      FOUND_TREE_DEVICE=0
      while IFS= read -r TREE_DEVICE; do
        [[ -n $TREE_DEVICE ]] || continue
        add_character_device "$TREE_DEVICE" "$MODE" "$GID_STRATEGY" "$DENY_WRITE" "" "$CONTAINER_GID"
        FOUND_TREE_DEVICE=1
      done < <(find "$HOST_PATH" -print 2>/dev/null | while IFS= read -r path; do
        [[ -c $path && ! -L $path ]] && printf '%s\n' "$path"
      done | sort)
      (( FOUND_TREE_DEVICE == 1 )) \
        || die "$(translate "The directory contains no character devices:") $HOST_PATH"
      ;;
    *) die "$(translate "Unsupported device type:") $DEVICE_KIND" ;;
  esac
done < <(jq -r '.devices[]? | @base64' "$DEPLOYMENT_FILE")
if (( USB_DEVICE_COUNT > 0 )); then
  oci_quiet python3 "${SCRIPT_DIR}/oci_usb_passthrough.py" apply "$VMID" "$DEPLOYMENT_FILE" --instance "$INSTANCE_ID" \
    || die "$(translate "Could not add the USB devices to the container")"
fi
if (( DEVICE_INDEX - NVIDIA_DEVICE_COUNT + USB_DEVICE_COUNT > 0 )); then
  msg_ok "$(translate "Devices added to the container:") $((DEVICE_INDEX - NVIDIA_DEVICE_COUNT + USB_DEVICE_COUNT))"
fi

apply_native_device_permissions

# PVE represents the public env property as repeated native LXC runtime lines.
# Merge only Compose overrides while the newly-created CT is stopped.
while IFS=$'\t' read -r NAME ENCODED; do
  VALUE=$(printf '%s' "$ENCODED" | base64 -d)
  set_runtime_environment "$NAME" "$VALUE"
done < <(jq -r '.environment[] | [.name, (.value | @base64)] | @tsv' "$DEPLOYMENT_FILE")

prepare_managed_format_directories() {
  local rootfs=$1 preparation_failed=0
  # Stack members receive their real mounts later in attach_mounts().
  [[ $(jq -r '.stack_managed // false' "$DEPLOYMENT_FILE") != true ]] || return 0
  (( MOUNT_ENTRIES > 0 )) || return 0
  mount_ct_rootfs
  oci_quiet python3 "${SCRIPT_DIR}/oci_managed_volumes.py" prepare "$rootfs" "$DEPLOYMENT_FILE" \
    || preparation_failed=1
  oci_quiet pct unmount "$VMID" || preparation_failed=1
  (( preparation_failed == 0 )) \
    || die "$(translate "Could not add the mount point:") CT $VMID"
}

# An update puts back what the old container kept in the rootfs for the data
# paths its image declares, before anything else is prepared or started.
restore_carried_rootfs() {
  local carry_failed=0
  jq -e '.transaction_rootfs_carry != null' "$DEPLOYMENT_FILE" >/dev/null || return 0
  mount_ct_rootfs
  oci_quiet python3 "${SCRIPT_DIR}/oci_rootfs_carry.py" restore "/var/lib/lxc/${VMID}/rootfs" "$DEPLOYMENT_FILE" \
    || carry_failed=1
  oci_quiet pct unmount "$VMID" || carry_failed=1
  (( carry_failed == 0 )) \
    || die "$(translate "The data of the rootfs could not be kept for the new container")"
}

# A file the recipe keeps in a data volume, such as a settings file the
# application writes next to its code, is reached through a link. The volume
# starts with the file of the image, or with the one the old container kept.
# A volume the host cannot write to leaves the file in the rootfs.
# It runs once the new volumes hold the data of the image, so the file is
# never what makes a new volume look used.
link_volume_files() {
  local link_failed=0 notices kind path target
  local -a filled=()
  jq -e '(.proxmox.installer_profile.volume_files // []) | length > 0' "$TEMPLATE_FILE" >/dev/null || return 0
  for target in "${VOLUME_SEEDED_NOW[@]}"; do
    filled+=(--filled-from-image "$target")
  done
  mount_ct_rootfs
  notices=$(python3 "${SCRIPT_DIR}/oci_volume_files.py" link "${filled[@]}" "/var/lib/lxc/${VMID}/rootfs" \
    "$TEMPLATE_FILE" "$DEPLOYMENT_FILE" 2>>"${OCI_LOG:-/dev/null}") || link_failed=1
  oci_quiet pct unmount "$VMID" || link_failed=1
  (( link_failed == 0 )) \
    || die "$(translate "Could not keep the files of the application in its data volume")"
  while IFS=$'\t' read -r kind path; do
    case $kind in
      kept-previous)
        msg_warn "$(translate "The data volume already held a different copy of a settings file. The application uses the file of its container, and the copy found in the volume is kept at:") $path" ;;
      not-linked)
        msg_warn "$(translate "The data volume cannot be written to from the host, so this file stays inside the container:") $path" ;;
    esac
  done <<<"$notices"
}

restore_carried_rootfs
prepare_managed_format_directories "/var/lib/lxc/${VMID}/rootfs"
prepare_unmanaged_network_files
apply_extra_hosts
apply_installer_profile
apply_lxc_overrides
link_volume_files
# Render tmpfs entries after the image and installer profile have set the
# effective LXC init uid/gid. The same renderer validates and records them.
TMPFS_CONFIG=$(mktemp)
python3 "${SCRIPT_DIR}/oci_runtime_settings.py" --render-tmpfs "$DEPLOYMENT_FILE" "$CONF" \
  >"$TMPFS_CONFIG" || { rm -f "$TMPFS_CONFIG"; die "$(translate "Could not configure the tmpfs mounts")"; }
cat "$TMPFS_CONFIG" >>"$CONF"
rm -f "$TMPFS_CONFIG"
ensure_runtime_home
apply_rlimits
apply_host_monitor
apply_kept_settings

# Recreated stack members retain their owned pre-init routes. Append rather
# than replacing lxc.include: other managed runtime includes must survive.
if jq -e '.stack_public_routes != null' "$DEPLOYMENT_FILE" >/dev/null; then
  ROUTE_INCLUDE=$(python3 "${SCRIPT_DIR}/oci_stack_public_routes.py" install "$VMID" \
    --deployment "$DEPLOYMENT_FILE" --installation-id "$INSTANCE_ID") \
    || die "$(translate "Managed public route installation failed")"
  [[ -n "$ROUTE_INCLUDE" ]] || die "$(translate "Managed public route include is missing")"
  grep -Fxq "$ROUTE_INCLUDE" "$CONF" || printf '%s\n' "$ROUTE_INCLUDE" >>"$CONF"
fi

while IFS= read -r REPAIR_ENCODED; do
  [[ -n $REPAIR_ENCODED ]] || continue
  run_pre_start_repair "$(printf '%s' "$REPAIR_ENCODED" | base64 -d)"
done < <(jq -r '.proxmox.installer_profile.pre_start_repairs[]? | @base64' "$TEMPLATE_FILE")

DEPLOYMENT_ENVIRONMENT=$(jq -c '.environment // []' "$DEPLOYMENT_FILE")
CREDENTIALS=$(jq -c --argjson environment "$DEPLOYMENT_ENVIRONMENT" '
  def env_value($name):
    [$environment[]? | select(.name == $name) | .value] | last // null;
  [.first_run.credentials[]? |
    if .username_environment? then
      .username = (env_value(.username_environment) // .username)
    else . end |
    if .password_environment? then
      .password = (env_value(.password_environment) // .password)
    else . end |
    del(.username_environment, .password_environment)
  ]
' "$TEMPLATE_FILE")
RUNTIME_CREDENTIALS=$(jq '[.[] | select(.retrieval.method? == "container-console-pattern")] | length' <<<"$CREDENTIALS")

# A host directory is mounted with what the host has mounted inside it. Written
# once every mount point is set and after the host monitor profile, which
# clears the mount hooks.
python3 "${SCRIPT_DIR}/oci_nested_mounts.py" follow "$VMID" \
  || die "$(translate "Could not add the mount point:") CT $VMID"

# The console of the container is kept as its log, the way `docker logs` keeps
# it, and the Proxmox console opens a shell when the image has one. Both are
# set before the configuration is recorded, so the record carries them and an
# update, which rebuilds the container through this installer, sets them again.
# The first-boot credentials are read from the same log.
CONSOLE_STATE=$(python3 "${SCRIPT_DIR}/oci_console.py" configure "$VMID") \
  || die "$(translate "The console of the container could not be configured")"
RUNTIME_CONSOLE_LOG=$(jq -r '.log' <<<"$CONSOLE_STATE")

# A variable that holds the application's own address takes the one of the
# container: the fixed one, or the one DHCP gives it. That one is asked for
# with the application not started yet, so that its first start already has it.
OWN_ADDRESS_MARK='@CONTAINER_ADDRESS@'
OWN_ADDRESS=""
apply_own_address() {
  local names name value original inert="" candidate started
  names=$(jq -r --arg mark "$OWN_ADDRESS_MARK" \
    '.environment[]? | select(.value | contains($mark)) | .name' "$DEPLOYMENT_FILE")
  [[ -n $names ]] || return 0
  msg_info "$(translate "Waiting for the network address...")"
  if [[ -n ${HOST_MONITOR:-} ]]; then
    OWN_ADDRESS=$HOST_MONITOR_IP
  elif [[ -n $STATIC_IPV4 ]]; then
    OWN_ADDRESS=$STATIC_IPV4
  else
    mount_ct_rootfs
    for candidate in /bin/sleep /usr/bin/sleep; do
      if [[ -e /var/lib/lxc/${VMID}/rootfs${candidate} || -L /var/lib/lxc/${VMID}/rootfs${candidate} ]]; then
        inert=$candidate
        break
      fi
    done
    oci_quiet pct unmount "$VMID" || true
    if [[ -z $inert ]]; then
      oci_log "The image has no sleep command to wait for the DHCP address with"
      die "$(translate "No LAN address was obtained")"
    fi
    original=$(pct config "$VMID" | sed -n 's/^entrypoint: //p')
    oci_quiet pct set "$VMID" --entrypoint "$inert 120" \
      || die "$(translate "Could not set the container entrypoint")"
    oci_quiet pct start "$VMID" || die "$(translate "The container could not be started:") CT $VMID"
    started=$SECONDS
    while (( SECONDS - started < 60 )); do
      OWN_ADDRESS=$(own_ipv4 2>/dev/null) \
        || OWN_ADDRESS=$(lxc-info -n "$VMID" -iH 2>/dev/null | grep -m1 -E '^[0-9]+\.' || true)
      [[ -n $OWN_ADDRESS ]] && break
      sleep 0.5
    done
    oci_quiet pct stop "$VMID" || die "$(translate "The container could not be started:") CT $VMID"
    if [[ -n $original ]]; then
      oci_quiet pct set "$VMID" --entrypoint "$original" || die "$(translate "Could not set the container entrypoint")"
    else
      oci_quiet pct set "$VMID" --delete entrypoint || die "$(translate "Could not set the container entrypoint")"
    fi
  fi
  [[ $OWN_ADDRESS =~ ^[0-9]+(\.[0-9]+){3}$ ]] || die "$(translate "No LAN address was obtained")"
  while IFS= read -r name; do
    value=$(jq -r --arg name "$name" '[.environment[] | select(.name == $name) | .value] | last' "$DEPLOYMENT_FILE")
    set_runtime_environment "$name" "${value//$OWN_ADDRESS_MARK/$OWN_ADDRESS}"
  done <<<"$names"
  msg_ok "$(translate "IP address:") $OWN_ADDRESS"
}
apply_own_address

# An application whose first process does not handle the stop signal of
# Proxmox starts behind a minimal init that does, when the operation that
# rebuilds it found so; otherwise with its own start command. The state tells
# the check after the first start what it can still do.
HALT_RELAY_STATE=not-applicable
apply_halt_relay() {
  local shell=no sh_path="" current
  current=$(pct config "$VMID" | sed -n 's/^entrypoint: //p')
  [[ -n $current ]] || return 0
  if [[ $(jq -r '.halt_relay // false' "$DEPLOYMENT_FILE") == true ]] \
      || [[ $START_AFTER == 1 && $HAOS_HEALTHCHECK == 0 && $(jq -r '.stack_managed // false' "$DEPLOYMENT_FILE") != true ]]; then
    mount_ct_rootfs
    sh_path=$(rootfs_path "/var/lib/lxc/${VMID}/rootfs" /bin/sh) || sh_path=""
    if [[ -n $sh_path && -f $sh_path && -x $sh_path ]]; then
      shell=yes
    fi
    oci_quiet pct unmount "$VMID" || true
  fi
  HALT_RELAY_STATE=$(python3 "${SCRIPT_DIR}/oci_halt_relay.py" prepare "$VMID" \
    --deployment "$DEPLOYMENT_FILE" --shell "$shell" 2>>"${OCI_LOG:-/dev/stderr}") \
    || die "$(translate "Could not set the container entrypoint")"
  oci_log "Stop signal init: $HALT_RELAY_STATE"
}
apply_halt_relay

oci_log "Configuration created for CT $VMID"
PASSWORD_STATE=""
if [[ $START_AFTER == 1 ]]; then
  [[ $HAOS_HEALTHCHECK == 0 ]] || PRESERVE_FAILED_CT=1
  msg_info "$(translate "Starting the container...")"
  if ! oci_quiet pct start "$VMID"; then
    [[ $HALT_RELAY_STATE == wrapped ]] || die "$(translate "The container could not be started:") CT $VMID"
    oci_log "The container did not start behind the init"
    halt_relay_fallback
  fi
  # Behind the init, an application that stops at once starts again with its
  # own command before anything is read from it.
  [[ $HALT_RELAY_STATE != wrapped ]] || ready_step first_start_steady
  verify_host_monitor
  if (( RUNTIME_CREDENTIALS > 0 )); then
    while IFS= read -r encoded; do
      [[ -n $encoded ]] || continue
      credential=$(printf '%s' "$encoded" | base64 -d)
      credential_label=$(jq -r '.label' <<<"$credential")
      credential_pattern=$(jq -r '.retrieval.pattern // empty' <<<"$credential")
      credential_timeout=$(jq -r '.retrieval.timeout_seconds // 90' <<<"$credential")
      if [[ -z $credential_pattern ]]; then
        case "$(jq -r '.retrieval.pattern_id // empty' <<<"$credential")" in
          linuxserver-temporary-password)
            credential_pattern='A temporary password is provided for this session:\s*(\S+)' ;;
          *) die "$(translate "Unsupported credential pattern:") $credential_label" ;;
        esac
      fi
      oci_log "Capturing the credential of ${credential_label} from the boot console"
      msg_progress "$(translate "Waiting for the temporary password...")"
      credential_value=$(capture_console_credential "$RUNTIME_CONSOLE_LOG" "$credential_pattern" "$credential_timeout")
      if [[ -n $credential_value ]]; then
        CREDENTIALS=$(jq -c --arg label "$credential_label" --arg password "$credential_value" \
          'map(if .label == $label and .retrieval.method? == "container-console-pattern" then .password = $password else . end)' \
          <<<"$CREDENTIALS")
        PASSWORD_STATE=retrieved
      else
        CREDENTIALS=$(jq -c --arg label "$credential_label" \
          'map(if .label == $label and .retrieval.method? == "container-console-pattern" then
             . + {retrieval_error: "The credential could not be retrieved from the boot console"} else . end)' \
          <<<"$CREDENTIALS")
        oci_log "The credential of ${credential_label} could not be read from the console"
        PASSWORD_STATE=missing
      fi
    done < <(jq -r '.[] | select(.retrieval.method? == "container-console-pattern") | @base64' <<<"$CREDENTIALS")
  fi
  FILE_CREDENTIALS=$(jq '[.[] | select(.retrieval.method? == "container-file")] | length' <<<"$CREDENTIALS")
  if (( FILE_CREDENTIALS > 0 )); then
    while IFS= read -r encoded; do
      [[ -n $encoded ]] || continue
      credential=$(printf '%s' "$encoded" | base64 -d)
      credential_label=$(jq -r '.label' <<<"$credential")
      credential_path=$(jq -r '.retrieval.path' <<<"$credential")
      credential_pattern=$(jq -r '.retrieval.pattern // empty' <<<"$credential")
      credential_timeout=$(jq -r '.retrieval.timeout_seconds // 180' <<<"$credential")
      [[ $credential_path == /* && $credential_path != *[[:space:]]* ]] \
        || die "$(translate "Invalid credential file path:") $credential_path"
      oci_log "Reading the credential of ${credential_label} from ${credential_path}"
      if credential_value=$(capture_container_file_credential \
            "$VMID" "$credential_path" "$credential_pattern" "$credential_timeout"); then
        CREDENTIALS=$(jq -c --arg label "$credential_label" --arg password "$credential_value" \
          'map(if .label == $label and .retrieval.method? == "container-file" then .password = $password else . end)' \
          <<<"$CREDENTIALS")
        PASSWORD_STATE=retrieved
      else
        CREDENTIALS=$(jq -c --arg label "$credential_label" \
          'map(if .label == $label and .retrieval.method? == "container-file" then
             . + {retrieval_error: "The credential could not be read from the container"} else . end)' \
          <<<"$CREDENTIALS")
        oci_log "The credential of ${credential_label} could not be read"
        PASSWORD_STATE=missing
      fi
    done < <(jq -r '.[] | select(.retrieval.method? == "container-file") | @base64' <<<"$CREDENTIALS")
  fi
  detect_container_ipv4 "$(translate "Container started")"
  # Without a health check, the application at least has to stay up.
  if [[ $HAS_STARTUP_HEALTHCHECK == 0 && $HAOS_HEALTHCHECK == 0 ]] && ! ready_passed first_start_steady; then
    ready_step first_start_steady
  fi
  case "$PASSWORD_STATE" in
    retrieved) msg_ok "$(translate "Temporary password retrieved")" ;;
    missing) msg_warn "$(translate "The temporary password could not be retrieved.")" ;;
  esac
else
  IP=""
  msg_ok "$(translate "Container configured (not started):") CT $VMID"
fi

if [[ -z $IP && -n $STATIC_IPV4 ]]; then
  IP=$STATIC_IPV4
fi

POST_START_CONFIGURATION_COUNT=$(jq '.post_start_configurations? // [] | length' "$DEPLOYMENT_FILE")
if (( POST_START_CONFIGURATION_COUNT > 0 )); then
  (( START_AFTER == 1 )) \
    || die "$(translate "The selected configuration needs to start the LXC during the installation")"
  while IFS= read -r CONFIGURATION_ENCODED; do
    [[ -n $CONFIGURATION_ENCODED ]] || continue
    apply_post_start_configuration "$(printf '%s' "$CONFIGURATION_ENCODED" | base64 -d)"
  done < <(jq -r '.post_start_configurations[]? | @base64' "$DEPLOYMENT_FILE")
  msg_info "$(translate "Waiting for the network address...")"
  detect_container_ipv4
  if [[ -z $IP && -n $STATIC_IPV4 ]]; then
    IP=$STATIC_IPV4
  fi
fi

fi

READINESS_STAGE=1
if [[ $START_AFTER == 1 && $HAS_STARTUP_HEALTHCHECK == 1 ]]; then
  prepare_startup_healthcheck
  ready_step startup_healthcheck
  msg_ok "$(translate "Application responding:") $HC_URL"
fi

# Applications without a web address: the container must keep running.
if [[ $START_AFTER == 1 && $HAS_RUNNING_CHECK == 1 ]]; then
  prepare_running_check
  ready_step running_check
  msg_ok "$(translate "Container running steadily")"
fi

HAOS_URLS=""
if [[ $START_AFTER == 1 && $HAOS_HEALTHCHECK != 0 ]]; then
  PRESERVE_FAILED_CT=1
  [[ -n $IP ]] || die "$(translate "Home Assistant OS cannot be checked without an IP address")"
  # The checker rewrites this line with its own progress on stderr.
  msg_progress "$(translate "Waiting for Home Assistant OS...")"
  HAOS_URLS=$(python3 "${SCRIPT_DIR}/haos_healthcheck.py" --vmid "$VMID" --ip "$IP" --timeout "$HAOS_HEALTHCHECK") \
    || die "$(translate "Home Assistant OS did not pass the Supervisor, Core and Observer checks")"
  msg_ok "$(translate "Home Assistant OS ready: Supervisor, Core and Observer running")"
fi

# Once the application is ready, whether its first process handles the stop
# signal is read from the host. One that does not is restarted behind the init
# when a web check of the application has passed, before it is handed over, and
# goes back to its own start command if it does not come up that way. One that
# only has to keep running may still be doing its first-start work: it is left
# as it started, and its next update while it runs starts it behind the init.
halt_relay_unwrap() {
  oci_quiet python3 "${SCRIPT_DIR}/oci_halt_relay.py" switch "$VMID" --unwrap --timeout "$SHUTDOWN_TIMEOUT" \
    || die "$(translate "The container could not be started:") CT $VMID"
  wait_until_ready || ready_failed
  msg_warn "$(translate "The application does not answer the stop request of Proxmox; stop it with Stop.")"
}

# Without a web check in its recipe, the application is checked on the web
# address an update checks it on, asked the ways its update learns, and keeps
# the way it answered. Its first-start work is over once that check passes and
# PID 1 is still the same process running the same program, or now handles the
# stop signal (SETTLED_STOP_SIGNAL=handles). An application that only has to
# keep running gives no such sign. Fails when no web check can be read, the
# application is up but does not answer, or PID 1 changed meanwhile.
SETTLED_STOP_SIGNAL=""
settle_readiness() {
  local first=$1 status=0
  STARTUP_HEALTHCHECK=$(python3 "${SCRIPT_DIR}/oci_halt_relay.py" readiness \
    --template "$TEMPLATE_FILE" --deployment "$DEPLOYMENT_FILE" 2>>"${OCI_LOG:-/dev/stderr}") || return 1
  oci_log "Readiness check before the init: $STARTUP_HEALTHCHECK"
  [[ $(jq -r '.type // "http"' <<<"$STARTUP_HEALTHCHECK") == http ]] || return 1
  prepare_startup_healthcheck
  HC_LEARN=1
  startup_healthcheck || status=$?
  HC_LEARN=0
  if (( status != 0 )); then
    (( READY_STOPPED == 0 )) || ready_failed
    return 1
  fi
  HAS_STARTUP_HEALTHCHECK=1
  msg_ok "$(translate "Application responding:") $HC_URL"
  SETTLED_STOP_SIGNAL=$(python3 "${SCRIPT_DIR}/oci_halt_relay.py" probe "$VMID" --identity \
    2>>"${OCI_LOG:-/dev/stderr}") || return 1
  oci_log "Stop signal of PID 1 once ready: $SETTLED_STOP_SIGNAL"
  [[ $SETTLED_STOP_SIGNAL == handles || $SETTLED_STOP_SIGNAL == "$first" ]]
}

settle_halt_relay() {
  local found
  [[ $START_AFTER == 1 && $HAOS_HEALTHCHECK == 0 ]] || return 0
  [[ $(jq -r '.stack_managed // false' "$DEPLOYMENT_FILE") != true ]] || return 0
  if [[ $HALT_RELAY_STATE == fallback ]]; then
    msg_warn "$(translate "The application does not answer the stop request of Proxmox; stop it with Stop.")"
    return 0
  fi
  [[ $HALT_RELAY_STATE == unwrapped || $HALT_RELAY_STATE == no-shell ]] || return 0
  found=$(python3 "${SCRIPT_DIR}/oci_halt_relay.py" probe "$VMID" --identity 2>>"${OCI_LOG:-/dev/stderr}") || return 0
  oci_log "Stop signal of PID 1: $found"
  [[ $found == "drops "* ]] || return 0
  if [[ $HALT_RELAY_STATE == no-shell ]]; then
    oci_log "The image has no /bin/sh to run the application behind an init"
    msg_warn "$(translate "The application does not answer the stop request of Proxmox; stop it with Stop.")"
    return 0
  fi
  if [[ $HAS_STARTUP_HEALTHCHECK != 1 ]]; then
    if [[ $HAS_RUNNING_CHECK == 1 ]] || ! settle_readiness "$found"; then
      msg_warn "$(translate "The application does not answer the stop request of Proxmox yet; stop it with Stop. Its next update while it runs starts it behind an init that passes on the request.")"
      return 0
    fi
    [[ $SETTLED_STOP_SIGNAL != handles ]] || return 0
  fi
  msg_info "$(translate "Restarting the application behind an init that passes on the stop request...")"
  if ! oci_quiet python3 "${SCRIPT_DIR}/oci_halt_relay.py" switch "$VMID" --wrap --timeout "$SHUTDOWN_TIMEOUT"; then
    oci_log "The application could not be restarted behind the init"
    halt_relay_unwrap
    return 0
  fi
  if wait_until_ready; then
    msg_ok "$(translate "The application now stops when Proxmox asks it to")"
    return 0
  fi
  oci_log "The application did not come up behind the init: $READY_ERROR"
  halt_relay_unwrap
}
settle_halt_relay

cleanup_runtime_console_log

UPDATED_DESCRIPTION=$(python3 "${SCRIPT_DIR}/oci_description.py" --template "$TEMPLATE_FILE" \
  --deployment "$DEPLOYMENT_FILE" --digest "$DIGEST" --instance "$INSTANCE_ID" --ip "$IP") \
  || die "Could not prepare the OCI notes"
oci_quiet pct set "$VMID" --description "$UPDATED_DESCRIPTION" \
  || die "Could not write the OCI notes in Proxmox"

# On the port the container was told to use, as in its notes.
URLS=$(python3 "${SCRIPT_DIR}/oci_description.py" --urls --template "$TEMPLATE_FILE" \
  --deployment "$DEPLOYMENT_FILE" --ip "$IP") \
  || die "Could not prepare the OCI notes"
# An application with no web address is reached on the ports of its container.
SERVICE_ADDRESSES=$(jq -c --arg ip "$IP" '
  if $ip == "" or ((.first_run.endpoints? // []) | length) > 0 or .catalog_ui.launch.port != null then []
  else [.container_contract.ports[]?
        | $ip + ":" + (.container_port | tostring) + (if .protocol == "udp" then "/udp" else "" end)]
  end
' "$TEMPLATE_FILE")
if [[ -n $HAOS_URLS ]]; then
  URLS=$HAOS_URLS
elif [[ $HAOS_HEALTHCHECK != 0 ]]; then
  URLS='[]'
  msg_info2 "$(translate "Home Assistant OS was not started: its addresses will be known once Core is running.")"
fi
apply_host_monitor_firewall
INSTALL_COMPLETE=1
if [[ -z ${PROXMENUX_OCI_TRANSACTION:-} ]] && ! oci_quiet python3 "${SCRIPT_DIR}/oci_instances.py" complete "$VMID" \
  --archive "$ARCHIVE_PATH" --digest "$DIGEST" ${OWN_ADDRESS:+--address "$OWN_ADDRESS"}; then
  if [[ -n $RESUME_STATE ]]; then
    # A check again finishes the installation with its record, or not at all.
    INSTALL_COMPLETE=0
    die "$(translate "The application record could not be completed; the container was kept.")"
  fi
  msg_warn "$(translate "Container installed, but without a verifiable record for future updates.")"
fi
if [[ $(jq -r '.stack_managed // false' "$DEPLOYMENT_FILE") == true ]]; then
  msg_ok "$(translate "Container prepared for the stack:") CT $VMID ($HOSTNAME)"
elif [[ $START_AFTER == 1 ]]; then
  check_native_device_permissions
fi
# The template's notes, then those of this installation's choices, such as the
# detector configuration for a device the user attached.
COMPLETION_NOTES=$(jq -cs '(.[0].proxmox.installer_profile.completion_notes // [])
  + (.[1].completion_notes // [])' "$TEMPLATE_FILE" "$DEPLOYMENT_FILE")
RESULT=$(jq -cn \
  --arg app_id "$APP_ID" \
  --arg image "$IMAGE_REF" \
  --arg digest "$DIGEST" \
  --arg architecture "$ARCH" \
  --arg image_version "$IMAGE_VERSION" \
  --arg image_created "$CREATED" \
  --arg ip "$IP" \
  --argjson urls "$URLS" \
  --argjson service_addresses "$SERVICE_ADDRESSES" \
  --argjson credentials "$CREDENTIALS" \
  --argjson completion_notes "$COMPLETION_NOTES" \
  --argjson vmid "$VMID" \
  --arg log "${OCI_LOG:-}" \
  '{app_id:$app_id,vmid:$vmid,image:$image,digest:$digest,architecture:$architecture,image_version:$image_version,image_created:$image_created,ip:$ip,urls:$urls,service_addresses:$service_addresses,credentials:$credentials,completion_notes:$completion_notes,log:$log}')
printf 'PROXMENUX_RESULT=%s\n' "$(printf '%s' "$RESULT" | base64 | tr -d '\n')"
