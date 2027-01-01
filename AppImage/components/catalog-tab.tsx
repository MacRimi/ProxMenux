"use client"

// Catalog tab: one place to find and open everything ProxMenux offers — the
// applications of the OCI manager, the scripts of Community Scripts and the
// options of the ProxMenux menu. A search on top, a space kept for the
// featured carousel, the row of the user's collections beside what is new,
// the categories of the applications, the tools that are not applications,
// and one sheet per item whose button runs the same flow as the menu. The
// bookmark of a card and of the sheet saves an application in a collection
// of the signed-in account (catalog_collections.py keeps them).

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react"
import { ArrowDown, ArrowLeft, ArrowUp, BadgeCheck, Bookmark, Check, ChevronLeft, Container, Server, ChevronRight, ExternalLink, Loader2, Pencil, Plus, RefreshCw, Search, Settings2, Trash2, X } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useI18n, useT } from "../lib/i18n/provider"
import { useAccess, type Capabilities } from "../lib/access"
import { openLxcModalOnAppTab } from "../lib/open-guest"
import { categoryChipStyle, hueForCategory, useIsLightTheme } from "../lib/category-color"
import { getCategoryLabel } from "../lib/category-label"
import { ThemeAwareLogo, followIconThemes } from "./lxc-app-panel"
import { CategoryIcon, CategoryTile, SymbolIcon, hasSymbol } from "./category-icons"
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "./ui/dialog"
import { OciVerifiedMark, type Verification } from "./oci-verification-mark"
import { Button } from "./ui/button"
import { Checkbox } from "./ui/checkbox"
import { Input } from "./ui/input"
import { Label } from "./ui/label"
import { cancelButtonClass } from "../lib/utils"
import { Switch } from "./ui/switch"
import { ScriptTerminalModal } from "./script-terminal-modal"
import { QueueStartup } from "./catalog-queue-startup"
import { QueueHistory, useQueueHistory } from "./catalog-queue-history"
import { PlainLxcCreate } from "./plain-lxc-wizard"
import { CloudVmCreate } from "./cloud-vm-wizard"
import { CatalogPlugins } from "./catalog-plugins"
import { Gallery } from "./catalog-gallery"
import { PluginRepositoriesDialog } from "./plugin-repositories"

type Kind = "oci" | "cs" | "pmx"
type Group = "app" | "tool"

interface CatalogItem {
  key: string
  kind: Kind
  id: string
  name: string
  summary: string
  icon: string
  category: string
  architectures: string[]
  group: Group
  terms?: string
  multi?: boolean
  tested?: boolean
  verification?: Verification | null
  privileged?: boolean
  type?: "lxc" | "vm" | "host" | "addon"
  updateable?: boolean
  // The section of a tool; whether opening that section lists it, as its
  // menu does, and its place there. A search finds it anyway.
  section?: string
  browse?: boolean
  order?: number
  // Where an add-on runs.
  runs_in?: string[]
  // Listed apart, as the menu lists its external scripts; and who maintains
  // a script that is not in the ProxMenux repository.
  apart?: boolean
  third_party?: Maintainer | null
  // Opened at once instead of its sheet: in the terminal, or with the LXC
  // wizard of VMs & LXCs.
  opens?: "terminal" | "plain-lxc" | "cloud-vm" | "cloud-vm-template" | ""
  // A symbol of the Catalog that says what a tool of the menu is.
  symbol?: string
  // The day an OCI application became new on this host.
  added?: string
  // The first screenshot of an application, for the featured banner.
  shot?: string
  // Who publishes the image of an OCI application, and how many LXC its
  // installation creates: one for each service.
  publisher?: { kind: "official" | "linuxserver" | "other"; name: string }
  containers?: number
  // The same application from every source shares this group, even when
  // the names differ.
  same?: string
}

// A section of the tools: one of the main menu of ProxMenux, with the
// Community Scripts scripts that menu offers itself, or a category of the
// Community Scripts scripts run on the host.
interface Section { key: string; kind: "pmx" | "cs"; title: string; external: string[] }

// The title of each section, for the chip of a tool.
const SectionTitles = createContext<Map<string, string>>(new Map())

interface Maintainer { name: string; url: string }

interface Note { type: "info" | "warning"; text: string; link?: string }

interface CatalogDetail extends CatalogItem {
  tagline?: string
  about: string
  explained?: string
  menu?: string
  notes: (string | Note)[]
  screenshots: string[]
  // Where each screenshot comes from, cited under it.
  screenshot_credits?: { label: string; url: string }[]
  links: { community?: string; website?: string; documentation?: string; repository?: string; script?: string; proxmenux?: string }
  image?: string
  ports: { port: number; protocol: string }[]
  resources: { cores?: number; memory_mb?: number; swap_mb?: number; disk_gb?: number; os?: string }
  unprivileged?: boolean
  volumes?: { path: string; mode: string; size_gb?: number; choices: string[] }[]
  services?: { name: string; role: string; main?: boolean; image?: string }[]
  suite?: { applications: { name: string; default: boolean }[]; players: string[] } | null
  releases?: string[]
  // Third-party scripts it runs in one of its steps.
  uses_third_party?: Maintainer[]
  // The settings a post-installation script applies, or offers to choose.
  includes?: { group: string; items: string[] }[]
  includes_kind?: "applies" | "offers"
  default_login?: { username: string; password: string } | null
  config_path?: string
  version?: string
  installable?: boolean
  // What the recipe needs of a GPU: "nvidia" to run at all, "optional" when
  // the installation offers one for acceleration.
  gpu?: "nvidia" | "optional" | ""
}

// A collection of the user's own, as the server keeps it: Saved (the one
// every user starts with) or one they created. The applications are named by
// the key of the catalog, so an entry survives a refreshed catalog.
interface Collection { id: number; name: string; is_default: boolean; item_keys: string[]; created_at: string; updated_at: string }

// Same order the server gives them: Saved first, then by name.
function sortCollections(list: Collection[]) {
  return [...list].sort((a, b) =>
    Number(b.is_default) - Number(a.is_default)
    || a.name.localeCompare(b.name, "en", { sensitivity: "base" }))
}

function addCollection(list: Collection[], created: Collection) {
  // The POST response may arrive after a read that already includes it.
  return sortCollections([...list.filter(collection => collection.id !== created.id), created])
}

function updateCollection(list: Collection[], updated: Collection) {
  return sortCollections(list.map(collection => collection.id === updated.id ? updated : collection))
}

function sameCollectionName(left: string, right: string) {
  // The server keeps "name" exactly as it was sent; "name_key" only limits
  // uniqueness. Confirming an ambiguous mutation requires the exact same text,
  // without case folding, so a different name from the one requested is not
  // confirmed.
  return left === right
}

function removeCollection(list: Collection[], id: number) {
  return list.filter(collection => collection.id !== id)
}

function visibleCollectionItems(collection: Collection, items: CatalogItem[]) {
  const byKey = new Map(items.map(item => [item.key, item]))
  return collection.item_keys.map(key => byKey.get(key)).filter((item): item is CatalogItem => !!item)
}

// A view of the tab: a category of applications, every application, one of
// the groups of tools, or one of the collections of the user.
type View = { type: "category"; name: string } | { type: "all" } | { type: "new" } | { type: "section"; key: string } | { type: "plugins" }
  | { type: "collection"; id: number } | { type: "later" }

const CS_LOGO = "https://cdn.jsdelivr.net/gh/selfhst/icons@main/webp/community-scripts.webp"
const PMX_LOGO = "/images/proxmenux-logo.png"
const LSIO_LOGO = "https://cdn.jsdelivr.net/gh/selfhst/icons@main/webp/linuxserver-io.webp"

// The same application from another source: OCI images of the project,
// a Community Scripts script, a VM ProxMenux creates. Names are compared
// without case or punctuation, and "Media Server" or "Dashboard" at the end.
function appKey(name: string) {
  let key = fold(name).replace(/[^a-z0-9]/g, "")
  // Community Scripts names its Alpine builds "Alpine-<application>".
  if (key.startsWith("alpine") && key.length > "alpine".length + 2) key = key.slice("alpine".length)
  for (const suffix of ["mediaserver", "dashboard"]) {
    if (key.endsWith(suffix) && key.length > suffix.length + 2) key = key.slice(0, -suffix.length)
  }
  return key
}

const sameKey = (item: CatalogItem) => item.same || appKey(item.name)

// Several images of one project share its name: the project's own comes
// first, then the one of LinuxServer.io, then any other publisher's.
const PUBLISHER_ORDER: Record<string, number> = { official: 0, linuxserver: 1, other: 2 }
const publisherRank = (item: CatalogItem) => item.publisher ? PUBLISHER_ORDER[item.publisher.kind] ?? 3 : 3
const RUN_SCRIPT = "/usr/local/share/proxmenux/scripts/catalog/run_item.sh"
// What running an item needs, as the Monitor asks: a ProxMenux option opens
// its menu, which reaches every option of ProxMenux.
const canRun = (item: CatalogItem, capabilities: Capabilities) =>
  item.kind === "pmx" ? capabilities.admin : capabilities.execute
const SETTINGS_KEY = "proxmenux-catalog-settings"

type CatalogList = { items: CatalogItem[]; sections: Section[]; catalog?: string; newDays?: number; updatedAt?: string; refreshable?: boolean }
const itemsCache = new Map<string, CatalogList>()

// Installation state belongs to this node and session, not to the catalog
// revision or language. Match recipe IDs, never the name shared across sources.
// Each installed application comes with its containers on this node.
type InstalledApps = ReadonlyMap<string, readonly number[]>
type InstalledOci = InstalledApps | "checking" | "error"
const InstalledOciContext = createContext<{
  status: InstalledOci
  refresh: (ready?: (installed: InstalledApps) => void) => void
} | null>(null)

function useInstalledOci(items: CatalogItem[] | null, language: string, openId?: string) {
  const enabled = !!items?.some(item => item.kind === "oci")
  const [status, setStatus] = useState<InstalledOci>("checking")
  const pending = useRef<AbortController | null>(null)

  function refresh(ready?: (installed: InstalledApps) => void) {
    if (!enabled) return
    pending.current?.abort()
    const request = new AbortController()
    pending.current = request
    setStatus("checking")
    const timeout = window.setTimeout(() => {
      if (pending.current !== request) return
      request.abort()
      pending.current = null
      setStatus("error")
    }, 30000)
    fetchApi<{ installed?: string[]; guests?: Record<string, number[]>; supported?: boolean }>("/api/catalog/installed-oci", { signal: request.signal })
      .then(data => {
        if (request.signal.aborted) return
        // An older engine explicitly opts out. Never interpret a failed
        // request or a malformed reply as an empty inventory.
        const ids = data?.supported === false ? [] : data?.installed
        if (!Array.isArray(ids) || !ids.every(id => typeof id === "string" && id.length > 0)) {
          setStatus("error")
          return
        }
        const installed = new Map(ids.map(id => [id, data.guests?.[id] ?? []]))
        setStatus(installed)
        ready?.(installed)
      })
      .catch(() => { if (!request.signal.aborted) setStatus("error") })
      .finally(() => {
        window.clearTimeout(timeout)
        if (pending.current === request) pending.current = null
      })
  }

  // A quiet catalog refresh replaces items only for a new revision.
  useEffect(() => {
    // Discard the old result while a terminal is open or access is lost.
    // The next render must not reuse it before the new request starts.
    if (!enabled) {
      setStatus("checking")
      return
    }
    const cancel = () => { pending.current?.abort(); pending.current = null }
    const visible = () => {
      if (document.visibilityState === "hidden") {
        cancel()
        setStatus("checking")
      } else if (!pending.current) refresh()
    }
    visible()
    window.addEventListener("focus", visible)
    document.addEventListener("visibilitychange", visible)
    return () => {
      cancel()
      window.removeEventListener("focus", visible)
      document.removeEventListener("visibilitychange", visible)
    }
  }, [enabled, items, language, openId])

  return enabled ? { status, refresh } : null
}

function InstalledBadge({ item, banner = false, onLeave }: {
  item: CatalogItem; banner?: boolean
  // Only the sheet links to the containers: the cards are buttons themselves.
  onLeave?: () => void
}) {
  const t = useT()
  const status = useContext(InstalledOciContext)?.status
  if (item.kind !== "oci" || !status || typeof status === "string" || !status.has(item.id)) return null
  const look = `inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${banner
    ? "border-emerald-200/30 bg-emerald-950/30 text-emerald-200"
    : "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400"}`
  const guests = onLeave ? status.get(item.id) ?? [] : []
  if (guests.length) return (
    <>
      {guests.map(vmid => (
        <button key={vmid} type="button" onClick={() => { onLeave?.(); openLxcModalOnAppTab(vmid) }}
          title={t("apps.openGuestAriaLabel", { name: item.name, type: "CT", id: vmid })}
          className={`${look} hover:bg-emerald-500/20 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring`}>
          <Check className="h-3 w-3" />{`${t("catalog.sheet.installed")} · CT ${vmid}`}<ChevronRight className="h-3 w-3" />
        </button>
      ))}
    </>
  )
  return <span className={look}><Check className="h-3 w-3" />{t("catalog.sheet.installed")}</span>
}

type QueueMode = "custom" | "unattended"

interface QueueEntry {
  mode: QueueMode
  id: number
  item_key: string
  status?: "needs_input" | "unavailable" | "duplicate"
}

type QueueAction = { swap: [number, number] } | { add_many: string[]; mode?: QueueMode } | { add: string; mode: QueueMode } | { remove: number } | { check: true }

function useInstallLater(enabled: boolean, reviewing: boolean, inTerminal: boolean) {
  const [entries, setEntries] = useState<QueueEntry[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const pending = useRef<AbortController | null>(null)
  const terminal = useRef(false)

  async function request(action?: QueueAction): Promise<QueueEntry[] | null> {
    if (!enabled || inTerminal || pending.current) return null
    const operation = new AbortController()
    pending.current = operation
    const timeout = window.setTimeout(() => operation.abort(), 30000)
    const endpoint = "/api/catalog/collections/install-later"
    setBusy(true)
    setError("")
    try {
      const result = await fetchApi<{ entries: QueueEntry[] }>(endpoint, {
        signal: operation.signal,
        ...(action && { method: "PUT", body: JSON.stringify(action) }),
      })
      if (pending.current !== operation) return null
      if (operation.signal.aborted || !Array.isArray(result.entries)) throw Error()
      // Removing or reordering does not need a healthy inventory. Keep the last checked
      // status for identical rows only. Starting always runs another check.
      setEntries(previous => action && ("remove" in action || "swap" in action)
        ? result.entries.map(row => previous.find(old => old.id === row.id && old.item_key === row.item_key && old.mode === row.mode) ?? row)
        : result.entries)
      return result.entries
    } catch (reason) {
      if (pending.current !== operation) return null
      const code = (reason as { body?: { error?: string } })?.body?.error
      setError(code === "queue_changed" ? "changed" : code === "not_installable" ? "unavailable" : code === "too_many_items" ? "full" : "failed")
      // A mutation may have succeeded despite a lost response. Resync the
      // list without retrying the write or opening an installer.
      if (action && !operation.signal.aborted) {
        try {
          const latest = await fetchApi<{ entries: QueueEntry[] }>(endpoint, { signal: operation.signal })
          if (pending.current === operation && Array.isArray(latest.entries)) setEntries(latest.entries)
        } catch { /* Leave the last list and its retry action visible. */ }
      }
      return null
    } finally {
      window.clearTimeout(timeout)
      if (pending.current === operation) {
        pending.current = null
        setBusy(false)
      }
    }
  }

  useEffect(() => {
    const wasOpen = terminal.current
    terminal.current = inTerminal
    if (!enabled) {
      setEntries([])
      setError("")
    } else if (!inTerminal) {
      // Check when the queue opens and when the terminal closes, including
      // after cancellation. Only a fresh plan can confirm installation.
      void request(reviewing || wasOpen ? { check: true } : undefined)
    }
    const recheck = () => {
      if (enabled && reviewing && !inTerminal && document.visibilityState !== "hidden") {
        void request({ check: true })
      }
    }
    window.addEventListener("focus", recheck)
    document.addEventListener("visibilitychange", recheck)
    return () => {
      window.removeEventListener("focus", recheck)
      document.removeEventListener("visibilitychange", recheck)
      pending.current?.abort()
      pending.current = null
    }
  }, [enabled, reviewing, inTerminal])

  return enabled ? { entries, busy, error, request } : null
}

type InstallQueue = NonNullable<ReturnType<typeof useInstallLater>>

function QueueError({ queue }: { queue: InstallQueue }) {
  const t = useT()
  if (!queue.error) return null
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-destructive">
      {t(queue.error === "changed" ? "catalog.later.changed" : queue.error === "full" ? "catalog.later.full" : queue.error === "unavailable" ? "catalog.later.unavailable" : "catalog.later.failed")}
      <Button type="button" size="sm" variant="outline" disabled={queue.busy}
        onClick={() => void queue.request({ check: true })}>{t("actions.retry")}</Button>
    </div>
  )
}

