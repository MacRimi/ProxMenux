"use client"

// The plugins of the Catalog: the official ones ProxMenux ships and, when
// they are enabled, those of the repositories added. Each plugin has a sheet
// with what it is, where it comes from, what it asks for and what it
// installs; installing copies its folder and runs the installer of its app in
// the terminal of the Catalog.

import { useEffect, useState, type ReactNode } from "react"
import { AlertTriangle, Cpu, ExternalLink, Loader2, Puzzle, RefreshCw, X } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { formatBytes } from "../lib/utils"
import { chipStyleForHue, useIsLightTheme } from "../lib/category-color"
import { Gallery } from "./catalog-gallery"
import { Dialog, DialogContent, DialogTitle } from "./ui/dialog"
import { Switch } from "./ui/switch"
import { ScriptTerminalModal } from "./script-terminal-modal"
import { PLUGINS_CHANGED } from "./plugin-page-tabs"

export const PAGE_LABELS: Record<string, string> = {
  overview: "navigation.overview",
  apps: "navigation.apps",
  storage: "navigation.storage",
  network: "navigation.network",
  hardware: "navigation.hardware",
  vms: "navigation.virtualMachines",
  backup: "navigation.backup",
  logs: "navigation.systemLogs",
  datastores: "pbs.datastores",
}
// The colour of the chip of each page, the same on every plugin of that page.
const PAGE_HUES: Record<string, number> = {
  overview: 210, apps: 150, storage: 30, network: 190, hardware: 330,
  vms: 240, backup: 100, logs: 60, datastores: 120,
}
const RUN_SCRIPT = "/usr/local/share/proxmenux/scripts/catalog/run_item.sh"
const ICON_PREFIX = "data:image/svg+xml;base64,"
const SWITCH_CLASS = "data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border"
const BUSY = ["installing", "updating", "uninstalling", "install_failed", "update_failed", "uninstall_failed"]

export interface CatalogPlugin {
  repository: string
  repository_name: string
  official: boolean
  id: string
  problems: string[]
  name: string
  version: string
  author: string
  license: string
  homepage: string
  description: string
  page: string
  permissions: string[]
  // An app without a web interface (a service) has no port.
  app: { runtime: string; port: number | null; modes: string[]; data: string[]; installs: boolean; uninstalls: boolean } | null
  packages: string[]
  requires: string
  size: number
  icon: string
  // Published by the project of the app, linked from there with their source.
  screenshots: string[]
  screenshot_credits: { label: string; url: string }[]
  unsupported: string
  confirmation: boolean
  orphan: boolean
  // An integrated app is served by the Monitor in a tab of its page; a
  // standalone one keeps its own address and sign-in.
  installed?: { version: string; status: string; from_here: boolean; enabled: boolean; mode: string; integrated: boolean; error: string; app_version: string }
  update?: boolean
  update_confirmation?: boolean
}

interface Repository { key: string; name: string; official: boolean; error: string }

// The version a person reads: that of the app, which may update itself, as
// the installed app reports it; that of the package for a plugin without app.
const shownVersion = (plugin: CatalogPlugin) =>
  plugin.app ? (plugin.installed?.from_here ? plugin.installed.app_version : "") : plugin.version

function PluginIcon({ plugin, size }: { plugin: CatalogPlugin; size: string }) {
  return plugin.icon.startsWith(ICON_PREFIX)
    ? <img src={plugin.icon} alt="" className={`${size} rounded-md object-contain`} />
    : <Puzzle className={`${size} text-muted-foreground`} />
}

function PageBadge({ page }: { page: string }) {
  const t = useT()
  const isLight = useIsLightTheme()
  if (!PAGE_LABELS[page]) return null
  return (
    <span className="rounded-full border px-2 py-0.5 text-[11px] font-semibold" style={chipStyleForHue(PAGE_HUES[page] ?? 210, isLight)}>
      {t(PAGE_LABELS[page])}
    </span>
  )
}

