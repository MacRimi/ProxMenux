"use client"

import { useEffect, useState } from "react"
import useSWR, { mutate as refreshCache } from "swr"
import { ArrowLeft, ChevronDown, DatabaseBackup, ExternalLink, Globe, Pencil, Plus, Server, Trash2 } from "lucide-react"
import { Button } from "./ui/button"
import { OptionSelect } from "./option-select"
import { Input } from "./ui/input"
import { Label } from "./ui/label"
import { Switch } from "./ui/switch"
import { Checkbox } from "./ui/checkbox"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog"
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "./ui/dropdown-menu"
import { fetchApi } from "../lib/api-config"
import { monitorLinkError } from "../lib/monitor-link-errors"
import { useI18n, useT } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"

interface MonitorLink {
  key: string
  name: string
  // The automatic name of a detected node, whatever it is called in the list.
  detected_name?: string | null
  product: "pve" | "pbs"
  group: "cluster" | "standalone" | "pbs"
  url: string | null
  status: "online" | "offline" | "unknown" | "local"
  native_url?: string | null
  manual: boolean
  // A PBS installed on this same host.
  local?: boolean
  hidden: boolean
  custom_url: boolean
}
interface MonitorLinks { infrastructure?: boolean; self: { name: string; product: string }; links: MonitorLink[] }

const GROUPS = ["cluster", "standalone", "pbs"] as const
const fetcher = (url: string) => fetchApi<MonitorLinks>(url)
const ORIGIN_KEY = "proxmenux-came-from"
const DECLINED_KEY = "proxmenux-links-declined"
const MAX_CARRIED = 16

interface Carried { url: string; name: string; product: "pve" | "pbs" }
interface Origin extends Carried { links?: Carried[] }

// A Monitor address is accepted only as a bare http(s) origin.
function bareOrigin(value: unknown): string | null {
  if (typeof value !== "string") return null
  try {
    const parsed = new URL(value)
    return /^https?:$/.test(parsed.protocol) && parsed.origin === value ? parsed.origin : null
  } catch { return null }
}

// localhost names the computer that opens the address, never another node.
function isLoopback(url: string): boolean {
  try {
    const host = new URL(url).hostname.replace(/^\[|\]$/g, "").toLowerCase()
    return host === "localhost" || host.endsWith(".localhost") || /^127\./.test(host)
      || host === "::1" || /^::ffff:127\./.test(host) || /^::ffff:7f/.test(host)
  } catch { return false }
}

// The Monitors the source already links, carried in the jump so this one can add them too.
function readCarried(raw: string | null): Carried[] {
  if (!raw) return []
  try {
    const rows = JSON.parse(decodeURIComponent(escape(atob(raw.replace(/-/g, "+").replace(/_/g, "/")))))
    if (!Array.isArray(rows)) return []
    const seen = new Set<string>()
    const out: Carried[] = []
    for (const row of rows.slice(0, MAX_CARRIED)) {
      const url = bareOrigin(row?.u)
      if (!url || url === window.location.origin || isLoopback(url) || seen.has(url)) continue
      seen.add(url)
      out.push({ url, name: String(row?.n || new URL(url).hostname).slice(0, 64), product: row?.p === "pbs" ? "pbs" : "pve" })
    }
    return out
  } catch { return [] }
}

