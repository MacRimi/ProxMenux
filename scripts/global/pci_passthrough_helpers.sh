#!/usr/bin/env bash

if [[ -n "${__PROXMENUX_PCI_PASSTHROUGH_HELPERS__:-}" ]]; then
  return 0
fi
__PROXMENUX_PCI_PASSTHROUGH_HELPERS__=1

if [[ -f /usr/local/share/proxmenux/scripts/global/pmx_journal.sh ]]; then
  source /usr/local/share/proxmenux/scripts/global/pmx_journal.sh
fi

function _pci_is_iommu_active() {
  grep -qE 'intel_iommu=on|amd_iommu=on' /proc/cmdline 2>/dev/null || return 1
  [[ -d /sys/kernel/iommu_groups ]] || return 1
  find /sys/kernel/iommu_groups -mindepth 1 -maxdepth 1 -type d -print -quit 2>/dev/null | grep -q .
}

# Audio-companion cascade helpers (Part 2 of the SR-IOV / audio rework).
#
# When a GPU is detached from a VM (user chooses "Remove GPU from VM
# config" during a mode switch), the historic sed-based cleanup only
# removes hostpci lines that match the GPU's PCI slot (e.g. 00:02).
# That leaves any "companion" audio that lives at a different slot —
# typically the chipset audio at 00:1f.X, which add_gpu_vm.sh now adds
# alongside an Intel iGPU via the checklist from Part 1 — stranded in
# the VM config. On the next VM start, vfio-pci is no longer claiming
# that audio device (its vendor:device was pulled from vfio.conf
# during the switch-back) and either QEMU fails to rebind it or it
# breaks host audio.
#
# _vm_list_orphan_audio_hostpci reports those stranded entries; each
# caller uses its own UI (dialog, whiptail, hybrid_msgbox) to confirm
# removal and then calls _vm_remove_hostpci_index per selected entry.

# Usage: _vm_list_orphan_audio_hostpci <vmid> <gpu_slot_base>
#   gpu_slot_base: the GPU's PCI slot WITHOUT function suffix, e.g. "00:02".
# Output: one line per orphan entry, in the form "idx|bdf|human_name".
# Empty output when the VM has no audio passthrough outside the GPU slot.
#
# A hostpci audio entry is reported as "orphan" ONLY if the same VM has
# no display/3D-class hostpci at the same slot base. Rationale: the
# audio at e.g. 02:00.1 is the HDMI codec of a dGPU at 02:00.0 — if
# that dGPU is still being passed through to this VM (as a separate
# hostpciN), the audio belongs to it and must not be touched when
# detaching an unrelated GPU (e.g. an Intel iGPU at 00:02.0) from the
# same VM. Without this filter we would strip the HDMI audio of every
# other GPU in the VM, leaving them silent on next start.
function _vm_list_orphan_audio_hostpci() {
  local vmid="$1" gpu_slot="$2"
  [[ -n "$vmid" && -n "$gpu_slot" ]] || return 1
  local conf="/etc/pve/qemu-server/${vmid}.conf"
  [[ -f "$conf" ]] || return 1

  # ── Pass 1 ── collect the slot bases of hostpci entries whose target
  # device is display/3D (class 03xx). These slots "own" any audio at
  # the same slot base (the .1 HDMI codec pattern).
  local -a display_slots=()
  local line raw_bdf bdf class_hex slot_base
  while IFS= read -r line; do
    raw_bdf=$(printf '%s' "$line" \
      | grep -oE '(0000:)?[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]' \
      | head -1)
    [[ -z "$raw_bdf" ]] && continue
    bdf="$raw_bdf"
    [[ "$bdf" =~ ^0000: ]] || bdf="0000:$bdf"
    class_hex=$(cat "/sys/bus/pci/devices/${bdf}/class" 2>/dev/null | sed 's/^0x//')
    if [[ "${class_hex:0:2}" == "03" ]]; then
      slot_base="${bdf#0000:}"
      slot_base="${slot_base%.*}"
      display_slots+=("$slot_base")
    fi
  done < <(grep -E '^hostpci[0-9]+:' "$conf")

  # ── Pass 2 ── classify audio entries.
  local idx raw name
  local has_display_sibling ds
  while IFS= read -r line; do
    idx=$(printf '%s' "$line" | sed -nE 's/^hostpci([0-9]+):.*/\1/p')
    [[ -z "$idx" ]] && continue

    raw=$(printf '%s' "$line" \
      | grep -oE '(0000:)?[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]' \
      | head -1)
    [[ -z "$raw" ]] && continue
    bdf="$raw"
    [[ "$bdf" =~ ^0000: ]] || bdf="0000:$bdf"
    slot_base="${bdf#0000:}"
    slot_base="${slot_base%.*}"

    # Skip entries that match the GPU slot — those go through the
    # caller's primary sed/qm-set cleanup, not through this helper.
    [[ "$slot_base" == "$gpu_slot" ]] && continue

    # Only audio class devices (PCI class 04xx) are candidates.
    class_hex=$(cat "/sys/bus/pci/devices/${bdf}/class" 2>/dev/null | sed 's/^0x//')
    [[ "${class_hex:0:2}" == "04" ]] || continue

    # Display-sibling guard: skip audio that is the HDMI/DP codec of a
    # still-present dGPU in this VM.
    has_display_sibling=false
    for ds in "${display_slots[@]}"; do
      if [[ "$ds" == "$slot_base" ]]; then
        has_display_sibling=true
        break
      fi
    done
    $has_display_sibling && continue

    name=$(lspci -nn -s "${bdf#0000:}" 2>/dev/null \
      | sed 's/^[^ ]* //' \
      | cut -c1-52)
    [[ -z "$name" ]] && name="PCI audio device"

    printf '%s|%s|%s\n' "$idx" "$bdf" "$name"
  done < <(grep -E '^hostpci[0-9]+:' "$conf")
}

