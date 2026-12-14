#!/usr/bin/env bash
set -Eeuo pipefail

PATH=/usr/sbin:/usr/bin:/sbin:/bin

HOOK_NAME=proxmenux-stack-dependencies.sh
LXC_CONFIGS=/etc/pve/lxc
COMPOSE_JOB_HELPER=/var/lib/vz/snippets/proxmenux-compose-jobs.py
INSTANCE_ROOT=${PROXMENUX_OCI_INSTANCE_ROOT:-/usr/local/share/proxmenux/oci/instances}
# Longest wait for a dependency that is being backed up, and for any other lock.
BACKUP_LOCK_WAIT=${PROXMENUX_STACK_BACKUP_LOCK_WAIT:-14400}
OTHER_LOCK_WAIT=${PROXMENUX_STACK_OTHER_LOCK_WAIT:-300}
# vzdump starts again a guest that was running before its backup right after releasing it.
RESTART_GRACE=${PROXMENUX_STACK_RESTART_GRACE:-20}
POLL=${PROXMENUX_STACK_POLL:-5}
# Earlier published versions of this script, replaced on update.
PREVIOUS_RELEASES=(
  4bc477bcc35e229d1c964c9372838f0973cbe6f1e3e41f0fb486e9b724247310
  243b0dca81b1b155ca169a4d0e11cdb8ca55974c65ede6a4a9be8f4d536a141e
  c28b69acd7cc8e66d3aec3e8b2ec86bda0e4f91193ec78549f1965f2c859c0d1
  02c50ef17f2411ef22f4d382c51b34a7a0974a446d4a155ecb63fb1e805a7c59
  3a62c87eb23e820f2e85b04e7891c861d8695c4b476f9b49e7b37d09cbca4141
  502e051bd1b2f1d0a503e422e6a862ea00aeef66fde68467894a82c6a3e76536
  6f716096fd185affeb28f8e9502515a38456625602b606b863b6d40d36600f7c
  4a2b53bdf1e06c5f807754223078d935c6d68d545a5fb2ec66c1f54a1545e4db
  9305978dddce8726f1f119a29af208feadf6798a8e8cab74f887c30caa864d84
  67e4eb4495bdf82eebc329759d329e7b3f1d5266a4d7e0ba845eba923a06b981
  1821e4f07a3857d75aaa4019a2611ded907a08ada3912f64ace0e367f3e65d3a
  5130e97709ea6f983f60e28b484a740a28b6a24ab159a84986b162f70e4f1c12
  ab6e25a13de40cc96284547e7b996cb36cfb308eddd3b3bf583230efc107d6f9
)
INSTANCE_PATTERN='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

find_snippet_storage() {
  local storage
  if pvesm status --content snippets 2>/dev/null \
    | awk 'NR > 1 && $1 == "local" && $3 == "active" {found=1} END {exit !found}'; then
    printf 'local'
    return
  fi
  storage=$(pvesm status --content snippets 2>/dev/null \
    | awk 'NR > 1 && $3 == "active" {print $1; exit}')
  if [[ -z $storage ]]; then
    # A new Proxmox installation accepts no snippets on any storage.
    enable_local_snippets || die "No active storage supports snippets"
    storage=local
  fi
  printf '%s' "$storage"
}

enable_local_snippets() {
  local content
  content=$(pvesh get /storage/local --output-format json 2>/dev/null | jq -r '.content // empty')
  [[ -n $content ]] || return 1
  pvesm set local --content "${content},snippets" >/dev/null 2>&1 || return 1
  pvesm status --content snippets 2>/dev/null \
    | awk 'NR > 1 && $1 == "local" && $3 == "active" {found=1} END {exit !found}'
}