type PlanItem = { key: string; status: string; queue_modes?: QueueMode[] }

async function queueModes(keys: string[], signal: AbortSignal) {
  const modes = new Map<string, QueueMode[]>()
  // Collections can contain 200 items. Preview at most 50 per host lookup.
  for (let i = 0; i < keys.length; i += 50) {
    const query = new URLSearchParams()
    const batch = keys.slice(i, i + 50)
    for (const key of batch) query.append("item", key)
    const data = await fetchApi<{ items: PlanItem[] }>(`/api/catalog/oci-install-plan?${query}`, { signal })
    batch.forEach((key, index) => {
      const plan = data.items[index]
      if (plan?.key !== key) throw Error()
      modes.set(key, plan.status === "needs_input" && Array.isArray(plan.queue_modes)
        ? plan.queue_modes.filter(mode => mode === "custom" || mode === "unattended") : [])
    })
  }
  return modes
}

function QueueCollection({ items, queue, onAdded }: {
  items: CatalogItem[]; queue: InstallQueue; onAdded: () => void
}) {
  const t = useT()
  const status = useContext(InstalledOciContext)?.status
  const [open, setOpen] = useState(false)
  const [eligible, setEligible] = useState<Map<string, QueueMode[]> | null>()
  const [unattended, setUnattended] = useState(false)
  const [selected, setSelected] = useState<string[]>([])
  const [attempt, setAttempt] = useState(0)
  const candidates = useMemo(() => items.filter(item => item.kind === "oci"
    && status && typeof status !== "string" && !status.has(item.id)
    && !queue.entries.some(row => row.item_key === item.key)), [items, status, queue.entries])

  useEffect(() => {
    setEligible(undefined)
    if (!open) return
    const controller = new AbortController()
    const timeout = window.setTimeout(() => { controller.abort(); setEligible(null) }, 60000)
    const keys = candidates.map(item => item.key)
    queueModes(keys, controller.signal)
      .then(modes => {
        if (!controller.signal.aborted) setEligible(modes)
      })
      .catch(() => { if (!controller.signal.aborted) setEligible(null) })
      .finally(() => window.clearTimeout(timeout))
    return () => { window.clearTimeout(timeout); controller.abort() }
  }, [open, candidates, attempt])

  if (!open && !candidates.length) return null
  const mode = unattended ? "unattended" : "custom"
  const choices = candidates.filter(item => eligible?.get(item.key)?.includes(mode))
  const keys = choices.map(item => item.key)
  const additions = keys.filter(key => selected.includes(key))
  const full = queue.entries.length + additions.length > 50
  async function submit() {
    if (!additions.length || full || queue.busy) return
    // Keep the original payload for custom installs on older Monitors.
    if (await queue.request(unattended ? { add_many: additions, mode } : { add_many: additions })) onAdded()
  }

  return (
    <Dialog open={open} onOpenChange={value => {
      if (queue.busy) return
      if (value) { setSelected([]); setUnattended(false) }
      setOpen(value)
    }}>
      <DialogTrigger asChild>
        <Button size="sm" variant="outline" className="h-auto whitespace-normal" disabled={queue.busy}>
          {t("catalog.later.selectApps")}
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[90dvh] overflow-y-auto" hideClose={queue.busy}>
        <DialogHeader><DialogTitle className="pr-5">{t("catalog.later.selectApps")}</DialogTitle></DialogHeader>
        <QueueError queue={queue} />
        {eligible && (unattended || candidates.some(item => eligible.get(item.key)?.includes("unattended"))) && (
          <div className="flex items-start justify-between gap-4">
            <Label htmlFor="collection-unattended" className="grid gap-1">
              {t("catalog.later.unattended")}
              <span className="text-sm font-normal text-muted-foreground">{t("catalog.later.unattendedHelp")}</span>
            </Label>
            <Switch id="collection-unattended" checked={unattended} disabled={queue.busy}
              onCheckedChange={value => { setSelected([]); setUnattended(value) }} />
          </div>
        )}
        {eligible === undefined ? <p role="status">{t("catalog.sheet.checkingInstalled")}</p>
          : eligible === null ? <div role="alert" className="grid gap-2">
            {t("catalog.later.failed")}
            <Button variant="outline" onClick={() => setAttempt(n => n + 1)}>{t("catalog.later.check")}</Button>
          </div> : !keys.length ? <p role="status">{t("catalog.later.noneEligible")}</p> : (
            <>
              <label className="flex items-center gap-2 text-sm font-medium">
                <Checkbox checked={additions.length === keys.length} disabled={queue.busy}
                  onCheckedChange={checked => setSelected(checked ? keys : [])} />
                {t("catalog.later.selectAll")} ({additions.length}/{keys.length})
              </label>
              <div className="grid gap-1 max-h-[42dvh] overflow-y-auto">
                {choices.map(item => (
                  <label key={item.key} className="flex items-center gap-2 cursor-pointer rounded p-2 text-sm hover:bg-muted">
                    <Checkbox checked={selected.includes(item.key)} disabled={queue.busy}
                      onCheckedChange={checked => setSelected(prev => checked
                        ? [...prev, item.key] : prev.filter(key => key !== item.key))} />
                    <span className="break-all">{item.name}</span>
                  </label>
                ))}
              </div>
              {full && <p role="alert">{t("catalog.later.full")}</p>}
            </>
          )}
        <DialogFooter className="gap-2">
          <Button variant="outline" className={cancelButtonClass} disabled={queue.busy}
            onClick={() => setOpen(false)}>{t("actions.cancel")}</Button>
          <Button className="h-auto whitespace-normal" disabled={queue.busy || !additions.length || full}
            onClick={() => void submit()}>{t(unattended ? "catalog.later.addUnattended" : "catalog.later.addCustom")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function QueueToggle({ queue, item, sheet = false }: {
  queue: InstallQueue
  item: CatalogItem & { installable?: boolean }
  sheet?: boolean
}) {
  const t = useT()
  const status = useContext(InstalledOciContext)?.status
  const entry = queue.entries.find(row => row.item_key === item.key)
  const blocked = item.installable === false || !status || typeof status === "string" || status.has(item.id)
  const [modes, setModes] = useState<QueueMode[] | null | undefined>()
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    setModes(undefined)
    if (blocked || entry) return
    const controller = new AbortController()
    const { signal } = controller
    const timeout = window.setTimeout(() => {
      controller.abort()
      setModes(null)
    }, 30000)
    queueModes([item.key], signal)
      .then(result => { if (!signal.aborted) setModes(result.get(item.key)) })
      .catch(() => { if (!signal.aborted) setModes(null) })
      .finally(() => window.clearTimeout(timeout))
    return () => { window.clearTimeout(timeout); controller.abort() }
  }, [item.key, entry, blocked, attempt])

  if (!entry && blocked) return null
  if (!entry && modes === undefined) return <p role="status" className="text-xs text-muted-foreground">{t("catalog.sheet.checkingInstalled")}</p>
  if (!entry && modes === null) return (
    <div role="alert" className="grid gap-1 text-xs text-destructive">
      {t("catalog.later.failed")}
      <Button type="button" size="sm" variant="outline" onClick={() => setAttempt(n => n + 1)}>
        {t("catalog.later.check")}
      </Button>
    </div>
  )
  if (!entry && !modes?.length) return <QueueError queue={queue} />
  const add = (mode: QueueMode) => void queue.request({ add: item.key, mode })
  const remove = () => entry && void queue.request({ remove: entry.id })
  return (
    <>
      {sheet ? (
        entry ? (
          <Button type="button" size="sm" variant="outline" disabled={queue.busy} onClick={remove}>
            {t("catalog.later.remove")}
          </Button>
        ) : (["custom", "unattended"] as const).map(mode => modes?.includes(mode) && (
          <Button key={mode} type="button" size="sm" variant="outline" disabled={queue.busy}
            className="h-auto whitespace-normal" onClick={() => add(mode)}>
            {t(mode === "custom" ? "catalog.later.addCustom" : "catalog.later.addUnattended")}
          </Button>
        ))
      ) : (
        <button type="button" role="checkbox" aria-checked={!!entry} disabled={queue.busy}
          onClick={() => entry ? remove() : add(modes?.includes("custom") ? "custom" : "unattended")}
          className="flex items-center gap-3 rounded-lg border border-border bg-background px-3 py-2 text-left text-sm hover:bg-muted disabled:opacity-60">
          <span className={`grid h-4 w-4 shrink-0 place-items-center rounded border ${entry ? "border-sky-500 bg-sky-500 text-white" : "border-border"}`}>
            {entry && <Check className="h-3 w-3" />}
          </span>
          {t("catalog.later.title")} · {t(`catalog.later.${entry?.mode ?? (modes?.includes("custom") ? "custom" : "unattended")}`)}
        </button>
      )}
      <QueueError queue={queue} />
    </>
  )
}

function InstallerQueue({ queue, items, onRun, blocked, attempts = [] }: {
  attempts?: ReturnType<typeof useQueueHistory>["rows"]
  blocked?: boolean
  queue: InstallQueue
  items: CatalogItem[]
  onRun: (item: CatalogItem, batch: string, queueIds: number[]) => void
}) {
  const t = useT()
  const byKey = new Map(items.filter(item => item.kind === "oci").map(item => [item.key, item]))
  const [checking, setChecking] = useState(false)
  const [changed, setChanged] = useState(false)
  const active = useRef(false)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])

  const modes = ["custom", "unattended"] as const
  const busy = queue.busy || checking
  const ready = (row: QueueEntry) => {
    const item = byKey.get(row.item_key)
    return row.status === "needs_input" && !!item && row.item_key === "oci:" + item.id
      && item.id.toLowerCase() !== "tailscale-gateway" && /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(item.id)
  }
  function select(rows: QueueEntry[], mode?: QueueMode, retryId?: number) {
    if (retryId !== undefined) return rows.filter(row => row.mode === mode && row.id === retryId)
    return modes.flatMap(group => mode && mode !== group ? [] : rows.filter(row => row.mode === group))
  }
  async function start(mode?: QueueMode, retryId?: number) {
    const expected = select(queue.entries, mode, retryId)
    if (!mode && expected.length !== queue.entries.length) return
    if (!expected.length || blocked || busy || queue.error || !expected.every(ready)) return
    setChecking(true)
    setChanged(false)
    const current = await queue.request({ check: true })
    if (!active.current) return
    setChecking(false)
    if (!current) return
    // Recheck identity, order and mode. Never start a newly added entry or
    // silently shrink a batch the user selected in another tab.
    const rows = select(current, mode, retryId)
    if ((!mode && current.length !== rows.length) || rows.length !== expected.length || rows.some((row, i) =>
      row.id !== expected[i].id || row.item_key !== expected[i].item_key || !ready(row)
      || row.mode !== expected[i].mode)) {
      setChanged(true)
      return
    }
    const first = byKey.get(rows[0].item_key)
    if (first) onRun(first, rows.map(row => `${row.mode}:${row.item_key.slice(4)}`).join(","), rows.map(row => row.id))
  }

  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <p className="m-0 flex-1 text-sm text-muted-foreground">{t("catalog.later.help")}</p>
        <Button type="button" variant="outline" size="sm" disabled={busy}
          onClick={() => { setChanged(false); void queue.request({ check: true }) }}>{t("catalog.later.check")}</Button>
      </div>
      <QueueError queue={queue} />
      {changed && <p role="alert">{t("catalog.later.changed")}</p>}
      {busy && <p role="status">{t("catalog.sheet.checkingInstalled")}</p>}
      {!busy && !queue.entries.length && !queue.error && <p role="status">{t("catalog.later.empty")}</p>}
      {modes.map(mode => {
        const rows = select(queue.entries, mode)
        if (!rows.length) return null
        return (
          <section key={mode} className="grid gap-3 rounded-xl border border-border bg-card p-4">
            <h3 className="m-0 font-semibold">{t(`catalog.later.${mode}`)}</h3>
            <p className="m-0 text-sm text-muted-foreground">{t(`catalog.later.${mode}Help`)}</p>
            {mode === "unattended" && <QueueStartup disabled={busy || !!blocked} />}
            {rows.map((entry, index) => {
              const item = byKey.get(entry.item_key)
              // History only suggests an action. Always launch from the current
              // queue entry after a fresh inventory and identity check.
              const last = attempts.find(attempt => "oci:" + attempt.app === entry.item_key)
              const retry = last?.mode === mode && ["failed", "cancelled", "interrupted"].includes(last.result)
              return (
                <div key={entry.id} className="flex flex-wrap items-center gap-3 border-t border-border pt-3">
                  <span className="text-sm tabular-nums text-muted-foreground">{index + 1}</span>
                  {item && <ItemIcon item={item} size="card" />}
                  <div className="min-w-28 flex-1 break-words">
                    <strong>{item?.name ?? entry.item_key}</strong>
                    {!ready(entry) && !busy && !queue.error &&
                      <p className="m-0 text-xs text-muted-foreground">{t("catalog.later.unavailable")}</p>}
                  </div>
                  {rows.length > 1 && <div className="flex">
                    <Button type="button" size="icon" variant="ghost" disabled={busy || index === 0}
                      aria-label={`${t("pveAccounts.moveUp")} · ${item?.name ?? entry.item_key}`}
                      onClick={() => void queue.request({ swap: [rows[index - 1].id, entry.id] })}>
                      <ArrowUp className="h-4 w-4" />
                    </Button>
                    <Button type="button" size="icon" variant="ghost" disabled={busy || index === rows.length - 1}
                      aria-label={`${t("pveAccounts.moveDown")} · ${item?.name ?? entry.item_key}`}
                      onClick={() => void queue.request({ swap: [entry.id, rows[index + 1].id] })}>
                      <ArrowDown className="h-4 w-4" />
                    </Button>
                  </div>}
                  <Button type="button" size="sm" variant="ghost" disabled={busy}
                    onClick={() => void queue.request({ remove: entry.id })}>{t("catalog.later.remove")}</Button>
                  {mode === "unattended" && <QueueStartup disabled={busy || !!blocked || !!queue.error}
                    entry={entry.id} name={item?.name ?? entry.item_key} />}
                  {retry && <Button type="button" size="sm" variant="outline"
                    aria-label={`${t("actions.retry")} · ${item?.name ?? entry.item_key}`}
                    disabled={!!blocked || busy || !!queue.error || !ready(entry)}
                    onClick={() => void start(mode, entry.id)}>{t("actions.retry")}</Button>}
                </div>
              )
            })}
            <Button type="button" variant="outline" className="justify-self-start"
              disabled={blocked || busy || !!queue.error || !rows.every(ready)} onClick={() => void start(mode)}>
              {t("catalog.later.installSection")}
            </Button>
          </section>
        )
      })}
      {!!queue.entries.length && <Button type="button" className="justify-self-end"
        disabled={blocked || busy || !!queue.error || !queue.entries.every(ready)} onClick={() => void start()}>
        {t("catalog.later.installAll")}
      </Button>}
    </div>
  )
}