# Returns 0 if the given PCI BDF still appears as a hostpci passthrough
# target in any VM config, optionally excluding one or more VM IDs.
# Usage: _pci_bdf_in_any_vm <bdf> [excluded_vmid]...
#
# Used by the switch-mode cascade to decide whether a companion audio
# device's vendor:device pair is safe to remove from /etc/modprobe.d/
# vfio.conf (only if no other VM still references it).
function _pci_bdf_in_any_vm() {
  local bdf="$1"; shift
  [[ -n "$bdf" ]] || return 1
  local short_bdf="${bdf#0000:}"
  local conf vmid ex skip
  for conf in /etc/pve/qemu-server/*.conf; do
    [[ -f "$conf" ]] || continue
    vmid=$(basename "$conf" .conf)
    skip=false
    for ex in "$@"; do
      if [[ "$vmid" == "$ex" ]]; then
        skip=true
        break
      fi
    done
    $skip && continue
    if grep -qE "^hostpci[0-9]+:.*(0000:)?${short_bdf}([,[:space:]]|$)" "$conf" 2>/dev/null; then
      return 0
    fi
  done
  return 1
}

# Usage: _vm_remove_hostpci_index <vmid> <idx> [log_file]
# Removes hostpci<idx> from the VM config via `qm set --delete` so the
# change goes through Proxmox's own validation path (running VMs get a
# staged update). Returns the exit code of qm set.
function _vm_remove_hostpci_index() {
  local vmid="$1" idx="$2"
  local log="${3:-${LOG_FILE:-/dev/null}}"
  [[ -n "$vmid" && -n "$idx" ]] || return 1
  qm set "$vmid" --delete "hostpci${idx}" >>"$log" 2>&1
}

# The hostpciN entries of a VM that carry a GPU, one index per line.
#
# A GPU is its own function, the audio functions at its slot (the HDMI codec
# it is added with) and the other devices of its IOMMU group, which is what
# the passthrough setup gives a VM. Any other function at the same slot is a
# device of its own: on an AMD APU the USB controllers share the slot of the
# integrated graphics and each one sits in its own IOMMU group.
#
# Nothing is printed when the VM does not have the GPU itself, so a VM that
# only uses one of those neighbours is not taken for one that uses the GPU.
# Only the current configuration is read, not its snapshots.
#
# Usage: _vm_gpu_hostpci_indexes <vm.conf> <gpu_bdf> [iommu_group_bdf]...
function _vm_gpu_hostpci_indexes() {
  local conf="$1" gpu="$2"
  shift 2
  [[ -f "$conf" && -n "$gpu" ]] || return 1
  [[ "$gpu" == 0000:* ]] || gpu="0000:${gpu}"
  gpu=$(printf '%s' "$gpu" | tr 'A-F' 'a-f')
  local slot="${gpu%.*}" sysfs="${PMX_PCI_SYSFS:-/sys/bus/pci/devices}"
  local line idx value item bdf class member kind has_gpu=0
  local -a mine=()
  while IFS= read -r line; do
    [[ "$line" == \[* ]] && break
    [[ "$line" =~ ^hostpci([0-9]+):[[:space:]]*([^,[:space:]]+) ]] || continue
    idx="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"
    kind=""
    for item in ${value//;/ }; do
      [[ "$item" =~ ^(0000:)?([0-9a-fA-F]{2}:[0-9a-fA-F]{2})(\.[0-7])?$ ]] || continue
      bdf=$(printf '0000:%s%s' "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}" | tr 'A-F' 'a-f')
      if [[ "$bdf" == "$gpu" || "$bdf" == "$slot" ]]; then
        # The GPU, by its function or by its whole slot.
        kind="gpu"
        continue
      fi
      [[ -n "$kind" ]] && continue
      if [[ "${bdf%.*}" == "$slot" ]]; then
        class=$(cat "${sysfs}/${bdf}/class" 2>/dev/null)
        [[ "${class:2:2}" == "04" ]] && kind="with"
      fi
      for member in "$@"; do
        [[ "$member" == 0000:* ]] || member="0000:${member}"
        [[ "$(printf '%s' "$member" | tr 'A-F' 'a-f')" == "$bdf" ]] && kind="with"
      done
    done
    [[ "$kind" == "gpu" ]] && has_gpu=1
    [[ -n "$kind" ]] && mine+=("$idx")
  done < "$conf"
  (( has_gpu == 1 )) || return 0
  printf '%s\n' "${mine[@]}"
}

# Robust LXC stop for switch-mode / passthrough flows.
#
# A plain `pct stop` can hang indefinitely when:
#   - the container has a stale lock from a previous aborted operation,
#   - processes inside the container (Plex, Jellyfin, databases) ignore
#     the initial TERM and sit in uninterruptible-sleep (D state) while
#     the GPU they were using is being yanked out,
#   - the host is under load and Proxmox's state polling stalls,
#   - `pct shutdown --timeout` is not always enforced by pct itself
#     (observed field reports of 5+ min waits despite --timeout 30).
#
# Strategy:
#   1) return 0 immediately if the container is not running,
#   2) clear any stale lock (most common cause of hangs),
#   3) try `pct shutdown --forceStop 1 --timeout 30`, wrapped in an
#      external `timeout 45` as belt-and-braces in case pct itself
#      blocks on backend I/O,
#   4) verify actual status via `pct status` — do not trust exit codes,
#      pct can return non-zero while the container is actually stopped,
#   5) if still running, fall back to `pct stop` wrapped in `timeout 60`,
#   6) verify again and return 1 if the container is truly stuck
#      (only happens when processes are in D state — requires manual
#      intervention, but the wizard moves on instead of hanging).
#
# Usage: _pmx_stop_lxc <ctid> [log_file]
# log_file defaults to $LOG_FILE if set, otherwise /dev/null.
# Returns 0 on stopped / already-stopped, non-zero if every attempt failed.
function _pmx_stop_lxc() {
  local ctid="$1"
  local log="${2:-${LOG_FILE:-/dev/null}}"

  _pmx_lxc_running() {
    pct status "$1" 2>/dev/null | grep -q "status: running"
  }

  _pmx_lxc_running "$ctid" || return 0

  # Best-effort unlock — silent on failure because most containers aren't
  # actually locked; we only care about the cases where they are.
  pct unlock "$ctid" >>"$log" 2>&1 || true

  # Graceful shutdown with forced kill after 30 s. The external `timeout 45`
  # guarantees we never wait longer than that for this step, even if pct
  # itself is stuck (the cushion over 30 s is to let the internal timeout
  # cleanly unwind before we kill pct).
  timeout 45 pct shutdown "$ctid" --forceStop 1 --timeout 30 >>"$log" 2>&1 || true
  sleep 1
  _pmx_lxc_running "$ctid" || return 0

  # Fallback: abrupt stop, also externally capped so the wizard does not
  # hang the user indefinitely if lxc-stop blocks on D-state processes.
  timeout 60 pct stop "$ctid" >>"$log" 2>&1 || true
  sleep 1
  _pmx_lxc_running "$ctid" || return 0

  return 1
}

function _pci_next_hostpci_index() {
  local vmid="$1"
  local idx=0
  local hostpci_existing

  hostpci_existing=$(qm config "$vmid" 2>/dev/null) || return 1
  while grep -q "^hostpci${idx}:" <<< "$hostpci_existing"; do
    idx=$((idx + 1))
  done
  echo "$idx"
}

# Whether the VM has this device, by its function or by its whole slot.
# Another function at the same slot is a different device: on an AMD APU the
# USB controllers share the slot of the integrated graphics.
function _pci_slot_assigned_to_vm() {
  local pci_full="$1"
  local vmid="$2"
  local bdf slot_base
  bdf="${pci_full#0000:}"
  slot_base="${bdf%.*}"

  qm config "$vmid" 2>/dev/null \
    | grep -qE "^hostpci[0-9]+:.*(0000:)?(${bdf}|${slot_base})([,;[:space:]]|$)"
}

function _pci_function_assigned_to_vm() {
  local pci_full="$1"
  local vmid="$2"
  local bdf slot func pattern
  bdf="${pci_full#0000:}"
  slot="${bdf%.*}"
  func="${bdf##*.}"

  if [[ "$func" == "0" ]]; then
    pattern="^hostpci[0-9]+:.*(0000:)?(${bdf}|${slot})([,:[:space:]]|$)"
  else
    pattern="^hostpci[0-9]+:.*(0000:)?${bdf}([,[:space:]]|$)"
  fi

  qm config "$vmid" 2>/dev/null | grep -qE "$pattern"
}

# ==========================================================
# SR-IOV detection helpers
# ==========================================================
# A PCI device participates in SR-IOV when either:
#   - It is a Physical Function (PF) with one or more active VFs
#     → /sys/bus/pci/devices/<BDF>/sriov_numvfs > 0
#   - It is a Virtual Function (VF) spawned by a PF
#     → /sys/bus/pci/devices/<BDF>/physfn is a symlink to the PF
#
# These helpers accept a BDF in either "0000:00:02.0" or "00:02.0" form.
# Return 0 on match, non-zero otherwise (shell convention).

function _pci_normalize_bdf() {
  local id="$1"
  [[ -z "$id" ]] && return 1
  [[ "$id" =~ ^0000: ]] || id="0000:${id}"
  printf '%s\n' "$id"
}

function _pci_is_vf() {
  local id
  id=$(_pci_normalize_bdf "$1") || return 1
  [[ -L "/sys/bus/pci/devices/${id}/physfn" ]]
}

function _pci_get_pf_of_vf() {
  local id
  id=$(_pci_normalize_bdf "$1") || return 1
  local link="/sys/bus/pci/devices/${id}/physfn"
  [[ -L "$link" ]] || return 1
  basename "$(readlink -f "$link")"
}

function _pci_is_sriov_capable() {
  local id total
  id=$(_pci_normalize_bdf "$1") || return 1
  total=$(cat "/sys/bus/pci/devices/${id}/sriov_totalvfs" 2>/dev/null)
  [[ -n "$total" && "$total" -gt 0 ]]
}

function _pci_active_vf_count() {
  local id num
  id=$(_pci_normalize_bdf "$1") || { echo 0; return 1; }
  num=$(cat "/sys/bus/pci/devices/${id}/sriov_numvfs" 2>/dev/null)
  [[ -n "$num" ]] || num=0
  echo "$num"
}

function _pci_has_active_vfs() {
  local n
  n=$(_pci_active_vf_count "$1")
  [[ "$n" -gt 0 ]]
}

# Filter an array (by name) of PCI BDFs in place, removing entries that
# are SR-IOV Virtual Functions or Physical Functions with active VFs —
# i.e. the configurations ProxMenux refuses to operate on today.
#
# Usage:  _pci_sriov_filter_array <array_name_by_ref>
# Output: one line per removed entry, formatted "BDF|role" where role is
# whatever _pci_sriov_role prints (e.g. "vf 0000:00:02.0" or
# "pf-active 7"). The caller decides how to surface the removals.
# Returns: 0 if the caller should continue (even if some entries were
# filtered); the array mutation happens either way.
function _pci_sriov_filter_array() {
  local -n _arr_ref="$1"
  local -a _kept=()
  local bdf role first
  for bdf in "${_arr_ref[@]}"; do
    role=$(_pci_sriov_role "$bdf" 2>/dev/null)
    first="${role%% *}"
    if [[ "$first" == "vf" || "$first" == "pf-active" ]]; then
      echo "${bdf}|${role}"
    else
      _kept+=("$bdf")
    fi
  done
  _arr_ref=("${_kept[@]}")
}

# Emits a one-line SR-IOV role description for diagnostics/messages.
# Prints one of:
#   "pf-active <N>"      — PF with N>0 active VFs
#   "pf-idle"            — SR-IOV capable PF with 0 VFs (benign)
#   "vf <PF-BDF>"        — VF (names its parent PF)
#   "none"               — device not involved in SR-IOV
function _pci_sriov_role() {
  local id
  id=$(_pci_normalize_bdf "$1") || { echo "none"; return 0; }
  if _pci_is_vf "$id"; then
    echo "vf $(_pci_get_pf_of_vf "$id")"
    return 0
  fi
  if _pci_is_sriov_capable "$id"; then
    local n
    n=$(_pci_active_vf_count "$id")
    if [[ "$n" -gt 0 ]]; then
      echo "pf-active ${n}"
    else
      echo "pf-idle"
    fi
    return 0
  fi
  echo "none"
}

# ==========================================================
# Intel iGPU SR-IOV managed by ProxMenux (intel_igpu_sriov.sh)
# ==========================================================
# The state file exists from the moment SR-IOV is enabled, before the
# reboot that creates the VFs, so these helpers see a managed PF even
# while _pci_sriov_role still reports "pf-idle".

# Prints the PF named in the state file, normalized and lower-case.
function _pci_sriov_managed_pf() {
  local state="${PROXMENUX_IGPU_SRIOV_STATE:-/usr/local/share/proxmenux/igpu-sriov.conf}"
  local line pf=""
  [[ -f "$state" ]] || return 1
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^[[:space:]]*PF=[\"\']?([0-9A-Fa-f:.]+)[\"\']?[[:space:]]*$ ]] && pf="${BASH_REMATCH[1]}"
  done < "$state"
  pf=$(_pci_normalize_bdf "${pf,,}") || return 1
  [[ "$pf" =~ ^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$ ]] || return 1
  printf '%s\n' "$pf"
}

# Usage: _pci_sriov_managed [PF-BDF]
# Succeeds when ProxMenux manages SR-IOV on that PF; without an argument,
# when it manages SR-IOV on any PF of this host.
function _pci_sriov_managed() {
  local pf want
  pf=$(_pci_sriov_managed_pf) || return 1
  [[ -z "${1:-}" ]] && return 0
  want=$(_pci_normalize_bdf "${1,,}") || return 1
  [[ "$want" == "$pf" ]]
}

# Succeeds when the device is a VF of a ProxMenux-managed PF.
function _pci_sriov_managed_vf() {
  local pf
  _pci_is_vf "$1" || return 1
  pf=$(_pci_get_pf_of_vf "$1") || return 1
  _pci_sriov_managed "$pf"
}

# Prints the DRM nodes (/dev/dri/cardN, /dev/dri/renderDN) of one PCI GPU,
# resolved through /dev/dri/by-path, or its sysfs drm directory when the
# by-path links are missing. Node numbers depend on driver probe order and
# change between i915 and xe, so they are never assumed.
function _pci_drm_nodes() {
  local bdf dev_root sys_root kind link name found=false
  bdf=$(_pci_normalize_bdf "${1,,}") || return 1
  dev_root="${PROXMENUX_DEV_ROOT:-/dev}"
  sys_root="${PROXMENUX_SYSFS_ROOT:-/sys}"
  for kind in card render; do
    link="${dev_root}/dri/by-path/pci-${bdf}-${kind}"
    [[ -L "$link" ]] || continue
    name=$(basename "$(readlink "$link")")
    [[ "$name" =~ ^(card|renderD)[0-9]+$ && -e "${dev_root}/dri/${name}" ]] || continue
    printf '/dev/dri/%s\n' "$name"
    found=true
  done
  $found && return 0
  for link in "${sys_root}/bus/pci/devices/${bdf}/drm/"card* "${sys_root}/bus/pci/devices/${bdf}/drm/"renderD*; do
    name=$(basename "$link")
    [[ "$name" =~ ^(card|renderD)[0-9]+$ && -e "${dev_root}/dri/${name}" ]] || continue
    printf '/dev/dri/%s\n' "$name"
    found=true
  done
  $found
}

# Succeeds when a /dev/dri node belongs to an SR-IOV Virtual Function.
function _pci_drm_node_is_vf() {
  local name sys_root
  name=$(basename "$1")
  sys_root="${PROXMENUX_SYSFS_ROOT:-/sys}"
  [[ -L "${sys_root}/class/drm/${name}/device/physfn" ]]
}

# Usage: _pci_intel_xe_vfio_line <BDF> [other BDFs given to the VM...]
# The modprobe line that keeps xe off an Intel GPU given whole to a VM.
# Prints "blacklist xe", or "softdep xe pre: vfio-pci" when another Intel
# GPU of the host still runs on xe so that GPU keeps its driver. Prints
# nothing when xe neither drives nor knows the device on this kernel.
function _pci_intel_xe_vfio_line() {
  local bdf sys did dev name other skip
  bdf=$(_pci_normalize_bdf "${1,,}") || return 0
  shift
  sys="${PROXMENUX_SYSFS_ROOT:-/sys}/bus/pci/devices"
  if [[ "$(_pci_driver_of "$bdf")" != "xe" ]]; then
    did=$(cat "${sys}/${bdf}/device" 2>/dev/null)
    did="${did#0x}"
    [[ "$did" =~ ^[0-9a-fA-F]{4}$ ]] || return 0
    modinfo -F alias xe 2>/dev/null | grep -qi "^pci:v00008086d0000${did}sv" || return 0
  fi
  for dev in "${sys}"/*; do
    name=$(basename "$dev")
    [[ "$name" == "$bdf" ]] && continue
    skip=false
    for other in "$@"; do
      [[ "$(_pci_normalize_bdf "${other,,}")" == "$name" ]] && skip=true && break
    done
    $skip && continue
    [[ "$(cat "${dev}/vendor" 2>/dev/null)" == "0x8086" ]] || continue
    [[ "$(cat "${dev}/class" 2>/dev/null)" == 0x03* ]] || continue
    if [[ "$(_pci_driver_of "$name")" == "xe" ]]; then
      echo "softdep xe pre: vfio-pci"
      return 0
    fi
  done
  echo "blacklist xe"
}


# ──────────────────────────────────────────────────────────────────────
# Per-BDF VFIO binding via udev rules (multi-GPU safe, battle-tested)
# ──────────────────────────────────────────────────────────────────────
# Writes one udev rule per BDF setting `ATTR{driver_override}="vfio-pci"`.
# udev applies this rule at the PCI ADD event BEFORE any driver (nvidia,
# amdgpu, i915) gets a chance to bind — when the kernel then tries to
# attach a driver, it sees driver_override and routes the device to
# vfio-pci instead. The native module (e.g. nvidia.ko) stays loaded for
# OTHER GPUs of the same vendor, so multi-GPU NVIDIA scenarios work.
#
# State file:  /etc/proxmenux/vfio-bind.bdfs (one BDF per line, source of truth)
# Udev rules:  /etc/udev/rules.d/10-proxmenux-vfio-bind.rules (regenerated
#              from the state file every time it changes)
#
# Why udev and not the initramfs hook (init-top) that we tried first:
# init-top runs before sysfs is fully populated with PCI devices, and the
# driver_override write loses the race against the native driver claiming
# the device. Udev rules with ATTR{driver_override}= are processed at the
# PCI subsystem ADD event, which is exactly when we need them.
# ──────────────────────────────────────────────────────────────────────

PROXMENUX_SYSFS_ROOT="${PROXMENUX_SYSFS_ROOT:-/sys}"
PROXMENUX_ETC_ROOT="${PROXMENUX_ETC_ROOT:-/etc}"
PROXMENUX_STATE_ROOT="${PROXMENUX_STATE_ROOT:-${BASE_DIR:-/usr/local/share/proxmenux}}"
PROXMENUX_VFIO_BIND_STATE="${PROXMENUX_VFIO_BIND_STATE:-${PROXMENUX_ETC_ROOT}/proxmenux/vfio-bind.bdfs}"
PROXMENUX_VFIO_BIND_UDEV_RULE="${PROXMENUX_VFIO_BIND_UDEV_RULE:-${PROXMENUX_ETC_ROOT}/udev/rules.d/10-proxmenux-vfio-bind.rules}"
PROXMENUX_VFIO_CONF="${PROXMENUX_VFIO_CONF:-${PROXMENUX_ETC_ROOT}/modprobe.d/vfio.conf}"
# Auto-managed blacklist applied only when *every* NVIDIA GPU on the host
# is in passthrough. Removed when any NVIDIA GPU goes back to the host.
PROXMENUX_NVIDIA_VFIO_BLACKLIST="${PROXMENUX_NVIDIA_VFIO_BLACKLIST:-${PROXMENUX_ETC_ROOT}/modprobe.d/proxmenux-nvidia-vfio-blacklist.conf}"
PROXMENUX_NVIDIA_SERVICE_STATE="${PROXMENUX_NVIDIA_SERVICE_STATE:-${PROXMENUX_STATE_ROOT}/nvidia-host-services.state}"
# A short-lived implementation stored this state under /var/lib. Keep a
# one-way migration so upgraded hosts restore the exact service state that was
# captured there, then remove the provisional file.
PROXMENUX_NVIDIA_SERVICE_LEGACY_STATE="${PROXMENUX_NVIDIA_SERVICE_LEGACY_STATE:-/var/lib/proxmenux/nvidia-host-services.state}"
# Legacy artifact paths from a previous attempt — kept here so we can
# remove them when migrating a host that ran the older init-top hook.
PROXMENUX_VFIO_BIND_LEGACY_HOOK="${PROXMENUX_VFIO_BIND_LEGACY_HOOK:-${PROXMENUX_ETC_ROOT}/initramfs-tools/scripts/init-top/proxmenux-vfio-bind}"

# The udev rule the state file asks for.
_proxmenux_vfio_bind_render_udev_rule() {
    {
        echo "# ProxMenux: per-BDF VFIO driver override"
        echo "# Auto-generated from $PROXMENUX_VFIO_BIND_STATE"
        echo "# DO NOT EDIT MANUALLY — regenerated by add_gpu_vm.sh / switch_gpu_mode*.sh"
        while IFS= read -r bdf; do
            [[ -z "$bdf" ]] && continue
            [[ "$bdf" == \#* ]] && continue
            # KERNEL match expects the "0000:XX:YY.Z" form
            local full="$bdf"
            [[ "$full" != 0000:* ]] && full="0000:${full}"
            echo "SUBSYSTEM==\"pci\", KERNEL==\"${full}\", ATTR{driver_override}=\"vfio-pci\""
        done < "$PROXMENUX_VFIO_BIND_STATE"
    }
}

# True when the udev rule on disk is the one the state file asks for, so a
# rule removed or edited by hand is written again on the next run.
_proxmenux_vfio_bind_udev_rule_current() {
    if [[ ! -s "$PROXMENUX_VFIO_BIND_STATE" ]]; then
        [[ ! -e "$PROXMENUX_VFIO_BIND_UDEV_RULE" ]]
        return
    fi
    [[ -f "$PROXMENUX_VFIO_BIND_UDEV_RULE" ]] \
        && cmp -s <(_proxmenux_vfio_bind_render_udev_rule) "$PROXMENUX_VFIO_BIND_UDEV_RULE"
}

_proxmenux_vfio_bind_write_udev_rule() {
    # Always nuke the obsolete init-top hook from earlier attempts (if it
    # still exists) so a stale copy in initramfs can't run alongside the
    # udev rule.
    _proxmenux_vfio_bind_cleanup_legacy

    # Regenerates the udev rule file from the current state file.
    # No-op if state file is empty (rule file removed).
    if [[ ! -s "$PROXMENUX_VFIO_BIND_STATE" ]]; then
        rm -f "$PROXMENUX_VFIO_BIND_UDEV_RULE"
        return 0
    fi

    mkdir -p "$(dirname "$PROXMENUX_VFIO_BIND_UDEV_RULE")"
    _proxmenux_vfio_bind_render_udev_rule > "$PROXMENUX_VFIO_BIND_UDEV_RULE"

    udevadm control --reload-rules >/dev/null 2>&1 || true
}

# Cleanup helper: remove the obsolete init-top hook from a prior model.
# Called transparently by _add/_remove so any host that ran the older
# version of this helper self-heals.
_proxmenux_vfio_bind_cleanup_legacy() {
    if [[ -f "$PROXMENUX_VFIO_BIND_LEGACY_HOOK" ]]; then
        rm -f "$PROXMENUX_VFIO_BIND_LEGACY_HOOK"
        [[ -n "${HOST_CONFIG_CHANGED+x}" ]] && HOST_CONFIG_CHANGED=true
    fi
}

_proxmenux_mark_host_config_changed() {
    [[ -n "${HOST_CONFIG_CHANGED+x}" ]] && HOST_CONFIG_CHANGED=true
}

_proxmenux_vfio_bind_has_bdf() {
    local bdf="$1"
    [[ -n "$bdf" && -f "$PROXMENUX_VFIO_BIND_STATE" ]] || return 1
    [[ "$bdf" == 0000:* ]] || bdf="0000:${bdf}"
    grep -qxF "$bdf" "$PROXMENUX_VFIO_BIND_STATE" 2>/dev/null
}

_proxmenux_vfio_bind_has_entries() {
    [[ -s "$PROXMENUX_VFIO_BIND_STATE" ]] \
        && grep -qEv '^[[:space:]]*(#|$)' "$PROXMENUX_VFIO_BIND_STATE" 2>/dev/null
}

_proxmenux_vfio_bind_state_has_vendor() {
    local target_vendor="${1,,}"
    [[ -n "$target_vendor" && -f "$PROXMENUX_VFIO_BIND_STATE" ]] || return 1

    local bdf full vendor_hex
    while IFS= read -r bdf; do
        [[ -z "$bdf" || "$bdf" == \#* ]] && continue
        full="$bdf"
        [[ "$full" == 0000:* ]] || full="0000:${full}"
        vendor_hex=$(cat "${PROXMENUX_SYSFS_ROOT}/bus/pci/devices/${full}/vendor" 2>/dev/null \
            | sed 's/^0x//' | tr '[:upper:]' '[:lower:]')
        [[ "$vendor_hex" == "$target_vendor" ]] && return 0
    done < "$PROXMENUX_VFIO_BIND_STATE"
    return 1
}

_proxmenux_vfio_bind_add_bdfs() {
    # Args: any number of BDFs ("01:00.0" or "0000:01:00.0")
    mkdir -p "$(dirname "$PROXMENUX_VFIO_BIND_STATE")"
    touch "$PROXMENUX_VFIO_BIND_STATE"
    _proxmenux_vfio_bind_cleanup_legacy

    local changed=false bdf normalized
    for bdf in "$@"; do
        [[ -z "$bdf" ]] && continue
        # Normalize to "0000:XX:YY.Z"
        if [[ "$bdf" == 0000:* ]]; then
            normalized="$bdf"
        else
            normalized="0000:${bdf}"
        fi
        if ! grep -qxF "$normalized" "$PROXMENUX_VFIO_BIND_STATE" 2>/dev/null; then
            echo "$normalized" >> "$PROXMENUX_VFIO_BIND_STATE"
            changed=true
        fi
    done
    if $changed || ! _proxmenux_vfio_bind_udev_rule_current; then
        _proxmenux_vfio_bind_write_udev_rule
        _proxmenux_nvidia_vfio_policy_sync || true
        _proxmenux_mark_host_config_changed
    fi
}

_proxmenux_vfio_bind_remove_bdfs() {
    local FUNC_VERSION="1.0"
    pmx_journal_context "_proxmenux_vfio_bind_remove_bdfs" "$FUNC_VERSION"
    # Args: any number of BDFs to remove from the binder list
    [[ -f "$PROXMENUX_VFIO_BIND_STATE" ]] || return 0
    _proxmenux_vfio_bind_cleanup_legacy

    local bdf normalized tmp
    tmp=$(mktemp)
    cp "$PROXMENUX_VFIO_BIND_STATE" "$tmp"
    for bdf in "$@"; do
        [[ -z "$bdf" ]] && continue
        if [[ "$bdf" == 0000:* ]]; then
            normalized="$bdf"
        else
            normalized="0000:${bdf}"
        fi
        sed "\|^${normalized}\$|d" "$tmp" > "${tmp}.next" && mv "${tmp}.next" "$tmp"
    done
    if ! cmp -s "$tmp" "$PROXMENUX_VFIO_BIND_STATE"; then
        pmx_write_file "$PROXMENUX_VFIO_BIND_STATE" < "$tmp"
        rm -f "$tmp"
        _proxmenux_vfio_bind_write_udev_rule
        # If empty, remove state file too (keeps host clean)
        [[ ! -s "$PROXMENUX_VFIO_BIND_STATE" ]] && pmx_remove_file "$PROXMENUX_VFIO_BIND_STATE"
        _proxmenux_nvidia_vfio_policy_sync || true
        _proxmenux_mark_host_config_changed
    else
        rm -f "$tmp"
    fi
}

# Returns 0 if every NVIDIA GPU on this host is registered for VFIO
# passthrough, 1 otherwise. Used to decide whether a global nvidia
# module blacklist is safe (mono-GPU host or all-passthrough case)
# or whether the host still needs the nvidia driver loaded for at
# least one GPU (multi-GPU mixed case).
_proxmenux_all_nvidia_in_vfio() {
    local -a host_nvidia=()
    local d cls vendor bdf
    for d in "${PROXMENUX_SYSFS_ROOT}/bus/pci/devices/"*; do
        [[ -d "$d" ]] || continue
        vendor=$(cat "$d/vendor" 2>/dev/null)
        [[ "$vendor" != "0x10de" ]] && continue
        cls=$(cat "$d/class" 2>/dev/null)
        case "$cls" in
            0x0300*|0x0302*) host_nvidia+=("$(basename "$d")") ;;
        esac
    done
    (( ${#host_nvidia[@]} == 0 )) && return 1

    for bdf in "${host_nvidia[@]}"; do
        _proxmenux_vfio_bind_has_bdf "$bdf" || return 1
    done
    return 0
}

# Apply or remove the auto-managed nvidia blacklist + the nvidia-smi
# udev rule based on whether every host NVIDIA GPU is in VFIO
# passthrough. Returns 0 if anything changed (caller may want to
# rebuild initramfs).
_proxmenux_nvidia_vfio_blacklist_sync() {
    local nvidia_udev_rule="${PROXMENUX_ETC_ROOT}/udev/rules.d/70-nvidia.rules"
    local changed=1

    if _proxmenux_all_nvidia_in_vfio; then
        if [[ ! -f "$PROXMENUX_NVIDIA_VFIO_BLACKLIST" ]]; then
            mkdir -p "$(dirname "$PROXMENUX_NVIDIA_VFIO_BLACKLIST")"
            cat > "$PROXMENUX_NVIDIA_VFIO_BLACKLIST" <<'EOF'
# ProxMenux: every NVIDIA GPU on this host is in VFIO passthrough.
# Block the nvidia module so it doesn't loop trying to claim devices
# already owned by vfio-pci. Removed automatically when any GPU
# returns to the host.
blacklist nvidia
blacklist nvidia_drm
blacklist nvidia_modeset
blacklist nvidia_uvm
EOF
            changed=0
        fi
        # nvidia-smi-on-PCI-event udev rule loops infinitely when nvidia
        # is blacklisted (the RUN+= call fails and re-triggers). Rename
        # it out of the way; the original is preserved with a .proxmenux-
        # disabled suffix so it can be restored cleanly.
        if [[ -f "$nvidia_udev_rule" ]]; then
            mv "$nvidia_udev_rule" "${nvidia_udev_rule}.proxmenux-disabled" 2>/dev/null
            udevadm control --reload-rules >/dev/null 2>&1 || true
            changed=0
        fi
    else
        if [[ -f "$PROXMENUX_NVIDIA_VFIO_BLACKLIST" ]]; then
            rm -f "$PROXMENUX_NVIDIA_VFIO_BLACKLIST"
            changed=0
        fi
        # Some NVIDIA GPU is back on the host — restore the udev rule.
        if [[ -f "${nvidia_udev_rule}.proxmenux-disabled" ]]; then
            mv "${nvidia_udev_rule}.proxmenux-disabled" "$nvidia_udev_rule" 2>/dev/null
            udevadm control --reload-rules >/dev/null 2>&1 || true
            changed=0
        fi
    fi
    return $changed
}

_proxmenux_nvidia_vfio_softdeps_sync() {
    local FUNC_VERSION="1.0"
    pmx_journal_context "_proxmenux_nvidia_vfio_softdeps_sync" "$FUNC_VERSION"
    local changed=1
    mkdir -p "$(dirname "$PROXMENUX_VFIO_CONF")"
    [[ -f "$PROXMENUX_VFIO_CONF" ]] || pmx_write_file "$PROXMENUX_VFIO_CONF" < /dev/null

    local -a softdeps=(
        "softdep nvidia pre: vfio-pci"
        "softdep nvidia_drm pre: vfio-pci"
        "softdep nvidia_modeset pre: vfio-pci"
        "softdep nvidia_uvm pre: vfio-pci"
    )
    local line
    if _proxmenux_vfio_bind_state_has_vendor "10de"; then
        for line in "${softdeps[@]}"; do
            if ! grep -qFx "$line" "$PROXMENUX_VFIO_CONF" 2>/dev/null; then
                echo "$line" | pmx_append_file "$PROXMENUX_VFIO_CONF"
                changed=0
            fi
        done
    else
        for line in "${softdeps[@]}"; do
            if grep -qFx "$line" "$PROXMENUX_VFIO_CONF" 2>/dev/null; then
                pmx_edit_file "$PROXMENUX_VFIO_CONF" "\|^${line}$|d"
                changed=0
            fi
        done
    fi
    return $changed
}

# NVIDIA services are host-wide. They must only be stopped when every
# NVIDIA display controller is assigned to VFIO; on a mixed host they stay
# available for the GPU(s) that remain native. The first transition stores
# the previous service state and later transitions do not overwrite it.
_proxmenux_nvidia_host_services_sync() {
    command -v systemctl >/dev/null 2>&1 || return 1

    local changed=1 svc was_enabled was_active enabled active
    local -a services=(
        "nvidia-persistenced.service"
        "nvidia-powerd.service"
        "nvidia-fabricmanager.service"
    )

    if [[ "$PROXMENUX_NVIDIA_SERVICE_LEGACY_STATE" != "$PROXMENUX_NVIDIA_SERVICE_STATE" \
        && -f "$PROXMENUX_NVIDIA_SERVICE_LEGACY_STATE" ]]; then
        mkdir -p "$(dirname "$PROXMENUX_NVIDIA_SERVICE_STATE")"
        if [[ ! -f "$PROXMENUX_NVIDIA_SERVICE_STATE" ]]; then
            mv "$PROXMENUX_NVIDIA_SERVICE_LEGACY_STATE" \
                "$PROXMENUX_NVIDIA_SERVICE_STATE" 2>/dev/null || true
        else
            rm -f "$PROXMENUX_NVIDIA_SERVICE_LEGACY_STATE"
        fi
        rmdir "$(dirname "$PROXMENUX_NVIDIA_SERVICE_LEGACY_STATE")" \
            >/dev/null 2>&1 || true
    fi

    if _proxmenux_all_nvidia_in_vfio; then
        mkdir -p "$(dirname "$PROXMENUX_NVIDIA_SERVICE_STATE")"
        if [[ ! -f "$PROXMENUX_NVIDIA_SERVICE_STATE" ]]; then
            local tmp
            tmp=$(mktemp)
            for svc in "${services[@]}"; do
                was_enabled=0
                was_active=0
                systemctl is-enabled --quiet "$svc" 2>/dev/null && was_enabled=1
                systemctl is-active --quiet "$svc" 2>/dev/null && was_active=1
                if (( was_enabled == 1 || was_active == 1 )); then
                    echo "${svc} enabled=${was_enabled} active=${was_active}" >> "$tmp"
                fi
            done
            if [[ -s "$tmp" ]]; then
                mv "$tmp" "$PROXMENUX_NVIDIA_SERVICE_STATE"
            else
                rm -f "$tmp"
            fi
        fi

        for svc in "${services[@]}"; do
            if systemctl is-active --quiet "$svc" 2>/dev/null; then
                systemctl stop "$svc" >/dev/null 2>&1 || true
                changed=0
            fi
            if systemctl is-enabled --quiet "$svc" 2>/dev/null; then
                systemctl disable "$svc" >/dev/null 2>&1 || true
                changed=0
            fi
        done
    elif [[ -f "$PROXMENUX_NVIDIA_SERVICE_STATE" ]]; then
        while IFS= read -r line; do
            [[ -z "$line" ]] && continue
            svc=${line%% *}
            enabled=$(printf '%s\n' "$line" | sed -nE 's/.*enabled=([01]).*/\1/p')
            active=$(printf '%s\n' "$line" | sed -nE 's/.*active=([01]).*/\1/p')
            [[ "$enabled" == "1" ]] && systemctl enable "$svc" >/dev/null 2>&1 || true
            [[ "$active" == "1" ]] && systemctl start "$svc" >/dev/null 2>&1 || true
        done < "$PROXMENUX_NVIDIA_SERVICE_STATE"
        rm -f "$PROXMENUX_NVIDIA_SERVICE_STATE"
        changed=0
    fi
    return $changed
}