function writeCarried(rows: Carried[]): string {
  const json = JSON.stringify(rows.slice(0, MAX_CARRIED).map(row => ({ n: row.name, u: row.url, p: row.product })))
  return btoa(unescape(encodeURIComponent(json))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")
}

// The Monitor a jump came from, as the browser reached it. Only a bare http(s)
// origin is accepted, and the parameters leave the address at once.
function takeOrigin(): (Origin & { fresh?: boolean }) | null {
  if (typeof window === "undefined") return null
  const params = new URLSearchParams(window.location.search)
  const from = params.get("pmx_from")
  if (from !== null) {
    const name = params.get("pmx_name") || ""
    const product = params.get("pmx_product") === "pbs" ? "pbs" : "pve"
    const links = readCarried(params.get("pmx_links"))
    for (const key of ["pmx_from", "pmx_name", "pmx_product", "pmx_links"]) params.delete(key)
    const query = params.toString()
    window.history.replaceState(null, "", window.location.pathname + (query ? `?${query}` : "") + window.location.hash)
    try {
      const parsed = new URL(from)
      if (/^https?:$/.test(parsed.protocol) && parsed.origin === from && parsed.origin !== window.location.origin) {
        const origin: Origin = { url: parsed.origin, name: (name || parsed.hostname).slice(0, 64), product,
          links: links.filter(link => link.url !== parsed.origin) }
        try { sessionStorage.setItem(ORIGIN_KEY, JSON.stringify(origin)) } catch { /* private mode */ }
        return { ...origin, fresh: true }
      }
    } catch { /* not an address */ }
  }
  try {
    const stored = JSON.parse(sessionStorage.getItem(ORIGIN_KEY) || "null")
    return stored && typeof stored.url === "string" && /^https?:\/\//.test(stored.url) ? stored : null
  } catch { return null }
}

// Where a link leads: its Monitor, or the native PBS interface when no Monitor answers there.
function destination(link: MonitorLink): { href: string; native: boolean } | null {
  if (link.local && !link.url) return { href: `https://${window.location.hostname}:8007`, native: true }
  if (link.product === "pbs" && link.status !== "online" && link.native_url) return { href: link.native_url, native: true }
  return link.url ? { href: link.url, native: false } : null
}

function ProductIcon({ product, className }: { product: string; className?: string }) {
  return product === "pbs" ? <DatabaseBackup className={className} /> : <Server className={className} />
}

export function MonitorSwitcher({ nodeName, compact = false }: { nodeName: string; compact?: boolean }) {
  const t = useT()
  // Everyone can jump to a known node; only administrators change the list.
  const { capabilities, mode } = useAccess()
  const [inventory, setInventory] = useState(false)
  const [manageOpen, setManageOpen] = useState(false)
  // The backend keeps the list ready, so the menu opens already filled.
  const { data, error, isLoading } = useSWR<MonitorLinks>("/api/monitor-links", fetcher, { revalidateOnFocus: false, refreshInterval: 300000 })

  const canInspect = data?.infrastructure === true && (mode === "password" || mode === "proxmox") && data?.self.product === "pve"
  const [origin, setOrigin] = useState<(Origin & { fresh?: boolean }) | null>(null)
  const [offerOrigin, setOfferOrigin] = useState(false)
  const [selected, setSelected] = useState<string[]>([])
  const [offered, setOffered] = useState(false)
  const [adding, setAdding] = useState(false)
  const [addError, setAddError] = useState("")
  useEffect(() => { setOrigin(takeOrigin()) }, [])
  const known = (url: string) => !!data?.links.some(link => link.url === url)
  const originKnown = !!origin && known(origin.url)
  // The source Monitor and the Monitors it links that this one does not know yet.
  const candidates: Carried[] = origin && data
    ? [origin, ...(origin.links || [])].filter(row => !known(row.url) && !isLoopback(row.url))
    : []
  const declined = (url: string) => {
    try { return (JSON.parse(sessionStorage.getItem(DECLINED_KEY) || "[]") as string[]).includes(url) } catch { return false }
  }
  useEffect(() => {
    // Offered right after arriving, until every node the source links is known here.
    if (capabilities.admin && !offered && origin?.fresh && data && candidates.length > 0 && !declined(origin.url)) {
      setOffered(true)
      setSelected(candidates.map(row => row.url))
      setOfferOrigin(true)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [origin, data])

  // The address carries where the jump comes from and the Monitors this one links,
  // so the other Monitor can offer the way back and the rest of the nodes.
  const withOrigin = (href: string) => {
    const target = bareOrigin(href.replace(/\/+$/, ""))
    const carried = (data?.links || [])
      .filter(link => link.url && link.status === "online" && !destination(link)?.native && link.url !== target
        && !isLoopback(link.url))
      .map(link => ({ url: link.url as string, name: link.name, product: link.product }))
    const params = new URLSearchParams({ pmx_from: window.location.origin, pmx_name: nodeName, pmx_product: data?.self.product === "pbs" ? "pbs" : "pve" })
    if (carried.length > 0) params.set("pmx_links", writeCarried(carried))
    return `${href}/?${params.toString()}`
  }
  const open = (href: string, newTab: boolean) => {
    if (newTab) window.open(href, "_blank", "noopener,noreferrer")
    else window.location.assign(href)
  }
  const go = (link: MonitorLink, newTab: boolean) => {
    const target = destination(link)
    if (!target) return
    if (target.native) open(target.href, true)
    else open(withOrigin(target.href), newTab)
  }
  const addSelected = async () => {
    setAdding(true); setAddError("")
    try {
      for (const row of candidates.filter(row => selected.includes(row.url))) {
        await fetchApi("/api/monitor-links", { method: "POST", body: JSON.stringify({ name: row.name, url: row.url, product: row.product }) })
      }
      await refreshCache("/api/monitor-links")
      setOfferOrigin(false)
    } catch (err) {
      setAddError(monitorLinkError(err, t))
      try { await refreshCache("/api/monitor-links") }
      catch { /* SWR shows the load error; keep the localized mutation error. */ }
    } finally { setAdding(false) }
  }
  const notNow = () => {
    if (origin) {
      try {
        const list = JSON.parse(sessionStorage.getItem(DECLINED_KEY) || "[]") as string[]
        sessionStorage.setItem(DECLINED_KEY, JSON.stringify([...list.filter(url => url !== origin.url), origin.url]))
      } catch { /* private mode */ }
    }
    setOfferOrigin(false)
  }

  return <div onClick={event => event.stopPropagation()}>
    {/* Only the dialog should lock the page while the menu animates out. */}
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" className={`gap-2 border-border bg-transparent hover:bg-secondary ${compact ? "h-8 px-2.5 text-xs" : ""}`}>
          <Server className={compact ? "h-3.5 w-3.5" : "h-4 w-4"} />
          <span className="max-w-[12rem] truncate">{t("status.node", { node: nodeName })}</span>
          <ChevronDown className="h-3.5 w-3.5 opacity-70" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-72">
        {canInspect && <DropdownMenuItem onSelect={() => setInventory(true)}>
          <Server className="h-4 w-4 mr-2" />{t("monitorLinks.infrastructure")}
        </DropdownMenuItem>}
        <DropdownMenuLabel className="text-xs font-medium text-muted-foreground">{t("monitorLinks.thisNode")}</DropdownMenuLabel>
        <DropdownMenuItem disabled className="gap-2 opacity-100">
          <span className="h-2 w-2 rounded-full bg-green-500" />
          <ProductIcon product={data?.self.product || ""} className="h-4 w-4 text-muted-foreground" />
          <span className="truncate font-medium">{nodeName}</span>
        </DropdownMenuItem>
        {origin && !originKnown && <DropdownMenuItem className="gap-2" onSelect={() => open(withOrigin(origin.url), false)}>
          <ArrowLeft className="h-4 w-4 text-muted-foreground" />
          <span className="min-w-0 flex-1 truncate">{t("monitorLinks.backTo", { name: origin.name })}</span>
        </DropdownMenuItem>}
        {isLoading && <p className="px-2 py-1.5 text-xs text-muted-foreground">{t("monitorLinks.checking")}</p>}
        {error && <p className="px-2 py-1.5 text-xs text-amber-500">{t("monitorLinks.loadFailed")}</p>}
        {data && data.links.length === 0 && <p className="px-2 py-1.5 text-xs text-muted-foreground">{t("monitorLinks.empty")}</p>}
        {data && GROUPS.map(group => {
          const rows = data.links.filter(link => link.group === group)
          if (rows.length === 0) return null
          return <div key={group}>
            <DropdownMenuSeparator />
            <DropdownMenuLabel className="text-xs font-medium text-muted-foreground">{t(`monitorLinks.groups.${group}`)}</DropdownMenuLabel>
            {rows.map(link => {
              const target = destination(link)
              // A PBS without a Monitor opens its own web interface, not another Monitor.
              if (target?.native) return <DropdownMenuItem key={link.key} className="gap-2" onSelect={() => go(link, false)}>
                <span className="h-2 w-2 shrink-0" />
                <ProductIcon product={link.product} className="h-4 w-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0 flex-1 truncate">{link.name}</span>
                <span className="shrink-0 text-[11px] text-muted-foreground">{t("monitorLinks.pbsWebInterface")}</span>
                <Globe className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              </DropdownMenuItem>
              return <DropdownMenuItem key={link.key} disabled={!target} className="gap-2" onSelect={() => go(link, false)}>
                <span className={`h-2 w-2 shrink-0 rounded-full ${link.status === "online" ? "bg-green-500" : "bg-gray-500"}`} />
                <ProductIcon product={link.product} className="h-4 w-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0 flex-1 truncate">{link.name}</span>
                {link.status !== "online" && <span className="shrink-0 text-[11px] text-muted-foreground">{t("monitorLinks.noResponse")}</span>}
                {target && <button type="button" aria-label={t("monitorLinks.openNewTab")} title={t("monitorLinks.openNewTab")}
                  className="shrink-0 rounded p-0.5 text-muted-foreground hover:text-foreground"
                  onClick={event => { event.preventDefault(); event.stopPropagation(); go(link, true) }}>
                  <ExternalLink className="h-3.5 w-3.5" />
                </button>}
              </DropdownMenuItem>
            })}
          </div>
        })}
        {capabilities.admin && <>
          <DropdownMenuSeparator />
          <DropdownMenuItem className="gap-2" onSelect={() => setManageOpen(true)}>
            <Plus className="h-4 w-4" />{t("monitorLinks.manage")}
          </DropdownMenuItem>
        </>}
      </DropdownMenuContent>
    </DropdownMenu>
    {canInspect && inventory && <InfrastructureDialog key={String(capabilities.admin)} admin={capabilities.admin} onClose={() => setInventory(false)} />}
    {manageOpen && <ManageLinksDialog open={manageOpen} onOpenChange={setManageOpen} />}
    {origin && <Dialog open={offerOrigin} onOpenChange={open => { if (!open) notNow() }}>
      <DialogContent className="grid-cols-1 max-w-md" onClick={event => event.stopPropagation()}>
        <DialogHeader>
          <DialogTitle>{t("monitorLinks.knownTitle")}</DialogTitle>
          <DialogDescription>{t("monitorLinks.knownBody", { name: origin.name })}</DialogDescription>
        </DialogHeader>
        <div className="max-h-72 space-y-2 overflow-y-auto">
          {candidates.map(row => <label key={row.url} className="flex cursor-pointer items-start gap-3 rounded-md border border-border bg-card px-3 py-2">
            <Checkbox className="mt-0.5" checked={selected.includes(row.url)} disabled={adding}
              onCheckedChange={checked => setSelected(current => checked === true ? [...current, row.url] : current.filter(url => url !== row.url))} />
            <ProductIcon product={row.product} className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium">{row.name}</span>
              <span className="block break-all font-mono text-xs text-muted-foreground">{row.url}</span>
            </span>
          </label>)}
        </div>
        {addError && <p role="alert" className="text-sm text-red-500">{addError}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={adding} onClick={notNow}>{t("monitorLinks.notNow")}</Button>
          <Button className="bg-blue-600 text-white hover:bg-blue-700" disabled={adding || selected.length === 0} onClick={addSelected}>
            <Plus className="mr-2 h-4 w-4" />{t("monitorLinks.addSelected")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>}
  </div>
}

interface FieldEdit { original: string; value: string }

function draftValue(current: string, field?: FieldEdit) {
  // Preserve spaces while typing. A reverted field should follow a refresh,
  // even when its text still has the trailing space of an unfinished word.
  if (!field || (field.original !== current && field.value.trim() === field.original)) return current
  return field.value
}

function ManageLinksDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const t = useT()
  const { data, mutate, error: loadError, isLoading } = useSWR<MonitorLinks>("/api/monitor-links?all=1", fetcher, { revalidateOnFocus: false })
  const [form, setForm] = useState({ name: "", url: "", product: "pve" })
  // Keep only user edits. A refresh can bring another administrator's changes.
  const [editing, setEditing] = useState<{ key: string; name?: FieldEdit; url?: FieldEdit } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true); setError("")
    try {
      await action()
      await mutate()
      await refreshCache("/api/monitor-links")
    } catch (err) {
      setError(monitorLinkError(err, t))
    } finally { setBusy(false) }
  }
  const send = (path: string, method: string, body?: unknown) =>
    fetchApi(path, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })

  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent className="grid-cols-1 max-w-2xl max-h-[85vh] overflow-y-auto bg-accent [&_input]:bg-background [&_textarea]:bg-background [&_[role=combobox]]:bg-background"
      onClick={event => event.stopPropagation()}>
      <DialogHeader>
        <DialogTitle>{t("monitorLinks.dialogTitle")}</DialogTitle>
        <DialogDescription>{t("monitorLinks.dialogDescription")}</DialogDescription>
      </DialogHeader>

      <div className="space-y-3 rounded-lg border border-border p-4">
        <p className="text-sm font-medium">{t("monitorLinks.addTitle")}</p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_1.5fr_auto]">
          <div className="space-y-1.5">
            <Label htmlFor="monitor-link-name">{t("monitorLinks.name")}</Label>
            <Input id="monitor-link-name" value={form.name} disabled={busy} onChange={event => setForm({ ...form, name: event.target.value })} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="monitor-link-url">{t("monitorLinks.address")}</Label>
            <Input id="monitor-link-url" value={form.url} disabled={busy} placeholder="https://192.168.1.20:8008"
              onChange={event => setForm({ ...form, url: event.target.value })} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="monitor-link-product">{t("monitorLinks.type")}</Label>
            <Select value={form.product} disabled={busy} onValueChange={product => setForm({ ...form, product })}>
              <SelectTrigger id="monitor-link-product" className="w-full sm:w-56"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="pve">Proxmox VE</SelectItem>
                <SelectItem value="pbs">Proxmox Backup Server</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
        <Button size="sm" className="bg-blue-600 text-white hover:bg-blue-700 disabled:bg-blue-600/50 disabled:text-white disabled:opacity-100" disabled={busy || !form.url.trim()} onClick={() => run(async () => {
          await send("/api/monitor-links", "POST", form)
          setForm({ name: "", url: "", product: "pve" })
        })}><Plus className="mr-2 h-4 w-4" />{t("monitorLinks.add")}</Button>
      </div>

      {error && <p role="alert" className="text-sm text-red-500">{error}</p>}

      <div className="space-y-3">
        {isLoading && <p className="text-sm text-muted-foreground">{t("monitorLinks.checking")}</p>}
        {loadError && <p role="alert" className="text-sm text-amber-500">{t("monitorLinks.loadFailed")}</p>}
        {data?.links.length === 0 && <p className="text-sm text-muted-foreground">{t("monitorLinks.empty")}</p>}
        {data?.links.map(link => {
          const own = link.manual || link.custom_url
          const shown = link.url || ""
          const currentUrl = own ? shown : ""
          const edit = editing?.key === link.key ? editing : null
          const draft = { name: draftValue(link.name, edit?.name), url: draftValue(currentUrl, edit?.url) }
          const nameChanged = draft.name.trim() !== link.name
          const urlChanged = draft.url.trim() !== currentUrl
          // An empty name gives a detected node its automatic name back.
          const canSave = !busy && (nameChanged || urlChanged) && (!link.manual || (draft.name.trim().length > 0 && draft.url.trim().length > 0))
          // A read-only card is a panel; while it is edited its fields stand out.
          return <div key={link.key} className={`space-y-2 rounded-lg border border-border p-3 ${edit ? "" : "bg-card"} ${link.hidden ? "opacity-60" : ""}`}>
            <div className="flex items-center gap-2">
              <ProductIcon product={link.product} className="h-4 w-4 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate font-medium">{link.name}</span>
              <span className="text-xs text-muted-foreground">{link.manual ? t("monitorLinks.added") : t("monitorLinks.detected")}</span>
              {!link.manual && <label className="flex items-center gap-2 text-xs text-muted-foreground">
                {t("monitorLinks.visible")}
                <Switch checked={!link.hidden} disabled={busy} className="data-[state=checked]:bg-blue-600"
                  onCheckedChange={checked => run(() => send(`/api/monitor-links/${encodeURIComponent(link.key)}`, "PATCH", { hidden: !checked }))} />
              </label>}
              {link.manual && <Button variant="ghost" size="sm" disabled={busy} aria-label={t("monitorLinks.remove")}
                onClick={() => run(() => send(`/api/monitor-links/${encodeURIComponent(link.key)}`, "DELETE"))}>
                <Trash2 className="h-4 w-4 text-red-500" />
              </Button>}
            </div>
            {link.local && !link.custom_url
              ? <div className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-sm text-foreground">{t("monitorLinks.pbsWebInterface")}</span>
                  <span className="shrink-0 rounded border border-border px-1.5 py-0.5 text-[11px] text-muted-foreground">{t("monitorLinks.thisNode")}</span>
                </div>
              : edit
              ? <div className="space-y-2">
                  <Input value={draft.name} disabled={busy} autoFocus aria-label={t("monitorLinks.name")}
                    placeholder={link.detected_name || t("monitorLinks.name")} maxLength={64}
                    onChange={event => setEditing({ ...edit, name: { original: link.name, value: event.target.value } })} />
                  <div className="grid grid-cols-2 gap-2 sm:flex">
                    <Input className="col-span-2 min-w-0 sm:flex-1" value={draft.url} disabled={busy} aria-label={t("monitorLinks.address")}
                      placeholder={link.manual ? "" : `${t("monitorLinks.autoAddress")}${shown ? `: ${shown}` : ""}`}
                      onChange={event => setEditing({ ...edit, url: { original: currentUrl, value: event.target.value } })} />
                    <Button size="sm" className="h-10 bg-blue-600 text-white hover:bg-blue-700 disabled:bg-blue-600/50 disabled:text-white disabled:opacity-100"
                      disabled={!canSave}
                      onClick={() => run(async () => {
                        const payload: { name?: string; url?: string } = {}
                        const name = draft.name.trim()
                        if (name !== link.name) payload.name = name
                        if (urlChanged) payload.url = draft.url.trim()
                        await send(`/api/monitor-links/${encodeURIComponent(link.key)}`, "PATCH", payload)
                        setEditing(null)
                      })}>{t("monitorLinks.save")}</Button>
                    <Button variant="outline" size="sm" className="h-10" disabled={busy}
                      onClick={() => setEditing(null)}>{t("monitorLinks.cancel")}</Button>
                  </div>
                </div>
              : <div className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate font-mono text-sm text-foreground">{shown || "—"}</span>
                  {!link.manual && !link.custom_url && <span className="shrink-0 rounded border border-border px-1.5 py-0.5 text-[11px] text-muted-foreground">{t("monitorLinks.autoAddress")}</span>}
                  <Button variant="ghost" size="sm" disabled={busy} aria-label={t("monitorLinks.changeAddress")} title={t("monitorLinks.changeAddress")}
                    onClick={() => setEditing({ key: link.key })}>
                    <Pencil className="h-4 w-4 text-muted-foreground" />
                  </Button>
                </div>}
          </div>
        })}
      </div>
    </DialogContent>
  </Dialog>
}

