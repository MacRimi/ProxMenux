// Both events go in the same tick: `changeTab` switches the outer tab
// (dashboard-level) and the second one tells VirtualMachines, which is
// always mounted, which guest to open and on which inner tab to land.
export function openLxcModalOnAppTab(vmid: number, tab: "app" | "updates" = "app") {
  window.dispatchEvent(new CustomEvent("changeTab", { detail: { tab: "vms" } }))
  window.dispatchEvent(new CustomEvent("openLxcAppModal", { detail: { vmid, tab } }))
}

// A QEMU guest lands on the Status tab: it has no App tab.
export function openVmModalOnStatusTab(vmid: number) {
  window.dispatchEvent(new CustomEvent("changeTab", { detail: { tab: "vms" } }))
  window.dispatchEvent(new CustomEvent("openVmStatusModal", { detail: { vmid } }))
}
