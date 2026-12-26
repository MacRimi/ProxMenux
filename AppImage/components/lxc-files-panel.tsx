"use client"

import { useEffect, useMemo, useRef, useState } from "react"
import { ChevronDown, ChevronUp, FolderOpen, RefreshCw, X } from "lucide-react"
import { useT } from "@/lib/i18n/provider"
import { fetchApi } from "../lib/api-config"
import { keepTabs, searchPreview, type FileTabs } from "../lib/lxc-file-search"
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
  const [context, setContext] = useState(false)
  const [current, setCurrent] = useState(0)
  const selected = useRef<HTMLElement>(null)
  const { rows, count } = useMemo(() => searchPreview(text ?? "", query), [text, query])
  useEffect(() => {
    selected.current?.scrollIntoView({ block: "nearest", inline: "nearest" })
  }, [current, query, context])

  function move(step: number) {
    if (count) setCurrent(index => (index + step + count) % count)
  }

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
  const visible = query && !context ? rows.filter(row => row.offsets.length) : rows
  const label = t(context ? "vmLxc.files.find" : "vmLxc.files.filter")
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 p-3">
        <span className="text-xs text-muted-foreground">
          {t(file.path.startsWith("/var/log/") ? "vmLxc.files.last" : "vmLxc.files.first")}
        </span>
        <Input type="search" value={query} maxLength={256} autoComplete="off" spellCheck={false}
          onChange={e => { setQuery(e.target.value); setCurrent(0) }}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) {
              e.preventDefault()
              move(e.shiftKey ? -1 : 1)
            }
          }}
          aria-label={label} placeholder={label} className="h-8 sm:max-w-56" />
      </div>
      {query && (
        <div className="flex flex-wrap items-center gap-1 px-3 pb-2">
          <Button size="sm" variant="outline" aria-pressed={context} onClick={() => setContext(!context)}
            className="mr-auto h-8 text-xs aria-pressed:border-blue-500 aria-pressed:bg-blue-500/10">
            {t("vmLxc.files.context")}
          </Button>
          <span role="status" className="text-xs tabular-nums text-muted-foreground">
            {count ? t("vmLxc.files.match", { current: current + 1, total: count }) : t("vmLxc.files.noMatches")}
          </span>
          <Button size="icon" className="h-8 w-8" variant="ghost" disabled={count < 2}
            aria-label={t("vmLxc.files.previous")} title={t("vmLxc.files.previous")} onClick={() => move(-1)}>
            <ChevronUp className="h-4 w-4" />
          </Button>
          <Button size="icon" className="h-8 w-8" variant="ghost" disabled={count < 2}
            aria-label={t("vmLxc.files.next")} title={t("vmLxc.files.next")} onClick={() => move(1)}>
            <ChevronDown className="h-4 w-4" />
          </Button>
        </div>
      )}
      <div className="max-h-96 overflow-auto bg-muted/40 py-2" tabIndex={0} role="region" aria-label={file.path}>
        {!rows.length && <p className="p-2 text-sm text-muted-foreground">{t("vmLxc.files.noLines")}</p>}
        {visible.map(({ number, line, first, offsets }) => {
          // A single repeated character can have 65,536 matches. Only the
          // current one needs an element, and guest data remains plain text.
          const start = offsets[current - first]
          return (
            <div className="flex font-mono text-xs leading-5" key={number}>
              <span aria-hidden className="w-12 shrink-0 select-none pr-3 text-right text-muted-foreground">{number}</span>
              <span className="whitespace-pre pr-3">{start === undefined ? line : (
                <>{line.slice(0, start)}<mark ref={selected} className="bg-primary text-primary-foreground">
                  {line.slice(start, start + query.length)}
                </mark>{line.slice(start + query.length)}</>
              )}</span>
            </div>
          )
        })}
      </div>
    </>
  )
}

export function LxcFilesPanel({ vmid }: { vmid: number }) {
  const t = useT()
  const [listing, setListing] = useState<Listing>()
  const [failed, setFailed] = useState(false)
  const lastInstance = useRef("")
  const activeTab = useRef<HTMLDivElement>(null)
  const [{ opened, active }, setTabs] = useState<FileTabs>({ opened: [], active: "" })
  const [revision, setRevision] = useState(0)
  const base = `/api/lxc/${vmid}/files`

  useEffect(() => {
    const controller = new AbortController()
    fetchApi<Listing>(base, { signal: controller.signal }).then(result => {
      if (controller.signal.aborted) return
      if (lastInstance.current !== result.instance) {
        setTabs({ opened: [], active: "" })
      } else {
        const available = new Set(result.files.map(file => file.key))
        setTabs(prev => keepTabs(prev, key => available.has(key)))
      }
      lastInstance.current = result.instance
      setListing(result)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [base, revision])

  useEffect(() => {
    activeTab.current?.scrollIntoView({ block: "nearest", inline: "nearest" })
  }, [active, listing])

  function open(key: string) {
    if (active !== key) setTabs({ opened: opened.includes(key) ? opened : [...opened, key], active: key })
  }
  function close(key: string) {
    setTabs(prev => keepTabs(prev, entry => entry !== key))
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
                  <div key={key} ref={key === active ? activeTab : undefined}
                    className="flex shrink-0 items-center gap-2 border-r px-3 py-2 text-sm">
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