interface PairingState {
  canIssue: boolean
  targets: string[]
  incoming: { name: string; scope: string; readers?: boolean; pending: boolean; revision: string }[]
  outgoing: { name: string; revision: string }[]
}

function Pairing({ state, onRefresh, onLock }: {
  state: PairingState; onRefresh: (paired?: boolean) => void; onLock: (locked: "busy" | "issued" | false) => void
}) {
  const t = useT()
  const [name, setName] = useState("")
  const [scope, setScope] = useState("metrics")
  const [target, setTarget] = useState("")
  const [code, setCode] = useState("")
  const [readers, setReaders] = useState(false)
  const [issued, setIssued] = useState("")
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const scopes = new Map([
    ["metrics", t("monitorLinks.metrics")], ["inventory", t("monitorLinks.inventory")], ["both", t("monitorLinks.both")],
  ])

  async function submit(action: "issue" | "pair" | "revoke" | "unlink", fields: Record<string, string | boolean>) {
    if (busy || issued) return
    if ((action === "revoke" || action === "unlink") &&
        !window.confirm(t(action === "revoke" ? "monitorLinks.confirmRevoke" : "monitorLinks.confirmUnlink", { name: String(fields.name) }))) return
    setBusy(true)
    onLock("busy")
    setFailed(false)
    setCode("")
    try {
      const result = await fetchApi<{ code?: string }>("/api/monitor-links/pairing", {
        method: "POST", body: JSON.stringify({ action, ...fields }), signal: AbortSignal.timeout(30000),
      })
      if (action === "issue") {
        if (!result.code || typeof result.code !== "string") throw new Error()
        onLock("issued")
        setIssued(result.code)
      } else {
        onRefresh(action === "pair")
      }
    } catch {
      setFailed(true)
      setBusy(false)
      onLock(false)
    }
  }

  if (issued) return <div className="space-y-2 rounded-md border p-3 text-sm">
    <strong>{name} · {scopes.get(scope)}</strong>
    {readers && <p>{t("monitorLinks.readers")}</p>}
    <p>{t("monitorLinks.once")}</p>
    <code className="block select-all break-all rounded bg-muted p-2">{issued}</code>
    <Button size="sm" onClick={() => onRefresh()}>{t("actions.close")}</Button>
  </div>

  return <details className="rounded-md border p-3 text-sm">
    <summary className="cursor-pointer rounded p-1 font-medium hover:bg-black/5 dark:hover:bg-white/5">{t("monitorLinks.pairing")}</summary>
    <fieldset className="mt-3 min-w-0 space-y-3" disabled={busy}>
      {state.canIssue && <>
        <p>{t("monitorLinks.share")}</p>
        <Label className="flex items-center gap-2">
          <Checkbox checked={readers} disabled={busy} onCheckedChange={value => setReaders(value === true)} />
          {t("monitorLinks.readers")}
        </Label>
        <div className="flex flex-wrap items-center gap-2">
          <Input className="min-w-32 flex-1" aria-label={t("monitorLinks.name")} placeholder={t("monitorLinks.name")}
            value={name} onChange={event => setName(event.target.value)} autoComplete="off" maxLength={63} />
          <OptionSelect className="w-auto max-w-full bg-background" ariaLabel={t("monitorLinks.scopeLabel")}
            value={scope} onChange={setScope} disabled={busy}
            options={Array.from(scopes, ([value, label]) => ({ value, label }))} />
          <Button size="sm" disabled={!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/.test(name) || state.incoming.some(row => row.name === name)}
            onClick={() => submit("issue", { name, scope, ...(readers ? { readers: true } : {}) })}>{t("monitorLinks.issue")}</Button>
        </div>
      </>}
      {state.incoming.map(({ name, scope, revision, pending, readers }) =>
        <div key={name} className="flex flex-wrap items-center justify-between gap-2">
          <span className="break-all">{name} · {scopes.get(scope) ?? t("common.unknown")}{readers && " · " + t("monitorLinks.readers")}{pending && " · " + t("monitorLinks.pending")}</span>
          <Button size="sm" variant="outline" onClick={() => submit("revoke", { name, revision })}>{t("monitorLinks.revoke")}</Button>
        </div>)}
      <p className="border-t pt-3">{t("monitorLinks.receive")}</p>
      {state.targets.length > 0 && <div className="flex flex-wrap items-center gap-2">
        <OptionSelect className="w-auto max-w-full bg-background" ariaLabel={t("monitorLinks.target")}
          value={target} disabled={busy} onChange={value => { setTarget(value); setCode("") }}
          options={[{ value: "", label: t("monitorLinks.target") }, ...state.targets.map(value => ({ value, label: value }))]} />
        <Input type="password" autoComplete="off" className="min-w-32 flex-1" disabled={!target}
          aria-label={t("monitorLinks.code")} placeholder={t("monitorLinks.code")} value={code}
          onChange={event => setCode(event.target.value)} />
        <Button size="sm" disabled={!state.targets.includes(target) || !code.trim()}
          onClick={() => submit("pair", { name: target, code: code.trim() })}>{t("monitorLinks.pair")}</Button>
      </div>}
      {state.outgoing.map(({ name, revision }) =>
        <div key={name} className="flex flex-wrap items-center justify-between gap-2">
          <span className="break-all">{name}</span>
          <Button size="sm" variant="outline" onClick={() => submit("unlink", { name, revision })}>{t("monitorLinks.unlink")}</Button>
        </div>)}
      {busy && <p role="status">{t("app.loading")}</p>}
      {failed && <p role="alert">{t("monitorLinks.pairFailed")}</p>}
    </fieldset>
  </details>
}

