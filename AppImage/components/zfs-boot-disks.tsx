"use client"

import { useEffect, useRef, useState } from "react"
import { ArrowLeft, Check, Circle, HardDrive, Loader2, TriangleAlert, X } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { cancelButtonClass, formatBytes } from "../lib/utils"
import { Badge } from "./ui/badge"
import { Button } from "./ui/button"
import { Input } from "./ui/input"
import { Progress } from "./ui/progress"

// The disks of the host's ZFS root pool and what keeps each one bootable.
// The installed engine (scripts/storage/zfs_boot_disk.py) plans every change
// against the pool as it is and runs it on the host in its own unit, so the
// operation goes on if the browser is closed.
const API = "/api/zfs-boot/v1"
const SAVED = "proxmenux.zfsBoot.operation.v1"
const finalStates = new Set(["succeeded", "failed", "unknown"])
const known = new Set(["boot_mode_unknown", "confirmation_required", "disk_too_small", "disk_unavailable",
  "no_healthy_disk", "operation_running", "operation_unavailable", "plan_changed", "pool_busy",
  "sector_size_unsupported", "runner_stopped"])
const primary = "bg-blue-500 hover:bg-blue-600 text-white"

type Operation = "replace" | "attach" | "grow"
type Member = { id: string; state: string; present: boolean; name: string | null; serial: string; model: string; size: number; boot: "uefi" | "grub" | null; was: string | null }
type Candidate = { name: string; serial: string; model: string; size: number; transport: string }
type Context = {
  available: boolean; reason?: string; pool: string; state: string; layout: "single" | "mirror" | "other"
  boot_mode: "uefi" | "grub" | null; resilvering: boolean; progress: number | null; grow_size: number
  operations: Operation[]; members: Member[]; candidates: Candidate[]
}
type Plan = {
  operation: Operation; pool: string; steps: string[]; warnings: string[]; grow_size?: number
  grow_partition?: boolean; grow_pool?: boolean
  source?: { name: string; size: number }; new?: { name: string; serial: string; model: string; size: number }
  old?: { id: string; name: string | null; serial: string; state: string } | null
}
type Status = {
  id: string; status: string; phase: string | null; progress: number | null; done: string[]; reason?: string
  operation_type: Operation; steps: string[]; new?: string | null; old?: string | null
}

function errorCode(error: unknown) {
  return (error as { body?: { error?: string } })?.body?.error ?? "unavailable"
}

function shortName(member: Member) {
  return member.name ?? member.was?.split("/").pop() ?? member.id.split("/").pop() ?? member.id
}

