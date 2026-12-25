"use client"

import { useState, useEffect, useRef } from "react"
import useSWR from "swr"
import { Card, CardContent, CardHeader, CardTitle } from "./ui/card"
import { Progress } from "./ui/progress"
import { ZfsPoolSummary, type ZfsPoolTotals } from "./zfs-pool-totals"
import { Badge } from "./ui/badge"
import { Cpu, MemoryStick, Thermometer, Server, Zap, AlertCircle, HardDrive, Network, ChevronRight, Database } from "lucide-react"
import { DatastoreUsageRow, type PBSDatastore } from "./pbs-datastore-usage"
import { PBSProblemMessage } from "./pbs-problem-message"
import { pbsDiagnostic } from "../lib/pbs-messages"
import { NodeMetricsCharts } from "./node-metrics-charts"
import { NetworkTrafficChart } from "./network-traffic-chart"
import { TemperatureDetailModal } from "./temperature-detail-modal"
import { ProcessDetailModal } from "./process-detail-modal"
import { AvailableUpdatesModal } from "./available-updates-modal"
import { CheckHostUpdatesButton, HostUpdatesCheckMessage, useHostUpdatesCheck } from "./check-host-updates"
import type { HostUpdatesCheckResult } from "../lib/host-updates-check"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select"
import { fetchApi } from "../lib/api-config"
import { formatNetworkTraffic, getNetworkUnit } from "../lib/format-network"
import { formatStorage } from "../lib/utils"
import { getCountFormKey, useI18n, useT } from "../lib/i18n/provider"
import { isOciGuest } from "../lib/guest-type"
import { cpuTempLevel, TEMP_LEVEL_HEX } from "../lib/health-thresholds"
import { Area, AreaChart, ResponsiveContainer } from "recharts"

interface TempDataPoint {
  timestamp: number
  value: number
}

interface SystemData {
  cpu_usage: number
  cpu_user?: number  // preview restyle
  cpu_system?: number  // preview restyle
  memory_usage: number
  memory_total: number
  memory_used: number
  memory_cached?: number  // preview restyle
  temperature: number
  // The sensor the temperature comes from, and the module that would give
  // the CPU's own sensor when it is not loaded (k10temp, coretemp).
  temperature_sensor?: string | null
  temperature_packages?: number[] // one per processor, when there are several
  temperature_driver_hint?: string | null
  temperature_sparkline?: TempDataPoint[]
  uptime: string
  load_average: number[]
  hostname: string
  node_id: string
  timestamp: string
  cpu_cores?: number
  cpu_threads?: number
  proxmox_version?: string
  kernel_version?: string
  available_updates?: number
}

interface VMData {
  vmid: number
  name: string
  status: string
  cpu: number
  mem: number
  maxmem: number
  disk: number
  maxdisk: number
  uptime: number
  type?: string
  update_check?: { is_oci_lxc?: boolean } | null
}

interface StorageData {
  zfs_pool_totals?: ZfsPoolTotals | null
  total: number
  total_bytes?: number
  used: number
  available: number
  disk_count: number
  disks: Array<{
    name: string
    mountpoint: string
    total: number
    used: number
    available: number
    usage_percent: number
  }>
}

interface NetworkData {
  interfaces: Array<{
    name: string
    status: string
    addresses: Array<{ ip: string; netmask: string }>
  }>
  traffic: {
    bytes_sent: number
    bytes_recv: number
    packets_sent: number
    packets_recv: number
  }
  physical_active_count?: number
  physical_total_count?: number
  bridge_active_count?: number
  bridge_total_count?: number
  physical_interfaces?: Array<{
    name: string
    status: string
    addresses: Array<{ ip: string; netmask: string }>
  }>
  bridge_interfaces?: Array<{
    name: string
    status: string
    addresses: Array<{ ip: string; netmask: string }>
  }>
}

interface ProxmoxStorageData {
  storage: Array<{
    name: string
    type: string
    status: string
    total: number
    used: number
    available: number
    percent: number
  }>
}

const fetchSystemData = async (retries = 3, delayMs = 500): Promise<SystemData | null> => {
  for (let attempt = 0; attempt < retries; attempt++) {
    try {
      const data = await fetchApi<SystemData>("/api/system")
      return data
    } catch {
      if (attempt === retries - 1) {
        // Silent fail - API not available (expected in preview environment)
        return null
      }
      // Wait before retry
      await new Promise((resolve) => setTimeout(resolve, delayMs))
    }
  }
  return null
}

const fetchVMData = async (): Promise<VMData[]> => {
  try {
    const data = await fetchApi<any>("/api/vms")
    return Array.isArray(data) ? data : data.vms || []
  } catch {
    // Silent fail - API not available
    return []
  }
}

const fetchStorageData = async (): Promise<StorageData | null> => {
  try {
    const data = await fetchApi<StorageData>("/api/storage/summary")
    return data
  } catch {
    return null
  }
}

const fetchNetworkData = async (): Promise<NetworkData | null> => {
  try {
    const data = await fetchApi<NetworkData>("/api/network/summary")
    return data
  } catch {
    return null
  }
}

const fetchProxmoxStorageData = async (): Promise<ProxmoxStorage[] | null> => {
  try {
    const data = await fetchApi<ProxmoxStorage[]>("/api/proxmox-storage")
    return data
  } catch {
    return null
  }
}

const getUnitsSettings = (): "Bytes" | "Bits" => {
  if (typeof window === "undefined") return "Bytes"
  const raw = window.localStorage.getItem("proxmenux-network-unit")
  return raw && raw.toLowerCase() === "bits" ? "Bits" : "Bytes"
}

