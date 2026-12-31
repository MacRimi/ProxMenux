"use client"

import { Card, CardContent, CardHeader, CardTitle } from "./ui/card"
import { Badge } from "./ui/badge"
import { Button } from "./ui/button"
import { Input } from "./ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select"
import { ScrollArea } from "./ui/scroll-area"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./ui/tabs"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog"
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetTrigger } from "./ui/sheet"
import {
  FileText,
  Search,
  Download,
  AlertTriangle,
  Info,
  CheckCircle,
  XCircle,
  Database,
  Activity,
  HardDrive,
  Calendar,
  RefreshCw,
  Bell,
  Mail,
  Menu,
  Terminal,
  EyeOff,
  X,
} from "lucide-react"
import { useState, useEffect, useMemo } from "react"
import { API_PORT, fetchApi, getApiUrl, getAuthToken } from "@/lib/api-config"
import { useI18n } from "@/lib/i18n/provider"

interface Backup {
  volid: string
  storage: string
  vmid: string
  type: "qemu" | "lxc"
  size: number
  size_human: string
  created: string
  timestamp: number
}

interface BackupList {
  backups: Backup[]
  incomplete?: boolean
}

function guestBackups(reply: BackupList & { scope?: string; error?: string }): BackupList | null {
  if (reply?.error !== undefined || !Array.isArray(reply?.backups)) return null
  if (reply.scope === "guests") {
    return textRows(reply.backups, ["volid", "storage", "type", "vmid", "created", "size_human"])
      && reply.backups.every(row => Number.isFinite(row.size) && row.size >= 0) ? reply : null
  }

  // Older servers ignore scope, return host archives too and omit PBS guest IDs.
  const backups: Backup[] = []
  let incomplete = !!reply.incomplete
  for (const row of reply.backups) {
    const prefix = `${row?.storage}:backup/`
    const name = typeof row?.volid === "string" && row.volid.startsWith(prefix) ? row.volid.slice(prefix.length) : ""
    if (name.startsWith("host/")) continue
    const pbs = /^(vm|ct)\/([1-9]\d{2,8})\/([^/\x00-\x1f\x7f]+)$/.exec(name)
    const match = pbs ?? /^vzdump-(qemu|lxc|openvz)-([1-9]\d{2,8})-[^/\x00-\x1f\x7f]+\.(?:tgz|(vma|tar)(?:\.(?:gz|lzo|zst|bz2))?)$/.exec(name)
    if (!match || (pbs ? [".", ".."].includes(pbs[3]) : (match[1] === "qemu") !== (match[3] === "vma"))) {
      if (!name || row?.type || row?.vmid || /^(vm\/|ct\/|vzdump-)/.test(name)) incomplete = true
      continue
    }
    const type = match[1] === "vm" || match[1] === "qemu" ? "qemu" : "lxc"
    if ((row.type != null && row.type !== type) || (row.vmid != null && row.vmid !== match[2])
        || !Number.isFinite(row.timestamp) || row.timestamp <= 0 || !Number.isFinite(row.size) || row.size < 0) {
      incomplete = true
      continue
    }
    backups.push({ ...row, type, vmid: match[2] })
  }
  return { backups, incomplete }
}

interface Event {
  upid: string
  type: string
  status: string
  level: string
  node: string
  user: string
  vmid: string
  starttime: string
  endtime: string
  duration: string
}

interface Notification {
  timestamp: string
  type: string
  service: string
  message: string
  source: string
}

interface SystemLog {
  timestamp: string
  level: string
  service: string
  unit?: string
  message: string
  source: string
  pid?: string
  hostname?: string
}

interface LogCounts {
  since_days: number
  total?: number
  errors?: number
  warnings?: number
  error?: string
}

// Reject a malformed feed before the renderer or exporter can use any of its rows.
function textRows<T>(rows: T[] | null | undefined, fields: (keyof T)[]) {
  return Array.isArray(rows) && rows.every(row => fields.every(key => typeof row?.[key] === "string")) ? rows : null
}

// Only expose a reply for its exact query and refresh. Each feed has its own
// deadline so a slow task list or notification search cannot hide the journal.
// undefined = loading, null = unavailable, an empty list is a valid result.
function useLogSource<T>(endpoint: string, refresh: number, timeoutMs: number) {
  const [reply, setReply] = useState<{ endpoint: string; refresh: number; data: T | null }>()
  useEffect(() => {
    setReply(undefined)
    const controller = new AbortController()
    const timeout = setTimeout(() => {
      controller.abort()
      setReply({ endpoint, refresh, data: null })
    }, timeoutMs)
    void fetchApi<T>(endpoint, { signal: controller.signal })
      .catch(() => null)
      .then((data) => {
        clearTimeout(timeout)
        if (!controller.signal.aborted) setReply({ endpoint, refresh, data: data ?? null })
      })
    return () => {
      clearTimeout(timeout)
      controller.abort()
    }
  }, [endpoint, refresh, timeoutMs])
  return reply?.endpoint === endpoint && reply.refresh === refresh ? reply.data : undefined
}

interface CombinedLogEntry {
  timestamp: string
  level: string
  service: string
  unit?: string
  message: string
  source: string
  pid?: string
  hostname?: string
  isEvent: boolean
  eventData?: Event
  sortTimestamp: number
}

const EXCLUSIONS_KEY = "proxmenux-log-exclusions"
// The limits the server applies (log_exclusions.py).
const MAX_EXCLUSIONS = 20
const MAX_EXCLUSION_LENGTH = 200

