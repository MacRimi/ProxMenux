// A container created from an OCI image is shown, counted and filtered as
// OCI, apart from the other LXC.
export interface GuestTypeSource {
  type?: string
  update_check?: { is_oci_lxc?: boolean } | null
}

export function isOciGuest(vm: GuestTypeSource): boolean {
  return vm.type === "lxc" && Boolean(vm.update_check?.is_oci_lxc)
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
