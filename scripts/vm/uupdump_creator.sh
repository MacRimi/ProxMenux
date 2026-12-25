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
# Downloads and converts an official Windows ISO from UUP Dump
# using a shared link that carries the build parameters (id,
# pack, edition). The resulting ISO is placed in the Proxmox
# ISO storage and becomes immediately available to the VM
# creator.
#
# Features:
# - Auto-installs dependencies (aria2, cabextract, wimtools,
#   genisoimage, chntpw, curl).
# - Downloads the UUP Dump converter and all UUP payload files
#   in parallel with aria2.
# - Builds a bootable ISO via the upstream convert.sh.
# - Defaults the working directory to the chosen ISO storage.
# - Interactive prompts via whiptail / dialog.
# ==========================================================

BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"
VENV_PATH="/opt/googletrans-env"

if [[ -f "$UTILS_FILE" ]]; then
    source "$UTILS_FILE"
fi

load_language
initialize_cache

# ==========================================================

function run_uupdump_creator() {
    local store probe destination base i
    store=$(iso_choose_storage "UUP Dump") || return 1
    # The converter determines the filename. Ask PVE for the ISO directory
    # before any files exist, then use its exact output name for the VM.
    probe=$(iso_download_path "$store:iso/proxmenux-uup.iso") || return 1
    destination="${probe%/*}"
    base=$(dialog --clear --inputbox "$(translate "Enter base folder for temporary files and converter (default:") $destination):" 10 76 "$destination" 3>&1 1>&2 2>&3) || return 1
    base="${base:-$destination}"

    local DEPS=(curl aria2 cabextract wimtools genisoimage chntpw wget)
    local CMDS=(curl aria2c cabextract wimlib-imagex genisoimage chntpw wget)
    local MISSING=()
    local FAILED=()

    for i in "${!CMDS[@]}"; do
        if ! command -v "${CMDS[$i]}" &>/dev/null; then
            MISSING+=("${DEPS[$i]}")
        fi
    done

    if [[ ${#MISSING[@]} -gt 0 ]]; then
        show_proxmenux_logo
        msg_info "$(translate "Installing dependencies: ${MISSING[*]}")"
        apt-get update -qq >/dev/null 2>&1
        if ! apt-get install -y "${MISSING[@]}" >/dev/null 2>&1; then
            msg_error "$(translate "Failed to install: ${MISSING[*]}")"
            sleep 2
            return 1
        fi
        msg_ok "$(translate "All dependencies installed and verified.")"
    fi

    for i in "${!CMDS[@]}"; do
        if ! command -v "${CMDS[$i]}" &>/dev/null; then
            FAILED+=("${CMDS[$i]}")
        fi
    done

    if [[ ${#FAILED[@]} -gt 0 ]]; then
        show_proxmenux_logo
        msg_error "$(translate "Missing commands after installation:") ${FAILED[*]}"
        sleep 2
        return 1
    fi

    iso_check_destination "$store:iso/proxmenux-uup.iso" "$probe" || return 1
    if [[ "$base" != /* ]] || ! mkdir -p -- "$base" || [[ ! -w "$base" ]]; then
        msg_error "$(translate "No write permissions on:") $base"
        return 1
    fi

    # Only the name travels on fd 3. Progress stays visible in the terminal.
    local rc
    ISO_FILE=$(build_uupdump_iso "$store" "$destination" "$base" 3>&1 1>&2)
    rc=$?
    if (( rc != 0 )); then
        # A failed build keeps its output on screen; a cancelled URL prompt does not.
        if (( rc == 1 )); then
            msg_success "$(translate "Press Enter to return to menu...")"
            read -r
        fi
        return 1
    fi
    unset ISO_URL
    ISO_NAME="$ISO_FILE"
    ISO_PATH="$destination/$ISO_FILE"
    ISO_VOLID="$store:iso/$ISO_FILE"
    export ISO_NAME ISO_FILE ISO_PATH ISO_VOLID
    export OS_TYPE="2"
    msg_ok "$(translate "ISO created successfully:") $ISO_PATH"
    return 0
}

# Work in a private directory for this invocation. Never reuse stale media
# or remove an existing uup-temp/uup-converter folder on shared storage.
function build_uupdump_iso() (
    local store="$1" destination="$2" base="$3"
    local work TMP_DIR CONVERTER UUP_FOLDER ISO_FILE name target staging=""
    local UUP_URL BUILD_ID pack EDITION ARCH
    work=$(mktemp -d "$base/.proxmenux-uup.XXXXXX") || {
        msg_error "$(translate "Could not create temporary directory:") $base"
        return 1
    }
    trap 'rm -rf -- "$work"; if [[ -n "$staging" ]]; then rm -rf -- "$staging"; fi' EXIT
    # Upstream also calls mktemp without a directory for its WIM extraction.
    export TMPDIR="$work"
    TMP_DIR="$work/uup-temp"
    CONVERTER="$work/uup-converter"
    mkdir -- "$TMP_DIR" "$CONVERTER" || return 1
    cd "$TMP_DIR" || return 1

    UUP_URL=$(whiptail --inputbox "$(translate "Paste the UUP Dump URL here")" 10 90 3>&1 1>&2 2>&3)
    if [[ $? -ne 0 || -z "$UUP_URL" ]]; then
      return 2
    fi

    [[ "$UUP_URL" =~ [\?\&]id=([^\&]+) ]] && BUILD_ID="${BASH_REMATCH[1]}"
    [[ "$UUP_URL" =~ [\?\&]pack=([^\&]+) ]] && pack="${BASH_REMATCH[1]}"
    [[ "$UUP_URL" =~ [\?\&]edition=([^\&]+) ]] && EDITION="${BASH_REMATCH[1]}"
    if [[ -z "$BUILD_ID" || -z "$pack" || -z "$EDITION" ]]; then
      show_proxmenux_logo
      msg_error "$(translate "The URL does not contain the required parameters (id, pack, edition).")"
      sleep 2
      return 2
    fi

    ARCH="amd64"

    show_proxmenux_logo
    echo -e
    echo -e "\n${BGN}=============== UUP Dump Creator ===============${CL}"
    echo -e "    ${BGN}🆔 ID:${CL} ${DGN}$BUILD_ID${CL}"
    echo -e "    ${BGN}🌐 Language:${CL} ${DGN}$pack${CL}"
    echo -e "    ${BGN}💿 Edition:${CL} ${DGN}$EDITION${CL}"
    echo -e "    ${BGN}🖥️ Architecture:${CL} ${DGN}$ARCH${CL}"
    echo -e "${BGN}===============================================${CL}\n"

    # The converter and its input are fresh for each run. Pass the selected
    # parameters as a URL argument, never by interpolating them into a script.
    echo "📦 $(translate "Downloading UUP converter...")"
    wget -q https://git.uupdump.net/uup-dump/converter/archive/refs/heads/master.tar.gz -O converter.tar.gz \
      && tar -xzf converter.tar.gz -C "$CONVERTER" --strip-components=1 || return 1

    aria2c --no-conf --console-log-level=warn --log-level=info --log="aria2_download.log" \
      -o "download-list.txt" --allow-overwrite=true --auto-file-renaming=false \
      "https://uupdump.net/get.php?id=$BUILD_ID&pack=$pack&edition=$EDITION&aria2=2" || return 1
    grep '#UUPDUMP_ERROR:' download-list.txt && return 1
    UUP_FOLDER="$TMP_DIR/UUPs"
    aria2c --no-conf --console-log-level=warn --log-level=info --log="aria2_download.log" \
      -x16 -s16 -j5 -c -R -d "$UUP_FOLDER" -i download-list.txt || return 1
    [[ -d "$UUP_FOLDER" ]] || { msg_error "$(translate "No UUP folder found.")"; return 1; }

    echo -e "    💿 ${GN}Starting ISO conversion...${CL}"
    # Upstream uses unquoted script and input paths. Keep both relative.
    bash ../uup-converter/convert.sh wim UUPs 1 || return 1
    ISO_FILE=$(find "$TMP_DIR" "$CONVERTER" "$UUP_FOLDER" -maxdepth 1 -type f -iname "*.iso" -print -quit)
    if [[ ! -s "$ISO_FILE" ]]; then
      msg_error "$(translate "No ISO was generated.")"
      return 1
    fi

    name="${ISO_FILE##*/}"
    target="$destination/$name"
    iso_check_destination "$store:iso/$name" "$target" || return 1
    if [[ -e "$target" ]]; then
      msg_error "$(translate "An ISO with this name already exists:") $target"
      return 1
    fi
    # If the user selected separate scratch storage, move across filesystems
    # privately first. A partial cross-device copy must never appear as an ISO.
    staging=$(mktemp -d "$destination/.proxmenux-iso.XXXXXX") || return 1
    mv -- "$ISO_FILE" "$staging/media.iso" || return 1
    iso_check_destination "$store:iso/$name" "$target" || return 1
    mv -nT -- "$staging/media.iso" "$target" && [[ ! -e "$staging/media.iso" ]] || return 1
    printf '%s\n' "$name" >&3
)
