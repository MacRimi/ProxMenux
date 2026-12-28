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
    local store probe destination base i mode="${1:-}" picker=""
    [[ "$mode" == standalone ]] && picker=include-directory
    store=$(iso_choose_storage "UUP Dump" "$picker") || return 1
    # The converter determines the filename. Ask PVE for the ISO directory
    # before any files exist, then use its exact output name for the VM.
    if [[ "$mode" == standalone && "$store" == @ ]]; then
        destination=$(dialog --backtitle "ProxMenux" --inputbox "$(translate "Enter destination path for ISO file")" 10 80 "" 3>&1 1>&2 2>&3) || return 1
        [[ -n "$destination" ]] || return 1
    else
        probe=$(iso_download_path "$store:iso/proxmenux-uup.iso") || { sleep 2; return 1; }
        destination="${probe%/*}"
    fi
    base=$(dialog --clear --inputbox "$(translate "Enter base folder for temporary files and converter (default:") $destination):" 10 76 "$destination" 3>&1 1>&2 2>&3) || return 1
    base="${base:-$destination}"

    # Finish all prompts before creating folders or installing packages.
    local UUP_URL BUILD_ID pack EDITION
    UUP_URL=$(whiptail --inputbox "$(translate "Paste the UUP Dump URL here")" 10 90 3>&1 1>&2 2>&3)
    if [[ $? -ne 0 || -z "$UUP_URL" ]]; then
      return 1
    fi

    [[ "$UUP_URL" =~ [\?\&]id=([^\&]+) ]] && BUILD_ID="${BASH_REMATCH[1]}"
    [[ "$UUP_URL" =~ [\?\&]pack=([^\&]+) ]] && pack="${BASH_REMATCH[1]}"
    [[ "$UUP_URL" =~ [\?\&]edition=([^\&]+) ]] && EDITION="${BASH_REMATCH[1]}"
    if [[ -z "$BUILD_ID" || -z "$pack" || -z "$EDITION" ]]; then
      show_proxmenux_logo
      msg_error "$(translate "The URL does not contain the required parameters (id, pack, edition).")"
      sleep 2
      return 1
    fi

    if [[ "$base" != /* || "$destination" != /* ]]; then
        msg_error "$(translate "Path must be absolute (start with /).")"
        sleep 2
        return 1
    fi
    if [[ "$store" == @ ]]; then
        if ! mkdir -p -- "$destination" || [[ ! -w "$destination" ]]; then
            msg_error "$(translate "No write permissions on:") $destination"
            sleep 2
            return 1
        fi
        destination=$(realpath -e -- "$destination") || return 1
        probe=$(stat -Lc '%d:%i' -- "$destination") || return 1
    fi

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
        msg_info "$(translate "Installing dependencies:") ${MISSING[*]}"
        apt-get update -qq >/dev/null 2>&1
        if ! install_uup_dependencies "$mode" "${MISSING[@]}"; then
            msg_error "$(translate "Failed to install:") ${MISSING[*]}"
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

    uup_check_destination "$store" "$destination/proxmenux-uup.iso" "$probe" || { sleep 2; return 1; }
    if ! mkdir -p -- "$base" || [[ ! -w "$base" ]]; then
        msg_error "$(translate "No write permissions on:") $base"
        sleep 2
        return 1
    fi

    # Only the name travels on fd 3. Progress stays visible in the terminal.
    local rc
    ISO_FILE=$(build_uupdump_iso "$store" "$destination" "$base" "$probe" "$BUILD_ID" "$pack" "$EDITION" 3>&1 1>&2)
    rc=$?
    if (( rc != 0 )); then
        # Show any tool error before returning to the menu.
        msg_success "$(translate "Press Enter to return to menu...")"
        read -r
        return 1
    fi
    if [[ "$mode" == standalone ]]; then
        msg_ok "$(translate "ISO created successfully:") $destination/$ISO_FILE"
        return 0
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

install_uup_dependencies() {
    local mode="$1"
    shift
    if [[ "$mode" == standalone ]] && declare -F pmx_install_pkg >/dev/null; then
        PMX_JOURNAL_SOURCE="uup_dump_iso_creator.sh" pmx_install_pkg "$@"
    else
        apt-get install -y "$@" >/dev/null 2>&1
    fi
}

uup_check_destination() {
    local store="$1" path="$2" probe="$3"
    if [[ "$store" != @ ]]; then
        iso_check_destination "$store:iso/${path##*/}" "$path"
    elif [[ -d "${path%/*}" && "$(stat -Lc '%d:%i' -- "${path%/*}")" == "$probe" && ! -L "$path" ]]; then
        return 0
    else
        msg_error "$(translate "ISO storage is unavailable or has changed.") ${path%/*}" >&2
        return 1
    fi
}

# Work in a private directory for this invocation. Never reuse stale media
# or remove an existing uup-temp/uup-converter folder on shared storage.
function build_uupdump_iso() (
    local store="$1" destination="$2" base="$3" probe="$4"
    local work TMP_DIR CONVERTER UUP_FOLDER ISO_FILE name target staging=""
    local BUILD_ID="$5" pack="$6" EDITION="$7" ARCH
    work=$(mktemp -d "$base/.proxmenux-uup.XXXXXX") || {
        msg_error "$(translate "Could not create temporary directory:") $base"
        return 1
    }
    trap 'rm -rf -- "$work"; if [[ -n "$staging" ]]; then rm -rf -- "$staging"; fi' EXIT
    # Upstream also calls mktemp without a directory and does not quote the
    # result in its wimlib commands: a relative path never has spaces.
    export TMPDIR=..
    TMP_DIR="$work/uup-temp"
    CONVERTER="$work/uup-converter"
    mkdir -- "$TMP_DIR" "$CONVERTER" || return 1
    cd "$TMP_DIR" || return 1

    ARCH="amd64"

    show_proxmenux_logo
    echo -e
    echo -e "\n${BGN}=============== UUP Dump Creator ===============${CL}"
    echo -e "    ${BGN}🆔 ID:${CL} ${DGN}$BUILD_ID${CL}"
    echo -e "    ${BGN}🌐 $(translate "Language:")${CL} ${DGN}$pack${CL}"
    echo -e "    ${BGN}💿 $(translate "Edition:")${CL} ${DGN}$EDITION${CL}"
    echo -e "    ${BGN}🖥️ $(translate "Architecture:")${CL} ${DGN}$ARCH${CL}"
    echo -e "    📁 $(translate "Destination:")${CL} ${DGN}$destination${CL}"
    echo -e "${BGN}===============================================${CL}\n"

    # The converter and its input are fresh for each run. Pass the selected
    # parameters as a URL argument, never by interpolating them into a script.
    echo "📦 $(translate "Downloading UUP converter...")"
    wget -q https://git.uupdump.net/uup-dump/converter/archive/refs/heads/master.tar.gz -O converter.tar.gz \
      && tar --no-same-owner -xzf converter.tar.gz -C "$CONVERTER" --strip-components=1 || return 1

    aria2c --no-conf --console-log-level=warn --log-level=info --log="aria2_download.log" \
      -o "download-list.txt" --allow-overwrite=true --auto-file-renaming=false \
      "https://uupdump.net/get.php?id=$BUILD_ID&pack=$pack&edition=$EDITION&aria2=2" || return 1
    if grep '#UUPDUMP_ERROR:' download-list.txt; then
        msg_error "$(translate "Error generating UUP download list.")"
        return 1
    fi
    UUP_FOLDER="$TMP_DIR/UUPs"
    aria2c --no-conf --console-log-level=warn --log-level=info --log="aria2_download.log" \
      -x16 -s16 -j5 -c -R -d "$UUP_FOLDER" -i download-list.txt || return 1
    [[ -d "$UUP_FOLDER" ]] || { msg_error "$(translate "No UUP folder found.")"; return 1; }

    echo -e "    💿 ${GN}$(translate "Starting ISO conversion...")${CL}"
    # Upstream uses unquoted script and input paths. Keep both relative.
    bash ../uup-converter/convert.sh wim UUPs 1 || return 1
    ISO_FILE=$(find "$TMP_DIR" "$CONVERTER" "$UUP_FOLDER" -maxdepth 1 -type f -iname "*.iso" -print -quit)
    if [[ ! -s "$ISO_FILE" ]]; then
      msg_error "$(translate "No ISO was generated.")"
      return 1
    fi

    name="${ISO_FILE##*/}"
    target="$destination/$name"
    uup_check_destination "$store" "$target" "$probe" || return 1
    if [[ -e "$target" ]]; then
      msg_error "$(translate "An ISO with this name already exists:") $target"
      return 1
    fi
    # If the user selected separate scratch storage, move across filesystems
    # privately first. A partial cross-device copy must never appear as an ISO.
    staging=$(mktemp -d "$destination/.proxmenux-iso.XXXXXX") || return 1
    mv -- "$ISO_FILE" "$staging/media.iso" || return 1
    uup_check_destination "$store" "$target" "$probe" || return 1
    mv -nT -- "$staging/media.iso" "$target" && [[ ! -e "$staging/media.iso" ]] || return 1
    printf '%s\n' "$name" >&3
)