interface PBSOverviewStatus {
  datastores: PBSDatastore[] | null
  errors?: Record<string, string>
  error_details?: Record<string, { code: string }>
}

export function SystemOverview({ product = "pve", active = true }: { product?: "pve" | "pbs"; active?: boolean } = {}) {
  const t = useT()
  const { language } = useI18n()
  const isPbs = product === "pbs"
  // On Proxmox Backup Server the datastores take the place of guests and PVE storage.
  const { data: pbsStatus, error: pbsError } = useSWR<PBSOverviewStatus>(
    isPbs ? "/api/pbs/status?server=local" : null,
    (url: string) => fetchApi<PBSOverviewStatus>(url),
    { refreshInterval: 60000, revalidateOnFocus: false },
  )
  const datastores = pbsStatus?.datastores ?? null
  const [systemData, setSystemData] = useState<SystemData | null>(null)
  const [vmData, setVmData] = useState<VMData[]>([])
  const [storageData, setStorageData] = useState<StorageData | null>(null)
  const [proxmoxStorageData, setProxmoxStorageData] = useState<ProxmoxStorageData | null>(null)
  const [networkData, setNetworkData] = useState<NetworkData | null>(null)
  const [loadingStates, setLoadingStates] = useState({
    system: true,
    vms: true,
    storage: true,
    network: true,
  })
  const [error, setError] = useState<string | null>(null)
  const [hasAttemptedLoad, setHasAttemptedLoad] = useState(false) // Added hasAttemptedLoad state
  const [networkTimeframe, setNetworkTimeframe] = useState("day")
  const [networkTotals, setNetworkTotals] = useState<{ received: number; sent: number }>({ received: 0, sent: 0 })
  const [networkUnit, setNetworkUnit] = useState<"Bytes" | "Bits">("Bytes") // Added networkUnit state
  const [tempModalOpen, setTempModalOpen] = useState(false)
  const [cpuProcModalOpen, setCpuProcModalOpen] = useState(false)
  const [memProcModalOpen, setMemProcModalOpen] = useState(false)
  const [updatesModalOpen, setUpdatesModalOpen] = useState(false)
  const applyCheckedUpdates = (result: HostUpdatesCheckResult) =>
    setSystemData((current) => current ? { ...current, available_updates: result.count } : current)
  const updatesCheck = useHostUpdatesCheck(applyCheckedUpdates)

  useEffect(() => {
    const fetchAllData = async () => {
      const [systemResult, vmResult, storageResults, networkResult] = await Promise.all([
        fetchSystemData().finally(() => setLoadingStates((prev) => ({ ...prev, system: false }))),
        (isPbs ? Promise.resolve([]) : fetchVMData()).finally(() => setLoadingStates((prev) => ({ ...prev, vms: false }))),
        Promise.all([fetchStorageData(), isPbs ? Promise.resolve(null) : fetchProxmoxStorageData()]).finally(() =>
          setLoadingStates((prev) => ({ ...prev, storage: false })),
        ),
        fetchNetworkData().finally(() => setLoadingStates((prev) => ({ ...prev, network: false }))),
      ])

      setHasAttemptedLoad(true)

      if (!systemResult) {
        setError(t("overview.errors.serverUnavailableDescription"))
        return
      }

      setSystemData(systemResult)
      setVmData(vmResult)
      setStorageData(storageResults[0])
      setProxmoxStorageData(storageResults[1])
      setNetworkData(networkResult)
    }

    fetchAllData()

    const storageInterval = setInterval(async () => {
      const [storage, proxmoxStorage] = await Promise.all([fetchStorageData(), isPbs ? Promise.resolve(null) : fetchProxmoxStorageData()])
      if (storage) setStorageData(storage)
      if (proxmoxStorage) setProxmoxStorageData(proxmoxStorage)
    }, 59000)

    setNetworkUnit(getNetworkUnit()) // Load initial setting

    const handleUnitChange = (e: CustomEvent) => {
      setNetworkUnit(e.detail === "Bits" ? "Bits" : "Bytes")
    }

    window.addEventListener("networkUnitChanged" as any, handleUnitChange)

    return () => {
      clearInterval(storageInterval)
      window.removeEventListener("networkUnitChanged" as any, handleUnitChange)
    }
  }, [t, isPbs])

  // Live figures poll only while the Overview is the open tab and the page is
  // visible. Node metrics follow the host closely; guest and network lists
  // follow the refresh of the Proxmox status daemon.
  const resumed = useRef(false)
  useEffect(() => {
    if (!active) return
    let systemBusy = false, listsBusy = false
    const refreshSystem = async () => {
      if (systemBusy || document.visibilityState !== "visible") return
      systemBusy = true
      try {
        const data = await fetchSystemData()
        if (data) setSystemData(data)
      } finally { systemBusy = false }
    }
    const refreshLists = async () => {
      if (listsBusy || document.visibilityState !== "visible") return
      listsBusy = true
      try {
        const [vms, network] = await Promise.all([isPbs ? Promise.resolve(null) : fetchVMData(), fetchNetworkData()])
        if (vms) setVmData(vms)
        if (network) setNetworkData(network)
      } finally { listsBusy = false }
    }
    const refreshAll = () => { void refreshSystem(); void refreshLists() }
    if (resumed.current) refreshAll()
    resumed.current = true
    const systemInterval = setInterval(refreshSystem, 2000)
    const listsInterval = setInterval(refreshLists, 10000)
    document.addEventListener("visibilitychange", refreshAll)
    return () => {
      clearInterval(systemInterval)
      clearInterval(listsInterval)
      document.removeEventListener("visibilitychange", refreshAll)
    }
  }, [active, isPbs])

  if (!hasAttemptedLoad || loadingStates.system) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[400px] gap-4">
        <div className="relative">
          <div className="h-12 w-12 rounded-full border-2 border-muted"></div>
          <div className="absolute inset-0 h-12 w-12 rounded-full border-2 border-transparent border-t-primary animate-spin"></div>
        </div>
        <div className="text-sm font-medium text-foreground">{t("overview.loadingTitle")}</div>
        <p className="text-xs text-muted-foreground">{t("overview.loadingDescription")}</p>
      </div>
    )
  }

  if (error || !systemData) {
    return (
      <div className="space-y-6">
        <Card className="bg-red-500/10 border-red-500/20">
          <CardContent className="p-6">
            <div className="flex items-center gap-3 text-red-600">
              <AlertCircle className="h-6 w-6" />
              <div>
                <div className="font-semibold text-lg mb-1">{t("overview.errors.serverUnavailableTitle")}</div>
                <div className="text-sm">
                  {error || t("overview.errors.serverUnavailableDescription")}
                </div>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>
    )
  }

  const vmStats = {
    total: vmData.length,
    running: vmData.filter((vm) => vm.status === "running").length,
    stopped: vmData.filter((vm) => vm.status === "stopped").length,
    lxc: vmData.filter((vm) => vm.type === "lxc" && !isOciGuest(vm)).length,
    oci: vmData.filter(isOciGuest).length,
    vms: vmData.filter((vm) => vm.type === "qemu" || !vm.type).length,
  }

  const getTemperatureStatus = (temp: number) => {
    if (temp === 0) return { status: t("app.notAvailable"), color: "bg-gray-500/10 text-gray-500 border-gray-500/20" }
    if (cpuTempLevel(temp) === "normal") return { status: t("status.normal"), color: "bg-green-500/10 text-green-500 border-green-500/20" }
    if (cpuTempLevel(temp) === "warm") return { status: t("status.warm"), color: "bg-yellow-500/10 text-yellow-500 border-yellow-500/20" }
    return { status: t("status.hot"), color: "bg-red-500/10 text-red-500 border-red-500/20" }
  }

  const formatUptime = (seconds: number) => {
    if (!seconds || seconds === 0) return t("status.stopped")
    const days = Math.floor(seconds / 86400)
    const hours = Math.floor((seconds % 86400) / 3600)
    const minutes = Math.floor((seconds % 3600) / 60)

    if (days > 0) return `${days}d ${hours}h`
    if (hours > 0) return `${hours}h ${minutes}m`
    return `${minutes}m`
  }

  const formatSystemUptime = (uptime: string) => {
    const trimmed = uptime?.trim()
    if (!trimmed) return t("app.unknown")

    const dayMatch = trimmed.match(/^(\d+)\s+days?,\s*(.+)$/)
    if (!dayMatch) return trimmed

    const days = Number(dayMatch[1])
    const dayKey = days === 1 ? "dayOne" : days >= 2 && days <= 4 ? "dayFew" : "dayMany"

    return `${t(`overview.uptimeDuration.${dayKey}`, { count: days })}, ${dayMatch[2]}`
  }

  const formatBytes = (bytes: number) => {
    return (bytes / 1024 ** 3).toFixed(2)
  }

  const tempStatus = getTemperatureStatus(systemData.temperature)

  const localStorage = proxmoxStorageData?.storage.find((s) => s.name === "local")

  const vmLxcStorages = proxmoxStorageData?.storage.filter(
    (s) =>
      (s.type === "lvm" || s.type === "lvmthin" || s.type === "zfspool" || s.type === "btrfs" || s.type === "dir") &&
      s.type !== "nfs" &&
      s.type !== "cifs" &&
      s.type !== "iscsi" &&
      s.name !== "local",
  )

  const vmLxcStorageTotal = vmLxcStorages?.reduce((acc, s) => acc + s.total, 0) || 0
  const vmLxcStorageUsed = vmLxcStorages?.reduce((acc, s) => acc + s.used, 0) || 0
  const vmLxcStorageAvailable = vmLxcStorages?.reduce((acc, s) => acc + s.available, 0) || 0
  const vmLxcStoragePercent = vmLxcStorageTotal > 0 ? (vmLxcStorageUsed / vmLxcStorageTotal) * 100 : 0

  const getLoadStatus = (load: number, cores: number) => {
    if (load < cores) {
      return { status: t("status.normal"), color: "bg-green-500/10 text-green-500 border-green-500/20" }
    } else if (load < cores * 1.5) {
      return { status: t("status.moderate"), color: "bg-yellow-500/10 text-yellow-500 border-yellow-500/20" }
    } else {
      return { status: t("status.high"), color: "bg-red-500/10 text-red-500 border-red-500/20" }
    }
  }

  const loadStatus = getLoadStatus(systemData.load_average[0], systemData.cpu_cores || 8)

  const getTimeframeLabel = (timeframe: string): string => {
    switch (timeframe) {
      case "hour":
        return "1h"
      case "day":
        return "24h"
      case "week":
        return "7d"
      case "month":
        return "30d"
      case "year":
        return "1y"
      default:
        return timeframe
    }
  }

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3 xl:gap-6">
        {/* ── CPU Usage (preview restyle v2: tamaño igual a System Info, bars más anchas) ── */}
        <Card
          className="bg-card border-border cursor-pointer hover:bg-white/5 transition-colors"
          onClick={() => setCpuProcModalOpen(true)}
          title={t("overview.topProcessesCpu")}
        >
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("overview.cpuUsage")}</CardTitle>
            <div className="flex items-center gap-1 text-muted-foreground">
              <Cpu className="h-4 w-4" />
              <ChevronRight className="h-4 w-4 opacity-60" />
            </div>
          </CardHeader>
          <CardContent>
            <div className="flex items-center gap-4">
              <svg viewBox="0 0 36 36" className="w-[72px] h-[72px] flex-shrink-0">
                <circle cx="18" cy="18" r="15.9155" fill="none" stroke="rgba(99,102,241,0.15)" strokeWidth="3"/>
                <circle cx="18" cy="18" r="15.9155" fill="none" stroke="#3b82f6" strokeWidth="3"
                        strokeDasharray={`${systemData.cpu_usage} 100`} strokeLinecap="round"
                        style={{ transform: 'rotate(-90deg)', transformOrigin: '50% 50%' }}/>
                <text x="18" y="19.5" textAnchor="middle" fontSize="10" fontWeight="700" fill="currentColor">{Math.round(systemData.cpu_usage)}%</text>
              </svg>
              <div className="flex-1 space-y-2 min-w-0">
                <div>
                  <div className="flex items-center justify-between text-sm">
                  <span className="text-muted-foreground">{t("overview.user")}</span>
                  <span className="font-medium font-mono whitespace-nowrap">{systemData.cpu_user !== undefined ? `${Math.round(systemData.cpu_user)}%` : '—'}</span>
                  </div>
                  <div className="mt-1 h-1.5 bg-muted rounded-full overflow-hidden">
                    <div className="h-full bg-blue-500 rounded-full" style={{ width: `${systemData.cpu_user ?? 0}%` }}/>
                  </div>
                </div>
                <div>
                  <div className="flex items-center justify-between text-sm">
                  <span className="text-muted-foreground">{t("overview.system")}</span>
                  <span className="font-medium font-mono whitespace-nowrap">{systemData.cpu_system !== undefined ? `${Math.round(systemData.cpu_system)}%` : '—'}</span>
                  </div>
                  <div className="mt-1 h-1.5 bg-muted rounded-full overflow-hidden">
                    <div className="h-full rounded-full" style={{ width: `${systemData.cpu_system ?? 0}%`, background: 'rgba(99,102,241,0.55)' }}/>
                  </div>
                </div>
                <div className="flex items-center justify-between text-sm">
                  <span className="text-muted-foreground">{t("overview.cores")}</span>
                  <span className="font-medium font-mono whitespace-nowrap">{systemData.cpu_cores ?? '—'}{systemData.cpu_threads ? `/${systemData.cpu_threads}` : ''}</span>
                </div>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* ── Memory (preview restyle v2: tamaño igual a System Info, bars más anchas) ── */}
        <Card
          className="bg-card border-border cursor-pointer hover:bg-white/5 transition-colors"
          onClick={() => setMemProcModalOpen(true)}
          title={t("overview.topProcessesMemory")}
        >
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("overview.memory")}</CardTitle>
            <div className="flex items-center gap-1 text-muted-foreground">
              <MemoryStick className="h-4 w-4" />
              <ChevronRight className="h-4 w-4 opacity-60" />
            </div>
          </CardHeader>
          <CardContent>
            <div className="flex items-center gap-4">
              <svg viewBox="0 0 36 36" className="w-[72px] h-[72px] flex-shrink-0">
                <circle cx="18" cy="18" r="15.9155" fill="none" stroke="rgba(99,102,241,0.15)" strokeWidth="3"/>
                <circle cx="18" cy="18" r="15.9155" fill="none" stroke="#3b82f6" strokeWidth="3"
                        strokeDasharray={`${systemData.memory_usage} 100`} strokeLinecap="round"
                        style={{ transform: 'rotate(-90deg)', transformOrigin: '50% 50%' }}/>
                <text x="18" y="19.5" textAnchor="middle" fontSize="10" fontWeight="700" fill="currentColor">{Math.round(systemData.memory_usage)}%</text>
              </svg>
              <div className="flex-1 space-y-2 min-w-0">
                <div>
                  <div className="flex items-center justify-between text-sm">
                  <span className="text-muted-foreground">{t("overview.used")}</span>
                  <span className="font-medium font-mono whitespace-nowrap">{systemData.memory_used.toFixed(1)}</span>
                  </div>
                  <div className="mt-1 h-1.5 bg-muted rounded-full overflow-hidden">
                    <div className="h-full bg-blue-500 rounded-full" style={{ width: `${systemData.memory_usage}%` }}/>
                  </div>
                </div>
                <div>
                  <div className="flex items-center justify-between text-sm">
                  <span className="text-muted-foreground">{t("overview.cached")}</span>
                  <span className="font-medium font-mono whitespace-nowrap">{systemData.memory_cached !== undefined ? systemData.memory_cached.toFixed(1) : '—'}</span>
                  </div>
                  <div className="mt-1 h-1.5 bg-muted rounded-full overflow-hidden">
                    <div className="h-full rounded-full" style={{ width: `${systemData.memory_cached !== undefined && systemData.memory_total > 0 ? (systemData.memory_cached / systemData.memory_total) * 100 : 0}%`, background: 'rgba(99,102,241,0.55)' }}/>
                  </div>
                </div>
                <div className="flex items-center justify-between text-sm">
                  <span className="text-muted-foreground">{t("overview.total")}</span>
                  <span className="font-medium font-mono whitespace-nowrap">{systemData.memory_total.toFixed(0)} GB</span>
                </div>
              </div>
            </div>
          </CardContent>
        </Card>

        {isPbs ? (
        <Card className="bg-card border-border">
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("pbs.datastores")}</CardTitle>
            <Database className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            {!pbsStatus && !pbsError ? (
              <div className="space-y-2 animate-pulse">
                <div className="h-10 bg-muted rounded w-20"></div>
                <div className="h-5 bg-muted rounded w-32"></div>
              </div>
            ) : !datastores ? (
              <div role="alert" className="text-sm text-amber-500">
                <PBSProblemMessage problem={pbsError || pbsStatus?.error_details?.datastores} raw={pbsDiagnostic(pbsError) || pbsStatus?.errors?.datastores} />
              </div>
            ) : datastores.length === 0 ? (
              <p className="text-sm text-muted-foreground">{t("pbs.noDatastores")}</p>
            ) : (
              <div className="space-y-3">
                <div className="flex items-end justify-between">
                  <span className="text-4xl font-bold leading-none text-foreground">{datastores.length}</span>
                  {datastores.some(store => store.error) ? (
                    <Badge variant="outline" className="bg-amber-500/10 text-amber-500 border-amber-500/20">
                      {t("pbs.datastoresUnavailable", { count: datastores.filter(store => store.error).length })}
                    </Badge>
                  ) : (
                    <Badge variant="outline" className="bg-green-500/10 text-green-500 border-green-500/20">
                      {t("pbs.datastoresOnline")}
                    </Badge>
                  )}
                </div>
                {datastores.slice(0, 2).map(store => <DatastoreUsageRow key={store.name} store={store} compact />)}
                {datastores.length > 2 && (
                  <p className="text-xs text-muted-foreground">{t("pbs.moreDatastores", { count: datastores.length - 2 })}</p>
                )}
              </div>
            )}
          </CardContent>
        </Card>
        ) : (
        /* ── Active VM & LXC (preview restyle v2: pills mismo tamaño que "X running") ── */
        <Card className="bg-card border-border">
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("overview.activeVmLxc")}</CardTitle>
            <Server className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            {loadingStates.vms ? (
              <div className="space-y-2 animate-pulse">
                <div className="h-10 bg-muted rounded w-20"></div>
                <div className="h-5 bg-muted rounded w-32"></div>
              </div>
            ) : (
              <>
                <div className="flex items-end justify-between">
                  <div>
                    <span className="text-4xl font-bold leading-none text-foreground">{vmStats.running}</span>
                    <span className="text-lg font-medium ml-1 text-muted-foreground">/ {vmStats.vms + vmStats.lxc + vmStats.oci}</span>
                  </div>
                  <Badge variant="outline" className="bg-green-500/10 text-green-500 border-green-500/20">
                    {t(getCountFormKey(language, "overview.runningCount", vmStats.running), { count: vmStats.running })}
                  </Badge>
                </div>
                <div className="mt-3 flex gap-1 flex-wrap">
                  <Badge variant="outline" className="bg-green-500/10 text-green-500 border-green-500/20">
                    {t("overview.vmsCount", { count: vmStats.vms })}
                  </Badge>
                  <Badge variant="outline" className="bg-blue-500/10 text-blue-500 border-blue-500/20">{vmStats.lxc} LXC</Badge>
                  {vmStats.oci > 0 && (
                    <Badge variant="outline" className="bg-orange-500/10 text-orange-500 border-orange-500/20">{vmStats.oci} OCI</Badge>
                  )}
                  {vmStats.stopped > 0 && (
                    <Badge variant="outline" className="bg-muted text-muted-foreground border-border">
                      {t("overview.stoppedCount", { count: vmStats.stopped })}
                    </Badge>
                  )}
                </div>
              </>
            )}
          </CardContent>
        </Card>
        )}

        <Card 
          className={`bg-card border-border ${systemData.temperature > 0 ? "cursor-pointer hover:bg-white/5 transition-colors" : ""}`}
          onClick={() => systemData.temperature > 0 && setTempModalOpen(true)}
        >
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("overview.temperature")}</CardTitle>
            <div className="flex items-center gap-1 text-muted-foreground">
              <Thermometer className="h-4 w-4" />
              {systemData.temperature > 0 && (
                <ChevronRight className="h-4 w-4 opacity-60" />
              )}
            </div>
          </CardHeader>
          <CardContent>
            <div className="flex items-center justify-between">
              <span
                className="text-xl lg:text-2xl font-bold text-foreground"
                title={systemData.temperature_sensor ? t("overview.temperatureSensor", { sensor: systemData.temperature_sensor }) : undefined}
              >
                {systemData.temperature === 0 ? t("app.notAvailable") : `${Math.round(systemData.temperature * 10) / 10}°C`}
              </span>
              <Badge variant="outline" className={`${tempStatus.color}`}>
                {tempStatus.status}
              </Badge>
            </div>
            {/* Several processors: the figure is the hottest one's; each one below. */}
            {systemData.temperature > 0 && (systemData.temperature_packages?.length ?? 0) > 1 && (
              <p className="mt-1 text-xs text-muted-foreground">
                {systemData.temperature_packages!.map((value, index) => `CPU ${index + 1} ${Math.round(value)}°C`).join(" · ")}
              </p>
            )}
            {systemData.temperature > 0 && systemData.temperature_sparkline && systemData.temperature_sparkline.length > 1 ? (
              <div className="mt-2 h-10">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={systemData.temperature_sparkline} margin={{ top: 0, right: 0, left: 0, bottom: 0 }}>
                    <defs>
                      <linearGradient id="tempSparkGradient" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor={TEMP_LEVEL_HEX[cpuTempLevel(systemData.temperature)]} stopOpacity={0.3} />
                        <stop offset="100%" stopColor={TEMP_LEVEL_HEX[cpuTempLevel(systemData.temperature)]} stopOpacity={0} />
                      </linearGradient>
                    </defs>
                    <Area
                      type="monotone"
                      dataKey="value"
                      stroke={TEMP_LEVEL_HEX[cpuTempLevel(systemData.temperature)]}
                      strokeWidth={1.5}
                      fill="url(#tempSparkGradient)"
                      dot={false}
                      isAnimationActive={false}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground mt-2">
                {systemData.temperature === 0
                  ? systemData.temperature_driver_hint
                    ? t("overview.loadCpuSensorModule", { module: systemData.temperature_driver_hint })
                    : t("overview.noSensorAvailable")
                  : t("overview.collectingData")}
              </p>
            )}
            {systemData.temperature > 0 && systemData.temperature_driver_hint && systemData.temperature_sensor && (
              <p className="text-xs text-amber-400 mt-1">
                {t("overview.notTheCpuSensor", { sensor: systemData.temperature_sensor, module: systemData.temperature_driver_hint })}
              </p>
            )}
          </CardContent>
        </Card>
      </div>

      <TemperatureDetailModal
        open={tempModalOpen}
        onOpenChange={setTempModalOpen}
        liveTemperature={systemData.temperature}
      />

      <ProcessDetailModal
        open={cpuProcModalOpen}
        onOpenChange={setCpuProcModalOpen}
        sort="cpu"
      />

      <ProcessDetailModal
        open={memProcModalOpen}
        onOpenChange={setMemProcModalOpen}
        sort="mem"
      />

      <AvailableUpdatesModal open={updatesModalOpen} onOpenChange={setUpdatesModalOpen} updatesCheck={updatesCheck} />

      <NodeMetricsCharts />

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card className="bg-card border-border">
          <CardHeader>
            <CardTitle className="text-foreground flex items-center">
              <HardDrive className="h-5 w-5 mr-2" />
              {t("overview.storageOverview")}
            </CardTitle>
          </CardHeader>
          <CardContent>
            {loadingStates.storage ? (
              <div className="space-y-4 animate-pulse">
                <div className="h-6 bg-muted rounded w-full"></div>
                <div className="h-4 bg-muted rounded w-3/4"></div>
                <div className="h-4 bg-muted rounded w-2/3"></div>
              </div>
            ) : storageData ? (
              <div className="space-y-4">
                {(() => {
                  const totalCapacity = (vmLxcStorageTotal || 0) + (localStorage?.total || 0)
                  const totalUsed = (vmLxcStorageUsed || 0) + (localStorage?.used || 0)
                  const totalAvailable = (vmLxcStorageAvailable || 0) + (localStorage?.available || 0)
                  const totalPercent = totalCapacity > 0 ? (totalUsed / totalCapacity) * 100 : 0

                  return totalCapacity > 0 ? (
                    <div className="space-y-2 pb-4 border-b-2 border-border">
                      <div className="flex justify-between items-center">
                        <span className="text-sm font-medium text-foreground">{t("overview.totalNodeCapacity")}</span>
                        <span className="text-lg font-bold text-foreground">
                          {formatStorage(totalCapacity)}
                        </span>
                      </div>
                      <Progress
                        value={totalPercent}
                        className="mt-2 h-3 [&>div]:bg-gradient-to-r [&>div]:from-blue-500 [&>div]:to-purple-500"
                      />
                      <div className="flex justify-between items-center mt-1">
                        <div className="flex items-center gap-3">
                          <span className="text-xs text-muted-foreground">
                            {t("overview.used")}:{" "}
                            <span className="font-semibold text-foreground">
                              {formatStorage(totalUsed)}
                            </span>
                          </span>
                          <span className="text-xs text-muted-foreground">
                            {t("overview.free")}:{" "}
                            <span className="font-semibold text-green-500">
                              {formatStorage(totalAvailable)}
                            </span>
                          </span>
                        </div>
                        <span className="text-xs font-semibold text-muted-foreground">{totalPercent.toFixed(1)}%</span>
                      </div>
                    </div>
                  ) : null
                })()}

                <ZfsPoolSummary totals={storageData.zfs_pool_totals} overview />

                <div className="space-y-2 pb-3 border-b border-border">
                  <div className="flex justify-between items-center">
                    <span className="text-sm text-muted-foreground">{t("overview.totalCapacity")}</span>
                    <span className="text-lg font-semibold text-foreground">
                      {storageData.total_bytes != null
                        ? formatStorage(storageData.total_bytes / 1024 ** 3)
                        : `${storageData.total} TB`}
                    </span>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-sm text-muted-foreground">{t("overview.physicalDisks")}</span>
                    <span className="text-sm font-semibold text-foreground">
                      {storageData.disk_count} {storageData.disk_count === 1 ? t("overview.diskSingular") : t("overview.diskPlural")}
                    </span>
                  </div>
                </div>

                {isPbs ? (
                  <div className="space-y-3">
                    <div className="text-xs font-medium text-muted-foreground mb-2">{t("pbs.datastores")}</div>
                    {!pbsStatus && !pbsError ? (
                      <div className="text-center py-4 text-muted-foreground text-sm">{t("pbs.loading")}</div>
                    ) : !datastores ? (
                      <div role="alert" className="py-4 text-amber-500 text-sm">
                        <PBSProblemMessage problem={pbsError || pbsStatus?.error_details?.datastores} raw={pbsDiagnostic(pbsError) || pbsStatus?.errors?.datastores} />
                      </div>
                    ) : datastores.length === 0 ? (
                      <div className="text-center py-4 text-muted-foreground text-sm">{t("pbs.noDatastores")}</div>
                    ) : datastores.map(store => <DatastoreUsageRow key={store.name} store={store} />)}
                  </div>
                ) : vmLxcStorages && vmLxcStorages.length > 0 ? (
                  <div className="space-y-2 pb-3 border-b border-border">
                    <div className="text-xs font-medium text-muted-foreground mb-2">{t("overview.vmLxcStorage")}</div>
                    <div className="flex justify-between items-center">
                      <span className="text-xs text-muted-foreground">{t("overview.used")}:</span>
                      <span className="text-sm font-semibold text-foreground">
                        {formatStorage(vmLxcStorageUsed)}
                      </span>
                    </div>
                    <div className="flex justify-between items-center">
                      <span className="text-xs text-muted-foreground">{t("overview.available")}:</span>
                      <span className="text-sm font-semibold text-green-500">
                        {formatStorage(vmLxcStorageAvailable)}
                      </span>
                    </div>
                    <Progress value={vmLxcStoragePercent} className="mt-2 [&>div]:bg-blue-500" />
                    <div className="flex justify-between items-center mt-1">
                      <span className="text-xs text-muted-foreground">
                        {formatStorage(vmLxcStorageUsed)} /{" "}
                        {formatStorage(vmLxcStorageTotal)}
                      </span>
                      <span className="text-xs text-muted-foreground">{vmLxcStoragePercent.toFixed(1)}%</span>
                    </div>
                    {vmLxcStorages.length > 1 && (
                      <div className="text-xs text-muted-foreground mt-1">
                        {vmLxcStorages.length} {vmLxcStorages.length === 1 ? t("overview.storageVolumeSingular") : t("overview.storageVolumePlural")}
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="space-y-2 pb-3 border-b border-border">
                    <div className="text-xs font-medium text-muted-foreground mb-2">{t("overview.vmLxcStorage")}</div>
                    <div className="text-center py-4 text-muted-foreground text-sm">{t("overview.noVmLxcStorage")}</div>
                  </div>
                )}

                {!isPbs && localStorage && (
                  <div className="space-y-2">
                    <div className="text-xs font-medium text-muted-foreground mb-2">{t("overview.localStorageSystem")}</div>
                    <div className="flex justify-between items-center">
                      <span className="text-xs text-muted-foreground">{t("overview.used")}:</span>
                      <span className="text-sm font-semibold text-foreground">
                        {formatStorage(localStorage.used)}
                      </span>
                    </div>
                    <div className="flex justify-between items-center">
                      <span className="text-xs text-muted-foreground">{t("overview.available")}:</span>
                      <span className="text-sm font-semibold text-green-500">
                        {formatStorage(localStorage.available)}
                      </span>
                    </div>
                    <Progress value={localStorage.percent} className="mt-2 [&>div]:bg-purple-500" />
                    <div className="flex justify-between items-center mt-1">
                      <span className="text-xs text-muted-foreground">
                        {formatStorage(localStorage.used)} /{" "}
                        {formatStorage(localStorage.total)}
                      </span>
                      <span className="text-xs text-muted-foreground">{localStorage.percent.toFixed(1)}%</span>
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="text-center py-8 text-muted-foreground">{t("overview.storageDataUnavailable")}</div>
            )}
          </CardContent>
        </Card>

        <Card className="bg-card border-border">
          <CardHeader>
            <CardTitle className="text-foreground flex items-center justify-between">
              <div className="flex items-center">
                <Network className="h-5 w-5 mr-2" />
                {t("overview.networkOverview")}
              </div>
              <Select value={networkTimeframe} onValueChange={setNetworkTimeframe}>
                <SelectTrigger className="w-28 h-8 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="hour">{t("overview.timeframes.hour")}</SelectItem>
                  <SelectItem value="day">{t("overview.timeframes.day")}</SelectItem>
                  <SelectItem value="week">{t("overview.timeframes.week")}</SelectItem>
                  <SelectItem value="month">{t("overview.timeframes.month")}</SelectItem>
                  <SelectItem value="year">{t("overview.timeframes.year")}</SelectItem>
                </SelectContent>
              </Select>
            </CardTitle>
          </CardHeader>
          <CardContent>
            {loadingStates.network ? (
              <div className="space-y-4 animate-pulse">
                <div className="h-6 bg-muted rounded w-full"></div>
                <div className="h-4 bg-muted rounded w-3/4"></div>
                <div className="h-4 bg-muted rounded w-2/3"></div>
              </div>
            ) : networkData ? (
              <div className="space-y-4">
                <div className="flex justify-between items-center pb-3 border-b border-border">
                  <span className="text-sm text-muted-foreground">{t("overview.activeInterfaces")}</span>
                  <span className="text-lg font-semibold text-foreground">
                    {(networkData.physical_active_count || 0) + (networkData.bridge_active_count || 0)}
                  </span>
                </div>

                <div className="space-y-2">
                  {networkData.physical_interfaces && networkData.physical_interfaces.length > 0 && (
                    <div className="flex flex-wrap gap-2">
                      {networkData.physical_interfaces
                        .filter((iface) => iface.status === "up")
                        .map((iface) => (
                          <Badge
                            key={iface.name}
                            variant="outline"
                            className="bg-blue-500/10 text-blue-500 border-blue-500/20"
                          >
                            {iface.name}
                          </Badge>
                        ))}
                    </div>
                  )}

                  {networkData.bridge_interfaces && networkData.bridge_interfaces.length > 0 && (
                    <div className="flex flex-wrap gap-2">
                      {networkData.bridge_interfaces
                        .filter((iface) => iface.status === "up")
                        .map((iface) => (
                          <Badge
                            key={iface.name}
                            variant="outline"
                            className="bg-green-500/10 text-green-500 border-green-500/20"
                          >
                            {iface.name}
                          </Badge>
                        ))}
                    </div>
                  )}
                </div>

                <div className="pt-2 border-t border-border space-y-2">
                  <div className="flex justify-between items-center">
                    <span className="text-sm text-muted-foreground">{t("overview.received")}</span>
                    <span className="text-lg font-semibold text-green-500 flex items-center gap-1">
                      ↓{" "}
                      {networkUnit === "Bytes"
                        ? `${networkTotals.received.toFixed(2)} GB`
                        : formatNetworkTraffic(networkTotals.received * 1024 * 1024 * 1024, "Bits")}
                      <span className="text-xs text-muted-foreground">({getTimeframeLabel(networkTimeframe)})</span>
                    </span>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-sm text-muted-foreground">{t("overview.sent")}</span>
                    <span className="text-lg font-semibold text-blue-500 flex items-center gap-1">
                      ↑{" "}
                      {networkUnit === "Bytes"
                        ? `${networkTotals.sent.toFixed(2)} GB`
                        : formatNetworkTraffic(networkTotals.sent * 1024 * 1024 * 1024, "Bits")}
                      <span className="text-xs text-muted-foreground">({getTimeframeLabel(networkTimeframe)})</span>
                    </span>
                  </div>
                </div>

                <div className="pt-3 border-t border-border">
                  <NetworkTrafficChart
                    timeframe={networkTimeframe}
                    onTotalsCalculated={setNetworkTotals}
                    networkUnit={networkUnit}
                  />
                </div>
              </div>
            ) : (
              <div className="text-center py-8 text-muted-foreground">{t("overview.networkDataUnavailable")}</div>
            )}
          </CardContent>
        </Card>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <Card className="bg-card border-border">
          <CardHeader>
            <CardTitle className="text-foreground flex items-center">
              <Server className="h-5 w-5 mr-2" />
              {t("overview.systemInformation")}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="flex justify-between">
              <span className="text-muted-foreground">{t("overview.uptime")}</span>
              <span className="text-foreground">{formatSystemUptime(systemData.uptime)}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">{t(isPbs ? "overview.pbsVersion" : "overview.proxmoxVersion")}</span>
              <span className="text-foreground">{systemData.proxmox_version || t("app.notAvailable")}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted-foreground">{t("overview.kernel")}</span>
              <span className="text-foreground font-mono text-sm">{systemData.kernel_version || "Linux"}</span>
            </div>
            {systemData.available_updates !== undefined && (systemData.available_updates > 0 || updatesCheck.canCheck) && (
              <div className="flex justify-between items-center gap-2">
                <span className="text-muted-foreground">{t("overview.availableUpdates")}</span>
                <div className="flex items-center gap-2 min-w-0">
                  {systemData.available_updates > 0 ? (
                    <button
                      type="button"
                      onClick={() => setUpdatesModalOpen(true)}
                      title={t("overview.updates.title")}
                      className="rounded-md focus:outline-none focus-visible:ring-2 focus-visible:ring-yellow-500/40"
                    >
                      <Badge variant="outline" className="cursor-pointer bg-yellow-500/10 text-yellow-500 border-yellow-500/20 hover:bg-yellow-500/20">
                        {systemData.available_updates} {t("overview.packages")}
                      </Badge>
                    </button>
                  ) : (
                    <span className="text-sm text-muted-foreground">{t("overview.updates.noneShort")}</span>
                  )}
                  {updatesCheck.canCheck && (
                    <CheckHostUpdatesButton
                      checking={updatesCheck.checking}
                      onClick={updatesCheck.check}
                      className="h-7 px-2.5 text-xs"
                    />
                  )}
                </div>
              </div>
            )}
            <HostUpdatesCheckMessage error={updatesCheck.error} className="text-right" />
          </CardContent>
        </Card>

        <Card className="bg-card border-border">
          <CardHeader>
            <CardTitle className="text-foreground flex items-center">
              <Zap className="h-5 w-5 mr-2" />
              {t("overview.systemOverview")}
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex justify-between items-center pb-3 border-b border-border">
              <div className="flex flex-col">
                <span className="text-sm text-muted-foreground">{t("overview.loadAverage1m")}</span>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-lg font-semibold text-foreground font-mono">
                  {systemData.load_average[0].toFixed(2)}
                </span>
                <Badge variant="outline" className={loadStatus.color}>
                  {loadStatus.status}
                </Badge>
              </div>
            </div>

            <div className="flex justify-between items-center pb-3 border-b border-border">
              <span className="text-sm text-muted-foreground">{t("overview.cpuThreads")}</span>
              <span className="text-lg font-semibold text-foreground">{systemData.cpu_threads || t("app.notAvailable")}</span>
            </div>

            <div className="flex justify-between items-center pb-3 border-b border-border">
              <span className="text-sm text-muted-foreground">{t("overview.physicalDisks")}</span>
              <span className="text-lg font-semibold text-foreground">{storageData?.disk_count || t("app.notAvailable")}</span>
            </div>

            <div className="flex justify-between items-center">
              <span className="text-sm text-muted-foreground">{t("overview.networkInterfaces")}</span>
              <span className="text-lg font-semibold text-foreground">
                {networkData?.physical_total_count || networkData?.physical_interfaces?.length || t("app.notAvailable")}
              </span>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
