"use client"

import { useEffect, useRef, useState, type ReactNode } from "react"
import { AlertTriangle, ArrowLeft, ExternalLink, Loader2, Puzzle, RefreshCw } from "lucide-react"
import { useTheme } from "next-themes"
import { fetchApi } from "../lib/api-config"
import { useI18n } from "../lib/i18n/provider"
import { PluginBlocks } from "./plugin-blocks"

interface PluginTab {
  id: string
  name: string
  version: string
  // Where the Monitor serves the app: /plugins/<id>/ of its own address.
  path: string
  icon: string
}

type Session = "opening" | "open" | "failed"

const ICON_PREFIX = "data:image/svg+xml;base64,"
// The session of an open app lasts 10 minutes on the server; it is renewed
// well before, and again when the user comes back after a pause.
const SESSION_MS = 10 * 60 * 1000
const RENEW_MS = 4 * 60 * 1000
// Sent by the Catalog when a plugin is installed, changed or removed.
export const PLUGINS_CHANGED = "proxmenux:plugins-changed"

// The apps opened while the Monitor is open, by id: the page they belong
// to and when their session was last given. They are renewed for as long
// as the Monitor is open, so a window opened from a tab keeps working.
const sessions = new Map<string, { page: string; at: number }>()
let renewer: number | undefined

function openApp(page: string, id: string) {
  return fetchApi(`/api/plugins/pages/${page}/open/${encodeURIComponent(id)}`, { credentials: "include" })
    .then(() => { sessions.set(id, { page, at: Date.now() }) })
}

function renewAll() {
  for (const [id, { page }] of sessions) openApp(page, id).catch(() => sessions.delete(id))
}

function keepRenewing() {
  if (renewer === undefined) renewer = window.setInterval(renewAll, RENEW_MS)
}