export function SystemLogs() {
  const { language, t } = useI18n()
  const [firstLoad, setFirstLoad] = useState(true)
  const [searchTerm, setSearchTerm] = useState("")
  // Texts whose entries are hidden (#781). The server leaves them out, so a
  // flood of one message does not fill the entries loaded. Kept in this browser.
  const [exclusions, setExclusions] = useState<string[]>([])
  const [exclusionDraft, setExclusionDraft] = useState("")
  const [modalExclusion, setModalExclusion] = useState("")
  const [levelFilter, setLevelFilter] = useState("all")
  const [serviceFilter, setServiceFilter] = useState("all")
  const [activeTab, setActiveTab] = useState("logs")

  const [displayedLogsCount, setDisplayedLogsCount] = useState(100)

  const [selectedLog, setSelectedLog] = useState<SystemLog | null>(null)
  const [selectedEvent, setSelectedEvent] = useState<Event | null>(null)
  const [selectedBackup, setSelectedBackup] = useState<Backup | null>(null)
  const [selectedNotification, setSelectedNotification] = useState<Notification | null>(null)
  const [isLogModalOpen, setIsLogModalOpen] = useState(false)
  const [isEventModalOpen, setIsEventModalOpen] = useState(false)
  const [isNotificationModalOpen, setIsNotificationModalOpen] = useState(false)

  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState(false)

  const [dateFilter, setDateFilter] = useState("1")
  const [customDays, setCustomDays] = useState("1")
  const daysAgo = Number.parseInt(dateFilter === "custom" ? customDays : dateFilter, 10)
  const clampedDays = Math.max(1, Math.min(daysAgo || 1, 90))
  const [refreshCounter, setRefreshCounter] = useState(0)

  useEffect(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(EXCLUSIONS_KEY) || "[]")
      if (Array.isArray(saved)) setExclusions(saved.filter((text) => typeof text === "string" && text.trim()))
    } catch {
      // A damaged value is ignored.
    }
  }, [])

  const saveExclusions = (next: string[]) => {
    setExclusions(next)
    try {
      window.localStorage.setItem(EXCLUSIONS_KEY, JSON.stringify(next))
    } catch {
      // Without storage the exclusions last until the page is closed.
    }
  }

  const addExclusion = (value: string) => {
    const text = value.trim().slice(0, MAX_EXCLUSION_LENGTH)
    if (!text || exclusions.some((item) => item.toLowerCase() === text.toLowerCase())) return
    saveExclusions([...exclusions, text].slice(0, MAX_EXCLUSIONS))
  }

  const exclusionQuery = exclusions.map((text) => `&exclude=${encodeURIComponent(text)}`).join("")
  const query = `since_days=${clampedDays}${exclusionQuery}`
  // Journal queries and the full count each have a 120s server timeout.
  const journal = useLogSource<{ logs?: SystemLog[]; error?: string } | SystemLog[]>(
    `/api/logs?${query}`, refreshCounter, 130_000)
  const counts = useLogSource<LogCounts>(`/api/logs/counts?${query}`, refreshCounter, 130_000)
  const tasks = useLogSource<{ events?: Event[]; error?: string }>(
    `/api/events?limit=50&since_days=${clampedDays}`, refreshCounter, 15_000)
  const messages = useLogSource<{ notifications?: Notification[]; error?: string }>(
    "/api/notifications", refreshCounter, 30_000)
  const backupReply = useLogSource<BackupList>("/api/backups?scope=guests", refreshCounter, 60_000)
  const inventory = useMemo(() => backupReply == null ? backupReply : guestBackups(backupReply), [backupReply])

  const loading = journal === undefined
  useEffect(() => {
    if (!loading) setFirstLoad(false)
  }, [loading])
  const rows = useMemo(() => {
    if (!Array.isArray(journal) && journal?.error !== undefined) return null
    return textRows(Array.isArray(journal) ? journal : journal?.logs, ["timestamp", "level", "service", "message"])
  }, [journal])
  const logs = rows ?? []
  const error = !loading && !rows ? t("systemLogs.errors.loadFailed") : null
  // Failed counts include zeros for compatibility with older clients.
  const logsCounts = counts?.since_days === clampedDays && counts.error === undefined ? counts : undefined
  const events = tasks?.error === undefined ? textRows(tasks?.events, ["upid", "starttime", "type", "status", "level"]) : null
  const eventsError = tasks !== undefined && !events ? t("systemLogs.errors.eventsFailed") : null
  const notifications = messages?.error === undefined
    ? textRows(messages?.notifications, ["timestamp", "service", "type", "message", "source"]) : null

  // Reset pagination when filters change
  useEffect(() => {
    setDisplayedLogsCount(100)
  }, [searchTerm, levelFilter, serviceFilter, dateFilter, customDays, exclusionQuery])

  const refreshData = () => {
    setSelectedBackup(null)
    setRefreshCounter((prev) => prev + 1)
  }

  const handleDownloadLogs = async () => {
    try {
      // Generate filename based on active filters
      const filters = []
      filters.push(`${clampedDays}days`)

      if (levelFilter !== "all") {
        filters.push(levelFilter)
      }
      if (serviceFilter !== "all") {
        filters.push(serviceFilter)
      }
      if (searchTerm) {
        filters.push("searched")
      }

      const filename = `proxmox_logs_${filters.length > 0 ? filters.join("_") + "_" : ""}${new Date().toISOString().split("T")[0]}.txt`

      // Generate log content
      const logContent = [
        t("systemLogs.export.title"),
        `${t("systemLogs.fields.generated")}: ${new Date().toISOString()}`,
        `${t("systemLogs.cards.totalEntries")}: ${filteredCombinedLogs.length.toLocaleString()}`,
        ``,
        `${t("systemLogs.export.filtersApplied")}:`,
        `- ${t("systemLogs.filters.dateRange")}: ${t("systemLogs.filters.daysAgo", { count: clampedDays })}`,
        `- ${t("systemLogs.fields.level")}: ${levelFilter === "all" ? t("systemLogs.filters.allLevels") : levelLabel(levelFilter)}`,
        `- ${t("systemLogs.fields.service")}: ${serviceFilter === "all" ? t("systemLogs.filters.allServices") : serviceFilter}`,
        `- ${t("systemLogs.fields.search")}: ${searchTerm || t("systemLogs.fields.none")}`,
        `- ${t("systemLogs.filters.hiddenTexts")}: ${exclusions.length ? exclusions.join(" · ") : t("systemLogs.fields.none")}`,
        ...(eventsError ? [``, eventsError] : []),
        ``,
        `${"=".repeat(80)}`,
        ``,
        ...filteredCombinedLogs.map((log) => {
          const lines = [
            `[${log.timestamp}] ${levelLabel(log.level)} - ${log.service}${log.isEvent ? ` [${t("systemLogs.badges.event")}]` : ""}`,
            `${t("systemLogs.fields.message")}: ${log.message}`,
            `${t("systemLogs.fields.source")}: ${log.source}`,
          ]
          if (log.pid) lines.push(`PID: ${log.pid}`)
          if (log.hostname) lines.push(`${t("systemLogs.fields.hostname")}: ${log.hostname}`)
          lines.push(`${"-".repeat(80)}`)
          return lines.join("\n")
        }),
      ].join("\n")

      // Create and download blob
      const blob = new Blob([logContent], { type: "text/plain" })
      const url = window.URL.createObjectURL(blob)
      const a = document.createElement("a")
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      window.URL.revokeObjectURL(url)
      document.body.removeChild(a)
    } catch (err) {
      console.error("Error exporting logs:", err)
    }
  }

  const extractUPID = (message: string): string | null => {
    const upidMatch = message.match(/UPID:[^\s:]+:[^\s:]+:[^\s:]+:[^\s:]+:[^\s:]+:[^\s:]*:[^\s:]*:?[^\s]*/)
    return upidMatch ? upidMatch[0] : null
  }

  const handleDownloadNotificationLog = async (notification: Notification) => {
    try {
      const upid = extractUPID(notification.message)

      if (upid) {
        // Try to fetch the complete task log from Proxmox.
        // We use a direct fetch (not fetchApi) because the response is
        // text/plain — fetchApi assumes JSON and would throw on parse,
        // landing in the silent catch below. Audit residual #fetchApi-text-arg.
        try {
          const token = getAuthToken()
          const headers: Record<string, string> = {}
          if (token) headers["Authorization"] = `Bearer ${token}`
          const resp = await fetch(getApiUrl(`/api/task-log/${encodeURIComponent(upid)}`), {
            headers,
            cache: "no-store",
          })
          if (!resp.ok) {
            throw new Error(`task-log fetch failed: ${resp.status}`)
          }
          const taskLog = await resp.text()

          // Download the complete task log
          const blob = new Blob(
            [
              `${t("systemLogs.download.taskLog")}\n`,
              `================\n\n`,
              `UPID: ${upid}\n`,
              `${t("systemLogs.fields.timestamp")}: ${notification.timestamp}\n`,
              `${t("systemLogs.fields.service")}: ${notification.service}\n`,
              `${t("systemLogs.fields.source")}: ${notification.source}\n\n`,
              `${t("systemLogs.download.completeTaskLog")}:\n`,
              `${"-".repeat(80)}\n`,
              `${taskLog}\n`,
            ],
            { type: "text/plain" },
          )

          const url = window.URL.createObjectURL(blob)
          const a = document.createElement("a")
          a.href = url
          a.download = `task_log_${upid.replace(/:/g, "_")}_${notification.timestamp.replace(/[:\s]/g, "_")}.txt`
          document.body.appendChild(a)
          a.click()
          window.URL.revokeObjectURL(url)
          document.body.removeChild(a)
          return
        } catch {
          // Fall through to download notification message
        }
      }

      // If no UPID or failed to fetch task log, download the notification message
      const blob = new Blob(
        [
          `${t("systemLogs.modals.notificationTitle")}\n`,
          `==================\n\n`,
          `${t("systemLogs.fields.timestamp")}: ${notification.timestamp}\n`,
          `${t("systemLogs.fields.type")}: ${notification.type}\n`,
          `${t("systemLogs.fields.service")}: ${notification.service}\n`,
          `${t("systemLogs.fields.source")}: ${notification.source}\n\n`,
          `${t("systemLogs.download.completeMessage")}:\n`,
          `${notification.message}\n`,
        ],
        { type: "text/plain" },
      )

      const url = window.URL.createObjectURL(blob)
      const a = document.createElement("a")
      a.href = url
      a.download = `notification_${notification.timestamp.replace(/[:\s]/g, "_")}.txt`
      document.body.appendChild(a)
      a.click()
      window.URL.revokeObjectURL(url)
      document.body.removeChild(a)
    } catch {
      // Download failed silently
    }
  }

  const safeToLowerCase = (value: any): string => {
    if (value === null || value === undefined) return ""
    return String(value).toLowerCase()
  }

  const combinedLogs: CombinedLogEntry[] = useMemo(
    () =>
      [
        ...logs.map((log) => ({ ...log, isEvent: false, sortTimestamp: new Date(log.timestamp).getTime() })),
        ...(events ?? []).map((event) => ({
          timestamp: event.starttime,
          level: event.level,
          service: event.type,
          message: `${event.type}${event.vmid ? ` (VM/CT ${event.vmid})` : ""} - ${event.status}`,
          source: `${t("systemLogs.fields.node")}: ${event.node} • ${t("systemLogs.fields.user")}: ${event.user}`,
          isEvent: true,
          eventData: event,
          sortTimestamp: new Date(event.starttime).getTime(),
        })),
      ].sort((a, b) => b.sortTimestamp - a.sortTimestamp),
    [logs, events],
  )

  const filteredCombinedLogs = useMemo(
    () =>
      combinedLogs.filter((log) => {
        const searchTermLower = safeToLowerCase(searchTerm)

        const matchesSearch = !searchTermLower ||
          safeToLowerCase(log.message).includes(searchTermLower) ||
          safeToLowerCase(log.service).includes(searchTermLower) ||
          safeToLowerCase(log.pid).includes(searchTermLower) ||
          safeToLowerCase(log.hostname).includes(searchTermLower) ||
          safeToLowerCase(log.unit).includes(searchTermLower)
        const matchesLevel = levelFilter === "all" || log.level === levelFilter
        const matchesService = serviceFilter === "all" || log.service === serviceFilter
        // Events are not read from the journal: they are hidden here.
        const message = safeToLowerCase(log.message)
        const excluded = exclusions.some((text) => message.includes(text.toLowerCase()))

        return matchesSearch && matchesLevel && matchesService && !excluded
      }),
    [combinedLogs, searchTerm, levelFilter, serviceFilter, exclusions],
  )

  const displayedLogs = filteredCombinedLogs.slice(0, displayedLogsCount)
  const hasMoreLogs = displayedLogsCount < filteredCombinedLogs.length

  const getLevelColor = (level: string) => {
    switch (level) {
      case "error":
      case "critical":
      case "emergency":
      case "alert":
        return "bg-red-500/10 text-red-500 border-red-500/20"
      case "warning":
        return "bg-yellow-500/10 text-yellow-500 border-yellow-500/20"
      case "info":
      case "notice":
        return "bg-blue-500/10 text-blue-500 border-blue-500/20"
      case "success":
        return "bg-green-500/10 text-green-500 border-green-500/20"
      default:
        return "bg-gray-500/10 text-gray-500 border-gray-500/20"
    }
  }

  const levelLabel = (level: string) => {
    const key = `systemLogs.levels.${safeToLowerCase(level)}`
    const translated = t(key)
    return translated === key ? String(level).toUpperCase() : translated
  }

  const getLevelIcon = (level: string) => {
    switch (level) {
      case "error":
      case "critical":
      case "emergency":
      case "alert":
        return <XCircle className="h-3 w-3 mr-1" />
      case "warning":
        return <AlertTriangle className="h-3 w-3 mr-1" />
      case "info":
      case "notice":
        return <Info className="h-3 w-3 mr-1" />
      case "success":
        return <CheckCircle className="h-3 w-3 mr-1" />
      default:
        return <CheckCircle className="h-3 w-3 mr-1" />
    }
  }

  const getNotificationIcon = (type: string) => {
    switch (type) {
      case "email":
        return <Mail className="h-4 w-4 text-blue-500" />
      case "webhook":
        return <Activity className="h-4 w-4 text-purple-500" />
      case "alert":
        return <AlertTriangle className="h-4 w-4 text-yellow-500" />
      case "error":
        return <XCircle className="h-4 w-4 text-red-500" />
      case "success":
        return <CheckCircle className="h-4 w-4 text-green-500" />
      default:
        return <Bell className="h-4 w-4 text-gray-500" />
    }
  }

  const getNotificationTypeColor = (type: string) => {
    if (!type) return "bg-gray-500/10 text-gray-500 border-gray-500/20"

    switch (safeToLowerCase(type)) {
      case "error":
        return "bg-red-500/10 text-red-500 border-red-500/20"
      case "warning":
        return "bg-yellow-500/10 text-yellow-500 border-yellow-500/20"
      case "info":
        return "bg-blue-500/10 text-blue-500 border-blue-500/20"
      case "success":
        return "bg-green-500/10 text-green-500 border-green-500/20"
      default:
        return "bg-gray-500/10 text-gray-500 border-gray-500/20"
    }
  }

  const getNotificationSourceColor = (source: string) => {
    if (!source) return "bg-gray-500/10 text-gray-500 border-gray-500/20"

    switch (safeToLowerCase(source)) {
      case "task-log":
        return "bg-purple-500/10 text-purple-500 border-purple-500/20"
      case "journal":
        return "bg-cyan-500/10 text-cyan-500 border-cyan-500/20"
      case "system":
        return "bg-orange-500/10 text-orange-500 border-orange-500/20"
      default:
        return "bg-gray-500/10 text-gray-500 border-gray-500/20"
    }
  }

  const formatCount = (value?: number) =>
    value !== undefined && Number.isSafeInteger(value) && value >= 0
      ? value.toLocaleString(language)
      : <span title={t("common.notAvailable")} aria-label={t("common.notAvailable")}>—</span>

  const uniqueServices = useMemo(
    () => [...new Set(logs.map((log) => log.service).filter(Boolean))].sort((a, b) => a.localeCompare(b)),
    [logs],
  )

  const getBackupTypeColor = (type: Backup["type"]) => {
    return type === "qemu"
      ? "bg-cyan-500/10 text-cyan-500 border-cyan-500/20"
      : "bg-orange-500/10 text-orange-500 border-orange-500/20"
  }

  const getBackupTypeLabel = (type: Backup["type"]) => type === "qemu" ? "VM" : "LXC"

  const getBackupStorageType = (volid: string): "pbs" | "pve" => {
    // PBS backups have format: storage:backup/type/vmid/timestamp
    // PVE backups have format: storage:backup/vzdump-type-vmid-timestamp.vma.zst
    if (volid.includes(":backup/vm/") || volid.includes(":backup/ct/")) {
      return "pbs"
    }
    return "pve"
  }

  const getBackupStorageColor = (volid: string) => {
    const type = getBackupStorageType(volid)
    return type === "pbs"
      ? "bg-purple-500/10 text-purple-500 border-purple-500/20"
      : "bg-blue-500/10 text-blue-500 border-blue-500/20"
  }

  const getBackupStorageLabel = (volid: string) => {
    const type = getBackupStorageType(volid)
    return type === "pbs" ? "PBS" : "PVE"
  }

  const formatBytes = (bytes: number) => {
    if (bytes === 0) return "0 B"
    const k = 1024
    const sizes = ["B", "KB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB"]
    const i = Math.floor(Math.log(bytes) / Math.log(k))
    return `${(bytes / Math.pow(k, i)).toFixed(2)} ${sizes[i]}`
  }

  const backups = inventory?.backups ?? []
  const backupNotice = inventory === undefined ? t("vmLxc.backups.loading")
    : inventory === null ? t("systemLogs.backups.unavailable")
    : inventory.incomplete ? t("systemLogs.backups.partial") : null
  const showTotals = inventory && (!inventory.incomplete || backups.length > 0)
  const backupSize = showTotals ? formatBytes(backups.reduce((sum, b) => sum + b.size, 0)) : "—"
  const hasPbs = backups.some(b => getBackupStorageType(b.volid) === "pbs")
  const sizeLabel = !hasPbs ? t("systemLogs.backups.totalSize")
    : backups.some(b => getBackupStorageType(b.volid) === "pve")
      ? t("systemLogs.backups.mixedSize") : t("storageAnalysis.logicalSize")
  const backupCount = (type?: Backup["type"]) =>
    formatCount(showTotals ? (type ? backups.filter((b) => b.type === type).length : backups.length) : undefined)

  const getSectionIcon = (section: string) => {
    switch (section) {
      case "logs":
        return <Terminal className="h-4 w-4" />
      case "events":
        return <Activity className="h-4 w-4" />
      case "backups":
        return <Database className="h-4 w-4" />
      case "notifications":
        return <Bell className="h-4 w-4" />
      default:
        return <Terminal className="h-4 w-4" />
    }
  }

  const getSectionLabel = (section: string) => {
    switch (section) {
      case "logs":
        return t("systemLogs.tabs.logs")
      case "events":
        return t("systemLogs.tabs.events")
      case "backups":
        return t("systemLogs.tabs.backups")
      case "notifications":
        return t("systemLogs.tabs.notifications")
      default:
        return t("systemLogs.tabs.logs")
    }
  }

  if (loading && firstLoad) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[400px] gap-4">
        <div className="relative">
          <div className="h-12 w-12 rounded-full border-2 border-muted"></div>
          <div className="absolute inset-0 h-12 w-12 rounded-full border-2 border-transparent border-t-primary animate-spin"></div>
        </div>
        <div className="text-sm font-medium text-foreground">{t("systemLogs.loading.title")}</div>
        <p className="text-xs text-muted-foreground">{t("systemLogs.loading.description")}</p>
      </div>
    )
  }

  return (
    <div className="space-y-6 w-full max-w-full overflow-hidden">
      {loading && !firstLoad && (
        <div className="fixed inset-0 bg-background/60 backdrop-blur-sm z-50 flex items-center justify-center">
          <div className="flex flex-col items-center gap-3 p-6 rounded-xl bg-card border border-border shadow-xl">
            <div className="relative">
              <div className="h-10 w-10 rounded-full border-2 border-muted"></div>
              <div className="absolute inset-0 h-10 w-10 rounded-full border-2 border-transparent border-t-primary animate-spin"></div>
            </div>
            <div className="text-sm font-medium text-foreground">{t("systemLogs.loading.title")}</div>
          </div>
        </div>
      )}

      {/* Statistics Cards */}
      <div className="grid grid-cols-2 xl:grid-cols-4 gap-4 xl:gap-6">
        <Card className="bg-card border-border">
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("systemLogs.cards.totalEntries")}</CardTitle>
            <FileText className="h-4 w-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold text-foreground">
              {formatCount(logsCounts?.total)}
            </div>
            <p className="text-xs text-muted-foreground mt-2">{t("systemLogs.cards.selectedRange")}</p>
          </CardContent>
        </Card>

        <Card className="bg-card border-border">
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("systemLogs.cards.errors")}</CardTitle>
            <XCircle className="h-4 w-4 text-red-500" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold text-red-500">{formatCount(logsCounts?.errors)}</div>
            <p className="text-xs text-muted-foreground mt-2">{t("systemLogs.cards.requiresAttention")}</p>
          </CardContent>
        </Card>

        <Card className="bg-card border-border">
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("systemLogs.cards.warnings")}</CardTitle>
            <AlertTriangle className="h-4 w-4 text-yellow-500" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold text-yellow-500">{formatCount(logsCounts?.warnings)}</div>
            <p className="text-xs text-muted-foreground mt-2">{t("systemLogs.cards.monitorClosely")}</p>
          </CardContent>
        </Card>

        <Card className="bg-card border-border">
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("systemLogs.cards.backups")}</CardTitle>
            <Database className="h-4 w-4 text-blue-500" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold text-blue-500">{backupCount()}</div>
            <p className="text-xs text-muted-foreground mt-2" role="status">
              {showTotals && backupSize}
              {hasPbs && <span className="block">{sizeLabel}</span>}
              {backupNotice && <span className="block">{backupNotice}</span>}
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Main Content with Tabs */}
      <Card className="bg-card border-border w-full max-w-full overflow-hidden">
        <CardHeader>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <CardTitle className="text-foreground flex items-center">
              <Activity className="h-5 w-5 mr-2 shrink-0" />
              {t("systemLogs.title")}
            </CardTitle>
            <Button variant="outline" size="sm" onClick={refreshData} disabled={loading} className="self-start sm:self-auto">
              <RefreshCw className={`h-4 w-4 mr-2 ${loading ? "animate-spin" : ""}`} />
              {t("actions.refresh")}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="max-w-full overflow-hidden">
          <Tabs value={activeTab} onValueChange={setActiveTab} className="w-full max-w-full">
            <TabsList className="hidden md:grid w-full grid-cols-3">
              <TabsTrigger value="logs" className="data-[state=active]:bg-blue-500 data-[state=active]:text-white">
                <Terminal className="h-4 w-4 mr-2" />
                {t("systemLogs.tabs.logs")}
              </TabsTrigger>
              <TabsTrigger value="backups" className="data-[state=active]:bg-blue-500 data-[state=active]:text-white">
                <Database className="h-4 w-4 mr-2" />
                {t("systemLogs.tabs.backups")}
              </TabsTrigger>
              <TabsTrigger
                value="notifications"
                className="data-[state=active]:bg-blue-500 data-[state=active]:text-white"
              >
                <Bell className="h-4 w-4 mr-2" />
                {t("systemLogs.tabs.notifications")}
              </TabsTrigger>
            </TabsList>

            <div className="md:hidden mb-4">
              <Sheet open={isMobileMenuOpen} onOpenChange={setIsMobileMenuOpen}>
                <SheetTrigger asChild>
                  <Button
                    variant="outline"
                    className={`w-full justify-start gap-2 ${
                      activeTab === "logs" || activeTab === "backups" || activeTab === "notifications"
                        ? "bg-blue-500/10 text-blue-500"
                        : "bg-transparent"
                    }`}
                  >
                    <Menu className="h-4 w-4" />
                    {getSectionIcon(activeTab)}
                    <span>{getSectionLabel(activeTab)}</span>
                  </Button>
                </SheetTrigger>
                <SheetContent side="left" className="w-[280px]">
                  <SheetHeader>
                    <SheetTitle>{t("systemLogs.sections")}</SheetTitle>
                  </SheetHeader>
                  <div className="mt-6 space-y-2">
                    <Button
                      variant="ghost"
                      className={`w-full justify-start gap-2 ${
                        activeTab === "logs"
                          ? "bg-blue-500/10 text-blue-500 border-l-4 border-blue-500 rounded-l-none"
                          : ""
                      }`}
                      onClick={() => {
                        setActiveTab("logs")
                        setIsMobileMenuOpen(false)
                      }}
                    >
                      <Terminal className="h-4 w-4" />
                      {t("systemLogs.tabs.logs")}
                    </Button>
                    <Button
                      variant="ghost"
                      className={`w-full justify-start gap-2 ${
                        activeTab === "backups"
                          ? "bg-blue-500/10 text-blue-500 border-l-4 border-blue-500 rounded-l-none"
                          : ""
                      }`}
                      onClick={() => {
                        setActiveTab("backups")
                        setIsMobileMenuOpen(false)
                      }}
                    >
                      <Database className="h-4 w-4" />
                      {t("systemLogs.tabs.backups")}
                    </Button>
                    <Button
                      variant="ghost"
                      className={`w-full justify-start gap-2 ${
                        activeTab === "notifications"
                          ? "bg-blue-500/10 text-blue-500 border-l-4 border-blue-500 rounded-l-none"
                          : ""
                      }`}
                      onClick={() => {
                        setActiveTab("notifications")
                        setIsMobileMenuOpen(false)
                      }}
                    >
                      <Bell className="h-4 w-4" />
                      {t("systemLogs.tabs.notifications")}
                    </Button>
                  </div>
                </SheetContent>
              </Sheet>
            </div>

            {/* Logs Tab - Ahora incluye logs y eventos unificados */}
            <TabsContent value="logs" className="space-y-4 max-w-full overflow-hidden">
              <div className="flex flex-col sm:flex-row gap-4 max-w-full">
                <div className="flex-1 min-w-0">
                  <div className="relative">
                    <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                    <Input
                      placeholder={t("systemLogs.filters.searchPlaceholder")}
                      value={searchTerm}
                      onChange={(e) => setSearchTerm(e.target.value)}
                      className="pl-10 bg-background border-border"
                    />
                  </div>
                </div>

                <Select value={dateFilter} onValueChange={setDateFilter}>
                  <SelectTrigger className="w-full sm:w-[180px] bg-background border-border">
                    <SelectValue placeholder={t("systemLogs.filters.timeRange")} />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="1">{t("systemLogs.filters.oneDay")}</SelectItem>
                    <SelectItem value="3">{t("systemLogs.filters.threeDays")}</SelectItem>
                    <SelectItem value="7">{t("systemLogs.filters.oneWeek")}</SelectItem>
                    <SelectItem value="14">{t("systemLogs.filters.twoWeeks")}</SelectItem>
                    <SelectItem value="30">{t("systemLogs.filters.oneMonth")}</SelectItem>
                    <SelectItem value="custom">{t("systemLogs.filters.customDays")}</SelectItem>
                  </SelectContent>
                </Select>

                {dateFilter === "custom" && (
                  <Input
                    type="number"
                    placeholder={t("systemLogs.filters.daysAgoPlaceholder")}
                    value={customDays}
                    onChange={(e) => setCustomDays(e.target.value)}
                    className="w-full sm:w-[120px] bg-background border-border"
                    min="1"
                    max="90"
                    onBlur={() => setCustomDays(String(clampedDays))}
                  />
                )}

                <Select value={levelFilter} onValueChange={setLevelFilter}>
                  <SelectTrigger className="w-full sm:w-[180px] bg-background border-border">
                    <SelectValue placeholder={t("systemLogs.filters.byLevel")} />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t("systemLogs.filters.allLevels")}</SelectItem>
                    <SelectItem value="error">{t("systemLogs.levels.error")}</SelectItem>
                    <SelectItem value="warning">{t("systemLogs.levels.warning")}</SelectItem>
                    <SelectItem value="info">{t("systemLogs.levels.info")}</SelectItem>
                  </SelectContent>
                </Select>

                <Select value={serviceFilter} onValueChange={setServiceFilter}>
                  <SelectTrigger className="w-full sm:w-[180px] bg-background border-border">
                    <SelectValue placeholder={t("systemLogs.filters.byService")} />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem key="service-all" value="all">
                      {t("systemLogs.filters.allServices")}
                    </SelectItem>
                    {uniqueServices.map((service) => (
                      <SelectItem key={`service-${service}`} value={service}>
                        {service}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>

                <Button variant="outline" className="border-border bg-transparent" onClick={handleDownloadLogs} disabled={loading || tasks === undefined || !!error}>
                  <Download className="h-4 w-4 mr-2" />
                  {t("systemLogs.export.button")}
                </Button>
              </div>

              <div className="flex flex-col sm:flex-row sm:items-center gap-2 max-w-full">
                <form
                  className="relative flex-1 min-w-0 sm:max-w-md"
                  onSubmit={(e) => {
                    e.preventDefault()
                    addExclusion(exclusionDraft)
                    setExclusionDraft("")
                  }}
                >
                  <EyeOff className="absolute left-3 top-1/2 transform -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                  <Input
                    placeholder={t("systemLogs.filters.excludePlaceholder")}
                    value={exclusionDraft}
                    maxLength={MAX_EXCLUSION_LENGTH}
                    disabled={exclusions.length >= MAX_EXCLUSIONS}
                    onChange={(e) => setExclusionDraft(e.target.value)}
                    className="pl-10 bg-background border-border"
                  />
                </form>
                {exclusions.length > 0 && (
                  <div className="flex flex-wrap gap-2 min-w-0">
                    {exclusions.map((text) => (
                      <Badge key={text} variant="outline" className="gap-1 max-w-full bg-muted/40 border-border">
                        <span className="truncate max-w-[16rem]" title={text}>{text}</span>
                        <button
                          type="button"
                          aria-label={t("systemLogs.filters.excludeRemove", { text })}
                          className="rounded-sm opacity-70 hover:opacity-100"
                          onClick={() => saveExclusions(exclusions.filter((item) => item !== text))}
                        >
                          <X className="h-3 w-3" />
                        </button>
                      </Badge>
                    ))}
                  </div>
                )}
              </div>

              {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
              {!error && tasks === undefined && (
                <p role="status" className="text-sm text-muted-foreground">{t("systemLogs.tabs.events")} · {t("app.loading")}</p>
              )}
              {!error && eventsError && <p role="alert" className="text-sm text-amber-500">{eventsError}</p>}
              <ScrollArea className="h-[600px] w-full rounded-md border border-border overflow-hidden [&>[data-radix-scroll-area-viewport]>div]:!block">
                <div className="space-y-2 p-4 w-full min-w-0">
                  {displayedLogs.map((log, index) => {
                    // Generate a more stable unique key
                    const timestampMs = new Date(log.timestamp).getTime()
                    const uniqueKey = log.eventData
                      ? `event-${log.eventData.upid.replace(/:/g, "-")}-${timestampMs}`
                      : `log-${timestampMs}-${log.service?.substring(0, 10) || "unknown"}-${log.pid || "nopid"}-${index}`

                    return (
                      <div
                        key={uniqueKey}
                        className="flex flex-col md:flex-row md:items-start space-y-2 md:space-y-0 md:space-x-4 p-3 rounded-lg border border-white/10 sm:border-border bg-white/5 sm:bg-card sm:hover:bg-white/5 transition-colors cursor-pointer overflow-hidden w-full max-w-full min-w-0"
                        onClick={() => {
                          if (log.eventData) {
                            setSelectedEvent(log.eventData)
                            setIsEventModalOpen(true)
                          } else {
                            setSelectedLog(log as SystemLog)
                            // The first line of the message, ready to trim to what repeats.
                            setModalExclusion(String(log.message || "").split("\n")[0].trim().slice(0, MAX_EXCLUSION_LENGTH))
                            setIsLogModalOpen(true)
                          }
                        }}
                      >
                        <div className="flex-shrink-0 flex gap-2 flex-wrap">
                          <Badge variant="outline" className={getLevelColor(log.level)}>
                            {getLevelIcon(log.level)}
                            {levelLabel(log.level)}
                          </Badge>
                          {log.eventData && (
                            <Badge variant="outline" className="bg-purple-500/10 text-purple-500 border-purple-500/20">
                              <Activity className="h-3 w-3 mr-1" />
                              {t("systemLogs.badges.event")}
                            </Badge>
                          )}
                        </div>

                        <div className="flex-1 min-w-0 overflow-hidden">
                          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between mb-1 gap-1">
                            <div className="text-sm font-medium text-foreground truncate min-w-0">{log.service}</div>
                            <div className="text-xs text-muted-foreground font-mono truncate sm:ml-2 sm:flex-shrink-0">
                              {log.timestamp}
                            </div>
                          </div>
                          <div className="text-sm text-foreground mb-1 line-clamp-2 break-words overflow-hidden">
                            {log.message || "…"}
                          </div>
                          <div className="text-xs text-muted-foreground break-words overflow-hidden sm:truncate">
                            {log.source}
                            {log.unit && log.unit !== log.service && ` • ${t("systemLogs.fields.unit")}: ${log.unit}`}
                            {log.pid && ` • PID: ${log.pid}`}
                            {log.hostname && ` • ${t("systemLogs.fields.host")}: ${log.hostname}`}
                          </div>
                        </div>
                      </div>
                    )
                  })}

                  {!loading && !error && tasks !== undefined && displayedLogs.length === 0 && (
                    <div className="text-center py-8 text-muted-foreground">
                      <FileText className="h-12 w-12 mx-auto mb-4 opacity-50" />
                      <p>{t("systemLogs.empty.logs")}</p>
                    </div>
                  )}

                  {hasMoreLogs && (
                    <div className="flex justify-center pt-4 w-full">
                      <Button
                        variant="outline"
                        onClick={() => setDisplayedLogsCount((prev) => prev + 200)}
                        className="border-border"
                      >
                        <RefreshCw className="h-4 w-4 mr-2" />
                        {t("systemLogs.loadMore", { count: filteredCombinedLogs.length - displayedLogsCount })}
                      </Button>
                    </div>
                  )}
                </div>
              </ScrollArea>
            </TabsContent>

            {/* Backups Tab */}
            <TabsContent value="backups" className="space-y-4">
              {backupNotice && <p role="status" className="text-sm text-muted-foreground">{backupNotice}</p>}
              <div className="space-y-4 mb-4">
                {/* First row: VM and LXC backups */}
                <div className="grid grid-cols-2 md:grid-cols-3 gap-4">
                  <Card className="bg-card/50 border-border">
                    <CardContent className="pt-6">
                      <div className="text-2xl font-bold text-cyan-500">{backupCount("qemu")}</div>
                      <p className="text-xs text-muted-foreground mt-1">{t("systemLogs.backups.vm")}</p>
                    </CardContent>
                  </Card>
                  <Card className="bg-card/50 border-border">
                    <CardContent className="pt-6">
                      <div className="text-2xl font-bold text-orange-500">{backupCount("lxc")}</div>
                      <p className="text-xs text-muted-foreground mt-1">{t("systemLogs.backups.lxc")}</p>
                    </CardContent>
                  </Card>
                  <Card className="bg-card/50 border-border hidden md:block">
                    <CardContent className="pt-6">
                      <div className="text-2xl font-bold text-foreground">{backupSize}</div>
                      <p className="text-xs text-muted-foreground mt-1">{sizeLabel}</p>
                    </CardContent>
                  </Card>
                </div>

                {/* Second row: Total Size (mobile only, full width) */}
                <Card className="bg-card/50 border-border md:hidden">
                  <CardContent className="pt-6">
                    <div className="text-2xl font-bold text-foreground">{backupSize}</div>
                    <p className="text-xs text-muted-foreground mt-1">{sizeLabel}</p>
                  </CardContent>
                </Card>
                {hasPbs && <p className="text-sm text-muted-foreground">PBS · {t("storageAnalysis.pbsNote")}</p>}
              </div>

              <ScrollArea hidden={!showTotals} className="h-[500px] w-full rounded-md border border-border [&>[data-radix-scroll-area-viewport]>div]:!block">
                <div className="space-y-2 p-4">
                  {backups.map((backup, index) => {
                    const uniqueKey = `backup-${backup.volid.replace(/[/:]/g, "-")}-${backup.timestamp || index}`

                    return (
                      <div
                        key={uniqueKey}
                        className="flex items-start space-x-4 p-3 rounded-lg border border-white/10 sm:border-border bg-white/5 sm:bg-card sm:hover:bg-white/5 transition-colors cursor-pointer"
                        role="button"
                        tabIndex={0}
                        aria-haspopup="dialog"
                        onClick={() => setSelectedBackup(backup)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault()
                            setSelectedBackup(backup)
                          }
                        }}
                      >
                        <div className="flex-shrink-0">
                          <HardDrive className="h-5 w-5 text-blue-500" />
                        </div>

                        <div className="flex-1 min-w-0">
                          <div className="flex items-center justify-between mb-1 gap-2 flex-wrap">
                            <div className="flex items-center gap-2 flex-wrap">
                              <Badge variant="outline" className={getBackupTypeColor(backup.type)}>
                                {getBackupTypeLabel(backup.type)}
                              </Badge>
                              <Badge variant="outline" className={getBackupStorageColor(backup.volid)}>
                                {getBackupStorageLabel(backup.volid)}
                              </Badge>
                            </div>
                            <Badge
                              variant="outline"
                              className="bg-green-500/10 text-green-500 border-green-500/20 whitespace-nowrap"
                            >
                              {backup.size_human}
                            </Badge>
                          </div>
                          <div className="text-xs text-muted-foreground mb-1 truncate">{t("systemLogs.fields.storage")}: {backup.storage}</div>
                          <div className="text-xs text-muted-foreground flex items-center">
                            <Calendar className="h-3 w-3 mr-1 flex-shrink-0" />
                            <span className="truncate">{backup.created}</span>
                          </div>
                        </div>
                      </div>
                    )
                  })}

                  {!backupNotice && backups.length === 0 && (
                    <div className="text-center py-8 text-muted-foreground">
                      <Database className="h-12 w-12 mx-auto mb-4 opacity-50" />
                      <p>{t("systemLogs.empty.backups")}</p>
                    </div>
                  )}
                </div>
              </ScrollArea>
            </TabsContent>

            {/* Notifications Tab */}
            <TabsContent value="notifications" className="space-y-4">
              <ScrollArea className="h-[600px] w-full rounded-md border border-border [&>[data-radix-scroll-area-viewport]>div]:!block">
                <div className="space-y-2 p-4">
                  {messages === undefined && <p role="status">{t("app.loading")}</p>}
                  {messages !== undefined && !notifications && (
                    <p role="alert" className="text-sm text-destructive">{t("systemLogs.errors.notificationsFailed")}</p>
                  )}
                  {notifications?.map((notification, index) => {
                    const timestampMs = new Date(notification.timestamp).getTime()
                    const uniqueKey = `notification-${timestampMs}-${notification.service?.substring(0, 10) || "unknown"}-${notification.source?.substring(0, 10) || "unknown"}-${index}`

                    return (
                      <div
                        key={uniqueKey}
                        className="flex flex-col md:flex-row md:items-start space-y-2 md:space-y-0 md:space-x-4 p-3 rounded-lg border border-white/10 sm:border-border bg-white/5 sm:bg-card sm:hover:bg-white/5 transition-colors cursor-pointer overflow-hidden w-full"
                        onClick={() => {
                          setSelectedNotification(notification)
                          setIsNotificationModalOpen(true)
                        }}
                      >
                        <div className="flex-shrink-0 flex gap-2 flex-wrap">
                          <Badge variant="outline" className={getNotificationTypeColor(notification.type)}>
                            {notification.type ? levelLabel(notification.type) : t("app.unknown")}
                          </Badge>
                          <Badge variant="outline" className={getNotificationSourceColor(notification.source)}>
                            {notification.source === "task-log" && <Activity className="h-3 w-3 mr-1" />}
                            {notification.source === "journal" && <FileText className="h-3 w-3 mr-1" />}
                            {notification.source ? notification.source.toUpperCase() : t("app.unknown")}
                          </Badge>
                        </div>

                        <div className="flex-1 min-w-0 overflow-hidden">
                          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between mb-1 gap-1">
                            <div className="text-sm font-medium text-foreground truncate">{notification.service}</div>
                            <div className="text-xs text-muted-foreground font-mono truncate">
                              {notification.timestamp}
                            </div>
                          </div>
                          <div className="text-sm text-foreground mb-1 line-clamp-2 break-all overflow-hidden">
                            {notification.message || "…"}
                          </div>
                          <div className="text-xs text-muted-foreground break-words overflow-hidden">
                            {t("systemLogs.fields.service")}: {notification.service} • {t("systemLogs.fields.source")}: {notification.source}
                          </div>
                        </div>
                      </div>
                    )
                  })}

                  {notifications?.length === 0 && (
                    <div className="text-center py-8 text-muted-foreground">
                      <Bell className="h-12 w-12 mx-auto mb-4 opacity-50" />
                      <p>{t("systemLogs.empty.notifications")}</p>
                    </div>
                  )}
                </div>
              </ScrollArea>
            </TabsContent>
          </Tabs>
        </CardContent>
      </Card>

      <Dialog open={isLogModalOpen} onOpenChange={setIsLogModalOpen}>
        <DialogContent className="max-w-[95vw] sm:max-w-3xl max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <FileText className="h-5 w-5" />
              {t("systemLogs.modals.logTitle")}
            </DialogTitle>
            <DialogDescription>{t("systemLogs.modals.logDescription")}</DialogDescription>
          </DialogHeader>
          {selectedLog && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.level")}</div>
                  <Badge variant="outline" className={getLevelColor(selectedLog.level)}>
                    {getLevelIcon(selectedLog.level)}
                    {levelLabel(selectedLog.level)}
                  </Badge>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.service")}</div>
                  <div className="text-sm text-foreground break-all overflow-hidden">{selectedLog.service}</div>
                </div>
                <div className="sm:col-span-2">
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.timestamp")}</div>
                  <div className="text-sm text-foreground font-mono break-all overflow-hidden">
                    {selectedLog.timestamp}
                  </div>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.source")}</div>
                  <div className="text-sm text-foreground break-all overflow-hidden">{selectedLog.source}</div>
                </div>
                {selectedLog.unit && (
                  <div>
                    <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.systemdUnit")}</div>
                    <div className="text-sm text-foreground font-mono break-all overflow-hidden">{selectedLog.unit}</div>
                  </div>
                )}
                {selectedLog.pid && (
                  <div>
                    <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.processId")}</div>
                    <div className="text-sm text-foreground font-mono">{selectedLog.pid}</div>
                  </div>
                )}
                {selectedLog.hostname && (
                  <div className="sm:col-span-2">
                    <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.hostname")}</div>
                    <div className="text-sm text-foreground break-all overflow-hidden">{selectedLog.hostname}</div>
                  </div>
                )}
              </div>
              <div>
                <div className="text-sm font-medium text-muted-foreground mb-2">{t("systemLogs.fields.message")}</div>
                <div className="p-4 rounded-lg bg-muted/50 border border-border overflow-hidden">
                  <pre className="text-sm text-foreground whitespace-pre-wrap break-all overflow-hidden">
                    {selectedLog.message || "…"}
                  </pre>
                </div>
              </div>
              <form
                className="space-y-2"
                onSubmit={(e) => {
                  e.preventDefault()
                  addExclusion(modalExclusion)
                  setIsLogModalOpen(false)
                }}
              >
                <div className="text-sm font-medium text-muted-foreground">{t("systemLogs.modals.hideTitle")}</div>
                <div className="flex flex-col sm:flex-row gap-2">
                  <Input
                    value={modalExclusion}
                    maxLength={MAX_EXCLUSION_LENGTH}
                    onChange={(e) => setModalExclusion(e.target.value)}
                    className="flex-1 bg-background border-border font-mono text-sm"
                  />
                  <Button
                    type="submit"
                    variant="outline"
                    className="border-border bg-transparent"
                    disabled={!modalExclusion.trim() || exclusions.length >= MAX_EXCLUSIONS}
                  >
                    <EyeOff className="h-4 w-4 mr-2" />
                    {t("systemLogs.modals.hideButton")}
                  </Button>
                </div>
                <p className="text-xs text-muted-foreground">{t("systemLogs.modals.hideHint")}</p>
              </form>
            </div>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={isEventModalOpen} onOpenChange={setIsEventModalOpen}>
        <DialogContent className="max-w-[95vw] sm:max-w-3xl max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Activity className="h-5 w-5" />
              {t("systemLogs.modals.eventTitle")}
            </DialogTitle>
            <DialogDescription>{t("systemLogs.modals.eventDescription")}</DialogDescription>
          </DialogHeader>
          {selectedEvent && (
            <div className="space-y-4">
              <div className="flex gap-2">
                <Badge variant="outline" className={getLevelColor(selectedEvent.level)}>
                  {getLevelIcon(selectedEvent.level)}
                  {levelLabel(selectedEvent.level)}
                </Badge>
                <Badge variant="outline" className="bg-purple-500/10 text-purple-500 border-purple-500/20">
                  <Activity className="h-3 w-3 mr-1" />
                  {t("systemLogs.badges.event")}
                </Badge>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div className="sm:col-span-2">
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.message")}</div>
                  <div className="text-sm text-foreground break-words">{selectedEvent.status}</div>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.type")}</div>
                  <div className="text-sm text-foreground break-words">{selectedEvent.type}</div>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.node")}</div>
                  <div className="text-sm text-foreground">{selectedEvent.node}</div>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.user")}</div>
                  <div className="text-sm text-foreground break-words">{selectedEvent.user}</div>
                </div>
                {selectedEvent.vmid && (
                  <div>
                    <div className="text-sm font-medium text-muted-foreground mb-1">VM/CT ID</div>
                    <div className="text-sm text-foreground font-mono">{selectedEvent.vmid}</div>
                  </div>
                )}
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.duration")}</div>
                  <div className="text-sm text-foreground">{selectedEvent.duration}</div>
                </div>
                <div className="sm:col-span-2">
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.startTime")}</div>
                  <div className="text-sm text-foreground break-words">{selectedEvent.starttime}</div>
                </div>
                <div className="sm:col-span-2">
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.endTime")}</div>
                  <div className="text-sm text-foreground break-words">{selectedEvent.endtime}</div>
                </div>
              </div>
              <div>
                <div className="text-sm font-medium text-muted-foreground mb-2">UPID</div>
                <div className="p-4 rounded-lg bg-muted/50 border border-border">
                  <pre className="text-sm text-foreground font-mono whitespace-pre-wrap break-all">
                    {selectedEvent.upid}
                  </pre>
                </div>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={!!selectedBackup} onOpenChange={(open) => { if (!open) setSelectedBackup(null) }}>
        <DialogContent className="max-w-3xl max-h-[80vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Database className="h-5 w-5" />
              {t("systemLogs.modals.backupTitle")}
            </DialogTitle>
            <DialogDescription>{t("systemLogs.modals.backupDescription")}</DialogDescription>
          </DialogHeader>
          {selectedBackup && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.type")}</div>
                  <Badge variant="outline" className={getBackupTypeColor(selectedBackup.type)}>
                    {getBackupTypeLabel(selectedBackup.type)}
                  </Badge>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.storageType")}</div>
                  <Badge variant="outline" className={getBackupStorageColor(selectedBackup.volid)}>
                    {getBackupStorageLabel(selectedBackup.volid)}
                  </Badge>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.storage")}</div>
                  <div className="text-sm text-foreground break-words">{selectedBackup.storage}</div>
                </div>
                <div>
                  <div className="text-sm font-medium text-muted-foreground mb-1">
                    {getBackupStorageType(selectedBackup.volid) === "pbs" ? t("storageAnalysis.logicalSize") : t("systemLogs.fields.size")}
                  </div>
                  <Badge variant="outline" className="bg-green-500/10 text-green-500 border-green-500/20">
                    {selectedBackup.size_human}
                  </Badge>
                </div>
                {selectedBackup.vmid && (
                  <div>
                    <div className="text-sm font-medium text-muted-foreground mb-1">VM/CT ID</div>
                    <div className="text-sm text-foreground font-mono">{selectedBackup.vmid}</div>
                  </div>
                )}
                <div className="sm:col-span-2">
                  <div className="text-sm font-medium text-muted-foreground mb-1">{t("systemLogs.fields.created")}</div>
                  <div className="text-sm text-foreground break-words">{selectedBackup.created}</div>
                </div>
              </div>
              <div>
                <div className="text-sm font-medium text-muted-foreground mb-2">{t("systemLogs.fields.volumeId")}</div>
                <div className="p-4 rounded-lg bg-muted/50 border border-border">
                  <pre className="text-sm text-foreground font-mono whitespace-pre-wrap break-all">
                    {selectedBackup.volid}
                  </pre>
                </div>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={isNotificationModalOpen} onOpenChange={setIsNotificationModalOpen}>
        <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto w-[96vw] sm:w-full mx-2 sm:mx-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-base sm:text-lg pr-8">
              <Bell className="h-4 w-4 sm:h-5 sm:w-5 flex-shrink-0" />
              <span className="truncate">{t("systemLogs.modals.notificationTitle")}</span>
            </DialogTitle>
            <DialogDescription className="text-xs sm:text-sm">
              {t("systemLogs.modals.notificationDescription")}
            </DialogDescription>
          </DialogHeader>
          {selectedNotification && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 sm:gap-4">
                <div>
                  <div className="text-xs sm:text-sm font-medium text-muted-foreground mb-1.5">{t("systemLogs.fields.type")}</div>
                  <Badge variant="outline" className={`${getNotificationTypeColor(selectedNotification.type)} text-xs`}>
                    {selectedNotification.type ? levelLabel(selectedNotification.type) : t("app.unknown")}
                  </Badge>
                </div>
                <div>
                  <div className="text-xs sm:text-sm font-medium text-muted-foreground mb-1.5">{t("systemLogs.fields.timestamp")}</div>
                  <div className="text-xs sm:text-sm text-foreground font-mono break-all">
                    {selectedNotification.timestamp}
                  </div>
                </div>
                <div>
                  <div className="text-xs sm:text-sm font-medium text-muted-foreground mb-1.5">{t("systemLogs.fields.service")}</div>
                  <div className="text-xs sm:text-sm text-foreground break-words">{selectedNotification.service}</div>
                </div>
                <div>
                  <div className="text-xs sm:text-sm font-medium text-muted-foreground mb-1.5">{t("systemLogs.fields.source")}</div>
                  <div className="text-xs sm:text-sm text-foreground break-words">{selectedNotification.source}</div>
                </div>
              </div>
              <div>
                <div className="text-xs sm:text-sm font-medium text-muted-foreground mb-2">{t("systemLogs.fields.message")}</div>
                <div className="p-3 sm:p-4 rounded-lg bg-muted/50 border border-border max-h-[180px] sm:max-h-[300px] overflow-y-auto">
                  <pre className="text-xs sm:text-sm text-foreground whitespace-pre-wrap break-all font-mono">
                    {selectedNotification.message || "…"}
                  </pre>
                </div>
              </div>
              <div className="flex justify-end pt-2">
                <Button
                  variant="outline"
                  onClick={() => handleDownloadNotificationLog(selectedNotification)}
                  className="border-border w-full sm:w-auto text-xs sm:text-sm h-9 sm:h-10"
                >
                  <Download className="h-3 w-3 sm:h-4 sm:w-4 mr-2" />
                  <span className="truncate">{t("systemLogs.download.completeMessageButton")}</span>
                </Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  )
}
