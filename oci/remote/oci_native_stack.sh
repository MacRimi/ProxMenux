# Sourced by the dedicated installers after image resolution, before CT creation.
oci_native_begin() {
  OCI_NATIVE_PRIMARY=$1
  shift
  local root=/usr/local/share/proxmenux/oci/instances
  [[ ! -L $root && ! -L $root/.lock ]] || die "$(translate "The instance registry is not safe")"
  oci_quiet install -d -m 0700 "$root"
  exec 8>>"$root/.lock"
  chmod 600 "$root/.lock"
  flock -n 8 || die "$(translate "Another OCI operation is using the instance registry")"
  export PROXMENUX_INSTANCE_LOCK_FD=8
  export PROXMENUX_INSTANCE_LOCK_OWNER=$$
  if [[ ${PRIVATE_BRIDGE_CREATED:-0} == 1 ]]; then
    set -- --created-bridge "$PRIVATE_BRIDGE" "$@"
  fi
  oci_quiet python3 "$SCRIPT_DIR/oci_native_stack.py" begin "$OCI_NATIVE_PRIMARY" \
    --template "$TEMPLATE_FILE" --deployment "$DEPLOYMENT_FILE" \
    --adapter "$0" "$@"
  OCI_NATIVE_ACTIVE=1
}

# A failure returns to the caller instead of exiting inside a redirected call,
# so the caller's error report reaches the terminal and not the log.
pct() {
  if [[ ${1:-} == unmount && ${OCI_NATIVE_ACTIVE:-0} == 1 ]]; then
    if ! python3 "$SCRIPT_DIR/oci_native_stack.py" capture-rootfs "$2"; then
      command pct unmount "$2" 8>&- 9>&- || true
      return 1
    fi
  fi
  command pct "$@" 8>&- 9>&- || return
}

# The installation the registry prepared for a member.
oci_native_instance() {
  local record="/usr/local/share/proxmenux/oci/instances/${1}/oci-compose.json" id
  id=$(jq -r '.installation_id // empty' "$record" 2>/dev/null) || id=""
  [[ $id =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] \
    || die "$(translate "The stack registry is incomplete; review the private contracts.") (CT $1)"
  printf '%s' "$id"
}

# The pct create options of a member, from oci_create_container: its Notes
# name its installation from the start, so the start hook recognises it
# before the installation ends. Sets OCI_NATIVE_OPTIONS.
oci_native_create_options() {
  local vmid=$1 archive=$2 record="/usr/local/share/proxmenux/oci/instances/${1}/oci-compose.json" installation
  shift 2
  jq -e --arg archive "$archive" '.status == "installing" and .deployment.archive_volume == $archive' \
    "$record" >/dev/null 2>&1 \
    || die "$(translate "The container creation does not match the prepared instance") (CT $vmid)"
  installation=$(oci_native_instance "$vmid") || return 1
  OCI_NATIVE_OPTIONS=()
  while (($#)); do
    case $1 in
      --description) shift; (($#)) && shift ;;
      --description=*) shift ;;
      *) OCI_NATIVE_OPTIONS+=("$1"); shift ;;
    esac
  done
  OCI_NATIVE_OPTIONS+=(--description "proxmenux-instance=${installation}")
}

# A member once created, before it starts: its console is kept as its log and
# opens a shell, and a host directory shows what the host mounts inside it.
oci_native_created() {
  python3 "$SCRIPT_DIR/oci_nested_mounts.py" follow "$1" >>"${OCI_LOG:-/dev/null}" 2>&1 \
    || die "$(translate "Could not add the mount point:") CT $1"
  python3 "$SCRIPT_DIR/oci_console.py" configure "$1" >>"${OCI_LOG:-/dev/null}" 2>&1 \
    || die "$(translate "The console of the container could not be configured") (CT $1)"
}

# The application already runs and only its records are left: a Ctrl-C or a
# closed terminal does not leave it without them.
oci_native_finalize() {
  trap '' INT HUP TERM
  msg_info "$(translate "Saving the stack records...")"
  oci_quiet python3 "$SCRIPT_DIR/oci_native_stack.py" finalize "$OCI_NATIVE_PRIMARY"
  msg_ok "$(translate "Stack records saved")"
}

oci_native_failed() {
  [[ ${OCI_NATIVE_ACTIVE:-0} == 1 ]] || return 0
  oci_quiet python3 "$SCRIPT_DIR/oci_native_stack.py" failed "$OCI_NATIVE_PRIMARY" || true
}
