"use client"

import { useEffect, useRef, useState } from "react"
import { fetchApi } from "@/lib/api-config"
import { readGuestFirewall } from "@/lib/guest-firewall-read"
import { useT } from "@/lib/i18n/provider"
import type { FirewallGuest } from "./guest-firewall-settings"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog"
import { Input } from "./ui/input"
import { Label } from "./ui/label"

type Alias = { name: string; cidr: string; comment: string }
type IpSet = { name: string; comment: string }
type Entry = { cidr: string; comment: string; nomatch: boolean }
type Kind = "alias" | "ipset" | "entry"
type Snapshot = FirewallGuest & {
  aliases: Alias[]
  ipsets: IpSet[]
  entries: Entry[]
  selected: string
  revision: string | null
}
type Draft = {
  kind: Kind
  action: "create" | "update" | "delete"
  target: string
  name: string
  cidr: string
  comment: string
  nomatch: boolean
}

const scope = "vmLxc.firewall.objects"

export function GuestFirewallObjects({ guest, onClose, onChanged }: {
  guest: FirewallGuest
  onClose: () => void
  onChanged: () => void
}) {
  const t = useT()
  const text = (key: string) => t(`${scope}.${key}`)
  const { vmid, node, type } = guest
  const url = `/api/vms/${vmid}/firewall/objects`
  const [query, setQuery] = useState({ selected: "" })
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [draft, setDraft] = useState<Draft>()
  const [feedback, setFeedback] = useState<{ key: string; error: boolean }>()
  const submitting = useRef(false)
  const editor = useRef<HTMLFormElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams({ node, type, selected: query.selected })
    readGuestFirewall<Snapshot>("objects", `${url}?${params}`, controller, () => {
      setFeedback({ key: "readTimeout", error: true })
      setLoading(false)
    }).then(data => {
      if (controller.signal.aborted) return
      if (data?.vmid !== vmid || data.node !== node || data.type !== type) {
        setFeedback({ key: "guestChanged", error: true })
      } else {
        setSnapshot(data)
      }
    }).catch((failure: { status?: number }) => {
      if (!controller.signal.aborted) {
        setFeedback({ key: failure.status === 401 || failure.status === 403 ? "denied" : "readError", error: true })
      }
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [node, query, type, url, vmid])

  const load = (selected: string) => {
    setSnapshot(undefined)
    setLoading(true)
    setQuery({ selected })
  }
  const start = (kind: Kind, action: Draft["action"], value?: Alias | IpSet | Entry) => {
    const name = value && "name" in value ? value.name : ""
    const cidr = value && "cidr" in value ? value.cidr : ""
    setFeedback(undefined)
    setDraft({ kind, action, target: kind === "entry" ? cidr : name, name, cidr, comment: value?.comment ?? "",
      nomatch: Boolean(value && "nomatch" in value && value.nomatch) })
    requestAnimationFrame(() => editor.current?.scrollIntoView({ block: "nearest" }))
  }

  const save = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!draft || !snapshot?.revision || submitting.current) return
    const { action, kind, target, name, cidr, comment, nomatch } = draft
    const data = action === "delete" ? {} :
      kind === "alias" ? { name, cidr, comment } : kind === "ipset" ? { name, comment } : { cidr, comment, nomatch }
    submitting.current = true
    setSaving(true)
    setFeedback(undefined)
    try {
      const response = await fetchApi<Snapshot>(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ node, type, selected: snapshot.selected, revision: snapshot.revision, kind, action, target, data }),
      })
      if (response?.vmid !== vmid || response.node !== node || response.type !== type) throw new Error("Unverified result")
      setSnapshot(response)
      setDraft(undefined)
      setFeedback({ key: "saved", error: false })
      onChanged()
    } catch (error) {
      const failure = error as { status?: number; body?: { error?: string } }
      const code = failure.body?.error
      const key = code === "firewall_object_in_use" ? "inUse" : code === "firewall_ipset_not_empty" ? "notEmpty"
        : code === "firewall_object_exists" ? "exists"
        : code === "firewall_objects_changed" ? "changed" : code === "firewall_objects_invalid" ? "invalid"
        : code === "guest_changed" ? "guestChanged" : code === "firewall_reference_changed" ? "missingAlias"
        : failure.status === 401 || failure.status === 403 ? "denied" : "uncertain"
      setFeedback({ key, error: true })
      if (["changed", "guestChanged", "uncertain", "denied"].includes(key)) {
        setDraft(undefined)
        load(snapshot.selected)
        onChanged()
      }
    } finally {
      submitting.current = false
      setSaving(false)
    }
  }

  const writable = Boolean(snapshot?.revision)
  const renderActions = (kind: Kind, value: Alias | IpSet | Entry) => writable && (
    <div className="flex flex-wrap gap-1">
      <Button size="sm" type="button" variant="outline" disabled={saving} onClick={() => start(kind, "update", value)}>
        {t("actions.edit")}
      </Button>
      <Button size="sm" type="button" variant="outline" disabled={saving} onClick={() => start(kind, "delete", value)}>
        {text("remove")}
      </Button>
    </div>
  )

  return (
    <Dialog open onOpenChange={open => { if (!open && !submitting.current) onClose() }}>
      <DialogContent className="max-h-[90dvh] w-[calc(100%-1rem)] max-w-2xl overflow-y-auto p-4 sm:p-6" hideClose
        overlayClassName="bg-black/40">
        <DialogHeader>
          <DialogTitle>{text("title")}</DialogTitle>
          <DialogDescription>{t(`${scope}.description`, { id: vmid })}</DialogDescription>
        </DialogHeader>
        {feedback && <p role={feedback.error ? "alert" : "status"} className="rounded border p-2 text-sm">
          {feedback.key === "readTimeout" ? t("vmLxc.firewall.readTimeout") : text(feedback.key)}
        </p>}
        {loading && <p role="status" className="text-sm">{t("vmLxc.firewall.reading")}</p>}
        {draft && <form ref={editor} className="space-y-3 rounded-lg border p-3" onSubmit={save}>
          <h3 className="font-medium">{text(`editor.${draft.action}.${draft.kind}`)}</h3>
          {draft.action === "delete" ? <p className="break-all text-sm">
            {t(`${scope}.confirmRemove`, { name: draft.target })}
          </p> : <>
            {draft.kind !== "entry" && <div>
              <Label htmlFor="guest-firewall-object-name">{text("name")}</Label>
              <Input id="guest-firewall-object-name" value={draft.name} required maxLength={64} disabled={saving}
                onChange={event => setDraft({ ...draft, name: event.target.value })} />
            </div>}
            {draft.kind !== "ipset" && <div>
              <Label htmlFor="guest-firewall-object-address">{text(draft.kind === "entry" ? "entryAddress" : "address")}</Label>
              <Input id="guest-firewall-object-address" value={draft.cidr} required maxLength={128}
                disabled={saving} readOnly={draft.kind === "entry" && draft.action === "update"}
                onChange={event => setDraft({ ...draft, cidr: event.target.value })} />
            </div>}
            {draft.kind === "entry" && <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={draft.nomatch} disabled={saving}
                onChange={event => setDraft({ ...draft, nomatch: event.target.checked })} />
              {text("nomatch")}
            </label>}
            <div>
              <Label htmlFor="guest-firewall-object-comment">{text("comment")}</Label>
              <Input id="guest-firewall-object-comment" value={draft.comment} maxLength={240} disabled={saving}
                onChange={event => setDraft({ ...draft, comment: event.target.value })} />
            </div>
          </>}
          <div className="flex flex-wrap justify-end gap-2">
            <Button type="button" variant="outline" disabled={saving} onClick={() => setDraft(undefined)}>{t("actions.cancel")}</Button>
            <Button type="submit" disabled={saving || !writable} variant={draft.action === "delete" ? "destructive" : "default"}>
              {draft.action === "delete" ? text("remove") : t("actions.save")}
            </Button>
          </div>
        </form>}
        {snapshot && <>
          <section className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-semibold">{text("aliases")}</h3>
              {writable && <Button size="sm" type="button" variant="outline" disabled={saving}
                onClick={() => start("alias", "create")}>{text("editor.create.alias")}</Button>}
            </div>
            {snapshot.aliases.length === 0 && <p className="text-sm text-muted-foreground">{text("noAliases")}</p>}
            <ul className="space-y-1">
              {snapshot.aliases.map(alias => <li key={alias.name} className="flex flex-wrap items-center justify-between gap-2 rounded border p-2">
                <div className="min-w-0 break-all text-sm">
                  <span className="font-semibold">{alias.name}</span> <code>{alias.cidr}</code>
                  {alias.comment && <p className="text-muted-foreground">{alias.comment}</p>}
                </div>
                {renderActions("alias", alias)}
              </li>)}
            </ul>
          </section>
          <section className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-semibold">{text("ipsets")}</h3>
              {writable && <Button size="sm" type="button" variant="outline" disabled={saving}
                onClick={() => start("ipset", "create")}>{text("editor.create.ipset")}</Button>}
            </div>
            {snapshot.ipsets.length === 0 && <p className="text-sm text-muted-foreground">{text("noSets")}</p>}
            <ul className="space-y-1">
              {snapshot.ipsets.map(set => <li key={set.name} className="flex flex-wrap items-center justify-between gap-2 rounded border p-2">
                <div className="min-w-0 break-all text-sm">
                  <Button size="sm" type="button" variant={snapshot.selected === set.name ? "secondary" : "ghost"}
                    className="h-auto whitespace-normal break-all" aria-pressed={snapshot.selected === set.name} disabled={saving}
                    onClick={() => { setDraft(undefined); setFeedback(undefined); load(set.name) }}>{set.name}</Button>
                  {set.comment && <p className="text-muted-foreground">{set.comment}</p>}
                </div>
                {renderActions("ipset", set)}
              </li>)}
            </ul>
            {snapshot.selected && <div className="space-y-2 rounded border p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="break-all text-sm font-medium">{t(`${scope}.entries`, { name: snapshot.selected })}</h4>
                {writable && <Button size="sm" type="button" variant="outline" disabled={saving}
                  onClick={() => start("entry", "create")}>{text("editor.create.entry")}</Button>}
              </div>
              {snapshot.entries.length === 0 && <p className="text-sm text-muted-foreground">{text("noEntries")}</p>}
              <ul className="divide-y">
                {snapshot.entries.map(entry => <li key={entry.cidr} className="flex flex-wrap items-center justify-between gap-2 py-2">
                  <div className="min-w-0 break-all text-sm">
                    <code>{entry.cidr}</code> {entry.nomatch && <span className="text-muted-foreground">{text("nomatch")}</span>}
                    {entry.comment && <p className="text-muted-foreground">{entry.comment}</p>}
                  </div>
                  {renderActions("entry", entry)}
                </li>)}
              </ul>
            </div>}
          </section>
        </>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" disabled={saving || loading} onClick={() => {
            setDraft(undefined)
            setFeedback(undefined)
            load(snapshot?.selected ?? query.selected)
          }}>{t("vmLxc.firewall.refresh")}</Button>
          <Button type="button" variant="outline" disabled={saving} onClick={onClose}>{t("actions.close")}</Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
