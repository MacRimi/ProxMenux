#!/bin/bash
# ==========================================================
# ProxMenux - Scheduled Backup Jobs
# ==========================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_SCRIPTS_LOCAL="$(cd "$SCRIPT_DIR/.." && pwd)"
LOCAL_SCRIPTS_DEFAULT="/usr/local/share/proxmenux/scripts"
LOCAL_SCRIPTS="$LOCAL_SCRIPTS_DEFAULT"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$LOCAL_SCRIPTS/utils.sh"

if [[ -f "$LOCAL_SCRIPTS_LOCAL/utils.sh" ]]; then
  LOCAL_SCRIPTS="$LOCAL_SCRIPTS_LOCAL"
  UTILS_FILE="$LOCAL_SCRIPTS/utils.sh"
elif [[ ! -f "$UTILS_FILE" ]]; then
  UTILS_FILE="$BASE_DIR/utils.sh"
fi

if [[ -f "$UTILS_FILE" ]]; then
  # shellcheck source=/dev/null
  source "$UTILS_FILE"
else
  echo "ERROR: utils.sh not found." >&2
  exit 1
fi

LIB_FILE="$SCRIPT_DIR/lib_host_backup_common.sh"
[[ ! -f "$LIB_FILE" ]] && LIB_FILE="$LOCAL_SCRIPTS_DEFAULT/backup_restore/lib_host_backup_common.sh"
if [[ -f "$LIB_FILE" ]]; then
  # shellcheck source=/dev/null
  source "$LIB_FILE"
else
  msg_error "$(translate "Cannot load backup library: lib_host_backup_common.sh")"
  exit 1
fi

JOBS_DIR="${PMX_BACKUP_JOBS_DIR:-/var/lib/proxmenux/backup-jobs}"
LOG_DIR="${PMX_BACKUP_LOG_DIR:-/var/log/proxmenux/backup-jobs}"
SYSTEMD_DIR="${PMX_BACKUP_SYSTEMD_DIR:-/etc/systemd/system}"
mkdir -p "$JOBS_DIR" "$LOG_DIR" >/dev/null 2>&1 || true

_job_file() { echo "${JOBS_DIR}/$1.env"; }
_job_paths_file() { echo "${JOBS_DIR}/$1.paths"; }
_service_file() { echo "${SYSTEMD_DIR}/proxmenux-backup-$1.service"; }
_timer_file() { echo "${SYSTEMD_DIR}/proxmenux-backup-$1.timer"; }

_scheduler_systemctl() {
  [[ "${PMX_BACKUP_NO_SYSTEMCTL:-0}" == "1" ]] && return 0
  systemctl "$@"
}

_normalize_uint() {
  local v="${1:-0}"
  [[ "$v" =~ ^[0-9]+$ ]] || v=0
  echo "$v"
}

_write_job_env() {
  local file="$1"
  shift
  {
    echo "# ProxMenux scheduled backup job"
    local kv key val
    for kv in "$@"; do
      key="${kv%%=*}"
      val="${kv#*=}"
      printf '%s=%q\n' "$key" "$val"
    done
  } > "$file"
}

