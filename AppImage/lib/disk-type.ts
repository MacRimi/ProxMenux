// Shared classifier for physical-disk type. Lives here because the
// Storage page and the Hardware page used to ship their own copies
// and silently drifted — old SSDs (e.g. OCZ-SOLID2) that don't expose
// a SMART rotation rate fell through Hardware's HDD-as-default branch
// and got mislabelled, while the Storage page got it right.
//
// Backend convention for `rotation_rate`:
//   undefined / null / 0  → SSD (no platters reported)
//   -1                     → HDD detected via /sys rotational flag,
//                            but the drive doesn't expose RPM
//   > 0                    → HDD with known RPM
//   string "Solid State"   → SSD (smartctl wording on a few vendors)
//
// `media_kind` ("eMMC" | "SD") comes from the kernel's MMC core and wins
// over the rotation: those cards are flash but not SSDs.

export type DiskType = "NVMe" | "SSD" | "HDD" | "eMMC" | "SD"

export function getDiskType(
  diskName: string,
  rotationRate: number | string | null | undefined,
  mediaKind?: string | null,
): DiskType {
  if (mediaKind === "eMMC" || mediaKind === "SD") return mediaKind
  if (diskName.startsWith("nvme")) return "NVMe"
  if (rotationRate === -1) return "HDD"
  if (typeof rotationRate === "string") {
    if (rotationRate.includes("Solid State")) return "SSD"
    const parsed = Number.parseInt(rotationRate, 10)
    if (Number.isNaN(parsed) || parsed === 0) return "SSD"
    return "HDD"
  }
  if (rotationRate == null || rotationRate === 0) return "SSD"
  return "HDD"
}

// Flash cards share the SSD temperature thresholds.
export function diskTemperatureClass(type: DiskType): "NVMe" | "SSD" | "HDD" {
  return type === "eMMC" || type === "SD" ? "SSD" : type
}

// eMMC and SD cards report no SMART data: no SMART test, no SMART history.
export function diskHasSmart(type: DiskType): boolean {
  return type !== "eMMC" && type !== "SD"
}

const DISK_TYPE_BADGE_CLASS: Record<DiskType, string> = {
  NVMe: "bg-purple-500/10 text-purple-500 border-purple-500/20",
  SSD: "bg-cyan-500/10 text-cyan-500 border-cyan-500/20",
  HDD: "bg-blue-500/10 text-blue-500 border-blue-500/20",
  eMMC: "bg-teal-500/10 text-teal-500 border-teal-500/20",
  SD: "bg-pink-500/10 text-pink-500 border-pink-500/20",
}

// Badge for a disk type, the same colours on every page.
export function diskTypeBadge(type: DiskType, nvmeLabel = "NVMe"): { className: string; label: string } {
  return { className: DISK_TYPE_BADGE_CLASS[type], label: type === "NVMe" ? nvmeLabel : type }
}
