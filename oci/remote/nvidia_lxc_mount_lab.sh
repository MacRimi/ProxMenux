#!/bin/bash
# Experimental native LXC mount hook: PVE devN owns device creation/cgroups.
set -euo pipefail
[[ ${LXC_HOOK_TYPE:-${3:-}} == mount ]] || exit 1
[[ ${LXC_HOOK_SECTION:-${2:-}} == lxc ]] || exit 1
[[ ${NVIDIA_VISIBLE_DEVICES:-void} != void && -n ${NVIDIA_VISIBLE_DEVICES:-} ]] || exit 0
[[ -n ${LXC_ROOTFS_MOUNT:-} && -d $LXC_ROOTFS_MOUNT ]] || exit 1
# Do not use this hook outside an unprivileged user namespace.
awk '$1 == 0 && $2 == 0 && $3 == 4294967295 {exit 1}' /proc/self/uid_map || exit 1
# Same process-only transition used by the upstream LXC NVIDIA mount hook.
# Fail closed if it is denied; do not disable host or container AppArmor.
if [[ -d /sys/kernel/security/apparmor ]]; then
  printf 'changeprofile unconfined\n' > /proc/self/attr/current
fi
args=(--no-cgroups --no-devbind --ldconfig=@/usr/sbin/ldconfig)
args+=("--device=${NVIDIA_VISIBLE_DEVICES}")
capabilities=${NVIDIA_DRIVER_CAPABILITIES:-utility}
[[ $capabilities != all ]] || capabilities=compute,utility,video,graphics,display,compat32
graphics=0
while [[ -n $capabilities ]]; do
  capability=${capabilities%%,*}
  if [[ $capabilities == *,* ]]; then capabilities=${capabilities#*,}; else capabilities=; fi
  [[ $capability != graphics ]] || graphics=1
  case "$capability" in
    compute|utility|video|graphics|display|compat32) args+=("--${capability}") ;;
    *) printf 'Unsupported NVIDIA capability: %s\n' "$capability" >&2; exit 1 ;;
  esac
done
for requirement in $(compgen -e NVIDIA_REQUIRE_ || true); do
  args+=("--require=${!requirement}")
done
# nvidia-container-cli leaves out the files that tell the Vulkan and EGL
# loaders to use the driver. Mounts the first the host has of a list; nothing
# here stops the container.
mount_manifest() {
  local host='' root path source='' target
  root=$(readlink -m "$LXC_ROOTFS_MOUNT") || return 0
  for path in "$@"; do
    # The image brings its own.
    [[ ! -s $root$path ]] || return 0
    [[ -n $source || ! -f $host$path ]] || source=$path
  done
  [[ -n $source ]] || return 0
  target=$(readlink -m "$root$source") || return 0
  [[ $target == "$root"/* ]] || return 0
  if [[ ! -e $target ]]; then
    (umask 022; mkdir -p "${target%/*}" && : >"$target") || return 0
  fi
  mount --bind "$host$source" "$target" || return 0
  # Refused or not, only the root of the host can write to the file.
  mount -o remount,bind,ro "$target" || return 0
}
if ((graphics)); then
  manifest_names=(nvidia_icd.json "nvidia_icd.$(uname -m).json")
  mount_manifest "${manifest_names[@]/#//etc/vulkan/icd.d/}" "${manifest_names[@]/#//usr/share/vulkan/icd.d/}" || true
  mount_manifest /etc/glvnd/egl_vendor.d/10_nvidia.json /usr/share/glvnd/egl_vendor.d/10_nvidia.json || true
fi
exec nvidia-container-cli --user configure "${args[@]}" "$LXC_ROOTFS_MOUNT"