interface Infrastructure {
  monitorUrl?: string
  pairing?: PairingState
  peers?: string[]
  scope?: "both" | "metrics" | "inventory" | "none"
  sampledAt: number
  nodes: { name: string; status: string; cpu: number | null; mem: number | null; maxmem: number | null }[] | null
  guests: { vmid: number; name: string; type: string; node: string; status: string; oci: boolean }[] | null
  truncated: boolean
}

function incomplete(data: Infrastructure) {
  if (data.scope === "none") return false
  return (!data.nodes && data.scope !== "inventory") || (!data.guests && data.scope !== "metrics") || data.truncated
}

function SampleTime({ sampledAt }: { sampledAt: number }) {
  const { t, language } = useI18n()
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 15000)
    return () => window.clearInterval(timer)
  }, [])
  const date = new Date(sampledAt * 1000)
  const minutes = Math.trunc((now - date.getTime()) / 60000)
  const relative = new Intl.RelativeTimeFormat(language, { numeric: "auto" })
  const age = minutes < 0 ? t("vmLxc.snapshots.future")
    : minutes < 1 ? relative.format(0, "minute")
    : minutes < 60 ? relative.format(-minutes, "minute")
    : minutes < 1440 ? relative.format(-Math.floor(minutes / 60), "hour")
    : relative.format(-Math.floor(minutes / 1440), "day")
  return <time dateTime={date.toISOString()}>{t("monitorLinks.readAt", { time: date.toLocaleString(language) })} ({age})</time>
}

