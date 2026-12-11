"use client"

import { useEffect, useRef, useState, type ReactNode } from "react"
import { ArrowLeft, Puzzle } from "lucide-react"
import { useTheme } from "next-themes"
import { fetchApi } from "../lib/api-config"
import { useI18n } from "../lib/i18n/provider"
import { PluginBlocks } from "./plugin-blocks"

interface PluginTab {
  id: string
  name: string
  version: string
  port: number
  icon: string
}

const ICON_PREFIX = "data:image/svg+xml;base64,"

function gatewayOrigin(port: number) {
  return `${window.location.protocol}//${window.location.hostname}:${port}`
}

// The app tabs of a page: "Back" shows the ProxMenux page as it is, and each
// installed app opens through its gateway, a different origin from the Monitor.
export function PluginPageTabs({ page, children }: { page: string; children: ReactNode }) {
  const { t, language } = useI18n()
  const { resolvedTheme } = useTheme()
  const [tabs, setTabs] = useState<PluginTab[]>([])
  const [active, setActive] = useState("")
  const [opened, setOpened] = useState<string[]>([])
  const frames = useRef<Record<string, HTMLIFrameElement | null>>({})
  const theme = resolvedTheme === "light" ? "light" : "dark"

  useEffect(() => {
    let cancelled = false
    fetchApi<{ tabs: PluginTab[] }>(`/api/plugins/pages/${page}`)
      .then((data) => { if (!cancelled) setTabs(Array.isArray(data?.tabs) ? data.tabs : []) })
      .catch(() => { if (!cancelled) setTabs([]) })
    return () => { cancelled = true }
  }, [page])

  useEffect(() => {
    for (const tab of tabs) {
      const frame = frames.current[tab.id]
      frame?.contentWindow?.postMessage({ type: "proxmenux:context", theme, lang: language }, gatewayOrigin(tab.port))
    }
  }, [theme, language, tabs])

  // The blocks of the plugins come after the blocks of the page.
  const pageContent = <>{children}<PluginBlocks page={page} /></>
  if (tabs.length === 0) return pageContent

  const open = (id: string) => {
    setActive(id)
    if (id && !opened.includes(id)) setOpened([...opened, id])
  }
  const tabClass = (on: boolean) =>
    `inline-flex items-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
      on ? "bg-blue-500 text-white" : "text-muted-foreground hover:bg-muted hover:text-foreground"
    }`

  return (
    <div className="space-y-4">
      <div className="flex justify-end">
        <div className="inline-flex items-center gap-1 rounded-lg bg-muted/60 p-1">
          <button type="button" className={tabClass(active === "")} onClick={() => open("")}>
            <ArrowLeft className="h-4 w-4" />
            {t("plugins.back")}
          </button>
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
      {tabs.filter((tab) => opened.includes(tab.id)).map((tab) => (
        <iframe
          key={tab.id}
          ref={(element) => { frames.current[tab.id] = element }}
          title={tab.name}
          src={`${gatewayOrigin(tab.port)}/?proxmenux_theme=${theme}&proxmenux_lang=${encodeURIComponent(language)}`}
          className={`w-full rounded-lg border border-border bg-background ${active === tab.id ? "" : "hidden"}`}
          style={{ height: "calc(100vh - 220px)", minHeight: 560 }}
        />
      ))}
    </div>
  )
}
