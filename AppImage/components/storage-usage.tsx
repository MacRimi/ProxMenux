"use client"

import { useEffect, useRef, useState, type CSSProperties } from "react"
import { ChartNoAxesColumn, Loader2 } from "lucide-react"
import { useAccess } from "../lib/access"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { formatBytes } from "../lib/utils"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog"
import { StorageCleanup } from "./storage-cleanup"
import { Progress } from "./ui/progress"

type Report = {
  scanned?: boolean
  cached_only?: boolean
  filesystem?: { used: number; total: number }
  largest?: { path: string; bytes: number }[]
  sizes?: Record<string, number>
  split_store?: boolean
  docker?: { images?: string; build?: string }
}

type Guest = {
  vmid: number
  name: string
  type: "qemu" | "lxc" | ""
  disks: number
  allocated: number
  used: number | null
  snapshots: number | null
  backups: number
  backup_bytes: number
}

type Contents = {
  guests: Guest[]
  content: Record<string, { count: number; bytes: number }>
  thin?: boolean
  // Bytes free in the datastore of a backup server.
  available?: number
}

type StorageRow = { name: string; type: string; status: string; total: number; used: number; excluded?: boolean }

// Opens the node analysis on the tab of one storage, from the storage list.
export const STORAGE_ANALYSIS_EVENT = "proxmenux:storage-analysis"

const errors = new Set(["stopped", "busy", "target", "agent", "vmUnavailable", "unavailable"])
const CONTENT_ORDER = ["backup", "iso", "vztmpl", "import", "snippets", "other"]
// The root filesystem of the node: the "local" storage lives on it.
const SYSTEM = "/"
// The storage list gives its sizes in GiB.
const GIB = 1024 ** 3

// The usage bar in the colours of the storage list: blue, yellow above 75%
// and red above 90%, on the same translucent track.
function usageBar(percent: number) {
  const fill = percent > 90 ? "[&>div]:bg-red-500" : percent > 75 ? "[&>div]:bg-yellow-500" : "[&>div]:bg-blue-500"
  return `h-2 bg-[color:color-mix(in_oklab,var(--muted-foreground)_15%,transparent)] ${fill}`
}

function errorOf(e: unknown) {
  const code = (e as { body?: { error?: string } }).body?.error || ""
  return errors.has(code) ? code : "unavailable"
}

