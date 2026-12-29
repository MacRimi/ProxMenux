"use client"

import { useEffect, useRef, useState } from "react"
import { useAccess } from "../lib/access"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { OptionSelect } from "./option-select"
import { Input } from "./ui/input"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog"

type Startup = { onboot: boolean | null; watchdog: boolean | null; cores?: number | null; memory_mb?: number | null }
const endpoint = "/api/catalog/collections/queue-startup"

const limits = { cores: [1, 8192], memory_mb: [256, 1048576] } as const
const resources = ["cores", "memory_mb"] as const

export function QueueStartup({ disabled, entry, name }: { disabled: boolean; entry?: number; name?: string }) {
  const t = useT()
  const { mode } = useAccess()
  const [open, setOpen] = useState(false)
  const [saved, setSaved] = useState<Startup>()
  const [draft, setDraft] = useState<Startup>()
  const [error, setError] = useState(false)
  const [saving, setSaving] = useState(false)
  const [values, setValues] = useState({ cores: "", memory_mb: "" })
  const title = entry ? t("catalog.later.profile") : t("catalog.later.startup")
  const current = useRef<AbortController | null>(null)

  const optionsToSave = entry && draft ? {
    ...draft, cores: values.cores ? Number(values.cores) : null,
    memory_mb: values.memory_mb ? Number(values.memory_mb) : null,
  } : draft
  const invalid = (key: typeof resources[number]) => values[key] !== "" &&
    (!/^[0-9]+$/.test(values[key]) || Number(values[key]) < limits[key][0] || Number(values[key]) > limits[key][1])

  async function load(write = false) {
    if (current.current) return
    const request = new AbortController()
    current.current = request
    const timeout = window.setTimeout(() => request.abort(), 15000)
    setSaving(write)
    if (!write) setDraft(undefined)
    setError(false)
    try {
      const result = await fetchApi<{ startup: Startup }>(entry ? endpoint + "?entry=" + entry : endpoint, {
        signal: request.signal,
        ...(write && { method: "PUT", body: JSON.stringify({ startup: optionsToSave, previous: saved }) }),
      })
      if (current.current !== request) return
      if (![result.startup.onboot, result.startup.watchdog].every(v => v === null || typeof v === "boolean")) throw Error()
      if (entry && resources.some(key => result.startup[key] !== null && !Number.isInteger(result.startup[key]))) throw Error()
      setValues({ cores: String(result.startup.cores ?? ""), memory_mb: String(result.startup.memory_mb ?? "") })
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
  }, [open, entry])

  if (mode === "open" || mode === "read_only" || mode === "undecided") return null
  const options = [
    { value: "", label: t(entry ? "catalog.later.inherit" : "catalog.later.recipeDefault") },
    { value: "yes", label: t("plainLxc.yes") },
    { value: "no", label: t("plainLxc.no") },
  ]
  const labels = { onboot: t("plainLxc.onboot"), watchdog: t("vmLxc.details.watchdog") }
  return (
    <Dialog open={open} onOpenChange={next => { if (!saving) setOpen(next) }}>
      <Button type="button" className="h-auto justify-self-start whitespace-normal" variant="outline" size="sm"
        aria-label={name ? title + " · " + name : title} disabled={disabled} onClick={() => { setDraft(undefined); setOpen(true) }}>
        {title}
      </Button>
      <DialogContent className="max-h-[90vh] overflow-y-auto bg-accent">
        <DialogHeader><DialogTitle className="break-words">{name ? title + " · " + name : title}</DialogTitle></DialogHeader>
        <p className="m-0 text-sm text-muted-foreground">{t(entry ? "catalog.later.profileHelp" : "catalog.later.startupHelp")}</p>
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
        {entry && draft && !error && <div className="grid gap-3 sm:grid-cols-2">
          {resources.map(key => (
            <label key={key} className="grid gap-1 text-sm">
              {t(key === "cores" ? "plainLxc.cores" : "plainLxc.ram")}
              <Input type="text" aria-label={t(key === "cores" ? "plainLxc.cores" : "plainLxc.ram")} inputMode="numeric" disabled={saving} placeholder={t("catalog.later.recipeDefault")}
                value={values[key]} aria-invalid={invalid(key)}
                onChange={event => setValues({ ...values, [key]: event.target.value })} />
              {invalid(key) && <span role="alert" className="text-destructive">{limits[key].join(" – ")}</span>}
            </label>
          ))}
        </div>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={saving} onClick={() => setOpen(false)}>{t("actions.cancel")}</Button>
          <Button type="button" disabled={disabled || saving || error || !draft ||
            (entry !== undefined && resources.some(invalid)) ||
            (draft.onboot === saved?.onboot && draft.watchdog === saved?.watchdog &&
              resources.every(key => optionsToSave?.[key] === saved?.[key]))}
            onClick={() => void load(true)}>{t("actions.save")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
