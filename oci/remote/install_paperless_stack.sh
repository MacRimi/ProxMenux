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
VERIFY_OCI_ARCHIVE="${SCRIPT_DIR}/verify_oci_archive.py"
ALLOCATE_PRIVATE_NETWORK="${SCRIPT_DIR}/allocate_private_network.py"
STACK_DEPENDENCY_HOOK="${SCRIPT_DIR}/stack_dependency_hook.sh"

die() {
  stop_spinner
  msg_error "$*"
  if [[ -n ${OCI_LOG:-} && -s ${OCI_LOG:-} ]]; then
    oci_log_tail 12 >&2
    printf '    %s %s\n' "$(translate "Full log:")" "$OCI_LOG" >&2
  fi
  exit 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "$(translate "Missing required command:") $1"
}

jqr() {
  jq -er "$1" "$DEPLOYMENT_FILE"
}

set_runtime_env() {
  local id=$1 key=$2 value=$3 config="/etc/pve/lxc/${1}.conf"
  sed -i -E "/^lxc\.environment\.runtime: ${key}=/d" "$config"
  printf 'lxc.environment.runtime: %s=%s\n' "$key" "$value" >>"$config"
}

set_lxc_directive() {
  local id=$1 key=$2 value=$3 config="/etc/pve/lxc/${1}.conf" escaped_key
  escaped_key=${key//./\.}
  sed -i -E "/^${escaped_key}:/d" "$config"
  printf '%s: %s\n' "$key" "$value" >>"$config"
}

created_ids=()
INSTALL_COMPLETE=0
PRIVATE_BRIDGE_CREATED=0
LIFECYCLE_CONFIG_PATH=""
UNEXPECTED_FAILURE=0
rollback() {
  local status=$? index id
  stop_spinner
  if (( status != 0 && UNEXPECTED_FAILURE == 1 )); then
    msg_error "$(translate "The installation stopped because of an unexpected error")"
    if [[ -n ${OCI_LOG:-} && -s ${OCI_LOG:-} ]]; then
      oci_log_tail 12 >&2
      printf '    %s %s\n' "$(translate "Full log:")" "$OCI_LOG" >&2
    fi
  fi
  if (( status != 0 && INSTALL_COMPLETE == 0 )); then
    if declare -F oci_native_failed >/dev/null; then oci_native_failed; fi
    if (( ${#created_ids[@]} > 0 || PRIVATE_BRIDGE_CREATED == 1 )); then
      msg_info "$(translate "Removing the incomplete stack...")"
    fi
    for ((index=${#created_ids[@]}-1; index>=0; index--)); do
      id=${created_ids[index]}
      pct stop "$id" --skiplock 1 >/dev/null 2>&1 || true
      if pct destroy "$id" --force 1 --purge 1 >/dev/null 2>&1 \
          || pct destroy "$id" --purge 1 >/dev/null 2>&1; then
        # The udev rule of its USB devices would act on the next container given this VMID.
        oci_quiet python3 "$SCRIPT_DIR/oci_usb_passthrough.py" remove "$id" || true
      fi
    done
    if (( PRIVATE_BRIDGE_CREATED == 1 )); then
      oci_log "Removing the private bridge created by this installation"
      ip link delete "$PRIVATE_BRIDGE" type bridge >/dev/null 2>&1 || true
      pvesh delete "/nodes/${NODE}/network/${PRIVATE_BRIDGE}" >/dev/null 2>&1 || true
    fi
    [[ -z $LIFECYCLE_CONFIG_PATH ]] || rm -f "$LIFECYCLE_CONFIG_PATH"
    if (( ${#created_ids[@]} > 0 || PRIVATE_BRIDGE_CREATED == 1 )); then
      msg_ok "$(translate "Incomplete stack removed")"
    fi
  fi
  exit "$status"
}
trap rollback EXIT
trap 'UNEXPECTED_FAILURE=1; oci_log "Command failed at line $LINENO (${FUNCNAME[0]:-main})"' ERR

[[ $EUID -eq 0 ]] || die "$(translate "The installer must run as root on Proxmox VE")"
oci_log_init "$(jq -r '.stack_name // "paperless"' "$DEPLOYMENT_FILE" 2>/dev/null || printf paperless)"
for command in pct qm pvesh pvesm skopeo jq openssl python3 curl ip stat dpkg base64 mktemp lxc-info flock; do
  require_command "$command"
done
[[ -r $VERIFY_OCI_ARCHIVE ]] || die "$(translate "The OCI archive verifier was not found")"
[[ -r $ALLOCATE_PRIVATE_NETWORK ]] || die "$(translate "The private network allocator was not found")"
[[ -r $STACK_DEPENDENCY_HOOK ]] || die "$(translate "The stack startup hook was not found")"

msg_info "$(translate "Reserving a private network...")"
exec 9>/run/lock/proxmenux-private-network.lock
flock 9
oci_quiet python3 "$ALLOCATE_PRIVATE_NETWORK" "$DEPLOYMENT_FILE" \
  || die "$(translate "Could not reserve a private network for the stack")"

STACK_NAME=$(jqr '.stack_name')
[[ $STACK_NAME =~ ^[a-z0-9][a-z0-9-]{0,31}$ ]] || die "$(translate "Invalid stack name")"
BASE_VMID=$(jq -r '.base_vmid // empty' "$DEPLOYMENT_FILE")
TEMPLATE_STORAGE=$(jqr '.template_storage')
ROOTFS_STORAGE=$(jqr '.rootfs_storage')
DATABASE_STORAGE=$(jqr '.database_storage')
DATABASE_SIZE=$(jqr '.database_size_gb')
BROKER_SIZE=$(jqr '.broker_size_gb')
APPLICATION_STORAGE=$(jqr '.application_storage')
DATA_SIZE=$(jqr '.data_size_gb')
MEDIA_SIZE=$(jqr '.media_size_gb')
TRANSFER_MODE=$(jqr '.transfer.mode')
TRANSFER_STORAGE=$(jq -r '.transfer.storage // empty' "$DEPLOYMENT_FILE")
TRANSFER_SIZE=$(jq -r '.transfer.size_gb // empty' "$DEPLOYMENT_FILE")
TRANSFER_ROOT=$(jq -r '.transfer.host_path // empty' "$DEPLOYMENT_FILE")
ADMIN_USERNAME=$(jqr '.application.admin_username')
OCR_LANGUAGE=$(jqr '.application.ocr_language')
TIMEZONE=$(jqr '.timezone')
APPLICATION_CORES=$(jqr '.resources.cores // 2')
APPLICATION_MEMORY=$(jqr '.resources.memory_mb // 2048')
APPLICATION_SWAP=$(jqr '.resources.swap_mb // 1024')
[[ $APPLICATION_CORES =~ ^[1-9][0-9]*$ && $APPLICATION_MEMORY =~ ^[1-9][0-9]*$ && $APPLICATION_SWAP =~ ^[0-9]+$ ]] \
  || die "$(translate "Invalid resources")"
ONBOOT=$(jqr '.onboot | if . then 1 else 0 end')
START_AFTER=$(jqr '.start_after_create | if . then 1 else 0 end')
FRONTEND_BRIDGE=$(jqr '.network.frontend_bridge')
FRONTEND_IPV4=$(jqr '.network.frontend_ipv4')
FRONTEND_GATEWAY=$(jq -r '.network.frontend_gateway // empty' "$DEPLOYMENT_FILE")
oci_access_net "$FRONTEND_IPV4" "$FRONTEND_GATEWAY" \
  || die "$(translate "Invalid access address:") $FRONTEND_IPV4 $FRONTEND_GATEWAY"
oci_vlan_option frontend_vlan_tag || die "$(translate "The VLAN tag must be a number from 1 to 4094")"
FRONTEND_NET=$OCI_ACCESS_NET$OCI_VLAN_OPTION
PRIVATE_BRIDGE=$(jqr '.network.private_bridge')
PRIVATE_SUBNET=$(jqr '.network.private_subnet')
PRIVATE_HOST_ADDRESS=$(jqr '.network.private_host_address')
APPLICATION_ADDRESS=$(jqr '.network.application_address')
DATABASE_ADDRESS=$(jqr '.network.database_address')
BROKER_ADDRESS=$(jqr '.network.broker_address')
APPLICATION_IP=${APPLICATION_ADDRESS%/*}
DATABASE_IP=${DATABASE_ADDRESS%/*}
BROKER_IP=${BROKER_ADDRESS%/*}

[[ $DATABASE_SIZE =~ ^[0-9]+$ ]] && (( DATABASE_SIZE >= 8 )) \
  || die "$(translate "The PostgreSQL volume needs at least 8 GB")"
[[ $DATA_SIZE =~ ^[0-9]+$ && $MEDIA_SIZE =~ ^[0-9]+$ ]] \
  && (( DATA_SIZE >= 8 && MEDIA_SIZE >= 8 )) \
  || die "$(translate "The data and document volumes need at least 8 GB")"
[[ $BROKER_SIZE =~ ^[0-9]+$ ]] && (( BROKER_SIZE >= 1 )) \
  || die "$(translate "The Valkey volume needs at least 1 GB")"
[[ $ADMIN_USERNAME =~ ^[A-Za-z0-9_.@-]+$ ]] || die "$(translate "Invalid administrator user name")"
[[ $OCR_LANGUAGE =~ ^[a-z]{3}(\+[a-z]{3})*$ ]] \
  || die "$(translate "Invalid OCR language:") $OCR_LANGUAGE"
case "$TRANSFER_MODE" in
  managed-volume)
    [[ -n $TRANSFER_STORAGE && $TRANSFER_SIZE =~ ^[0-9]+$ ]] \
      && (( TRANSFER_SIZE >= 1 )) || die "$(translate "Invalid consume/export volumes")"
    ;;
  host-bind)
    [[ $TRANSFER_ROOT == /* && $TRANSFER_ROOT != *","* && $TRANSFER_ROOT != *$'\n'* ]] \
      || die "$(translate "Invalid shared path")"
    ;;
  *) die "$(translate "Unsupported storage mode:") $TRANSFER_MODE" ;;
esac
[[ $PRIVATE_BRIDGE =~ ^vmbr[0-9]+$ ]] || die "$(translate "Invalid private bridge")"
[[ $PRIVATE_SUBNET =~ ^10\.77\.[0-9]{1,3}\.0/24$ ]] || die "$(translate "Invalid private network")"

# The network offsets stay fixed even when the selected VMIDs are not consecutive.
STACK_VMIDS=$(python3 "$SCRIPT_DIR/oci_stack_vmids.py" "$DEPLOYMENT_FILE" webserver broker db) \
  || die "$(translate "Could not allocate the stack VMIDs")"
read -r APPLICATION_ID BROKER_ID DATABASE_ID <<< "$STACK_VMIDS"


oci_log "Stack: $STACK_NAME; VMIDs: Paperless=$APPLICATION_ID, Valkey=$BROKER_ID, PostgreSQL=$DATABASE_ID"
oci_log "Private network: $PRIVATE_SUBNET on $PRIVATE_BRIDGE"

if [[ $DRY_RUN == 1 ]]; then
  msg_info2 "$(translate "Stack:") $STACK_NAME · CT $STACK_VMIDS"
  msg_info2 "$(translate "Private network:") $PRIVATE_BRIDGE ($PRIVATE_SUBNET)"
  msg_ok "$(translate "Dry run completed; no containers were created.")"
  exit 0
fi

NODE=$(hostname)
NODE=${NODE%%.*}
if ! pvesh get "/nodes/${NODE}/network/${PRIVATE_BRIDGE}" >/dev/null 2>&1; then
  oci_log "Creating the persistent configuration for $PRIVATE_BRIDGE"
  oci_quiet pvesh create "/nodes/${NODE}/network" --iface "$PRIVATE_BRIDGE" --type bridge \
    --autostart 1 --cidr "$PRIVATE_HOST_ADDRESS"
  PRIVATE_BRIDGE_CREATED=1
fi
if ! ip link show "$PRIVATE_BRIDGE" >/dev/null 2>&1; then
  oci_log "Activating the private bridge $PRIVATE_BRIDGE"
  oci_quiet ip link add name "$PRIVATE_BRIDGE" type bridge
  oci_quiet ip address add "$PRIVATE_HOST_ADDRESS" dev "$PRIVATE_BRIDGE"
  oci_quiet ip link set "$PRIVATE_BRIDGE" up
fi
ip -4 address show dev "$PRIVATE_BRIDGE" | grep -Fq "${PRIVATE_HOST_ADDRESS%/*}/" \
  || die "$(translate "The private bridge does not have the expected address:") $PRIVATE_BRIDGE ($PRIVATE_HOST_ADDRESS)"

for address in "$APPLICATION_ADDRESS" "$DATABASE_ADDRESS" "$BROKER_ADDRESS"; do
  if grep -RqsF "ip=${address}" /etc/pve/lxc/*.conf 2>/dev/null; then
    die "$(translate "The private address is already assigned to another container:") ${address%/*}"
  fi
done
flock -u 9
msg_ok "$(translate "Private network:") $PRIVATE_BRIDGE ($PRIVATE_SUBNET)"

ARCH=$(dpkg --print-architecture)
case "$ARCH" in amd64|arm64) ;; *) die "$(translate "Unsupported architecture:") $ARCH" ;; esac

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
  local label=$1 image=$2 manifest_file error_file pid elapsed=0 status=0
  manifest_file=$(mktemp /tmp/proxmenux-oci-inspect.XXXXXX)
  error_file="${manifest_file}.err"
  oci_log "Querying the OCI registry for ${label}: ${image}"
  skopeo inspect --no-tags --override-os linux --override-arch "$ARCH" \
    "docker://${image}" >"$manifest_file" 2>"$error_file" &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep 2
    elapsed=$((elapsed + 2))
  done
  wait "$pid" || status=$?
  if (( status != 0 )); then
    cat "$error_file" >>"$OCI_LOG"
    rm -f "$manifest_file" "$error_file"
    return "$status"
  fi
  oci_log "Manifest for ${label} resolved in ${elapsed}s"
  cat "$manifest_file"
  rm -f "$manifest_file" "$error_file"
}

# The archive holds the image that was inspected: the same manifest, or the
# same layers when the copy rewrote a Docker manifest.
archive_is_image() {
  python3 "${SCRIPT_DIR}/oci_image_cache.py" matches "$1" "$ARCH" <<<"$2" 2>>"${OCI_LOG:-/dev/null}"
}

ensure_image() {
  local key=$1 image=$2 transport_image inspect digest short archive_name archive_volume archive_path
  local partial log pid bytes elapsed status attempt pull_name
  msg_info "$(translate "Checking the image in the registry...")"
  oci_log "Resolving ${key}: ${image}"
  transport_image=$(skopeo_transport_reference "$image")
  inspect=$(resolve_image_manifest "$key" "$transport_image") \
    || die "$(translate "Could not resolve the OCI manifest:") $image"
  digest=$(jq -er '.Digest' <<<"$inspect")
  oci_log "Selected digest for ${key}: ${digest}"
  short=${digest#sha256:}
  short=${short:0:16}
  archive_name="image-paperless-${key}_${ARCH}_${short}.tar"
  archive_volume="${TEMPLATE_STORAGE}:vztmpl/${archive_name}"
  archive_path=$(pvesm path "$archive_volume")
  mkdir -p "$(dirname "$archive_path")"
  if [[ -s $archive_path ]] && archive_is_image "$archive_path" "$inspect" && oci_verify_archive "$archive_path"; then
    oci_log "Reusing ${archive_volume}"
  else
    rm -f "$archive_path"
    # A download can come back complete yet damaged when the connection drops
    # and the transfer resumes; the integrity check catches it, and a second
    # download is what repairs it.
    for attempt in 1 2; do
      partial="${archive_path}.partial.$$"
      log="${partial}.log"
      oci_log "Downloading ${image} by digest ${digest} (attempt ${attempt}/2)"
      pull_name=${transport_image%@sha256:*}
      [[ ${pull_name##*/} != *:* ]] || pull_name=${pull_name%:*}
      skopeo copy --override-os linux --override-arch "$ARCH" --retry-times 3 \
        --retry-delay 5s --image-parallel-copies 1 \
        "docker://${pull_name}@${digest}" "oci-archive:${partial}:image-paperless-${key}" >"$log" 2>&1 &
      pid=$!
      elapsed=0
      while kill -0 "$pid" 2>/dev/null; do
        bytes=$(stat -c %s "$partial" 2>/dev/null || printf 0)
        msg_progress "$(translate "Downloading the image:") ${key} · $((bytes / 1048576)) MiB · ${elapsed}s"
        sleep 2
        elapsed=$((elapsed + 2))
      done
      status=0
      wait "$pid" || status=$?
      cat "$log" >>"$OCI_LOG"
      rm -f "$log"
      if (( status != 0 )); then
        rm -f "$partial"
        (( attempt < 2 )) || die "$(translate "Image download failed:") $image"
        msg_warn "$(translate "The image download did not complete correctly; downloading it again...")"
        continue
      fi
      if ! archive_is_image "$partial" "$inspect"; then
        oci_log "The downloaded archive of ${key} is not the inspected image ${digest}"
        rm -f "$partial"
        (( attempt < 2 )) || die "$(translate "The downloaded image is corrupt:") $image"
        msg_warn "$(translate "The image download did not complete correctly; downloading it again...")"
        continue
      fi
      if ! oci_verify_archive "$partial"; then
        rm -f "$partial"
        (( attempt < 2 )) || die "$(translate "The downloaded image is corrupt:") $image"
        msg_warn "$(translate "The image download did not complete correctly; downloading it again...")"
        continue
      fi
      mv -f "$partial" "$archive_path"
      break
    done
  fi
  msg_ok "$(translate "Image:") $image"
  RESOLVED_ARCHIVE=$archive_volume
  RESOLVED_DIGEST=$digest
}

APPLICATION_IMAGE=$(jq -er '.container_contract.image.reference' "$TEMPLATE_FILE")
DATABASE_IMAGE=$(jq -er '.compose_stack.services[] | select(.name == "db") | .image' "$TEMPLATE_FILE")
BROKER_IMAGE=$(jq -er '.compose_stack.services[] | select(.name == "broker") | .image' "$TEMPLATE_FILE")

ensure_image application "$APPLICATION_IMAGE"
APPLICATION_ARCHIVE=$RESOLVED_ARCHIVE
APPLICATION_DIGEST=$RESOLVED_DIGEST
ensure_image database "$DATABASE_IMAGE"
DATABASE_ARCHIVE=$RESOLVED_ARCHIVE
DATABASE_DIGEST=$RESOLVED_DIGEST
ensure_image broker "$BROKER_IMAGE"
BROKER_ARCHIVE=$RESOLVED_ARCHIVE
BROKER_DIGEST=$RESOLVED_DIGEST

source "$SCRIPT_DIR/oci_native_stack.sh"
oci_native_begin "$APPLICATION_ID" \
  --member application "$APPLICATION_ID" "$APPLICATION_IMAGE" "$APPLICATION_ARCHIVE" \
  --member broker "$BROKER_ID" "$BROKER_IMAGE" "$BROKER_ARCHIVE" \
  --member database "$DATABASE_ID" "$DATABASE_IMAGE" "$DATABASE_ARCHIVE"
# The installation of each member: the udev rule of its USB devices and the
# start hook name it.
APPLICATION_INSTANCE=$(oci_native_instance "$APPLICATION_ID")
BROKER_INSTANCE=$(oci_native_instance "$BROKER_ID")
DATABASE_INSTANCE=$(oci_native_instance "$DATABASE_ID")

DB_PASSWORD=$(openssl rand -hex 24)
ADMIN_PASSWORD=$(openssl rand -hex 16)
SECRET_KEY=$(openssl rand -hex 64)
if [[ $TRANSFER_MODE == host-bind ]]; then
  for path in "$TRANSFER_ROOT/consume" "$TRANSFER_ROOT/export"; do
    if [[ -e $path ]]; then
      [[ -d $path ]] || die "$(translate "The shared path exists but is not a directory:") $path"
    else
      oci_application_directory "$path" 101000 101000 0770
    fi
  done
  CONSUME_MOUNT="${TRANSFER_ROOT}/consume,mp=/usr/src/paperless/consume,backup=0"
  EXPORT_MOUNT="${TRANSFER_ROOT}/export,mp=/usr/src/paperless/export,backup=0"
else
  CONSUME_MOUNT="${TRANSFER_STORAGE}:${TRANSFER_SIZE},mp=/usr/src/paperless/consume,backup=1"
  EXPORT_MOUNT="${TRANSFER_STORAGE}:${TRANSFER_SIZE},mp=/usr/src/paperless/export,backup=1"
fi
TAGS="productivity;oci;proxmenux"

msg_info "$(translate "Creating the container...")"
oci_create_container "$DATABASE_ID" "$DATABASE_ARCHIVE" --rootfs "${ROOTFS_STORAGE}:8" \
  --mp0 "${DATABASE_STORAGE}:${DATABASE_SIZE},mp=/var/lib/postgresql,backup=1" \
  --hostname "${STACK_NAME}-db" --cores 2 --memory 1024 --swap 512 \
  --net0 "name=eth0,bridge=${PRIVATE_BRIDGE},firewall=1,host-managed=1,ip=${DATABASE_ADDRESS},type=veth" \
  --unprivileged 1 --features nesting=1 --cmode console --onboot "$ONBOOT" \
  --startup order=10,up=10,down=30 --tags "$TAGS" \
  --description 'Paperless PostgreSQL native OCI'
created_ids+=("$DATABASE_ID")
oci_native_created "$DATABASE_ID"

oci_quiet pct mount "$DATABASE_ID"
DATABASE_ROOT="/var/lib/lxc/${DATABASE_ID}/rootfs"
POSTGRES_UID=$(awk -F: '$1 == "postgres" {print $3}' "$DATABASE_ROOT/etc/passwd")
POSTGRES_GID=$(awk -F: '$1 == "postgres" {print $4}' "$DATABASE_ROOT/etc/passwd")
[[ -n $POSTGRES_UID && -n $POSTGRES_GID ]] || die "$(translate "The postgres user was not found in the image")"
rm -rf "$DATABASE_ROOT/var/lib/postgresql/lost+found"
cat >"$DATABASE_ROOT/usr/local/bin/paperless-postgres-lxc-start" <<EOF
#!/bin/sh
set -eu
exec docker-entrypoint.sh postgres -c 'listen_addresses=127.0.0.1,${DATABASE_IP}'
EOF
chmod 0755 "$DATABASE_ROOT/usr/local/bin/paperless-postgres-lxc-start"
chown 100000:100000 "$DATABASE_ROOT/usr/local/bin/paperless-postgres-lxc-start"
oci_quiet pct unmount "$DATABASE_ID"
oci_quiet pct set "$DATABASE_ID" --entrypoint /usr/local/bin/paperless-postgres-lxc-start
set_lxc_directive "$DATABASE_ID" lxc.init.cwd /
set_lxc_directive "$DATABASE_ID" lxc.signal.halt SIGINT
set_runtime_env "$DATABASE_ID" POSTGRES_DB paperless
set_runtime_env "$DATABASE_ID" POSTGRES_USER paperless
set_runtime_env "$DATABASE_ID" POSTGRES_PASSWORD "$DB_PASSWORD"
set_runtime_env "$DATABASE_ID" POSTGRES_INITDB_ARGS --data-checksums
set_runtime_env "$DATABASE_ID" TZ "$TIMEZONE"
msg_ok "$(translate "Container created:") CT $DATABASE_ID (PostgreSQL)"

msg_info "$(translate "Creating the container...")"
oci_create_container "$BROKER_ID" "$BROKER_ARCHIVE" --rootfs "${ROOTFS_STORAGE}:4" \
  --mp0 "${APPLICATION_STORAGE}:${BROKER_SIZE},mp=/data,backup=1" \
  --hostname "${STACK_NAME}-valkey" --cores 1 --memory 512 --swap 256 \
  --net0 "name=eth0,bridge=${PRIVATE_BRIDGE},firewall=1,host-managed=1,ip=${BROKER_ADDRESS},type=veth" \
  --unprivileged 1 --features nesting=1 --cmode console --onboot "$ONBOOT" \
  --startup order=20,up=5,down=15 --tags "$TAGS" \
  --description 'Paperless Valkey native OCI'
created_ids+=("$BROKER_ID")
oci_native_created "$BROKER_ID"
oci_quiet pct mount "$BROKER_ID"
rm -rf "/var/lib/lxc/${BROKER_ID}/rootfs/data/lost+found"
oci_quiet pct unmount "$BROKER_ID"
oci_quiet pct set "$BROKER_ID" --entrypoint 'tini -- docker-entrypoint.sh valkey-server'
set_lxc_directive "$BROKER_ID" lxc.init.cwd /data
set_lxc_directive "$BROKER_ID" lxc.signal.halt SIGTERM
msg_ok "$(translate "Container created:") CT $BROKER_ID (Valkey)"

msg_info "$(translate "Creating the container...")"
oci_create_container "$APPLICATION_ID" "$APPLICATION_ARCHIVE" --rootfs "${ROOTFS_STORAGE}:8" \
  --mp0 "${APPLICATION_STORAGE}:${DATA_SIZE},mp=/usr/src/paperless/data,backup=1" \
  --mp1 "${APPLICATION_STORAGE}:${MEDIA_SIZE},mp=/usr/src/paperless/media,backup=1" \
  --mp2 "$EXPORT_MOUNT" --mp3 "$CONSUME_MOUNT" --hostname "$STACK_NAME" \
  --cores "$APPLICATION_CORES" --memory "$APPLICATION_MEMORY" --swap "$APPLICATION_SWAP" \
  --net0 "name=eth0,bridge=${FRONTEND_BRIDGE},firewall=1,host-managed=1,${FRONTEND_NET},type=veth" \
  --net1 "name=eth1,bridge=${PRIVATE_BRIDGE},firewall=1,host-managed=1,ip=${APPLICATION_ADDRESS},type=veth" \
  --unprivileged 1 --features nesting=1 --cmode console --onboot "$ONBOOT" \
  --startup order=30,up=15,down=30 --tags "$TAGS" \
  --description 'Paperless-ngx native OCI'
created_ids+=("$APPLICATION_ID")
oci_native_created "$APPLICATION_ID"
oci_apply_extra_mounts "$APPLICATION_ID"
oci_apply_extra_devices "$APPLICATION_ID" "$APPLICATION_INSTANCE"

oci_quiet pct mount "$APPLICATION_ID"
APPLICATION_ROOTFS="/var/lib/lxc/${APPLICATION_ID}/rootfs"
for path in data media export consume; do
  rm -rf "$APPLICATION_ROOTFS/usr/src/paperless/${path}/lost+found"
done
oci_quiet pct unmount "$APPLICATION_ID"

set_runtime_env "$APPLICATION_ID" PAPERLESS_REDIS "redis://${BROKER_IP}:6379"
set_runtime_env "$APPLICATION_ID" PAPERLESS_DBHOST "$DATABASE_IP"
set_runtime_env "$APPLICATION_ID" PAPERLESS_DBPORT 5432
set_runtime_env "$APPLICATION_ID" PAPERLESS_DBENGINE postgresql
set_runtime_env "$APPLICATION_ID" PAPERLESS_DBNAME paperless
set_runtime_env "$APPLICATION_ID" PAPERLESS_DBUSER paperless
set_runtime_env "$APPLICATION_ID" PAPERLESS_DBPASS "$DB_PASSWORD"
set_runtime_env "$APPLICATION_ID" PAPERLESS_SECRET_KEY "$SECRET_KEY"
set_runtime_env "$APPLICATION_ID" PAPERLESS_ADMIN_USER "$ADMIN_USERNAME"
set_runtime_env "$APPLICATION_ID" PAPERLESS_ADMIN_PASSWORD "$ADMIN_PASSWORD"
set_runtime_env "$APPLICATION_ID" PAPERLESS_TIME_ZONE "$TIMEZONE"
set_runtime_env "$APPLICATION_ID" PAPERLESS_OCR_LANGUAGE "$OCR_LANGUAGE"
set_runtime_env "$APPLICATION_ID" USERMAP_UID 1000
set_runtime_env "$APPLICATION_ID" USERMAP_GID 1000
msg_ok "$(translate "Container created:") CT $APPLICATION_ID (Paperless-ngx)"

msg_info "$(translate "Installing the stack startup hook...")"
LIFECYCLE_SPEC=$(mktemp /tmp/proxmenux-stack-lifecycle.XXXXXX)
jq -nc --arg stack "$STACK_NAME" --argjson db "$DATABASE_ID" --arg db_instance "$DATABASE_INSTANCE" \
  --arg db_ip "$DATABASE_IP" --argjson broker "$BROKER_ID" --arg broker_instance "$BROKER_INSTANCE" \
  --arg broker_ip "$BROKER_IP" '
  {
    schema: 1,
    stack: $stack,
    dependencies: [
      {vmid: $db, label: "PostgreSQL", installation_id: $db_instance, healthcheck: {
        type: "exec", timeout_seconds: 120,
        argv: ["pg_isready", "-h", $db_ip, "-U", "paperless", "-d", "paperless"]
      }},
      {vmid: $broker, label: "Valkey", installation_id: $broker_instance, healthcheck: {
        type: "exec", timeout_seconds: 90,
        argv: ["valkey-cli", "-h", $broker_ip, "ping"]
      }}
    ]
  }' >"$LIFECYCLE_SPEC"
LIFECYCLE_CONFIG_PATH="/etc/pve/priv/proxmenux-stack-${APPLICATION_ID}.json"
if ! oci_quiet bash "$STACK_DEPENDENCY_HOOK" --install "$APPLICATION_ID" "$LIFECYCLE_SPEC"; then
  rm -f "$LIFECYCLE_SPEC"
  die "$(translate "Could not install the stack startup hook")"
fi
rm -f "$LIFECYCLE_SPEC"
msg_ok "$(translate "Stack startup hook installed")"

# $2: the number of attempts, about 3 seconds each: the probe and a 2-second step.
wait_command() {
  local label=$1 retries=$2
  shift 2
  local deadline=$((SECONDS + retries * 3)) left
  while :; do
    left=$((deadline - SECONDS))
    timeout "$(( left > 1 ? left : 1 ))" "$@" </dev/null >/dev/null 2>&1 && return 0
    (( SECONDS < deadline )) || break
    sleep 2
  done
  die "$(translate "Health check failed:") $label"
}

APPLICATION_LAN_IP=""
if (( START_AFTER == 1 )); then
  msg_info "$(translate "Starting the service:") PostgreSQL"
  oci_quiet pct start "$DATABASE_ID"
  wait_command PostgreSQL 60 pct exec "$DATABASE_ID" -- \
    pg_isready -h "$DATABASE_IP" -U paperless -d paperless
  msg_ok "$(translate "Service ready:") PostgreSQL"
  msg_info "$(translate "Starting the service:") Valkey"
  oci_quiet pct start "$BROKER_ID"
  wait_command Valkey 60 pct exec "$BROKER_ID" -- valkey-cli -h "$BROKER_IP" ping
  msg_ok "$(translate "Service ready:") Valkey"
  msg_info "$(translate "Starting the service:") Paperless-ngx"
  oci_quiet pct start "$APPLICATION_ID"

  msg_info "$(translate "Waiting for the application to respond...")"
  READY_DEADLINE=$((SECONDS + 360))
  while :; do
    APPLICATION_LAN_IP=$(lxc-info -n "$APPLICATION_ID" -iH 2>/dev/null \
      | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' \
      | grep -vFx "$APPLICATION_IP" | head -n 1 || true)
    READY_LEFT=$((READY_DEADLINE - SECONDS))
    if [[ -n $APPLICATION_LAN_IP ]] \
      && oci_curl "$APPLICATION_ID" -fsS --max-time "$(( READY_LEFT > 1 ? READY_LEFT : 1 ))" \
        "http://${APPLICATION_LAN_IP}:8000/" >/dev/null 2>&1; then
      break
    fi
    if [[ $(pct status "$APPLICATION_ID" 2>/dev/null) != *running* ]]; then
      die "$(translate "The application stopped during its first start:") Paperless-ngx"
    fi
    (( SECONDS < READY_DEADLINE )) || break
    sleep 2
  done
  [[ -n $APPLICATION_LAN_IP ]] \
    || die "$(translate "The application did not get an address on the access network:") Paperless-ngx"
  oci_curl "$APPLICATION_ID" -fsS "http://${APPLICATION_LAN_IP}:8000/" >/dev/null 2>>"$OCI_LOG" \
    || { oci_uncaught_output "$APPLICATION_ID"; die "$(translate "The application did not pass its HTTP check:") Paperless-ngx"; }
  msg_ok "$(translate "Application responding:") http://${APPLICATION_LAN_IP}:8000/"
fi

RESULT=$(jq -nc \
  --argjson vmid "$APPLICATION_ID" \
  --arg ip "$APPLICATION_LAN_IP" \
  --argjson application_id "$APPLICATION_ID" \
  --argjson database_id "$DATABASE_ID" \
  --argjson broker_id "$BROKER_ID" \
  --arg admin_user "$ADMIN_USERNAME" \
  --arg admin_password "$ADMIN_PASSWORD" \
  --arg application_digest "$APPLICATION_DIGEST" \
  --arg database_digest "$DATABASE_DIGEST" \
  --arg broker_digest "$BROKER_DIGEST" \
  --arg admin_label "$(translate "Initial Paperless-ngx administrator")" \
  --arg log "$OCI_LOG" \
  '{
    vmid: $vmid,
    ip: (if $ip == "" then null else $ip end),
    stack_vmids: {
      paperless: $application_id,
      database: $database_id,
      broker: $broker_id
    },
    urls: (if $ip == "" then [] else [{label: "Paperless-ngx WebUI", url: ("http://" + $ip + ":8000/")}] end),
    credentials: [{
      label: $admin_label,
      username: $admin_user,
      password: $admin_password,
      change_required: true
    }],
    image_digests: {
      application: $application_digest,
      database: $database_digest,
      broker: $broker_digest
    },
    log: $log
  }')
INSTALL_COMPLETE=1
oci_native_finalize
printf 'PROXMENUX_RESULT=%s\n' "$(printf '%s' "$RESULT" | base64 -w0)"
