#!/usr/bin/env bash
# ==========================================================
# ProxMenux - UUP Dump ISO Creator
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : GPL-3.0
#               https://github.com/MacRimi/ProxMenux/blob/main/LICENSE
# Version     : 1.0
# ==========================================================
# Description:
# Use the VM wizard's UUP builder without creating a VM. Save to an active
# ISO storage or a custom directory. Default scratch space to that destination.
# ==========================================================

BASE_DIR="/usr/local/share/proxmenux"
source "$BASE_DIR/scripts/global/iso_storage_helpers.sh" || exit 1
source "$BASE_DIR/scripts/vm/uupdump_creator.sh" || exit 1
if [[ -f "$BASE_DIR/scripts/global/pmx_journal.sh" ]]; then
    source "$BASE_DIR/scripts/global/pmx_journal.sh" || exit 1
fi

run_uupdump_creator standalone || exit 1
msg_success "$(translate "Press Enter to return to menu...")"
read -r || :