export function ZfsBootDisks({ pool }: { pool: string }) {
  const translate = useT()
  const t = (key: string, values?: Record<string, string | number>) => translate(`storage.zfsBoot.${key}`, values)
  const [context, setContext] = useState<Context | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [operation, setOperation] = useState<Operation | null>(null)
  const [old, setOld] = useState("")
  const [disk, setDisk] = useState("")
  const [plan, setPlan] = useState<{ plan: Plan; plan_hash: string } | null>(null)
  const [confirm, setConfirm] = useState("")
  const [running, setRunning] = useState<string | null>(null)
  const [status, setStatus] = useState<Status | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const submitting = useRef(false)

  function close() {
    try { sessionStorage.removeItem(SAVED) } catch { /* nothing kept */ }
    setOperation(null)
    setPlan(null)
    setRunning(null)
    setStatus(null)
    setError("")
    setRefresh(value => value + 1)
  }

  useEffect(() => {
    try {
      const saved = sessionStorage.getItem(SAVED)
      if (saved && /^[a-f0-9]{32}$/.test(saved)) setRunning(saved)
    } catch { /* the operation is still shown by the pool itself */ }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    fetchApi<Context>(API + "/context", { signal: controller.signal })
      .then(setContext)
      .catch(() => { if (!controller.signal.aborted) setContext(null) })
    return () => controller.abort()
  }, [refresh])

  const state = status?.status
  useEffect(() => {
    if (!running || (state && finalStates.has(state))) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const data = await fetchApi<Status>(`${API}/status?id=${running}`, { signal: controller.signal })
        if (controller.signal.aborted) return
        setStatus(data)
        if (finalStates.has(data.status)) setRefresh(value => value + 1)
        else timer = setTimeout(poll, 2000)
      } catch (failure) {
        if (controller.signal.aborted) return
        if (errorCode(failure) === "operation_not_found") return close()
        timer = setTimeout(poll, 5000)
      }
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [running, state])

  if (!context?.available || context.pool !== pool) return null

  function start(kind: Operation, member = "") {
    setOperation(kind)
    setOld(member)
    setDisk("")
    setPlan(null)
    setConfirm("")
    setError("")
    if (kind === "grow") void review(kind, member, "")
  }

  async function review(kind: Operation, member: string, chosen: string) {
    setBusy(true)
    setError("")
    try {
      setPlan(await fetchApi<{ plan: Plan; plan_hash: string }>(API + "/plan", {
        method: "POST",
        body: JSON.stringify({ spec: { operation: kind, ...(member && { old: member }), ...(chosen && { new: chosen }) } }),
      }))
    } catch (failure) {
      setError(errorCode(failure))
    } finally {
      setBusy(false)
    }
  }

  async function run() {
    if (!plan || submitting.current) return
    submitting.current = true
    setBusy(true)
    setError("")
    try {
      const started = await fetchApi<Status>(API + "/run", {
        method: "POST", body: JSON.stringify({ plan: plan.plan, plan_hash: plan.plan_hash, confirm: confirm.trim() }),
      })
      try { sessionStorage.setItem(SAVED, started.id) } catch { /* followed while the page stays open */ }
      setStatus(started)
      setRunning(started.id)
    } catch (failure) {
      const code = errorCode(failure)
      if (code === "plan_changed") setPlan(null)
      setError(code)
    } finally {
      setBusy(false)
      submitting.current = false
    }
  }

  const errorText = (code: string) => known.has(code) ? t(`errors.${code}`) : t("errors.generic", { code })
  const stepText = (step: string, current: Plan | null) =>
    step === "partition" && current?.grow_partition ? `${t("steps.partition")} ${t("steps.stretch")}` : t(`steps.${step}`)
  const bootLabel = (mode: string | null) => mode === "uefi" ? "UEFI" : mode === "grub" ? t("legacyBios") : "—"

  const header = (
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide">{t("title")}</h3>
      <Badge variant="outline" className="text-xs">{bootLabel(context.boot_mode)}</Badge>
    </div>
  )

  // A running or finished operation.
  if (running) {
    const steps = status?.steps ?? []
    const done = new Set(status?.done ?? [])
    return (
      <div className="rounded-lg border border-border p-4 space-y-3">
        {header}
        <p className="text-sm font-medium">{t(`titles.${status?.operation_type ?? "replace"}`)}</p>
        <ul className="space-y-1.5 text-sm">
          {steps.map(step => {
            const current = status?.phase === step && !finalStates.has(status.status)
            return (
              <li key={step} className="flex items-center gap-2">
                {done.has(step) ? <Check className="h-4 w-4 text-green-500" />
                  : current ? <Loader2 className="h-4 w-4 animate-spin text-blue-500" />
                  : status?.phase === step ? <X className="h-4 w-4 text-red-500" />
                  : <Circle className="h-4 w-4 text-muted-foreground" />}
                <span className={current ? "" : done.has(step) ? "text-muted-foreground" : ""}>
                  {current ? t(`phases.${step}`) : t(`steps.${step}`)}
                </span>
              </li>
            )
          })}
        </ul>
        {status?.phase === "resilver" && status.progress != null && !finalStates.has(status.status) && (
          <Progress value={status.progress} className="h-2" />
        )}
        {state === "succeeded" && <p className="text-sm text-green-500">{t("done")}</p>}
        {(state === "failed" || state === "unknown") && (
          <div className="rounded-md border border-red-500/30 bg-red-500/10 p-3 text-sm space-y-1">
            <p>{errorText(status?.reason ?? "")}</p>
            <p className="text-muted-foreground">{t("leftAsIs")}</p>
          </div>
        )}
        {!state || !finalStates.has(state) ? (
          <p className="text-xs text-muted-foreground">{t("keepsRunning")}</p>
        ) : (
          <div className="flex justify-end">
            <Button variant="outline" className={cancelButtonClass} onClick={close}>{t("close")}</Button>
          </div>
        )}
      </div>
    )
  }

  // Choosing the disk and reviewing the plan.
  if (operation) {
    const current = plan?.plan ?? null
    const needsDisk = operation !== "grow"
    const replaced = context.members.find(member => member.id === old)
    return (
      <div className="rounded-lg border border-border p-4 space-y-4">
        {header}
        <p className="text-sm font-medium">{t(`titles.${operation}`)}</p>
        {replaced && (
          <p className="text-sm"><span className="text-muted-foreground">{t("replaces")}:</span> <span className="font-mono">{shortName(replaced)}</span>{replaced.serial && ` · ${replaced.serial}`}</p>
        )}
        {needsDisk && !current && (
          context.candidates.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("noCandidates")}</p>
          ) : (
            <div className="space-y-2">
              <p className="text-sm">{t("chooseDisk")}</p>
              {context.candidates.map(candidate => (
                <button key={candidate.name} type="button" onClick={() => setDisk(candidate.name)}
                  className={`w-full flex items-center gap-3 rounded-md border p-2 text-left text-sm ${disk === candidate.name ? "border-blue-500 bg-blue-500/10" : "border-border hover:bg-accent"}`}>
                  <HardDrive className="h-4 w-4 shrink-0 text-muted-foreground" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{candidate.model || candidate.name}</span>
                    <span className="block truncate font-mono text-xs text-muted-foreground">{candidate.serial || candidate.name}</span>
                  </span>
                  <span className="shrink-0">{formatBytes(candidate.size)}</span>
                </button>
              ))}
            </div>
          )
        )}
        {current && (
          <div className="space-y-3 text-sm">
            {current.new && (
              <div className="grid gap-1">
                <p><span className="text-muted-foreground">{t("newDisk")}:</span> {current.new.model || current.new.name} · {formatBytes(current.new.size)}</p>
                {current.source && <p><span className="text-muted-foreground">{t("copiedFrom")}:</span> <span className="font-mono">{current.source.name}</span></p>}
              </div>
            )}
            {current.operation === "grow" && current.grow_size ? <p>{t("growsBy", { size: formatBytes(current.grow_size) })}</p> : null}
            <div>
              <p className="text-muted-foreground mb-1">{t("stepsTitle")}</p>
              <ol className="list-decimal pl-5 space-y-0.5">
                {current.steps.map(step => <li key={step}>{stepText(step, current)}</li>)}
              </ol>
            </div>
            {[...(current.new ? ["content_replaced"] : []), ...current.warnings].map(warning => (
              <p key={warning} className="flex items-start gap-2 text-yellow-500">
                <TriangleAlert className="h-4 w-4 shrink-0 mt-0.5" />{t(`warnings.${warning}`)}
              </p>
            ))}
            {current.new && (
              <div className="space-y-1.5">
                <label htmlFor="zfs-boot-confirm" className="block">{t("confirm")} <span className="font-mono">{current.new.serial || current.new.name}</span></label>
                <Input id="zfs-boot-confirm" value={confirm} autoComplete="off" spellCheck={false}
                  onChange={event => setConfirm(event.target.value)} className="font-mono" />
              </div>
            )}
          </div>
        )}
        {error && <p className="text-sm text-red-500">{errorText(error)}</p>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" className={cancelButtonClass} disabled={busy}
            onClick={() => current && needsDisk ? (setPlan(null), setConfirm(""), setError("")) : setOperation(null)}>
            {current && needsDisk ? <><ArrowLeft className="h-4 w-4 mr-1" />{t("back")}</> : t("cancel")}
          </Button>
          {!current ? (
            needsDisk && context.candidates.length > 0 && (
              <Button className={primary} disabled={!disk || busy} onClick={() => review(operation, old, disk)}>
                {busy && <Loader2 className="h-4 w-4 mr-1 animate-spin" />}{t("review")}
              </Button>
            )
          ) : (
            <Button className={primary} disabled={busy || (current.new ? confirm.trim() !== (current.new.serial || current.new.name) : false)} onClick={run}>
              {busy && <Loader2 className="h-4 w-4 mr-1 animate-spin" />}{t(`actions.${current.operation}`)}
            </Button>
          )}
        </div>
      </div>
    )
  }

  // The pool as it is.
  const canReplace = context.operations.includes("replace") && !context.resilvering
  return (
    <div className="rounded-lg border border-border p-4 space-y-3">
      {header}
      <p className="text-sm text-muted-foreground">{t("description")}</p>
      <div className="space-y-2">
        {context.members.map(member => (
          <div key={member.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-border/60 px-3 py-2 text-sm">
            <HardDrive className="h-4 w-4 text-muted-foreground" />
            <span className="min-w-0 flex-1">
              <span className="block truncate">{member.present ? member.model || shortName(member) : t("missingDisk")}</span>
              <span className="block truncate font-mono text-xs text-muted-foreground">{member.present ? member.serial || shortName(member) : shortName(member)}</span>
            </span>
            {member.present && <span>{formatBytes(member.size)}</span>}
            {member.boot ? (
              <Badge variant="outline" className="text-xs border-green-500/40 text-green-500">{t("boots", { mode: bootLabel(member.boot) })}</Badge>
            ) : (
              <Badge variant="outline" className="text-xs border-yellow-500/40 text-yellow-500">{t("notBootable")}</Badge>
            )}
            {canReplace && (
              <Button size="sm" variant="outline" onClick={() => start("replace", member.id)}>{t("actions.replace")}</Button>
            )}
          </div>
        ))}
      </div>
      {context.resilvering && (
        <div className="space-y-1">
          <p className="text-sm">{t("resilvering")}</p>
          {context.progress != null && <Progress value={context.progress} className="h-2" />}
        </div>
      )}
      {context.boot_mode === null && <p className="text-sm text-yellow-500">{t("errors.boot_mode_unknown")}</p>}
      {context.grow_size > 0 && <p className="text-sm">{t("canGrow", { size: formatBytes(context.grow_size) })}</p>}
      {!context.resilvering && (context.operations.includes("attach") || context.operations.includes("grow")) && (
        <div className="flex flex-wrap justify-end gap-2">
          {context.operations.includes("attach") && <Button size="sm" variant="outline" onClick={() => start("attach")}>{t("actions.attach")}</Button>}
          {context.operations.includes("grow") && <Button size="sm" variant="outline" onClick={() => start("grow")}>{t("actions.grow")}</Button>}
        </div>
      )}
    </div>
  )
}
