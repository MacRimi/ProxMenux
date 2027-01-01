import { fetchApi } from "@/lib/api-config"

export interface Temperature {
  name: string
  name_key?: string // translation key for fixed names (Motherboard/Chipset, PCI Device...)
  original_name?: string
  current: number
  high?: number
  critical?: number
  adapter?: string
  adapter_generic?: boolean // the adapter text names no real bus (device-tree boards)
  type?: "cpu" | "gpu" | "nvme" | "hdd" | "ssd" | "storage" | "pci" | "other"
  device?: string
  devices?: string[]
  model?: string
  serial?: string
  processor?: number // with several processors, the one a CPU reading belongs to (1, 2...)
}

export interface PowerMeter {
  name: string
  watts: number
  adapter?: string
  source?: string
  scope?: PowerScope
  input_voltage?: number | null
}

// What a measured power value covers, most complete first.
export type PowerScope = "system" | "ups" | "cpu" | "soc" | "gpu" | "sensor"

export interface PowerSource {
  id: string
  kind: "ipmi" | "sensor" | "ups" | "rapl" | "pmic"
  scope: PowerScope
  watts: number
  label: string
  chip?: string
  name?: string
  model?: string | null
  input_voltage?: number | null
}

// Voltage alarms the hardware reports for its own supply (hwmon).
export interface SupplyVoltage {
  state: "ok" | "undervoltage" | "overvoltage"
  sources: Array<{ chip: string; channel: string; label: string; alarm: string; active: boolean }>
}

export interface NetworkInterface {
  name: string
  type: string
  speed?: string
  status?: string
}

export interface StorageDevice {
  name: string
  type: string
  size?: string
  model?: string
  driver?: string
  interface?: string
  serial?: string
  family?: string
  firmware?: string
  rotation_rate?: number | string
  form_factor?: string
  sata_version?: string
  pcie_gen?: string // e.g., "PCIe 4.0"
  pcie_width?: string // e.g., "x4"
  pcie_max_gen?: string // Maximum supported PCIe generation
  pcie_max_width?: string // Maximum supported PCIe lanes
  sas_version?: string // e.g., "SAS-3"
  sas_speed?: string // e.g., "12Gb/s"
  link_speed?: string // Generic link speed info
  controller_slot?: string | null // PCI slot of the controller, matches PCIDevice.slot
  media_kind?: string | null // "eMMC" | "SD" for a card bound by the MMC core
}

export interface PCIDevice {
  slot: string
  type: string
  device: string
  vendor: string
  class: string
  network_subtype?: string
  interfaces?: string[] // network interfaces backed by this function
  sdevice?: string // Subsystem device name, e.g. "HBA 9400-16i"
  driver?: string
  kernel_module?: string
  irq?: string
  memory_address?: string
  link_speed?: string
  capabilities?: string[]
  gpu_memory?: string
  gpu_driver_version?: string
  gpu_cuda_version?: string
  gpu_compute_capability?: string
  gpu_power_draw?: string
  gpu_temperature?: number
  gpu_utilization?: number
  gpu_memory_used?: string
  gpu_memory_total?: string
  gpu_clock_speed?: string
  gpu_memory_clock?: string
}

export interface Fan {
  name: string
  original_name?: string
  speed: number
  unit: string
  adapter?: string
}

export interface PowerSupply {
  name: string
  watts: number
  status?: string
}

export interface UPS {
  name: string
  host?: string
  is_remote?: boolean
  connection_type?: string
  status: string
  model?: string
  manufacturer?: string
  serial?: string
  device_type?: string
  firmware?: string
  driver?: string
  battery_charge?: string
  battery_charge_raw?: number
  battery_voltage?: string
  battery_date?: string
  time_left?: string
  time_left_seconds?: number
  load_percent?: string
  load_percent_raw?: number
  input_voltage?: string
  input_frequency?: string
  output_voltage?: string
  output_frequency?: string
  real_power?: string
  apparent_power?: string
  [key: string]: any
}

export interface CoralTPU {
  type: "pcie" | "usb"
  name: string
  vendor: string
  vendor_id: string
  device_id: string
  slot?: string           // PCIe only, e.g. "0000:0c:00.0"
  bus_device?: string     // USB only, e.g. "002:007"
  form_factor?: string    // "M.2 / Mini PCIe (x1)" | "USB Accelerator" | ...
  interface_speed?: string // "PCIe 2.5GT/s x1" | "USB 3.0" | ...
  kernel_driver?: string | null
  usb_driver?: string | null
  kernel_modules?: {
    gasket: boolean
    apex: boolean
  }
  device_nodes?: string[]
  edgetpu_runtime?: string
  programmed?: boolean     // USB only: runtime has interacted with the device
  drivers_ready: boolean
  // Thermal data — PCIe/M.2 only (apex driver). Always null for USB Coral.
  temperature?: number | null           // °C current die temperature
  temperature_trips?: number[] | null   // trip_point0/1/2_temp, ordered warn→critical
  thermal_warnings?: Array<{
    name: string                        // e.g. "hw_temp_warn1"
    threshold_c: number | null
    enabled: boolean
  }> | null
}