// The hardware a plugin is for, when it is only for some.
function HardwareBadge({ plugin }: { plugin: CatalogPlugin }) {
  if (!plugin.requires) return null
  return (
    <span title={plugin.requires}
      className="inline-flex max-w-full items-center gap-1 rounded-full border border-border bg-muted/40 px-2 py-0.5 text-[11px] font-semibold text-muted-foreground">
      <Cpu className="h-3 w-3 flex-shrink-0" /><span className="truncate">{plugin.requires}</span>
    </span>
  )
}

// Where a plugin comes from, when it is not one of the official plugins.
function SourceBadge({ plugin }: { plugin: CatalogPlugin }) {
  const t = useT()
  if (plugin.orphan) {
    return <span className="rounded-full border border-border bg-muted/40 px-2 py-0.5 text-[11px] font-semibold text-muted-foreground">{t("plugins.catalog.orphan")}</span>
  }
  return plugin.official ? null : (
    <span title={plugin.repository_name}
      className="max-w-full truncate rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] font-semibold text-amber-500">
      {t("plugins.catalog.thirdParty")} · {plugin.repository_name}
    </span>
  )
}

function StateBadge({ plugin }: { plugin: CatalogPlugin }) {
  const t = useT()
  if (!plugin.installed) return null
  if (plugin.update) {
    return <span className="rounded-full border border-blue-500/30 bg-blue-500/10 px-2 py-0.5 text-[11px] font-semibold text-blue-400">{t("plugins.catalog.updateAvailable")}</span>
  }
  if (BUSY.includes(plugin.installed.status)) {
    return <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] font-semibold text-amber-500">{t(`plugins.status.${plugin.installed.status}`)}</span>
  }
  if (!plugin.installed.from_here) {
    return <span className="rounded-full border border-green-500/30 bg-green-500/10 px-2 py-0.5 text-[11px] font-semibold text-green-500">{t("plugins.catalog.installed")}</span>
  }
  if (!plugin.installed.enabled) {
    return <span className="rounded-full border border-border bg-muted/40 px-2 py-0.5 text-[11px] font-semibold text-muted-foreground">{t("plugins.catalog.disabled")}</span>
  }
  return <span className="rounded-full border border-green-500/30 bg-green-500/10 px-2 py-0.5 text-[11px] font-semibold text-green-500">{t("plugins.catalog.installed")}</span>
}

function permissionText(t: ReturnType<typeof useT>, permission: string) {
  if (permission === "root") return t("plugins.permissions.root")
  if (permission === "host:service") return t("plugins.permissions.hostService")
  if (permission === "lxc:app") return t("plugins.permissions.lxcApp")
  if (permission === "network:any") return t("plugins.permissions.networkAny")
  if (permission === "monitor:api:read") return t("plugins.permissions.monitorApi")
  return permission
}