function OciInstallActions({ item, onRun }: { item: CatalogDetail; onRun: (advanced: boolean) => void }) {
  const t = useT()
  const inventory = useContext(InstalledOciContext)
  const status = inventory?.status ?? "checking"
  const disabled = item.installable === false || typeof status === "string" || status.has(item.id)
  function install(advanced: boolean) {
    if (disabled) return
    // Another session may have installed the application since the sheet opened.
    inventory?.refresh(installed => { if (!installed.has(item.id)) onRun(advanced) })
  }
  return (
    <>
      {status === "checking" ? (
        <p role="status" className="m-0 text-xs text-muted-foreground">{t("catalog.sheet.checkingInstalled")}</p>
      ) : status === "error" ? (
        <div className="grid gap-2">
          <p role="alert" className="m-0 text-xs text-destructive">{t("catalog.sheet.checkInstalledError")}</p>
          <Button variant="outline" size="sm" onClick={() => inventory?.refresh()}>{t("actions.retry")}</Button>
        </div>
      ) : status.has(item.id) && (
        <p role="status" className="m-0 text-sm text-muted-foreground">{t("catalog.sheet.alreadyInstalled")}</p>
      )}
      <button type="button" disabled={disabled} onClick={() => install(false)}
        className="rounded-md bg-green-600 hover:bg-green-700 px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-50">
        {t("catalog.sheet.install")}
      </button>
      <button type="button" disabled={disabled} onClick={() => install(true)}
        className="rounded-md border border-border bg-card px-3 py-1.5 text-sm font-semibold hover:bg-muted disabled:opacity-50">
        {t("catalog.sheet.installAdvanced")}
      </button>
    </>
  )
}

const fold = (text: string) => text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()

interface Settings { includeCs: boolean; broadSearch: boolean }
const DEFAULT_SETTINGS: Settings = { includeCs: true, broadSearch: false }

function readSettings(): Settings {
  try {
    const raw = window.localStorage.getItem(SETTINGS_KEY)
    if (!raw) return DEFAULT_SETTINGS
    const parsed = JSON.parse(raw)
    return {
      includeCs: typeof parsed.includeCs === "boolean" ? parsed.includeCs : DEFAULT_SETTINGS.includeCs,
      broadSearch: typeof parsed.broadSearch === "boolean" ? parsed.broadSearch : DEFAULT_SETTINGS.broadSearch,
    }
  } catch {
    return DEFAULT_SETTINGS
  }
}

function writeSettings(settings: Settings) {
  try { window.localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)) } catch { /* per-browser convenience */ }
}

// Every word of the query has to start a word of the text, as in the menu
// search: "tru" finds TrueNAS, not "intrusion".
// A name that joins its words with capitals, like ShareCoveX or CADCraft, also
// has each of them as a word: "share" and "cove", or "cad" and "craft".
const words = (text: string) => {
  const joined = fold(text).split(/[^a-z0-9]+/).filter(Boolean)
  const split = text.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
  const parts = fold(split).split(/[^a-z0-9]+/).filter(Boolean)
  return [...new Set([...joined, ...parts])]
}
function matchesAll(text: string, wanted: string[]) {
  const have = words(text)
  return wanted.every(term => have.some(word => word.startsWith(term)))
}

// Results come from ProxMenux first, then OCI manager and then Community
// Scripts, as in the menu search; within each, the best match first.
const SOURCE_ORDER: Record<Kind, number> = { pmx: 0, oci: 1, cs: 2 }

// Whether every word searched is a whole word of the item, not only the start
// of a longer one: "arch" is Arch Linux, not ArchiveBox.
function matchesWhole(item: CatalogItem, q: string, broad: boolean) {
  const have = words(`${item.name} ${item.id} ${item.terms || ""}${broad ? ` ${item.category} ${item.summary}` : ""}`)
  return words(q).every(term => have.includes(term))
}

// Name first; the broad search also looks at the category and the summary.
function rank(item: CatalogItem, q: string, broad: boolean): number {
  const wanted = words(q)
  if (!wanted.length) return -1
  const name = fold(item.name)
  if (name === q) return 0
  if (name.startsWith(q)) return 1
  if (matchesAll(item.name, wanted)) return 2
  if (matchesAll(`${item.name} ${item.id} ${item.terms || ""}`, wanted)) return 3
  if (!broad) return -1
  if (matchesAll(`${item.name} ${item.category}`, wanted)) return 4
  if (matchesAll(`${item.name} ${item.category} ${item.summary}`, wanted)) return 5
  return -1
}

function formatMemory(mb?: number) {
  if (!mb) return ""
  return mb >= 1024 ? `${+(mb / 1024).toFixed(1)} GB` : `${mb} MB`
}

function formatUpdatedAt(language: string, iso?: string) {
  if (!iso) return ""
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString(language, { dateStyle: "medium", timeStyle: "short" })
}

function formatUpdatedShort(iso?: string) {
  if (!iso) return ""
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ""
  // Use the browser/OS locale, not the Monitor UI language: an English
  // interface in Spain keeps the Spanish day/month/year order.
  const locale = typeof navigator !== "undefined" ? navigator.language : undefined
  return date.toLocaleString(locale, {
    year: "2-digit", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  })
}

// Where an item comes from, beside its name: the logo of Community Scripts,
// or the OCI mark. What carries no mark is ProxMenux's own.
// Who publishes the image of an OCI application: the project itself,
// LinuxServer.io with its logo, or another publisher by name.
function PublisherMark({ item }: { item: CatalogItem }) {
  const t = useT()
  const p = item.publisher
  if (!p) return null
  if (p.kind === "official") {
    return (
      <span title={t("catalog.publisherOfficialHint")} className="inline-flex items-center gap-0.5 text-sky-500">
        <BadgeCheck className="h-3.5 w-3.5" />{t("catalog.publisherOfficial")}
      </span>
    )
  }
  if (p.kind === "linuxserver") {
    return (
      <span title={p.name} className="inline-flex items-center gap-1">
        <img src={LSIO_LOGO} alt="" className="h-3.5 w-3.5 object-contain" />{p.name}
      </span>
    )
  }
  return <span title={p.name} className="max-w-[10rem] truncate">{p.name}</span>
}

function SourceMark({ item }: { item: CatalogItem }) {
  const t = useT()
  const kind = item.kind
  if (item.third_party) {
    return (
      <span title={`${t("catalog.thirdParty")}: ${item.third_party.name}`}
        className="flex-shrink-0 max-w-[45%] truncate rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] font-semibold text-amber-500">
        {t("catalog.thirdParty")} · {item.third_party.name}
      </span>
    )
  }
  if (kind === "cs") {
    return <img src={CS_LOGO} alt={t("catalog.sourceCs")} title={t("catalog.sourceCs")} className="h-6 w-6 flex-shrink-0 rounded-md" />
  }
  // A tool of the menu that shows what it is carries the mark of ProxMenux.
  if (kind === "pmx" && item.group === "tool" && (item.icon || hasSymbol(item.symbol))) {
    return <img src={PMX_LOGO} alt="ProxMenux" title="ProxMenux" className="h-6 w-6 flex-shrink-0 object-contain" />
  }
  if (kind === "oci") {
    return (
      <span title={t("catalog.sourceOci")}
        className="flex-shrink-0 rounded-full border border-blue-500/20 bg-blue-500/10 px-2 py-0.5 text-[11px] font-semibold tracking-wide text-blue-400">
        OCI
      </span>
    )
  }
  return null
}

// Icons come with different amounts of empty margin around the drawing, so
// the same box shows some of them smaller than others. The visible part of
// each icon is measured once and the icon is enlarged until it fills the box,
// like the icons that already do. An icon that cannot be measured (its server
// does not allow it) is left as it is.
const iconScales = new Map<string, number>()
const iconWaiters = new Map<string, ((scale: number) => void)[]>()

function measureIcon(src: string, done: (scale: number) => void) {
  const known = iconScales.get(src)
  if (known !== undefined) { done(known); return }
  const waiting = iconWaiters.get(src)
  if (waiting) { waiting.push(done); return }
  iconWaiters.set(src, [done])
  const finish = (scale: number) => {
    iconScales.set(src, scale)
    for (const callback of iconWaiters.get(src) || []) callback(scale)
    iconWaiters.delete(src)
  }
  const image = new Image()
  image.crossOrigin = "anonymous"
  image.onload = () => {
    try {
      const size = 64
      const canvas = document.createElement("canvas")
      canvas.width = canvas.height = size
      const context = canvas.getContext("2d", { willReadFrequently: true })
      if (!context) { finish(1); return }
      // Drawn the way object-contain draws it inside a square box.
      const ratio = Math.min(size / image.naturalWidth, size / image.naturalHeight)
      const w = image.naturalWidth * ratio, h = image.naturalHeight * ratio
      context.drawImage(image, (size - w) / 2, (size - h) / 2, w, h)
      const data = context.getImageData(0, 0, size, size).data
      let top = size, left = size, bottom = -1, right = -1
      for (let y = 0; y < size; y++) {
        for (let x = 0; x < size; x++) {
          if (data[(y * size + x) * 4 + 3] > 24) {
            if (y < top) top = y
            if (y > bottom) bottom = y
            if (x < left) left = x
            if (x > right) right = x
          }
        }
      }
      if (bottom < 0) { finish(1); return }
      const fill = Math.max(right - left + 1, bottom - top + 1) / size
      finish(fill >= 0.9 ? 1 : Math.min(1.7, 0.96 / fill))
    } catch {
      finish(1)
    }
  }
  image.onerror = () => finish(1)
  image.src = src
}

function useIconScale(src: string) {
  const [scale, setScale] = useState(() => iconScales.get(src) ?? 1)
  useEffect(() => {
    if (!src) return
    let active = true
    measureIcon(src, value => { if (active) setScale(value) })
    return () => { active = false }
  }, [src])
  return scale
}

function ItemIcon({ item, size }: { item: CatalogItem; size: "card" | "sheet" }) {
  const cls = size === "card" ? "w-9 h-9 object-contain" : "h-10 w-10 object-contain"
  // An option of the menu without a logo of its own: a tool shows the
  // ProxMenux logo, as a Community Scripts script shows its own; an
  // application, the icon of its category.
  const own = item.kind === "pmx" && !item.icon
  const src = own ? (item.group === "tool" ? PMX_LOGO : "") : item.icon
  const scale = useIconScale(src)
  const isLight = useIsLightTheme()
  // A tool that says what it is shows that, in the colour of its section;
  // the mark of ProxMenux goes beside its name.
  if (own && item.group === "tool" && hasSymbol(item.symbol)) {
    return <SymbolIcon name={item.symbol!} className={size === "card" ? "h-9 w-9" : "h-10 w-10"}
      color={categoryChipStyle(chipKey(item), isLight).color} />
  }
  if (own && item.group === "app") return <CategoryIcon category={item.category} className={size === "card" ? "h-8 w-8" : "h-9 w-9"} />
  if (!src) return <span className="text-[10px] font-mono text-muted-foreground uppercase">{item.name.slice(0, 2)}</span>
  return (
    <div className="grid place-items-center" style={scale !== 1 ? { transform: `scale(${scale})` } : undefined}>
      {own ? <img src={src} alt="" className={cls} /> : <ThemeAwareLogo src={src} className={cls} />}
    </div>
  )
}

function categoryText(t: (key: string) => string, item: CatalogItem, titles: Map<string, string>) {
  return item.group === "tool" ? titles.get(item.section || "") || "" : getCategoryLabel(t, item.category)
}

// The colour of the chip follows the category of an application, the section of a tool.
const chipKey = (item: CatalogItem) => item.group === "tool" ? `__section_${item.section}` : item.category

// What kind of script an application is; an add-on says where it is installed.
function typeLabel(t: (key: string) => string, item: CatalogItem) {
  if (item.type === "addon") {
    return (item.runs_in || []).some(where => where === "lxc" || where === "vm") ? t("catalog.addonInGuest") : t("catalog.addonOnHost")
  }
  return t(`catalog.type.${item.type}`)
}

// The type of a guest wears the colours it has on the VMs and LXCs page:
// cyan for an LXC, purple for a VM; any other type is plain.
function TypeBadge({ item, size }: { item: CatalogItem; size: "card" | "sheet" }) {
  const t = useT()
  const box = size === "card" ? "px-2 py-0.5 text-[11px]" : "px-2.5 py-0.5 text-xs"
  if (item.type === "lxc" || item.type === "vm") {
    const lxc = item.type === "lxc"
    const Icon = lxc ? Container : Server
    return (
      <span className={`inline-flex items-center gap-1 rounded-full border font-medium ${box} ${lxc
        ? "bg-cyan-500/10 text-cyan-500 border-cyan-500/20" : "bg-purple-500/10 text-purple-500 border-purple-500/20"}`}>
        <Icon className="h-3 w-3" />{lxc ? "LXC" : "VM"}
      </span>
    )
  }
  return size === "card"
    ? <span className={item.type === "addon" ? "" : "font-mono uppercase"}>{typeLabel(t, item)}</span>
    : <span className={`rounded-full border border-border font-medium text-muted-foreground ${box}`}>{typeLabel(t, item)}</span>
}

