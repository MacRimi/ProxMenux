"use client"

import { useRef, useState } from "react"
import { Loader2 } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { formatBytes } from "../lib/utils"
import { Button } from "./ui/button"

const choices = ["apt", "journal", "images", "builder"] as const
type Action = (typeof choices)[number]
type Unavailable = "shared" | "unsupported" | "unavailable"
type Preview = {
  token?: string
  before: number
  estimates: Partial<Record<Action, number | null>>
  unavailable?: Partial<Record<Action, Unavailable>>
}
type Outcome = {
  before: number
  after: number | null
  results: Partial<Record<Action, "ok" | "skipped" | "failed" | "unknown">>
  reasons?: Partial<Record<Action, Unavailable | "locked" | "previous" | "changed">>
}

export function StorageCleanup({ kind, vmid, cancel, rescan, onRunning }: {
  kind: "host" | "lxc" | "qemu"
  vmid: number
  cancel: () => void
  rescan: () => void
  onRunning: (running: boolean) => void
}) {
  const translate = useT()
  const t = (id: string) => translate(`storageAnalysis.cleanup.${id}`)
  const [actions, select] = useState<Action[]>([])
  const [preview, setPreview] = useState<Preview>()
  const [outcome, setOutcome] = useState<Outcome>()
  const [error, setError] = useState("")
  const [acknowledged, setAcknowledged] = useState(false)
  const [busy, setBusy] = useState(false)
  const pending = useRef(false)
  const endpoint = `/api/storage/cleanup/${kind}/${vmid}`

  // The token covers only the available subset, in the order previewed.
  const available = actions.filter(action => !preview?.unavailable?.[action])

  function edit() {
    select(available)
    setAcknowledged(false)
    setPreview(undefined)
  }

  async function submit(confirm?: string) {
    if (pending.current || !available.length || (confirm && !acknowledged)) return
    pending.current = true
    setBusy(true)
    if (confirm) onRunning(true)
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), confirm ? 120_000 : 40_000)
    try {
      const options = { method: "POST", signal: controller.signal, body: JSON.stringify({ actions: available, confirm }) }
      if (confirm) {
        const result = await fetchApi<Outcome>(endpoint, options)
        if (!result?.results) throw new Error()
        setOutcome(result)
      } else {
        const plan = await fetchApi<Preview>(endpoint, options)
        if (!plan?.estimates || actions.some(action =>
          !plan.unavailable?.[action] && (!plan.token || !(action in plan.estimates)))) throw new Error()
        setPreview(plan)
      }
    } catch (e) {
      // A lost response must never re-enable a destructive retry.
      const code = (e as { body?: { error?: string } })?.body?.error
      if (code === "changed" || code === "unsupported" || code === "locked") setError(t(code))
      else if (code === "busy" || code === "target" || code === "stopped") setError(translate(`storageAnalysis.${code}`))
      else setError(confirm ? t("unknown") : translate("storageAnalysis.unavailable"))
    } finally {
      clearTimeout(timer)
      if (confirm) onRunning(false)
      pending.current = false
      setBusy(false)
    }
  }

  const delta = outcome?.after == null ? null : outcome.after - outcome.before
  return (
    <section className="space-y-4 text-sm">
      {error ? <p role="alert" className="text-amber-500">{error}</p> : (
        <>
          <div className="divide-y rounded-lg border px-3">
            {(preview ? actions : choices).map(action => {
              const estimate = preview?.estimates[action]
              const result = outcome?.results[action] ?? "unknown"
              const reason = outcome?.reasons?.[action]
              const excluded = preview?.unavailable?.[action]
              return (
                <label key={action} className="flex items-center gap-3 py-3">
                  {!preview && <input type="checkbox" className="size-4 shrink-0" disabled={busy}
                    checked={actions.includes(action)} onChange={event => {
                      const checked = event.target.checked
                      select(prev => checked ? [...prev, action] : prev.filter(key => key !== action))
                    }} />}
                  <span className="flex-1">{t(action)}</span>
                  {excluded ? <span className="max-w-[50%] text-right text-amber-600 dark:text-amber-400">{t(excluded)}</span>
                    : outcome ? <span className={`max-w-[50%] text-right ${result === "ok" ? "text-emerald-500" : "text-amber-600 dark:text-amber-400"}`}>
                      {t(result)}
                      {result === "skipped" && reason && <span className="block text-xs">{t(reason)}</span>}
                    </span>
                    : preview && <span className="tabular-nums">{estimate == null ? "—" : formatBytes(estimate)}</span>}
                </label>
              )
            })}
          </div>
          {preview && <div className="space-y-1 tabular-nums" aria-live="polite">
            <div className="flex justify-between gap-2"><span>{t("free")}</span>
              <span>{formatBytes(outcome?.before ?? preview.before)}
                {outcome && <> → {outcome.after == null ? "—" : formatBytes(outcome.after)}</>}</span>
            </div>
            {delta !== null && <div className="flex justify-between gap-2 font-semibold">
              <span>{t("delta")}</span><span>{delta < 0 ? "−" : "+"}{formatBytes(Math.abs(delta))}</span>
            </div>}
            {!outcome && available.length > 0 && <p className="text-muted-foreground">{t("estimates")}</p>}
            {!outcome && available.includes("journal") && <p className="text-amber-600 dark:text-amber-400">{t("journalWarning")}</p>}
          </div>}
          {preview && available.length > 0 && !outcome && <label className="flex items-start gap-3 text-amber-600 dark:text-amber-400">
            <input type="checkbox" className="mt-0.5 size-4 shrink-0" disabled={busy} checked={acknowledged}
              onChange={event => setAcknowledged(event.target.checked)} />
            {t("warning")}
          </label>}
        </>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        {error || outcome ? <Button type="button" onClick={rescan}>{t("rescan")}</Button>
          : busy ? <p role="status" className="flex items-center gap-2">
            <Loader2 className="size-4 animate-spin" />{preview ? t("working") : translate("storageAnalysis.loading")}
          </p> : <>
            <Button type="button" variant="outline" onClick={cancel}>{t("cancel")}</Button>
            {preview ? <>
              <Button type="button" variant="outline" onClick={edit}>{t("edit")}</Button>
              {preview.token && available.length > 0 && <Button type="button" variant="destructive" disabled={!acknowledged}
                className="h-auto whitespace-normal py-2" onClick={() => void submit(preview.token)}>{t("confirm")}</Button>}
            </> : <Button type="button" disabled={!actions.length} onClick={() => void submit()}>{t("preview")}</Button>}
          </>}
      </div>
    </section>
  )
}