export function CatalogPlugins({ onCount }: { onCount: (count: number) => void }) {
  const t = useT()
  const [plugins, setPlugins] = useState<CatalogPlugin[] | null>(null)
  const [repositories, setRepositories] = useState<Repository[]>([])
  const [failed, setFailed] = useState(false)
  const [open, setOpen] = useState<CatalogPlugin | null>(null)
  const [run, setRun] = useState<{ plugin: CatalogPlugin; action: string } | null>(null)
  const [onlyInstalled, setOnlyInstalled] = useState(false)

  const load = () => fetchApi<{ plugins: CatalogPlugin[]; repositories: Repository[] }>("/api/plugins/catalog")
    .then(data => {
      const valid = (data.plugins || []).filter(p => p.problems.length === 0 || (p.installed && p.installed.from_here))
      setPlugins(valid)
      setRepositories(data.repositories || [])
      onCount(valid.length)
      setFailed(false)
      setOpen(current => current ? valid.find(p => p.id === current.id && p.repository === current.repository) || null : null)
    })
    .catch(() => setFailed(true))

  useEffect(() => { load() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // After a change, the pages refresh their app tabs too.
  const changed = () => {
    window.dispatchEvent(new Event(PLUGINS_CHANGED))
    return load()
  }

  const installedCount = (plugins || []).filter(p => p.installed?.from_here).length
  const shown = (plugins || []).filter(p => !onlyInstalled || p.installed?.from_here)

  if (failed) return <p className="py-12 text-center text-muted-foreground">{t("plugins.catalog.loadFailed")}</p>
  if (!plugins) return <div className="grid place-items-center py-24 text-muted-foreground"><Loader2 className="h-6 w-6 animate-spin" /></div>

  return (
    <>
      {repositories.some(r => r.error) && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-sm text-amber-500">
          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
          <span>{repositories.filter(r => r.error).map(r => `${r.name}: ${r.error}`).join(" · ")}</span>
        </div>
      )}
      {installedCount > 0 && (
        <div className="flex gap-2">
          {([[false, t("plugins.catalog.filterAll"), plugins.length], [true, t("plugins.catalog.installed"), installedCount]] as const).map(([value, label, count]) => (
            <button key={String(value)} type="button" onClick={() => setOnlyInstalled(value)}
              className={`rounded-full border px-3 py-1 text-sm transition-colors ${onlyInstalled === value ? "border-blue-500/40 bg-blue-500/10 text-blue-400" : "border-border bg-card text-muted-foreground hover:bg-muted"}`}>
              {label} · {count}
            </button>
          ))}
        </div>
      )}
      {plugins.length === 0 ? (
        <p className="py-12 text-center text-muted-foreground">
          {t("plugins.catalog.empty")}
        </p>
      ) : (
        <div className="grid gap-3 grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {shown.map(plugin => (
            <button key={`${plugin.repository}/${plugin.id}`} type="button" onClick={() => setOpen(plugin)}
              className="flex w-full min-w-0 flex-col gap-2 overflow-hidden p-3.5 text-left bg-card border border-border rounded-xl hover:bg-white/5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              <div className="flex w-full min-w-0 items-center gap-3">
                <div className="w-14 h-14 rounded-md bg-muted/40 grid place-items-center flex-shrink-0 overflow-hidden">
                  <PluginIcon plugin={plugin} size="h-10 w-10" />
                </div>
                <span className="flex-1 min-w-0 grid">
                  <span className="text-base font-semibold leading-tight line-clamp-2 break-words">{plugin.name}</span>
                  {shownVersion(plugin) && <span className="text-xs text-muted-foreground font-mono">{shownVersion(plugin)}</span>}
                </span>
                <StateBadge plugin={plugin} />
              </div>
              {plugin.description && <p className="w-full text-sm text-muted-foreground line-clamp-2 m-0">{plugin.description}</p>}
              <div className="flex w-full flex-wrap items-center gap-1.5 mt-auto pt-2 border-t border-dashed border-border/60 text-[11px] text-muted-foreground">
                <PageBadge page={plugin.page} />
                <HardwareBadge plugin={plugin} />
                <SourceBadge plugin={plugin} />
              </div>
            </button>
          ))}
        </div>
      )}

      {open && <PluginSheet plugin={open} onClose={() => setOpen(null)} onRun={action => setRun({ plugin: open, action })} onChanged={changed} />}

      {run && (
        <ScriptTerminalModal
          open
          onClose={() => { setRun(null); setTimeout(changed, 800) }}
          scriptPath={RUN_SCRIPT}
          scriptName="catalog_run_item"
          title={t(run.action === "update" ? "plugins.catalog.terminalUpdate"
            : run.action === "uninstall" ? "plugins.catalog.terminalUninstall" : "plugins.catalog.terminalInstall", { name: run.plugin.name })}
          description={t("plugins.catalog.terminalDescription")}
          params={{ KIND: "plugin", ITEM: run.plugin.id, ACTION: run.action }}
          cancelledExitCode={130}
        />
      )}
    </>
  )
}

