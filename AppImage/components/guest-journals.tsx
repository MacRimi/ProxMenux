"use client"

import { useCallback, useEffect, useState } from "react"
import { useT } from "@/lib/i18n/provider"
import { fetchApi } from "../lib/api-config"
import { JournalPreview, type JournalEvent, utc } from "./lxc-files-panel"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "./ui/dialog"
import { Input } from "./ui/input"

type Guest = { type: string, vmid: number, name: string, node?: string, status: string }
const keyOf = (g: Guest) => JSON.stringify([g.node, g.type, g.vmid, g.name])
const label = (g: Guest) => `${g.type === "lxc" ? "LXC" : "VM"} ${g.vmid} · ${g.name}`

type Timeline = Record<string, JournalEvent[]>

function Journal({ guest, update }: { guest: Guest, update: React.Dispatch<React.SetStateAction<Timeline>> }) {
  const key = keyOf(guest)
  const onTimeline = useCallback((events: JournalEvent[]) => {
    update(previous => {
      const next = { ...previous }
      if (events.length) next[key] = events
      else delete next[key]
      return next
    })
  }, [key, update])
  const t = useT()
  const vm = guest.type === "qemu"
  const base = vm ? `/api/qemu/${guest.vmid}/journal` : `/api/lxc/${guest.vmid}/files`
  const [instance, setInstance] = useState<string>()
  const [failed, setFailed] = useState<"" | "error" | "empty">("")
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(() => { controller.abort(); setFailed("error") }, 12000)
    fetchApi<{ instance: string, files: { key: string }[] }>(base, { signal: controller.signal }).then(data => {
      if (controller.signal.aborted) return
      if (!data.instance) throw new Error()
      // A container may list files without having a journal.
      if (!data.files.some(file => file.key === "journal")) { setFailed("empty"); return }
      setInstance(data.instance)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed("error")
    }).finally(() => window.clearTimeout(timer))
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [base, attempt])

  return <section className="min-w-0 overflow-hidden rounded border" aria-label={label(guest)}>
    <div className="flex items-center justify-between gap-2 bg-card p-2">
      <strong className="break-all text-sm">{label(guest)}</strong>
      <Button size="sm" variant="outline" disabled={!instance && !failed}
        onClick={() => { setFailed(""); setInstance(undefined); setAttempt(n => n + 1) }}>{t("actions.refresh")}</Button>
    </div>
    {failed ? <p role="alert" className="p-3 text-destructive">{t(failed === "empty" ? "vmLxc.files.empty" : vm ? "vmLxc.files.vmError" : "vmLxc.files.error")}</p>
      : !instance ? <p role="status">{t("app.loading")}</p>
      : <JournalPreview onTimeline={onTimeline} endpoint={`${base}?key=journal&instance=${encodeURIComponent(instance)}`}
          file={{ key: "journal", path: "journalctl" }} vmid={guest.vmid} vmJournal={vm} />}
  </section>
}

export function GuestJournals({ guests }: { guests: Guest[] }) {
  const t = useT()
  const [open, setOpen] = useState(false)
  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogTrigger asChild><Button size="sm" variant="outline" className="w-full shrink-0 sm:w-auto">{t("vmLxc.files.board")}</Button></DialogTrigger>
    <DialogContent className="max-h-[92dvh] w-[96vw] max-w-6xl overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{t("vmLxc.files.board")}</DialogTitle>
        <DialogDescription>{t("vmLxc.files.boardHint")}</DialogDescription>
      </DialogHeader>
      {open && <Board guests={guests} />}
    </DialogContent>
  </Dialog>
}

function Board({ guests }: { guests: Guest[] }) {
  const t = useT()
  const [selected, setSelected] = useState<string[]>([])
  const [query, setQuery] = useState("")
  const [timeline, update] = useState<Timeline>({})
  const running = guests.filter(g => g.status === "running" && (g.type === "qemu" || g.type === "lxc"))
  const matches = new Set(running.filter(g => label(g).toLowerCase().includes(query.trim().toLowerCase())))
  useEffect(() => {
    const keys = new Set(guests.filter(g => g.status === "running").map(keyOf))
    setSelected(old => old.every(key => keys.has(key)) ? old : old.filter(key => keys.has(key)))
  }, [guests])
  const active = selected.map(key => running.find(g => keyOf(g) === key)).filter((g): g is Guest => !!g)
  const events = active.flatMap(guest => (timeline[keyOf(guest)] ?? []).map(event => ({ guest, event })))
    .sort((a, b) => a.event.start - b.event.start)
  return <>
    <Input aria-label={t("vmLxc.filters.searchAriaLabel")} placeholder={t("vmLxc.filters.searchAriaLabel")}
      value={query} onChange={event => setQuery(event.target.value)} />
    <div className="flex max-h-32 flex-wrap gap-1 overflow-y-auto">
      {!matches.size && <span role="status">{t("vmLxc.filters.noMatches")}</span>}
      {running.filter(g => selected.includes(keyOf(g)) || matches.has(g)).map(g => {
        const key = keyOf(g)
        const checked = selected.includes(key)
        return <Button key={key} size="sm" variant="outline" aria-pressed={checked}
          className="h-auto max-w-full whitespace-normal break-all aria-pressed:border-blue-500 aria-pressed:bg-blue-500/10"
          disabled={!checked && selected.length >= 4}
          onClick={() => setSelected(old => checked ? old.filter(k => k !== key) : [...old, key])}>{label(g)}</Button>
      })}
    </div>
    {events.length > 0 && <details className="min-w-0 rounded border p-2 text-xs">
      <summary className="cursor-pointer font-medium">{t("vmLxc.files.timeline")} ({events.length})</summary>
      <p className="my-1 text-muted-foreground">{t("vmLxc.files.timelineHint")}</p>
      <ol className="max-h-48 overflow-auto font-mono">
        {events.map(({ guest, event }, index) => <li key={index} className="break-words">
          {utc(event.start)}{"end" in event && " – " + utc(event.end)} UTC · {guest.type === "lxc" ? "LXC" : "VM"} {guest.vmid}
          {" · "}{"activity" in event ? t(event.activity === "ssh" ? "vmLxc.files.sshAccepted" : "vmLxc.files.sudoCommand") : event.type}
          {" · #"}{event.line}
        </li>)}
      </ol>
    </details>}
    <div className="grid min-w-0 gap-3 xl:grid-cols-2">
      {active.map(guest => <Journal key={keyOf(guest)} guest={guest} update={update} />)}
    </div>
  </>
}