export interface UsbDevice {
  bus_device: string       // "002:007"
  vendor_id: string        // "18d1"
  product_id: string       // "9302"
  vendor: string
  name: string
  class_code: string       // "ff"
  class_label: string      // "Vendor Specific", "HID", "Mass Storage", ...
  speed_mbps: number
  speed_label: string      // "USB 3.0" | "USB 2.0" | ...
  serial?: string
  driver?: string
}

export interface GPU {
  slot: string // PCI slot, or "platform:<device>" for an SoC GPU
  name: string
  vendor: string
  type: string
  bus?: "platform" // set for SoC GPUs, which are not PCI devices
  compatible?: string
  drm_nodes?: string[]
  render?: boolean
  pci_class?: string
  pci_driver?: string
  pci_kernel_module?: string
  driver_version?: string
  memory_total?: string
  memory_used?: string
  memory_free?: string
  temperature?: number
  // SoC GPUs: whether the reading is a zone of the GPU or of the whole SoC
  temperature_source?: "gpu" | "soc"
  power_draw?: string
  power_limit?: string
  utilization_gpu?: number
  utilization_memory?: number
  // System memory the GPU shares: the GTT on AMD (total, used, free) or what
  // an Intel GPU holds in system memory (used only).
  shared_memory_total?: string
  shared_memory_used?: string
  shared_memory_free?: string
  utilization_shared_memory?: number
  clock_graphics?: string
  clock_graphics_max?: string
  clock_memory?: string
  engine_render?: number
  engine_blitter?: number
  engine_video?: number
  engine_video_enhance?: number
  // SoC GPUs: the busy share of each queue or engine the driver reports
  engines?: Array<{ name: string; utilization: number }>
  pcie_gen?: string
  pcie_width?: string
  fan_speed?: number
  fan_unit?: string
  processes?: Array<{
    pid: string
    name: string
    memory: string
  }>
  has_monitoring_tool?: boolean
  note?: string
  // SR-IOV state — populated from sysfs (physfn symlink + sriov_{num,total}vfs).
  // "vf"         — this slot is a Virtual Function; sriov_physfn is its PF.
  // "pf-active"  — this slot is a Physical Function with sriov_vf_count > 0.
  // "pf-idle"    — SR-IOV capable PF but no VFs currently active.
  // "none"       — not involved in SR-IOV.
  sriov_role?: "vf" | "pf-active" | "pf-idle" | "none"
  sriov_physfn?: string
  sriov_vf_count?: number
  sriov_totalvfs?: number
  // SR-IOV detail — only populated by the /api/gpu/<slot>/realtime endpoint
  // when the modal is open (scanning guest configs is too expensive for the
  // hardware snapshot path).
  sriov_vfs?: SriovVfDetail[]        // filled when role === "pf-active"
  sriov_consumer?: SriovConsumer | null  // filled when role === "vf"
  // ProxMenux SR-IOV state of the Intel iGPU PF (00:02.0), absent elsewhere.
  sriov_intel?: IntelSriovStatus
}

export type IntelSriovHealth = "active" | "pending_reboot" | "inactive_driver" | "vf_failed" | "not_configured"

export interface IntelSriovStatus {
  managed: boolean                   // enabled by ProxMenux (state file for this PF)
  supported: boolean
  reason: "" | "arch" | "pbs" | "platform" | "no_sriov" | "kernel"
  platform: string                   // e.g. "Alder Lake-P", "" when not listed
  verified: boolean                  // platform verified by ProxMenux
  device_id: string
  pf_driver: string                  // "i915", "xe", "vfio-pci" or ""
  total_vfs: number
  configured_vfs: number
  active_vfs: number
  health: IntelSriovHealth
  kernel?: string                    // running kernel release
  min_kernel?: string                // e.g. "7.0", from intel_igpu_sriov.sh
  kernel_too_old?: boolean           // running kernel below min_kernel
  // Realtime endpoint only: a VM takes the whole iGPU.
  pf_passthrough?: boolean
  pf_passthrough_vmid?: string | null
  template_vmids?: string[]          // VM templates, left out of the VF picker
}

export interface SriovVfDetail {
  bdf: string                        // e.g. "0000:00:02.1"
  driver: string                     // current kernel driver (i915, vfio-pci, ...)
  render_node: string                // "" when the VF does not expose a DRM node
  consumer: SriovConsumer | null     // which guest is using this VF, if any
}