function ItemCard({ item, saved, canSaveCollections, onOpen, onBookmark }: {
  item: CatalogItem; saved: boolean; canSaveCollections: boolean; onOpen: () => void; onBookmark: () => void
}) {
  const t = useT()
  const isLight = useIsLightTheme()
  const titles = useContext(SectionTitles)
  // A session that cannot change its own collections (a read-only Monitor or
  // a read-only token) cannot open the picker from the bookmark.
  const openBookmark = () => { if (!canSaveCollections) return; onBookmark() }
  return (
    // A button cannot hold another one: the card is a container that opens the
    // sheet from anywhere, its first button does it from the keyboard, and the
    // bookmark is a button of its own that never opens it.
    <div
      onClick={onOpen}
      className="group relative flex w-full min-w-0 cursor-pointer flex-col gap-2 overflow-hidden p-3.5 text-left bg-card border border-border rounded-xl hover:bg-white/5 hover:border-border/80 transition-colors active:translate-y-px"
    >
      <button
        type="button"
        aria-label={item.name}
        className="absolute inset-0 z-0 rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      />
      <div className="relative z-10 flex w-full min-w-0 items-center gap-3">
        <div className="w-14 h-14 rounded-md bg-muted/40 grid place-items-center flex-shrink-0 overflow-hidden">
          <ItemIcon item={item} size="card" />
        </div>
        <span className="flex-1 min-w-0 text-base font-semibold text-foreground leading-tight line-clamp-2 break-words" title={item.name}>{item.name}</span>
        <SourceMark item={item} />
        <span className="contents" onClick={event => event.stopPropagation()}>
          <button type="button" onClick={openBookmark} disabled={!canSaveCollections} aria-disabled={!canSaveCollections}
            aria-label={t("catalog.collections.bookmark")} title={t("catalog.collections.bookmark")}
            aria-pressed={saved}
            className={`-mr-1 grid h-8 w-8 flex-shrink-0 place-items-center rounded-lg hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent ${saved ? "text-sky-500" : "text-muted-foreground"}`}>
            <Bookmark className="h-4 w-4" fill={saved ? "currentColor" : "none"} />
          </button>
        </span>
      </div>
      {item.summary && <p className="relative z-10 w-full text-sm text-muted-foreground line-clamp-2 m-0">{item.summary}</p>}
      <div className="relative z-10 flex w-full flex-wrap items-center gap-1.5 mt-auto pt-2 border-t border-dashed border-border/60 text-[11px] text-muted-foreground">
        <InstalledBadge item={item} />
        {item.category && (
          <span className="max-w-full truncate rounded-full border px-2 py-0.5" style={categoryChipStyle(chipKey(item), isLight)}>
            {categoryText(t, item, titles)}
          </span>
        )}
        {item.kind !== "oci" && item.group === "app" && item.type && (
          <TypeBadge item={item} size="card" />
        )}
        {item.kind === "oci" && <PublisherMark item={item} />}
        {item.kind === "oci" && (
          // A click in its dialog bubbles up to the card, which would open the sheet.
          <span className="contents" onClick={event => event.stopPropagation()}>
            <OciVerifiedMark name={item.name} tested={item.tested} verification={item.verification} />
          </span>
        )}
        {item.architectures.length > 0 && <span className="ml-auto font-mono text-indigo-400">{item.architectures.join(" · ")}</span>}
      </div>
    </div>
  )
}

// Featured applications: a few picked at random each time the tab is opened,
// those with a screenshot first.
function pickFeatured(apps: CatalogItem[], count = 6): CatalogItem[] {
  const shuffled = [...apps]
  for (let n = shuffled.length - 1; n > 0; n--) {
    const k = Math.floor(Math.random() * (n + 1));
    [shuffled[n], shuffled[k]] = [shuffled[k], shuffled[n]]
  }
  return [...shuffled.filter(i => i.shot), ...shuffled.filter(i => !i.shot)].slice(0, count)
}

function Featured({ items, onOpen }: { items: CatalogItem[]; onOpen: (item: CatalogItem) => void }) {
  const t = useT()
  const [i, setI] = useState(0)
  const [paused, setPaused] = useState(false)
  // A screenshot that does not load (its server or a blocker refuses it)
  // leaves the application with its logo instead of an empty window.
  const [broken, setBroken] = useState<Set<string>>(new Set())
  useEffect(() => {
    if (paused || items.length < 2) return
    const timer = setInterval(() => setI(n => (n + 1) % items.length), 7000)
    return () => clearInterval(timer)
  }, [paused, items.length])
  if (!items.length) return null
  const item = items[i % items.length]
  const hue = hueForCategory(item.category)
  const show = (n: number) => setI((n + items.length) % items.length)
  return (
    <section aria-label={t("catalog.featured")} onMouseEnter={() => setPaused(true)} onMouseLeave={() => setPaused(false)}
      className="relative h-[272px] overflow-hidden rounded-2xl border border-border text-white sm:h-[260px]"
      style={{ background: `linear-gradient(120deg, hsl(${hue} 55% 28%), hsl(${hue} 45% 11%) 75%)` }}>
      {/* The application's screenshot, like a window rising from the bottom;
          without one, its logo in large. The shadow follows what it draws:
          a screenshot with its own frame and a transparent margin gets no
          second frame around it. */}
      {item.shot && !broken.has(item.shot) ? (
        <img key={item.shot} src={item.shot} alt="" onError={() => setBroken(b => new Set(b).add(item.shot!))}
          className="absolute right-6 top-8 hidden h-[calc(100%-8px)] w-[46%] rounded-t-lg object-cover object-left-top [filter:drop-shadow(0_18px_28px_rgba(0,0,0,0.45))] md:block" />
      ) : (
        <div className="absolute right-12 top-1/2 hidden h-36 w-36 -translate-y-1/2 place-items-center rounded-3xl border border-white/10 bg-card md:grid">
          <div className="scale-[2.2]"><ItemIcon item={item} size="card" /></div>
        </div>
      )}
      <div className="relative flex h-full flex-col justify-center gap-3 p-6 pb-12 md:max-w-[50%]">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-white/70">{t("catalog.featured")}</span>
          <InstalledBadge item={item} banner />
        </div>
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid h-14 w-14 flex-shrink-0 place-items-center overflow-hidden rounded-xl border border-white/10 bg-card">
            <ItemIcon item={item} size="card" />
          </div>
          <h2 className="m-0 min-w-0 text-2xl font-bold leading-tight line-clamp-2 break-words">{item.name}</h2>
        </div>
        {item.summary && <p className="m-0 max-w-[60ch] text-sm leading-relaxed text-white/80 line-clamp-2">{item.summary}</p>}
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" onClick={() => onOpen(item)}
            className="rounded-lg bg-white px-4 py-2 text-sm font-semibold text-black hover:bg-white/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/70">
            {t("catalog.featuredOpen")}
          </button>
          <span className="text-xs text-white/70">{getCategoryLabel(t, item.category)}</span>
        </div>
      </div>
      {items.length > 1 && (
        <div className="absolute bottom-3 left-6 flex items-center gap-2">
          <button type="button" onClick={() => show(i - 1)} aria-label="‹"
            className="grid h-7 w-7 place-items-center rounded-full bg-black/30 hover:bg-black/50"><ChevronLeft className="h-4 w-4" /></button>
          {items.map((it, n) => (
            <button key={it.key} type="button" onClick={() => setI(n)} aria-label={it.name} aria-current={n === i}
              className={`h-1.5 rounded-full transition-all ${n === i ? "w-5 bg-white" : "w-1.5 bg-white/40 hover:bg-white/70"}`} />
          ))}
          <button type="button" onClick={() => show(i + 1)} aria-label="›"
            className="grid h-7 w-7 place-items-center rounded-full bg-black/30 hover:bg-black/50"><ChevronRight className="h-4 w-4" /></button>
        </div>
      )}
    </section>
  )
}

const Heading = ({ children }: { children: React.ReactNode }) => (
  <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">{children}</h3>
)

