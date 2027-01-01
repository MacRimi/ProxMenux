// A container created from an OCI image is shown, counted and filtered as
// OCI, apart from the other LXC.
export interface GuestTypeSource {
  type?: string
  update_check?: { is_oci_lxc?: boolean } | null
}

export function isOciGuest(vm: GuestTypeSource): boolean {
  return vm.type === "lxc" && Boolean(vm.update_check?.is_oci_lxc)
}

// The name and colours of each type, the same on every page.
export const GUEST_TYPES = {
  oci: {
    label: "OCI",
    color: "bg-orange-500/10 text-orange-500 border-orange-500/20",
    text: "text-orange-600 dark:text-orange-400",
    link: "bg-orange-500/10 hover:bg-orange-500/20 border-orange-500/20 text-orange-600 dark:text-orange-400",
  },
  lxc: {
    label: "LXC",
    color: "bg-cyan-500/10 text-cyan-500 border-cyan-500/20",
    text: "text-cyan-600 dark:text-cyan-400",
    link: "bg-cyan-500/10 hover:bg-cyan-500/20 border-cyan-500/20 text-cyan-600 dark:text-cyan-400",
  },
  vm: {
    label: "VM",
    color: "bg-purple-500/10 text-purple-500 border-purple-500/20",
    text: "text-purple-600 dark:text-purple-400",
    link: "bg-purple-500/10 hover:bg-purple-500/20 border-purple-500/20 text-purple-600 dark:text-purple-400",
  },
}

export function guestTypeStyle(vm: GuestTypeSource) {
  return GUEST_TYPES[isOciGuest(vm) ? "oci" : vm.type === "lxc" ? "lxc" : "vm"]
}

// Shorten OCI references only. OS names can contain slashes (e.g. GNU/Linux).
export function guestImageOs(vm: GuestTypeSource & {
  image_os?: string | null
  app_watches?: { installed_via?: string | null }[]
}): string | undefined {
  const value = vm.image_os?.trim()
  if (!value) return undefined
  // A registered OCI image can precede the first update check.
  if (!isOciGuest(vm) && !(vm.type === "lxc" && vm.app_watches?.some(app => app.installed_via === "oci_image"))) return value
  const repository = value.split("@", 1)[0]
  return repository.slice(repository.lastIndexOf("/") + 1) || undefined
}