function monitorDestination(value?: string) {
  if (!value || !/^https:\/\/[a-zA-Z0-9._-]+(?::[0-9]+)?\/?$/.test(value)) return null
  try {
    const { origin } = new URL(value)
    return isLoopback(origin) ? null : origin
  } catch { return null }
}

const INFRASTRUCTURE_READ_TIMEOUT = 12000

function gib(bytes: number | null) {
  return bytes == null ? "—" : (bytes / 2 ** 30).toLocaleString(undefined, { maximumFractionDigits: 2 })
}

// Keep each source separate. Only aggregate within one report.
function NodeSummary({ name, nodes }: { name: string, nodes: NonNullable<Infrastructure["nodes"]> }) {
  const t = useT()
  const online = nodes.filter(node => node.status === "online")
  const cpu = online.length && online.every(node => node.cpu != null)
    ? Math.max(...online.map(node => node.cpu!)) : null
  const memory = online.length && online.every(node => node.mem != null && node.maxmem != null)
    ? online.reduce((sum, node) => ({ used: sum.used + node.mem!, total: sum.total + node.maxmem! }), { used: 0, total: 0 })
    : null
  const unavailable = nodes.filter(node => node.status !== "online")
  return <div className="text-sm break-words tabular-nums">
    <strong>{name} · {t("monitorLinks.onlineCount")} {online.length}/{nodes.length}</strong>
    {online.length > 0 && <div>
      {t("monitorLinks.highestCpu")} {cpu == null ? "—" : Math.round(cpu * 100) + "%"}
      {" · "}RAM {memory ? gib(memory.used) + " / " + gib(memory.total) + " GiB" : "—"}
    </div>}
    {unavailable.length > 0 && <div className="text-amber-700 dark:text-amber-400">
      {t("monitorLinks.notOnline")} · {unavailable.map(node => node.name).join(", ")}
    </div>}
  </div>
}

