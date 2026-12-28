#!/bin/bash
# ==========================================================
# ProxMenux - GPU and TPU Menu
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : GPL-3.0
# Version     : 2.0
# Last Updated: 01/04/2026
# ==========================================================

# Configuration
LOCAL_SCRIPTS="/usr/local/share/proxmenux/scripts"
BASE_DIR="/usr/local/share/proxmenux"
UTILS_FILE="$BASE_DIR/utils.sh"
VENV_PATH="/opt/googletrans-env"

if [[ -f "$UTILS_FILE" ]]; then
    source "$UTILS_FILE"
fi

load_language
initialize_cache

# SR-IOV of the Intel iGPU is offered on hosts with an Intel display controller.
INTEL_IGPU_PRESENT=0
for _pci_dev in /sys/bus/pci/devices/*; do
    if [[ "$(cat "$_pci_dev/vendor" 2>/dev/null)" == "0x8086" && "$(cat "$_pci_dev/class" 2>/dev/null)" == 0x03* ]]; then
        INTEL_IGPU_PRESENT=1
        break
    fi
done
unset _pci_dev

# Only the options that run on this host are offered, as the menu search does.
mapfile -t PMX_UNSUPPORTED < <(pmx_unsupported)
HOST_OPTIONS=()
pmx_option_supported "Install/Update NVIDIA Drivers (Host + LXC)" \
    && HOST_OPTIONS+=("1" "$(translate "Install/Update NVIDIA Drivers (Host + LXC)")")
HOST_OPTIONS+=("2" "$(translate "Install/Update Coral TPU on Host")")
pmx_option_supported "Intel iGPU SR-IOV (virtual GPUs)" && [[ "${INTEL_IGPU_PRESENT:-0}" == "1" ]] \
    && HOST_OPTIONS+=("9" "$(translate "Intel iGPU SR-IOV (virtual GPUs)")")
VM_OPTIONS=()
pmx_option_supported "Add GPU to VM    (Intel | AMD | NVIDIA)" \
    && VM_OPTIONS+=(""  "\Zb\Z4                          VM\Zn" \
        "5" "$(translate "Add GPU to VM    (Intel | AMD | NVIDIA)")  \Zb\Z4$(translate "Switch Mode")\Zn")

# ==========================================================

while true; do
    OPTION=$(dialog --colors --backtitle "ProxMenux" \
        --title "$(translate "GPUs and Coral-TPU Menu")" \
        --menu "\n$(translate "Select an option:")" 26 80 16 \
            ""  "\Zb\Z4                         HOST\Zn" \
            "${HOST_OPTIONS[@]}" \
            ""  "\Zb\Z4                          LXC\Zn" \
            "3"         "$(translate "Add GPU to LXC   (Intel | AMD | NVIDIA)")  \Zb\Z4$(translate "Switch Mode")\Zn" \
            "4"         "$(translate "Add Coral TPU to LXC")" \
            "${VM_OPTIONS[@]}" \
            ""          "" \
            ""  "\Z4──────────────────── $(translate "Switch Mode") ───────────────────────\Zn" \
            ""          "" \
            "6"         "$(translate "Switch GPU Mode  (VM <-> LXC)")" \
            ""  "" \
            ""  "\Z4───────────────────── $(translate "Utilities") ────────────────────────\Zn" \
            "7"         "$(translate "Manual CLI Guide (GPU/TPU)")" \
            "8"         "$(translate "USB/IP over SSH")" \
            "0"         "$(translate "Return to Main Menu")" \
            2>&1 >/dev/tty
    ) || { exec bash "$LOCAL_SCRIPTS/menus/main_menu.sh"; }

    case "$OPTION" in
        1)
            bash "$LOCAL_SCRIPTS/gpu_tpu/nvidia_installer.sh"
            ;;
        2)
            bash "$LOCAL_SCRIPTS/gpu_tpu/install_coral.sh"
            ;;
        9)
            bash "$LOCAL_SCRIPTS/gpu_tpu/intel_igpu_sriov.sh"
            ;;
        3)
            bash "$LOCAL_SCRIPTS/gpu_tpu/add_gpu_lxc.sh"
            ;;
        4)
            bash "$LOCAL_SCRIPTS/gpu_tpu/install_coral_lxc.sh"
            ;;
        5)
            bash "$LOCAL_SCRIPTS/gpu_tpu/add_gpu_vm.sh"
            ;;
        6)
            bash "$LOCAL_SCRIPTS/gpu_tpu/switch_gpu_mode.sh"
            ;;
        7)
            bash "$LOCAL_SCRIPTS/gpu_tpu/gpu-tpu-manual-guide.sh"
            ;;
        8)
            bash "$LOCAL_SCRIPTS/devices/usbip_menu.sh"
            ;;
        0)
            exec bash "$LOCAL_SCRIPTS/menus/main_menu.sh"
            ;;
        *)
            exec bash "$LOCAL_SCRIPTS/menus/main_menu.sh"
            ;;
    esac
done
