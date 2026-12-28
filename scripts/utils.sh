#!/bin/bash

# ==========================================================
# ProxMenux - A menu-driven script for Proxmox VE management
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# Last Updated: 28/01/2025
# ==========================================================
# Description:
# This script provides a set of utility functions used across
# ProxMenux to facilitate Proxmox VE management.
#
# - Defines color codes for consistent output formatting.
# - Implements a spinner-based loading animation.
# - Provides standardized message functions (info, success, error, warning).
# - Handles translation with caching to reduce API requests.
# - Initializes and manages a local cache for improved performance.
# - Loads language settings from a configuration file.
#
# These utilities ensure a streamlined and uniform user experience
# across different ProxMenux scripts.
#
# This script incorporates elements from the 
# Proxmox VE Post Install script from Proxmox VE Helper-Scripts.
#
# Copyright (c) Proxmox VE Helper-Scripts Community
# Script updates can be found at: https://github.com/community-scripts/ProxmoxVE
#
# License: MIT | https://github.com/community-scripts/ProxmoxVE/raw/main/LICENSE
#
# ==========================================================

# Repository and directory structure
# Bound from the start so every `[ -n "$SPINNER_PID" ]` check is safe under
# `set -u`, even in a script that sources this before starting a spinner.
SPINNER_PID=""

LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
INSTALL_DIR="/usr/local/bin"
BASE_DIR="/usr/local/share/proxmenux"
CONFIG_FILE="$BASE_DIR/config.json"
LANG_DIR="$BASE_DIR/lang"
LOCAL_VERSION_FILE="$BASE_DIR/version.txt"
BETA_VERSION_FILE="$BASE_DIR/beta_version.txt"
MENU_SCRIPT="menu"
COMPONENTS_STATUS_FILE="$BASE_DIR/components_status.json"

# Color and style definitions
NEON_PURPLE_BLUE="\033[38;5;99m"
WHITE="\033[38;5;15m" 
RESET="\033[0m"  
DARK_GRAY="\033[38;5;244m"
ORANGE="\033[38;5;208m"
YW="\033[33m"
YWB="\033[1;33m"
MG="\033[1;35m"
GN="\033[1;92m"
RD="\033[01;31m"
CL="\033[m"
BL="\033[36m"
DGN="\e[32m"
BGN="\e[1;32m"
DEF="\e[1;36m"
CUS="\e[38;5;214m"
BOLD="\033[1m"
BFR="\\r\\033[K"
HOLD="-"
BOR=" | "
CM="${GN}✓ ${CL}"
TAB="    "   