install_hook() {
  local main_id=${1:?missing main VMID} source_config=${2:?missing lifecycle JSON}
  local storage hook_volume hook_path target_config
  [[ $main_id =~ ^[0-9]+$ ]] || die "Invalid main VMID"
  jq -e '
    .schema == 1 and
    (.dependencies | type == "array") and
    (.dependencies | length > 0) and
    (all(.dependencies[];
      (.vmid | type == "number") and
      (.label | type == "string") and
      ((has("installation_id") | not) or
        ((.installation_id | type == "string") and
         (.installation_id | test("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")))) and
      (.healthcheck.type | IN("exec", "http", "running", "tcp", "completed")) and
      (.healthcheck.timeout_seconds | type == "number") and
      (if .healthcheck.type == "tcp" then
        (.healthcheck.host | type == "string") and
        (.healthcheck.host | test("^([0-9]{1,3}\\.){3}[0-9]{1,3}$")) and
        (.healthcheck.host | split(".") | all(.[]; tonumber < 256)) and
        (.healthcheck.port | type == "number") and
        (.healthcheck.port > 0 and .healthcheck.port < 65536 and .healthcheck.port == (.healthcheck.port | floor))
       elif .healthcheck.type == "completed" then
        (.healthcheck.job | type == "object") and
        (.healthcheck.job.installation_id | type == "string") and
        (.healthcheck.job.installation_id | test("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")) and
        (.healthcheck.job.image_digest | type == "string") and
        (.healthcheck.job.image_digest | test("^sha256:[0-9a-f]{64}$")) and
        (.healthcheck.job.expected_config_fingerprint | type == "string") and
        (.healthcheck.job.expected_config_fingerprint | test("^[0-9a-f]{64}$")) and
        (.healthcheck.job.timeout_seconds == .healthcheck.timeout_seconds) and
        (.healthcheck.timeout_seconds >= 30 and .healthcheck.timeout_seconds <= 3600 and .healthcheck.timeout_seconds == (.healthcheck.timeout_seconds | floor))
       else true end)
    ))
  ' "$source_config" >/dev/null || die "Invalid dependency contract"

  if jq -e 'any(.dependencies[]; .healthcheck.type == "completed")' "$source_config" >/dev/null; then
    local helper_source helper_temporary
    helper_source="$(dirname -- "$0")/oci_compose_jobs.py"
    [[ -f $helper_source && ! -L $helper_source ]] || die "Native OCI job helper is missing"
    install -d -m 0755 "$(dirname -- "$COMPOSE_JOB_HELPER")"
    helper_temporary=$(mktemp "${COMPOSE_JOB_HELPER}.XXXXXX")
    if ! install -m 0755 "$helper_source" "$helper_temporary" || ! mv -f -- "$helper_temporary" "$COMPOSE_JOB_HELPER"; then
      rm -f -- "$helper_temporary"
      die "Could not install the persistent native OCI job helper"
    fi
  fi

  storage=$(find_snippet_storage)
  hook_volume="${storage}:snippets/${HOOK_NAME}"
  hook_path=$(pvesm path "$hook_volume")
  install -D -m 0755 "$0" "$hook_path"

  target_config="/etc/pve/priv/proxmenux-stack-${main_id}.json"
  umask 077
  cat "$source_config" >"$target_config"
  pct set "$main_id" --hookscript "$hook_volume" >/dev/null
  printf 'Proxmox hookscript installed: CT %s starts its dependencies through %s\n' \
    "$main_id" "$hook_volume"
}

# The installed copies of an earlier release take this version; a copy
# changed by hand is left as it is.
refresh_hooks() {
  local volume path current known
  while IFS= read -r volume; do
    path=$(pvesm path "$volume" 2>/dev/null) || continue
    [[ -f $path && ! -L $path ]] || continue
    current=$(sha256sum "$path" | cut -d' ' -f1)
    for known in "${PREVIOUS_RELEASES[@]}"; do
      if [[ $current == "$known" ]]; then
        install -m 0755 "$0" "$path.new" && mv -f "$path.new" "$path"
        printf 'Updated %s\n' "$path"
        break
      fi
    done
  done < <(sed -n "s/^hookscript:[[:space:]]*\([^[:space:]]*:snippets\/${HOOK_NAME//./\\.}\)[[:space:]]*$/\1/p" \
             "$LXC_CONFIGS"/*.conf 2>/dev/null | sort -u)
}

is_running() {
  [[ $(pct status "$1" 2>/dev/null || true) == "status: running" ]]
}

container_lock() {
  pct config "$1" 2>/dev/null | sed -n '/^lock:/{s/^lock:[[:space:]]*//p;q;}' || true
}

