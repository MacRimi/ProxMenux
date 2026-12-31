"use client"

import { useEffect, useRef, useState } from "react"
import { Archive, Clock, GitCompare, Loader2, LockKeyhole, RefreshCw, Trash2 } from "lucide-react"
import { Badge } from "./ui/badge"
import { Button } from "./ui/button"
import { Checkbox } from "./ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "./ui/dialog"
import { OptionSelect } from "./option-select"
import { useT } from "@/lib/i18n/provider"
import { useAccess } from "../lib/access"
import { changedFiles, type FileHistory, packageHistory, type PackageEvent, compareGuestBackup, deleteGuestBackups, type BackupChanges, type GuestBackup } from "../lib/guest-backup-archives"

function ComparisonResult({ vmid, backup, target }: { vmid: number; backup: GuestBackup; target?: GuestBackup }) {
  const t = useT()
  const [changes, setChanges] = useState<BackupChanges>()
  const [error, setError] = useState("")
  useEffect(() => {
    setError("")
    setChanges(undefined)
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      controller.abort()
      setError("compareFailed")
    }, target ? 90_000 : 75_000)
    compareGuestBackup(vmid, backup, controller.signal, target).then(result => {
      if (!controller.signal.aborted) setChanges(result)
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason?.status === 409 ? "compareChanged" :
        reason?.status === 422 ? "compareIdentity" : "compareFailed")
    }).finally(() => window.clearTimeout(timer))
    return () => { controller.abort(); window.clearTimeout(timer) }
    // Refetched rows are new objects. Only a different selection starts another comparison.
  }, [vmid, backup.storage, backup.type, backup.volid, target?.storage, target?.type, target?.volid])

  if (error) return <p role="alert" className="text-sm text-destructive">{t(`vmLxc.backups.${error}`)}</p>
  if (!changes) return <p role="status" className="text-sm text-muted-foreground">{t("app.loading")}</p>
  const groups = (["added", "modified", "removed"] as const).filter(key => changes[key].length)
  if (!groups.length) return <p role="status" className="text-sm">{t("vmLxc.backups.compareSame")}</p>
  return <dl className="space-y-2 rounded-md border p-3 text-sm" aria-live="polite">
    {groups.map(key => <div key={key}>
      <dt className="text-muted-foreground">{t(`audit.activity.${key}`)}</dt>
      <dd className="font-mono break-words">{changes[key].join(", ")}</dd>
    </div>)}
  </dl>
}

function backupOption(item: GuestBackup) {
  // The server formats the date in its local time zone, down to the minute.
  const seconds = Number.isInteger(item.timestamp) ? ":" + String(item.timestamp % 60).padStart(2, "0") : ""
  return { value: item.volid, label: `${item.date}${seconds} · ${item.storage}` }
}

// Opening Compare must not read anything inside the guest. A new selection,
// closing the dialog or losing file access discards the previous result.
function GuestHistory({ vmid, backup, files }: { vmid: number; backup: GuestBackup; files?: boolean }) {
  const t = useT()
  const vm = backup.type === "qemu"
  const hint = files ? (vm ? "vmFileHint" : "fileHint") : (vm ? "vmPackageHint" : "packageHint")
  const error = files ? (vm ? "vmFileError" : "fileError") : (vm ? "vmPackageError" : "packageError")
  const [result, setResult] = useState<PackageEvent[] | FileHistory>()
  const [state, setState] = useState<"idle" | "loading" | "error">("idle")
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => { request.current?.abort(); request.current = null }, [])
  async function load() {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setResult(undefined)
    setState("loading")
    const timer = window.setTimeout(() => controller.abort(), 60_000)
    try {
      const rows = await (files ? changedFiles : packageHistory)(vmid, backup, controller.signal)
      if (request.current === controller) {
        setResult(rows)
        setState("idle")
      }
    } catch {
      if (request.current === controller) setState("error")
    } finally {
      window.clearTimeout(timer)
      if (request.current === controller) request.current = null
    }
  }
  return <section className="space-y-2 border-t pt-3 text-sm">
    <p className="text-muted-foreground">{t(`vmLxc.backups.${hint}`)}</p>
    <Button size="sm" variant="outline" disabled={state === "loading"} onClick={load}>
      {state === "loading" && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
      {t(files ? "vmLxc.backups.fileHistory" : "vmLxc.backups.packageHistory")}
    </Button>
    {state === "error" && <p role="alert" className="text-destructive">{t(`vmLxc.backups.${error}`)}</p>}
    {result && !Array.isArray(result) && result.limited &&
      <p role="status" className="text-amber-700 dark:text-amber-400">{t("vmLxc.backups.fileLimit")}</p>}
    {result && ((Array.isArray(result) ? result : result.files).length === 0
      ? <p role="status">{t(files ? "vmLxc.backups.fileEmpty" : "vmLxc.backups.packageEmpty")}</p>
      : <ol className="max-h-56 overflow-y-auto font-mono text-xs break-all" aria-live="polite">
          {Array.isArray(result) ? result.map((event, index) => <li key={index} className="py-1">
            <time className="text-muted-foreground">{event.time}</time> {event.action} <strong>{event.package}</strong>
          </li>) : result.files.map(file => <li key={file.path} className="py-1">
            <time className="text-muted-foreground">{new Date(file.modified * 1000).toISOString()}</time> {file.path}
          </li>)}
        </ol>)}
  </section>
}