function PluginSheet({ plugin, onClose, onRun, onChanged }: {
  plugin: CatalogPlugin
  onClose: () => void
  onRun: (action: string) => void
  onChanged: () => Promise<void> | void
}) {
  const t = useT()
  const app = plugin.app
  // An app with a web interface on the host can be integrated in the Monitor,
  // the mode it is installed in unless the administrator chooses standalone.
  const web = Boolean(app?.port && app.runtime === "host")
  const canIntegrate = web && Boolean(app?.modes.includes("integrated"))
  const canStandalone = Boolean(app?.modes.includes("standalone"))
  const [mode, setMode] = useState(canIntegrate ? "integrated" : "standalone")
  const [confirmation, setConfirmation] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [confirmUninstall, setConfirmUninstall] = useState(false)
  const [confirmForce, setConfirmForce] = useState(false)
  const installed = plugin.installed
  const status = installed?.status || ""
  const asksConfirmation = installed ? Boolean(plugin.update && plugin.update_confirmation) : plugin.confirmation
  const confirmed = !asksConfirmation || confirmation === plugin.id
  const page = PAGE_LABELS[plugin.page] ? t(PAGE_LABELS[plugin.page]) : plugin.page
  const address = app?.port ? `http://${window.location.hostname}:${app.port}` : ""

  const post = async (path: string, body: object) => {
    setBusy(true)
    setError("")
    try {
      const data = await fetchApi<{ run: string | null; error?: string }>(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
      await onChanged()
      if (data.run) onRun(data.run)
    } catch (e) {
      setError(e instanceof Error ? e.message : t("plugins.catalog.actionFailed"))
    } finally {
      setBusy(false)
    }
  }

  const install = () => post("/api/plugins/install", {
    repository: plugin.repository, id: plugin.id, mode: app ? mode : undefined, confirmation,
  })
  const invalid = plugin.problems.length > 0
  const patch = async (body: { enabled?: boolean }) => {
    setBusy(true)
    setError("")
    try {
      await fetchApi(`/api/plugins/${encodeURIComponent(plugin.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      })
      await onChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : t("plugins.catalog.actionFailed"))
    } finally {
      setBusy(false)
    }
  }
  const update = () => post(`/api/plugins/${encodeURIComponent(plugin.id)}/update`, { confirmation })
  const retry = () => post(`/api/plugins/${encodeURIComponent(plugin.id)}/retry`, {})
  const uninstall = () => { setConfirmUninstall(false); return post(`/api/plugins/${encodeURIComponent(plugin.id)}/uninstall`, {}) }
  // After a failed uninstaller: remove the plugin without running it again.
  const forceRemove = () => { setConfirmForce(false); return post(`/api/plugins/${encodeURIComponent(plugin.id)}/uninstall`, { force: true }) }
  // An app without a web interface is a service only when it installs one.
  const service = plugin.permissions.includes("host:service")

  const facts: [string, ReactNode][] = []
  if (app && shownVersion(plugin)) facts.push([t("plugins.catalog.version"), <span className="font-mono">{shownVersion(plugin)}</span>])
  if (plugin.version) facts.push([t("plugins.catalog.pluginVersion"), <span className="font-mono">{installed?.from_here ? installed.version : plugin.version}</span>])
  if (plugin.page) facts.push([t("plugins.catalog.page"), page])
  // The size of the plugin files; an app downloads more than that when it installs.
  if (!app) facts.push([t("plugins.catalog.size"), formatBytes(plugin.size)])
  if (plugin.author) facts.push([t("plugins.catalog.author"), plugin.author])
  if (plugin.license) facts.push([t("plugins.catalog.license"), plugin.license])
  if (app?.port) facts.push([t("plugins.catalog.port"), <span className="font-mono">{app.port}</span>])
  facts.push([t("plugins.catalog.repository"), plugin.repository_name || t("plugins.catalog.orphan")])

  return (
    <Dialog open onOpenChange={next => { if (!next) onClose() }}>
      <DialogContent hideClose className="max-w-5xl w-[calc(100vw-1.5rem)] p-0 gap-0 flex flex-col overflow-hidden h-[88vh] max-h-[calc(100dvh-env(safe-area-inset-top)-env(safe-area-inset-bottom)-24px)]">
        <div className="flex items-start gap-4 px-5 sm:px-6 pt-5 pb-4">
          <div className="h-[60px] w-[60px] flex-shrink-0 rounded-xl border border-border bg-muted/40 grid place-items-center overflow-hidden">
            <PluginIcon plugin={plugin} size="h-11 w-11" />
          </div>
          <div className="flex-1 min-w-0 grid gap-1.5">
            <DialogTitle className="text-xl font-bold leading-tight">{plugin.name}</DialogTitle>
            {plugin.description && <p className="m-0 text-sm text-muted-foreground">{plugin.description}</p>}
            <div className="flex flex-wrap gap-1.5">
              <PageBadge page={plugin.page} /><HardwareBadge plugin={plugin} /><SourceBadge plugin={plugin} /><StateBadge plugin={plugin} />
            </div>
          </div>
          <button type="button" onClick={onClose} aria-label={t("actions.close")}
            className="h-9 w-9 flex-shrink-0 rounded-lg border border-border grid place-items-center hover:bg-muted">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 sm:px-6 pb-6 grid gap-5 content-start">
          {plugin.screenshots.length > 0 && (
            <div className="-mx-5 sm:-mx-6">
              <Gallery shots={plugin.screenshots} credits={plugin.screenshot_credits} name={plugin.name} />
            </div>
          )}
          {invalid && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2.5 text-sm text-amber-500">
              <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{t("plugins.catalog.invalidNote", { problems: plugin.problems.join(", ") })}</span>
            </div>
          )}
          {plugin.orphan ? (
            <p className="m-0 rounded-lg border border-border bg-muted/40 px-3 py-2.5 text-sm text-muted-foreground">{t("plugins.catalog.orphanNote")}</p>
          ) : !plugin.official && (
            <div className="flex items-start gap-2 rounded-lg border border-border border-l-4 border-l-orange-400 bg-orange-500/5 px-3 py-2.5 text-sm">
              <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-orange-400" />
              <span>{t("plugins.catalog.thirdPartyNote", { name: plugin.repository_name })}</span>
            </div>
          )}

          <dl className="m-0 grid grid-cols-2 sm:grid-cols-3 gap-x-4 gap-y-3 text-sm">
            {facts.map(([label, value]) => (
              <div key={label} className="grid gap-0.5 min-w-0">
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd className="m-0 break-words">{value}</dd>
              </div>
            ))}
          </dl>

          {(plugin.permissions.length > 0 || app || plugin.packages.length > 0 || plugin.requires) && (
            <section className="grid gap-2">
              <h3 className="m-0 text-sm font-semibold">{t("plugins.catalog.asks")}</h3>
              <ul className="m-0 grid gap-1.5 pl-5 text-sm list-disc">
                {plugin.permissions.map(p => <li key={p}>{permissionText(t, p)}</li>)}
                {plugin.requires && <li>{t("plugins.catalog.hardware")}: {plugin.requires}</li>}
                {app?.runtime === "host" && app.port && <li>{t("plugins.catalog.runsOnHost", { port: app.port })}</li>}
                {plugin.packages.length > 0 && (
                  <li>{t("plugins.catalog.installsPackages")} <code className="font-mono text-[13px]">{plugin.packages.join(", ")}</code></li>
                )}
                {app && app.data.length > 0 && (
                  <li>{t("plugins.catalog.keepsData")} <code className="font-mono text-[13px]">{app.data.join(", ")}</code></li>
                )}
              </ul>
            </section>
          )}

          {plugin.homepage && (
            <a href={plugin.homepage} target="_blank" rel="noopener noreferrer"
              className="flex items-center justify-between gap-2 rounded-md border border-border bg-card px-2.5 py-2 text-sm no-underline text-foreground hover:bg-muted">
              <span>{t("plugins.catalog.homepage")}</span>
              <span className="flex min-w-0 items-center gap-1 text-muted-foreground">
                <span className="truncate">{plugin.homepage.replace(/^https?:\/\//, "")}</span>
                <ExternalLink className="h-3.5 w-3.5 flex-shrink-0" />
              </span>
            </a>
          )}

          {installed && !installed.from_here ? (
            <p className="m-0 rounded-lg border border-border bg-muted/40 px-3 py-2.5 text-sm text-muted-foreground">{t("plugins.catalog.otherSource")}</p>
          ) : installed ? (
            <section className="grid gap-3 rounded-lg border border-border bg-card p-4">
              {status === "installed" && installed.integrated && installed.enabled && (
                <p className="m-0 text-sm text-muted-foreground">{t("plugins.catalog.integratedInstalled", { page })}</p>
              )}
              {status === "installed" && !installed.integrated && address && (
                <p className="m-0 text-sm text-muted-foreground">
                  {t("plugins.catalog.address")}{" "}
                  <a href={address} target="_blank" rel="noopener noreferrer" className="font-medium text-foreground hover:underline">{address} ↗</a>
                </p>
              )}
              {plugin.update && status === "installed" && (
                <p className="m-0 text-sm">{t("plugins.catalog.updateNote", { from: installed.version, to: plugin.version })}</p>
              )}
              {BUSY.includes(status) && (
                <p className="m-0 text-sm text-amber-500">
                  {t(`plugins.status.${status}Note`)}{installed.error ? ` (${installed.error})` : ""}
                </p>
              )}

              {!BUSY.includes(status) || status === "update_failed" ? (
                <div className="grid gap-3 border-t border-dashed border-border/60 pt-3 first:border-t-0 first:pt-0">
                  <label className="flex items-center justify-between gap-4 text-sm">
                    <span className="font-medium">{t("plugins.catalog.enabled")}</span>
                    <Switch checked={installed.enabled} disabled={busy || invalid} onCheckedChange={v => patch({ enabled: v })} className={SWITCH_CLASS} />
                  </label>
                </div>
              ) : null}

              {plugin.update && status === "installed" && asksConfirmation && (
                <label className="grid gap-1.5 text-sm">
                  <span>{t("plugins.catalog.confirmUpdate", { id: plugin.id })}</span>
                  <input value={confirmation} onChange={e => setConfirmation(e.target.value)} autoComplete="off" spellCheck={false}
                    className="rounded-md border border-border bg-background px-3 py-2 font-mono text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring" />
                </label>
              )}
              {plugin.update && status === "installed" && (
                <button type="button" disabled={busy || !confirmed} onClick={update}
                  className="inline-flex items-center justify-center gap-2 rounded-md bg-blue-600 hover:bg-blue-700 px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50">
                  {busy && <Loader2 className="h-4 w-4 animate-spin" />}{t("plugins.catalog.update", { version: plugin.version })}
                </button>
              )}
              {BUSY.includes(status) && (
                <button type="button" disabled={busy} onClick={retry}
                  className="inline-flex items-center justify-center gap-2 rounded-md border border-border bg-card px-4 py-2.5 text-sm font-semibold hover:bg-muted disabled:opacity-50">
                  {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}{t("plugins.catalog.retry")}
                </button>
              )}
              {!["installing", "updating", "uninstalling"].includes(status) && (confirmUninstall ? (
                <div className="grid gap-3 rounded-md border border-red-500/30 bg-red-500/5 p-3 text-sm">
                  <span className="font-medium">{t("plugins.catalog.uninstallTitle", { name: plugin.name })}</span>
                  <ul className="m-0 grid gap-1 pl-5 list-disc text-muted-foreground">
                    <li>{t("plugins.catalog.uninstallRemoves")}</li>
                    {app?.uninstalls && <li>{t("plugins.catalog.uninstallRuns")}</li>}
                    {app && app.data.length > 0 && (
                      <li>{t("plugins.catalog.uninstallKeeps")} <code className="font-mono text-[13px]">{app.data.join(", ")}</code></li>
                    )}
                  </ul>
                  <div className="flex justify-end gap-2">
                    <button type="button" onClick={() => setConfirmUninstall(false)}
                      className="rounded-md border border-border bg-background px-3 py-1.5 text-sm hover:bg-muted">
                      {t("actions.cancel")}
                    </button>
                    <button type="button" disabled={busy} onClick={uninstall}
                      className="rounded-md bg-red-600 hover:bg-red-700 px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-50">
                      {t("plugins.catalog.uninstall")}
                    </button>
                  </div>
                </div>
              ) : status !== "uninstall_failed" && (
                <button type="button" disabled={busy} onClick={() => setConfirmUninstall(true)}
                  className="justify-self-start rounded-md border border-red-500/40 px-3 py-1.5 text-sm font-medium text-red-500 hover:bg-red-500/10 disabled:opacity-50">
                  {t("plugins.catalog.uninstall")}
                </button>
              ))}
              {status === "uninstall_failed" && (confirmForce ? (
                <div className="grid gap-3 rounded-md border border-red-500/30 bg-red-500/5 p-3 text-sm">
                  <span className="font-medium">{t("plugins.catalog.forceRemoveTitle", { name: plugin.name })}</span>
                  <span className="text-muted-foreground">{t("plugins.catalog.forceRemoveNote")}</span>
                  <div className="flex justify-end gap-2">
                    <button type="button" onClick={() => setConfirmForce(false)}
                      className="rounded-md border border-border bg-background px-3 py-1.5 text-sm hover:bg-muted">
                      {t("actions.cancel")}
                    </button>
                    <button type="button" disabled={busy} onClick={forceRemove}
                      className="rounded-md bg-red-600 hover:bg-red-700 px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-50">
                      {t("plugins.catalog.forceRemove")}
                    </button>
                  </div>
                </div>
              ) : (
                <button type="button" disabled={busy} onClick={() => setConfirmForce(true)}
                  className="justify-self-start rounded-md border border-red-500/40 px-3 py-1.5 text-sm font-medium text-red-500 hover:bg-red-500/10 disabled:opacity-50">
                  {t("plugins.catalog.forceRemove")}
                </button>
              ))}
              {error && <p className="m-0 text-sm text-red-500">{error}</p>}
            </section>
          ) : plugin.unsupported ? (
            <p className="m-0 rounded-lg border border-border bg-muted/40 px-3 py-2.5 text-sm text-muted-foreground">
              {t(`plugins.unsupported.${plugin.unsupported}`, { hardware: plugin.requires })}
            </p>
          ) : (
            <section className="grid gap-3 rounded-lg border border-border bg-card p-4">
              {app && web && (
                // The ways the app can be installed: integrated first.
                <div role="radiogroup" className="grid gap-2">
                  {([
                    ["integrated", canIntegrate, t("plugins.catalog.integrated"), t("plugins.catalog.integratedHint", { page })],
                    ["standalone", canStandalone, t("plugins.catalog.standalone"), t("plugins.catalog.standaloneHint", { address })],
                  ] as const).filter(([, available]) => available).map(([value, , title, hint]) => (
                    <button key={value} type="button" role="radio" aria-checked={mode === value} onClick={() => setMode(value)}
                      className={`grid gap-0.5 rounded-md border px-3 py-2.5 text-left text-sm transition-colors ${
                        mode === value ? "border-blue-500/60 bg-blue-500/10" : "border-border bg-background hover:bg-muted"}`}>
                      <span className="font-medium">{title}</span>
                      <span className="text-muted-foreground">{hint}</span>
                    </button>
                  ))}
                </div>
              )}
              {app && !web && (
                <div className="grid gap-0.5 text-sm">
                  <span className="font-medium">{service ? t("plugins.catalog.service") : t("plugins.catalog.program")}</span>
                  <span className="text-muted-foreground">{service ? t("plugins.catalog.serviceHint") : t("plugins.catalog.programHint")}</span>
                </div>
              )}
              {asksConfirmation && (
                <label className="grid gap-1.5 text-sm">
                  <span>{t("plugins.catalog.confirmInstall", { id: plugin.id })}</span>
                  <input value={confirmation} onChange={e => setConfirmation(e.target.value)} autoComplete="off" spellCheck={false}
                    className="rounded-md border border-border bg-background px-3 py-2 font-mono text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring" />
                </label>
              )}
              <button type="button" disabled={busy || !confirmed} onClick={install}
                className="inline-flex items-center justify-center gap-2 rounded-md bg-green-600 hover:bg-green-700 px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-50">
                {busy && <Loader2 className="h-4 w-4 animate-spin" />}{t("plugins.catalog.install")}
              </button>
              {error && <p className="m-0 text-sm text-red-500">{error}</p>}
            </section>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