_proxmenux_nvidia_component_status_sync() {
    declare -F update_component_status >/dev/null 2>&1 || return 1

    local status_file="${BASE_DIR:-/usr/local/share/proxmenux}/components_status.json"
    local version="" status="installed" patched=false metadata='{"patched":false}'
    if command -v nvidia-smi >/dev/null 2>&1; then
        version=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null \
            | head -1 | tr -d '[:space:]')
    fi
    if [[ -z "$version" && -f "$status_file" ]] && command -v jq >/dev/null 2>&1; then
        version=$(jq -r '.nvidia_driver.version // ""' "$status_file" 2>/dev/null)
    fi
    if [[ -f "$status_file" ]] && command -v jq >/dev/null 2>&1; then
        patched=$(jq -r '.nvidia_driver.patched // false' "$status_file" 2>/dev/null)
        [[ "$patched" == "true" ]] && metadata='{"patched":true}'
    fi
    _proxmenux_all_nvidia_in_vfio && status="vfio_passthrough"
    update_component_status "nvidia_driver" "$status" "$version" "gpu" \
        "$metadata" >/dev/null 2>&1 || true
}

_proxmenux_nvidia_vfio_policy_sync() {
    local changed=1
    _proxmenux_nvidia_vfio_blacklist_sync && changed=0
    _proxmenux_nvidia_vfio_softdeps_sync && changed=0
    _proxmenux_nvidia_host_services_sync && changed=0
    _proxmenux_nvidia_component_status_sync || true
    (( changed == 0 )) && _proxmenux_mark_host_config_changed
    return $changed
}

