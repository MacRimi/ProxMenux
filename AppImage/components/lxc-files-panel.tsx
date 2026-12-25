"use client"

import { useEffect, useRef, useState } from "react"
import { FolderOpen, RefreshCw, X } from "lucide-react"
import { useT } from "@/lib/i18n/provider"
import { fetchApi } from "../lib/api-config"
import { Button } from "./ui/button"
import { Input } from "./ui/input"

type GuestFile = { key: string, path: string }
type Listing = { instance: string, files: GuestFile[] }

// Never retain file contents across tabs, refreshes or guest changes.
function Preview({ endpoint, file }: { endpoint: string, file: GuestFile }) {
  const t = useT()
  const [text, setText] = useState<string>()
  const [failed, setFailed] = useState(false)
  const [query, setQuery] = useState("")
  useEffect(() => {
    const controller = new AbortController()
    fetchApi<{ text: string }>(endpoint, { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) setText(result.text)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [endpoint])

  if (failed) return <p role="alert" className="p-4 text-sm text-destructive">{t("vmLxc.files.error")}</p>
  if (text === undefined) return <p role="status" className="p-4 text-sm">{t("app.loading")}</p>
  const rows = text ? text.split("\n").map((line, i) => ({ number: i + 1, line })) : []
  const filter = query.toLowerCase()
  const visible = rows.filter(({ line }) => line.toLowerCase().includes(filter))
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 p-3">
        <span className="text-xs text-muted-foreground">
          {t(file.path.startsWith("/var/log/") ? "vmLxc.files.last" : "vmLxc.files.first")}
        </span>
        <Input type="search" value={query} onChange={e => setQuery(e.target.value)}
          aria-label={t("vmLxc.files.filter")} placeholder={t("vmLxc.files.filter")} className="h-8 sm:max-w-56" />
      </div>
      <div className="max-h-96 overflow-auto bg-muted/40 py-2" tabIndex={0} role="region" aria-label={file.path}>
        {visible.length === 0 && <p className="p-2 text-sm text-muted-foreground">{t("vmLxc.files.noLines")}</p>}
        {visible.map(({ number, line }) => (
          <div className="flex font-mono text-xs leading-5" key={number}>
            <span aria-hidden className="w-12 shrink-0 select-none pr-3 text-right text-muted-foreground">{number}</span>
            <span className="whitespace-pre pr-3">{line}</span>
          </div>
        ))}
      </div>
    </>
  )
}

export function LxcFilesPanel({ vmid }: { vmid: number }) {
  const t = useT()
  const [listing, setListing] = useState<Listing>()
  const [failed, setFailed] = useState(false)
  const lastInstance = useRef("")
  const [opened, setOpened] = useState<string[]>([])
  const [active, setActive] = useState("")
  const [revision, setRevision] = useState(0)
  const base = `/api/lxc/${vmid}/files`

  useEffect(() => {
    const controller = new AbortController()
    fetchApi<Listing>(base, { signal: controller.signal }).then(result => {
      if (controller.signal.aborted) return
      if (lastInstance.current !== result.instance) {
        setOpened([])
        setActive("")
      } else {
        const available = new Set(result.files.map(file => file.key))
        setOpened(prev => prev.filter(key => available.has(key)))
        setActive(prev => available.has(prev) ? prev : "")
      }
      lastInstance.current = result.instance
      setListing(result)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [base, revision])

  function open(key: string) {
    if (!opened.includes(key)) setOpened([...opened, key])
    setActive(key)
  }
  function close(key: string) {
    const remaining = opened.filter(entry => entry !== key)
    setOpened(remaining)
    if (active === key) setActive(remaining[remaining.length - 1] ?? "")
  }
  function refresh() {
    setFailed(false)
    setListing(undefined)
    setRevision(n => n + 1)
  }

  const file = listing?.files.find(entry => entry.key === active)
  return (
    <div className="min-w-0 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">{t("vmLxc.files.hint")}</p>
        <Button size="sm" variant="outline" onClick={refresh} disabled={!listing && !failed}>
          <RefreshCw className="mr-2 h-4 w-4" />{t("actions.refresh")}
        </Button>
      </div>
      {failed ? <p role="alert" className="text-sm text-destructive">{t("vmLxc.files.error")}</p>
        : !listing ? <p role="status">{t("app.loading")}</p>
        : !listing.files.length ? <p className="text-sm">{t("vmLxc.files.empty")}</p>
        : <div className="grid overflow-hidden rounded-lg border md:grid-cols-[auto_minmax(0,1fr)]">
          <div className="max-h-44 overflow-auto border-b p-1 md:max-h-none md:border-b-0 md:border-r">
            {listing.files.map(entry => (
              <button key={entry.key} onClick={() => open(entry.key)} aria-pressed={active === entry.key}
                className="block w-full rounded px-3 py-2 text-left font-mono text-xs hover:bg-muted aria-pressed:bg-muted">
                {entry.path}
              </button>
            ))}
          </div>
          <div className="min-w-0">
            <div className="flex overflow-x-auto border-b empty:hidden">
              {opened.map(key => {
                const tab = listing.files.find(entry => entry.key === key)
                return tab && (
                  <div key={key} className="flex shrink-0 items-center gap-2 border-r px-3 py-2 text-sm">
                    <button aria-pressed={key === active} title={tab.path} onClick={() => open(key)}
                      className="aria-pressed:font-semibold aria-pressed:text-primary">{tab.path.split("/").pop()}</button>
                    <button onClick={() => close(key)} aria-label={t("actions.close") + " " + tab.path}>
                      <X className="h-4 w-4 text-muted-foreground" />
                    </button>
                  </div>
                )
              })}
            </div>
            {file ? <Preview key={file.key} file={file}
              endpoint={`${base}?key=${file.key}&instance=${listing.instance}`} />
              : <div className="flex items-center justify-center gap-2 p-6 text-sm text-muted-foreground">
                <FolderOpen className="h-4 w-4" />{t("vmLxc.files.select")}
              </div>}
          </div>
        </div>}
    </div>
  )
}