function BackupComparison({ vmid, backups, disabled, canReadFiles }: {
  vmid: number; backups: GuestBackup[]; disabled: boolean; canReadFiles: boolean
}) {
  const t = useT()
  const [selection, setSelection] = useState<{ from: string; to: string } | null>(null)
  const backup = backups.find(item => item.volid === selection?.from)
  const target = backups.find(item => item.volid === selection?.to)
  // A disappearing target must not silently switch the comparison to live settings.
  const open = !disabled && !!backup && (!selection?.to || !!target && target !== backup)
  useEffect(() => { if (!open) setSelection(null) }, [open])
  if (!backups.length) return null
  return <Dialog open={open} onOpenChange={show => setSelection(show ? { from: backups[0].volid, to: "" } : null)}>
    <DialogTrigger asChild>
      <Button size="sm" variant="outline" className="h-7 text-xs gap-1" disabled={disabled}>
        <GitCompare className="h-3 w-3" />{t("vmLxc.backups.compare")}
      </Button>
    </DialogTrigger>
    <DialogContent className="max-h-[85dvh] overflow-y-auto grid-cols-1">
      <DialogHeader>
        <DialogTitle className="pr-6">{t("vmLxc.backups.compare")} · {vmid}</DialogTitle>
        <DialogDescription>{t(backups.length > 1 ? "vmLxc.backups.comparePairHint" : "vmLxc.backups.compareHint")}</DialogDescription>
      </DialogHeader>
      {open && selection && <>
        <div className="space-y-1 min-w-0">
          <div className="text-sm font-medium">{t("vmLxc.backups.compareFrom")}</div>
          <OptionSelect ariaLabel={t("vmLxc.backups.compareFrom")} value={selection.from}
            onChange={from => setSelection({ ...selection, from })}
            options={backups.filter(item => item.volid !== selection.to).map(backupOption)} />
        </div>
        {backups.length > 1 && <div className="space-y-1 min-w-0">
          <div className="text-sm font-medium">{t("vmLxc.backups.compareTo")}</div>
          <OptionSelect ariaLabel={t("vmLxc.backups.compareTo")} value={selection.to}
            onChange={to => setSelection({ ...selection, to })}
            options={[{ value: "", label: t("vmLxc.backups.compareCurrent") },
              ...backups.filter(item => item.volid !== selection.from).map(backupOption)]} />
        </div>}
        <ComparisonResult key={JSON.stringify([vmid, selection.from, selection.to])}
          vmid={vmid} backup={backup} target={target} />
        {canReadFiles && !target &&
          <div className="space-y-3" key={JSON.stringify([vmid, backup.volid, backup.timestamp])}>
            <GuestHistory vmid={vmid} backup={backup} />
            <GuestHistory vmid={vmid} backup={backup} files />
          </div>}
      </>}
    </DialogContent>
  </Dialog>
}