# Convert legacy vendor:device NVIDIA entries into exact BDF entries before
# removing the old IDs. This preserves the previous host state even when two
# GPUs share the same model/PCI ID, while allowing subsequent selective
# restore of one GPU without releasing the others.
_proxmenux_vfio_bind_migrate_legacy_nvidia_ids() {
    [[ -f "$PROXMENUX_VFIO_CONF" ]] || return 1
    local ids_part
    ids_part=$(grep '^options vfio-pci ids=' "$PROXMENUX_VFIO_CONF" 2>/dev/null \
        | head -1 | grep -oE 'ids=[^[:space:]]+' | sed 's/^ids=//' | tr '[:upper:]' '[:lower:]')
    [[ -n "$ids_part" ]] || return 1

    local -a ids=() matched_ids=() bdfs=()
    IFS=',' read -ra ids <<< "$ids_part"
    local path vendor device class token existing
    for path in "${PROXMENUX_SYSFS_ROOT}/bus/pci/devices/"*; do
        [[ -d "$path" ]] || continue
        vendor=$(cat "$path/vendor" 2>/dev/null | sed 's/^0x//' | tr '[:upper:]' '[:lower:]')
        [[ "$vendor" == "10de" ]] || continue
        class=$(cat "$path/class" 2>/dev/null)
        [[ "$class" == 0x0600* || "$class" == 0x0604* ]] && continue
        device=$(cat "$path/device" 2>/dev/null | sed 's/^0x//' | tr '[:upper:]' '[:lower:]')
        token="${vendor}:${device}"
        for existing in "${ids[@]}"; do
            [[ "$existing" == "$token" ]] || continue
            bdfs+=("$(basename "$path")")
            if [[ " ${matched_ids[*]} " != *" ${token} "* ]]; then
                matched_ids+=("$token")
            fi
            break
        done
    done
    (( ${#matched_ids[@]} > 0 )) || return 1

    (( ${#bdfs[@]} > 0 )) && _proxmenux_vfio_bind_add_bdfs "${bdfs[@]}"
    if _clean_vfio_conf_ids "${matched_ids[@]}"; then
        _proxmenux_mark_host_config_changed
    fi
    _proxmenux_nvidia_vfio_policy_sync || true
    return 0
}

# ──────────────────────────────────────────────────────────────────────
# Auto-migrate hosts that ran the previous (broken) global-blacklist
# model. Idempotent, safe if nothing matches. Removes the global kill-
# switches so the nvidia module can load again for the GPU(s) NOT being
# passed through.
# ──────────────────────────────────────────────────────────────────────
_proxmenux_nvidia_migrate_legacy_blacklist() {
    local FUNC_VERSION="1.0"
    pmx_journal_context "_proxmenux_nvidia_migrate_legacy_blacklist" "$FUNC_VERSION"
    local changed=false
    local blacklist_file="${PROXMENUX_ETC_ROOT}/modprobe.d/blacklist.conf"
    local nvidia_blacklist="${PROXMENUX_ETC_ROOT}/modprobe.d/nvidia-blacklist.conf"
    local udev_disabled="${PROXMENUX_ETC_ROOT}/udev/rules.d/70-nvidia.rules.proxmenux-disabled"
    local udev_rules="${PROXMENUX_ETC_ROOT}/udev/rules.d/70-nvidia.rules"
    local modules_load_disabled="${PROXMENUX_ETC_ROOT}/modules-load.d/nvidia-vfio.conf.proxmenux-disabled-vfio"
    local modules_load_active="${PROXMENUX_ETC_ROOT}/modules-load.d/nvidia-vfio.conf"

    if [[ -f "$blacklist_file" ]] && grep -qE '^blacklist (nvidia|nvidia_drm|nvidia_modeset|nvidia_uvm|nvidiafb)$' "$blacklist_file"; then
        pmx_edit_file "$blacklist_file" \
            -e '/^blacklist nvidia$/d' \
            -e '/^blacklist nvidia_drm$/d' \
            -e '/^blacklist nvidia_modeset$/d' \
            -e '/^blacklist nvidia_uvm$/d' \
            -e '/^blacklist nvidiafb$/d'
        changed=true
    fi

    if [[ -f "$nvidia_blacklist" ]]; then
        pmx_remove_file "$nvidia_blacklist"
        changed=true
    fi

    if [[ -f "$udev_disabled" ]]; then
        if pmx_write_file "$udev_rules" < "$udev_disabled"; then
            chmod --reference="$udev_disabled" "$udev_rules" 2>/dev/null || true
            chown --reference="$udev_disabled" "$udev_rules" 2>/dev/null || true
            pmx_remove_file "$udev_disabled" || true
        fi
        udevadm control --reload-rules >/dev/null 2>&1 || true
        changed=true
    fi

    if [[ -f "$modules_load_disabled" ]]; then
        if pmx_write_file "$modules_load_active" < "$modules_load_disabled"; then
            chmod --reference="$modules_load_disabled" "$modules_load_active" 2>/dev/null || true
            chown --reference="$modules_load_disabled" "$modules_load_active" 2>/dev/null || true
            pmx_remove_file "$modules_load_disabled" || true
        fi
        changed=true
    fi

    if _proxmenux_vfio_bind_migrate_legacy_nvidia_ids; then
        changed=true
    fi

    _proxmenux_nvidia_vfio_policy_sync || true

    if $changed; then
        _proxmenux_mark_host_config_changed
        if declare -F msg_ok >/dev/null 2>&1; then
            msg_ok "$(declare -F translate >/dev/null 2>&1 && translate 'Migrated legacy ProxMenux NVIDIA blacklist state — module will reload after reboot' || echo 'Migrated legacy ProxMenux NVIDIA blacklist state — module will reload after reboot')"
        else
            echo "[OK] Migrated legacy ProxMenux NVIDIA blacklist state — module will reload after reboot"
        fi
    fi
}

# Return the kernel driver bound to a PCI slot, or empty if none.
_pci_driver_of() {
  local pci="$1"
  [[ -z "$pci" ]] && return
  local pci_full="$pci"
  [[ "$pci_full" != 0000:* ]] && pci_full="0000:${pci_full}"
  local link="${PROXMENUX_SYSFS_ROOT}/bus/pci/devices/${pci_full}/driver"
  [[ -L "$link" ]] && basename "$(readlink "$link")"
}

# Remove one or more `vid:did` tokens from the `ids=` list in
# /etc/modprobe.d/vfio.conf. Preserves any remaining tokens and any
# trailing options on the line. Returns 0 when the file changes.
_clean_vfio_conf_ids() {
  local vfio_conf="$PROXMENUX_VFIO_CONF"
  [[ ! -f "$vfio_conf" ]] && return 1
  local -a targets=("$@")
  [[ ${#targets[@]} -eq 0 ]] && return 1
  local before after tmp
  before=$(cat "$vfio_conf")
  tmp=$(mktemp)
  awk -v targets="${targets[*]}" '
    BEGIN {
      n = split(targets, a, " ")
      for (i = 1; i <= n; i++) drop[tolower(a[i])] = 1
    }
    /^options vfio-pci ids=/ {
      pre = ""; ids = ""; post = ""
      match($0, /ids=[^ \t]+/)
      pre  = substr($0, 1, RSTART - 1)
      idsp = substr($0, RSTART, RLENGTH)
      post = substr($0, RSTART + RLENGTH)
      sub(/^ids=/, "", idsp)
      m = split(idsp, tok, ",")
      out = ""
      for (i = 1; i <= m; i++) {
        t = tok[i]
        if (!(tolower(t) in drop)) {
          out = (out == "" ? t : out "," t)
        }
      }
      if (out == "") next
      print pre "ids=" out post
      next
    }
    { print }
  ' "$vfio_conf" > "$tmp"
  after=$(cat "$tmp")
  if [[ "$before" == "$after" ]]; then
    rm -f "$tmp"
    return 1
  fi
  mv "$tmp" "$vfio_conf"
  return 0
}