export interface SriovConsumer {
  type: "vm" | "lxc"
  id: string                         // VMID or CTID
  name: string                       // VM name / LXC hostname
  running: boolean
}

export interface DiskHardwareInfo {
  type?: string
  driver?: string
  interface?: string
  model?: string
  serial?: string
  family?: string
  firmware?: string
  rotation_rate?: string
  form_factor?: string
  sata_version?: string
}

// A network interface backed by a real device, PCI or not.
export interface NetworkAdapter {
  name: string
  mac?: string
  state?: string
  speed_mbps?: number | null
  driver?: string
  pci?: string // sysfs device name: PCI address or platform device
  bus?: string // "pci", "usb", "platform", "sdio"...
  pci_slot?: string
  compatible?: string
  model?: string // readable device-tree model, e.g. "RP1 GEM"
  vendor?: string
  wireless?: boolean
}

export interface NetworkHardwareInfo {
  driver?: string
  kernel_modules?: string
  subsystem?: string
  max_link_speed?: string
  max_link_width?: string
  current_link_speed?: string
  current_link_width?: string
  interface_name?: string
  interface_speed?: string
  mac_address?: string
}

// Installed memory from the most detailed source the hardware publishes.
export interface MemorySummary {
  usable_bytes?: number | null
  installed_bytes?: number | null
  source?: "smbios" | "edac" | "device-tree" | null
  type?: string | null
  speed?: string | null
  error_correction?: string | null
  slots_total?: number | null
  slots_empty?: number | null
  // Sum of the Maximum Capacity of the system memory arrays.
  max_capacity_bytes?: number | null
  // Every slot, empty ones with size 0; cpu and channel when the slot
  // names carry them.
  slots?: MemorySlot[]
}

export interface MemorySlot {
  slot: string
  size: number
  cpu: number | null
  channel: string | null
}

export interface MemoryModule {
  slot: string
  size?: number | string
  type?: string
  speed?: string
  configured_speed?: string
  max_speed?: string
  manufacturer?: string
  voltage?: string
  form_factor?: string
  part_number?: string
  registered?: boolean
  rank?: number
  cpu?: number | null
  channel?: string | null
}

export interface ZramDevice {
  name: string
  active: boolean
  capacity_bytes: number
  swap_used_bytes: number
  original_bytes: number
  compressed_bytes: number
  memory_used_bytes: number
  algorithm: string | null
  // null while too little is stored for the figures to mean anything
  compression_ratio: number | null
  saved_bytes: number | null
  backing_device: string | null
  backing_file: string | null
  written_back_bytes: number | null
}

export interface ZramMetrics {
  available: boolean
  devices: ZramDevice[]
}

export interface HardwareData {
  cpu?: {
    model?: string
    cores_per_socket?: number
    sockets?: number
    total_threads?: number
    l1d_cache?: string
    l1i_cache?: string
    l2_cache?: string
    l3_cache?: string
    virtualization?: string
    min_mhz?: number
    max_mhz?: number
  }
  motherboard?: {
    manufacturer?: string
    model?: string
    soc?: string
    bios?: {
      vendor?: string
      version?: string
      date?: string
    }
  }
  memory_modules?: MemoryModule[]
  memory?: MemorySummary
  zram?: ZramMetrics
  temperatures?: Temperature[]
  batteries?: {
    name: string
    manufacturer: string
    model: string
    status: "charging" | "discharging" | "full" | "idle" | "unknown"
    capacity: number | null
    external: boolean | null
    runtime: number | null
    health: number | null
    cycles: number | null
  }[]
  power_meter?: PowerMeter
  power_sources?: PowerSource[]
  supply_voltage?: SupplyVoltage | null
  network_cards?: NetworkInterface[]
  storage_devices?: StorageDevice[]
  pci_devices?: PCIDevice[]
  network_adapters?: NetworkAdapter[]
  gpus?: GPU[]
  fans?: Fan[]
  power_supplies?: PowerSupply[]
  ups?: UPS | UPS[]
  upsmon?: null | { error: true } | {
    service: "active" | "inactive" | "failed" | "missing" | "unknown"
    partial: boolean
    settings: { MINSUPPLIES?: number; HOSTSYNC?: number; FINALDELAY?: number }
    sources: Record<string, { role: "primary" | "secondary"; power: number; reading: boolean }>
  }
  coral_tpus?: CoralTPU[]
  usb_devices?: UsbDevice[]
}

export const fetcher = async (url: string) => {
  // Extract just the endpoint from the URL if it's a full URL
  const endpoint = url.startsWith("http") ? new URL(url).pathname : url
  return fetchApi(endpoint)
}
