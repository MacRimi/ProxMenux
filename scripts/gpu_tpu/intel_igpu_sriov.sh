#!/bin/bash
# ==========================================================
# ProxMenux - Intel iGPU SR-IOV (virtual GPUs)
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2024 MacRimi
# License     : GPL-3.0
# Version     : 1.0
# ==========================================================
# Splits the Intel iGPU into virtual functions with the xe driver of the
# running kernel (no DKMS, no third-party modules) and assigns them to VMs.
# Runs from the menu and from the Monitor (EXECUTION_MODE=web). Parameters:
#   SRIOV_ACTION  status | enable | set_vfs | assign | unassign | fix_lxc | disable
#   SRIOV_VFS     number of virtual functions (1..sriov_totalvfs)
#   SRIOV_VF      virtual function, 0000:00:02.N
#   SRIOV_VMID    VM id on this node
# ==========================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRIOV_SCRIPTS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# shellcheck source=intel_sriov_boot.sh
source "$SCRIPT_DIR/intel_sriov_boot.sh"

SRIOV_LOG_FILE="/tmp/proxmenux_igpu_sriov.log"
SRIOV_GRUB_DROPIN="${PMX_SRIOV_GRUB_DROPIN:-/etc/default/grub.d/proxmenux-igpu-sriov.cfg}"
SRIOV_KERNEL_CMDLINE="${PMX_SRIOV_KERNEL_CMDLINE:-/etc/kernel/cmdline}"
SRIOV_QEMU_DIR="${PMX_SRIOV_QEMU_DIR:-/etc/pve/qemu-server}"
SRIOV_LXC_DIR="${PMX_SRIOV_LXC_DIR:-/etc/pve/lxc}"
SRIOV_PCI_MAPPING_FILE="${PMX_SRIOV_PCI_MAPPING:-/etc/pve/mapping/pci.cfg}"
SRIOV_INITRAMFS_MODULES="${PMX_SRIOV_INITRAMFS_MODULES:-/etc/initramfs-tools/modules}"
SRIOV_KERNEL_CONF_DIR="${PMX_SRIOV_KERNEL_CONF_DIR:-/etc/kernel}"
SRIOV_BOOT_DIR="${PMX_SRIOV_BOOT_DIR:-/boot}"
SRIOV_TOOLS_JSON="$SRIOV_BASE_DIR/installed_tools.json"
SRIOV_TOOL_KEY="intel_igpu_sriov"
SRIOV_ACTIONS="status enable set_vfs assign unassign fix_lxc disable"
# First kernel whose xe driver enables SR-IOV on the integrated GPUs of the
# platform list (linux v7.0 xe_pci.c).
SRIOV_MIN_KERNEL="7.0"
SRIOV_INITRAMFS_MARK="# ProxMenux Intel iGPU SR-IOV: load xe early (intel_igpu_sriov.sh)"

# ==========================================================
# Pure helpers (no host changes; covered by tests)
# ==========================================================

# A command line with the tokens appended that it does not already have.
_sriov_cmdline_add() {
    local line="$1" token
    shift
    for token in "$@"; do
        [[ " $line " == *" $token "* ]] || line="${line:+$line }$token"
    done
    printf '%s\n' "$line"
}

# A command line without the exact tokens given, spaces normalized.
_sriov_cmdline_remove() {
    local line="$1" word token keep
    local -a out=()
    shift
    for word in $line; do
        keep=1
        for token in "$@"; do
            [[ "$word" == "$token" ]] && keep=0 && break
        done
        (( keep )) && out+=("$word")
    done
    printf '%s\n' "${out[*]}"
}

_sriov_grub_dropin_content() {
    printf '# ProxMenux Intel iGPU SR-IOV (intel_igpu_sriov.sh)\n'
    printf 'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT %s"\n' "$1"
}