_list_jobs() {
  local f
  for f in "$JOBS_DIR"/*.env; do
    [[ -f "$f" ]] || continue
    basename "$f" .env
  done | sort
}

# Same as _list_jobs but skips one-shot manual runs (Sprint B).
# Manual entries are `.env` files with `MANUAL_RUN=1` — they're
# closed executions, not configured tasks. Used by "Show jobs"
# and "Run a job now" so those views only surface real backup
# tasks; Delete / Toggle keep using _list_jobs so the operator
# can still clean up leftover manual entries from those menus.
_list_scheduled_jobs() {
  local f id
  for f in "$JOBS_DIR"/*.env; do
    [[ -f "$f" ]] || continue
    grep -q '^MANUAL_RUN=1$' "$f" 2>/dev/null && continue
    id=$(basename "$f" .env)
    printf '%s\n' "$id"
  done | sort
}

# Returns 0 if the job is attached to a PVE vzdump storage (no systemd
# timer — the trigger comes from the vzdump hook, matched by PVE_STORAGE
# against $STOREID set by PVE for every backup phase).
_job_is_attached() {
  local id="$1" f storage
  f=$(_job_file "$id")
  [[ -f "$f" ]] || return 1
  storage=$(_job_env_get "$id" "PVE_STORAGE" || echo "")
  [[ -n "$storage" ]]
}

# Literal systemd expressions, never translated.
CALENDAR_EXAMPLES="daily, 02:30, Mon..Fri 03:00"

_calendar_is_valid() {
  [[ "${PMX_BACKUP_NO_SYSTEMCTL:-0}" == "1" ]] && return 0
  command -v systemd-analyze >/dev/null 2>&1 || return 0
  systemd-analyze calendar "$1" >/dev/null 2>&1
}

# Reads a key=val pair from the job .env file (handles `printf %q`
# quoting that _write_job_env produces).
_job_env_get() {
  local id="$1" key="$2" f raw
  f=$(_job_file "$id")
  [[ -f "$f" ]] || return 1
  raw=$(grep -E "^${key}=" "$f" | head -1 | cut -d'=' -f2-)
  eval "echo $raw" 2>/dev/null || echo "$raw"
}

_set_job_enabled() {
  local id="$1" value="$2" file tmp
  file=$(_job_file "$id")
  [[ -f "$file" ]] || return 1
  tmp="${file}.tmp.$$"
  awk -v value="$value" '
    BEGIN { found=0 }
    /^ENABLED=/ { print "ENABLED=" value; found=1; next }
    { print }
    END { if (!found) print "ENABLED=" value }
  ' "$file" > "$tmp" || { rm -f "$tmp"; return 1; }
  chmod --reference="$file" "$tmp" 2>/dev/null || chmod 600 "$tmp"
  mv -f "$tmp" "$file"
}

_show_job_status() {
  local id="$1"
  if _job_is_attached "$id"; then
    local storage
    storage=$(_job_env_get "$id" "PVE_STORAGE")
    local enabled
    enabled=$(_job_env_get "$id" "ENABLED")
    [[ "$enabled" == "0" ]] && { echo "attached(disabled) → storage:$storage"; return; }
    echo "attached → storage:$storage"
    return
  fi
  local timer_state="disabled" service_state
  systemctl is-enabled --quiet "proxmenux-backup-${id}.timer" >/dev/null 2>&1 && timer_state="enabled"
  service_state=$(systemctl is-active "proxmenux-backup-${id}.service" 2>/dev/null || echo "inactive")
  if [[ "$service_state" == "active" ]]; then
    echo "running"
  elif [[ "$timer_state" == "enabled" ]]; then
    echo "enabled"
  else
    echo "disabled"
  fi
}

_write_job_units() {
  local id="$1"
  local on_calendar="$2"
  local runner="$LOCAL_SCRIPTS/backup_restore/run_scheduled_backup.sh"
  [[ ! -f "$runner" ]] && runner="$SCRIPT_DIR/run_scheduled_backup.sh"
  mkdir -p "$SYSTEMD_DIR" || return 1

  cat > "$(_service_file "$id")" <<EOF
[Unit]
Description=ProxMenux Scheduled Backup Job (${id})
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=${runner} ${id}
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=7
EOF

  cat > "$(_timer_file "$id")" <<EOF
[Unit]
Description=ProxMenux Scheduled Backup Timer (${id})

[Timer]
OnCalendar=${on_calendar}
Persistent=true
RandomizedDelaySec=120
Unit=proxmenux-backup-${id}.service

[Install]
WantedBy=timers.target
EOF

  _scheduler_systemctl daemon-reload >/dev/null 2>&1 || true
}

_sanitize_restored_job() {
  local env_file="$1" expected_id="$2" paths_file="$3"
  command -v python3 >/dev/null 2>&1 || {
    echo "Cannot validate restored backup job ${expected_id}: python3 is unavailable." >&2
    return 1
  }

  python3 - "$env_file" "$expected_id" "$paths_file" <<'PY'
import os
import re
import shlex
import stat
import sys
import tempfile

env_path, expected_id, paths_path = sys.argv[1:]
allowed = {
    'JOB_ID', 'BACKEND', 'PVE_PARENT_JOB', 'PVE_STORAGE', 'ON_CALENDAR',
    'PROFILE_MODE', 'ENABLED', 'KEEP_LAST', 'KEEP_HOURLY', 'KEEP_DAILY',
    'KEEP_WEEKLY', 'KEEP_MONTHLY', 'KEEP_YEARLY', 'LOCAL_DEST_DIR',
    'LOCAL_ARCHIVE_EXT', 'BORG_REPO', 'BORG_PASSPHRASE',
    'BORG_ENCRYPT_MODE', 'PBS_REPOSITORY', 'PBS_PASSWORD', 'PBS_BACKUP_ID',
    'PBS_KEYFILE', 'PBS_ENCRYPTION_PASSWORD', 'PBS_FINGERPRINT', 'MANUAL_RUN',
    'PBS_DESTINATION',
}
key_re = re.compile(r'^[A-Z][A-Z0-9_]*$')
id_re = re.compile(r'^[A-Za-z0-9_-]+$')
dest_re = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9._-]*')
values = {}
order = []

try:
    env_stat = os.lstat(env_path)
    paths_stat = os.lstat(paths_path)
    if not stat.S_ISREG(env_stat.st_mode) or not stat.S_ISREG(paths_stat.st_mode):
        raise ValueError('job definition and paths list must be regular files')
    with open(env_path, encoding='utf-8') as handle:
        for line_number, raw in enumerate(handle, 1):
            line = raw.strip()
            if not line or line.startswith('#'):
                continue
            if '=' not in line:
                raise ValueError(f'line {line_number} is not KEY=value')
            key, rhs = line.split('=', 1)
            if not key_re.fullmatch(key) or key not in allowed:
                raise ValueError(f'line {line_number} contains unsupported key {key!r}')
            parsed = shlex.split(rhs, posix=True)
            if len(parsed) != 1:
                raise ValueError(f'line {line_number} does not contain one safely quoted value')
            if key not in values:
                order.append(key)
            values[key] = parsed[0]

    for required in ('JOB_ID', 'BACKEND', 'PROFILE_MODE', 'ENABLED'):
        if required not in values:
            raise ValueError(f'missing required key {required}')
    if not id_re.fullmatch(expected_id) or values['JOB_ID'] != expected_id:
        raise ValueError('JOB_ID does not match the file name')
    if values['BACKEND'] not in {'local', 'borg', 'pbs'}:
        raise ValueError('unsupported BACKEND')
    if values['PROFILE_MODE'] not in {'default', 'custom'}:
        raise ValueError('unsupported PROFILE_MODE')
    if values['ENABLED'] not in {'0', '1'}:
        raise ValueError('ENABLED must be 0 or 1')
    if values.get('MANUAL_RUN', '0') not in {'0', '1'}:
        raise ValueError('MANUAL_RUN must be 0 or 1')
    if not values.get('PVE_STORAGE') and values.get('MANUAL_RUN') != '1' and not values.get('ON_CALENDAR'):
        raise ValueError('standalone job has no ON_CALENDAR value')
    if any(char in values.get('ON_CALENDAR', '') for char in ('\r', '\n', '\x00')):
        raise ValueError('ON_CALENDAR contains invalid control characters')
    # The runner reads a destination's secret by this name. A value
    # hb_pbs_destination_name_valid rejects is dropped, so the job falls
    # back to its repository like jobs saved before the name existed.
    if 'PBS_DESTINATION' in values and not dest_re.fullmatch(values['PBS_DESTINATION']):
        del values['PBS_DESTINATION']
        order.remove('PBS_DESTINATION')

    with open(paths_path, encoding='utf-8') as handle:
        paths = [line.strip() for line in handle if line.strip()]
    if not paths or any(not path.startswith('/') or '\x00' in path for path in paths):
        raise ValueError('paths file must contain at least one absolute path')

    fd, temp_path = tempfile.mkstemp(prefix='.restore-', dir=os.path.dirname(env_path), text=True)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write('# ProxMenux scheduled backup job\n')
            for key in order:
                handle.write(f'{key}={shlex.quote(values[key])}\n')
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, env_path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
except (OSError, ValueError) as exc:
    print(f'{expected_id}: {exc}', file=sys.stderr)
    raise SystemExit(1)
PY
}

_reconcile_restored_jobs() {
  local total=0 restored=0 invalid=0 attached=0 disabled=0 hook_needed=0
  local env_file id paths_file manual enabled on_calendar

  mkdir -p "$JOBS_DIR" "$SYSTEMD_DIR" || return 1
  for env_file in "$JOBS_DIR"/*.env; do
    [[ -f "$env_file" ]] || continue
    total=$((total + 1))
    id="$(basename "$env_file" .env)"
    paths_file="$(_job_paths_file "$id")"

    if [[ ! -f "$paths_file" ]] || ! _sanitize_restored_job "$env_file" "$id" "$paths_file"; then
      invalid=$((invalid + 1))
      continue
    fi

    manual=$(_job_env_get "$id" MANUAL_RUN || echo 0)
    if [[ "$manual" == "1" ]]; then
      rm -f "$(_service_file "$id")" "$(_timer_file "$id")"
      continue
    fi

    enabled=$(_job_env_get "$id" ENABLED || echo 0)
    if _job_is_attached "$id"; then
      rm -f "$(_service_file "$id")" "$(_timer_file "$id")"
      attached=$((attached + 1))
      hook_needed=1
      [[ "$enabled" == "1" ]] || disabled=$((disabled + 1))
      restored=$((restored + 1))
      continue
    fi

    on_calendar=$(_job_env_get "$id" ON_CALENDAR || echo "")
    if ! _calendar_is_valid "$on_calendar"; then
      echo "${id}: invalid systemd OnCalendar expression." >&2
      invalid=$((invalid + 1))
      continue
    fi

    if ! _write_job_units "$id" "$on_calendar"; then
      echo "${id}: could not reconstruct systemd units." >&2
      invalid=$((invalid + 1))
      continue
    fi
    if [[ "$enabled" == "1" ]]; then
      _scheduler_systemctl enable --now "proxmenux-backup-${id}.timer" >/dev/null 2>&1 || {
        invalid=$((invalid + 1))
        continue
      }
    else
      _scheduler_systemctl disable --now "proxmenux-backup-${id}.timer" >/dev/null 2>&1 || true
      disabled=$((disabled + 1))
    fi
    restored=$((restored + 1))
  done

  _scheduler_systemctl daemon-reload >/dev/null 2>&1 || true
  if (( hook_needed )) && [[ "${PMX_BACKUP_NO_SYSTEMCTL:-0}" != "1" ]]; then
    hb_install_vzdump_hook >/dev/null 2>&1 || invalid=$((invalid + 1))
  fi

  printf 'Backup jobs reconciled: total=%d restored=%d attached=%d disabled=%d invalid=%d\n' \
    "$total" "$restored" "$attached" "$disabled" "$invalid"
  (( invalid == 0 ))
}

# systemd rejects a time after daily, weekly or monthly, and a job saved that
# way has a timer that never fires. Returns the expression systemd accepts.
_repaired_calendar() {
  [[ "$1" =~ ^(daily|weekly|monthly)[[:space:]]+([0-9]{1,2}:[0-9]{2}(:[0-9]{2})?)$ ]] || return 1
  case "${BASH_REMATCH[1]}" in
    daily) echo "${BASH_REMATCH[2]}" ;;
    weekly) echo "Mon ${BASH_REMATCH[2]}" ;;
    monthly) echo "*-*-01 ${BASH_REMATCH[2]}" ;;
  esac
}

_repair_job_schedules() {
  local env_file id on_calendar fixed line
  for env_file in "$JOBS_DIR"/*.env; do
    [[ -f "$env_file" ]] || continue
    id="$(basename "$env_file" .env)"
    [[ "$(_job_env_get "$id" MANUAL_RUN || echo 0)" == "1" ]] && continue
    _job_is_attached "$id" && continue
    on_calendar=$(_job_env_get "$id" ON_CALENDAR || echo "")
    [[ -n "$on_calendar" ]] || continue
    _calendar_is_valid "$on_calendar" && continue
    fixed=$(_repaired_calendar "$on_calendar") || continue
    _calendar_is_valid "$fixed" || continue

    printf -v line 'ON_CALENDAR=%q' "$fixed"
    LINE="$line" awk '/^ON_CALENDAR=/ { print ENVIRON["LINE"]; next } { print }' \
      "$env_file" > "${env_file}.tmp" && mv "${env_file}.tmp" "$env_file" || continue
    _write_job_units "$id" "$fixed" || continue
    if [[ "$(_job_env_get "$id" ENABLED || echo 0)" == "1" ]]; then
      _scheduler_systemctl enable --now "proxmenux-backup-${id}.timer" >/dev/null 2>&1 || true
    fi
  done
}

_prompt_retention() {
  local __out_var="$1"
  local last hourly daily weekly monthly yearly
  last=$(dialog --backtitle "ProxMenux" --title "$(translate "Retention")" \
    --inputbox "$(translate "keep-last (0 disables)")" 9 60 "7" 3>&1 1>&2 2>&3) || return 1
  hourly=$(dialog --backtitle "ProxMenux" --title "$(translate "Retention")" \
    --inputbox "$(translate "keep-hourly (0 disables)")" 9 60 "0" 3>&1 1>&2 2>&3) || return 1
  daily=$(dialog --backtitle "ProxMenux" --title "$(translate "Retention")" \
    --inputbox "$(translate "keep-daily (0 disables)")" 9 60 "7" 3>&1 1>&2 2>&3) || return 1
  weekly=$(dialog --backtitle "ProxMenux" --title "$(translate "Retention")" \
    --inputbox "$(translate "keep-weekly (0 disables)")" 9 60 "4" 3>&1 1>&2 2>&3) || return 1
  monthly=$(dialog --backtitle "ProxMenux" --title "$(translate "Retention")" \
    --inputbox "$(translate "keep-monthly (0 disables)")" 9 60 "3" 3>&1 1>&2 2>&3) || return 1
  yearly=$(dialog --backtitle "ProxMenux" --title "$(translate "Retention")" \
    --inputbox "$(translate "keep-yearly (0 disables)")" 9 60 "0" 3>&1 1>&2 2>&3) || return 1

  last=$(_normalize_uint "$last")
  hourly=$(_normalize_uint "$hourly")
  daily=$(_normalize_uint "$daily")
  weekly=$(_normalize_uint "$weekly")
  monthly=$(_normalize_uint "$monthly")
  yearly=$(_normalize_uint "$yearly")

  local -n out="$__out_var"
  out=(
    "KEEP_LAST=$last"
    "KEEP_HOURLY=$hourly"
    "KEEP_DAILY=$daily"
    "KEEP_WEEKLY=$weekly"
    "KEEP_MONTHLY=$monthly"
    "KEEP_YEARLY=$yearly"
  )
}

# Builds a "host backup attached to a PVE vzdump job" — no systemd
# timer is created; the trigger is the vzdump hook that fires when
# the parent job runs. Schedule and retention come from the parent.
_create_job_attached() {
  local id="$1"
  local backend="$2"

  local -a jobs=()
  mapfile -t jobs < <(hb_pve_list_vzdump_jobs_for_backend "$backend")
  if (( ${#jobs[@]} == 0 )); then
    local empty_message
    if [[ "$backend" == "pbs" ]]; then
      empty_message=$(translate "No matching PVE vzdump jobs were found for the PBS backend.")
    else
      empty_message=$(translate "No matching PVE vzdump jobs were found for the local archive backend.")
    fi
    dialog --backtitle "ProxMenux" --title "$(translate "No compatible PVE jobs")" \
      --msgbox "$empty_message" 8 70
    return 1
  fi

  local -a menu=()
  local i=1 row pve_id pve_storage _ pve_schedule _pve_prune pve_enabled
  for row in "${jobs[@]}"; do
    IFS=$'\t' read -r pve_id pve_storage _ pve_schedule _pve_prune pve_enabled <<<"$row"
    local label="${pve_id}  ·  ${pve_storage}  ·  ${pve_schedule}"
    [[ "$pve_enabled" == "0" ]] && label+="  $(translate "(disabled)")"
    menu+=("$i" "$label")
    ((i++))
  done
  local sel
  sel=$(dialog --backtitle "ProxMenux" --title "$(translate "Pick PVE vzdump job")" \
    --menu "\n$(translate "Select the parent job to attach to:")" \
    "$HB_UI_MENU_H" "$HB_UI_MENU_W" "$HB_UI_MENU_LIST" "${menu[@]}" \
    3>&1 1>&2 2>&3) || return 1

  local pve_prune
  IFS=$'\t' read -r pve_id pve_storage _ pve_schedule pve_prune pve_enabled <<<"${jobs[$((sel-1))]}"

  local profile_mode
  profile_mode=$(dialog --backtitle "ProxMenux" --title "$(translate "Profile")" \
    --menu "\n$(translate "Select backup profile:")" 12 68 4 \
    "default" "Default critical paths" \
    "custom"  "Custom selected paths" \
    3>&1 1>&2 2>&3) || return 1

  local -a paths=()
  hb_select_profile_paths "$profile_mode" paths || return 1

  local -a lines=(
    "JOB_ID=$id"
    "BACKEND=$backend"
    "PVE_PARENT_JOB=$pve_id"
    "PVE_STORAGE=$pve_storage"
    "PROFILE_MODE=$profile_mode"
    "ENABLED=1"
  )

  # Inherit retention from the parent job (one KEEP_* per prune-backups key).
  local kv
  while IFS= read -r kv; do
    [[ -n "$kv" ]] && lines+=("$kv")
  done < <(hb_pve_prune_to_keep_env "$pve_prune")

  case "$backend" in
    pbs)
      hb_select_pbs_repository || return 1
      # Attached-mode PBS jobs were being written without ever asking
      # about encryption — the runner then invoked
      # `proxmox-backup-client backup` with no `--keyfile`, so every
      # attached-mode backup landed on PBS unencrypted regardless of
      # what the operator would have picked. Same encryption prompt as
      # `_create_job_new`: hb_ask_pbs_encryption sets
      # HB_PBS_KEYFILE_OPT / HB_PBS_ENC_PASS which we translate into
      # PBS_KEYFILE / PBS_ENCRYPTION_PASSWORD env lines the runner
      # reads. Cancel from the encryption dialog aborts the wizard
      # (return 1) so no half-configured job is saved.
      hb_ask_pbs_encryption || return 1
      local bid
      bid="hostcfg-$(hostname)"
      bid=$(dialog --backtitle "ProxMenux" --title "PBS" \
        --inputbox "$(translate "Backup ID for this job:")" \
        "$HB_UI_INPUT_H" "$HB_UI_INPUT_W" "$bid" 3>&1 1>&2 2>&3) || return 1
      bid=$(echo "$bid" | tr -cs '[:alnum:]_-' '-' | sed 's/-*$//')
      # Same derivation as _create_job_new: HB_PBS_KEYFILE_OPT is the
      # full "--keyfile /path" string when encryption is accepted,
      # empty otherwise. Non-empty → write PBS_KEYFILE to the canonical
      # path so the Monitor Web (which detects encryption from a
      # non-empty PBS_KEYFILE line) shows the job as encrypted.
      local pbs_kf_val=""
      [[ -n "${HB_PBS_KEYFILE_OPT:-}" ]] && pbs_kf_val="$HB_STATE_DIR/pbs-key.conf"
      lines+=(
        "PBS_REPOSITORY=${HB_PBS_REPOSITORY}"
        "PBS_PASSWORD=${HB_PBS_SECRET}"
        "PBS_BACKUP_ID=${bid}"
        "PBS_KEYFILE=${pbs_kf_val}"
        "PBS_ENCRYPTION_PASSWORD=${HB_PBS_ENC_PASS:-}"
        # Resolved by hb_select_pbs_repository. Persist it so the runner
        # doesn't have to re-derive it — it can only do that for
        # Datacenter-managed storages.
        "PBS_FINGERPRINT=${HB_PBS_FINGERPRINT:-}"
      )
      # The runner reads the destination's namespace by this name. Jobs
      # on the datastore root go without it, as they always did.
      if [[ -n "${HB_PBS_NAMESPACE:-}" && -n "${HB_PBS_NAME:-}" ]]; then
        lines+=("PBS_DESTINATION=${HB_PBS_NAME}")
      fi
      ;;
    local)
      # Derive the dump directory from the storage entry. PVE stores
      # vzdump archives under <path>/dump/ when the storage is dir/nfs.
      local dest_dir="/var/lib/vz/dump"
      local sp
      sp=$(awk -v sid="$pve_storage" '
          /^[a-z]+:[[:space:]]/ { in_block=($2==sid) }
          in_block && /^[[:space:]]+path[[:space:]]/ { sub(/^[[:space:]]+path[[:space:]]+/,""); print; exit }
      ' /etc/pve/storage.cfg) || true
      [[ -n "$sp" ]] && dest_dir="${sp%/}/dump"
      lines+=("LOCAL_DEST_DIR=$dest_dir" "LOCAL_ARCHIVE_EXT=tar.zst")
      ;;
  esac

  _write_job_env "$(_job_file "$id")" "${lines[@]}"
  : > "$(_job_paths_file "$id")"
  local p
  for p in "${paths[@]}"; do
    echo "$p" >> "$(_job_paths_file "$id")"
  done

  # No unit / timer — the trigger is the vzdump hook fired by the parent PVE job.
  hb_install_vzdump_hook >/dev/null 2>&1 || \
    msg_warn "$(translate "Could not install vzdump hook in /etc/vzdump.conf")"

  show_proxmenux_logo
  msg_title "$(translate "Host backup attached to PVE job")"
  echo
  echo -e "${TAB}${BGN}$(translate "Job ID:")${CL} ${BL}${id}${CL}"
  echo -e "${TAB}${BGN}$(translate "Attached to PVE job:")${CL} ${BL}${pve_id}${CL}"
  echo -e "${TAB}${BGN}$(translate "Inherited schedule:")${CL} ${BL}${pve_schedule}${CL}"
  echo -e "${TAB}${BGN}$(translate "Inherited retention:")${CL} ${BL}${pve_prune}${CL}"
  echo -e "${TAB}${BGN}$(translate "Backend:")${CL} ${BL}${backend} → ${pve_storage}${CL}"
  echo
  msg_success "$(translate "Press Enter to continue...")"
  read -r
  return 0
}

_create_job() {
  local id backend on_calendar profile_mode
  id=$(dialog --backtitle "ProxMenux" --title "$(translate "New backup job")" \
    --inputbox "$(translate "Job ID (letters, numbers, - _)")" 9 68 "my-host-backup" 3>&1 1>&2 2>&3) || return 1
  [[ -z "$id" ]] && return 1
  id=$(echo "$id" | tr -cs '[:alnum:]_-' '-' | sed 's/^-*//; s/-*$//')
  [[ -z "$id" ]] && return 1
  [[ -f "$(_job_file "$id")" ]] && {
    dialog --backtitle "ProxMenux" --title "$(translate "Error")" \
      --msgbox "$(translate "A job with this ID already exists.")" 8 62
    return 1
  }

  # Order: recommended backend first (PBS gets chunk-based dedup, native
  # PVE integration and paired keyfile recovery), then Borg, then plain
  # local archive. Matches the "recommended → alternatives" ordering used
  # elsewhere in the UI so a first-time user lands on the best default.
  backend=$(dialog --backtitle "ProxMenux" --title "$(translate "Backend")" \
    --menu "\n$(translate "Select backup backend:")" 14 70 6 \
    "pbs"   "Proxmox Backup Server (recommended)" \
    "borg"  "Borg repository" \
    "local" "Local archive" \
    3>&1 1>&2 2>&3) || return 1

  # Offer attach-mode for backends that map to a PVE storage. The
  # vzdump scheduler in PVE already handles trigger + retention for
  # VM/CT backups; the host backup can ride alongside it via a hook.
  # Borg has no PVE-side scheduler, so attach makes no sense there.
  if [[ "$backend" == "pbs" || "$backend" == "local" ]]; then
    local creation_mode
    creation_mode=$(dialog --backtitle "ProxMenux" --title "$(translate "How to schedule")" \
      --menu "\n$(translate "Choose how this host backup will be triggered:")" 14 78 4 \
      "new"    "$(translate "New scheduled job (own timer + retention)")" \
      "attach" "$(translate "Attach to an existing PVE vzdump job (inherit schedule + retention)")" \
      3>&1 1>&2 2>&3) || return 1
    if [[ "$creation_mode" == "attach" ]]; then
      # If no compatible PVE job exists yet, show a helpful pointer
      # instead of silently dropping back to "new" mode.
      if [[ -z "$(hb_pve_list_vzdump_jobs_for_backend "$backend" 2>/dev/null | head -1)" ]]; then
        local empty_message
        if [[ "$backend" == "pbs" ]]; then
          empty_message=$(translate "No matching PVE vzdump jobs were found for the PBS backend.")
        else
          empty_message=$(translate "No matching PVE vzdump jobs were found for the local archive backend.")
        fi
        dialog --backtitle "ProxMenux" --title "$(translate "No compatible PVE jobs")" \
          --msgbox "$empty_message"$'\n\n'"$(translate "Create one first in Datacenter → Backup, then return here to attach.")" \
          12 78
        return 1
      fi
      _create_job_attached "$id" "$backend"
      return $?
    fi
  fi

  on_calendar=$(dialog --backtitle "ProxMenux" --title "$(translate "Schedule")" \
    --inputbox "$(translate "systemd OnCalendar expression")"$'\n'"$(translate "Examples:") ${CALENDAR_EXAMPLES}" \
    11 72 "daily" 3>&1 1>&2 2>&3) || return 1
  [[ -z "$on_calendar" ]] && return 1
  # A timer with an invalid expression never fires and reports no error.
  while ! _calendar_is_valid "$on_calendar"; do
    dialog --backtitle "ProxMenux" --title "$(translate "Schedule")" \
      --msgbox "$(translate "This schedule is not valid.")"$'\n'"$(translate "Examples:") ${CALENDAR_EXAMPLES}" 9 72
    on_calendar=$(dialog --backtitle "ProxMenux" --title "$(translate "Schedule")" \
      --inputbox "$(translate "systemd OnCalendar expression")"$'\n'"$(translate "Examples:") ${CALENDAR_EXAMPLES}" \
      11 72 "$on_calendar" 3>&1 1>&2 2>&3) || return 1
    [[ -z "$on_calendar" ]] && return 1
  done

  profile_mode=$(dialog --backtitle "ProxMenux" --title "$(translate "Profile")" \
    --menu "\n$(translate "Select backup profile:")" 12 68 4 \
    "default" "Default critical paths" \
    "custom"  "Custom selected paths" \
    3>&1 1>&2 2>&3) || return 1

  local -a paths=()
  hb_select_profile_paths "$profile_mode" paths || return 1

  local -a retention=()
  _prompt_retention retention || return 1

  local -a lines=(
    "JOB_ID=$id"
    "BACKEND=$backend"
    "ON_CALENDAR=$on_calendar"
    "PROFILE_MODE=$profile_mode"
    "ENABLED=1"
  )
  lines+=("${retention[@]}")

  case "$backend" in
    local)
      local dest_dir ext
      dest_dir=$(hb_select_local_target) || return 1
      ext=$(dialog --backtitle "ProxMenux" --title "$(translate "Archive format")" \
        --menu "\n$(translate "Select local archive format:")" 12 62 4 \
        "tar.zst" "tar + zstd (preferred)" \
        "tar.gz"  "tar + gzip" \
        3>&1 1>&2 2>&3) || return 1
      lines+=("LOCAL_DEST_DIR=$dest_dir" "LOCAL_ARCHIVE_EXT=$ext")
      ;;
    borg)
      local repo passphrase
      hb_select_borg_repo repo || return 1
      hb_prepare_borg_passphrase || return 1
      passphrase="${BORG_PASSPHRASE:-}"
      lines+=(
        "BORG_REPO=$repo"
        "BORG_PASSPHRASE=$passphrase"
        "BORG_ENCRYPT_MODE=${BORG_ENCRYPT_MODE:-none}"
      )
      ;;
    pbs)
      hb_select_pbs_repository || return 1
      # Propagate the operator cancel from the encryption dialog so the
      # wizard drops back to the previous step instead of saving a job
      # spec with a half-configured encryption block.
      hb_ask_pbs_encryption || return 1
      local bid
      bid="hostcfg-$(hostname)"
      bid=$(dialog --backtitle "ProxMenux" --title "PBS" \
        --inputbox "$(translate "Backup ID for this job:")" \
        "$HB_UI_INPUT_H" "$HB_UI_INPUT_W" "$bid" 3>&1 1>&2 2>&3) || return 1
      bid=$(echo "$bid" | tr -cs '[:alnum:]_-' '-' | sed 's/-*$//')
      # PBS_KEYFILE: `hb_ask_pbs_encryption` sets HB_PBS_KEYFILE_OPT
      # to the FULL CLI flag string ("--keyfile /path") when
      # encryption is accepted, and leaves it empty otherwise. The
      # previous read of `HB_PBS_KEYFILE` was picking up an unset
      # variable and always wrote an empty PBS_KEYFILE — so the
      # Monitor Web (which detects encryption from a non-empty
      # PBS_KEYFILE line) surfaced every CLI-created encrypted job
      # as unencrypted. Derive the canonical path from
      # HB_PBS_KEYFILE_OPT presence instead.
      local pbs_kf_val=""
      [[ -n "${HB_PBS_KEYFILE_OPT:-}" ]] && pbs_kf_val="$HB_STATE_DIR/pbs-key.conf"
      lines+=(
        "PBS_REPOSITORY=${HB_PBS_REPOSITORY}"
        "PBS_PASSWORD=${HB_PBS_SECRET}"
        "PBS_BACKUP_ID=${bid}"
        "PBS_KEYFILE=${pbs_kf_val}"
        "PBS_ENCRYPTION_PASSWORD=${HB_PBS_ENC_PASS:-}"
        # Resolved by hb_select_pbs_repository. Persist it so the runner
        # doesn't have to re-derive it — it can only do that for
        # Datacenter-managed storages.
        "PBS_FINGERPRINT=${HB_PBS_FINGERPRINT:-}"
      )
      # The runner reads the destination's namespace by this name. Jobs
      # on the datastore root go without it, as they always did.
      if [[ -n "${HB_PBS_NAMESPACE:-}" && -n "${HB_PBS_NAME:-}" ]]; then
        lines+=("PBS_DESTINATION=${HB_PBS_NAME}")
      fi
      ;;
  esac

  _write_job_env "$(_job_file "$id")" "${lines[@]}"

  : > "$(_job_paths_file "$id")"
  local p
  for p in "${paths[@]}"; do
    echo "$p" >> "$(_job_paths_file "$id")"
  done

  _write_job_units "$id" "$on_calendar"
  systemctl enable --now "proxmenux-backup-${id}.timer" >/dev/null 2>&1 || true

  show_proxmenux_logo
  msg_title "$(translate "Scheduled backup job created")"
  echo -e ""
  echo -e "${TAB}${BGN}$(translate "Job ID:")${CL} ${BL}${id}${CL}"
  echo -e "${TAB}${BGN}$(translate "Backend:")${CL} ${BL}${backend}${CL}"
  echo -e "${TAB}${BGN}$(translate "Schedule:")${CL} ${BL}${on_calendar}${CL}"
  echo -e "${TAB}${BGN}$(translate "Status:")${CL} ${BL}$(_show_job_status "$id")${CL}"
  echo -e ""
  msg_success "$(translate "Press Enter to continue...")"
  read -r
  return 0
}