export function GuestBackupList({ vmid, kind, backups, loading, warning, onRefresh, storageColor, canReadFiles = false }: {
  vmid: number
  kind: "lxc" | "qemu"
  canReadFiles?: boolean
  backups: GuestBackup[]
  loading: boolean
  warning?: "partial" | "stale" | "unavailable"
  onRefresh: () => Promise<void>
  storageColor?: (storage: string) => { bg: string; text: string; border: string }
}) {
  const t = useT()
  const { capabilities } = useAccess()
  const [selected, setSelected] = useState<string[]>([])
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [message, setMessage] = useState("")
  const [error, setError] = useState("")
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  // A fresh list can remove a selection or reveal a newly protected archive.
  useEffect(() => {
    setSelected(previous => previous.filter(volid => backups.some(backup => backup.volid === volid && !backup.protected)))
  }, [backups])

  const chosen = backups.filter(backup => selected.includes(backup.volid) && !backup.protected)
  const selectable = backups.filter(backup => !backup.protected)
  const disabled = loading || busy || refreshing || warning === "stale"
  const storageClass = (storage: string) => {
    const color = storageColor?.(storage)
    return color ? `${color.bg} ${color.text} ${color.border}` : ""
  }

  async function refresh() {
    setRefreshing(true)
    setError("")
    try { await onRefresh() } catch { if (mounted.current) setError(t("vmLxc.backups.refreshFailed")) }
    finally { if (mounted.current) setRefreshing(false) }
  }

  async function remove() {
    if (!chosen.length || disabled) return
    setBusy(true)
    setError("")
    setMessage("")
    try {
      const results = await deleteGuestBackups(vmid, chosen)
      if (!mounted.current) return
      const deleted = results.filter(result => result.status === "deleted").length
      const unconfirmed = results.length - deleted
      setMessage(t("vmLxc.backups.deletedCount", { count: deleted }))
      if (unconfirmed) setError(t("vmLxc.backups.unconfirmedCount", { count: unconfirmed }))
      setSelected([])
    } catch (error) {
      if (mounted.current) setError(`${t("vmLxc.backups.deleteFailed")} ${error instanceof Error ? error.message : ""}`)
    } finally {
      // A timeout can hide a successful native task. Always bypass both caches.
      try { await onRefresh() } catch { if (mounted.current) setError(t("vmLxc.backups.refreshFailed")) }
      if (mounted.current) { setBusy(false); setConfirm(false) }
    }
  }

  return <>
    <div className="flex items-center justify-between gap-2 mb-3 shrink-0 flex-wrap">
      <div className="flex items-center gap-2">
        <span className="text-xs text-muted-foreground">{t("vmLxc.backups.available")}</span>
        {!warning && <Badge variant="secondary" className="text-xs h-5">{backups.length}</Badge>}
      </div>
      {/* The buttons wrap on a narrow screen; deleting is offered only when
          there is something to delete. */}
      <div className="flex flex-wrap items-center gap-2 min-w-0">
        <Button size="sm" variant="ghost" className="h-7 text-xs gap-1" disabled={loading || busy || refreshing} onClick={refresh}>
          <RefreshCw className={`h-3 w-3 ${refreshing ? "animate-spin" : ""}`} />{t("vmLxc.backups.refresh")}
        </Button>
        {capabilities.backup && <BackupComparison vmid={vmid} disabled={disabled} canReadFiles={canReadFiles}
          backups={backups.filter(backup => backup.type === kind)} />}
        {backups.length > 0 && capabilities.backup && (
          <Button size="sm" variant="destructive" className="h-7 text-xs gap-1" disabled={disabled || !chosen.length} onClick={() => setConfirm(true)}>
            {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Trash2 className="h-3 w-3" />}
            {t("vmLxc.backups.deleteSelected", { count: chosen.length })}
          </Button>
        )}
      </div>
    </div>
    {message && <p role="status" className="text-xs text-muted-foreground mb-2">{message}</p>}
    {error && <p role="alert" className="text-xs text-destructive mb-2 break-words">{error}</p>}
    {warning && !loading && <p role="alert" className="text-sm text-amber-700 dark:text-amber-400 mb-3">
      {t(`vmLxc.backups.${warning}`)}
    </p>}
    {loading ? <div className="flex-1 flex items-center justify-center text-muted-foreground min-h-0">
      <Loader2 className="h-4 w-4 animate-spin mr-2" /><span className="text-sm">{t("vmLxc.backups.loading")}</span>
    </div> : backups.length === 0 ? !warning && <div className="flex-1 flex flex-col items-center justify-center text-muted-foreground min-h-0">
      <Archive className="h-12 w-12 mb-3 opacity-30" /><span className="text-sm">{t("vmLxc.backups.empty")}</span>
      <span className="text-xs mt-1">{t("vmLxc.backups.emptyHint")}</span>
    </div> : <>
      <label className="flex items-center gap-2 mb-3 text-xs text-muted-foreground">
        <Checkbox checked={selectable.length > 0 && chosen.length === Math.min(20, selectable.length)} disabled={disabled || !selectable.length}
          onCheckedChange={checked => setSelected(checked ? selectable.slice(0, 20).map(backup => backup.volid) : [])} />
        {t("vmLxc.backups.selectHint")}
      </label>
      <div className="space-y-2 flex-1 overflow-y-auto min-h-0 pr-1 -mr-1">
        {backups.map(backup => <label key={backup.volid} className="flex flex-wrap items-center gap-2 p-3 rounded-lg bg-muted/30 hover:bg-muted/50 transition-colors">
          <Checkbox aria-label={`${t("vmLxc.backups.selectBackup")} ${backup.date} ${backup.storage}`} checked={selected.includes(backup.volid)}
            disabled={disabled || !!backup.protected || (chosen.length >= 20 && !selected.includes(backup.volid))}
            onCheckedChange={checked => setSelected(previous => checked ? [...previous, backup.volid] : previous.filter(id => id !== backup.volid))} />
          <Clock className="h-4 w-4 text-muted-foreground shrink-0" />
          <span className="flex flex-col min-w-0">
            <span className="text-sm" title={backup.volid}>{backup.date}</span>
            {backup.verification === "ok" && <span className="text-xs text-green-700 dark:text-green-400">{t("vmLxc.backups.verificationOk")}</span>}
            {backup.verification === "failed" && <span className="text-xs text-destructive">{t("vmLxc.backups.verificationFailed")}</span>}
            {backup.verification === "unknown" && <span className="text-xs text-muted-foreground">{t("vmLxc.backups.verificationUnknown")}</span>}
          </span>
          {backup.protected && <Badge variant="secondary" className="gap-1 text-xs"><LockKeyhole className="h-3 w-3" />{t("vmLxc.backups.protected")}</Badge>}
          <Badge variant="outline" className={`text-xs ml-auto shrink-0 ${storageClass(backup.storage)}`}>{backup.storage}</Badge>
          <Badge variant="outline" className="font-mono shrink-0">{backup.size_human}</Badge>
        </label>)}
      </div>
    </>}
    <Dialog open={confirm} onOpenChange={value => { if (!busy) setConfirm(value) }}>
      <DialogContent onEscapeKeyDown={event => { if (busy) event.preventDefault() }} onPointerDownOutside={event => { if (busy) event.preventDefault() }}>
        <DialogHeader>
          <DialogTitle>{t("vmLxc.backups.confirmTitle", { count: chosen.length })}</DialogTitle>
          <DialogDescription>{t("vmLxc.backups.confirmDescription", { vmid })}</DialogDescription>
        </DialogHeader>
        <ul className="max-h-48 overflow-auto text-xs space-y-2 break-all">
          {chosen.map(backup => <li key={backup.volid}>{backup.volid}</li>)}
        </ul>
        {busy && <p role="status" className="text-sm text-muted-foreground">{t("vmLxc.backups.deleting")}</p>}
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={() => setConfirm(false)}>{t("vmLxc.backups.cancel")}</Button>
          <Button variant="destructive" disabled={disabled || !chosen.length} onClick={remove}>
            {busy && <Loader2 className="h-4 w-4 animate-spin mr-2" />}{t("vmLxc.backups.confirmDelete")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </>
}
