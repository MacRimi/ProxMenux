"use client"

import { useEffect, useRef, useState } from "react"
import { useAccess } from "../lib/access"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { OptionSelect } from "./option-select"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog"

type Startup = { onboot: boolean | null; watchdog: boolean | null }
const endpoint = "/api/catalog/collections/queue-startup"

export function QueueStartup({ disabled }: { disabled: boolean }) {
  const t = useT()
  const { mode } = useAccess()
  const [open, setOpen] = useState(false)
  const [saved, setSaved] = useState<Startup>()
  const [draft, setDraft] = useState<Startup>()
  const [error, setError] = useState(false)
  const [saving, setSaving] = useState(false)
  const current = useRef<AbortController | null>(null)

  async function load(write = false) {
    if (current.current) return
    const request = new AbortController()
    current.current = request
    const timeout = window.setTimeout(() => request.abort(), 15000)
    setSaving(write)
    if (!write) setDraft(undefined)
    setError(false)
    try {
      const result = await fetchApi<{ startup: Startup }>(endpoint, {
        signal: request.signal,
        ...(write && { method: "PUT", body: JSON.stringify({ startup: draft, previous: saved }) }),
      })
      if (current.current !== request) return
      if (![result.startup.onboot, result.startup.watchdog].every(v => v === null || typeof v === "boolean")) throw Error()
      setSaved(result.startup)
      setDraft(result.startup)
      if (write) setOpen(false)
    } catch {
      // The write may have succeeded. Offer a fresh read, never repeat it.
      if (current.current === request) setError(true)
    } finally {
      window.clearTimeout(timeout)
      if (current.current === request) {
        current.current = null
        setSaving(false)
      }
    }
  }

  useEffect(() => {
    if (open) void load()
    return () => {
      current.current?.abort()
      current.current = null
    }
  }, [open])

  if (mode === "open" || mode === "read_only" || mode === "undecided") return null
  const options = [
    { value: "", label: t("catalog.later.recipeDefault") },
    { value: "yes", label: t("plainLxc.yes") },
    { value: "no", label: t("plainLxc.no") },
  ]
  const labels = { onboot: t("plainLxc.onboot"), watchdog: t("vmLxc.details.watchdog") }
  return (
    <Dialog open={open} onOpenChange={next => { if (!saving) setOpen(next) }}>
      <Button type="button" className="h-auto justify-self-start whitespace-normal" variant="outline" size="sm"
        disabled={disabled} onClick={() => { setDraft(undefined); setOpen(true) }}>
        {t("catalog.later.startup")}
      </Button>
      <DialogContent className="max-h-[90vh] overflow-y-auto bg-accent">
        <DialogHeader><DialogTitle>{t("catalog.later.startup")}</DialogTitle></DialogHeader>
        <p className="m-0 text-sm text-muted-foreground">{t("catalog.later.startupHelp")}</p>
        {error ? (
          <div role="alert" className="grid gap-2 text-sm text-destructive">
            {t("catalog.later.startupReload")}
            <Button type="button" variant="outline" onClick={() => void load()}>{t("actions.refresh")}</Button>
          </div>
        ) : draft ? (["onboot", "watchdog"] as const).map(key => (
          <div className="grid gap-1 text-sm" key={key}>
            {labels[key]}
            <OptionSelect ariaLabel={labels[key]} className="bg-card" disabled={saving}
              options={options} value={draft[key] === null ? "" : draft[key] ? "yes" : "no"}
              onChange={value => setDraft({ ...draft, [key]: value === "" ? null : value === "yes" })} />
            {key === "watchdog" && <span className="text-muted-foreground">{t("vmLxc.details.watchdogHelp")}</span>}
          </div>
        )) : <p role="status">{t("catalog.collections.loading")}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={saving} onClick={() => setOpen(false)}>{t("actions.cancel")}</Button>
          <Button type="button" disabled={disabled || saving || error || !draft ||
            (draft.onboot === saved?.onboot && draft.watchdog === saved?.watchdog)}
            onClick={() => void load(true)}>{t("actions.save")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