function InfrastructureDialog({ admin, onClose }: { admin: boolean; onClose: () => void }) {
  const t = useT()
  const [locked, setLocked] = useState<"busy" | "issued" | false>(false)
  const [reports, setReports] = useState<Map<string, Infrastructure | null>>(new Map())
  const [snapshot, setSnapshot] = useState<Infrastructure | null>(null)
  const [failed, setFailed] = useState(false)
  const [revision, setRevision] = useState(0)
  const [query, setQuery] = useState("")
  // Peer aliases cannot contain @. A real Monitor called "local" is still selectable.
  const [source, setSource] = useState("@all")
  // Recheck local permissions before each selection. Do not retain protected
  // responses across refreshes or reuse a peer that is no longer authorized.
  useEffect(() => {
    const controller = new AbortController()
    setReports(new Map())
    setSnapshot(null)
    setFailed(false)
    // Bound the local permission check separately from each peer read.
    const timeout = window.setTimeout(() => {
      controller.abort()
      setFailed(true)
    }, INFRASTRUCTURE_READ_TIMEOUT)
    fetchApi<Infrastructure>("/api/monitor-links/infrastructure", { signal: controller.signal })
      .finally(() => window.clearTimeout(timeout))
      .then(result => {
        if (controller.signal.aborted) return
        setSnapshot(result)
        const pending = (result.peers ?? []).filter(name => source === "@all" || source === name)
        async function collect() {
          while (!controller.signal.aborted && pending.length) {
            const name = pending.shift()!
            const request = new AbortController()
            const stop = () => request.abort()
            // Longer than the server allows itself to reach one Monitor.
            const timer = window.setTimeout(stop, INFRASTRUCTURE_READ_TIMEOUT)
            controller.signal.addEventListener("abort", stop)
            const report = await fetchApi<Infrastructure>(
              `/api/monitor-links/infrastructure/${encodeURIComponent(name)}`, { signal: request.signal }
            ).catch(() => null)
            window.clearTimeout(timer)
            controller.signal.removeEventListener("abort", stop)
            if (!controller.signal.aborted) setReports(old => new Map(old).set(name, report))
          }
        }
        for (let i = 0; i < 3; i++) void collect()
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => {
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [revision, source])

  const peers = snapshot?.peers ?? []
  const local = snapshot && snapshot.scope !== "none"
  const sources = peers.filter(name => source === "@all" || source === name)
  const unavailable = source !== "@all" && (source === "@local" ? !local : !sources.length)
  const snapshots: [string, Infrastructure | null][] = []
  if (local && (source === "@local" || source === "@all")) snapshots.push(["", snapshot])
  for (const name of sources) {
    if (reports.has(name)) snapshots.push([name, reports.get(name) ?? null])
  }
  const nodes = snapshots.flatMap(([source, data]) =>
    (data?.nodes ?? []).map(row => ({ ...row, name: source ? source + " / " + row.name : row.name })))
  const matching = snapshots.flatMap(([source, data]) =>
    (data?.guests ?? []).map(row => ({ ...row, source, node: source ? source + " / " + row.node : row.node }))
  ).filter(row =>
    [row.node, row.name, row.vmid, row.type, row.type === "qemu" ? "VM" : "LXC", row.oci ? "OCI" : ""]
      .some(value => String(value).toLowerCase().includes(query.trim().toLowerCase())))
  return <Dialog open onOpenChange={open => { if (!open && locked !== "busy") onClose() }}>
    <DialogContent hideClose={locked === "busy"} className="grid-cols-1 max-w-3xl max-h-[85vh] overflow-y-auto" onClick={event => event.stopPropagation()}>
      <DialogHeader>
        <DialogTitle>{t("monitorLinks.infrastructure")}</DialogTitle>
        <DialogDescription>{t("monitorLinks.scope")}</DialogDescription>
      </DialogHeader>
      <div className="flex items-center justify-between flex-wrap gap-2 text-sm">
        <span role="status">{failed ? t("monitorLinks.loadFailed") : !snapshot ? t("monitorLinks.checking")
          : <SampleTime sampledAt={snapshot.sampledAt} />}</span>
        <Button size="sm" variant="outline" disabled={!!locked || (!snapshot && !failed)} onClick={() => setRevision(n => n + 1)}>
          {t("actions.refresh")}
        </Button>
      </div>
      {snapshot && <>
        {admin && snapshot.pairing && <Pairing state={snapshot.pairing} onLock={setLocked}
          onRefresh={paired => {
            setLocked(false)
            setSnapshot(null)
            // The first read confirms a new pairing, so no filter may skip it.
            if (paired) setSource("@all")
            setRevision(n => n + 1)
          }} />}
        {(peers.length > 0 || source !== "@all") && <OptionSelect
          ariaLabel={t("monitorLinks.sourceLabel")} disabled={!!locked}
          value={source} onChange={value => { setSnapshot(null); setSource(value) }}
          options={[
            { value: "@all", label: t("monitorLinks.allSources") },
            ...(local ? [{ value: "@local", label: t("monitorLinks.localPve") }] : []),
            ...peers.map(name => ({ value: name, label: name })),
            ...(unavailable ? [{ value: source, label: t("monitorLinks.sourceUnavailable") }] : []),
          ]} />}
        {sources.length > 0 && <div className="text-sm break-words" aria-live="polite">
          <strong>{t("monitorLinks.reporting")} · {Array.from(reports.values()).filter(peer => peer?.nodes || peer?.guests).length}/{sources.length}</strong>
          {sources.map(name => {
            const peer = reports.get(name)
            const destination = monitorDestination(peer?.monitorUrl)
            return <p key={name}>{name} · {peer ? <>
              <SampleTime sampledAt={peer.sampledAt} />
              {peer.scope === "inventory" && <> · {t("monitorLinks.inventory")}</>}
              {peer.scope === "metrics" && <> · {t("monitorLinks.metrics")}</>}
              {incomplete(peer) && <> · {t("monitorLinks.incomplete")}</>}
              {destination && <> · <a href={destination} target="_blank" rel="noopener noreferrer"
                className="underline underline-offset-2">{t("monitorLinks.openMonitor")} <ExternalLink className="inline h-3 w-3" /></a></>}
            </> : peer === null ? t("monitorLinks.noResponse") : t("monitorLinks.checking")}</p>
          })}
        </div>}
        {snapshots.some(([, data]) => !data || incomplete(data)) && <p role="alert">{t("monitorLinks.incomplete")}</p>}
        {nodes.length > 0 && <>
          <div className="grid grid-cols-1 gap-2 rounded-md border bg-muted/40 p-3" role="status">
            {snapshots.map(([name, data]) => data?.nodes?.length
              ? <NodeSummary key={name} name={name || t("monitorLinks.localPve")} nodes={data.nodes} />
              : null)}
          </div>
          <ul className="grid gap-2 sm:grid-cols-2">
            {nodes.map(node => <li key={node.name} className="rounded-md border p-3 text-sm break-words">
              <strong>{node.name}</strong> · {node.status === "online" ? t("scriptTerminal.online")
                : node.status === "offline" ? t("scriptTerminal.offline") : t("common.unknown")}
              <div className="tabular-nums">CPU {node.cpu == null ? "—" : Math.round(node.cpu * 100) + "%"}
                {" · "}RAM {gib(node.mem)} / {gib(node.maxmem)} GiB</div>
            </li>)}
          </ul>
        </>}
        {snapshots.some(([, data]) => data?.guests) && <>
          <Input aria-label={t("monitorLinks.searchInventory")} placeholder={t("monitorLinks.searchInventory")}
            value={query} onChange={event => setQuery(event.target.value)} />
          <ul className="max-h-64 overflow-auto divide-y text-sm" tabIndex={0}>
            {matching.map(row => <li key={row.source + ":" + row.vmid} className="grid grid-cols-2 sm:grid-cols-4 gap-2 py-2 break-words">
              <span>{row.node}</span>
              <span>{row.type === "qemu" ? "VM" : row.oci ? "LXC · OCI" : "LXC"} {row.vmid}</span>
              <strong>{row.name}</strong>
              <span>{row.status === "running" ? t("vmLxc.statusFilter.running")
                : row.status === "stopped" ? t("vmLxc.statusFilter.stopped") : t("common.unknown")}</span>
            </li>)}
          </ul>
          {!matching.length && <p>{t("monitorLinks.noMatches")}</p>}
        </>}
      </>}
    </DialogContent>
  </Dialog>
}