# A dependency stopped for its own backup stays locked until vzdump has
# saved it, and vzdump starts it again when it was running before.
wait_for_release() {
  local id=$1 label=$2 lock limit waited=0
  lock=$(container_lock "$id")
  [[ -n $lock ]] || return 0
  limit=$OTHER_LOCK_WAIT
  if [[ $lock == backup ]]; then
    limit=$BACKUP_LOCK_WAIT
  fi
  printf 'Dependency %s (CT %s) is locked (%s); waiting until it is released...\n' "$label" "$id" "$lock"
  while lock=$(container_lock "$id"); [[ -n $lock ]]; do
    (( waited < limit )) || die "$label (CT $id) is still locked ($lock) after ${waited}s"
    sleep "$POLL"
    waited=$((waited + POLL))
  done
  printf 'Dependency %s (CT %s) was released.\n' "$label" "$id"
  waited=0
  while (( waited < RESTART_GRACE )) && ! is_running "$id"; do
    sleep 2
    waited=$((waited + 2))
  done
}

# $3: the seconds the check has left, which no probe runs past.
dependency_is_healthy() {
  local id=$1 healthcheck=$2 left=${3:-} type url limit=3
  local -a cap=()
  if [[ -n $left ]]; then
    (( left > 1 )) || left=1
    (( left >= limit )) || limit=$left
    cap=(timeout "$left")
  fi
  type=$(jq -r '.type' <<<"$healthcheck")
  case "$type" in
    running)
      [[ $(pct status "$id" 2>/dev/null || true) == "status: running" ]]
      ;;
    exec)
      local -a command=()
      mapfile -t command < <(jq -r '.argv[]' <<<"$healthcheck")
      ((${#command[@]} > 0)) || return 1
      ${cap[@]+"${cap[@]}"} pct exec "$id" -- "${command[@]}" </dev/null >/dev/null 2>&1 9>&-
      ;;
    http)
      url=$(jq -r '.url' <<<"$healthcheck")
      in_member_network "$id" curl -fsS --max-time "$limit" "$url" >/dev/null 2>&1
      ;;
    tcp)
      local host port
      host=$(jq -r '.host' <<<"$healthcheck")
      port=$(jq -r '.port' <<<"$healthcheck")
      in_member_network "$id" python3 - "$host" "$port" "$limit" <<'PYTCP' >/dev/null 2>&1
import ipaddress, socket, sys
host = str(ipaddress.IPv4Address(sys.argv[1]))
port = int(sys.argv[2])
if not 0 < port < 65536:
    raise ValueError('Invalid TCP port')
with socket.create_connection((host, port), timeout=int(sys.argv[3])):
    pass
PYTCP
      ;;
    *) return 1 ;;
  esac
}

# The configuration of a container. Proxmox separates the environment of an
# OCI container with NUL bytes, which a command substitution would warn about.
container_config() {
  pct config "$1" | tr '\0' ' '
}

# Runs a check from inside the network of the dependency when it can be
# entered: its firewall filters what comes from the host, and the host may
# have no route to its VLAN or zone. Otherwise from the host.
in_member_network() {
  local id=$1 config pid
  shift
  config=$(container_config "$id" 2>/dev/null || true)
  if grep -q '^net[0-9][0-9]*:' <<<"$config"; then
    pid=$(lxc-info -n "$id" -p -H 2>/dev/null || true)
    if [[ $pid =~ ^[1-9][0-9]*$ ]]; then
      nsenter "--net=/proc/$pid/ns/net" "$@"
      return
    fi
  fi
  "$@"
}