export function StorageUsage({ kind = "host", vmid = 0 }: { kind?: "host" | "lxc" | "qemu"; vmid?: number }) {
  const { capabilities } = useAccess()
  const translate = useT()
  const t = (id: string, values?: Record<string, string | number>) => translate(`storageAnalysis.${id}`, values)
  const [cleanup, setCleanup] = useState(false)
  const [running, setRunning] = useState(false)
  const [open, setOpen] = useState(false)
  const [report, setReport] = useState<Report>()
  const [error, setError] = useState("")
  const request = useRef<AbortController | null>(null)
  // The node analysis: one tab for each Proxmox storage of the node.
  const [storages, setStorages] = useState<StorageRow[]>([])
  const [tab, setTab] = useState(SYSTEM)
  const [contents, setContents] = useState<Record<string, Contents | { error: string }>>({})
  const loading = useRef(new Set<string>())
  useEffect(() => {
    setOpen(false)
    setCleanup(false)
    setRunning(false)
    return () => request.current?.abort()
  }, [kind, vmid])

  async function inspect(scanVm = false, controller = new AbortController()) {
    request.current?.abort()
    request.current = controller
    setCleanup(false)
    setReport(undefined)
    setError("")
    setOpen(true)
    try {
      const result = await fetchApi<Report>(`/api/storage/analysis/${kind}/${vmid}${scanVm ? "?scan=1" : ""}`, {
        method: "POST", signal: controller.signal,
      })
      if (!controller.signal.aborted) setReport(result)
    } catch (e) {
      if (!controller.signal.aborted) setError(errorOf(e))
    }
  }

  function loadContents(storage: string) {
    const signal = request.current?.signal
    if (!signal || signal.aborted || storage === SYSTEM || loading.current.has(storage)) return
    loading.current.add(storage)
    fetchApi<Contents>(`/api/storage/contents/${encodeURIComponent(storage)}`, { method: "POST", signal })
      .then((result) => {
        if (!signal.aborted) setContents((current) => ({ ...current, [storage]: result }))
      })
      .catch((e) => {
        if (!signal.aborted) setContents((current) => ({ ...current, [storage]: { error: errorOf(e) } }))
      })
      .finally(() => {
        if (!signal.aborted) loading.current.delete(storage)
      })
  }

  function choose(storage: string) {
    setTab(storage)
    if (!contents[storage] || "error" in contents[storage]) {
      setContents(({ [storage]: _, ...rest }) => rest)
      loadContents(storage)
    }
  }

  async function openNode(target?: string) {
    if (running) return
    // Keep the storage list, contents and root report in the same analysis.
    const controller = new AbortController()
    setStorages([])
    setTab(SYSTEM)
    setContents({})
    loading.current.clear()
    void inspect(false, controller)
    let rows: StorageRow[] = []
    try {
      const data = await fetchApi<{ storage: StorageRow[] }>("/api/proxmox-storage", { signal: controller.signal })
      rows = (data?.storage ?? [])
        .filter((row) => row?.name && !row.excluded && row.status !== "error")
        .sort((a, b) => (a.name === "local" ? -1 : b.name === "local" ? 1 : a.name.localeCompare(b.name)))
    } catch {
      // Without the list, the root filesystem is still analysed.
    }
    if (controller.signal.aborted) return
    setStorages(rows)
    const first = rows.some((row) => row.name === "local") ? "local" : SYSTEM
    const chosen = target && rows.some((row) => row.name === target) ? target : first
    setTab(chosen)
    if (first === "local") loadContents("local")
    if (chosen !== first) loadContents(chosen)
  }

  // A row of the storage list opens the analysis on its own tab.
  const openNodeRef = useRef(openNode)
  openNodeRef.current = openNode
  useEffect(() => {
    if (kind !== "host" || !capabilities.admin) return
    const handler = (event: Event) => void openNodeRef.current((event as CustomEvent<{ storage?: string }>).detail?.storage)
    window.addEventListener(STORAGE_ANALYSIS_EVENT, handler)
    return () => window.removeEventListener(STORAGE_ANALYSIS_EVENT, handler)
  }, [kind, capabilities.admin])

  if (!capabilities.admin) return null

  const node = kind === "host"
  // The "local" storage is a directory of the root filesystem: its tab shows
  // both the directories of / and what Proxmox keeps in it.
  const rootTab = tab === SYSTEM || tab === "local"
  const fs = report?.filesystem
  const maxBytes = Math.max(report?.largest?.[0]?.bytes || 0, 1)
  const sizes = Object.entries(report?.sizes ?? {})
  const docker = report?.docker
  const tabClass = (on: boolean) =>
    `shrink-0 rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
      on ? "bg-blue-500 text-white" : "text-muted-foreground hover:bg-muted hover:text-foreground"
    }`

  const systemReport = error ? <p role="alert" className="text-sm text-amber-500">{t(error)}</p> : !report ? (
    <p role="status" className="flex items-center gap-2 text-sm"><Loader2 className="size-4 animate-spin" />{t("loading")}</p>
  ) : (
    <div className="space-y-5 text-sm tabular-nums">
      {fs && <div>
        <div className="mb-2 flex justify-between gap-2 font-medium">
          <span>{t("used")}</span><span>{formatBytes(fs.used)} / {formatBytes(fs.total)}</span>
        </div>
        <Progress value={Math.min(100, 100 * fs.used / fs.total)} className={usageBar(100 * fs.used / fs.total)} />
      </div>}
      {report.cached_only && <p role="alert" className="text-amber-500">{t("vmUnavailable")}</p>}
      {(kind !== "qemu" || report.scanned) && !report.largest && <p className="text-amber-500">{t("partial")}</p>}
      {!!report.largest?.length && <section>
        <h3 className="font-semibold mb-2">{t("largest")}</h3>
        {report.largest.map(row => (
          <div key={row.path} className="grid grid-cols-[minmax(4rem,1fr)_2fr_6rem] items-center py-1 gap-3">
            <bdi dir="ltr" className="truncate font-mono" title={row.path}>{row.path}</bdi>
            <div className="bg-muted h-1.5 rounded"><div className="bg-sky-500 h-full rounded"
              style={{ width: `${row.bytes * 100 / maxBytes}%` }} /></div>
            <span className="text-right">{formatBytes(row.bytes)}</span>
          </div>
        ))}
      </section>}
      {!!sizes.length && <section>
        <h3 className="font-semibold mb-2">{t("detail")}</h3>
        {sizes.map(([path, bytes]) => <div key={path} className="flex justify-between gap-2 py-1">
          <code className="break-all">{path}</code><span className="shrink-0">{formatBytes(bytes)}</span>
        </div>)}
      </section>}
      {(docker?.images || docker?.build) && <section className="rounded-lg bg-muted/50 p-3 space-y-1">
        <h3 className="font-semibold">{t("estimate")}</h3>
        {docker.images && <div className="flex justify-between"><span>{t("images")}</span>{docker.images}</div>}
        {docker.build && <div className="flex justify-between"><span>{t("build")}</span>{docker.build}</div>}
      </section>}
      {report.split_store && report.sizes?.["/var/lib/containerd"] !== undefined &&
        <p className="text-amber-500">{t("split")}</p>}
    </div>
  )

  const storageContents = (name: string, withUsage: boolean) => {
    const data = contents[name]
    const row = storages.find((item) => item.name === name)
    if (!data) {
      return <p role="status" className="flex items-center gap-2 text-sm"><Loader2 className="size-4 animate-spin" />{t("contentsLoading")}</p>
    }
    if ("error" in data) return <p role="alert" className="text-sm text-amber-500">{t(data.error)}</p>
    const guests = data.guests
    const total = (guest: Guest) => (guest.used ?? guest.allocated) + (guest.snapshots ?? 0) + guest.backup_bytes
    const maxGuest = Math.max(...guests.map(total), 1)
    const showDisks = guests.some((guest) => guest.disks > 0)
    const showSnapshots = guests.some((guest) => guest.snapshots)
    const showBackups = guests.some((guest) => guest.backups > 0)
    // A backup server deduplicates: the size of a backup is not the space it takes up.
    const pbs = row?.type === "pbs"
    const backupsLabel = t(pbs ? "logicalSize" : "backups")
    // Only the columns some guest has, the same for the header and every row.
    const grid = { "--cols": `minmax(9rem,1.6fr) minmax(4rem,1fr)${showDisks ? " 11.5rem" : ""}${showSnapshots ? " 6rem" : ""}${showBackups ? " 7.5rem" : ""}` } as CSSProperties
    const others = CONTENT_ORDER.filter((key) => data.content[key]?.count)
    return (
      <div className="space-y-5 text-sm tabular-nums">
        {withUsage && row && row.total > 0 && <div>
          <div className="mb-2 flex justify-between gap-2 font-medium">
            <span>{t(pbs ? "datastoreUsed" : "used")}</span><span className="shrink-0">{formatBytes(row.used * GIB)} / {formatBytes(row.total * GIB)}</span>
          </div>
          <Progress value={Math.min(100, 100 * row.used / row.total)} className={usageBar(100 * row.used / row.total)} />
          {pbs && data.available !== undefined && <div className="mt-2 flex justify-between gap-2 text-muted-foreground">
            <span>{t("datastoreAvailable")}</span><span className="shrink-0">{formatBytes(data.available)}</span>
          </div>}
        </div>}
        {data.thin && showDisks && <p className="text-muted-foreground">{t("thinNote")}</p>}
        {pbs && (showBackups || others.length > 0) && <p className="text-muted-foreground">{t("pbsNote")}</p>}
        {guests.length > 0 && <section>
          <h3 className="font-semibold mb-2">{t(showDisks || showSnapshots ? "byGuest" : "backups")}</h3>
          <div className="hidden gap-3 pb-1 text-xs text-muted-foreground sm:grid sm:grid-cols-[var(--cols)]" style={grid}>
            <span>{t("guestColumn")}</span><span />
            {showDisks && <span className="text-right">{t("disks")}</span>}
            {showSnapshots && <span className="text-right">{t("snapshots")}</span>}
            {showBackups && <span className="text-right">{backupsLabel}</span>}
          </div>
          {guests.map((guest) => (
            <div key={guest.vmid} style={grid}
              className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 border-t border-border/50 py-1.5 sm:grid-cols-[var(--cols)] sm:border-0 sm:py-1">
              <div className="col-span-2 min-w-0 truncate sm:col-span-1" title={guest.name}>
                <span className="font-medium">{guest.type === "qemu" ? "VM" : guest.type === "lxc" ? "LXC" : "ID"} {guest.vmid}</span>
                {guest.name && <span className="text-muted-foreground"> · {guest.name}</span>}
              </div>
              <div className="col-span-2 bg-muted h-1.5 rounded sm:col-span-1"><div className="bg-sky-500 h-full rounded"
                style={{ width: `${total(guest) * 100 / maxGuest}%` }} /></div>
              {showDisks && <span className="text-muted-foreground sm:hidden">{t("disks")}</span>}
              {showDisks && <span className="text-right">
                {guest.disks === 0 ? "—" : guest.used !== null
                  ? <>{formatBytes(guest.used)}<span className="text-muted-foreground"> / {formatBytes(guest.allocated)}</span></>
                  : <span className="text-muted-foreground">{formatBytes(guest.allocated)} {t("allocated")}</span>}
              </span>}
              {showSnapshots && <span className="text-muted-foreground sm:hidden">{t("snapshots")}</span>}
              {showSnapshots && <span className="text-right">{guest.snapshots ? formatBytes(guest.snapshots) : "—"}</span>}
              {showBackups && <span className="text-muted-foreground sm:hidden">{backupsLabel}</span>}
              {showBackups && <span className="text-right">
                {guest.backups ? <>{formatBytes(guest.backup_bytes)}<span className="text-muted-foreground"> ({guest.backups})</span></> : "—"}
              </span>}
            </div>
          ))}
        </section>}
        {others.length > 0 && <section>
          <h3 className="font-semibold mb-2">{t("otherContent")}</h3>
          {others.map((key) => (
            <div key={key} className="flex justify-between gap-2 py-1">
              <span>{t(`content.${key}`)} <span className="text-muted-foreground">({data.content[key].count})</span></span>
              <span className="shrink-0">{formatBytes(data.content[key].bytes)}</span>
            </div>
          ))}
        </section>}
        {guests.length === 0 && others.length === 0 && <p className="text-muted-foreground">{t("empty")}</p>}
      </div>
    )
  }

  return (
    <>
      <Button type="button" size="sm" variant="outline" className="gap-1.5 h-auto py-1.5 whitespace-normal"
        onClick={() => void (node ? openNode() : inspect())}>
        <ChartNoAxesColumn className="size-4 shrink-0" />
        {t("open")}
      </Button>
      <Dialog open={open} onOpenChange={value => {
        if (running) return
        if (!value) request.current?.abort()
        setOpen(value)
      }}>
        <DialogContent className={`${node ? "max-w-3xl" : "max-w-xl"} max-h-[85vh] overflow-y-auto`}>
          <DialogHeader>
            <DialogTitle>{t(cleanup ? "cleanup.title" : "title")} · {node ? t("host") : `${kind === "lxc" ? "LXC" : "VM"} ${vmid}`}</DialogTitle>
            <DialogDescription>{t(cleanup ? "cleanup.note" : kind === "qemu" && !report?.scanned ? "guest" : node && !rootTab ? "contentsScope" : "scope")}</DialogDescription>
          </DialogHeader>
          {cleanup ? <StorageCleanup key={`${kind}/${vmid}`} kind={kind} vmid={vmid} onRunning={setRunning}
            cancel={() => setCleanup(false)} rescan={() => void (node ? openNode(tab) : inspect(true))} /> : <>
          {node && storages.length > 0 && (
            <div role="tablist" className="flex gap-1 overflow-x-auto rounded-lg bg-muted/60 p-1">
              {!storages.some((row) => row.name === "local") && (
                <button type="button" role="tab" aria-selected={tab === SYSTEM} className={tabClass(tab === SYSTEM)}
                  onClick={() => choose(SYSTEM)}>{t("system")}</button>
              )}
              {storages.map((row) => (
                <button key={row.name} type="button" role="tab" aria-selected={tab === row.name}
                  className={tabClass(tab === row.name)} onClick={() => choose(row.name)}>{row.name}</button>
              ))}
            </div>
          )}
          {!node || rootTab ? (
            <div className="space-y-6">
              {systemReport}
              {report && (kind !== "qemu" || report.scanned) && (
                <Button type="button" variant="outline" onClick={() => setCleanup(true)}>{t("cleanup.title")}</Button>
              )}
              {node && tab === "local" && storageContents("local", false)}
            </div>
          ) : storageContents(tab, true)}
          {kind === "qemu" && !report?.scanned && (report || error === "agent" || error === "vmUnavailable") && (
            <div className="space-y-2 text-sm">
              <p>{t("vmHint")}</p>
              <Button type="button" variant="outline" onClick={() => void inspect(true)}>{t("vmScan")}</Button>
            </div>
          )}
          </>}
        </DialogContent>
      </Dialog>
    </>
  )
}