function Sheet({ item, saved, queue, canSaveCollections, onBookmark, onClose, onRun, related, onOpenOther }: {
  item: CatalogItem; saved: boolean; queue: InstallQueue | null; canSaveCollections: boolean; onBookmark: () => void; onClose: () => void; onRun: (advanced: boolean) => void
  related: CatalogItem[]; onOpenOther: (item: CatalogItem) => void
}) {
  const t = useT()
  const titles = useContext(SectionTitles)
  const { language } = useI18n()
  const isLight = useIsLightTheme()
  // Installing or running opens a terminal on the host: a session that
  // cannot run the item reads the sheet without those buttons.
  const { capabilities } = useAccess()
  // A session that cannot change its own collections (a read-only Monitor or
  // a read-only token) cannot open the picker from the bookmark.
  const openBookmark = () => { if (!canSaveCollections) return; onBookmark() }
  const [detail, setDetail] = useState<CatalogDetail | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let active = true
    setDetail(null)
    setFailed(false)
    fetchApi<CatalogDetail>(`/api/catalog/items/${item.kind}/${encodeURIComponent(item.id)}?lang=${language}`)
      .then(d => { if (active) setDetail(d) })
      .catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [item, language, attempt])

  const d = detail
  // The detail can already belong to a newer catalog than the card.
  const record = d ?? item
  const r = d?.resources || {}
  const specs: [string, string][] = []
  if (r.cores) specs.push([String(r.cores), t("catalog.sheet.cores")])
  if (r.memory_mb) specs.push([formatMemory(r.memory_mb), t("catalog.sheet.ram")])
  if (r.swap_mb) specs.push([formatMemory(r.swap_mb), t("catalog.sheet.swap")])
  if (r.disk_gb) specs.push([`${r.disk_gb} GB`, t("catalog.sheet.disk")])
  if (r.os) specs.push([r.os, t("catalog.sheet.system")])

  const notes: Note[] = [
    ...(item.type === "addon" ? [{ type: "info" as const, text: t("catalog.sheet.addonNote") }] : []),
    ...(d?.gpu === "nvidia" ? [{ type: "warning" as const, text: t("catalog.sheet.requiresNvidia") }] : []),
    ...(d?.gpu === "optional" ? [{ type: "info" as const, text: t("catalog.sheet.optionalGpu") }] : []),
    ...(d?.notes || []).map(n => typeof n === "string" ? { type: "info" as const, text: n } : n),
    ...(d?.uses_third_party || []).map(m => ({ type: "warning" as const, text: t("catalog.sheet.usesThirdParty", { name: m.name }), link: m.url })),
  ]
  const links: [string, string][] = []
  if (d?.links.website) links.push([t("catalog.sheet.website"), d.links.website])
  if (d?.links.documentation) links.push([t("catalog.sheet.documentation"), d.links.documentation])
  if (d?.links.repository && !/hub\.docker\.com|ghcr\.io/.test(d.links.repository)) links.push([t("catalog.sheet.repository"), d.links.repository])
  if (d?.links.proxmenux) links.push([t("catalog.sheet.proxmenuxDocs"), d.links.proxmenux])
  const host = (url: string) => { try { return new URL(url).hostname.replace(/^www\./, "") } catch { return url } }

  const badges = (
    <>
      <InstalledBadge item={item} onLeave={capabilities.areas.guests ? onClose : undefined} />
      {item.category && (
        <span className="rounded-full border px-2.5 py-0.5 text-xs font-medium" style={categoryChipStyle(chipKey(item), isLight)}>
          {categoryText(t, item, titles)}
        </span>
      )}
      {item.kind === "oci" && (
        <span className="rounded-full border border-blue-500/20 bg-blue-500/10 px-2.5 py-0.5 text-xs font-medium text-blue-400">
          {item.multi ? t("catalog.stack") : t("catalog.oneContainer")}
        </span>
      )}
      {item.kind !== "oci" && item.type && (
        <TypeBadge item={item} size="sheet" />
      )}
      {item.kind === "oci" && d && (
        <span className="rounded-full border border-green-500/30 bg-green-500/10 px-2.5 py-0.5 text-xs font-medium text-green-500">
          {d.unprivileged ? t("catalog.sheet.unprivileged") : t("catalog.sheet.privileged")}
        </span>
      )}
      {item.kind === "cs" && item.updateable && (
        <span className="rounded-full border border-green-500/30 bg-green-500/10 px-2.5 py-0.5 text-xs font-medium text-green-500">{t("catalog.updateable")}</span>
      )}
      {item.architectures.length > 0 && (
        <span className="rounded-full border border-indigo-500/30 bg-indigo-500/10 px-2.5 py-0.5 text-xs font-mono text-indigo-400">{item.architectures.join(" · ")}</span>
      )}
      {item.kind === "oci" && <OciVerifiedMark name={record.name} tested={record.tested} verification={record.verification} size="header" />}
    </>
  )

  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent hideClose className="max-w-5xl w-[calc(100vw-1.5rem)] p-0 gap-0 flex flex-col overflow-hidden h-[88vh] max-h-[calc(100dvh-env(safe-area-inset-top)-env(safe-area-inset-bottom)-24px)]">
        <div className="flex items-start gap-4 px-5 sm:px-6 pt-5 pb-3 sm:pb-4">
          <div className="h-[60px] w-[60px] flex-shrink-0 rounded-xl border border-border bg-muted/40 grid place-items-center overflow-hidden">
            <ItemIcon item={item} size="sheet" />
          </div>
          <div className="flex-1 min-w-0 grid gap-1.5">
            <DialogTitle className="text-xl font-bold leading-tight">{item.name}</DialogTitle>
            {(d?.tagline || ((item.kind !== "pmx" || item.third_party) && item.summary)) && (
              <p className="m-0 text-sm text-muted-foreground line-clamp-2">{d?.tagline || item.summary}</p>
            )}
            {/* Beside the icon on a wide screen; on a phone, in a row of their own below. */}
            <div className="hidden sm:flex flex-wrap gap-1.5">{badges}</div>
          </div>
          <button type="button" onClick={openBookmark} disabled={!canSaveCollections} aria-disabled={!canSaveCollections}
            aria-label={t("catalog.collections.bookmark")} title={t("catalog.collections.bookmark")}
            aria-pressed={saved}
            className={`h-9 w-9 flex-shrink-0 rounded-lg border border-border grid place-items-center hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent ${saved ? "text-sky-500" : ""}`}>
            <Bookmark className="h-4 w-4" fill={saved ? "currentColor" : "none"} />
          </button>
          <button type="button" onClick={onClose} aria-label={t("actions.close")}
            className="h-9 w-9 flex-shrink-0 rounded-lg border border-border grid place-items-center hover:bg-muted">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="flex flex-wrap gap-1.5 px-5 pb-4 sm:hidden">{badges}</div>

        <div className="flex-1 overflow-y-auto pb-6">
          {/* A script that is not in the ProxMenux repository says who
              maintains it: Community Scripts, or any other third party. */}
          {(item.kind === "cs" || item.third_party) && (() => {
            const cs = item.kind === "cs"
            const url = cs ? d?.links.community || "" : item.third_party?.url || ""
            return (
              <div className="mx-5 sm:mx-6 mb-4 flex flex-wrap items-center gap-3 rounded-lg border border-border border-l-4 border-l-orange-400 bg-orange-500/5 px-3 py-2.5">
                {cs ? <img src={CS_LOGO} alt="" className="h-9 w-9 rounded-lg" />
                  : <div className="grid h-9 w-9 flex-shrink-0 place-items-center overflow-hidden rounded-lg bg-muted/40"><ItemIcon item={item} size="card" /></div>}
                <div className="flex-1 min-w-[10rem] grid">
                  <span className="text-xs text-muted-foreground">{t("catalog.sheet.scriptBy")}</span>
                  <strong className="text-base">{cs ? t("catalog.sourceCs") : item.third_party?.name}</strong>
                </div>
                {url && (
                  <span className="text-sm text-muted-foreground">
                    {t("catalog.sheet.moreInfo")}{" "}
                    <a href={url} target="_blank" rel="noopener noreferrer" className="font-semibold text-foreground whitespace-nowrap hover:underline">
                      {cs ? "community-scripts.org" : host(url)} ↗
                    </a>
                  </span>
                )}
              </div>
            )
          })()}

          {d && <Gallery shots={d.screenshots} credits={d.screenshot_credits} name={item.name} />}

          {!d && !failed && (
            <div className="grid place-items-center py-24 text-muted-foreground"><Loader2 className="h-6 w-6 animate-spin" /></div>
          )}
          {failed && (
            <div className="px-6 py-12 text-center text-muted-foreground space-y-3">
              <p>{t("catalog.sheet.loadError")}</p>
              <Button variant="outline" size="sm" onClick={() => setAttempt(n => n + 1)}>{t("actions.retry")}</Button>
            </div>
          )}

          {d && (
            <div className="grid gap-6 px-5 sm:px-6 pt-5 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
              {/* A long URL in a note or a description wraps anywhere, so it
                  never widens this column over the side panel. */}
              <div className="grid gap-6 content-start min-w-0 [&>*]:min-w-0 [overflow-wrap:anywhere]">
                <section>
                  <Heading>{item.group === "tool" ? t("catalog.sheet.whatItDoes") : t("catalog.sheet.whatItIs")}</Heading>
                  <p className="m-0 leading-relaxed max-w-[68ch] whitespace-pre-line">{d.about || item.summary}</p>
                  {d.explained && <p className="mt-3 mb-0 leading-relaxed max-w-[68ch] text-muted-foreground">{d.explained}</p>}
                </section>
                {d.includes && d.includes.length > 0 && (
                  <section>
                    <Heading>{t(d.includes_kind === "applies" ? "catalog.sheet.settingsApplied" : "catalog.sheet.settingsOffered",
                      { count: d.includes.reduce((n, g) => n + g.items.length, 0) })}</Heading>
                    <div className="grid gap-4">
                      {d.includes.map(g => (
                        <div key={g.group || "all"} className="grid gap-1">
                          {g.group && <h4 className="m-0 text-sm font-semibold">{g.group}</h4>}
                          <ul className="m-0 grid gap-1 pl-5 list-disc text-sm marker:text-muted-foreground">
                            {g.items.map(name => <li key={name}>{name}</li>)}
                          </ul>
                        </div>
                      ))}
                    </div>
                  </section>
                )}
                {/* An application of several services installs one LXC for
                    each: which ones, with their image, the main one first. */}
                {d.services && d.services.length > 1 && (
                  <section>
                    <Heading>{t("catalog.sheet.containersCreated", { count: d.services.length })}</Heading>
                    <p className="m-0 mb-3 max-w-[68ch] text-sm leading-relaxed text-muted-foreground">{t("catalog.sheet.containersIntro")}</p>
                    <div className="grid gap-1.5">
                      {d.services.map(service => (
                        <div key={service.name} className="flex min-w-0 items-center gap-3 rounded-md border border-border bg-muted/30 px-3 py-2">
                          <Container className="h-4 w-4 flex-shrink-0 text-cyan-500" />
                          <div className="grid min-w-0 flex-1">
                            <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
                              {service.name}
                              {service.main && (
                                <span className="rounded-full border border-cyan-500/20 bg-cyan-500/10 px-2 py-0 text-[11px] font-medium text-cyan-500">{t("catalog.sheet.mainContainer")}</span>
                              )}
                            </span>
                            {service.image && <code className="truncate font-mono text-xs text-muted-foreground" title={service.image}>{service.image}</code>}
                          </div>
                        </div>
                      ))}
                    </div>
                  </section>
                )}
                {notes.length > 0 && (
                  <section>
                    <Heading>{t("catalog.sheet.notes")}</Heading>
                    <div className="grid gap-2">
                      {notes.map((n, i) => (
                        <div key={i} className={`min-w-0 rounded-md border border-border border-l-[3px] bg-muted/30 px-3 py-2.5 text-sm ${n.type === "warning" ? "border-l-amber-500" : "border-l-cyan-500"}`}>
                          {n.text}
                          {n.link && <>{" "}<a href={n.link} target="_blank" rel="noopener noreferrer" className="whitespace-nowrap underline underline-offset-2 hover:text-foreground">{t("catalog.sheet.thirdPartyLink")} ↗</a></>}
                        </div>
                      ))}
                    </div>
                  </section>
                )}
                {d.default_login && (
                  <section>
                    <Heading>{t("catalog.sheet.defaultLogin")}</Heading>
                    <p className="m-0 font-mono text-sm">
                      {d.default_login.username && <>{t("catalog.sheet.user")}: {d.default_login.username}</>}
                      {d.default_login.username && d.default_login.password && " · "}
                      {d.default_login.password && <>{t("catalog.sheet.password")}: {d.default_login.password}</>}
                    </p>
                  </section>
                )}
              </div>

              <aside className="grid gap-4 content-start rounded-lg border border-border bg-muted/20 p-4 min-w-0">
                {specs.length > 0 && (
                  <section>
                    <Heading>{item.kind === "oci" ? t("catalog.sheet.suggested") : item.kind === "pmx" ? t("catalog.sheet.defaultSettings") : t("catalog.sheet.scriptResources")}</Heading>
                    <div className="grid grid-cols-2 gap-2">
                      {specs.map(([value, label]) => (
                        <div key={label} className="rounded-md border border-border bg-card px-2.5 py-2 grid">
                          <b className="text-base tabular-nums">{value}</b>
                          <span className="text-xs text-muted-foreground">{label}</span>
                        </div>
                      ))}
                    </div>
                  </section>
                )}
                <dl className="grid gap-2.5 m-0 text-sm">
                  {d.menu && (
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.whereInMenu")}</dt>
                      <dd className="m-0">{d.menu}</dd>
                    </div>
                  )}
                  {d.ports.map(p => (
                    <div key={`${p.port}/${p.protocol}`} className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.access")}</dt>
                      <dd className="m-0">{t("catalog.sheet.accessPort", { port: `${p.port}/${p.protocol}` })}</dd>
                    </div>
                  ))}
                  {(d.volumes || []).map(v => (
                    <div key={v.path} className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.storage")}</dt>
                      <dd className="m-0 break-words"><code className="font-mono text-[13px]">{v.path}</code> · {v.choices.includes("host-bind") && v.mode !== "host-bind"
                        ? t("catalog.sheet.volumeOrHost") : v.mode === "host-bind" ? t("catalog.sheet.hostFolder")
                        : t("catalog.sheet.volume", { size: v.size_gb ?? "" })}</dd>
                    </div>
                  ))}
                  {d.releases && d.releases.length > 0 && (
                    <div className="grid gap-1">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.releases")}</dt>
                      <dd className="m-0 flex flex-wrap gap-1.5">
                        {d.releases.map(r => (
                          <span key={r} className="rounded-full border border-border px-2 py-0.5 text-xs text-muted-foreground">{r}</span>
                        ))}
                      </dd>
                    </div>
                  )}
                  {d.suite && (
                    <>
                      <div className="grid gap-1">
                        <dt className="text-xs text-muted-foreground">{t("catalog.sheet.suiteApps")}</dt>
                        <dd className="m-0 flex flex-wrap gap-1.5">
                          {d.suite.applications.map(a => (
                            <span key={a.name} title={a.default ? t("catalog.sheet.byDefault") : undefined}
                              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs ${a.default ? "border-green-500/30 bg-green-500/10 text-green-500" : "border-border text-muted-foreground"}`}>
                              {a.default && <Check className="h-3 w-3" />}{a.name}
                            </span>
                          ))}
                        </dd>
                        <dd className="m-0 text-xs text-muted-foreground">{t("catalog.sheet.suiteDefaults")}</dd>
                      </div>
                      {d.suite.players.length > 0 && (
                        <div className="grid gap-0.5">
                          <dt className="text-xs text-muted-foreground">{t("catalog.sheet.mediaServer")}</dt>
                          <dd className="m-0">{t("catalog.sheet.mediaServerChoice", { players: d.suite.players.join(", ") })}</dd>
                        </div>
                      )}
                    </>
                  )}
                  {item.publisher && (
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.publisher")}</dt>
                      <dd className="m-0"><PublisherMark item={item} /></dd>
                    </div>
                  )}
                  {d.image && !(d.services && d.services.length > 1) && (
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.image")}</dt>
                      <dd className="m-0 break-all"><code className="font-mono text-[13px]">{d.image}</code></dd>
                    </div>
                  )}
                  {d.config_path && (
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.config")}</dt>
                      <dd className="m-0 break-all"><code className="font-mono text-[13px]">{d.config_path}</code></dd>
                    </div>
                  )}
                  {d.links.script && (
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.script")}</dt>
                      <dd className="m-0"><a href={d.links.script} target="_blank" rel="noopener noreferrer" className="hover:underline">{t("catalog.sheet.viewCode")} ↗</a></dd>
                    </div>
                  )}
                  {d.version && (
                    <div className="grid gap-0.5">
                      <dt className="text-xs text-muted-foreground">{t("catalog.sheet.version")}</dt>
                      <dd className="m-0 font-mono text-[13px]">{d.version}</dd>
                    </div>
                  )}
                </dl>

                {canRun(item, capabilities) && <div className="grid gap-2">
                  {item.kind === "oci" ? (
                    <>
                      <OciInstallActions item={d} onRun={onRun} />
                      {queue && <QueueToggle key={d.key} queue={queue} item={d} sheet />}
                    </>
                  ) : (
                    <button type="button" onClick={() => onRun(false)}
                      className="rounded-md bg-green-600 hover:bg-green-700 px-4 py-2.5 text-sm font-semibold text-white">
                      {item.kind === "cs" ? t("catalog.sheet.runScript")
                        : item.kind === "pmx" && item.type === "vm" ? t("catalog.sheet.createVm") : t("catalog.sheet.open")}
                    </button>
                  )}
                </div>}

                {links.length > 0 && (
                  <section>
                    <Heading>{t("catalog.sheet.links")}</Heading>
                    <div className="grid gap-1.5">
                      {links.map(([label, url]) => (
                        <a key={url} href={url} target="_blank" rel="noopener noreferrer"
                          className="flex items-center justify-between gap-2 rounded-md border border-border bg-card px-2.5 py-2 text-sm no-underline text-foreground hover:bg-muted">
                          <span className="flex-shrink-0">{label}</span>
                          <span className="flex min-w-0 items-center gap-1 text-muted-foreground">
                            <span className="truncate" title={url}>{host(url)}</span>
                            <ExternalLink className="h-3.5 w-3.5 flex-shrink-0" />
                          </span>
                        </a>
                      ))}
                    </div>
                  </section>
                )}
              </aside>
            </div>
          )}
          {related.length > 0 && (
            <section className="px-5 sm:px-6 pt-6">
              <Heading>{t("catalog.sheet.alsoAvailable")}</Heading>
              <div className="grid gap-2 sm:grid-cols-2">
                {related.map(other => (
                  <button key={other.key} type="button" onClick={() => onOpenOther(other)}
                    className="flex min-w-0 items-center gap-3 rounded-lg border border-border bg-card p-2.5 text-left hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                    <div className="grid h-10 w-10 flex-shrink-0 place-items-center overflow-hidden rounded-md bg-muted/40">
                      <ItemIcon item={other} size="card" />
                    </div>
                    <div className="grid min-w-0 flex-1 gap-0.5">
                      <span className="truncate font-medium">{other.name}</span>
                      <span className="flex min-w-0 flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
                        <InstalledBadge item={other} />
                        {other.kind === "oci" ? <PublisherMark item={other} />
                          : <span>{other.kind === "cs" ? t("catalog.sourceCs") : "ProxMenux"}{other.type ? ` · ${typeLabel(t, other)}` : ""}</span>}
                      </span>
                    </div>
                    <SourceMark item={other} />
                  </button>
                ))}
              </div>
            </section>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}

// The answer of a collection route as a sentence of the interface: a name
// that is already used, one that is empty, the Saved collection, or anything
// else the backend refused.
function collectionMessage(t: (key: string) => string, error: unknown, fallback: "generic" | "deleteFailed" = "generic") {
  const code = (error as { body?: { error?: string } } | null)?.body?.error
  const key = code === "duplicate_name" ? "catalog.collections.errors.duplicate"
    : code === "empty_name" ? "catalog.collections.errors.empty"
    : code === "name_too_long" ? "catalog.collections.errors.tooLong"
    : code === "too_many_collections" ? "catalog.collections.errors.tooManyCollections"
    : code === "too_many_items" ? "catalog.collections.errors.tooManyItems"
    : code === "default_collection" ? "catalog.collections.errors.default"
    : code === "not_found" ? "catalog.collections.errors.notFound"
    : `catalog.collections.errors.${fallback}`
  return t(key)
}

// A failed mutation is ambiguous when the request may have reached the server
// even though its answer was lost: a network or timeout error carries no
// status, and a 5xx may have committed the change. A 4xx such as 400 or 409
// is a deterministic refusal, so the local state is still trustworthy.
function isAmbiguousCollectionFailure(error: unknown) {
  const status = (error as { status?: unknown } | null)?.status
  return typeof status !== "number" || status >= 500
}

// The collections an application is in, and the field that creates another
// one with it. The bookmark always opens this: it never adds the application
// straight away, so there is only one way to save it.
function CollectionPicker({ item, collections, queue, loaded, canEdit, busy, error, loadError, onRetryLoad, onToggle, onCreate, onClose }: {
  item: CatalogItem; collections: Collection[]; queue: InstallQueue | null; loaded: boolean; canEdit: boolean; busy: boolean; error: string; loadError: boolean
  onRetryLoad: () => void; onToggle: (id: number, present: boolean) => void; onCreate: (name: string) => void; onClose: () => void
}) {
  const t = useT()
  const [name, setName] = useState("")
  const selected = collections.some(collection => collection.item_keys.includes(item.key))
    || !!queue?.entries.some(row => row.item_key === item.key)
  const submit = (event: React.FormEvent) => {
    event.preventDefault()
    if (busy) return
    const trimmed = name.trim()
    if (trimmed) {
      // Keeps the name if the mutation fails or needs reconciliation.
      onCreate(trimmed)
    } else if (selected) {
      onClose()
    }
  }
  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="sm:max-w-[520px] bg-accent [&_input]:bg-background [&_[role=combobox]]:bg-background">
        <DialogHeader>
          <DialogTitle>{t("catalog.collections.pickerTitle")}</DialogTitle>
        </DialogHeader>
        <form onSubmit={submit}>
          <div className="grid gap-3 py-2">
            <p className="m-0 truncate text-sm text-muted-foreground" title={item.name}>{item.name}</p>
            <div className="grid max-h-[min(50vh,20rem)] gap-1.5 overflow-y-auto">
              {!loaded && !loadError && (
                <p role="status" className="m-0 flex items-center gap-2 text-sm text-muted-foreground">
                  <Loader2 className="h-4 w-4 animate-spin" />{t("catalog.collections.loading")}
                </p>
              )}
              {loadError && (
                <div role="alert" className="grid gap-2 text-xs text-red-400">
                  <p className="m-0">{t("catalog.collections.loadError")}</p>
                  <Button type="button" variant="outline" size="sm" onClick={onRetryLoad} disabled={busy}>{t("actions.retry")}</Button>
                </div>
              )}
              {queue && item.kind === "oci" && <QueueToggle key={item.key} queue={queue} item={item} />}
              {collections.map(collection => {
                const checked = collection.item_keys.includes(item.key)
                return (
                  <button key={collection.id} type="button" role="checkbox" aria-checked={checked}
                    disabled={!canEdit || busy} onClick={() => onToggle(collection.id, !checked)}
                    className="flex min-w-0 items-center gap-3 rounded-lg border border-border bg-background px-3 py-2 text-left hover:bg-muted disabled:opacity-60">
                    <span className={`grid h-4 w-4 flex-shrink-0 place-items-center rounded border ${checked ? "border-sky-500 bg-sky-500 text-white" : "border-border"}`}>
                      {checked && <Check className="h-3 w-3" />}
                    </span>
                    <span className="min-w-0 flex-1 truncate text-sm">
                      {collection.is_default ? t("catalog.collections.saved") : collection.name}
                    </span>
                    <span className="text-xs tabular-nums text-muted-foreground">{collection.item_keys.length}</span>
                  </button>
                )
              })}
            </div>
            {canEdit && (
              <div className="grid gap-1.5">
                <Label htmlFor="collection-picker-name" className="text-xs uppercase tracking-wider text-muted-foreground">{t("catalog.collections.newName")}</Label>
                <Input id="collection-picker-name" autoFocus value={name} onChange={event => setName(event.target.value)} maxLength={64}
                  placeholder={t("catalog.collections.newName")} className="text-sm" />
              </div>
            )}
            {error && <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded px-3 py-2">{error}</div>}
          </div>
          <DialogFooter className="gap-2 sm:justify-between">
            <div />
            <div className="flex gap-2">
              <Button type="button" variant="outline" className={cancelButtonClass} onClick={onClose} disabled={busy}>{t("actions.cancel")}</Button>
              {canEdit && <Button type="submit" disabled={(!name.trim() && !selected) || busy} className="bg-blue-500 hover:bg-blue-600 !text-white">{t("catalog.collections.save")}</Button>}
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

// The name of a new collection, from the row beside the others, or a new name
// for one of the user's own. Saved is not one of them: it keeps its name.
function CollectionNameDialog({ title, initial, submitLabel, busy, error, onSubmit, onClose }: {
  title: string; initial: string; submitLabel: string; busy: boolean; error: string
  onSubmit: (name: string) => void; onClose: () => void
}) {
  const t = useT()
  const [name, setName] = useState(initial)
  const submit = (event: React.FormEvent) => {
    event.preventDefault()
    const trimmed = name.trim()
    if (!trimmed || busy) return
    onSubmit(trimmed)
  }
  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="sm:max-w-[520px] bg-accent [&_input]:bg-background [&_[role=combobox]]:bg-background">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
        </DialogHeader>
        <form onSubmit={submit}>
          <div className="grid gap-3 py-2">
            <div className="grid gap-1.5">
              <Label htmlFor="collection-name-dialog" className="text-xs uppercase tracking-wider text-muted-foreground">{t("catalog.collections.newName")}</Label>
              <Input id="collection-name-dialog" autoFocus value={name} onChange={event => setName(event.target.value)} maxLength={64}
                placeholder={t("catalog.collections.newName")} className="text-sm" />
            </div>
            {error && <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded px-3 py-2">{error}</div>}
          </div>
          <DialogFooter className="gap-2 sm:justify-between">
            <div />
            <div className="flex gap-2">
              <Button type="button" variant="outline" className={cancelButtonClass} onClick={onClose} disabled={busy}>{t("actions.cancel")}</Button>
              <Button type="submit" disabled={!name.trim() || busy} className="bg-blue-500 hover:bg-blue-600 !text-white">{submitLabel}</Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

function NewCollectionTile({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick}
      className="flex h-full w-full items-center gap-3.5 rounded-xl border border-dashed border-border bg-card p-3.5 text-left transition-colors hover:bg-white/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
      <span className="grid h-12 w-12 flex-shrink-0 place-items-center rounded-[13px] border border-border text-muted-foreground">
        <Plus className="h-7 w-7" />
      </span>
      <b className="truncate font-semibold">{label}</b>
    </button>
  )
}

function Tile({ icon, label, hint, onClick, disabled, className = "", size = "md" }: {
  icon: string; label: string; hint?: React.ReactNode; onClick?: () => void; disabled?: boolean
  className?: string; size?: "sm" | "md"
}) {
  return (
    <button type="button" onClick={onClick} disabled={disabled}
      className={`flex w-full min-w-0 items-center gap-3.5 rounded-xl border border-border bg-card p-3.5 text-left hover:bg-white/5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-55 disabled:hover:bg-card ${className}`}>
      <CategoryTile category={icon} size={size} />
      <span className="grid min-w-0">
        <b className="font-semibold max-sm:line-clamp-2 max-sm:break-words sm:truncate">{label}</b>
        {hint && <span className="flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground">{hint}</span>}
      </span>
    </button>
  )
}

export function CatalogTab() {
  const t = useT()
  const { language } = useI18n()
  const [items, setItems] = useState<CatalogItem[] | null>(itemsCache.get(language)?.items || null)
  const [sections, setSections] = useState<Section[]>(itemsCache.get(language)?.sections || [])
  // How many days an OCI application counts as new; none with an older engine.
  const [newDays, setNewDays] = useState(itemsCache.get(language)?.newDays || 0)
  const [updatedAt, setUpdatedAt] = useState(itemsCache.get(language)?.updatedAt || "")
  const [refreshing, setRefreshing] = useState(false)
  const [refreshFailed, setRefreshFailed] = useState(false)
  const [manualFailed, setManualFailed] = useState(false)
  const [refreshable, setRefreshable] = useState(Boolean(itemsCache.get(language)?.refreshable))
  const waitingManual = useRef(false)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [query, setQuery] = useState("")
  const [view, setView] = useState<View | null>(null)
  const [open, setOpen] = useState<CatalogItem | null>(null)
  const [run, setRun] = useState<{ item: CatalogItem; advanced: boolean; batch?: string; queueIds?: number[] } | null>(null)
  const [lxcWizard, setLxcWizard] = useState(false)
  const [vmWizard, setVmWizard] = useState<"image" | "template" | null>(null)
  const [pluginCount, setPluginCount] = useState(0)
  const [repositoriesOpen, setRepositoriesOpen] = useState(false)
  // Repositories of other developers, once the Monitor accepts them.
  const [addedRepositories, setAddedRepositories] = useState<number | null>(null)
  const [pluginsVersion, setPluginsVersion] = useState(0)
  const { capabilities } = useAccess()
  const [settings, setSettings] = useState<Settings>(DEFAULT_SETTINGS)
  const [showSettings, setShowSettings] = useState(false)
  const settingsRef = useRef<HTMLDivElement>(null)
  // The collections of the session: Saved comes with them from the server,
  // and the bookmark of every card and sheet shows them.
  // The list may contain mutations confirmed before the first read;
  // collectionsLoaded distinguishes that initial load from a confirmed empty
  // list.
  const [collections, setCollections] = useState<Collection[]>([])
  const [collectionsLoaded, setCollectionsLoaded] = useState(false)
  const [collectionsLoadError, setCollectionsLoadError] = useState(false)
  const collectionsRevision = useRef(0)
  const collectionsLoad = useRef(0)
  const collectionsActive = useRef(true)
  const [picker, setPicker] = useState<CatalogItem | null>(null)
  const [nameDialog, setNameDialog] = useState<{ mode: "create" } | { mode: "rename"; collection: Collection } | null>(null)
  const [collectionBusy, setCollectionBusy] = useState(false)
  const [collectionError, setCollectionError] = useState("")
  const [removeTarget, setRemoveTarget] = useState<Collection | null>(null)
  const [removeBusy, setRemoveBusy] = useState(false)
  const [removeError, setRemoveError] = useState("")
  // The server decides whether this session may change its own state with
  // the rule of permissions.py: observers signed in and an open Monitor can
  // manage their collections, while a read_only scope can only read them.
  const canSaveCollections = capabilities.self
  const queue = useInstallLater(
    capabilities.execute && canSaveCollections && !!items?.some(item => item.kind === "oci"),
    view?.type === "later" && !query.trim(), run?.item.kind === "oci",
  )

  const history = useQueueHistory(!!queue, view?.type === "later", !!run?.batch)

  // A menu option that is itself a menu opens at once, as in the console; the
  // LXC wizard opens the Monitor's own. Without the rights to run either,
  // its sheet still describes it.
  function openItem(item: CatalogItem) {
    if (item.kind === "oci") setOpen(item)
    else if (item.opens === "plain-lxc" && capabilities.admin) setLxcWizard(true)
    else if (item.opens === "cloud-vm" && capabilities.admin) setVmWizard("image")
    else if (item.opens === "cloud-vm-template" && capabilities.admin) setVmWizard("template")
    else if (item.opens === "terminal" && canRun(item, capabilities)) setRun({ item, advanced: false })
    else setOpen(item)
  }

  useEffect(() => { setSettings(readSettings()) }, [])
  const updateSettings = (next: Settings) => { setSettings(next); writeSettings(next) }

  useEffect(() => {
    const show = (list: CatalogList) => {
      setItems(list.items)
      setSections(list.sections)
      setNewDays(list.newDays || 0)
      setUpdatedAt(list.updatedAt || "")
      setRefreshable(Boolean(list.refreshable))
      setFailed(false)
      // Re-read an open recipe on replacement, including a cached language
      // change. A removed recipe must not stay available to install.
      setOpen(current => current?.kind === "oci" ? list.items.find(item => item.key === current.key) ?? null : current)
    }
    const cached = itemsCache.get(language)
    if (cached) show(cached)
    else { setItems(null); setFailed(false) }
    let active = true
    const timers: ReturnType<typeof setTimeout>[] = []
    let refreshTimer: ReturnType<typeof setTimeout> | undefined
    let requested = 0, applied = 0
    const followManual = () => {
      if (refreshTimer) return
      refreshTimer = setTimeout(() => { refreshTimer = undefined; if (active) void load(true, false) }, 3000)
    }
    const load = (quiet: boolean, followRefresh = true) => {
      const request = ++requested
      // A quiet check names the catalog already shown, so an unchanged one
      // answers in a few bytes instead of the whole list.
      const known = quiet ? itemsCache.get(language)?.catalog : undefined
      const query = known ? `&known=${encodeURIComponent(known)}` : ""
      return fetchApi<{ items?: CatalogItem[]; sections?: Section[]; catalog?: string; new_days?: number; updated_at?: string; refreshing?: boolean; refresh_failed?: boolean; refreshable?: boolean; unchanged?: boolean }>(`/api/catalog/items?lang=${language}${query}`)
        .then(data => {
          if (!active) return
          // A background refresh keeps its bounded pair of checks. A manual
          // refresh follows the worker more closely until it has finished.
          if (followRefresh && data.refreshing && !timers.length && !waitingManual.current) {
            timers.push(setTimeout(() => load(true, false), 45000))
            timers.push(setTimeout(() => {
              timers.length = 0
              return load(true, false)
            }, 120000))
          }
          if (request < applied) return
          if (typeof data.updated_at === "string") setUpdatedAt(data.updated_at)
          if (typeof data.refresh_failed === "boolean") {
            setRefreshFailed(data.refreshing === true ? false : data.refresh_failed)
          }
          // Only a refresh asked for here holds the button and can report an
          // error: a background one must not get in the way.
          if (waitingManual.current) {
            if (data.refreshing) followManual()
            else {
              waitingManual.current = false
              setRefreshing(false)
              setManualFailed(data.refresh_failed === true)
            }
          }
          const previous = itemsCache.get(language)
          if (data.unchanged) {
            if (known && known === previous?.catalog) applied = request
            return
          }
          applied = request
          followIconThemes(data.catalog)
          // PBS has no catalog revision. A quiet reply can be its first list.
          if (quiet && previous && previous.catalog === data.catalog) return
          const loaded = {
            items: data.items || [], sections: data.sections || [], catalog: data.catalog,
            newDays: data.new_days || 0, updatedAt: data.updated_at || "", refreshable: data.refreshable === true,
          }
          itemsCache.set(language, loaded)
          show(loaded)
        })
        .catch(() => {
          if (!active) return
          if (!quiet && request > applied) setFailed(true)
          // One lost answer must not leave the refresh button waiting.
          if (waitingManual.current) followManual()
        })
    }
    // Shown at once from memory, the list is still checked quietly: the
    // catalog may have been refreshed from the OCI menu since it was loaded.
    void load(Boolean(cached))
    const onVisible = () => { if (document.visibilityState === "visible") void load(true) }
    document.addEventListener("visibilitychange", onVisible)
    return () => {
      active = false
      timers.forEach(clearTimeout)
      if (refreshTimer) clearTimeout(refreshTimer)
      document.removeEventListener("visibilitychange", onVisible)
    }
  }, [language, attempt])

  async function requestRefresh() {
    if (!capabilities.execute || refreshing) return
    setManualFailed(false)
    setRefreshing(true)
    try {
      const result = await fetchApi<{ started?: boolean; refreshing?: boolean }>("/api/catalog/refresh", { method: "POST" })
      if (!result.started && !result.refreshing) {
        setRefreshing(false)
        setManualFailed(true)
        return
      }
    } catch {
      setRefreshing(false)
      setManualFailed(true)
      return
    }
    waitingManual.current = true
    setAttempt(n => n + 1)
  }

  // The collections of the session, loaded once from the server and updated
  // from the answer of every mutation, so they follow the account across
  // browsers and restarts without asking for the whole list after each change.
  useEffect(() => {
    collectionsActive.current = true
    void reloadCollections()
    return () => {
      collectionsActive.current = false
      collectionsLoad.current += 1
    }
  }, [])

  // Each read carries a ticket and the revision of confirmed mutations.
  // A stale response is repeated, but an error never clears the last confirmed
  // state; only a successful read marks the list as loaded.
  async function reloadCollections(): Promise<Collection[] | null> {
    collectionsLoad.current += 1
    const request = collectionsLoad.current
    const revision = collectionsRevision.current
    try {
      const data = await fetchApi<{ collections?: Collection[] }>("/api/catalog/collections")
      if (!collectionsActive.current || request !== collectionsLoad.current) return null
      if (revision !== collectionsRevision.current) {
        return await reloadCollections()
      }
      const next = sortCollections(data.collections || [])
      setCollections(next)
      setCollectionsLoaded(true)
      setCollectionsLoadError(false)
      // A collection deleted on the server closes the views that reference it.
      setView(current => current?.type === "collection" && !next.some(collection => collection.id === current.id) ? null : current)
      setRemoveTarget(current => current && !next.some(collection => collection.id === current.id) ? null : current)
      return next
    } catch {
      if (!collectionsActive.current || request !== collectionsLoad.current) return null
      if (revision !== collectionsRevision.current) {
        return await reloadCollections()
      }
      setCollectionsLoadError(true)
      return null
    }
  }

  // An application is saved when it is in at least one collection; the
  // bookmark is filled then, and the picker says in which ones.
  const savedKeys = useMemo(() => new Set([
    ...collections.flatMap(collection => collection.item_keys), ...(queue?.entries.map(row => row.item_key) ?? []),
  ]), [collections, queue?.entries])

  function collectionFailed(error: unknown) {
    setCollectionError(collectionMessage(t, error))
  }

  // Marking replaces the collection; if its response is lost, the error is
  // only hidden when the read confirms the change.
  async function toggleCollection(collectionId: number, present: boolean) {
    if (!canSaveCollections || !picker || collectionBusy) return
    const itemKey = picker.key
    setCollectionBusy(true)
    setCollectionError("")
    try {
      const updated = await fetchApi<{ collection: Collection }>(`/api/catalog/collections/${collectionId}/items`, {
        method: "PUT", body: JSON.stringify({ item_key: itemKey, present }),
      })
      collectionsRevision.current += 1
      setCollections(current => updateCollection(current, updated.collection))
    } catch (error) {
      if (!isAmbiguousCollectionFailure(error)) {
        collectionFailed(error)
        return
      }
      collectionsRevision.current += 1
      const next = await reloadCollections()
      const stored = next?.find(collection => collection.id === collectionId)
      if (next && stored && stored.item_keys.includes(itemKey) === present) setCollectionError("")
      else collectionFailed(error)
    } finally {
      setCollectionBusy(false)
    }
  }

  // Creating from the picker also saves the application in the same transaction.
  // After an ambiguous response, a new collection with that name and application
  // confirms the operation: the picker closes without inviting another POST.
  async function createCollectionFromPicker(name: string) {
    if (!canSaveCollections || !picker || collectionBusy) return
    const itemKey = picker.key
    const knownIds = new Set(collections.map(collection => collection.id))
    setCollectionBusy(true)
    setCollectionError("")
    try {
      const created = await fetchApi<{ collection: Collection }>("/api/catalog/collections", {
        method: "POST", body: JSON.stringify({ name, item_key: itemKey }),
      })
      collectionsRevision.current += 1
      setCollections(current => addCollection(current, created.collection))
      setPicker(null)
    } catch (error) {
      if (!isAmbiguousCollectionFailure(error)) {
        collectionFailed(error)
        return
      }
      collectionsRevision.current += 1
      const next = await reloadCollections()
      const stored = next?.find(collection => !knownIds.has(collection.id)
        && sameCollectionName(collection.name, name) && collection.item_keys.includes(itemKey))
      if (next && stored) {
        setCollectionError("")
        setPicker(null)
      } else collectionFailed(error)
    } finally {
      setCollectionBusy(false)
    }
  }

  // The row creates an empty collection and the view renames its own. The
  // dialog keeps the name until the response or reconciliation confirms it.
  async function submitCollectionName(name: string) {
    if (!canSaveCollections || !nameDialog || collectionBusy) return
    const dialog = nameDialog
    const knownIds = new Set(collections.map(collection => collection.id))
    setCollectionBusy(true)
    setCollectionError("")
    try {
      if (dialog.mode === "create") {
        const created = await fetchApi<{ collection: Collection }>("/api/catalog/collections", {
          method: "POST", body: JSON.stringify({ name }),
        })
        collectionsRevision.current += 1
        setCollections(current => addCollection(current, created.collection))
        setView({ type: "collection", id: created.collection.id })
      } else {
        const renamed = await fetchApi<{ collection: Collection }>(`/api/catalog/collections/${dialog.collection.id}`, {
          method: "PATCH", body: JSON.stringify({ name }),
        })
        collectionsRevision.current += 1
        setCollections(current => updateCollection(current, renamed.collection))
      }
      setNameDialog(null)
    } catch (error) {
      if (!isAmbiguousCollectionFailure(error)) {
        collectionFailed(error)
        return
      }
      collectionsRevision.current += 1
      const next = await reloadCollections()
      if (!next) {
        collectionFailed(error)
        return
      }
      if (dialog.mode === "create") {
        const stored = next.find(collection => !knownIds.has(collection.id) && sameCollectionName(collection.name, name))
        if (stored) {
          setCollectionError("")
          setView({ type: "collection", id: stored.id })
          setNameDialog(null)
        } else collectionFailed(error)
      } else {
        const stored = next.find(collection => collection.id === dialog.collection.id)
        if (stored && sameCollectionName(stored.name, name)) {
          setCollectionError("")
          setNameDialog(null)
        } else if (!stored) {
          // Its absence does not confirm the PATCH: it may be due to a concurrent deletion.
          setCollectionError(t("catalog.collections.errors.notFound"))
        } else collectionFailed(error)
      }
    } finally {
      setCollectionBusy(false)
    }
  }

  async function confirmRemoveCollection() {
    if (!canSaveCollections || !removeTarget || removeBusy) return
    const targetId = removeTarget.id
    setRemoveBusy(true)
    setRemoveError("")
    try {
      const removed = await fetchApi<{ success: boolean; id: number }>(`/api/catalog/collections/${targetId}`, { method: "DELETE" })
      collectionsRevision.current += 1
      setCollections(current => removeCollection(current, removed.id))
      if (view?.type === "collection" && view.id === removed.id) setView(null)
      setRemoveTarget(null)
    } catch (error) {
      if (!isAmbiguousCollectionFailure(error)) {
        setRemoveError(collectionMessage(t, error, "deleteFailed"))
        return
      }
      collectionsRevision.current += 1
      const next = await reloadCollections()
      if (next && !next.some(collection => collection.id === targetId)) {
        // Confirmed absence closes the dialog; the DELETE must not be repeated.
        setRemoveError("")
        setRemoveTarget(null)
      } else setRemoveError(collectionMessage(t, error, "deleteFailed"))
    } finally {
      setRemoveBusy(false)
    }
  }

  // How many plugin repositories were added, for the Catalog settings.
  useEffect(() => {
    if (!showSettings || !capabilities.admin) return
    fetchApi<{ repositories?: { official: boolean }[]; third_party?: boolean }>("/api/plugins/repositories")
      .then(data => setAddedRepositories(data.third_party ? (data.repositories || []).filter(r => !r.official).length : null))
      .catch(() => setAddedRepositories(null))
  }, [showSettings, capabilities.admin, pluginsVersion])

  useEffect(() => {
    if (!showSettings) return
    const close = (e: MouseEvent) => { if (!settingsRef.current?.contains(e.target as Node)) setShowSettings(false) }
    document.addEventListener("mousedown", close)
    return () => document.removeEventListener("mousedown", close)
  }, [showSettings])

  const visible = useMemo(() => (items || []).filter(i => settings.includeCs || i.kind !== "cs"), [items, settings.includeCs])
  const apps = useMemo(() => visible.filter(i => i.group === "app"), [visible])
  const featured = useMemo(() => pickFeatured(apps), [apps])
  // The applications that are the same one from another source.
  const sameApp = useMemo(() => {
    const groups = new Map<string, CatalogItem[]>()
    for (const item of apps) groups.set(sameKey(item), [...(groups.get(sameKey(item)) || []), item])
    for (const list of groups.values()) list.sort((a, b) => SOURCE_ORDER[a.kind] - SOURCE_ORDER[b.kind] || publisherRank(a) - publisherRank(b))
    return groups
  }, [apps])

  const categories = useMemo(() => {
    const counts = new Map<string, number>()
    for (const item of apps) counts.set(item.category, (counts.get(item.category) || 0) + 1)
    return [...counts.entries()].sort((a, b) => b[1] - a[1]).map(([name]) => name)
  }, [apps])

  const q = fold(query.trim())
  const results = useMemo(() => {
    if (!q) return null
    // Who publishes an OCI image is searched too: "linuxserver" or "lsio"
    // finds the LinuxServer.io images, "official" the project's own.
    const publisherTerms = (item: CatalogItem) => !item.publisher ? ""
      : item.publisher.kind === "official" ? `official ${t("catalog.publisherOfficial")}`
      : item.publisher.kind === "linuxserver" ? `${item.publisher.name} lsio` : item.publisher.name
    const found = visible
      .map(item => item.publisher ? { ...item, terms: `${item.terms || ""} ${publisherTerms(item)}` } : item)
      .map(item => [item, rank(item, q, settings.broadSearch)] as const)
      .filter(([, r]) => r >= 0)
    // When what is typed is the name of an application as it is written
    // (the first word of its name, such as "arch" for Arch Linux), the items
    // that only have a longer word starting with it are left out: ArchiveBox
    // is not Arch. While a name is still being typed ("next" of Nextcloud),
    // every item that starts with it stays.
    const typed = fold(q).split(/[^a-z0-9]+/).filter(Boolean)[0] || ""
    const named = found.some(([item]) => fold(item.name).split(/[^a-z0-9]+/).filter(Boolean)[0] === typed)
    const whole = named ? found.filter(([item]) => matchesWhole(item, q, settings.broadSearch)) : []
    const ranked = (whole.length ? whole : found)
      .sort((a, b) => SOURCE_ORDER[a[0].kind] - SOURCE_ORDER[b[0].kind] || a[1] - b[1] || a[0].name.localeCompare(b[0].name)
        || publisherRank(a[0]) - publisherRank(b[0]))
      .map(([item]) => item)
    return {
      apps: ranked.filter(i => i.group === "app"),
      tools: ranked.filter(i => i.group === "tool"),
    }
  }, [visible, q, settings.broadSearch, t])

  // A section of the main menu lists what its menu lists, in its order, and
  // then the Community Scripts scripts that menu offers; a section of
  // Community Scripts, its scripts by name.
  const shownSections = useMemo(() => sections.filter(section =>
    visible.some(i => i.group === "tool" && i.section === section.key)), [sections, visible])
  const titles = useMemo(() => new Map(sections.map(section =>
    [section.key, section.kind === "cs" ? getCategoryLabel(t, section.title) : section.title] as [string, string])), [sections, t])

  // The OCI applications new in the last days, newest first, by the day the
  // engine gives each one; each one leaves the list once its days are over.
  const newApps = useMemo(() => {
    if (!newDays) return []
    const since = new Date(Date.now() - newDays * 86400000).toISOString().slice(0, 10)
    return apps.filter(i => i.added && i.added > since)
      .sort((a, b) => (b.added || "").localeCompare(a.added || "") || a.name.localeCompare(b.name))
  }, [apps, newDays])

  const listed = useMemo(() => {
    if (!view || view.type === "section" || view.type === "plugins" || view.type === "later") return []
    if (view.type === "new") return newApps
    if (view.type === "collection") {
      const collection = collections.find(c => c.id === view.id)
      if (!collection) return []
      // In the order they were saved. An application the catalog no longer
      // offers stays in the collection, hidden until it comes back.
      return visibleCollectionItems(collection, visible)
    }
    const list = view.type === "category" ? apps.filter(i => i.category === view.name) : apps
    return [...list].sort((a, b) => a.name.localeCompare(b.name) || publisherRank(a) - publisherRank(b))
  }, [view, apps, newApps, visible, collections])

  const sectionView = useMemo(() => {
    if (view?.type !== "section") return null
    const section = sections.find(s => s.key === view.key)
    if (!section) return { own: [], external: [] }
    const listed = visible.filter(i => i.section === section.key && (section.kind === "cs" ? i.group === "tool" : !!i.browse))
      .sort((a, b) => section.kind === "cs" ? a.name.localeCompare(b.name) : (a.order ?? 0) - (b.order ?? 0))
    const byKey = new Map(visible.map(i => [i.key, i]))
    // Below its own options, the third-party scripts the menu lists apart, in
    // its order.
    const own = listed.filter(i => !i.apart)
    const external = section.external.map(key => byKey.get(key)).filter((i): i is CatalogItem => !!i)
    return { own, external }
  }, [view, sections, visible])


  const openCollectionPicker = (item: CatalogItem) => {
    if (!canSaveCollections) return
    setCollectionError("")
    setPicker(item)
  }

  const grid = (list: CatalogItem[]) => (
    <div className="grid gap-3 grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
      {list.map(item => <ItemCard key={item.key} item={item} saved={savedKeys.has(item.key)}
        canSaveCollections={canSaveCollections} onOpen={() => openItem(item)}
        onBookmark={() => openCollectionPicker(item)} />)}
    </div>
  )

  // The collection a view shows, if it is one and it is still there.
  const activeCollection = view?.type === "collection" ? collections.find(c => c.id === view.id) || null : null
  const collectionName = (collection: Collection) => collection.is_default ? t("catalog.collections.saved") : collection.name
  const viewTitle = !view ? "" : view.type === "category" ? getCategoryLabel(t, view.name)
    : view.type === "all" ? t("catalog.allApps")
    : view.type === "new" ? t("catalog.newApps", { days: newDays })
    : view.type === "plugins" ? t("catalog.plugins")
    : view.type === "later" ? t("catalog.later.title")
    : view.type === "collection" ? (activeCollection ? collectionName(activeCollection) : "")
    : titles.get(view.key) || ""
  const viewIcon = !view ? "" : view.type === "category" ? view.name : view.type === "all" ? "__all"
    : view.type === "later" ? "__later"
    : view.type === "new" ? "__new" : view.type === "plugins" ? "__plugins"
    : view.type === "collection" ? (activeCollection?.is_default ? "__saved" : "__collection")
    : `__section_${view.key}`
  const viewCount = view?.type === "plugins" ? pluginCount
    : view?.type === "later" ? queue?.entries.length ?? 0
    : sectionView ? sectionView.own.length + sectionView.external.length : listed.length
  const updatedLabel = formatUpdatedAt(language, updatedAt)
  const updatedShort = formatUpdatedShort(updatedAt)
  const updatedPillText = updatedShort ? t("catalog.updatedAt", { date: updatedShort }) : t("catalog.neverUpdated")
  const updatedPillClass = `inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${
    refreshFailed ? "border-red-500/30 bg-red-500/10 text-red-500"
      : updatedShort ? "border-green-500/30 bg-green-500/10 text-green-500"
      : "border-border text-muted-foreground"
  }`
  const refreshTooltip = refreshing ? t("catalog.refreshing")
    : refreshFailed ? (updatedLabel
      ? `${t("catalog.lastUpdated", { date: updatedLabel })} · ${t("catalog.refreshFailedShort")}`
      : t("catalog.refreshFailedShort"))
    : updatedLabel ? t("catalog.lastUpdated", { date: updatedLabel })
    : t("catalog.neverUpdated")

  // PBS only lists scripts. Closing the OCI terminal enables a fresh check,
  // including when installation failed or was cancelled.
  const installedOci = useInstalledOci(
    capabilities.execute && run?.item.kind !== "oci" ? items : null,
    language, open?.kind === "oci" ? open.id : undefined,
  )
  return (
    <InstalledOciContext.Provider value={installedOci}>
    <SectionTitles.Provider value={titles}>
    <div className="grid gap-6">
      <div className="relative flex gap-2" ref={settingsRef}>
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-4 top-1/2 h-5 w-5 -translate-y-1/2 text-muted-foreground" />
          <input
            type="search"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder={t("catalog.searchPlaceholder")}
            aria-label={t("catalog.searchPlaceholder")}
            className="w-full rounded-xl border border-border bg-card py-3.5 pl-12 pr-4 text-base outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
        </div>
        {refreshable && <div className="group relative flex-shrink-0">
          <button type="button" onClick={() => { void requestRefresh() }} disabled={refreshing}
            aria-disabled={!capabilities.execute} aria-label={refreshing ? refreshTooltip : `${t("catalog.refreshCatalog")}. ${refreshTooltip}`}
            className={`h-[54px] w-[54px] flex-shrink-0 rounded-xl border border-border grid place-items-center bg-card hover:bg-muted ${refreshing ? "cursor-wait" : ""} ${!capabilities.execute ? "cursor-not-allowed opacity-60 hover:bg-card" : ""}`}>
            <RefreshCw className={`h-5 w-5 ${refreshing ? "animate-spin" : ""}`} />
          </button>
          <span role="tooltip"
            className="pointer-events-none absolute right-0 top-[62px] z-30 hidden w-max max-w-[min(20rem,calc(100vw-7rem))] rounded-lg border border-border bg-card px-3 py-2 text-xs text-foreground shadow-lg group-hover:block group-focus-within:block">
            {refreshTooltip}
          </span>
        </div>}
        <button type="button" onClick={() => setShowSettings(s => !s)} aria-expanded={showSettings} aria-label={t("catalog.settings")} title={t("catalog.settings")}
          className={`h-[54px] w-[54px] flex-shrink-0 rounded-xl border border-border grid place-items-center hover:bg-muted ${showSettings ? "bg-muted" : "bg-card"}`}>
          <Settings2 className="h-5 w-5" />
        </button>
        {showSettings && (
          <div className="absolute right-0 top-[62px] z-20 w-[min(26rem,100%)] rounded-xl border border-border bg-card p-4 shadow-lg grid gap-4">
            <h2 className="m-0 text-base font-semibold">{t("catalog.settings")}</h2>
            <div className="flex items-start justify-between gap-4">
              <div className="grid gap-0.5">
                <span className="font-medium">{t("catalog.settingsIncludeCs")}</span>
                <span className="text-sm text-muted-foreground">{t("catalog.settingsIncludeCsHint")}</span>
              </div>
              <Switch checked={settings.includeCs} onCheckedChange={v => updateSettings({ ...settings, includeCs: v })}
                className="data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border" />
            </div>
            <div className="flex items-start justify-between gap-4">
              <div className="grid gap-0.5">
                <span className="font-medium">{t("catalog.settingsBroad")}</span>
                <span className="text-sm text-muted-foreground">{t("catalog.settingsBroadHint")}</span>
              </div>
              <Switch checked={settings.broadSearch} onCheckedChange={v => updateSettings({ ...settings, broadSearch: v })}
                className="data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border" />
            </div>
            {capabilities.admin && addedRepositories !== null && (
              <div className="flex items-start justify-between gap-4">
                <div className="grid gap-0.5">
                  <span className="font-medium">{t("plugins.repositories.title")}</span>
                  <span className="text-sm text-muted-foreground">
                    {addedRepositories ? t("plugins.repositories.summary", { count: addedRepositories }) : t("plugins.repositories.onlyOfficial")}
                  </span>
                </div>
                <Button variant="outline" size="sm" onClick={() => { setShowSettings(false); setRepositoriesOpen(true) }}>
                  {t("plugins.repositories.manage")}
                </Button>
              </div>
            )}
          </div>
        )}
      </div>

      {manualFailed && (
        <p role="alert" className="m-0 text-sm text-red-500">{t("catalog.refreshFailed")}</p>
      )}
      {!items && !failed && (
        <div className="grid place-items-center py-24 text-muted-foreground"><Loader2 className="h-6 w-6 animate-spin" /></div>
      )}
      {failed && (
        <div className="py-16 text-center text-muted-foreground space-y-3">
          <p>{t("catalog.loadError")}</p>
          <Button variant="outline" size="sm" onClick={() => setAttempt(n => n + 1)}>{t("actions.retry")}</Button>
        </div>
      )}

      {!collectionsLoaded && !collectionsLoadError && (
        <p role="status" className="m-0 flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />{t("catalog.collections.loading")}
        </p>
      )}
      {collectionsLoadError && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-red-500">
          <p className="m-0">{t("catalog.collections.loadError")}</p>
          <Button variant="outline" size="sm" disabled={collectionBusy || removeBusy}
            onClick={() => { void reloadCollections() }}>{t("actions.retry")}</Button>
        </div>
      )}

      {items && results && (
        <div className="grid gap-6">
          {!results.apps.length && !results.tools.length && (
            <p className="py-12 text-center text-muted-foreground">{t("catalog.noResults", { query: query.trim() })}</p>
          )}
          {([["apps", t("catalog.groups.apps")], ["tools", t("catalog.groups.tools")]] as const)
            .filter(([key]) => results[key].length > 0)
            .map(([key, label]) => (
              <section key={key} className="grid gap-3">
                <h2 className="m-0 text-sm font-medium text-muted-foreground">{label} · {results[key].length}</h2>
                {grid(results[key].slice(0, 120))}
              </section>
            ))}
        </div>
      )}

      {items && !results && !view && (
        <>
          <Featured items={featured} onOpen={openItem} />
          {/* What is new and the collections of the session, in a grid of
              tiles: each one shows how many applications it holds. */}
          <section aria-label={t("catalog.collections.title")} className="grid gap-3">
            <h2 className="m-0 text-lg font-semibold">{t("catalog.collections.title")}</h2>
            {queue && !picker && !open && <QueueError queue={queue} />}
            {queue && !queue.entries.length && <QueueHistory state={history} />}
            <div className="grid gap-3 grid-cols-1 min-[420px]:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
              {newDays > 0 && (
                <Tile className="h-full" icon="__new" label={t("catalog.newApps", { days: newDays })}
                  hint={<>
                    <span>{newApps.length ? t("catalog.itemsCount", { count: newApps.length }) : t("catalog.noNewApps")}</span>
                    <span className={updatedPillClass} title={refreshTooltip}>{updatedPillText}</span>
                  </>}
                  onClick={() => setView({ type: "new" })} />
              )}
              {queue && queue.entries.length > 0 && (
                <Tile className="h-full" icon="__later" label={t("catalog.later.title")}
                  hint={t("catalog.itemsCount", { count: queue.entries.length })}
                  onClick={() => setView({ type: "later" })} />
              )}
              {collections.map(collection => (
                <Tile key={collection.id} className="h-full"
                  icon={collection.is_default ? "__saved" : "__collection"} label={collectionName(collection)}
                  hint={t("catalog.itemsCount", { count: visibleCollectionItems(collection, visible).length })}
                  onClick={() => setView({ type: "collection", id: collection.id })} />
              ))}
              {canSaveCollections && (
                <NewCollectionTile label={t("catalog.collections.new")}
                  onClick={() => { setCollectionError(""); setNameDialog({ mode: "create" }) }} />
              )}
            </div>
          </section>
          <section className="grid gap-3">
            <h2 className="m-0 text-lg font-semibold">{t("catalog.toolsPmx")}</h2>
            <div className="grid gap-3 grid-cols-1 min-[420px]:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
              {shownSections.filter(section => section.kind === "pmx").map(section => (
                <Tile key={section.key} icon={`__section_${section.key}`} label={section.title} onClick={() => setView({ type: "section", key: section.key })} />
              ))}
              {capabilities.admin && <Tile icon="__plugins" label={t("catalog.plugins")} onClick={() => setView({ type: "plugins" })} />}
            </div>
          </section>
          {shownSections.some(section => section.kind === "cs") && (
            <section className="grid gap-3">
              <h2 className="m-0 text-lg font-semibold">{t("catalog.toolsCs")}</h2>
              <div className="grid gap-3 grid-cols-1 min-[420px]:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {shownSections.filter(section => section.kind === "cs").map(section => (
                  <Tile key={section.key} icon={`__section_${section.key}`} label={titles.get(section.key) || section.title}
                    onClick={() => setView({ type: "section", key: section.key })} />
                ))}
              </div>
            </section>
          )}
          <section className="grid gap-3">
            <h2 className="m-0 text-lg font-semibold">{t("catalog.categories")}</h2>
            <div className="grid gap-3 grid-cols-1 min-[420px]:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
              <Tile icon="__all" label={t("catalog.allApps")} onClick={() => setView({ type: "all" })} />
              {categories.map(name => (
                <Tile key={name} icon={name} label={getCategoryLabel(t, name)} onClick={() => setView({ type: "category", name })} />
              ))}
            </div>
          </section>
        </>
      )}

      {items && !results && view && (
        <section className="grid gap-4">
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" onClick={() => setView(null)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-card px-3 py-2 text-sm hover:bg-muted">
              <ArrowLeft className="h-4 w-4" />{t("catalog.back")}
            </button>
            <CategoryTile category={viewIcon} size="sm" />
            <h2 className="m-0 text-lg font-semibold">{viewTitle}</h2>
            <span className="text-sm text-muted-foreground tabular-nums">{t("catalog.itemsCount", { count: viewCount })}</span>
            {view.type === "new" && (
              <span className={updatedPillClass} title={refreshTooltip}>{updatedPillText}</span>
            )}
            {view.type === "collection" && queue && (
              <QueueCollection key={view.id} items={listed} queue={queue} onAdded={() => setView({ type: "later" })} />
            )}
            {/* The user's own collections are renamed and deleted here;
                Saved keeps its name and stays. */}
            {view.type === "collection" && activeCollection && !activeCollection.is_default && canSaveCollections && (
              <div className="ml-auto flex items-center gap-2">
                <Button variant="outline" size="sm" onClick={() => { setCollectionError(""); setNameDialog({ mode: "rename", collection: activeCollection }) }}>
                  <Pencil className="mr-1.5 h-3.5 w-3.5" />{t("catalog.collections.rename")}
                </Button>
                <Button variant="outline" size="sm" onClick={() => { setRemoveError(""); setRemoveTarget(activeCollection) }}>
                  <Trash2 className="mr-1.5 h-3.5 w-3.5" />{t("catalog.collections.delete")}
                </Button>
              </div>
            )}
          </div>
          {view.type === "collection" && collectionError && (
            <p role="alert" className="m-0 text-sm text-red-500">{collectionError}</p>
          )}
          {view.type === "plugins" ? (
            <CatalogPlugins key={pluginsVersion} onCount={setPluginCount} />
          ) : view.type === "later" ? (
            queue && <>
              <QueueHistory state={history} />
              <InstallerQueue queue={queue} items={items} blocked={history.blocked} attempts={history.rows}
                onRun={(item, batch, queueIds) => setRun({ item, advanced: false, batch, queueIds })} />
            </>
          ) : sectionView ? (
            <>
              {sectionView.own.length > 0 && grid(sectionView.own)}
              {sectionView.external.length > 0 && (
                <div className="grid gap-3">
                  <h3 className="m-0 text-sm font-medium text-muted-foreground">{t("catalog.externalScripts")}</h3>
                  {grid(sectionView.external)}
                </div>
              )}
              {!viewCount && <p className="py-12 text-center text-muted-foreground">{t("catalog.emptyView")}</p>}
            </>
          ) : view.type === "new" ? (
            listed.length ? grid(listed) : <p className="py-12 text-center text-muted-foreground">{t("catalog.noNewAppsDetail", { days: newDays })}</p>
          ) : view.type === "collection" ? (
            listed.length ? grid(listed) : (
              <div className="grid place-items-center gap-1 py-16 text-center text-muted-foreground">
                <p className="m-0">{t(activeCollection?.item_keys.length ? "catalog.collections.noVisible" : "catalog.collections.empty")}</p>
                {canSaveCollections && !activeCollection?.item_keys.length && <p className="m-0 text-sm">{t("catalog.collections.emptyHint")}</p>}
              </div>
            )
          ) : listed.length ? grid(listed) : <p className="py-12 text-center text-muted-foreground">{t("catalog.emptyView")}</p>}
        </section>
      )}

      {open && <Sheet key={open.key} item={open} queue={queue} saved={savedKeys.has(open.key)}
        canSaveCollections={canSaveCollections} onBookmark={() => openCollectionPicker(open)}
        onClose={() => setOpen(null)} onRun={advanced => { setRun({ item: open, advanced }); setOpen(null) }}
        related={(sameApp.get(sameKey(open)) || []).filter(other => other.key !== open.key)} onOpenOther={setOpen} />}

      {picker && canSaveCollections && (
        <CollectionPicker item={picker} collections={collections} queue={queue} loaded={collectionsLoaded} canEdit={canSaveCollections}
          busy={collectionBusy || !!queue?.busy} error={collectionError} loadError={collectionsLoadError}
          onRetryLoad={() => { void reloadCollections() }}
          onToggle={(id, present) => { void toggleCollection(id, present) }}
          onCreate={name => { void createCollectionFromPicker(name) }}
          onClose={() => { setPicker(null); setCollectionError("") }} />
      )}

      {nameDialog && (
        <CollectionNameDialog
          key={nameDialog.mode === "create" ? "create" : `rename-${nameDialog.collection.id}`}
          title={nameDialog.mode === "create" ? t("catalog.collections.new") : t("catalog.collections.renameTitle")}
          initial={nameDialog.mode === "rename" ? nameDialog.collection.name : ""}
          submitLabel={t("catalog.collections.save")}
          busy={collectionBusy} error={collectionError}
          onSubmit={name => { void submitCollectionName(name) }}
          onClose={() => { setNameDialog(null); setCollectionError("") }} />
      )}

      {removeTarget && (
        <Dialog open onOpenChange={open => { if (!open) { setRemoveTarget(null); setRemoveError("") } }}>
          <DialogContent className="sm:max-w-[520px] bg-accent [&_input]:bg-background [&_[role=combobox]]:bg-background">
            <DialogHeader>
              <DialogTitle>{t("catalog.collections.delete")}</DialogTitle>
            </DialogHeader>
            <div className="grid gap-3 py-2">
              <p className="m-0 text-sm text-muted-foreground">
                {t("catalog.collections.deleteConfirm", { name: collectionName(removeTarget) })}
              </p>
              {removeError && <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded px-3 py-2">{removeError}</div>}
            </div>
            <DialogFooter className="gap-2 sm:justify-between">
              <div />
              <div className="flex gap-2">
                <Button type="button" variant="outline" className={cancelButtonClass} disabled={removeBusy}
                  onClick={() => { setRemoveTarget(null); setRemoveError("") }}>{t("actions.cancel")}</Button>
                <Button type="button" variant="destructive" disabled={removeBusy}
                  onClick={() => { void confirmRemoveCollection() }}>{t("catalog.collections.delete")}</Button>
              </div>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}

      {capabilities.admin && (
        <PluginRepositoriesDialog open={repositoriesOpen} onOpenChange={setRepositoriesOpen}
          onChanged={() => setPluginsVersion(n => n + 1)} />
      )}

      {lxcWizard && <PlainLxcCreate open onOpenChange={setLxcWizard} onCreated={() => {}} />}
      {vmWizard && <CloudVmCreate open source={vmWizard} onOpenChange={next => { if (!next) setVmWizard(null) }} />}

      {run && (
        <ScriptTerminalModal
          open
          onClose={() => setRun(null)}
          scriptPath={RUN_SCRIPT}
          scriptName="catalog_run_item"
          title={run.batch ? t("catalog.later.title") : run.item.kind === "oci" ? t("catalog.terminalInstall", { name: run.item.name })
            : run.item.kind === "cs" ? t("catalog.terminalRun", { name: run.item.name })
            : t("catalog.terminalOpen", { name: run.item.name })}
          description={t("catalog.terminalDescription")}
          params={run.batch ? { KIND: "oci-queue", ITEM: run.batch } : { KIND: run.item.kind, ITEM: run.item.id, ADVANCED: run.advanced ? "1" : "0" }}
          queueIds={run.queueIds}
          headerAction={run.batch && <QueueHistory state={history} terminal />}
          cancelledExitCode={130}
        />
      )}
    </div>
    </SectionTitles.Provider>
    </InstalledOciContext.Provider>
  )
}