_pick_job() {
  local title="$1"
  local __out_var="$2"
  # Optional scope: "all" (default) surfaces every .env in JOBS_DIR
  # including one-shot manual runs; "scheduled" filters those out so
  # Run-now only shows real configured tasks. Delete / Toggle keep
  # the default so the operator can still clean up manual leftovers.
  local scope="${3:-all}"

  local -a ids=()
  if [[ "$scope" == "scheduled" ]]; then
    mapfile -t ids < <(_list_scheduled_jobs)
  else
    mapfile -t ids < <(_list_jobs)
  fi
  if [[ ${#ids[@]} -eq 0 ]]; then
    dialog --backtitle "ProxMenux" --title "$(translate "No jobs")" \
      --msgbox "$(translate "No scheduled backup jobs found.")" 8 62
    return 1
  fi

  # Build the menu rows. The loop variable is INTENTIONALLY named
  # `_iter_id` (not `id`) — every caller passes "id" as $__out_var so
  # the nameref below should point at the caller's local. A loop
  # variable named `id` here would shadow it, and the nameref would
  # silently write into _pick_job's own scope instead, leaving the
  # caller with an empty string. That manifested as:
  #   ✓ Job timer enabled: (empty)
  #   run_scheduled_backup.sh: Usage: ... <job_id>
  # Both reported on 2026-06-07.
  local -a menu=()
  local i=1 _iter_id
  for _iter_id in "${ids[@]}"; do
    menu+=("$i" "$_iter_id [$(_show_job_status "$_iter_id")]")
    ((i++))
  done
  local sel
  sel=$(dialog --backtitle "ProxMenux" --title "$title" \
    --menu "\n$(translate "Select a job:")" "$HB_UI_MENU_H" "$HB_UI_MENU_W" "$HB_UI_MENU_LIST" \
    "${menu[@]}" 3>&1 1>&2 2>&3) || return 1

  local picked="${ids[$((sel-1))]}"
  local -n out="$__out_var"
  out="$picked"
  return 0
}

# Common screen reset for any post-dialog action result. The
# `dialog` calls in this script leave their box drawn on screen
# even after the user has confirmed; without this reset, the
# subsequent msg_ok / msg_warn / "Press Enter" output renders
# in the bottom-left corner UNDER the leftover dialog box.
# show_proxmenux_logo already runs `clear` internally, so we
# don't add another one — the convention used across proxmenux
# (create_vm_menu.sh, config_menu.sh, menu_post_install.sh) is:
#     show_proxmenux_logo → msg_title → result message
# Reported 2026-06-07 when the operator hit "Run job now" and
# saw "Job executed successfully" floating over the picker.
_render_action_screen() {
  show_proxmenux_logo
  msg_title "$1"
}

_job_run_now() {
  # "scheduled" scope — one-shot manual runs are closed executions,
  # not tasks to re-fire. Filtering them out of this picker prevents
  # accidental re-runs of an operator's past manual backups.
  local id=""
  _pick_job "$(translate "Run job now")" id scheduled || return 1
  # Defensive guard against a future regression of the nameref-shadowing
  # bug that left $id empty here on 2026-06-07. Without this, the runner
  # gets called with no argument and emits "Usage: ... <job_id>".
  if [[ -z "$id" ]]; then
    _render_action_screen "$(translate "Run job now")"
    msg_error "$(translate "Job selection returned empty id — aborting.")"
    msg_success "$(translate "Press Enter to continue...")"
    read -r
    return 1
  fi

  local runner="$LOCAL_SCRIPTS/backup_restore/run_scheduled_backup.sh"
  [[ ! -f "$runner" ]] && runner="$SCRIPT_DIR/run_scheduled_backup.sh"

  # Foreground execution — the runner detects TTY and prints a
  # colored progress layout (mirrors _bk_local in backup_host.sh).
  # Plain-text log file is still written for audit / scheduler runs.
  _render_action_screen "$(translate "Running backup job:") $id"
  echo
  "$runner" "$id"
  local runner_exit
  runner_exit=$?

  echo
  msg_success "$(translate "Press Enter to continue...")"
  read -r
  return $runner_exit
}

_job_toggle() {
  # "scheduled" scope — one-shot manual runs carry ENABLED=0 by
  # definition and can't be re-fired from a timer, so offering them
  # in this picker was noise. Delete keeps the "all" scope so the
  # operator can still clean up manual entries from that menu.
  local id=""
  _pick_job "$(translate "Enable/Disable job")" id scheduled || return 1
  if [[ -z "$id" ]]; then
    _render_action_screen "$(translate "Enable/Disable job")"
    msg_error "$(translate "Job selection returned empty id — aborting.")"
    msg_success "$(translate "Press Enter to continue...")"
    read -r
    return 1
  fi

  local action_label
  if _job_is_attached "$id"; then
    # Attached jobs have no systemd timer — flip the ENABLED flag in
    # the .env so the vzdump hook respects it on the next parent run.
    local f current
    f=$(_job_file "$id")
    current=$(_job_env_get "$id" "ENABLED")
    if [[ "$current" == "0" ]]; then
      _set_job_enabled "$id" 1
      action_label="enabled"
    else
      _set_job_enabled "$id" 0
      action_label="disabled"
    fi
  else
    if systemctl is-enabled --quiet "proxmenux-backup-${id}.timer" >/dev/null 2>&1; then
      systemctl disable --now "proxmenux-backup-${id}.timer" >/dev/null 2>&1 || true
      _set_job_enabled "$id" 0
      action_label="disabled"
    else
      systemctl enable --now "proxmenux-backup-${id}.timer" >/dev/null 2>&1 || true
      _set_job_enabled "$id" 1
      action_label="enabled"
    fi
  fi

  _render_action_screen "$(translate "Enable/Disable job")"
  if [[ "$action_label" == "disabled" ]]; then
    msg_warn "$(translate "Job disabled:") $id"
  else
    msg_ok "$(translate "Job enabled:") $id"
  fi
  msg_success "$(translate "Press Enter to continue...")"
  read -r
}

_job_delete() {
  local id=""
  _pick_job "$(translate "Delete job")" id || return 1
  # An empty id here would build malformed unit paths like
  # /etc/systemd/system/proxmenux-backup-.timer, and the subsequent
  # rm -f would silently no-op against bogus paths — making it LOOK
  # like a successful delete while the real job stays untouched.
  if [[ -z "$id" ]]; then
    _render_action_screen "$(translate "Delete job")"
    msg_error "$(translate "Job selection returned empty id — aborting.")"
    msg_success "$(translate "Press Enter to continue...")"
    read -r
    return 1
  fi
  local confirm_body
  confirm_body="$(translate "Delete scheduled backup job?")"$'\n\n'"ID: ${id}"
  if _job_is_attached "$id"; then
    local storage
    storage=$(_job_env_get "$id" "PVE_STORAGE")
    confirm_body+=$'\n'"$(translate "Type: attached to PVE storage") ${storage}"
    confirm_body+=$'\n\n'"$(translate "Only the host backup hook is removed — PVE vzdump jobs targeting this storage stay intact.")"
  fi
  if ! whiptail --title "$(translate "Confirm delete")" \
    --yesno "$confirm_body" 14 70; then
    return 1
  fi
  systemctl disable --now "proxmenux-backup-${id}.timer" >/dev/null 2>&1 || true
  rm -f "$(_service_file "$id")" "$(_timer_file "$id")" "$(_job_file "$id")" "$(_job_paths_file "$id")"
  systemctl daemon-reload >/dev/null 2>&1 || true

  _render_action_screen "$(translate "Delete job")"
  msg_ok "$(translate "Job deleted:") $id"
  msg_success "$(translate "Press Enter to continue...")"
  read -r
}

_show_jobs() {
  local tmp
  tmp=$(mktemp) || return

  # Per-job block: header line with status badge + 3 detail lines
  # summarising the backend destination and the last run — same
  # information the Monitor UI shows on the Backups tab, condensed
  # for the shell dialog.
  local -a job_ids=()
  local id
  while IFS= read -r id; do
    [[ -z "$id" ]] && continue
    job_ids+=("$id")
  done < <(_list_scheduled_jobs)

  {
    echo "=== $(translate "Scheduled backup jobs") ==="
    echo ""
    if [[ ${#job_ids[@]} -eq 0 ]]; then
      translate "No scheduled backup jobs configured."
    else
      local status backend dest label profile last_run last_result
      for id in "${job_ids[@]}"; do
        status=$(_show_job_status "$id")
        backend=$(_job_env_get "$id" BACKEND || echo "")
        profile=$(_job_env_get "$id" PROFILE_MODE || echo default)
        case "$backend" in
          pbs)
            local pbs_repo pbs_bid
            pbs_repo=$(_job_env_get "$id" PBS_REPOSITORY || echo "?")
            pbs_bid=$(_job_env_get "$id" PBS_BACKUP_ID || echo "?")
            dest="$pbs_repo  (id=$pbs_bid)"
            label="PBS"
            ;;
          local)
            dest=$(_job_env_get "$id" LOCAL_DEST_DIR || echo "?")
            label="Local archive"
            ;;
          borg)
            dest=$(_job_env_get "$id" BORG_REPO || echo "?")
            label="Borg"
            ;;
          *)
            dest="?"
            label="${backend:-?}"
            ;;
        esac
        last_run=""; last_result=""
        if [[ -f "${LOG_DIR}/${id}-last.status" ]]; then
          local last_at
          last_at=$(grep -m1 '^RUN_AT=' "${LOG_DIR}/${id}-last.status" | cut -d= -f2-)
          last_result=$(grep -m1 '^RESULT=' "${LOG_DIR}/${id}-last.status" | cut -d= -f2-)
          # Trim the timezone suffix for readability (14:13:54 vs 14:13:54+02:00)
          last_run="${last_at%%+*}"
          last_run="${last_run%%-[0-9][0-9]:[0-9][0-9]}"
          last_run="${last_run/T/ }"
        fi

        printf "• %s   [%s]\n" "$id" "$status"
        printf "    %-9s %s · %s\n" "$(translate "Backend:")" "$label" "$dest"
        printf "    %-9s %s\n" "$(translate "Profile:")" "$profile"
        if [[ -n "$last_run" ]]; then
          printf "    %-9s %s  →  %s\n" "$(translate "Last run:")" "$last_run" "${last_result:-?}"
        else
          printf "    %-9s %s\n" "$(translate "Last run:")" "$(translate "never")"
        fi
        echo ""
      done
    fi
  } > "$tmp"

  # Same window size as the parent scheduler menu — keeps the
  # dimensions consistent across the flow instead of one dialog
  # shrinking or growing per view.
  dialog --backtitle "ProxMenux" --title "$(translate "Scheduled backup jobs")" \
    --textbox "$tmp" "$HB_UI_MENU_H" "$HB_UI_MENU_W" || true
  rm -f "$tmp"
}

main_menu() {
  while true; do
    local choice
    choice=$(dialog --backtitle "ProxMenux" \
      --title "$(translate "Backup scheduler and retention")" \
      --menu "\n$(translate "Choose action:")" "$HB_UI_MENU_H" "$HB_UI_MENU_W" "$HB_UI_MENU_LIST" \
      1 "$(translate "Create scheduled backup job")" \
      2 "$(translate "Show jobs and last run status")" \
      3 "$(translate "Run a job now")" \
      4 "$(translate "Enable / disable job timer")" \
      5 "$(translate "Delete job")" \
      0 "$(translate "Return")" \
      3>&1 1>&2 2>&3) || return 0

    case "$choice" in
      1) _create_job ;;
      2) _show_jobs ;;
      3) _job_run_now ;;
      4) _job_toggle ;;
      5) _job_delete ;;
      0) return 0 ;;
    esac
  done
}

if [[ "${1:-}" == "--reconcile-restored" ]]; then
  _reconcile_restored_jobs
  exit $?
fi

if [[ "${1:-}" == "--repair-schedules" ]]; then
  _repair_job_schedules
  exit 0
fi

load_language
initialize_cache
main_menu
