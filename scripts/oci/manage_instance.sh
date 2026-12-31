#!/bin/bash
# ==========================================================
# ProxMenux - Update, modify, recreate, remove or recover OCI instances
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : GPL-3.0
#               https://github.com/MacRimi/ProxMenux/blob/main/LICENSE
# Version     : 1.0
# ==========================================================
# Description:
# Runs in the ProxMenux Monitor terminal. Opens the same flow as
# OCI manager Apps -> Manage installed OCI applications for one
# container, without the list:
#
#   VMID         - the container (required for every action but recover)
#   ACTION       - "update", "modify", "recreate", "remove", "check" or
#                  "recover" (required); "remove" shows what is deleted and
#                  asks first; "check" checks again an installation kept
#                  when its start check ran out of time; "recover"
#                  registers again the applications restored from a backup;
#                  "upgrade-database" moves the database of the application
#                  to a newer major version and asks first
#   KEEP_BACKUP  - storage where the backup taken before the
#                  update is kept (optional)
# ==========================================================

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"

if [[ -f "$UTILS_FILE" ]]; then
    source "$UTILS_FILE"
fi
load_language
initialize_cache

if [[ ${ACTION:-} == "recover" ]]; then
    exec bash "$LOCAL_SCRIPTS/oci/oci_manager_apps.sh" recover
fi
if [[ ! ${VMID:-} =~ ^[0-9]{1,9}$ ]]; then
    msg_error "$(translate "Invalid VMID")"
    exit 1
fi
if [[ ${ACTION:-} != "update" && ${ACTION:-} != "modify" && ${ACTION:-} != "recreate" && ${ACTION:-} != "remove"
      && ${ACTION:-} != "upgrade-database" && ${ACTION:-} != "check" ]]; then
    msg_error "$(translate "Invalid action")"
    exit 1
fi

args=(manage "$VMID" --action "$ACTION")
if [[ -n ${KEEP_BACKUP:-} ]]; then
    if [[ ! $KEEP_BACKUP =~ ^[A-Za-z0-9._-]{1,64}$ ]]; then
        msg_error "$(translate "Invalid storage name")"
        exit 1
    fi
    args+=(--keep-backup "$KEEP_BACKUP")
fi

exec bash "$LOCAL_SCRIPTS/oci/oci_manager_apps.sh" "${args[@]}"