# What makes a container its installation's, whatever its Notes or hostname
# say: its disks and mount points, its network devices and the image it runs.
# As _identifying in oci_instances.py.
identifying() {
  awk 'function option(value, name,    count, items, i) {
      count = split(value, items, ",")
      for (i = 1; i <= count; i++) if (index(items[i], name "=") == 1) return substr(items[i], length(name) + 2)
      return ""
    }
    /^\[/ {exit}
    /^(arch|ostype|rootfs|mp[0-9]+|unused[0-9]+|net[0-9]+): / {
      key = substr($1, 1, length($1) - 1)
      value = substr($0, length($1) + 2)
      sub(/[ \t\r]+$/, "", value)
      if (key == "rootfs" || key ~ /^unused/) sub(/,.*/, "", value)
      else if (key ~ /^mp/) { source = value; sub(/,.*/, "", source); value = source " mp=" option(value, "mp") }
      else if (key ~ /^net/) value = option(value, "name") " " option(value, "bridge") " " tolower(option(value, "hwaddr"))
      print key "=" value
    }' | sort
}

# A dependency whose Notes lost its installation, as after they were edited,
# is still its container when the registry records the installation at this
# VMID and the container keeps the disks, mount points, network and image it saw.
unmarked_dependency() {
  local id=$1 installation=$2 live=$3 record="$INSTANCE_ROOT/$1/oci-compose.json" observed before
  [[ -f $record && ! -L $record ]] || return 1
  [[ $(jq -r --arg id "$id" 'if .vmid == ($id | tonumber) then .installation_id else empty end' "$record" 2>/dev/null) \
     == "$installation" ]] || return 1
  observed=$(jq -r '.observed.config // empty' "$record" 2>/dev/null | tr '\0' ' ') || return 1
  grep -Eq "proxmenux-instance=${installation}([^0-9a-f-]|\$)" <<<"$observed" || return 1
  before=$(identifying <<<"$observed")
  [[ -n $before && $before == "$(identifying <<<"$live")" ]]
}

