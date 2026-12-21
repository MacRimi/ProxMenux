#!/bin/bash
# ==========================================================
# ProxMenux - Apply Pending Restore On Boot
# ==========================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PENDING_BASE="${PMX_RESTORE_PENDING_BASE:-/var/lib/proxmenux/restore-pending}"
CURRENT_LINK="${PENDING_BASE}/current"
LOG_DIR="${PMX_RESTORE_LOG_DIR:-/var/log/proxmenux}"
DEST_PREFIX="${PMX_RESTORE_DEST_PREFIX:-/}"
PRE_BACKUP_BASE="${PMX_RESTORE_PRE_BACKUP_BASE:-/var/lib/proxmenux/pre-restore}"
RECOVERY_BASE="${PMX_RESTORE_RECOVERY_BASE:-/var/lib/proxmenux/recovery}"
# Same list as hb_state_dir_excludes: restore machinery stays with this host.
STATE_DIR_EXCLUDES=(
    --exclude=/restore-pending/
    --exclude=/pre-restore/
    --exclude=/recovery/
    --exclude=/restore-history/
    --exclude=/restore-state.json
    --exclude=/cluster-apply-pending
    --exclude=/post-restore-maintenance-pending
    --exclude=/exports/
    --exclude=/helpers_cache.json
)
# Same as the hot apply in backup_host.sh: the installed code of
# /usr/local/share/proxmenux stays, only the user's state is restored.
INSTALL_DIR_EXCLUDES=(
    --exclude=scripts/
    --exclude=web/
    --exclude=monitor-app/
    '--exclude=monitor-app.*/'
    --exclude=AppImage/
    --exclude=images/
    --exclude=json/
    --exclude=utils.sh
    --exclude=helpers_cache.json
    '--exclude=ProxMenux-Monitor.AppImage*'
    '--exclude=install_proxmenux*.sh'
    --exclude=restore-pending/
)
# Same list as RS_OCI_KEPT_PATHS in backup_host.sh: the OCI app records of this
# host and the OCI state that goes with them are never deleted nor replaced.
OCI_RECORDS_REL="usr/local/share/proxmenux/oci/instances"
OCI_KEPT_PATHS=(
    "$OCI_RECORDS_REL/"
    usr/local/share/proxmenux/oci/engine/
    usr/local/share/proxmenux/oci/installed.json
    usr/local/share/proxmenux/oci/.encryption_key
    var/lib/proxmenux/oci/jobs/
    var/lib/proxmenux/oci-installations/
)

# Brings back from a restore source the OCI state this host is missing, never
# replacing what it has: each record, job or installation entry absent here,
# and the Secure Gateway registry with its key when this host has no key. The
# OCI engine is code and is never restored. $1 and $2 are the source and
# destination of the restored path $3, relative to the root.
oci_fill_missing() {
    local src="${1%/}" dst="${2%/}" rel="${3%/}" kept k sub s d entry name
    for kept in "${OCI_KEPT_PATHS[@]}"; do
        k="${kept%/}"
        if [[ "$k" == "$rel" ]]; then
            sub=""
        elif [[ "$k" == "$rel"/* ]]; then
            sub="/${k#"$rel"/}"
        else
            continue
        fi
        s="$src$sub" d="$dst$sub"
        case "$k" in
            */oci/engine|*/oci/installed.json) continue ;;
            */oci/.encryption_key)
                if [[ -e "$s" && ! -e "$d" ]]; then
                    mkdir -p "$(dirname "$d")" && cp -a "$s" "$d" || continue
                    [[ -e "${s%/*}/installed.json" ]] && cp -a "${s%/*}/installed.json" "${d%/*}/installed.json"
                fi
                continue ;;
        esac
        [[ -d "$s" ]] || continue
        mkdir -p "$d" || continue
        for entry in "$s"/* "$s"/.[!.]*; do
            [[ -e "$entry" || -L "$entry" ]] || continue
            name="${entry##*/}"
            [[ "$name" == .lock ]] && continue
            [[ -e "$d/$name" || -L "$d/$name" ]] || cp -a "$entry" "$d/$name"
        done
    done
    return 0
}