# Create and display spinner
spinner() {
    local frames=('⠋' '⠙' '⠹' '⠸' '⠼' '⠴' '⠦' '⠧' '⠇' '⠏')
    local spin_i=0
    local interval=0.1
    printf "\e[?25l"
    
    local color="${MG}"

    while true; do
        printf "\r ${color}%s${CL}" "${frames[spin_i]}"
        spin_i=$(( (spin_i + 1) % ${#frames[@]} ))
        sleep "$interval"
    done
}


# Function to simulate typing effect
type_text() {
    local text="$1"
    local delay=0.05
    for ((i=0; i<${#text}; i++)); do
        echo -n "${text:$i:1}"
        sleep $delay
    done
    echo
}


# Stop the spinner if it is active
cleanup() {
    if [ -n "$SPINNER_PID" ] && ps -p $SPINNER_PID > /dev/null; then 
        kill $SPINNER_PID > /dev/null
    fi
    sleep 1
    if [[ "$LANGUAGE" != "en" ]]; then
        printf "\r\033[K"    
        printf "\e[?25h"
    fi
}

stop_spinner() {
    if [ -n "$SPINNER_PID" ] && ps -p $SPINNER_PID > /dev/null 2>&1; then
        kill $SPINNER_PID > /dev/null 2>&1
        wait $SPINNER_PID 2>/dev/null
    fi
    printf "\r\033[K"  
    printf "\e[?25h"   
    SPINNER_PID=""
}

# Display info message with spinner
msg_info() {
    local msg="$1"
    # Close any spinner still running from a previous msg_info that was never
    # paired with a msg_ok. Without this its PID is lost when SPINNER_PID is
    # overwritten below, leaving an orphan spinner on screen (e.g. behind a
    # whiptail dialog).
    if [ -n "${SPINNER_PID:-}" ] && ps -p "$SPINNER_PID" > /dev/null 2>&1; then
        kill "$SPINNER_PID" > /dev/null 2>&1
        wait "$SPINNER_PID" 2>/dev/null
        printf "\r\033[K"
    fi
    echo -ne "${TAB}${MG}${HOLD}${msg}"
    spinner &
    SPINNER_PID=$!
}


# Display info2 message
msg_info2() {
    local msg="$1"
    echo -e "${TAB}${BOLD}${YW}${HOLD} ${msg}${CL}"
}

# Display info message with spinner
msg_info3() {
    local msg="$1"
    echo -ne "${TAB}${YW}${HOLD}${msg}${CL}"
}

# Display success message
msg_success() {
    if [ -n "$SPINNER_PID" ] && ps -p $SPINNER_PID > /dev/null; then 
        kill $SPINNER_PID > /dev/null
    fi
    printf "\e[?25h"
    local msg="$1"
    echo -e "${TAB}${BOLD}${BL}${HOLD}${msg}${CL}"
    echo -e ""
}


# Display title script
msg_title() {
    local msg="$1"
    echo -e "\n"
    echo -e "${TAB}${BOLD}${HOLD}${BOR}${msg}${BOR}${HOLD}${CL}"
    echo -e "\n"
}


# Display warning or highlighted information message
msg_warn() {
    if [ -n "$SPINNER_PID" ] && ps -p $SPINNER_PID > /dev/null; then 
        kill $SPINNER_PID > /dev/null
    fi
    printf "\e[?25h"
    local msg="$1"
    echo -e "${BFR}${TAB}${CL} ${YWB}${msg}${CL}"
}


# Display success message
msg_ok() {
    if [ -n "$SPINNER_PID" ] && ps -p $SPINNER_PID > /dev/null; then 
        kill $SPINNER_PID > /dev/null
    fi
    printf "\e[?25h"
    local msg="$1"
    echo -e "${BFR}${TAB}${CM}${GN}${msg}${CL}"
}

msg_ok2() {
    printf "\e[?25h"
    local msg="$1"
    echo -e "${BFR}${TAB}${CM}${GN}${msg}${CL}"
}


# Display error message
msg_error() {
    if [ -n "$SPINNER_PID" ] && ps -p $SPINNER_PID > /dev/null; then 
        kill $SPINNER_PID > /dev/null
    fi
    printf "\e[?25h"
    local msg="$1"
    echo -e "${BFR}${TAB}${RD}[ERROR] ${msg}${CL}"
}
    

# Initialize cache
initialize_cache() {
    if [[ "$LANGUAGE" != "en" ]]; then
        mkdir -p "$LANG_DIR"
        local lang_file="$LANG_DIR/${LANGUAGE}.json"
        if [ ! -f "$lang_file" ]; then
            echo "{}" > "$lang_file"
        fi
    fi
}

# Load language
load_language() {
    LANGUAGE="en"
    if [ -f "$CONFIG_FILE" ]; then
        lang_candidate=$(jq -r '.language // empty' "$CONFIG_FILE" 2>/dev/null)
        if [[ -n "$lang_candidate" && "$lang_candidate" != "null" ]]; then
            LANGUAGE="$lang_candidate"
        fi
    fi
}

# Language of the ProxMenux documentation links: the menu language when the
# website has it (web/i18n/routing.ts), English otherwise.
docs_locale() {
    case "$LANGUAGE" in
        en|es|de|fr|it|pt|sk|sv|ru) echo "$LANGUAGE" ;;
        *) echo "en" ;;
    esac
}



########################################################



translate() {
    # Pre-generated lookup ONLY. Translations live in
    #   $LANG_DIR/<dest>.json
    # built by .github/scripts/build_translation_cache.py during CI on
    # every push that touches scripts/. There is intentionally no live
    # fallback: removing the runtime googletrans dependency lets us
    # ship a smaller AppImage, skip /opt/googletrans-env, and stop
    # leaking translation traffic from the host at runtime.
    #
    # Behavior:
    #   - dest == "en"  → echo the original text
    #   - lookup hit    → echo the translation
    #   - lookup miss   → echo the original text (English fallback)
    local text="$1"
    local dest_lang="$LANGUAGE"

    if [ "$dest_lang" = "en" ]; then
        echo "$text"
        return
    fi

    local lang_file="$LANG_DIR/${dest_lang}.json"
    if [ -s "$lang_file" ] && command -v jq >/dev/null 2>&1; then
        local cached
        # A text written with \n in a script is stored with real line breaks.
        cached=$(jq -r --arg text "$text" '.[$text] // .[($text | gsub("\\\\n"; "\n"))] // empty' "$lang_file" 2>/dev/null)
        if [ -n "$cached" ]; then
            echo "$cached"
            return
        fi
        # The catalog stores texts trimmed; keep the caller's surrounding spaces.
        local lead="${text%%[![:space:]]*}"
        local core="${text#"$lead"}"
        local trail="${core##*[![:space:]]}"
        core="${core%"$trail"}"
        if [ -n "$core" ] && [ "$core" != "$text" ]; then
            cached=$(jq -r --arg text "$core" '.[$text] // .[($text | gsub("\\\\n"; "\n"))] // empty' "$lang_file" 2>/dev/null)
            if [ -n "$cached" ]; then
                echo "${lead}${cached}${trail}"
                return
            fi
        fi
    fi

    echo "$text"
}



########################################################




proxmenux_header_title() {
    local beta_flag suffix="" file version
    local -a files=("$LOCAL_VERSION_FILE")

    if [[ ! -f "$CONFIG_FILE" || ! -r "$CONFIG_FILE" ]] ||
        ! beta_flag=$(jq -er 'select(type == "object") | .beta_program.status // ""' "$CONFIG_FILE" 2>/dev/null); then
        printf '%s' "ProxMenux"
        return
    fi
    if [[ "$beta_flag" == "active" ]]; then
        files=("$BETA_VERSION_FILE" "$LOCAL_VERSION_FILE")
        suffix=" beta"
    fi

    for file in "${files[@]}"; do
        [[ -f "$file" && -r "$file" ]] || continue
        version=""
        IFS= read -r version 2>/dev/null < "$file" || [[ -n "$version" ]] || continue
        version="${version#"${version%%[![:space:]]*}"}"
        version="${version%"${version##*[![:space:]]}"}"
        # Both logo layouts use echo -e, so never pass terminal escapes through.
        [[ "$version" =~ ^[[:alnum:]][[:alnum:].+_-]*$ ]] || continue
        printf 'ProxMenux - %s%s' "$version" "$suffix"
        return
    done
    printf '%s' "ProxMenux"
}

PROXMENUX_TITLE="$(proxmenux_header_title)"
export PROXMENUX_TITLE

# Keep dialog/whiptail backtitles in sync without editing every caller.
_pmx_with_versioned_backtitle() {
    local command_name="$1"
    shift
    local -a args=()
    local expect_title=0 arg
    for arg in "$@"; do
        if (( expect_title )); then
            case "$arg" in
                ProxMenux|ProxMenuX)
                    arg="${PROXMENUX_TITLE:-ProxMenux}" ;;
                ProxMenux*)
                    arg="${PROXMENUX_TITLE:-ProxMenux}${arg#ProxMenux}" ;;
                ProxMenuX*)
                    arg="${PROXMENUX_TITLE:-ProxMenux}${arg#ProxMenuX}" ;;
            esac
            expect_title=0
        elif [[ "$arg" == "--backtitle" ]]; then
            expect_title=1
        elif [[ "$arg" == --backtitle=ProxMenux* || "$arg" == --backtitle=ProxMenuX* ]]; then
            if [[ "$arg" == --backtitle=ProxMenuX* ]]; then
                arg="--backtitle=${PROXMENUX_TITLE:-ProxMenux}${arg#--backtitle=ProxMenuX}"
            else
                arg="--backtitle=${PROXMENUX_TITLE:-ProxMenux}${arg#--backtitle=ProxMenux}"
            fi
        fi
        args+=("$arg")
    done
    command "$command_name" "${args[@]}"
}

export -f _pmx_with_versioned_backtitle
if ! declare -F dialog >/dev/null 2>&1; then
    dialog() { _pmx_with_versioned_backtitle dialog "$@"; }
    export -f dialog
fi
if ! declare -F whiptail >/dev/null 2>&1; then
    whiptail() { _pmx_with_versioned_backtitle whiptail "$@"; }
    export -f whiptail
fi

show_proxmenux_logo() {
local title
title=$(proxmenux_header_title)
clear

if [[ -z "$SSH_TTY" && -z "$(who am i | awk '{print $NF}' | grep -E '([0-9]{1,3}\.){3}[0-9]{1,3}')" ]]; then

# Logo for terminal noVNC

LOGO=$(cat << "EOF"
\e[0m\e[38;2;61;61;61m▆\e[38;2;60;60;60m▄\e[38;2;54;54;54m▂\e[0m \e[38;2;0;0;0m             \e[0m \e[38;2;54;54;54m▂\e[38;2;60;60;60m▄\e[38;2;61;61;61m▆\e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[38;2;61;61;61;48;2;37;37;37m▇\e[0m\e[38;2;60;60;60m▅\e[38;2;56;56;56m▃\e[38;2;37;37;37m▁       \e[38;2;36;36;36m▁\e[38;2;56;56;56m▃\e[38;2;60;60;60m▅\e[38;2;61;61;61;48;2;37;37;37m▇\e[48;2;62;62;62m  \e[0m\e[7m\e[38;2;60;60;60m▁\e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[0m\e[7m\e[38;2;61;61;61m▂\e[0m\e[38;2;62;62;62;48;2;61;61;61m┈\e[48;2;62;62;62m \e[48;2;61;61;61m┈\e[0m\e[38;2;60;60;60m▆\e[38;2;57;57;57m▄\e[38;2;48;48;48m▂\e[0m \e[38;2;47;47;47m▂\e[38;2;57;57;57m▄\e[38;2;60;60;60m▆\e[38;2;62;62;62;48;2;61;61;61m┈\e[48;2;62;62;62m \e[48;2;61;61;61m┈\e[0m\e[7m\e[38;2;60;60;60m▂\e[38;2;57;57;57m▄\e[38;2;47;47;47m▆\e[0m \e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[0m\e[38;2;32;32;32m▏\e[7m\e[38;2;39;39;39m▇\e[38;2;57;57;57m▅\e[38;2;60;60;60m▃\e[0m\e[38;2;40;40;40;48;2;61;61;61m▁\e[48;2;62;62;62m  \e[38;2;54;54;54;48;2;61;61;61m┊\e[48;2;62;62;62m  \e[38;2;39;39;39;48;2;61;61;61m▁\e[0m\e[7m\e[38;2;60;60;60m▃\e[38;2;57;57;57m▅\e[38;2;38;38;38m▇\e[0m \e[38;2;193;60;2m▃\e[38;2;217;67;2m▅\e[38;2;225;70;2m▇\e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[0m\e[38;2;32;32;32m▏\e[0m \e[38;2;203;63;2m▄\e[38;2;147;45;1m▂\e[0m \e[7m\e[38;2;55;55;55m▆\e[38;2;60;60;60m▄\e[38;2;61;61;61m▂\e[38;2;60;60;60m▄\e[38;2;55;55;55m▆\e[0m \e[38;2;144;44;1m▂\e[38;2;202;62;2m▄\e[38;2;219;68;2m▆\e[38;2;231;72;3;48;2;226;70;2m┈\e[48;2;231;72;3m  \e[48;2;225;70;2m▉\e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[0m\e[38;2;32;32;32m▏\e[7m\e[38;2;121;37;1m▉\e[0m\e[38;2;0;0;0;48;2;231;72;3m  \e[0m\e[38;2;221;68;2m▇\e[38;2;208;64;2m▅\e[38;2;212;66;2m▂\e[38;2;123;37;0m▁\e[38;2;211;65;2m▂\e[38;2;207;64;2m▅\e[38;2;220;68;2m▇\e[48;2;231;72;3m  \e[38;2;231;72;3;48;2;225;70;2m┈\e[0m\e[7m\e[38;2;221;68;2m▂\e[0m\e[38;2;44;13;0;48;2;231;72;3m  \e[38;2;231;72;3;48;2;225;70;2m▉\e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[0m\e[38;2;32;32;32m▏\e[0m \e[7m\e[38;2;190;59;2m▅\e[38;2;216;67;2m▃\e[38;2;225;70;2m▁\e[0m\e[38;2;95;29;0;48;2;231;72;3m  \e[38;2;231;72;3;48;2;230;71;2m┈\e[48;2;231;72;3m  \e[0m\e[7m\e[38;2;225;70;2m▁\e[38;2;216;67;2m▃\e[38;2;191;59;2m▅\e[0m  \e[38;2;0;0;0;48;2;231;72;3m  \e[38;2;231;72;3;48;2;225;70;2m▉\e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[0m\e[38;2;32;32;32m▏   \e[0m \e[7m\e[38;2;172;53;1m▆\e[38;2;213;66;2m▄\e[38;2;219;68;2m▂\e[38;2;213;66;2m▄\e[38;2;174;54;2m▆\e[0m \e[38;2;0;0;0m   \e[0m \e[38;2;0;0;0;48;2;231;72;3m  \e[38;2;231;72;3;48;2;225;70;2m▉\e[0m
\e[38;2;59;59;59;48;2;62;62;62m▏  \e[0m\e[38;2;32;32;32m▏             \e[0m \e[38;2;0;0;0;48;2;231;72;3m  \e[38;2;231;72;3;48;2;225;70;2m▉\e[0m
\e[7m\e[38;2;52;52;52m▆\e[38;2;59;59;59m▄\e[38;2;61;61;61m▂\e[0m\e[38;2;31;31;31m▏             \e[0m \e[7m\e[38;2;228;71;2m▂\e[38;2;221;69;2m▄\e[38;2;196;60;2m▆\e[0m
EOF
)


TEXT=(
    ""
    ""
    "${BOLD}${title}${RESET}"
    ""
    "${BOLD}${NEON_PURPLE_BLUE}An Interactive Menu for${RESET}"
    "${BOLD}${NEON_PURPLE_BLUE}Proxmox VE management${RESET}"
    ""
    ""
    ""
    ""
)


mapfile -t logo_lines <<< "$LOGO"

for i in {0..9}; do
    echo -e "${TAB}${logo_lines[i]}  ${WHITE}│${RESET}  ${TEXT[i]}"
done
echo -e

else


# Logo for terminal SSH     
TEXT=(
    ""
    ""
    ""
    ""
    "${BOLD}${title}${RESET}"
    ""
    "${BOLD}${NEON_PURPLE_BLUE}An Interactive Menu for${RESET}"
    "${BOLD}${NEON_PURPLE_BLUE}Proxmox VE management${RESET}"
    ""
    ""
    ""
    ""
    ""
    ""
)

LOGO=(
    "${DARK_GRAY}░░░░                     ░░░░${RESET}"
    "${DARK_GRAY}░░░░░░░               ░░░░░░ ${RESET}"
    "${DARK_GRAY}░░░░░░░░░░░       ░░░░░░░    ${RESET}"
    "${DARK_GRAY}░░░░    ░░░░░░ ░░░░░░      ${ORANGE}░░${RESET}"
    "${DARK_GRAY}░░░░       ░░░░░░░      ${ORANGE}░░▒▒▒${RESET}"
    "${DARK_GRAY}░░░░         ░░░     ${ORANGE}░▒▒▒▒▒▒▒${RESET}"
    "${DARK_GRAY}░░░░   ${ORANGE}▒▒▒░       ░▒▒▒▒▒▒▒▒▒▒${RESET}"
    "${DARK_GRAY}░░░░   ${ORANGE}░▒▒▒▒▒   ▒▒▒▒▒░░  ▒▒▒▒${RESET}"
    "${DARK_GRAY}░░░░     ${ORANGE}░░▒▒▒▒▒▒▒░░     ▒▒▒▒${RESET}"
    "${DARK_GRAY}░░░░         ${ORANGE}░░░         ▒▒▒▒${RESET}"
    "${DARK_GRAY}░░░░                     ${ORANGE}▒▒▒▒${RESET}"
    "${DARK_GRAY}░░░░                     ${ORANGE}▒▒▒░${RESET}"
    "${DARK_GRAY}  ░░                     ${ORANGE}░░  ${RESET}"
)

for i in {0..12}; do
    echo -e "${TAB}${LOGO[i]}  │${RESET}  ${TEXT[i]}"
done
echo -e
fi

}


########################################################


ensure_components_status_file() {
  mkdir -p "$BASE_DIR"
  if [[ ! -f "$COMPONENTS_STATUS_FILE" ]] || ! jq empty "$COMPONENTS_STATUS_FILE" >/dev/null 2>&1; then
    echo '{}' > "$COMPONENTS_STATUS_FILE"
  fi
}

update_component_status() {
  local comp="$1"
  local stat="$2"
  local ver="$3"
  local category="$4"
  local extra_json="$5"
  if [ -z "$extra_json" ]; then
    extra_json="{}"
  fi

  ensure_components_status_file

  local ts
  ts=$(date -u +"%Y-%m-%dT%H:%M:%SZ")

  local tmp_file
  tmp_file=$(mktemp)

  if jq --arg comp "$comp" \
        --arg stat "$stat" \
        --arg ver "$ver" \
        --arg category "$category" \
        --arg time "$ts" \
        --argjson extra "$extra_json" \
        '.[$comp] = ({status:$stat, version:$ver, category:$category, timestamp:$time} + $extra)' \
        "$COMPONENTS_STATUS_FILE" > "$tmp_file" 2>/dev/null; then
    mv "$tmp_file" "$COMPONENTS_STATUS_FILE"
  else
    rm -f "$tmp_file"
    echo '{}' > "$COMPONENTS_STATUS_FILE"
  fi
}


# ============================================
# Hybrid Dialog Functions (Web/Terminal)
# ============================================

# A container created from an OCI image declares its entrypoint (or cmd) in
# its configuration. It has no package manager to install drivers with, and
# OCI manager Apps is what changes its devices.
pmx_lxc_is_oci() {
    grep -qaE '^(entrypoint|cmd):' "/etc/pve/lxc/${1}.conf" 2>/dev/null
}

# Detect if running in web mode
is_web_mode() {
    [[ "$EXECUTION_MODE" == "web" ]]
}

# Generate unique interaction ID
generate_interaction_id() {
    echo "$(date +%s%N)_$$"
}

# Wait for web response with timeout
wait_for_web_response() {
    local interaction_id="$1"
    local response_file="/tmp/proxmenux_response_${interaction_id}"
    local timeout=300  # 5 minutes
    local elapsed=0
    
    while [[ ! -f "$response_file" ]] && [[ $elapsed -lt $timeout ]]; do
        sleep 0.1
        elapsed=$((elapsed + 1))
    done
    
    if [[ -f "$response_file" ]]; then
        cat "$response_file"
        rm -f "$response_file"
        return 0
    else
        echo ""
        return 1
    fi
}

# Hybrid menu function
hybrid_menu() {
    local title="$1"
    local text="$2"
    local height="${3:-20}"
    local width="${4:-70}"
    local menu_height="${5:-10}"
    shift 5
    local items=("$@")
    
    if is_web_mode; then
        local interaction_id=$(generate_interaction_id)
        local clean_text=$(echo -e "$text" | sed 's/\\Z[0-9bn]//g')
        local options_json="["
        for ((i=0; i<${#items[@]}; i+=2)); do
            if [ $i -gt 0 ]; then options_json+=","; fi
            options_json+="{\"value\":\"${items[i]}\",\"label\":\"${items[i+1]}\"}"
        done
        options_json+="]"
        
        echo "WEB_INTERACTION:menu:${interaction_id}:$(echo -n "$title" | base64 -w0):$(echo -n "$clean_text" | base64 -w0):$options_json" >> "${WEB_LOG:-/tmp/proxmenux_web.log}"
        wait_for_web_response "$interaction_id"
    else
        dialog --colors --title "$title" --menu "$text" "$height" "$width" "$menu_height" "${items[@]}" 3>&1 1>&2 2>&3
    fi
}

# Hybrid yes/no prompt
hybrid_yesno() {
    local title="$1"
    local text="$2"
    local height="${3:-10}"
    local width="${4:-60}"
    
    if is_web_mode; then
        local interaction_id=$(generate_interaction_id)
        local clean_text=$(echo -e "$text" | sed 's/\\Z[0-9bn]//g')
        echo "WEB_INTERACTION:yesno:${interaction_id}:$(echo -n "$title" | base64 -w0):$(echo -n "$clean_text" | base64 -w0)" >> "${WEB_LOG:-/tmp/proxmenux_web.log}"
        local response=$(wait_for_web_response "$interaction_id")
        [[ "$response" == "yes" ]] && return 0 || return 1
    else
        dialog --colors --title "$title" --yesno "$text" "$height" "$width"
    fi
}

# Hybrid message box
hybrid_msgbox() {
    local title="$1"
    local text="$2"
    local height="${3:-10}"
    local width="${4:-60}"
    
    if is_web_mode; then
        local interaction_id=$(generate_interaction_id)
        local clean_text=$(echo -e "$text" | sed 's/\\Z[0-9bn]//g')
        echo "WEB_INTERACTION:msgbox:${interaction_id}:$(echo -n "$title" | base64 -w0):$(echo -n "$clean_text" | base64 -w0)" >> "${WEB_LOG:-/tmp/proxmenux_web.log}"
        wait_for_web_response "$interaction_id" > /dev/null
    else
        dialog --colors --title "$title" --msgbox "$text" "$height" "$width"
    fi
}

# Hybrid input box
hybrid_inputbox() {
    local title="$1"
    local text="$2"
    local height="${3:-10}"
    local width="${4:-60}"
    local default="${5:-}"
    
    if is_web_mode; then
        local interaction_id=$(generate_interaction_id)
        echo "WEB_INTERACTION:inputbox:${interaction_id}:$(echo -n "$title" | base64 -w0):$(echo -n "$text" | base64 -w0):$(echo -n "$default" | base64 -w0)" >> "${WEB_LOG:-/tmp/proxmenux_web.log}"
        wait_for_web_response "$interaction_id"
    else
        dialog --title "$title" --inputbox "$text" "$height" "$width" "$default" 3>&1 1>&2 2>&3
    fi
}

# Hybrid whiptail menu (used during installation - doesn't hide terminal output)
hybrid_whiptail_menu() {
    local title="$1"
    local text="$2"
    local height="${3:-20}"
    local width="${4:-70}"
    local menu_height="${5:-10}"
    shift 5
    local items=("$@")
    
    if is_web_mode; then
        local interaction_id=$(generate_interaction_id)
        local options_json="["
        for ((i=0; i<${#items[@]}; i+=2)); do
            if [ $i -gt 0 ]; then options_json+=","; fi
            options_json+="{\"value\":\"${items[i]}\",\"label\":\"${items[i+1]}\"}"
        done
        options_json+="]"
        
        echo "WEB_INTERACTION:menu:${interaction_id}:$(echo -n "$title" | base64 -w0):$(echo -n "$text" | base64 -w0):$options_json" >> "${WEB_LOG:-/tmp/proxmenux_web.log}"
        wait_for_web_response "$interaction_id"
    else
        whiptail --title "$title" --menu "$text" "$height" "$width" "$menu_height" "${items[@]}" 3>&1 1>&2 2>&3
    fi
}

# Hybrid whiptail yes/no (used during installation)
hybrid_whiptail_yesno() {
    local title="$1"
    local text="$2"
    local height="${3:-10}"
    local width="${4:-70}"
    
    if is_web_mode; then
        local interaction_id=$(generate_interaction_id)
        echo "WEB_INTERACTION:yesno:${interaction_id}:$(echo -n "$title" | base64 -w0):$(echo -n "$text" | base64 -w0)" >> "${WEB_LOG:-/tmp/proxmenux_web.log}"
        local response=$(wait_for_web_response "$interaction_id")
        [[ "$response" == "yes" ]] && return 0 || return 1
    else
        whiptail --title "$title" --yesno "$text" "$height" "$width"
    fi
}

# Hybrid whiptail message box (used during installation)
hybrid_whiptail_msgbox() {
    local title="$1"
    local text="$2"
    local height="${3:-10}"
    local width="${4:-70}"
    
    if is_web_mode; then
        local interaction_id=$(generate_interaction_id)
        echo "WEB_INTERACTION:msgbox:${interaction_id}:$(echo -n "$title" | base64 -w0):$(echo -n "$text" | base64 -w0)" >> "${WEB_LOG:-/tmp/proxmenux_web.log}"
        wait_for_web_response "$interaction_id" > /dev/null
    else
        whiptail --title "$title" --msgbox "$text" "$height" "$width"
    fi
}

# The number of columns a text takes on screen.
function _cell_width() {
  python3 - "$1" 2>/dev/null <<'PY' || printf '%s' "${#1}"
import sys
import unicodedata
sys.stdout.write(str(sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ("F", "W") else 1 for c in sys.argv[1])))
PY
}

# A text padded to a number of columns on screen. printf pads by bytes when the
# terminal does not use a UTF-8 locale, which leaves accented headings short.
function _pad_cell() {
  python3 - "$1" "$2" 2>/dev/null <<'PY' || printf '%-*s' "$2" "$1"
import sys
import unicodedata
text, width = sys.argv[1], int(sys.argv[2])
used = sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ("F", "W") else 1 for c in text)
sys.stdout.write(text + " " * max(0, width - used))
PY
}

# A change that only takes effect at the next boot. The marker is the one
# Debian uses, in /run, so the boot itself clears it; until then the Monitor
# shows the reboot as pending and names what asked for it.
pmx_mark_reboot_required() {
    local what="ProxMenux: $1" run="${PMX_RUN_DIR:-/run}"
    touch "$run/reboot-required" 2>/dev/null || return 0
    grep -qxF "$what" "$run/reboot-required.pkgs" 2>/dev/null \
        || printf '%s\n' "$what" >> "$run/reboot-required.pkgs" 2>/dev/null
    return 0
}

# Records the pending reboot and asks whether to restart now.
pmx_offer_reboot() {
    pmx_mark_reboot_required "$1"
    if hybrid_whiptail_yesno "$(translate "Reboot Required")" \
        "$(translate "Some changes require a reboot to take effect. Do you want to restart now?")" 10 60; then
        msg_warn "$(translate "Rebooting the system...")"
        reboot
    else
        msg_info2 "$(translate "You can reboot later manually.")"
    fi
}

# What the menus leave out on this host, as the menu search does: the English
# titles of their options, "menu:<name>" for a menu none of whose options
# runs here, and "cs:<slug>" for each Community Scripts script named that does
# not. Nothing on an amd64 host.
pmx_unsupported() {
    [[ "$(uname -m)" == "aarch64" ]] || return 0
    python3 "$LOCAL_SCRIPTS/menus/search_menu.py" --unsupported "$@" 2>/dev/null
}

# Whether an option, by its English title, runs on this host. The menu reads
# the list once into PMX_UNSUPPORTED (mapfile -t PMX_UNSUPPORTED < <(pmx_unsupported)).
pmx_option_supported() {
    local title
    for title in "${PMX_UNSUPPORTED[@]}"; do
        [[ "$title" == "$1" ]] && return 1
    done
    return 0
}

# An item of the Monitor's Catalog tab ends where its own flow does: a menu
# other than the one the item opened, such as the one it returns to or the
# main menu, ends instead of being drawn (see catalog/run_item.sh). Every menu
# sources this file before drawing anything.
if [[ "${PROXMENUX_CATALOG:-}" == "1" ]]; then
    case "$0" in
        */scripts/menus/*.sh|*/scripts/help_info_menu.sh)
            if [[ "$(readlink -f "$0" 2>/dev/null)" != "$(readlink -f "${PROXMENUX_CATALOG_TARGET:-/nonexistent}" 2>/dev/null)" ]]; then
                exit 0
            fi
            ;;
    esac
fi
