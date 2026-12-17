#!/bin/bash
# Runs the installer of EasyZFS from its repository, so every run uses the
# installer of its latest release. Arguments go to that installer.
set -euo pipefail

# The kernel of Proxmox VE has ZFS. Others, such as the kernel of Raspberry Pi
# OS, need the module built with DKMS before EasyZFS can manage any pool.
zfs_in_kernel() {
    [[ -d /sys/module/zfs ]] || modinfo zfs >/dev/null 2>&1
}

if [[ ${1:-} != --uninstall ]] && ! zfs_in_kernel; then
    echo "The kernel $(uname -r) has no ZFS module: building it with DKMS."
    if ! command -v apt-get >/dev/null 2>&1 \
        || [[ -z $(apt-cache policy zfs-dkms 2>/dev/null | sed -n 's/^ *Candidate: *//p' | grep -v '(none)') ]]; then
        echo "No zfs-dkms package is available for this system, so ZFS cannot run on this kernel." >&2
        exit 1
    fi
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y "linux-headers-$(uname -r)" zfs-dkms
    modprobe zfs
fi

url="https://raw.githubusercontent.com/gnacho/easyzfs/main/deploy/install.sh"
script="$(mktemp)"
trap 'rm -f "$script"' EXIT
curl -fsSL "$url" -o "$script"
bash "$script" "$@"