# Whether a kernel release (7.0.14-26-pve) is at least major.minor.
_sriov_kernel_at_least() {
    local release="$1" min="${2:-$SRIOV_MIN_KERNEL}" major minor
    [[ "$release" =~ ^([0-9]+)\.([0-9]+) ]] || return 1
    major=$((10#${BASH_REMATCH[1]})); minor=$((10#${BASH_REMATCH[2]}))
    [[ "$min" =~ ^([0-9]+)\.([0-9]+)$ ]] || return 1
    (( major > 10#${BASH_REMATCH[1]} || (major == 10#${BASH_REMATCH[1]} && minor >= 10#${BASH_REMATCH[2]}) ))
}

# Whether an initramfs module list already loads xe.
_sriov_initramfs_has_xe() {
    grep -qE '^[[:space:]]*xe([[:space:]]|$)' "$1" 2>/dev/null
}

# A module list with the marked xe line appended.
_sriov_initramfs_add_content() {
    [[ -f "$1" ]] && awk '{ print }' "$1"
    printf '%s\nxe\n' "$SRIOV_INITRAMFS_MARK"
}

# A module list without the marked xe line; any other xe line stays.
_sriov_initramfs_remove_content() {
    awk -v mark="$SRIOV_INITRAMFS_MARK" '
        pending { pending = 0; if ($0 == "xe") next; print mark }
        $0 == mark { pending = 1; next }
        { print }
        END { if (pending) print mark }
    ' "$1"
}

# The hostpci entries of a VM config (current section and pending changes,
# not snapshots), one per line: "<index> <device> [<device>...]". Devices are
# lower-case with their domain; a whole slot stays without a function and a
# resource mapping reads "map:<name>".
_sriov_conf_hostpci() {
    awk '
        /^\[/ { section = $0; next }
        section != "" && section != "[PENDING]" { next }
        /^hostpci[0-9]+:/ {
            idx = $0; sub(/^hostpci/, "", idx); sub(/:.*/, "", idx)
            value = $0; sub(/^hostpci[0-9]+:[ \t]*/, "", value)
            out = ""
            n = split(value, opts, ",")
            for (i = 1; i <= n; i++) {
                if (opts[i] ~ /^mapping=/) { m = opts[i]; sub(/^mapping=/, "", m); out = out " map:" m; continue }
                if (i > 1 && opts[i] !~ /^host=/) continue
                dev = opts[i]; sub(/^host=/, "", dev)
                k = split(dev, items, ";")
                for (j = 1; j <= k; j++) {
                    d = tolower(items[j])
                    if (d !~ /^([0-9a-f][0-9a-f][0-9a-f][0-9a-f]:)?[0-9a-f][0-9a-f]:[0-9a-f][0-9a-f](\.[0-7])?$/) continue
                    if (d !~ /^[0-9a-f][0-9a-f][0-9a-f][0-9a-f]:/) d = "0000:" d
                    out = out " " d
                }
            }
            if (out != "") print idx out
        }
    ' "$1" 2>/dev/null
}

# Whether a hostpci device list carries the device (by function or slot).
_sriov_devlist_has() {
    local list="$1" bdf="$2" dev
    for dev in $list; do
        [[ "$dev" == "$bdf" || "$dev" == "${bdf%.*}" ]] && return 0
    done
    return 1
}

# Rewrites the DRM node references of an LXC config from one card/render pair
# to another. Only the current section is read, never snapshots or comments.
# A mount entry changes only its host source, so the node keeps its name
# inside the container; a devN line has one path for both sides.
#   mode check  prints "old=<0|1> new=<0|1>"
#   mode plan   prints each changed line as "<before>\t<after>"
#   mode apply  prints the whole config with the changes
# Usage: _sriov_lxc_rewrite <mode> <conf> <old_card> <old_render> <new_card> <new_render>
_sriov_lxc_rewrite() {
    awk -v mode="$1" -v oc="$3" -v orn="$4" -v nc="$5" -v nrn="$6" '
        function edge(pre, post) {
            return (pre == "" || pre == " " || pre == "\t" || pre == "/" || pre == "=") &&
                   (post == "" || post == "," || post == " " || post == "\t")
        }
        function repl(s, old, new,   out, i, pre, post) {
            out = ""
            if (old == "") return s
            while ((i = index(s, old)) > 0) {
                pre = (i > 1) ? substr(s, i - 1, 1) : substr(out, length(out), 1)
                post = substr(s, i + length(old), 1)
                if (edge(pre, post)) out = out substr(s, 1, i - 1) new
                else out = out substr(s, 1, i - 1 + length(old))
                s = substr(s, i + length(old))
            }
            return out s
        }
        BEGIN {
            if (oc == nc) { oc = ""; nc = "" }
            if (orn == nrn) { orn = ""; nrn = "" }
            ocm = oc;  sub(/^card/, "", ocm)
            ncm = nc;  sub(/^card/, "", ncm)
            orm = orn; sub(/^renderD/, "", orm)
            nrm = nrn; sub(/^renderD/, "", nrm)
            section = 0; has_old = 0; has_new = 0
        }
        /^\[/ { section = 1 }
        {
            line = $0; result = line
            if (!section && line !~ /^[ \t]*#/) {
                head = ""; tail = ""
                if (line ~ /^dev[0-9]+:/) {
                    head = line
                } else if (line ~ /^lxc\.mount\.entry:/ && match(line, /^lxc\.mount\.entry:[ \t]*[^ \t]+/)) {
                    head = substr(line, 1, RLENGTH); tail = substr(line, RLENGTH + 1)
                }
                if (head != "") {
                    fixed = head
                    if (oc != "")  fixed = repl(fixed, "dev/dri/" oc, "dev/dri/" nc)
                    if (orn != "") fixed = repl(fixed, "dev/dri/" orn, "dev/dri/" nrn)
                    result = fixed tail
                    if ((nc != "" && repl(head, "dev/dri/" nc, "\001") != head) ||
                        (nrn != "" && repl(head, "dev/dri/" nrn, "\001") != head)) has_new = 1
                } else if (line ~ /^lxc\.cgroup2?\.devices\.allow:/) {
                    if (oc != "")  result = repl(result, "226:" ocm, "226:" ncm)
                    if (orn != "") result = repl(result, "226:" orm, "226:" nrm)
                    if ((nc != "" && repl(line, "226:" ncm, "\001") != line) ||
                        (nrn != "" && repl(line, "226:" nrm, "\001") != line)) has_new = 1
                }
                if (result != line) {
                    has_old = 1
                    if (mode == "plan") print line "\t" result
                }
            }
            if (mode == "apply") print result
        }
        END { if (mode == "check") print "old=" has_old " new=" has_new }
    ' "$2"
}

# Whether an LXC config uses the GPU through any of its nodes or the whole
# /dev/dri directory.
_sriov_lxc_uses_nodes() {
    local conf="$1" card="$2" render="$3" check
    check=$(_sriov_lxc_rewrite check "$conf" "$card" "$render" "__none__" "__none__")
    [[ "$check" == old=1* ]] && return 0
    awk '/^\[/ { exit } /^lxc\.mount\.entry:[ \t]*\/dev\/dri[ \t]/ { found = 1 } END { exit !found }' "$conf" 2>/dev/null
}

_sriov_valid_action() {
    local a
    for a in $SRIOV_ACTIONS; do [[ "$1" == "$a" ]] && return 0; done
    return 1
}

_sriov_valid_vf() {
    [[ "$1" =~ ^0000:00:02\.[1-7]$ ]]
}

_sriov_valid_vmid() {
    [[ "$1" =~ ^[1-9][0-9]{2,8}$ ]]
}

# ==========================================================
# Host readers
# ==========================================================

_sriov_gpu_name() {
    local name
    name=$(lspci -s "${1#0000:}" 2>/dev/null | sed -E 's/^[0-9a-fA-F:.]+ [^:]+: //')
    printf '%s\n' "${name:-Intel GPU}"
}

_sriov_is_intel_display() {
    local dir="$SRIOV_PCI_SYSFS/$1"
    [[ "$(cat "$dir/vendor" 2>/dev/null)" == "0x8086" ]] || return 1
    [[ "$(cat "$dir/class" 2>/dev/null)" == 0x03* ]]
}

_sriov_xe_has_vfs() {
    [[ -e /sys/module/xe/parameters/max_vfs ]] && return 0
    modinfo -F parm xe 2>/dev/null | grep -q '^max_vfs:'
}

_sriov_running_kernel() {
    printf '%s\n' "${PMX_SRIOV_KERNEL_RELEASE:-$(uname -r)}"
}

# The kernel the host boots next: a pinned kernel (next boot first), else the
# newest installed Proxmox kernel, which GRUB and systemd-boot boot by default.
_sriov_next_boot_kernel() {
    local file kver
    for file in "$SRIOV_KERNEL_CONF_DIR/next-boot-pin" "$SRIOV_KERNEL_CONF_DIR/proxmox-boot-pin"; do
        kver=$(head -1 "$file" 2>/dev/null | tr -d '[:space:]')
        [[ -n "$kver" ]] && { printf '%s\n' "$kver"; return 0; }
    done
    kver=$(for file in "$SRIOV_BOOT_DIR"/vmlinuz-*-pve; do
               [[ -f "$file" ]] && printf '%s\n' "${file##*/vmlinuz-}"
           done | sort -V | tail -1)
    [[ -n "$kver" ]] && printf '%s\n' "$kver"
}

_sriov_iommu_active() {
    find /sys/kernel/iommu_groups -mindepth 1 -maxdepth 1 -type d -print -quit 2>/dev/null | grep -q .
}

# grub | systemd-boot. proxmox-boot-tool also manages GRUB on legacy BIOS
# ZFS installs, where the command line still comes from /etc/default/grub.
_sriov_detect_bootloader() {
    if [[ -f /etc/kernel/proxmox-boot-uuids && -f "$SRIOV_KERNEL_CMDLINE" ]]; then
        if proxmox-boot-tool status 2>/dev/null | grep -q 'configured with: uefi'; then
            echo "systemd-boot"
            return
        fi
        if ! proxmox-boot-tool status 2>/dev/null | grep -q 'configured with: grub'; then
            echo "systemd-boot"
            return
        fi
    fi
    echo "grub"
}

# The kernel command line the bootloader will use, without our own drop-in.
_sriov_configured_cmdline() {
    local bootloader="$1" file
    if [[ "$bootloader" == "systemd-boot" ]]; then
        cat "$SRIOV_KERNEL_CMDLINE" 2>/dev/null
        return
    fi
    for file in /etc/default/grub /etc/default/grub.d/*.cfg; do
        [[ -f "$file" && "$file" != "$SRIOV_GRUB_DROPIN" ]] || continue
        sed -n -E 's/^[[:space:]]*GRUB_CMDLINE_LINUX(_DEFAULT)?="?([^"]*)"?.*/\2/p' "$file" 2>/dev/null
    done | tr '\n' ' '
}

_sriov_vm_name() {
    local name
    name=$(awk -F': ' '/^\[/ { exit } /^name:/ { print $2; exit }' "$SRIOV_QEMU_DIR/$1.conf" 2>/dev/null)
    printf '%s\n' "${name:-VM $1}"
}

_sriov_ct_name() {
    local name
    name=$(awk -F': ' '/^\[/ { exit } /^hostname:/ { print $2; exit }' "$SRIOV_LXC_DIR/$1.conf" 2>/dev/null)
    printf '%s\n' "${name:-CT $1}"
}

_sriov_vm_running() {
    qm status "$1" 2>/dev/null | grep -q "status: running"
}

_sriov_ct_running() {
    pct status "$1" 2>/dev/null | grep -q "status: running"
}

_sriov_is_oci_ct() {
    grep -qaE '^(entrypoint|cmd):' "$SRIOV_LXC_DIR/$1.conf" 2>/dev/null
}

_sriov_vm_list() {
    local conf
    for conf in "$SRIOV_QEMU_DIR"/*.conf; do
        [[ -f "$conf" ]] || continue
        awk '/^\[/ { exit } /^template:[ \t]*1/ { t = 1 } END { exit t }' "$conf" || continue
        basename "$conf" .conf
    done | sort -n
}

# Names of the PCI resource mappings that point at the device on this node.
# Without "exact", a mapping of the whole slot counts as well.
_sriov_mappings_for() {
    local bdf="${1,,}" exact="${2:-}" node
    node="${PMX_SRIOV_NODE:-$(hostname -s 2>/dev/null)}"
    awk -v bdf="${bdf#0000:}" -v node="$node" -v exact="$exact" '
        BEGIN { slot = bdf; sub(/\.[0-7]$/, "", slot) }
        /^[^ \t#]/ { name = $1; next }
        /^[ \t]+map[ \t]/ {
            if (node != "" && $0 !~ ("node=" node "([,; \t]|$)")) next
            if (!match($0, /path=[^, \t]+/)) next
            n = split(substr($0, RSTART + 5, RLENGTH - 5), paths, ";")
            for (i = 1; i <= n; i++) {
                p = tolower(paths[i]); sub(/^0000:/, "", p)
                if (p == bdf || (exact == "" && p == slot)) { print name; break }
            }
        }
    ' "$SRIOV_PCI_MAPPING_FILE" 2>/dev/null | sort -u
}

# VMs whose config (current or pending) has the device, its whole slot or a
# resource mapping of either, one VMID per line.
_sriov_vms_with_device() {
    local bdf="$1" conf idx devs map
    local -a maps=()
    mapfile -t maps < <(_sriov_mappings_for "$bdf")
    for conf in "$SRIOV_QEMU_DIR"/*.conf; do
        [[ -f "$conf" ]] || continue
        while read -r idx devs; do
            if _sriov_devlist_has "$devs" "$bdf"; then
                basename "$conf" .conf
                break
            fi
            for map in "${maps[@]}"; do
                [[ " $devs " == *" map:$map "* ]] && { basename "$conf" .conf; break 2; }
            done
        done < <(_sriov_conf_hostpci "$conf")
    done | sort -un
}

# The hostpci index of a VM that carries exactly this device, directly or
# through a mapping of that one device.
_sriov_vm_hostpci_index() {
    local vmid="$1" bdf="$2" idx devs map
    local -a maps=()
    mapfile -t maps < <(_sriov_mappings_for "$bdf" exact)
    while read -r idx devs; do
        [[ "$devs" == "$bdf" ]] && { echo "$idx"; return 0; }
        for map in "${maps[@]}"; do
            [[ "$devs" == "map:$map" ]] && { echo "$idx"; return 0; }
        done
    done < <(_sriov_conf_hostpci "$SRIOV_QEMU_DIR/$vmid.conf")
    return 1
}

_sriov_vm_uses_device_now() {
    local vmid="$1" bdf="$2" config map
    _sriov_vm_running "$vmid" || return 1
    config=$(qm config "$vmid" --current 2>/dev/null)
    grep -qE "^hostpci[0-9]+:[[:space:]]*(host=)?([^,]*;)?(0000:)?${bdf#0000:}([,;[:space:]]|$)" <<< "$config" \
        && return 0
    while read -r map; do
        [[ -n "$map" ]] || continue
        grep -qE "^hostpci[0-9]+:[[:space:]]*(.*,)?mapping=${map}(,|[[:space:]]|$)" <<< "$config" && return 0
    done < <(_sriov_mappings_for "$bdf")
    return 1
}

# VMs that pass the whole iGPU (PF or its slot), directly or by mapping.
_sriov_vms_with_whole_igpu() {
    _sriov_vms_with_device "$1"
}

_sriov_ct_os_note() {
    local ctid="$1" release id version
    if ! _sriov_ct_running "$ctid"; then
        echo "?"
        return
    fi
    release=$(timeout 5 pct exec "$ctid" -- cat /etc/os-release 2>/dev/null)
    id=$(sed -n 's/^ID="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' <<< "$release" | head -1)
    version=$(sed -n 's/^VERSION_ID="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' <<< "$release" | head -1)
    printf '%s %s\n' "${id:-?}" "$version"
}

# Distro VA-API drivers that cannot use xe: libva < 2.20 or iHD < 24.
_sriov_os_old_vaapi() {
    local id="${1%% *}" version="${1#* }"
    case "$id" in
        debian) [[ "${version%%.*}" =~ ^[0-9]+$ ]] && (( ${version%%.*} < 13 )) ;;
        ubuntu) [[ "${version%%.*}" =~ ^[0-9]+$ ]] && (( ${version%%.*} < 24 )) ;;
        *) return 1 ;;
    esac
}

_sriov_other_gpu_present() {
    local pf="$1" link
    for link in "$SRIOV_DRI_BYPATH"/pci-*-card; do
        [[ -L "$link" ]] || continue
        [[ "$link" == *"pci-$pf-card" ]] && continue
        return 0
    done
    return 1
}

# Containers that name the DRM nodes of any GPU other than the PF.
_sriov_lxc_other_gpu_cts() {
    local pf="$1" link bdf card render conf check
    local -a pairs=()
    for link in "$SRIOV_DRI_BYPATH"/pci-*-card; do
        [[ -L "$link" && "$link" != *"pci-$pf-card" ]] || continue
        bdf="${link##*/pci-}"; bdf="${bdf%-card}"
        card=$(_sriov_drm_node "$bdf" card)
        render=$(_sriov_drm_node "$bdf" render)
        pairs+=("${card:-__none__} ${render:-__none__}")
    done
    [[ ${#pairs[@]} -gt 0 ]] || return 0
    for conf in "$SRIOV_LXC_DIR"/*.conf; do
        [[ -f "$conf" ]] || continue
        for link in "${pairs[@]}"; do
            check=$(_sriov_lxc_rewrite check "$conf" "${link% *}" "${link#* }" "__none__" "__none__")
            if [[ "$check" == old=1* ]]; then
                basename "$conf" .conf
                break
            fi
        done
    done | sort -un | tr '\n' ' '
}

# ==========================================================
# Host writers
# ==========================================================

if ! declare -F pmx_write_file >/dev/null 2>&1; then
    pmx_journal_context() { :; }
    pmx_write_file() { cat > "$1"; }
    pmx_remove_file() { rm -f "$1"; }
    pmx_record_execution() { :; }
    pmx_apply_setting() { shift 2; "$@" >/dev/null 2>&1; }
fi

_sriov_state_set() {
    local key="$1" value="$2" tmp
    [[ -f "$SRIOV_STATE_FILE" ]] || return 1
    tmp=$(awk -v k="$key" -v v="$value" '
        BEGIN { done = 0 }
        index($0, k "=") == 1 { print k "=\"" v "\""; done = 1; next }
        { print }
        END { if (!done) print k "=\"" v "\"" }
    ' "$SRIOV_STATE_FILE") || return 1
    printf '%s\n' "$tmp" | pmx_write_file "$SRIOV_STATE_FILE"
}

_sriov_register_tool() {
    command -v jq >/dev/null 2>&1 || return 0
    [[ -f "$SRIOV_TOOLS_JSON" ]] || echo "{}" > "$SRIOV_TOOLS_JSON"
    jq --arg t "$SRIOV_TOOL_KEY" --argjson v "$1" '.[$t]=$v' "$SRIOV_TOOLS_JSON" > "$SRIOV_TOOLS_JSON.tmp" \
        && mv "$SRIOV_TOOLS_JSON.tmp" "$SRIOV_TOOLS_JSON"
}

_sriov_unit_content() {
    cat <<EOF
[Unit]
Description=ProxMenux Intel iGPU SR-IOV virtual functions
After=systemd-modules-load.service systemd-udevd.service
Before=pve-guests.service
ConditionPathExists=$SRIOV_STATE_FILE

[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=120
ExecStart=/bin/bash $SRIOV_BOOT_HELPER_PATH start

[Install]
WantedBy=multi-user.target
EOF
}

_sriov_refresh_boot() {
    local bootloader="$1"
    if [[ "$bootloader" == "grub" ]]; then
        pmx_record_execution "Regenerate GRUB configuration" "update-grub"
        update-grub >>"$SRIOV_LOG_FILE" 2>&1 || return 1
        if [[ -f /etc/kernel/proxmox-boot-uuids ]]; then
            pmx_record_execution "Refresh Proxmox boot configuration" "proxmox-boot-tool refresh"
            proxmox-boot-tool refresh >>"$SRIOV_LOG_FILE" 2>&1 || return 1
        fi
    else
        pmx_record_execution "Refresh Proxmox boot configuration" "proxmox-boot-tool refresh"
        proxmox-boot-tool refresh >>"$SRIOV_LOG_FILE" 2>&1 || return 1
    fi
    return 0
}

_sriov_add_tokens() {
    local bootloader="$1" tokens="$2" line
    [[ -n "$tokens" ]] || return 0
    if [[ "$bootloader" == "grub" ]]; then
        mkdir -p "$(dirname "$SRIOV_GRUB_DROPIN")"
        _sriov_grub_dropin_content "$tokens" | pmx_write_file "$SRIOV_GRUB_DROPIN" || return 1
    else
        line=$(head -1 "$SRIOV_KERNEL_CMDLINE")
        # shellcheck disable=SC2086
        _sriov_cmdline_add "$line" $tokens | pmx_write_file "$SRIOV_KERNEL_CMDLINE" || return 1
    fi
}

_sriov_remove_tokens() {
    local bootloader="$1" tokens="$2" line
    if [[ "$bootloader" == "grub" ]]; then
        pmx_remove_file "$SRIOV_GRUB_DROPIN"
    elif [[ -n "$tokens" && -f "$SRIOV_KERNEL_CMDLINE" ]]; then
        line=$(head -1 "$SRIOV_KERNEL_CMDLINE")
        # shellcheck disable=SC2086
        _sriov_cmdline_remove "$line" $tokens | pmx_write_file "$SRIOV_KERNEL_CMDLINE"
    fi
}

# With i915 the iGPU took the first DRM nodes because it probed before other
# GPU drivers; xe loads later unless it is in the initramfs.
_sriov_initramfs_available() {
    [[ -d "$(dirname "$SRIOV_INITRAMFS_MODULES")" ]] && command -v update-initramfs >/dev/null 2>&1
}

_sriov_initramfs_add_xe() {
    local content
    content=$(_sriov_initramfs_add_content "$SRIOV_INITRAMFS_MODULES") || return 1
    printf '%s\n' "$content" | pmx_write_file "$SRIOV_INITRAMFS_MODULES"
}

_sriov_initramfs_remove_xe() {
    local content
    grep -qxF "$SRIOV_INITRAMFS_MARK" "$SRIOV_INITRAMFS_MODULES" 2>/dev/null || return 0
    content=$(_sriov_initramfs_remove_content "$SRIOV_INITRAMFS_MODULES") || return 1
    printf '%s\n' "$content" | pmx_write_file "$SRIOV_INITRAMFS_MODULES"
}

_sriov_update_initramfs() {
    pmx_record_execution "Rebuild the initramfs of every installed kernel" "update-initramfs -u -k all"
    update-initramfs -u -k all >>"$SRIOV_LOG_FILE" 2>&1
}

# Puts the boot configuration back to its state before SR-IOV. On failure the
# files are restored so the host stays fully enabled and Disable can be retried.
_sriov_disable_boot_config() {
    local bootloader="$1" tokens="$2" initramfs_xe="$3" rebuilt=0
    _sriov_remove_tokens "$bootloader" "$tokens" || { _sriov_add_tokens "$bootloader" "$tokens"; return 1; }
    if [[ "$initramfs_xe" == "1" ]] && grep -qxF "$SRIOV_INITRAMFS_MARK" "$SRIOV_INITRAMFS_MODULES" 2>/dev/null; then
        if ! _sriov_initramfs_remove_xe; then
            _sriov_add_tokens "$bootloader" "$tokens"
            return 1
        fi
        if ! _sriov_update_initramfs; then
            _sriov_initramfs_add_xe
            _sriov_add_tokens "$bootloader" "$tokens"
            return 1
        fi
        rebuilt=1
    fi
    if ! _sriov_refresh_boot "$bootloader"; then
        _sriov_add_tokens "$bootloader" "$tokens"
        if (( rebuilt )); then
            _sriov_initramfs_add_xe
            _sriov_update_initramfs
        fi
        return 1
    fi
    return 0
}

# ==========================================================
# UI helpers
# ==========================================================

_sriov_title() {
    show_proxmenux_logo
    msg_title "$(translate "Intel iGPU SR-IOV (virtual GPUs)")"
}

# dialog shows a line break only for "\n": real newlines become spaces.
_sriov_dialog_text() { printf '%s' "${1//$'\n'/\\n}"; }
_sriov_msg() { hybrid_msgbox "$1" "$(_sriov_dialog_text "$2")" "${3:-14}" "${4:-74}"; }
_sriov_yesno() { hybrid_yesno "$1" "$(_sriov_dialog_text "$2")" "${3:-14}" "${4:-74}"; }

_sriov_pause() {
    is_web_mode && return 0
    echo
    msg_success "$(translate "Press Enter to continue...")"
    read -r
}

_sriov_offer_reboot() {
    if [[ "${SRIOV_NO_REBOOT_PROMPT:-0}" == "1" ]]; then
        pmx_mark_reboot_required "Intel iGPU SR-IOV"
        return 0
    fi
    pmx_offer_reboot "Intel iGPU SR-IOV"
}

# ==========================================================
# Support and conflicts
# ==========================================================

SRIOV_PF="$SRIOV_DEFAULT_PF"
SRIOV_DEVICE_ID=""
SRIOV_PLATFORM=""
SRIOV_UNSUPPORTED=""

# Removes the status that Disable leaves for its pending reboot once that
# reboot has happened.
_sriov_drop_stale_status() {
    local updated booted
    [[ -f "$SRIOV_STATUS_FILE" ]] || return 0
    _sriov_state_exists && return 0
    updated=$(grep -oE '"updated": *"[^"]+"' "$SRIOV_STATUS_FILE" 2>/dev/null | head -1 | cut -d'"' -f4)
    updated=$(date -d "${updated:-invalid}" +%s 2>/dev/null) \
        || updated=$(stat -c %Y "$SRIOV_STATUS_FILE" 2>/dev/null) || return 0
    booted=$(awk '$1 == "btime" {print $2; exit}' "$SRIOV_PROC_STAT" 2>/dev/null)
    [[ "$updated" =~ ^[0-9]+$ && "$booted" =~ ^[0-9]+$ ]] || return 0
    (( updated <= booted )) && rm -f "$SRIOV_STATUS_FILE"
    return 0
}

_sriov_detect() {
    _sriov_drop_stale_status
    SRIOV_UNSUPPORTED=""
    SRIOV_DEVICE_ID=$(_sriov_device_id "$SRIOV_PF" 2>/dev/null)
    SRIOV_PLATFORM=$(_sriov_platform_name "$SRIOV_DEVICE_ID")
    if [[ "$(uname -m)" != "x86_64" ]]; then
        SRIOV_UNSUPPORTED="$(translate "SR-IOV of the Intel iGPU is only available on x86_64 hosts.")"
    elif ! command -v pveversion >/dev/null 2>&1 || ! command -v qm >/dev/null 2>&1; then
        SRIOV_UNSUPPORTED="$(translate "SR-IOV of the Intel iGPU is only available on Proxmox VE hosts.")"
    elif ! _sriov_is_intel_display "$SRIOV_PF"; then
        SRIOV_UNSUPPORTED="$(translate "No Intel integrated GPU was found at 0000:00:02.0.")"
    elif (( $(_sriov_total_vfs "$SRIOV_PF") == 0 )); then
        SRIOV_UNSUPPORTED="$(translate "This Intel GPU does not offer SR-IOV.")"
    elif [[ -z "$SRIOV_PLATFORM" ]]; then
        SRIOV_UNSUPPORTED="$(translate "The xe driver of the kernel does not support SR-IOV on this GPU model.")"
    elif ! _sriov_kernel_at_least "$(_sriov_running_kernel)"; then
        # shellcheck disable=SC2059
        SRIOV_UNSUPPORTED="$(printf "$(translate "The running kernel %s is too old: SR-IOV of the Intel iGPU with the xe driver needs kernel %s or newer. Update Proxmox VE and reboot into the new kernel.")" \
            "$(_sriov_running_kernel)" "$SRIOV_MIN_KERNEL")"
    elif ! _sriov_xe_has_vfs; then
        SRIOV_UNSUPPORTED="$(translate "The running kernel has no xe driver with SR-IOV support. Update Proxmox VE to a newer kernel.")"
    fi
}

# Signs of an SR-IOV setup made by hand, which ProxMenux does not manage.
_sriov_manual_setup() {
    local cmdline file
    cmdline="$(cat "$SRIOV_CMDLINE_FILE" 2>/dev/null) $(_sriov_configured_cmdline "$(_sriov_detect_bootloader)")"
    if dpkg-query -W -f='${Status}' i915-sriov-dkms 2>/dev/null | grep -q "install ok installed"; then
        echo "i915-sriov-dkms"
    fi
    if command -v dkms >/dev/null 2>&1 && dkms status 2>/dev/null | grep -qi 'sriov'; then
        echo "dkms: $(dkms status 2>/dev/null | grep -i sriov | head -1)"
    fi
    for file in /etc/sysfs.conf /etc/sysfs.d/*.conf; do
        [[ -f "$file" ]] && grep -qE '00:02\.0/sriov_numvfs' "$file" && echo "$file"
    done
    grep -oE '(i915|xe)\.max_vfs=[^ ]*' <<< "$cmdline" | sort -u
    for file in /etc/modprobe.d/*.conf; do
        [[ -f "$file" ]] || continue
        grep -qE '^[[:space:]]*options[[:space:]]+(i915|xe)[[:space:]].*(max_vfs|force_probe)' "$file" && echo "$file"
    done
    grep -oE '(i915|xe)\.force_probe=[^ ]*' <<< "$cmdline" | sort -u | while read -r file; do
        [[ "$file" == "xe.force_probe=$SRIOV_DEVICE_ID" || "$file" == "i915.force_probe=!$SRIOV_DEVICE_ID" ]] || echo "$file"
    done
    if (( $(_sriov_active_vfs "$SRIOV_PF") > 0 )); then
        echo "sriov_numvfs=$(_sriov_active_vfs "$SRIOV_PF")"
    fi
}

# Host settings that hand the iGPU to VMs whole (VM mode).
_sriov_vm_mode_settings() {
    local file cmdline
    [[ "$(_sriov_pf_driver "$SRIOV_PF")" == "vfio-pci" ]] && echo "$(translate "The iGPU is bound to vfio-pci")"
    for file in /etc/modprobe.d/*.conf; do
        [[ -f "$file" ]] || continue
        grep -qiE "^[[:space:]]*options[[:space:]]+vfio[-_]pci[[:space:]].*ids=[^ ]*8086:${SRIOV_DEVICE_ID}" "$file" \
            && echo "vfio-pci ids: $file"
        grep -qE '^[[:space:]]*blacklist[[:space:]]+(i915|xe)([[:space:]]|$)' "$file" && echo "blacklist: $file"
    done
    grep -qx "$SRIOV_PF" /etc/proxmenux/vfio-bind.bdfs 2>/dev/null && echo "/etc/proxmenux/vfio-bind.bdfs"
    cmdline="$(cat "$SRIOV_CMDLINE_FILE" 2>/dev/null) $(_sriov_configured_cmdline "$(_sriov_detect_bootloader)")"
    grep -oE 'module_blacklist=[^ ]*' <<< "$cmdline" | grep -E '(=|,)(i915|xe)(,|$)' | sort -u
}

# ==========================================================
# Status screen
# ==========================================================

_sriov_state_text() {
    local health="$1" pf="$2" active total configured
    active=$(_sriov_active_vfs "$pf")
    total=$(_sriov_total_vfs "$pf")
    configured=$(_sriov_state_get VFS 2>/dev/null)
    case "$health" in
        not_configured) translate "Not configured" ;;
        pending_reboot) translate "Configured, reboot pending" ;;
        inactive_driver) translate "Inactive: the iGPU is not on the xe driver" ;;
        vf_failed)
            # shellcheck disable=SC2059
            printf "$(translate "Error: the virtual GPUs could not be created. See the log: %s")" \
                "journalctl -b -u $SRIOV_UNIT_NAME"
            ;;
        active)
            # shellcheck disable=SC2059
            printf "$(translate "Active: %s of %s virtual GPUs")" "$active" "$total"
            if [[ -n "$configured" && "$configured" != "$active" ]]; then
                # shellcheck disable=SC2059
                printf " (%s)" "$(printf "$(translate "%s at the next boot")" "$configured")"
            fi
            ;;
    esac
}

_sriov_status_text() {
    # With "color", labels go bold and the state is coloured for dialog.
    local color="${1:-}" health platform_line name state state_color width label
    health=$(_sriov_health)
    if [[ -n "$SRIOV_PLATFORM" ]]; then
        platform_line="$SRIOV_PLATFORM · $(translate "SR-IOV supported")"
        _sriov_platform_verified "$SRIOV_DEVICE_ID" && platform_line+=" · $(translate "verified")"
    else
        platform_line="$(translate "not supported")"
    fi
    name=$(_sriov_gpu_name "$SRIOV_PF" | sed -E 's/^Intel Corporation //; s/ \(rev [0-9a-fA-F]+\)$//')
    state=$(_sriov_state_text "$health" "$SRIOV_PF")
    case "$health" in
        active) state_color='\Z2' ;;
        pending_reboot) state_color='\Z3' ;;
        inactive_driver|vf_failed) state_color='\Z1' ;;
        *) state_color='' ;;
    esac
    local -a labels=("$(translate "GPU")" "$(translate "Device")" "$(translate "Platform")"
                     "$(translate "Kernel")" "$(translate "Driver of the iGPU")" "$(translate "State")")
    local -a values=("$name" "${SRIOV_PF}  (8086:${SRIOV_DEVICE_ID:-?})" "$platform_line"
                     "$(uname -r)" "$(_sriov_pf_driver "$SRIOV_PF")" "$state")
    width=0
    for label in "${labels[@]}"; do (( ${#label} + 1 > width )) && width=$(( ${#label} + 1 )); done
    local i padded
    for i in "${!labels[@]}"; do
        padded=$(printf '%-*s' "$width" "${labels[$i]}:")
        if [[ -n "$color" ]]; then
            if (( i == 5 )) && [[ -n "$state_color" ]]; then
                printf '\\Zb%s\\Zn  \\Zb%s%s\\Zn\n' "$padded" "$state_color" "${values[$i]}"
            else
                printf '\\Zb%s\\Zn  %s\n' "$padded" "${values[$i]}"
            fi
        else
            printf '%s  %s\n' "$padded" "${values[$i]}"
        fi
    done
    printf '\n%s\n' "$(translate "A VM that uses the whole iGPU disables all virtual GPUs.")"
}

_sriov_action_status() {
    _sriov_title
    _sriov_status_text | while IFS= read -r line; do echo "  $line"; done
    if _sriov_state_exists; then
        _sriov_write_status
    fi
    echo
    if [[ -z "${SRIOV_MENU_LOOP:-}" ]]; then
        _sriov_pause
    fi
}

# ==========================================================
# Enable
# ==========================================================

_sriov_impact_text() {
    local card render conf ctid os note running lines=""
    card=$(_sriov_drm_node "$SRIOV_PF" card)
    render=$(_sriov_drm_node "$SRIOV_PF" render)
    for conf in "$SRIOV_LXC_DIR"/*.conf; do
        [[ -f "$conf" ]] || continue
        _sriov_lxc_uses_nodes "$conf" "${card:-__none__}" "${render:-__none__}" || continue
        ctid=$(basename "$conf" .conf)
        running="$(translate "stopped")"
        _sriov_ct_running "$ctid" && running="$(translate "running")"
        if _sriov_is_oci_ct "$ctid"; then
            note="OCI"
        else
            os=$(_sriov_ct_os_note "$ctid")
            note="$os"
            if [[ "$os" == "?" ]]; then
                note="$(translate "system not checked")"
            elif _sriov_os_old_vaapi "$os"; then
                note="$os - $(translate "its VA-API drivers do not work with xe")"
            fi
        fi
        lines+="  CT $ctid ($(_sriov_ct_name "$ctid"), $running): $note\n"
    done
    if [[ -n "$lines" ]]; then
        printf '%s\n%b\n' "$(translate "Containers that use the iGPU:")" "$lines"
        printf '%s\n\n' "$(translate "Under xe, VA-API inside a container needs libva 2.20 and Intel iHD 24 or newer (Debian 13, Ubuntu 24.04 or later), or an application that ships its own drivers. Older systems lose hardware transcoding.")"
    else
        printf '%s\n\n' "$(translate "No container uses the iGPU.")"
    fi
    if _sriov_other_gpu_present "$SRIOV_PF"; then
        printf '%s\n\n' "$(translate "Another GPU is installed. With xe the DRM node numbers can change after the reboot. Run Fix LXC GPU mappings afterwards so containers keep the right GPU.")"
    fi
    printf '%s\n' "$(translate "The iGPU keeps working on the host and can still be shared with containers.")"
}

_sriov_action_enable() {
    local manual vm_mode vms total vfs bootloader configured token added="" preexisting="" required
    local desired card render cts conf ctid sb summary other_cts initramfs_xe next_kernel

    _sriov_title
    if [[ -n "$SRIOV_UNSUPPORTED" ]]; then
        _sriov_msg "$(translate "Not supported")" "\n$SRIOV_UNSUPPORTED"
        return 1
    fi
    if _sriov_state_exists; then
        _sriov_msg "$(translate "Intel iGPU SR-IOV")" "\n$(translate "SR-IOV is already enabled on this host.")"
        return 0
    fi

    manual=$(_sriov_manual_setup)
    if [[ -n "$manual" ]]; then
        _sriov_msg "$(translate "Manual SR-IOV setup detected")" \
            "\n$(translate "This host already has an SR-IOV setup that ProxMenux did not make. ProxMenux does not change it.")\n\n$manual" 18 78
        return 1
    fi

    vm_mode=$(_sriov_vm_mode_settings)
    vms=$(_sriov_vms_with_whole_igpu "$SRIOV_PF" | tr '\n' ' ')
    if [[ -n "$vm_mode" || -n "$vms" ]]; then
        local text
        text="\n$(translate "The iGPU is set up to be passed whole to a VM. SR-IOV needs the iGPU on the host.")\n\n"
        [[ -n "$vm_mode" ]] && text+="$vm_mode\n"
        [[ -n "$vms" ]] && text+="$(translate "VMs with the whole iGPU:") $vms\n"
        if is_web_mode; then
            _sriov_msg "$(translate "iGPU in VM mode")" \
                "${text}\n$(translate "Switch the iGPU to LXC mode first with Switch Mode on the GPU, then enable SR-IOV.")" 18 78
        elif _sriov_yesno "$(translate "iGPU in VM mode")" \
                "${text}\n$(translate "Open Switch GPU Mode now to return the iGPU to the host?")" 18 78; then
            bash "$SRIOV_SCRIPTS_DIR/gpu_tpu/switch_gpu_mode.sh"
        fi
        return 1
    fi

    _sriov_yesno "$(translate "Before enabling SR-IOV")" "\n$(_sriov_impact_text)\n\n$(translate "Continue?")" 24 84 || return 0

    total=$(_sriov_total_vfs "$SRIOV_PF")
    vfs="${SRIOV_VFS:-}"
    if [[ -z "$vfs" ]]; then
        # shellcheck disable=SC2059
        vfs=$(hybrid_inputbox "$(translate "Virtual GPUs")" \
            "$(printf "$(translate "Number of virtual GPUs to create (1-%s). Fewer virtual GPUs leave more resources to each one.")" "$total")" \
            11 74 "2") || return 0
    fi
    if [[ ! "$vfs" =~ ^[1-9][0-9]*$ ]] || (( vfs > total )); then
        _sriov_msg "$(translate "Invalid value")" "\n$(printf "$(translate "Enter a number from 1 to %s.")" "$total")"
        return 1
    fi

    bootloader=$(_sriov_detect_bootloader)
    configured=" $(_sriov_configured_cmdline "$bootloader") "
    required="xe.force_probe=$SRIOV_DEVICE_ID i915.force_probe=!$SRIOV_DEVICE_ID"
    desired="$required"
    if ! _sriov_iommu_active; then
        desired="intel_iommu=on iommu=pt $desired"
    fi
    for token in $desired; do
        if [[ "$configured" == *" $token "* ]]; then
            preexisting="${preexisting:+$preexisting }$token"
        else
            added="${added:+$added }$token"
        fi
    done
    card=$(_sriov_drm_node "$SRIOV_PF" card)
    render=$(_sriov_drm_node "$SRIOV_PF" render)
    cts=""
    for conf in "$SRIOV_LXC_DIR"/*.conf; do
        [[ -f "$conf" ]] || continue
        ctid=$(basename "$conf" .conf)
        [[ -n "$card$render" ]] && _sriov_lxc_uses_nodes "$conf" "${card:-__none__}" "${render:-__none__}" \
            && cts="${cts:+$cts }$ctid"
    done
    other_cts=$(_sriov_lxc_other_gpu_cts "$SRIOV_PF")
    initramfs_xe=0
    if _sriov_initramfs_available && ! _sriov_initramfs_has_xe "$SRIOV_INITRAMFS_MODULES"; then
        initramfs_xe=1
    fi
    next_kernel=$(_sriov_next_boot_kernel)

    sb="$(translate "disabled")"
    if command -v mokutil >/dev/null 2>&1 && mokutil --sb-state 2>/dev/null | grep -qi 'enabled'; then
        sb="$(translate "enabled (no extra module is needed)")"
    fi
    summary="\n$(translate "GPU"): $(_sriov_gpu_name "$SRIOV_PF")\n"
    summary+="$(translate "Platform"): $SRIOV_PLATFORM\n"
    summary+="$(translate "Virtual GPUs"): $vfs\n"
    summary+="$(translate "Bootloader"): $bootloader\n"
    summary+="$(translate "Kernel parameters to add"): ${added:-$(translate "none")}\n"
    summary+="Secure Boot: $sb\n"
    if ! _sriov_iommu_active; then
        summary+="\n$(translate "IOMMU is not active: VT-d must also be enabled in the BIOS/UEFI.")\n"
    fi
    if (( initramfs_xe )); then
        summary+="\n$(translate "The xe driver is added to the initramfs so it loads early and the iGPU keeps its DRM node numbers.")\n"
    fi
    if [[ -n "$next_kernel" ]] && ! _sriov_kernel_at_least "$next_kernel"; then
        # shellcheck disable=SC2059
        summary+="\n$(printf "$(translate "Warning: the kernel that boots next (%s) is older than %s and cannot create virtual GPUs. Unpin it or install a newer kernel before rebooting.")" "$next_kernel" "$SRIOV_MIN_KERNEL")\n"
    fi
    summary+="\n$(translate "After the reboot the xe driver takes over the iGPU and a boot service creates the virtual GPUs before the guests start.")\n"
    summary+="\n$(translate "Apply these changes?")"
    _sriov_yesno "$(translate "Summary")" "$summary" 22 80 || return 0

    _sriov_title
    pmx_journal_context "intel_igpu_sriov_enable" "1.0"

    msg_info "$(translate "Adding kernel parameters...")"
    if ! _sriov_add_tokens "$bootloader" "$added"; then
        msg_error "$(translate "Could not write the kernel parameters.")"
        return 1
    fi
    if (( initramfs_xe )); then
        if ! _sriov_initramfs_add_xe || ! _sriov_update_initramfs; then
            _sriov_enable_rollback "$bootloader" "$added" 1
            msg_error "$(translate "Updating the boot configuration failed. Nothing was changed.") $SRIOV_LOG_FILE"
            return 1
        fi
    fi
    if ! _sriov_refresh_boot "$bootloader"; then
        _sriov_enable_rollback "$bootloader" "$added" "$initramfs_xe"
        msg_error "$(translate "Updating the boot configuration failed. Nothing was changed.") $SRIOV_LOG_FILE"
        return 1
    fi
    msg_ok "$(translate "Kernel parameters added")"

    msg_info "$(translate "Saving the SR-IOV configuration...")"
    pmx_write_file "$SRIOV_STATE_FILE" <<EOF
# ProxMenux Intel iGPU SR-IOV (intel_igpu_sriov.sh)
PF=$SRIOV_PF
DEVICE_ID=$SRIOV_DEVICE_ID
VFS=$vfs
TOKENS="$added"
PREEXISTING_TOKENS="$preexisting"
REQUIRED_TOKENS="$required"
BOOTLOADER=$bootloader
IGPU_CARD_BEFORE=$card
IGPU_RENDER_BEFORE=$render
LXC_IGPU_CTS="$cts"
LXC_FIXED_CTS=""
LXC_OTHER_GPU_CTS="${other_cts% }"
INITRAMFS_XE=$initramfs_xe
ENABLED_AT=$(date -Iseconds)
EOF
    chmod 644 "$SRIOV_STATE_FILE" 2>/dev/null
    msg_ok "$(translate "SR-IOV configuration saved")"

    msg_info "$(translate "Installing the boot service...")"
    _sriov_unit_content | pmx_write_file "$SRIOV_UNIT_FILE"
    systemctl daemon-reload >>"$SRIOV_LOG_FILE" 2>&1
    pmx_apply_setting "$SRIOV_UNIT_NAME" "systemctl is-enabled $SRIOV_UNIT_NAME" \
        systemctl enable "$SRIOV_UNIT_NAME"
    msg_ok "$(translate "Boot service installed")"

    _sriov_write_status "pending_reboot"
    _sriov_register_tool true
    msg_success "$(translate "SR-IOV is configured. The virtual GPUs are created after the reboot.")"
    if [[ -n "$cts" ]] && _sriov_other_gpu_present "$SRIOV_PF"; then
        msg_warn "$(translate "After the reboot run Fix LXC GPU mappings to check the containers that use the iGPU.")"
    fi
    if [[ -n "$next_kernel" ]] && ! _sriov_kernel_at_least "$next_kernel"; then
        # shellcheck disable=SC2059
        msg_warn "$(printf "$(translate "Warning: the kernel that boots next (%s) is older than %s and cannot create virtual GPUs. Unpin it or install a newer kernel before rebooting.")" "$next_kernel" "$SRIOV_MIN_KERNEL")"
    fi
    echo
    _sriov_offer_reboot
}

# Undoes a partial enable: kernel parameters, the initramfs line and the boot
# configuration built from them.
_sriov_enable_rollback() {
    local bootloader="$1" added="$2" initramfs_xe="$3"
    _sriov_remove_tokens "$bootloader" "$added"
    if [[ "$initramfs_xe" == "1" ]]; then
        _sriov_initramfs_remove_xe
        _sriov_update_initramfs
    fi
    _sriov_refresh_boot "$bootloader"
}

# ==========================================================
# Number of virtual functions
# ==========================================================

_sriov_action_set_vfs() {
    local total current vfs vf idx vmid blocked="" busy="" health
    _sriov_title
    if ! _sriov_state_exists "$SRIOV_PF"; then
        _sriov_msg "$(translate "Intel iGPU SR-IOV")" "\n$(translate "SR-IOV is not enabled on this host.")"
        return 1
    fi
    total=$(_sriov_total_vfs "$SRIOV_PF")
    current=$(_sriov_state_get VFS)
    vfs="${SRIOV_VFS:-}"
    if [[ -z "$vfs" ]]; then
        # shellcheck disable=SC2059
        vfs=$(hybrid_inputbox "$(translate "Virtual GPUs")" \
            "$(printf "$(translate "Number of virtual GPUs to create (1-%s). Fewer virtual GPUs leave more resources to each one.")" "$total")" \
            11 74 "$current") || return 0
    fi
    if [[ ! "$vfs" =~ ^[1-9][0-9]*$ ]] || (( vfs > total )); then
        _sriov_msg "$(translate "Invalid value")" "\n$(printf "$(translate "Enter a number from 1 to %s.")" "$total")"
        return 1
    fi

    for (( idx = vfs + 1; idx <= total; idx++ )); do
        vf="0000:00:02.$idx"
        for vmid in $(_sriov_vms_with_device "$vf"); do
            blocked+="  $vf: VM $vmid ($(_sriov_vm_name "$vmid"))\n"
        done
    done
    if [[ -n "$blocked" ]]; then
        _sriov_msg "$(translate "Virtual GPUs in use")" \
            "\n$(translate "These virtual GPUs are assigned to VMs and would no longer exist. Unassign them first:")\n\n$blocked" 16 78
        return 1
    fi

    pmx_journal_context "intel_igpu_sriov_set_vfs" "1.0"
    _sriov_state_set VFS "$vfs"
    health=$(_sriov_health)
    if [[ "$health" != "active" && "$health" != "vf_failed" ]]; then
        _sriov_write_status
        msg_ok "$(translate "Saved. The new number applies at the next boot.")"
        _sriov_pause
        return 0
    fi
    while read -r vf; do
        [[ -n "$vf" ]] || continue
        for vmid in $(_sriov_vms_with_device "$vf"); do
            _sriov_vm_uses_device_now "$vmid" "$vf" && busy+=" $vmid"
        done
    done < <(_sriov_list_vfs "$SRIOV_PF")
    if [[ -n "$busy" ]]; then
        _sriov_write_status
        msg_ok "$(translate "Saved. Running VMs use virtual GPUs, so the new number applies at the next boot.")"
        _sriov_pause
        return 0
    fi
    msg_info "$(translate "Creating the virtual GPUs...")"
    pmx_record_execution "Set Intel iGPU virtual functions" "echo $vfs > $SRIOV_PCI_SYSFS/$SRIOV_PF/sriov_numvfs"
    if _sriov_apply_vfs "$SRIOV_PF" "$vfs" 2>>"$SRIOV_LOG_FILE"; then
        msg_ok "$(printf "$(translate "%s virtual GPUs active")" "$(_sriov_active_vfs "$SRIOV_PF")")"
    else
        msg_error "$(translate "The virtual GPUs could not be created now. The new number applies at the next boot.")"
    fi
    _sriov_write_status
    _sriov_pause
}

# ==========================================================
# Assign / unassign
# ==========================================================

_sriov_vf_user_label() {
    local vf="$1" vmid label="" state
    for vmid in $(_sriov_vms_with_device "$vf"); do
        state="$(translate "stopped")"
        _sriov_vm_running "$vmid" && state="$(translate "running")"
        label+="${label:+, }VM $vmid ($(_sriov_vm_name "$vmid")) $state"
    done
    printf '%s\n' "${label:-$(translate "Free")}"
}

_sriov_require_active() {
    if ! _sriov_state_exists "$SRIOV_PF"; then
        _sriov_msg "$(translate "Intel iGPU SR-IOV")" "\n$(translate "SR-IOV is not enabled on this host.")"
        return 1
    fi
    if [[ "$(_sriov_health)" != "active" || -z "$(_sriov_list_vfs "$SRIOV_PF")" ]]; then
        _sriov_msg "$(translate "Intel iGPU SR-IOV")" \
            "\n$(translate "The virtual GPUs are not active. Reboot the host after enabling SR-IOV, then try again.")"
        return 1
    fi
}

_sriov_guest_notes() {
    printf '%s\n\n' "$(translate "Linux VM: it needs a kernel whose xe driver supports virtual functions (tested with 7.0). Create this file in the VM and reboot it:")"
    printf '  /etc/modprobe.d/xe-sriov.conf\n'
    printf '    options xe force_probe=%s\n' "$SRIOV_DEVICE_ID"
    printf '    options i915 force_probe=!%s\n\n' "$SRIOV_DEVICE_ID"
    printf '%s\n' "$(translate "Windows VM (not tested): install the Intel graphics driver and connect with Remote Desktop. A virtual GPU has no display output.")"
}

_sriov_action_assign() {
    local vf="${SRIOV_VF:-}" vmid="${SRIOV_VMID:-}" items=() users machine pcie="" idx value text
    _sriov_title
    _sriov_require_active || return 1

    if [[ -z "$vf" ]]; then
        while read -r value; do
            [[ -n "$value" ]] && items+=("$value" "$(_sriov_vf_user_label "$value")")
        done < <(_sriov_list_vfs "$SRIOV_PF")
        vf=$(hybrid_menu "$(translate "Assign a virtual GPU")" "$(translate "Select the virtual GPU:")" 18 78 8 "${items[@]}") || return 0
        [[ -n "$vf" ]] || return 0
    fi
    if ! _sriov_valid_vf "$vf" || ! _sriov_list_vfs "$SRIOV_PF" | grep -qx "$vf"; then
        _sriov_msg "$(translate "Invalid value")" "\n$(translate "That virtual GPU does not exist on this host.") $vf"
        return 1
    fi

    if [[ -z "$vmid" ]]; then
        items=()
        while read -r value; do
            local state="$(translate "stopped")"
            _sriov_vm_running "$value" && state="$(translate "running")"
            items+=("$value" "$(_sriov_vm_name "$value") ($state)")
        done < <(_sriov_vm_list)
        if [[ ${#items[@]} -eq 0 ]]; then
            _sriov_msg "$(translate "Assign a virtual GPU")" "\n$(translate "There are no VMs on this node.")"
            return 1
        fi
        vmid=$(hybrid_menu "$(translate "Assign a virtual GPU")" "$(translate "Select the VM:")" 20 78 10 "${items[@]}") || return 0
        [[ -n "$vmid" ]] || return 0
    fi
    if ! _sriov_valid_vmid "$vmid" || [[ ! -f "$SRIOV_QEMU_DIR/$vmid.conf" ]]; then
        _sriov_msg "$(translate "Invalid value")" "\n$(translate "That VM does not exist on this node.") $vmid"
        return 1
    fi

    users=$(_sriov_vms_with_device "$vf" | tr '\n' ' ')
    if [[ " $users " == *" $vmid "* ]]; then
        _sriov_msg "$(translate "Assign a virtual GPU")" "\n$(translate "This virtual GPU is already assigned to that VM.")"
        return 0
    fi
    if [[ -n "${users// /}" ]]; then
        _sriov_msg "$(translate "Virtual GPU in use")" "\n$(translate "This virtual GPU is already assigned to another VM:") $users"
        return 1
    fi
    if [[ " $(_sriov_vms_with_whole_igpu "$SRIOV_PF" | tr '\n' ' ') " == *" $vmid "* ]]; then
        _sriov_msg "$(translate "iGPU in VM mode")" "\n$(translate "This VM has the whole iGPU. Remove it from the VM before assigning a virtual GPU.")"
        return 1
    fi

    machine=$(awk -F': ' '/^\[/ { exit } /^machine:/ { print $2; exit }' "$SRIOV_QEMU_DIR/$vmid.conf")
    if [[ "$machine" == *q35* ]]; then
        pcie=",pcie=1"
    else
        _sriov_yesno "$(translate "Machine type i440fx")" \
            "\n$(translate "This VM uses the i440fx machine type. Virtual GPUs work best with q35. Assign it anyway?")" 12 74 || return 0
    fi

    idx=$(_pci_next_hostpci_index "$vmid" 2>/dev/null)
    if [[ ! "$idx" =~ ^[0-9]+$ ]]; then
        idx=0
        while grep -q "^hostpci${idx}:" "$SRIOV_QEMU_DIR/$vmid.conf"; do idx=$((idx + 1)); done
    fi
    value="${vf}${pcie}"
    text="\n$(translate "Virtual GPU"): $vf\nVM: $vmid ($(_sriov_vm_name "$vmid"))\n\nqm set $vmid -hostpci$idx $value\n"
    if _sriov_vm_running "$vmid"; then
        text+="\n$(translate "The VM is running: the virtual GPU is added at its next start.")\n"
    fi
    _sriov_yesno "$(translate "Assign a virtual GPU")" "$text\n$(translate "Apply?")" 16 78 || return 0

    pmx_journal_context "intel_igpu_sriov_assign" "1.0"
    pmx_record_execution "Assign Intel iGPU virtual function to VM $vmid" "qm set $vmid -hostpci$idx $value"
    if ! qm set "$vmid" "-hostpci$idx" "$value" >>"$SRIOV_LOG_FILE" 2>&1; then
        msg_error "$(translate "qm set failed.") $SRIOV_LOG_FILE"
        return 1
    fi
    msg_ok "$(translate "Virtual GPU assigned") ($vf -> VM $vmid)"
    _sriov_msg "$(translate "Virtual GPU assigned")" "\n$(_sriov_guest_notes)" 20 80
}

_sriov_action_unassign() {
    local vf="${SRIOV_VF:-}" vmid="${SRIOV_VMID:-}" items=() value idx label vms
    _sriov_title
    if ! _sriov_state_exists "$SRIOV_PF"; then
        _sriov_msg "$(translate "Intel iGPU SR-IOV")" "\n$(translate "SR-IOV is not enabled on this host.")"
        return 1
    fi
    if [[ -z "$vf" ]]; then
        for (( idx = 1; idx <= $(_sriov_total_vfs "$SRIOV_PF"); idx++ )); do
            value="0000:00:02.$idx"
            [[ -n "$(_sriov_vms_with_device "$value")" ]] || continue
            items+=("$value" "$(_sriov_vf_user_label "$value")")
        done
        if [[ ${#items[@]} -eq 0 ]]; then
            _sriov_msg "$(translate "Unassign a virtual GPU")" "\n$(translate "No virtual GPU is assigned to a VM.")"
            return 0
        fi
        vf=$(hybrid_menu "$(translate "Unassign a virtual GPU")" "$(translate "Select the virtual GPU:")" 18 78 8 "${items[@]}") || return 0
        [[ -n "$vf" ]] || return 0
    fi
    _sriov_valid_vf "$vf" || { _sriov_msg "$(translate "Invalid value")" "\n$vf"; return 1; }

    vms=$(_sriov_vms_with_device "$vf")
    if [[ -n "$vmid" ]]; then
        _sriov_valid_vmid "$vmid" && grep -qx "$vmid" <<< "$vms" \
            || { _sriov_msg "$(translate "Invalid value")" "\n$(translate "That VM does not have this virtual GPU.")"; return 1; }
    elif [[ $(grep -c . <<< "$vms") -gt 1 ]]; then
        items=()
        while read -r value; do items+=("$value" "$(_sriov_vm_name "$value")"); done <<< "$vms"
        vmid=$(hybrid_menu "$(translate "Unassign a virtual GPU")" "$(translate "Select the VM:")" 16 70 6 "${items[@]}") || return 0
    else
        vmid="$vms"
    fi
    [[ -n "$vmid" ]] || return 0

    idx=$(_sriov_vm_hostpci_index "$vmid" "$vf") || {
        _sriov_msg "$(translate "Unassign a virtual GPU")" \
            "\n$(translate "The entry of this VM also carries other devices. Edit it in the VM hardware settings.")"
        return 1
    }
    label="VM $vmid ($(_sriov_vm_name "$vmid")): hostpci$idx $vf"
    _sriov_yesno "$(translate "Unassign a virtual GPU")" "\n$label\n\n$(translate "Remove this virtual GPU from the VM?")" 12 74 || return 0

    pmx_journal_context "intel_igpu_sriov_unassign" "1.0"
    pmx_record_execution "Remove Intel iGPU virtual function from VM $vmid" "qm set $vmid --delete hostpci$idx"
    if ! qm set "$vmid" --delete "hostpci$idx" >>"$SRIOV_LOG_FILE" 2>&1; then
        msg_error "$(translate "qm set failed.") $SRIOV_LOG_FILE"
        return 1
    fi
    msg_ok "$(translate "Virtual GPU removed from the VM") ($label)"
    _sriov_vm_running "$vmid" && msg_info2 "$(translate "The VM is running: the change applies when it stops.")"
    _sriov_pause
}

# ==========================================================
# LXC node mappings
# ==========================================================

# Adds the containers in SRIOV_FIXED_NOW to LXC_FIXED_CTS of the state file.
_sriov_record_fixed_cts() {
    local fixed
    [[ ${#SRIOV_FIXED_NOW[@]} -gt 0 ]] || return 0
    fixed=$(_sriov_state_get LXC_FIXED_CTS)
    # shellcheck disable=SC2086
    fixed=$(printf '%s\n' $fixed "${SRIOV_FIXED_NOW[@]}" | sort -un | tr '\n' ' ')
    _sriov_state_set LXC_FIXED_CTS "${fixed% }"
}

# Plans and, on confirmation, rewrites the DRM nodes of the given containers.
# The rewritten CT ids are left in SRIOV_FIXED_NOW and, outside reverse mode,
# recorded in LXC_FIXED_CTS.
SRIOV_FIXED_NOW=()
_sriov_fix_nodes() {
    local old_card="$1" old_render="$2" new_card="$3" new_render="$4" mode="$5"
    shift 5
    local ctid conf check before after text="" oci="" review="" renamed="" changed=() running_cts=()
    SRIOV_FIXED_NOW=()
    for ctid in "$@"; do
        conf="$SRIOV_LXC_DIR/$ctid.conf"
        [[ -f "$conf" ]] || continue
        check=$(_sriov_lxc_rewrite check "$conf" "$old_card" "$old_render" "$new_card" "$new_render")
        [[ "$check" == old=1* ]] || continue
        if _sriov_is_oci_ct "$ctid"; then
            oci+=" $ctid"
            continue
        fi
        if [[ "$check" == *new=1 ]]; then
            review+=" $ctid"
            continue
        fi
        text+="CT $ctid ($(_sriov_ct_name "$ctid")):\n"
        while IFS=$'\t' read -r before after; do
            text+="  - $before\n  + $after\n"
            [[ "$before" =~ ^dev[0-9]+: && " $renamed " != *" $ctid "* ]] && renamed+=" $ctid"
        done < <(_sriov_lxc_rewrite plan "$conf" "$old_card" "$old_render" "$new_card" "$new_render")
        changed+=("$ctid")
    done

    local notes="" renamed_note=""
    [[ -n "$oci" ]] && notes+="\n$(translate "Containers created from an OCI image are not edited; change their GPU in OCI manager Apps:")$oci\n"
    [[ -n "$review" ]] && notes+="\n$(translate "These containers already use the new node numbers too and need a manual review:")$review\n"
    if [[ -n "$renamed" ]]; then
        renamed_note="$(translate "Proxmox device entries (devN) use the same path inside the container, so in these containers the GPU node changes its name too. Update applications set to the old name:")$renamed"
        notes+="\n$renamed_note\n"
    fi

    if [[ ${#changed[@]} -eq 0 ]]; then
        [[ "$mode" == "quiet" && -z "$notes" ]] && return 0
        _sriov_msg "$(translate "Fix LXC GPU mappings")" "\n$(translate "No container needs changes.")\n$notes" 16 78
        return 0
    fi

    local header
    header="$(translate "iGPU nodes"): $old_card/$old_render -> $new_card/$new_render\n\n"
    if [[ "$mode" == "reverse" ]]; then
        header+="$(translate "After the reboot the iGPU returns to i915 and its old node numbers. These containers are set back now; the change applies when the host reboots. Do not restart them before that.")\n\n"
    fi
    _sriov_yesno "$(translate "Fix LXC GPU mappings")" "\n$header$text$notes\n$(translate "Apply these changes?")" 24 90 || return 1

    pmx_journal_context "intel_igpu_sriov_fix_lxc" "1.0"
    for ctid in "${changed[@]}"; do
        conf="$SRIOV_LXC_DIR/$ctid.conf"
        if _sriov_lxc_rewrite apply "$conf" "$old_card" "$old_render" "$new_card" "$new_render" > "$conf.proxmenux.tmp" \
            && pmx_write_file "$conf" < "$conf.proxmenux.tmp"; then
            msg_ok "CT $ctid: $(translate "GPU mappings updated")"
            SRIOV_FIXED_NOW+=("$ctid")
            _sriov_ct_running "$ctid" && running_cts+=("$ctid")
        else
            msg_error "CT $ctid: $(translate "could not update the configuration")"
        fi
        rm -f "$conf.proxmenux.tmp"
    done
    [[ -n "$renamed_note" ]] && msg_warn "$renamed_note"

    [[ "$mode" == "reverse" ]] && return 0
    # Recorded before the restart prompts: a cancelled prompt ends the script.
    _sriov_record_fixed_cts
    for ctid in "${running_cts[@]}"; do
        if _sriov_yesno "$(translate "Restart container")" \
            "\nCT $ctid ($(_sriov_ct_name "$ctid")) $(translate "is running. Restart it now to use the new mappings?")" 10 70; then
            msg_info "$(translate "Restarting") CT $ctid..."
            if pct reboot "$ctid" >>"$SRIOV_LOG_FILE" 2>&1; then
                msg_ok "CT $ctid $(translate "restarted")"
            else
                msg_error "CT $ctid: $(translate "restart failed")"
            fi
        else
            msg_info2 "CT $ctid: $(translate "the new mappings apply at its next start")"
        fi
    done
}

_sriov_action_fix_lxc() {
    local old_card old_render new_card new_render cts fixed ctid
    _sriov_title
    if ! _sriov_state_exists "$SRIOV_PF"; then
        _sriov_msg "$(translate "Fix LXC GPU mappings")" "\n$(translate "SR-IOV is not enabled on this host.")"
        return 1
    fi
    old_card=$(_sriov_state_get IGPU_CARD_BEFORE)
    old_render=$(_sriov_state_get IGPU_RENDER_BEFORE)
    new_card=$(_sriov_drm_node "$SRIOV_PF" card)
    new_render=$(_sriov_drm_node "$SRIOV_PF" render)
    if [[ -z "$old_card$old_render" || -z "$new_card$new_render" ]]; then
        _sriov_msg "$(translate "Fix LXC GPU mappings")" "\n$(translate "The DRM nodes of the iGPU could not be read.")"
        return 1
    fi
    if [[ "$old_card" == "$new_card" && "$old_render" == "$new_render" ]]; then
        _sriov_msg "$(translate "Fix LXC GPU mappings")" \
            "\n$(translate "The iGPU keeps its node numbers. No container needs changes.") ($new_card/$new_render)"
        return 0
    fi
    cts=$(_sriov_state_get LXC_IGPU_CTS)
    fixed=$(_sriov_state_get LXC_FIXED_CTS)
    local -a pending=()
    for ctid in $cts; do
        [[ " $fixed " == *" $ctid "* ]] || pending+=("$ctid")
    done
    _sriov_fix_nodes "$old_card" "$old_render" "$new_card" "$new_render" forward "${pending[@]}"
    _sriov_pause
}

# ==========================================================
# Disable
# ==========================================================

# Sets containers back to the node numbers the iGPU had before SR-IOV, which it
# gets again under i915: those fixed by Fix LXC GPU mappings and those given the
# iGPU while SR-IOV was active. Containers that named another GPU's nodes
# before SR-IOV are only listed, as their nodes may belong to that GPU.
_sriov_revert_lxc_nodes() {
    local old_card old_render cur_card cur_render fixed other conf ctid check review=""
    local -a revert=()
    old_card=$(_sriov_state_get IGPU_CARD_BEFORE)
    old_render=$(_sriov_state_get IGPU_RENDER_BEFORE)
    cur_card=$(_sriov_drm_node "$SRIOV_PF" card)
    cur_render=$(_sriov_drm_node "$SRIOV_PF" render)
    [[ -n "$old_card$old_render" && -n "$cur_card$cur_render" ]] || return 0
    [[ "$old_card" != "$cur_card" || "$old_render" != "$cur_render" ]] || return 0
    fixed=$(_sriov_state_get LXC_FIXED_CTS)
    other=$(_sriov_state_get LXC_OTHER_GPU_CTS)
    for conf in "$SRIOV_LXC_DIR"/*.conf; do
        [[ -f "$conf" ]] || continue
        ctid=$(basename "$conf" .conf)
        check=$(_sriov_lxc_rewrite check "$conf" "${cur_card:-__none__}" "${cur_render:-__none__}" "__none__" "__none__")
        [[ "$check" == old=1* ]] || continue
        if [[ " $fixed " != *" $ctid "* && " $other " == *" $ctid "* ]]; then
            review+=" $ctid"
        else
            revert+=("$ctid")
        fi
    done
    if [[ ${#revert[@]} -gt 0 ]]; then
        _sriov_fix_nodes "$cur_card" "$cur_render" "$old_card" "$old_render" reverse "${revert[@]}" \
            || msg_warn "$(translate "After the reboot run a check of the containers that use the iGPU: their node numbers change back.")"
    fi
    if [[ -n "$review" ]]; then
        msg_warn "$(translate "These containers name the current iGPU nodes but used another GPU before SR-IOV. Check them after the reboot:")$review"
    fi
}

_sriov_action_disable() {
    local bootloader tokens vf vmid idx assigned="" live=0 reboot_needed=0
    _sriov_title
    if ! _sriov_state_exists "$SRIOV_PF"; then
        _sriov_msg "$(translate "Intel iGPU SR-IOV")" "\n$(translate "SR-IOV is not enabled on this host.")"
        return 1
    fi

    for (( idx = 1; idx <= $(_sriov_total_vfs "$SRIOV_PF"); idx++ )); do
        vf="0000:00:02.$idx"
        for vmid in $(_sriov_vms_with_device "$vf"); do
            assigned+="$vmid:$vf "
        done
    done
    if [[ -n "$assigned" ]]; then
        local list="" pair
        for pair in $assigned; do
            list+="  VM ${pair%%:*} ($(_sriov_vm_name "${pair%%:*}")): ${pair#*:}\n"
        done
        _sriov_yesno "$(translate "Virtual GPUs in use")" \
            "\n$(translate "These VMs have virtual GPUs. SR-IOV can only be disabled after they are removed:")\n\n$list\n$(translate "Remove them from all VMs now?")" 18 78 \
            || return 1
        pmx_journal_context "intel_igpu_sriov_unassign" "1.0"
        for pair in $assigned; do
            vmid="${pair%%:*}"; vf="${pair#*:}"
            if idx=$(_sriov_vm_hostpci_index "$vmid" "$vf"); then
                pmx_record_execution "Remove Intel iGPU virtual function from VM $vmid" "qm set $vmid --delete hostpci$idx"
                if qm set "$vmid" --delete "hostpci$idx" >>"$SRIOV_LOG_FILE" 2>&1; then
                    msg_ok "VM $vmid: $(translate "Virtual GPU removed from the VM") ($vf)"
                else
                    msg_error "VM $vmid: $(translate "qm set failed.")"
                    return 1
                fi
            else
                msg_error "VM $vmid: $(translate "The entry of this VM also carries other devices. Edit it in the VM hardware settings.")"
                return 1
            fi
            _sriov_vm_uses_device_now "$vmid" "$vf" && live=1
        done
    fi

    _sriov_yesno "$(translate "Disable SR-IOV")" \
        "\n$(translate "The virtual GPUs are removed, the boot service and the kernel parameters added by ProxMenux are removed, and after a reboot the iGPU returns to the i915 driver.")\n\n$(translate "Disable SR-IOV?")" 14 78 \
        || return 1

    pmx_journal_context "intel_igpu_sriov_disable" "1.0"
    bootloader=$(_sriov_state_get BOOTLOADER)
    tokens=$(_sriov_state_get TOKENS)
    _sriov_tokens_in_cmdline "$(_sriov_state_get REQUIRED_TOKENS)" && reboot_needed=1

    # The boot configuration goes first: if it cannot be updated, nothing else
    # changes and the state stays so Disable can be run again.
    msg_info "$(translate "Removing kernel parameters...")"
    if ! _sriov_disable_boot_config "${bootloader:-grub}" "$tokens" "$(_sriov_state_get INITRAMFS_XE)"; then
        # shellcheck disable=SC2059
        msg_error "$(printf "$(translate "Updating the boot configuration failed, so SR-IOV stays enabled. Check %s, fix the cause and run Disable SR-IOV again.")" "$SRIOV_LOG_FILE")"
        return 1
    fi
    msg_ok "$(translate "Kernel parameters removed")"

    if (( live == 0 )) && (( $(_sriov_active_vfs "$SRIOV_PF") > 0 )); then
        msg_info "$(translate "Removing the virtual GPUs...")"
        pmx_record_execution "Remove Intel iGPU virtual functions" "echo 0 > $SRIOV_PCI_SYSFS/$SRIOV_PF/sriov_numvfs"
        if echo 0 > "$SRIOV_PCI_SYSFS/$SRIOV_PF/sriov_numvfs" 2>>"$SRIOV_LOG_FILE"; then
            echo 1 > "$SRIOV_PCI_SYSFS/$SRIOV_PF/sriov_drivers_autoprobe" 2>/dev/null
            msg_ok "$(translate "Virtual GPUs removed")"
        else
            msg_warn "$(translate "The virtual GPUs are removed at the reboot.")"
        fi
    elif (( live == 1 )); then
        msg_warn "$(translate "A running VM still uses a virtual GPU. The virtual GPUs are removed at the reboot.")"
    fi

    msg_info "$(translate "Removing the boot service...")"
    pmx_apply_setting "$SRIOV_UNIT_NAME" "systemctl is-enabled $SRIOV_UNIT_NAME" \
        systemctl disable "$SRIOV_UNIT_NAME"
    pmx_remove_file "$SRIOV_UNIT_FILE"
    systemctl daemon-reload >>"$SRIOV_LOG_FILE" 2>&1
    msg_ok "$(translate "Boot service removed")"

    _sriov_revert_lxc_nodes

    pmx_remove_file "$SRIOV_STATE_FILE"
    if (( reboot_needed )); then
        # Lets the Monitor show the pending reboot until the host restarts.
        _sriov_write_status "pending_reboot"
    else
        rm -f "$SRIOV_STATUS_FILE"
    fi
    _sriov_register_tool false
    msg_success "$(translate "SR-IOV disabled.")"
    if (( reboot_needed )); then
        echo
        _sriov_offer_reboot
    else
        _sriov_pause
    fi
}

# ==========================================================
# Menu
# ==========================================================

_sriov_main_menu() {
    local choice health items
    SRIOV_MENU_LOOP=1
    while true; do
        _sriov_detect
        health=$(_sriov_health)
        items=()
        local -a actions=()
        local action_label
        _sriov_menu_add() { actions+=("$1"); items+=("${#actions[@]}" "$2"); }
        if [[ "$health" == "not_configured" ]]; then
            [[ -z "$SRIOV_UNSUPPORTED" ]] && _sriov_menu_add enable "$(translate "Enable SR-IOV")"
        else
            _sriov_menu_add set_vfs "$(translate "Change the number of virtual GPUs")"
            if [[ "$health" == "active" ]]; then
                _sriov_menu_add assign "$(translate "Assign a virtual GPU to a VM")"
            fi
            _sriov_menu_add unassign "$(translate "Unassign a virtual GPU")"
            _sriov_menu_add fix_lxc "$(translate "Fix LXC GPU mappings")"
            _sriov_menu_add disable "$(translate "Disable SR-IOV")"
        fi
        items+=("0" "$(translate "Return")")
        local text
        text="\n$(_sriov_status_text color)"
        [[ -n "$SRIOV_UNSUPPORTED" ]] && text+="\n\n$(translate "Not supported"): $SRIOV_UNSUPPORTED"
        choice=$(hybrid_menu "$(translate "Intel iGPU SR-IOV (virtual GPUs)")" "$(_sriov_dialog_text "$text")\n" 26 84 7 "${items[@]}") || return 0
        action_label=""
        [[ "$choice" =~ ^[1-9][0-9]*$ ]] && action_label="${actions[$((choice - 1))]:-}"
        case "$action_label" in
            enable) _sriov_action_enable ;;
            set_vfs) _sriov_action_set_vfs ;;
            assign) _sriov_action_assign ;;
            unassign) _sriov_action_unassign ;;
            fix_lxc) _sriov_action_fix_lxc ;;
            disable) _sriov_action_disable ;;
            *) return 0 ;;
        esac
        is_web_mode && return 0
    done
}

_sriov_main() {
    local action="${SRIOV_ACTION:-}"
    if [[ -n "$action" ]] && ! _sriov_valid_action "$action"; then
        msg_error "$(translate "Invalid action:") $action"
        return 2
    fi
    if [[ -n "${SRIOV_VFS:-}" && ! "$SRIOV_VFS" =~ ^[1-9][0-9]?$ ]]; then
        msg_error "$(translate "Invalid number of virtual GPUs:") $SRIOV_VFS"
        return 2
    fi
    if [[ -n "${SRIOV_VF:-}" ]] && ! _sriov_valid_vf "$SRIOV_VF"; then
        msg_error "$(translate "Invalid virtual GPU:") $SRIOV_VF"
        return 2
    fi
    if [[ -n "${SRIOV_VMID:-}" ]] && ! _sriov_valid_vmid "$SRIOV_VMID"; then
        msg_error "$(translate "Invalid VM id:") $SRIOV_VMID"
        return 2
    fi
    if [[ $EUID -ne 0 ]]; then
        msg_error "$(translate "This script must be run as root.")"
        return 1
    fi
    _sriov_detect
    case "$action" in
        "") _sriov_main_menu ;;
        status) _sriov_action_status ;;
        enable) _sriov_action_enable ;;
        set_vfs) _sriov_action_set_vfs ;;
        assign) _sriov_action_assign ;;
        unassign) _sriov_action_unassign ;;
        fix_lxc) _sriov_action_fix_lxc ;;
        disable) _sriov_action_disable ;;
    esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    SRIOV_BASE_UTILS="$SRIOV_BASE_DIR/utils.sh"
    if [[ -f "$SRIOV_SCRIPTS_DIR/utils.sh" ]]; then
        source "$SRIOV_SCRIPTS_DIR/utils.sh"
    elif [[ -f "$SRIOV_BASE_UTILS" ]]; then
        source "$SRIOV_BASE_UTILS"
    fi
    if [[ -f "$SRIOV_SCRIPTS_DIR/global/pmx_journal.sh" ]]; then
        source "$SRIOV_SCRIPTS_DIR/global/pmx_journal.sh"
    fi
    if [[ -f "$SRIOV_SCRIPTS_DIR/global/pci_passthrough_helpers.sh" ]]; then
        source "$SRIOV_SCRIPTS_DIR/global/pci_passthrough_helpers.sh"
    fi
    load_language
    initialize_cache
    _sriov_main
    exit $?
fi