# The installation the registry records for a dependency of this main
# container, for a contract written before dependencies named theirs.
recorded_dependency() {
  local id=$1 main_id=$2 record="$INSTANCE_ROOT/$1/oci-compose.json" installation
  [[ -f $record && ! -L $record ]] || return 0
  installation=$(jq -r --arg id "$id" --arg main "$main_id" \
    'if .vmid == ($id | tonumber) and ((.stack_member.primary_vmid // "") | tostring) == $main
     then .installation_id // empty else empty end' "$record" 2>/dev/null) || return 0
  [[ $installation =~ $INSTANCE_PATTERN ]] && printf '%s' "$installation"
  return 0
}

# Sets dependency_config. What pct writes is shown only when it fails.
read_dependency() {
  local id=$1 label=$2 errors reason
  errors=$(mktemp)
  if dependency_config=$(container_config "$id" 2>"$errors"); then
    rm -f -- "$errors"
    return 0
  fi
  reason=$(grep -v '^[[:space:]]*$' "$errors" | tail -n 1 || true)
  rm -f -- "$errors"
  [[ -z $reason || $reason == *"does not exist"* ]] && die "Dependency $label (CT $id) does not exist"
  die "Dependency $label (CT $id) could not be read: $reason"
}

start_dependencies() {
  local main_id=$1 config="/etc/pve/priv/proxmenux-stack-${1}.json"
  local encoded dependency id label healthcheck timeout elapsed started dependency_config installation
  [[ -r $config ]] || die "Missing dependency contract for main CT $main_id"

  exec 9>"/run/lock/proxmenux-stack-${main_id}.lock"
  flock 9
  while IFS= read -r encoded; do
    [[ -n $encoded ]] || continue
    dependency=$(base64 -d <<<"$encoded")
    id=$(jq -r '.vmid' <<<"$dependency")
    label=$(jq -r '.label' <<<"$dependency")
    healthcheck=$(jq -c '.healthcheck' <<<"$dependency")
    timeout=$(jq -r '.healthcheck.timeout_seconds' <<<"$dependency")
    [[ $id =~ ^[0-9]+$ && $timeout =~ ^[0-9]+$ && $timeout -gt 0 ]] \
      || die "Invalid dependency in $config"
    read_dependency "$id" "$label"
    # Another container may hold the VMID of a dependency that was removed:
    # it is neither started nor checked.
    installation=$(jq -r '.installation_id // empty' <<<"$dependency")
    [[ -n $installation ]] || installation=$(recorded_dependency "$id" "$main_id")
    if [[ -n $installation ]]; then
      [[ $installation =~ $INSTANCE_PATTERN ]] || die "Invalid dependency in $config"
      if ! grep -Eq "proxmenux-instance=${installation}([^0-9a-f-]|\$)" <<<"$dependency_config"; then
        ! grep -Eq 'proxmenux-instance=[0-9a-f-]{36}' <<<"$dependency_config" \
          || die "Dependency $label (CT $id) was replaced: CT $id carries another installation"
        unmarked_dependency "$id" "$installation" "$dependency_config" \
          || die "Dependency $label (CT $id) is not confirmed: its Notes lost the proxmenux-instance mark and its configuration differs from the recorded one"
      fi
    fi

    if [[ $(jq -r '.type' <<<"$healthcheck") == completed ]]; then
      [[ -f $COMPOSE_JOB_HELPER && ! -L $COMPOSE_JOB_HELPER ]] || die "Native OCI job helper is missing"
      local helper_owner helper_mode
      helper_owner=$(stat -c '%u' "$COMPOSE_JOB_HELPER")
      helper_mode=$(stat -c '%a' "$COMPOSE_JOB_HELPER")
      [[ $helper_owner == 0 && $helper_mode =~ ^[0-7]{3,4}$ ]] && (( (8#$helper_mode & 8#022) == 0 )) \
        || die "Native OCI job helper is not owned safely by root"
      printf 'Waiting for completed job %s (CT %s)...\n' "$label" "$id"
      python3 -I "$COMPOSE_JOB_HELPER" ensure "$id" --spec-json "$(jq -c '.job' <<<"$healthcheck")" >/dev/null 9>&- \
        || die "Job $label (CT $id) did not complete successfully"
      printf 'Dependency %s (CT %s): ready.\n' "$label" "$id"
      continue
    fi

    is_running "$id" || wait_for_release "$id" "$label"
    if ! is_running "$id"; then
      printf 'Starting dependency %s (CT %s)...\n' "$label" "$id"
      # What pct start leaves running, such as the DHCP client, must not keep the lock.
      pct start "$id" 9>&- || is_running "$id" || die "Could not start $label (CT $id)"
    else
      printf 'Dependency %s (CT %s) was already running.\n' "$label" "$id"
    fi

    elapsed=0
    started=$SECONDS
    while (( elapsed < timeout )); do
      if dependency_is_healthy "$id" "$healthcheck" "$((timeout - (SECONDS - started)))"; then
        printf 'Dependency %s (CT %s): ready.\n' "$label" "$id"
        break
      fi
      [[ $(pct status "$id" 2>/dev/null || true) == "status: running" ]] \
        || die "$label (CT $id) stopped while starting"
      sleep 2
      elapsed=$((SECONDS - started))
    done
    (( elapsed < timeout )) \
      || die "$label (CT $id) did not pass its health check within ${timeout}s"
  done < <(jq -r '.dependencies[] | @base64' "$config")
}

# Current values of a container, without its snapshots.
current_config() {
  awk '/^\[/ {exit} {print}' "$LXC_CONFIGS/$1.conf" 2>/dev/null || true
}

net_option() {
  local item items
  IFS=, read -ra items <<<"$1"
  for item in "${items[@]}"; do
    if [[ $item == "$2="* ]]; then
      printf '%s' "${item#*=}"
      return 0
    fi
  done
}

warn() {
  printf 'WARNING: %s\n' "$*" >&2
}

# Members of the private network that use the main container as their router
# reach outside through its LAN leg, as on a Docker network. Nothing outside
# can open a connection to them.
open_private_egress() {
  local main_id=$1 private lan address bridge subnet inside outside file line pid users=0
  private=$(current_config "$main_id" | sed -n 's/^net0:[[:space:]]*//p')
  lan=$(current_config "$main_id" | sed -n 's/^net1:[[:space:]]*//p')
  [[ -n $private && -n $lan ]] || return 0
  address=$(net_option "$private" ip)
  bridge=$(net_option "$private" bridge)
  [[ $bridge =~ ^vmbr[0-9]+$ ]] || return 0
  [[ $address =~ ^10\.77\.([0-9]{1,3})\.[0-9]{1,3}/24$ ]] || return 0
  subnet="10.77.${BASH_REMATCH[1]}.0/24"
  address=${address%/24}
  for file in "$LXC_CONFIGS"/*.conf; do
    [[ ${file##*/} != "$main_id.conf" ]] || continue
    while IFS= read -r line; do
      if [[ ,${line#*: }, == *",bridge=$bridge,"* && ,${line#*: }, == *",gw=$address,"* ]]; then
        users=1
        break 2
      fi
    done < <(awk '/^\[/ {exit} /^net[0-9]+:/' "$file")
  done
  (( users )) || return 0

  inside=$(net_option "$private" name)
  outside=$(net_option "$lan" name)
  pid=$(lxc-info -n "$main_id" -p -H 2>/dev/null || true)
  if [[ ! $inside =~ ^[A-Za-z0-9_.-]{1,15}$ || ! $outside =~ ^[A-Za-z0-9_.-]{1,15}$ || ! $pid =~ ^[1-9][0-9]*$ ]]; then
    warn "Outbound access for the private network of CT $main_id was not enabled: its network is unknown"
    return 0
  fi
  # Forwarding is enabled inside the network namespace of the main container
  # only; the host keeps its own setting.
  if ! {
    nsenter --target "$pid" --net sysctl -qw net.ipv4.ip_forward=1 &&
    nsenter --target "$pid" --net iptables -w -N PROXMENUX-EGRESS &&
    nsenter --target "$pid" --net iptables -w -A FORWARD -j PROXMENUX-EGRESS &&
    nsenter --target "$pid" --net iptables -w -A PROXMENUX-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT &&
    nsenter --target "$pid" --net iptables -w -A PROXMENUX-EGRESS -i "$inside" -o "$outside" -s "$subnet" -j ACCEPT &&
    nsenter --target "$pid" --net iptables -w -A PROXMENUX-EGRESS -j DROP &&
    nsenter --target "$pid" --net iptables -w -t nat -A POSTROUTING -o "$outside" -s "$subnet" -j MASQUERADE
  } >/dev/null 2>&1; then
    warn "Outbound access for the private network of CT $main_id could not be enabled"
    return 0
  fi
  printf 'Outbound access enabled for the private network %s through CT %s.\n' "$subnet" "$main_id"
}

if [[ ${1:-} == "--install" ]]; then
  shift
  install_hook "$@"
  exit 0
fi
if [[ ${1:-} == "--refresh" ]]; then
  refresh_hooks
  exit 0
fi

vmid=${1:?missing VMID}
phase=${2:?missing lifecycle phase}
case "$phase" in
  pre-start) start_dependencies "$vmid" ;;
  post-start) open_private_egress "$vmid" ;;
  pre-stop|post-stop) ;;
  *) die "Unknown lifecycle phase: $phase" ;;
esac