// The app tabs of a page: each integrated app opens inside the page, served
// by the Monitor itself with the session of whoever opens it, and "Back",
// shown only while an app is open, returns to the ProxMenux page.
// `actions` are the page's own buttons: they share the row of the tabs and
// show only while the page itself is shown.
export function PluginPageTabs({ page, children, actions }: { page: string; children: ReactNode; actions?: ReactNode }) {
  const { t, language } = useI18n()
  const { resolvedTheme } = useTheme()
  const [tabs, setTabs] = useState<PluginTab[]>([])
  const [active, setActive] = useState("")
  const [state, setState] = useState<Record<string, Session>>({})
  const frames = useRef<Record<string, HTMLIFrameElement | null>>({})
  // The address each app first loaded: later theme and language changes
  // reach it as a message, without reloading it.
  const sources = useRef<Record<string, string>>({})
  const theme = resolvedTheme === "light" ? "light" : "dark"

  useEffect(() => {
    let cancelled = false
    const load = () => fetchApi<{ tabs: PluginTab[] }>(`/api/plugins/pages/${page}`)
      .then((data) => { if (!cancelled) setTabs(Array.isArray(data?.tabs) ? data.tabs : []) })
      .catch(() => { if (!cancelled) setTabs([]) })
    load()
    window.addEventListener(PLUGINS_CHANGED, load)
    return () => { cancelled = true; window.removeEventListener(PLUGINS_CHANGED, load) }
  }, [page])

  const openSession = (id: string) => {
    setState((current) => ({ ...current, [id]: "opening" }))
    openApp(page, id)
      .then(() => { keepRenewing(); setState((current) => ({ ...current, [id]: "open" })) })
      .catch(() => setState((current) => ({ ...current, [id]: "failed" })))
  }

  // Coming back after a pause (a sleeping laptop, a background tab the
  // browser slowed down): renew at once, and reload an app whose session
  // ended meanwhile.
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "hidden") return
      for (const [id, entry] of sessions) {
        if (entry.page !== page || Date.now() - entry.at < RENEW_MS) continue
        const expired = Date.now() - entry.at >= SESSION_MS
        openApp(page, id)
          .then(() => { if (expired) frames.current[id]?.contentWindow?.location.reload() })
          .catch(() => setState((current) => ({ ...current, [id]: "failed" })))
      }
    }
    document.addEventListener("visibilitychange", refresh)
    window.addEventListener("focus", refresh)
    return () => {
      document.removeEventListener("visibilitychange", refresh)
      window.removeEventListener("focus", refresh)
    }
  }, [page])

  useEffect(() => {
    for (const tab of tabs) {
      frames.current[tab.id]?.contentWindow?.postMessage(
        { type: "proxmenux:context", theme, lang: language }, window.location.origin)
    }
  }, [theme, language, tabs])

  // The blocks of the plugins come after the blocks of the page.
  const pageContent = <>{children}<PluginBlocks page={page} /></>
  if (tabs.length === 0) {
    return actions ? <><div className="flex justify-end">{actions}</div>{pageContent}</> : pageContent
  }

  const open = (id: string) => {
    setActive(id)
    if (!id) return
    if (!state[id]) openSession(id)
    else if (state[id] === "open" && Date.now() - (sessions.get(id)?.at ?? 0) >= RENEW_MS) {
      const expired = Date.now() - (sessions.get(id)?.at ?? 0) >= SESSION_MS
      openApp(page, id).then(() => { if (expired) frames.current[id]?.contentWindow?.location.reload() }).catch(() => {})
    }
  }
  const activeTab = tabs.find((tab) => tab.id === active)
  const tabClass = (on: boolean) =>
    `inline-flex items-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
      on ? "bg-blue-500 text-white" : "text-muted-foreground hover:bg-muted hover:text-foreground"
    }`
  const boxStyle = { height: "calc(100vh - 220px)", minHeight: 560 }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-end gap-2">
        {active === "" && actions}
        {activeTab && state[activeTab.id] === "open" && (
          // The app in a window of its own, with the same session.
          <a href={activeTab.path} target="_blank" rel="noopener noreferrer"
            title={t("plugins.openWindow")} aria-label={t("plugins.openWindow")}
            className="inline-flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground">
            <ExternalLink className="h-4 w-4" />
          </a>
        )}
        <div className="inline-flex items-center gap-1 rounded-lg bg-muted/60 p-1">
          {/* "Back" only from inside an app: the page itself needs no way back. */}
          {active !== "" && (
            <button type="button" className={tabClass(false)} onClick={() => open("")}>
              <ArrowLeft className="h-4 w-4" />
              {t("plugins.back")}
            </button>
          )}
          {tabs.map((tab) => (
            <button key={tab.id} type="button" className={tabClass(active === tab.id)} onClick={() => open(tab.id)}>
              {tab.icon.startsWith(ICON_PREFIX)
                ? <img src={tab.icon} alt="" className="h-4 w-4 rounded-[3px]" />
                : <Puzzle className="h-4 w-4" />}
              {tab.name}
            </button>
          ))}
        </div>
      </div>
      <div className={active === "" ? "space-y-4 md:space-y-6" : "hidden"}>{pageContent}</div>
      {tabs.filter((tab) => state[tab.id]).map((tab) => {
        const hidden = active === tab.id ? "" : "hidden"
        if (state[tab.id] === "opening") {
          return (
            <div key={tab.id} className={`grid place-items-center rounded-lg border border-border bg-card text-muted-foreground ${hidden}`} style={boxStyle}>
              <Loader2 className="h-6 w-6 animate-spin" />
            </div>
          )
        }
        if (state[tab.id] === "failed") {
          return (
            <div key={tab.id} className={`grid place-items-center rounded-lg border border-border bg-card p-6 ${hidden}`} style={boxStyle}>
              <div className="grid max-w-md gap-3 text-sm">
                <div className="flex items-center gap-2 text-base font-semibold">
                  <AlertTriangle className="h-5 w-5 shrink-0 text-amber-500" />
                  {t("plugins.tab.failed", { name: tab.name })}
                </div>
                <button type="button" onClick={() => openSession(tab.id)}
                  className="inline-flex items-center gap-2 justify-self-start rounded-md border border-border bg-background px-3 py-1.5 font-medium hover:bg-muted">
                  <RefreshCw className="h-4 w-4" />{t("plugins.tab.retry")}
                </button>
              </div>
            </div>
          )
        }
        sources.current[tab.id] ??= `${tab.path}?proxmenux_theme=${theme}&proxmenux_lang=${encodeURIComponent(language)}`
        return (
          <iframe
            key={tab.id}
            ref={(element) => { frames.current[tab.id] = element }}
            title={tab.name}
            src={sources.current[tab.id]}
            className={`w-full rounded-lg border border-border bg-background ${hidden}`}
            style={boxStyle}
          />
        )
      })}
    </div>
  )
}