mkdir -p "$LOG_DIR" "$PENDING_BASE/completed" >/dev/null 2>&1 || true
LOG_FILE="${LOG_DIR}/proxmenux-restore-onboot-$(date +%Y%m%d_%H%M%S).log"

exec >>"$LOG_FILE" 2>&1

echo "=== ProxMenux pending restore started at $(date -Iseconds) ==="

if [[ ! -e "$CURRENT_LINK" ]]; then
    echo "No pending restore link found. Nothing to do."
    exit 0
fi

PENDING_DIR="$(readlink -f "$CURRENT_LINK" 2>/dev/null || echo "$CURRENT_LINK")"
if [[ ! -d "$PENDING_DIR" ]]; then
    echo "Pending restore directory not found: $PENDING_DIR"
    rm -f "$CURRENT_LINK" >/dev/null 2>&1 || true
    exit 0
fi

APPLY_LIST="${PENDING_DIR}/apply-on-boot.list"
PLAN_ENV="${PENDING_DIR}/plan.env"
STATE_FILE="${PENDING_DIR}/state"

if [[ -f "$PLAN_ENV" ]]; then
    # shellcheck source=/dev/null
    source "$PLAN_ENV"
fi

: "${HB_RESTORE_INCLUDE_ZFS:=0}"
: "${HB_COMPAT_CROSS_VERSION:=0}"
: "${HB_COMPAT_KERNEL_DIRECTION:=same}"
: "${HB_HYDRATION_APPLIED:=0}"

if [[ ! -f "$APPLY_LIST" ]]; then
    echo "Apply list missing: $APPLY_LIST"
    echo "failed" >"$STATE_FILE"
    exit 1
fi

echo "Pending dir:      $PENDING_DIR"
echo "Apply list:       $APPLY_LIST"
echo "Include ZFS:      $HB_RESTORE_INCLUDE_ZFS"
echo "Cross-version:    $HB_COMPAT_CROSS_VERSION"
echo "Kernel direction: $HB_COMPAT_KERNEL_DIRECTION"

# Hardware-drift skips persisted by _rs_prepare_pending_restore.
# Each line is an absolute path; we drop any rel path that matches
# (exact or descendant) before writing it back to disk. Without this
# the post-boot apply restored e.g. /etc/kernel/proxmox-boot-uuids
# from the backup, leaving the new bootloader pointing at a stale
# EFI UUID.
RS_SKIP_PATHS=""
SKIP_PATHS_FILE="$PENDING_DIR/rs-skip-paths.txt"
if [[ -f "$SKIP_PATHS_FILE" ]]; then
    RS_SKIP_PATHS=$(cat "$SKIP_PATHS_FILE")
    # Skips come from two sources today: hardware drift and
    # cross-version safe restore. The label is generic so the log
    # is truthful without having to reconcile the two upstream.
    _skip_source_label="drift"
    [[ "${HB_COMPAT_CROSS_VERSION:-0}" == "1" ]] && _skip_source_label="drift + cross-version"
    echo "Skip paths:  $(wc -l <"$SKIP_PATHS_FILE") entries (${_skip_source_label})"
fi

echo "running" >"$STATE_FILE"

backup_root="${PRE_BACKUP_BASE}/$(date +%Y%m%d_%H%M%S)-onboot"
mkdir -p "$backup_root" >/dev/null 2>&1 || true

cluster_recovery_root=""
applied=0
skipped=0
failed=0
jobs_restored=0

while IFS= read -r rel; do
    [[ -z "$rel" ]] && continue

    src="${PENDING_DIR}/rootfs/${rel}"
    dst="${DEST_PREFIX%/}/${rel}"

    if [[ ! -e "$src" ]]; then
        ((skipped++))
        continue
    fi

    # Hardware-drift skip filter — three cases:
    #   1) "$rel" is exactly a skipped path → drop the whole rel
    #   2) "$rel" is under a skipped path → drop the whole rel
    #   3) A skipped path is under "$rel" (e.g. rel="etc/kernel" and
    #      skip="/etc/kernel/proxmox-boot-uuids") → keep applying rel
    #      but rsync with --exclude for the specific file, and NO
    #      --delete (so the host's existing file is preserved)
    RSYNC_EXCLUDES=()
    if [[ -n "$RS_SKIP_PATHS" ]]; then
        _abs="/$rel"
        _drop=0
        while IFS= read -r _skip; do
            [[ -z "$_skip" ]] && continue
            if [[ "$_abs" == "$_skip" || "$_abs" == "$_skip"/* ]]; then
                _drop=1
                break
            fi
            # Case 3: skip is under our rel — build a relative exclude
            if [[ "$_skip" == "$_abs"/* ]]; then
                _rel_skip="${_skip#"$_abs"/}"
                RSYNC_EXCLUDES+=(--exclude="$_rel_skip")
            fi
        done <<<"$RS_SKIP_PATHS"
        if (( _drop )); then
            echo "  drift-skip: $rel"
            ((skipped++))
            continue
        fi
    fi

    # Cluster data (/etc/pve, /var/lib/pve-cluster) goes into a
    # recovery dir for forensics/rollback, but unlike the live-
    # menu apply path we ALSO apply it for real here: at this
    # point in boot we're before networking.service, nothing is
    # talking to the cluster yet, so a `systemctl stop pve-cluster`
    # → copy → `systemctl start pve-cluster` is safe. This is the
    # whole reason the operator picked "schedule remaining for
    # next boot" instead of doing it live from SSH.
    if [[ "$rel" == etc/pve* ]] || [[ "$rel" == var/lib/pve-cluster* ]]; then
        if [[ -z "$cluster_recovery_root" ]]; then
            cluster_recovery_root="${RECOVERY_BASE}/$(date +%Y%m%d_%H%M%S)-onboot"
            mkdir -p "$cluster_recovery_root" >/dev/null 2>&1 || true
        fi
        mkdir -p "$cluster_recovery_root/$(dirname "$rel")" >/dev/null 2>&1 || true
        cp -a "$src" "$cluster_recovery_root/$rel" >/dev/null 2>&1 || true
        # Mark that we need to do the live apply at the end of
        # the loop (we don't want to stop/start pve-cluster
        # per-file — once is enough).
        cluster_live_apply=1
        ((skipped++))
        continue
    fi

    # /etc/zfs is opt-in.
    if [[ "$rel" == etc/zfs || "$rel" == etc/zfs/* ]]; then
        if [[ "$HB_RESTORE_INCLUDE_ZFS" != "1" ]]; then
            ((skipped++))
            continue
        fi
    fi

    for kept in "${OCI_KEPT_PATHS[@]}"; do
        if [[ "$rel" == "${kept%/}" || "$rel" == "${kept%/}"/* ]]; then
            echo "  kept: /$rel (OCI state of this host; only what is missing is added)"
            oci_fill_missing "$src" "$dst" "$rel"
            ((skipped++))
            continue 2
        fi
    done

    state_excludes=()
    [[ "$rel" == "var/lib/proxmenux" ]] && state_excludes=("${STATE_DIR_EXCLUDES[@]}")
    [[ "$rel" == "usr/local/share/proxmenux" ]] && state_excludes=("${INSTALL_DIR_EXCLUDES[@]}")
    for kept in "${OCI_KEPT_PATHS[@]}"; do
        if [[ "$kept" == "$rel"/* ]]; then
            state_excludes+=(--exclude="/${kept#"$rel"/}")
            echo "  kept: /${kept%/} (OCI state of this host)"
        fi
    done

    if [[ -e "$dst" ]]; then
        mkdir -p "$backup_root/$(dirname "$rel")" >/dev/null 2>&1 || true
        if (( ${#state_excludes[@]} )); then
            # Only what the restore may change: backup_root lives inside
            # /var/lib/proxmenux/pre-restore, and the kept OCI state stays.
            mkdir -p "$backup_root/$rel" >/dev/null 2>&1 || true
            rsync -aAXH --filter='-x security.selinux' "${state_excludes[@]}" "$dst/" "$backup_root/$rel/" >/dev/null 2>&1 || true
        else
            cp -a "$dst" "$backup_root/$rel" >/dev/null 2>&1 || true
        fi
    fi

    if [[ -d "$src" ]]; then
        mkdir -p "$dst" >/dev/null 2>&1 || true
        [[ "$rel" == "var/lib/proxmenux" && -d "$src/backup-jobs" ]] && state_jobs=1 || state_jobs=0
        # When an exclude list is present, drop --delete so the host's
        # copy of the excluded file isn't removed by rsync after being
        # skipped from the source side.
        if [[ ${#RSYNC_EXCLUDES[@]} -gt 0 ]]; then
            if rsync -aAXH --filter='-x security.selinux' "${RSYNC_EXCLUDES[@]}" "${state_excludes[@]}" "$src/" "$dst/" >/dev/null 2>&1; then
                oci_fill_missing "$src" "$dst" "$rel"
                ((applied++))
                [[ "$rel" == "var/lib/proxmenux/backup-jobs" || "$rel" == "var/lib/proxmenux/backup-jobs/"* ]] && jobs_restored=1
                (( state_jobs )) && jobs_restored=1
            else
                ((failed++))
            fi
        else
            if rsync -aAXH --filter='-x security.selinux' --delete "${state_excludes[@]}" "$src/" "$dst/" >/dev/null 2>&1; then
                oci_fill_missing "$src" "$dst" "$rel"
                ((applied++))
                [[ "$rel" == "var/lib/proxmenux/backup-jobs" || "$rel" == "var/lib/proxmenux/backup-jobs/"* ]] && jobs_restored=1
                (( state_jobs )) && jobs_restored=1
            else
                ((failed++))
            fi
        fi
    else
        mkdir -p "$(dirname "$dst")" >/dev/null 2>&1 || true
        if cp -a "$src" "$dst" >/dev/null 2>&1; then
            ((applied++))
            [[ "$rel" == "var/lib/proxmenux/backup-jobs/"* ]] && jobs_restored=1
        else
            ((failed++))
        fi
    fi
done <"$APPLY_LIST"

if (( jobs_restored )); then
    scheduler_script="$SCRIPT_DIR/backup_scheduler.sh"
    [[ -f "$scheduler_script" ]] || scheduler_script="/usr/local/share/proxmenux/scripts/backup_restore/backup_scheduler.sh"
    jobs_dir="${DEST_PREFIX%/}/var/lib/proxmenux/backup-jobs"
    systemd_dir="${DEST_PREFIX%/}/etc/systemd/system"
    if [[ -f "$scheduler_script" ]]; then
        if [[ "$DEST_PREFIX" == "/" ]]; then
            bash "$scheduler_script" --reconcile-restored || ((failed++))
        else
            PMX_BACKUP_JOBS_DIR="$jobs_dir" \
            PMX_BACKUP_SYSTEMD_DIR="$systemd_dir" \
            PMX_BACKUP_NO_SYSTEMCTL=1 \
                bash "$scheduler_script" --reconcile-restored || ((failed++))
        fi
    else
        echo "Backup scheduler script not found; restored jobs were not reconciled."
        ((failed++))
    fi
fi

if [[ "$DEST_PREFIX" == "/" ]]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi

# `update-initramfs -u -k all` and `update-grub` used to live here
# but: (a) they take 5-10 minutes for 3 kernels, hanging early-boot
# for that long, and (b) ifupdown2 was waiting on us. They now run
# AFTER pve-cluster is up via the apply_cluster_postboot.sh script
# we hook below, in the background where the user is already on the
# login prompt and using the system. Zero manual steps needed.

echo "Applied: $applied"
echo "Skipped: $skipped"
echo "Failed:  $failed"
echo "Backup before restore: $backup_root"

if [[ -n "$cluster_recovery_root" ]]; then
    # Always write the manual-helper script first — that's the
    # rollback path if the live apply below blows up.
    helper="${cluster_recovery_root}/apply-cluster-restore.sh"
    cat > "$helper" <<EOF
#!/bin/bash
set -euo pipefail

RECOVERY_ROOT="${cluster_recovery_root}"
echo "Cluster recovery helper"
echo "Source: \$RECOVERY_ROOT"
echo
echo "WARNING: run this only in a maintenance window."
echo
read -r -p "Type YES to continue: " ans
[[ "\$ans" == "YES" ]] || { echo "Aborted."; exit 1; }

systemctl stop pve-cluster || true
[[ -d "\$RECOVERY_ROOT/etc/pve" ]] && mkdir -p /etc/pve && cp -a "\$RECOVERY_ROOT/etc/pve/." /etc/pve/ || true
if [[ -d "\$RECOVERY_ROOT/var/lib/pve-cluster" ]]; then
    mkdir -p /var/lib/pve-cluster
    cp -a "\$RECOVERY_ROOT/var/lib/pve-cluster/." /var/lib/pve-cluster/ || true
    # If the backup only carried the raw-fallback (no sqlite3 dump),
    # promote it to config.db so pve-cluster picks it up on start.
    if [[ ! -f /var/lib/pve-cluster/config.db && -f /var/lib/pve-cluster/config.db.raw-fallback ]]; then
        mv -f /var/lib/pve-cluster/config.db.raw-fallback /var/lib/pve-cluster/config.db
    else
        rm -f /var/lib/pve-cluster/config.db.raw-fallback
    fi
fi
systemctl start pve-cluster || true
echo "Cluster recovery finished."
EOF
    chmod +x "$helper" >/dev/null 2>&1 || true

    echo "Cluster paths extracted to: $cluster_recovery_root"
    echo "Cluster recovery helper: $helper"

    # We DON'T auto-apply /etc/pve here at boot because early-boot
    # pve-cluster start blocks the unit (corosync etc. not ready).
    # Instead we hand off to a SECOND oneshot unit that fires
    # AFTER pve-cluster.service is up, when /etc/pve is the live
    # pmxcfs FUSE mount and we can write individual files to it
    # without restarting anything. That second unit is gated by
    # ConditionPathExists on the marker file we drop here, so on
    # a normal boot (no marker) it's a no-op.
    if [[ "${cluster_live_apply:-0}" == "1" && "$DEST_PREFIX" == "/" ]]; then
        echo "Installing post-boot cluster apply unit..."

        # Decide whether the post-boot script needs to run
        # update-initramfs and/or update-grub by inspecting the
        # apply list. Skipping them when nothing relevant was
        # restored saves the operator 5-10 minutes of background
        # initramfs rebuilds on EVERY restore — only do it when
        # the backup actually touched paths that affect those
        # tools' inputs.
        NEEDS_INITRAMFS=0
        NEEDS_GRUB=0
        while IFS= read -r _rel; do
            case "$_rel" in
                etc/modules|etc/modules/*|\
                etc/modules-load.d|etc/modules-load.d/*|\
                etc/modprobe.d|etc/modprobe.d/*|\
                etc/initramfs-tools|etc/initramfs-tools/*|\
                etc/crypttab|\
                etc/cryptsetup-initramfs|etc/cryptsetup-initramfs/*)
                    NEEDS_INITRAMFS=1 ;;
                etc/default/grub|\
                etc/kernel|etc/kernel/*|\
                etc/grub.d|etc/grub.d/*)
                    NEEDS_GRUB=1 ;;
            esac
        done < "$APPLY_LIST"
        # bk_older hydration writes tokens/modules/files DIRECTLY to
        # the live target (bypassing the apply_list because the whole
        # paths are in RS_SKIP_PATHS). Those changes still need
        # update-initramfs + update-grub / proxmox-boot-tool refresh
        # to take effect on the next boot — force the flags so the
        # post-boot script picks them up.
        if [[ "${HB_HYDRATION_APPLIED:-0}" == "1" ]]; then
            NEEDS_INITRAMFS=1
            NEEDS_GRUB=1
        fi
        echo "Post-boot maintenance flags: initramfs=$NEEDS_INITRAMFS grub=$NEEDS_GRUB"

        # Marker as env-style key=value so the post-boot script
        # can `source` it and read structured fields.
        mkdir -p /var/lib/proxmenux >/dev/null 2>&1 || true
        {
            printf 'RECOVERY_ROOT=%s\n' "$cluster_recovery_root"
            printf 'PENDING_DIR=%s\n'   "$PENDING_DIR"
            printf 'NEEDS_INITRAMFS=%s\n' "$NEEDS_INITRAMFS"
            printf 'NEEDS_GRUB=%s\n'      "$NEEDS_GRUB"
            printf 'HB_COMPAT_CROSS_VERSION=%s\n' "${HB_COMPAT_CROSS_VERSION:-0}"
        } > /var/lib/proxmenux/cluster-apply-pending
        chmod 600 /var/lib/proxmenux/cluster-apply-pending

        # Install the systemd unit. Idempotent: overwrite if it
        # already exists (so script changes get picked up).
        cat > /etc/systemd/system/proxmenux-apply-cluster-postboot.service <<UNITEOF
[Unit]
Description=ProxMenux Apply Cluster Configs (post-boot)
After=pve-cluster.service pveproxy.service network-online.target
Wants=pve-cluster.service
# Only fire on boots where pending_restore left us a marker.
# On every other boot, the condition fails and systemd skips
# us — zero overhead.
ConditionPathExists=/var/lib/proxmenux/cluster-apply-pending

[Service]
Type=oneshot
ExecStart=/usr/local/share/proxmenux/scripts/backup_restore/apply_cluster_postboot.sh
# Cap sized for the worst case: update-initramfs across all
# kernels + update-grub + cluster apply + component auto-reinstall
# (NVIDIA driver download + kernel-module build is the long pole).
# Service runs after pve-cluster is up, so this is purely background.
TimeoutStartSec=3600

[Install]
WantedBy=multi-user.target
UNITEOF

        systemctl daemon-reload >/dev/null 2>&1 || true
        systemctl enable proxmenux-apply-cluster-postboot.service >/dev/null 2>&1 || true

        # `systemctl enable` only adds the unit to multi-user.target.wants/.
        # It does NOT pull the unit into the currently-running boot
        # transaction — by the time we run, multi-user.target may have
        # already collected its wants. `start --no-block` schedules the
        # unit for activation respecting its After= ordering (pve-cluster
        # comes up first), without blocking apply_pending_restore.sh
        # itself. Without this, the postboot unit only fires on the
        # NEXT reboot, defeating the "single reboot, zero manual steps"
        # promise.
        systemctl start --no-block proxmenux-apply-cluster-postboot.service >/dev/null 2>&1 || true

        echo "Cluster apply will run automatically after pve-cluster comes up."
        echo "Fallback manual: bash $helper"
    fi
fi

if [[ "$failed" -eq 0 ]]; then
    echo "completed" >"$STATE_FILE"
else
    echo "completed_with_errors" >"$STATE_FILE"
fi

restore_id="$(basename "$PENDING_DIR")"
mv "$PENDING_DIR" "${PENDING_BASE}/completed/${restore_id}" >/dev/null 2>&1 || true
rm -f "$CURRENT_LINK" >/dev/null 2>&1 || true

if [[ "$DEST_PREFIX" == "/" ]]; then
    systemctl disable proxmenux-restore-onboot.service >/dev/null 2>&1 || true
fi

echo "=== ProxMenux pending restore finished at $(date -Iseconds) ==="
echo "Log file: $LOG_FILE"

exit 0
