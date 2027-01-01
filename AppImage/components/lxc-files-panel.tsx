"use client"

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react"
import { ArrowLeft, ArrowRight, ChevronDown, ChevronUp, Download, FolderOpen, Pause, Play, RefreshCw, X } from "lucide-react"
import { useT } from "@/lib/i18n/provider"
import { fetchApi } from "../lib/api-config"
import { folderPath, configLines, copyChanges, copyMatches, keepTabs, replaceInCopy, previewPrefix, previewTone, searchPreview, stepMatch, type FileTabs } from "../lib/lxc-file-search"
import { OptionSelect } from "./option-select"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogTitle, DialogTrigger } from "./ui/dialog"
import { PbsInstance, PbsPreview } from "./lxc-pbs-preview"
import { Input } from "./ui/input"
import { closedFolder, journalExport, visitFolder, type FolderTrail } from "../lib/lxc-file-search"

type GuestFile = { key: string, path: string }
type Listing = { instance: string, files: GuestFile[], configEditor?: boolean, created?: number }

// Group only the fixed sources in the listing. Opening a directory never
// asks the host or the guest for a path. journalctl stays at the root.
function FileFolders({ files, active, onOpen, prefix = "" }: {
  files: GuestFile[], active: string, onOpen: (key: string) => void, prefix?: string
}) {
  const folders = new Map<string, GuestFile[]>()
  const leaves: GuestFile[] = []
  for (const file of files) {
    const slash = file.path.indexOf("/", prefix.length || 1)
    if (slash < 0) {
      leaves.push(file)
    } else {
      const folder = file.path.slice(0, slash + 1)
      if (!folders.has(folder)) folders.set(folder, [])
      folders.get(folder)!.push(file)
    }
  }
  return (
    <>
      {Array.from(folders, ([folder, children]) => (
        <details key={folder} open>
          <summary title={folder.slice(0, -1)} className="cursor-pointer rounded px-2 py-1 font-mono text-xs font-semibold hover:bg-muted">
            {folder.slice(prefix.length, -1)}
          </summary>
          <div className="ml-3 border-l pl-1">
            <FileFolders files={children} active={active} onOpen={onOpen} prefix={folder} />
          </div>
        </details>
      ))}
      {leaves.map(entry => (
        <button key={entry.key} title={entry.path} onClick={() => onOpen(entry.key)} aria-pressed={active === entry.key}
          className="block w-full rounded px-2 py-1.5 text-left font-mono text-xs hover:bg-muted aria-pressed:bg-muted aria-pressed:font-semibold aria-pressed:text-primary">
          <span style={{ fontSize: 0 }}>{prefix}</span>{entry.path.slice(prefix.length)}
        </button>
      ))}
    </>
  )
}

const ConfigInstance = createContext("")

type Version = { id: string, time: number }

const FILE_REQUEST_TIMEOUT = 12000

// Aborting fetch cannot undo a write already in progress. Stop waiting even
// if the transport ignores cancellation, and never apply a late response.
async function configRequest<T>(endpoint: string, body: string, request: AbortController) {
  const { signal } = request
  const timeout = window.setTimeout(() => request.abort(), FILE_REQUEST_TIMEOUT)
  try {
    return await Promise.race([
      new Promise<never>((_, reject) => signal.addEventListener("abort", () => reject(signal.reason), { once: true })),
      fetchApi<T>(endpoint, { method: "POST", body, signal }),
    ])
  } finally {
    window.clearTimeout(timeout)
  }
}

function FolderLocation({ root, folder, busy, onOpen }: {
  root: "/etc" | "/var/log", folder: string, busy: boolean, onOpen: (path: string) => void
}) {
  const t = useT()
  const [value, setValue] = useState(folder)
  const target = folderPath(root, value)
  return <form className="my-2 flex items-center gap-2" onSubmit={event => {
    event.preventDefault()
    if (!busy && target && target !== folder) onOpen(target)
  }}>
    <Input className="h-8 min-w-0 font-mono text-xs" autoComplete="off" spellCheck={false}
      aria-label={t("vmLxc.files.folderPath", { root })} placeholder={root} aria-invalid={!target}
      disabled={busy} value={value} onChange={event => setValue(event.target.value)} />
    <Button size="sm" type="submit" variant="outline" disabled={busy || !target || target === folder}>
      {t("vmLxc.files.openFolder")}
    </Button>
  </form>
}

function saveLocal(contents: string, mime: string, filename: string) {
  const blob = new Blob([contents], { type: `${mime};charset=utf-8` })
  const link = document.createElement("a")
  link.href = URL.createObjectURL(blob)
  link.download = filename
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

// Read a backup into a clean draft only. It never replaces the live revision
// used by Save. Closing or editing the draft cancels an outstanding request.
function ConfigHistory({ vmid, path, onLoad }: {
  vmid: number, path: string, onLoad: (text: string) => void
}) {
  const instance = useContext(ConfigInstance)
  const t = useT()
  const [versions, setVersions] = useState<Version[]>()
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])

  async function read(version?: string) {
    if (!instance || pending.current) return
    const request = new AbortController()
    pending.current = request
    setBusy(true)
    setFailed(false)
    try {
      const endpoint = `/api/lxc/${vmid}/config-files`
      const body = JSON.stringify({ action: version ? "previous" : "history", version, instance, path })
      if (version) {
        const result = await configRequest<{ text: string }>(endpoint, body, request)
        if (!request.signal.aborted) onLoad(result.text)
      } else {
        const result = await configRequest<{ versions: Version[] }>(endpoint, body, request)
        if (!request.signal.aborted) setVersions(result.versions)
      }
    } catch {
      setFailed(true)
    } finally {
      pending.current = null
      setBusy(false)
    }
  }

  return <div className="space-y-1">
    <Button size="sm" variant="outline" aria-expanded={!!versions} disabled={busy}
      onClick={() => versions ? setVersions(undefined) : void read()}>{t("vmLxc.files.history")}</Button>
    {busy && <span role="status">{t("app.loading")}</span>}
    {failed && <p role="alert">{t("vmLxc.files.configError")}</p>}
    {versions && <>
      <p className="text-sm text-muted-foreground">{t("vmLxc.files.historyHint")}</p>
      {!versions.length && <p>{t("vmLxc.files.empty")}</p>}
      <div className="flex flex-wrap gap-1">
        {versions.map(({ id, time }) => <Button key={id} size="sm" variant="outline"
          disabled={busy} onClick={() => read(id)}>{new Date(time).toLocaleString()} · {id.slice(0, 6)}</Button>)}
      </div>
    </>}
  </div>
}

type FolderResults = { matches: { path: string, line?: number }[], truncated: boolean }

// Keep the local name filter independent. Only an explicit search sends the
// query, and opening a result goes through the normal guarded reader again.
function FolderSearch({ endpoint, instance, folder, onOpen, canOpen }: {
  endpoint: string, instance: string, folder: string, onOpen: (path: string) => void, canOpen?: (path: string) => boolean
}) {
  const t = useT()
  const [query, setQuery] = useState("")
  const [content, setContent] = useState(false)
  const [result, setResult] = useState<FolderResults | "loading" | "error">()
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])

  function clear() {
    pending.current?.abort()
    pending.current = null
    setResult(undefined)
  }

  async function search() {
    if (!query.trim() || pending.current) return
    const request = new AbortController()
    pending.current = request
    setResult("loading")
    try {
      const body = JSON.stringify({ action: "search", instance, path: folder, mode: content ? "content" : "name", query })
      const data = await configRequest<FolderResults>(endpoint, body, request)
      if (pending.current === request) setResult(data)
    } catch {
      if (pending.current === request) setResult("error")
    } finally {
      if (pending.current === request) pending.current = null
    }
  }

  return <details className="my-2 min-w-0 text-sm" onToggle={event => {
    if (!event.currentTarget.open) {
      clear()
      setQuery("")
    }
  }}>
    <summary className="cursor-pointer rounded p-1 hover:bg-muted">{t("vmLxc.files.recursive")}</summary>
    <div className="mt-1 flex flex-wrap items-center gap-2">
      {["name", "content"].map(mode =>
        <Button type="button" key={mode} size="sm" variant="outline" aria-pressed={content === (mode === "content")}
          className="h-auto max-w-full whitespace-normal aria-pressed:border-blue-500 aria-pressed:bg-blue-500/10"
          onClick={() => { clear(); setContent(mode === "content") }}>
          {t(mode === "name" ? "vmLxc.files.byName" : "vmLxc.files.byContent")}
        </Button>)}
      <Input type="search" autoComplete="off" spellCheck={false} maxLength={128}
        className="h-8 min-w-0 flex-[1_1_12rem]" value={query} aria-label={t("vmLxc.files.recursive")}
        placeholder={t(content ? "vmLxc.files.byContent" : "vmLxc.files.byName")}
        onChange={event => { clear(); setQuery(event.target.value) }}
        onKeyDown={event => {
          if (event.key === "Enter" && !event.nativeEvent.isComposing) {
            event.preventDefault()
            void search()
          }
        }} />
      {result === "loading"
        ? <Button type="button" size="sm" variant="outline" onClick={clear}>{t("actions.cancel")}</Button>
        : <Button type="button" size="sm" disabled={!query.trim()} onClick={search}>{t("vmLxc.files.search")}</Button>}
    </div>
    {result === "loading" && <p role="status">{t("app.loading")}</p>}
    {result === "error" && <p role="alert" className="text-destructive">{t("vmLxc.files.searchFailed")}</p>}
    {typeof result === "object" && result && <>
      {result.truncated && <p role="status" className="mt-2 text-xs">{t("vmLxc.files.partialSearch")}</p>}
      {!result.matches.length && !result.truncated && <p role="status">{t("vmLxc.files.noMatches")}</p>}
      {!!result.matches.length && <ul className="mt-2 max-h-40 overflow-auto rounded border p-1">
        {result.matches.map(({ path, line }) => <li key={path}>
          <button type="button" disabled={canOpen && !canOpen(path)} onClick={() => onOpen(path)}
            className="w-full break-all rounded px-2 py-1 text-left font-mono text-xs hover:bg-muted disabled:opacity-50">
            {path}{line && <span className="text-muted-foreground"> · #{line}</span>}
          </button>
        </li>)}
      </ul>}
    </>}
  </details>
}

type ConfigFile = { path: string, text: string, revision: string }
type ConfigFolder = { name: string, directory: boolean }

function FolderArrows({ trail, busy, onMove }: {
  trail: FolderTrail, busy: boolean, onMove: (step: -1 | 1) => void
}) {
  const t = useT()
  return <>
    <Button size="sm" variant="outline" aria-label={t("vmLxc.files.backFolder")}
      disabled={busy || !trail.back.length} onClick={() => onMove(-1)}><ArrowLeft className="h-4 w-4" /></Button>
    <Button size="sm" variant="outline" aria-label={t("vmLxc.files.forwardFolder")}
      disabled={busy || !trail.forward.length} onClick={() => onMove(1)}><ArrowRight className="h-4 w-4" /></Button>
  </>
}

function FolderPane({ children, count }: { children: React.ReactNode, count: number }) {
  const t = useT()
  const pane = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    const wide = window.matchMedia("(min-width: 1024px)")
    function resize() {
      if (pane.current) pane.current.open = wide.matches
    }
    resize()
    wide.addEventListener("change", resize)
    return () => wide.removeEventListener("change", resize)
  }, [])
  return <details ref={pane} className="mt-2 lg:[&_.grid]:grid-cols-1 lg:[&_.grid]:max-h-[48dvh]">
    <summary className="cursor-pointer rounded p-1 text-sm hover:bg-muted">{t("vmLxc.files.browse")} ({count}/8)</summary>
    {children}
  </details>
}

// Only list the requested directory. Keep paths out of URLs and the editor,
// and forget the selection whenever the directory is closed or refreshed.
function LogBrowser({ vmid, instance }: { vmid: number, instance: string }) {
  const t = useT()
  const endpoint = `/api/lxc/${vmid}/log-files`
  const [request, setRequest] = useState<{ path: string }>()
  const [listing, setListing] = useState<ConfigFolder[] | null>()
  const [trail, setTrail] = useState(closedFolder)
  const { path: folder, filter } = trail
  const [selected, setSelected] = useState("")
  const parts = ["var/log", ...folder.split("/").slice(3)]
  const entries = listing?.filter(entry => entry.name.toLowerCase().includes(filter.toLowerCase()))
  const path = folder + "/" + selected

  function navigate(target: string | -1 | 1) {
    const next = visitFolder(trail, target)
    setSelected("")
    setListing(undefined)
    setTrail(next)
    setRequest(next.path ? { path: next.path } : undefined)
  }

  useEffect(() => {
    if (!request) return
    const controller = new AbortController()
    const { signal } = controller
    const timeout = window.setTimeout(() => {
      controller.abort()
      setListing(null)
    }, FILE_REQUEST_TIMEOUT)
    const body = JSON.stringify({ action: "list", instance, path: request.path })
    fetchApi<{ entries: ConfigFolder[] }>(endpoint, { signal, method: "POST", body }).then(({ entries }) => {
      if (!signal.aborted) setListing(entries.sort((a, b) => Number(b.directory) - Number(a.directory) || a.name.localeCompare(b.name)))
    }).catch(() => { if (!signal.aborted) setListing(null) }).finally(() => window.clearTimeout(timeout))
    return () => {
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [endpoint, instance, request])

  return <Dialog open={!!request} onOpenChange={open => navigate(open ? "/var/log" : "")}>
    <DialogTrigger asChild>
      <Button size="sm" variant="outline"><FolderOpen className="mr-2 h-4 w-4" />{t("vmLxc.files.browseLogs")}</Button>
    </DialogTrigger>
    <DialogContent className="max-h-[90dvh] max-w-[min(96vw,64rem)] grid-cols-1 overflow-y-auto p-4">
      <DialogTitle className="pr-6">{t("vmLxc.files.browseLogs")}</DialogTitle>
      <DialogDescription>{t("vmLxc.files.logHint")}</DialogDescription>
      {listing && <FolderSearch key={folder} endpoint={endpoint} instance={instance} folder={folder}
        onOpen={path => setSelected(path.slice(folder.length + 1))} />}
      <div className="flex flex-wrap items-center gap-2">
        <FolderArrows trail={trail} busy={listing === undefined} onMove={navigate} />
        {parts.map((part, i) => {
          const ancestor = "/" + parts.slice(0, i + 1).join("/")
          return ancestor === folder
            ? <span key={ancestor} aria-current="location" className="break-all font-mono text-sm">/{part}</span>
            : <Button key={ancestor} variant="link" size="sm" aria-label={ancestor}
                className="h-auto max-w-full whitespace-normal break-all p-0 font-mono"
                onClick={() => navigate(ancestor)}>/{part}</Button>
        })}
        <Button size="sm" variant="outline" aria-label={t("actions.refresh") + " " + folder}
          disabled={listing === undefined} onClick={() => navigate(folder)}><RefreshCw className="h-4 w-4" /></Button>
        <Input type="search" autoComplete="off" spellCheck={false} maxLength={128}
          className="h-8 sm:ml-auto sm:w-64" value={filter} onChange={event => {
            setTrail({ ...trail, filter: event.target.value })
            if (!selected.toLowerCase().includes(event.target.value.toLowerCase())) setSelected("")
          }} aria-label={t("vmLxc.files.filterFolder")} placeholder={t("vmLxc.files.filterFolder")} />
      </div>
      <FolderLocation key={"location:" + folder} root="/var/log" folder={folder} busy={listing === undefined} onOpen={navigate} />
      {listing === null ? <p role="alert" className="text-sm text-destructive">{t("vmLxc.files.error")}</p>
        : !entries ? <p role="status">{t("app.loading")}</p>
        : !entries.length && !selected ? <p role="status">{t(listing?.length ? "vmLxc.files.noMatches" : "vmLxc.files.empty")}</p>
        : <div className="grid gap-2 md:grid-cols-[14rem_minmax(0,1fr)]">
          <div key={folder} className="max-h-40 overflow-auto rounded border bg-card p-1 md:max-h-96">
            {entries.map(({ name, directory }) => <button key={name} aria-label={folder + "/" + name}
              aria-pressed={directory ? undefined : selected === name}
              onClick={() => directory ? navigate(folder + "/" + name) : setSelected(selected === name ? "" : name)}
              className="block w-full break-all rounded px-2 py-2 text-left font-mono text-xs hover:bg-muted aria-pressed:bg-muted aria-pressed:text-primary">
              {directory && <FolderOpen className="mr-2 inline h-4 w-4" />}{name}{directory && "/"}
            </button>)}
          </div>
          {selected && <div className="min-w-0 overflow-hidden rounded border bg-card">
            <p className="break-all px-3 pt-2 font-mono text-xs">{path}</p>
            <Preview key={path} file={{ key: "log-" + selected.slice(0, -4), path }} vmid={vmid} vmJournal={false}
              endpoint={endpoint} readBody={JSON.stringify({ action: "read", instance, path })} />
          </div>}
        </div>}
    </DialogContent>
  </Dialog>
}

function ConfigBrowser({ vmid, instance }: { vmid: number, instance: string }) {
  const t = useT()
  const [trail, setTrail] = useState(closedFolder)
  const { path: folder, filter } = trail
  const [listing, setEntries] = useState<ConfigFolder[]>([])
  const query = filter.toLowerCase()
  const entries = listing.filter(entry => entry.name.toLowerCase().includes(query))
  const noMatches = listing.length > 0 && !entries.length
  const parts = folder.split("/").slice(1)
  const [file, setFile] = useState<ConfigFile>()
  const [files, setFiles] = useState<ConfigFile[]>([])
  const active = file?.path
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<"timeout" | "failed">()
  const endpoint = `/api/lxc/${vmid}/config-files`
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])

  async function load(target: string | -1 | 1, directory: boolean) {
    if (pending.current) return
    const path = typeof target === "string" ? target : visitFolder(trail, target).path
    setError(undefined)
    const existing = files.find(item => item.path === path)
    if (!directory && existing) {
      setFile(existing)
      return
    }
    setBusy(true)
    const request = new AbortController()
    pending.current = request
    try {
      const body = JSON.stringify({ action: directory ? "list" : "read", instance, path })
      if (directory) {
        const { entries } = await configRequest<{ entries: ConfigFolder[] }>(endpoint, body, request)
        if (request.signal.aborted) return
        setEntries(entries.sort((a, b) => Number(b.directory) - Number(a.directory) || a.name.localeCompare(b.name)))
        setTrail(current => visitFolder(current, target))
      } else {
        const { text, revision } = await configRequest<ConfigFile>(endpoint, body, request)
        if (request.signal.aborted) return
        const opened = { path, text, revision }
        setFiles(previous => [...previous, opened])
        setFile(opened)
      }
    } catch {
      setError(request.signal.aborted ? "timeout" : "failed")
    } finally {
      pending.current = null
      setBusy(false)
    }
  }

  const failure = error && <p role="alert" className="text-sm text-destructive">
    {error === "timeout" ? t("vmLxc.files.configTimeout", { seconds: FILE_REQUEST_TIMEOUT / 1000 }) : t("vmLxc.files.configError")}
  </p>
  const toggle = (<div className="flex flex-wrap items-center gap-2">
      <Button size="sm" variant="outline" disabled={busy} aria-expanded={!!folder}
        onClick={() => {
          if (!folder) return void load("/etc", true)
          setTrail(closedFolder)
          setEntries([])
          setError(undefined)
        }}>
        <FolderOpen className="mr-2 h-4 w-4" />{t("vmLxc.files.browse")}
      </Button>
      <LogBrowser vmid={vmid} instance={instance} />
      {busy && <span role="status" className="ml-2 text-sm">{t("app.loading")}</span>}
      {failure}
  </div>)

  const browser = <div className="rounded border bg-card p-3">
        <p className="text-xs text-muted-foreground">{t("vmLxc.files.configHint")}</p>
        {!busy && <FolderSearch key={"search:" + folder} endpoint={endpoint} instance={instance} folder={folder}
          canOpen={path => files.length < 8 || files.some(f => f.path === path)} onOpen={path => load(path, false)} />}
        <div className="my-2 flex flex-wrap items-center gap-2">
          <FolderArrows trail={trail} busy={busy} onMove={step => load(step, true)} />
          {folder !== "/etc" && <Button size="sm" variant="outline" disabled={busy}
            onClick={() => load(folder.slice(0, folder.lastIndexOf("/")), true)}>..</Button>}
          {parts.map((part, i) => {
            const path = "/" + parts.slice(0, i + 1).join("/")
            return path === folder
              ? <span key={path} aria-current="location" className="break-all font-mono text-sm">/{part}</span>
              : <Button key={path} variant="link" size="sm" disabled={busy} aria-label={path}
                  className="h-auto max-w-full whitespace-normal break-all p-0 font-mono"
                  onClick={() => load(path, true)}>/{part}</Button>
          })}
          <Button size="sm" variant="outline" disabled={busy} aria-label={t("actions.refresh") + " " + folder}
            onClick={() => load(folder, true)}><RefreshCw className="h-4 w-4" /></Button>
          <Input type="search" autoComplete="off" spellCheck={false} maxLength={128}
            className="h-8 sm:ml-auto sm:w-64" value={filter} onChange={event => setTrail({ ...trail, filter: event.target.value })}
            aria-label={t("vmLxc.files.filterFolder")} placeholder={t("vmLxc.files.filterFolder")} />
        </div>
        <FolderLocation key={"location:" + folder} root="/etc" folder={folder} busy={busy} onOpen={path => load(path, true)} />
        {noMatches && <span role="status" className="text-sm">{t("vmLxc.files.noMatches")}</span>}
        <div key={folder} className={noMatches ? "hidden" : "grid max-h-56 gap-1 overflow-auto sm:grid-cols-2 lg:grid-cols-3"}>
          {!entries.length && <span className="text-sm">{t("vmLxc.files.empty")}</span>}
          {entries.map(entry => <button key={entry.name} disabled={busy ||
              (!entry.directory && files.length >= 8 && !files.some(f => f.path === folder + "/" + entry.name))}
            onClick={() => load(folder + "/" + entry.name, entry.directory)}
            className="break-all rounded px-2 py-1 text-left font-mono text-xs hover:bg-muted">
            {entry.directory && <FolderOpen className="mr-2 inline h-4 w-4" />}{entry.name}{entry.directory && "/"}
          </button>)}
        </div>
      </div>

  return (
    <div className="space-y-2">
      {toggle}
      {folder && !active && browser}
      {files.map(file => <CopyEditor key={file.path} text={file.text} path={file.path}
        download={copy => {
          if (window.confirm(t("vmLxc.files.confirmCopy", { path: file.path }))) {
            saveLocal(copy, "text/plain", `ct-${vmid}-${file.path.split("/").pop()}-copy.txt`)
          }
        }}
        tabs={{ active: active === file.path, busy, controls: <>
          <div className="flex flex-wrap gap-1">
            {files.map(tab => <Button key={tab.path} size="sm" variant="outline"
              className="h-auto max-w-full whitespace-normal break-all aria-pressed:border-blue-500 aria-pressed:bg-blue-500/10"
              disabled={busy} aria-pressed={tab.path === active} onClick={() => setFile(tab)}>
              {tab.path}
            </Button>)}
          </div>
          <FolderPane count={files.length}>
            {busy && <span role="status">{t("app.loading")}</span>}
            {browser}
          </FolderPane>
          {failure}
        </> }}
        config={{
          vmid, close: () => {
            const remaining = files.filter(item => item !== file)
            setFiles(remaining)
            setFile(remaining.at(-1))
          },
          save: async text => {
            const body = JSON.stringify({ action: "save", path: file.path, instance, revision: file.revision, text })
            const request = new AbortController()
            pending.current = request
            const result = await configRequest<ConfigFile & { backup: string }>(endpoint, body, request)
              .finally(() => { pending.current = null })
            if (request.signal.aborted) throw request.signal.reason
            const saved = { path: file.path, text: result.text, revision: result.revision }
            setFiles(previous => previous.map(item => item === file ? saved : item))
            setFile(current => current === file ? saved : current)
            return result.backup
          },
        }} />)}
    </div>
  )
}

function CopyEditor({ text, path, download, config, tabs }: {
  tabs?: { active: boolean, busy: boolean, controls: React.ReactNode }
  text: string, path: string, download?: (copy: string) => void,
  config?: { vmid: number, close: () => void, save: (text: string) => Promise<string> }
}) {
  const t = useT()
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState(false)
  const [rejected, setRejected] = useState(false)
  const [backup, setBackup] = useState("")

  async function save() {
    if (!config || saving || saveError || copy === undefined || copy === text ||
        !window.confirm(t("vmLxc.files.confirmSave", { vmid: config.vmid, path }))) return
    setSaving(true)
    setRejected(false)
    setBackup("")
    try {
      setBackup(await config.save(copy))
      setComparing(false)
    } catch (error) {
      // A 400 is refused before the guest is contacted, so the draft can be corrected.
      if ((error as { status?: number })?.status === 400) setRejected(true)
      else setSaveError(true)
    } finally {
      setSaving(false)
    }
  }

  const [comparing, setComparing] = useState(false)
  const [copy, setCopy] = useState<string | undefined>(config ? text : undefined)
  const [find, setFind] = useState("")
  const [replacement, setReplacement] = useState("")
  const [current, setCurrent] = useState(-1)
  const editor = useRef<HTMLTextAreaElement>(null)
  const replaced = useRef<[number, number] | undefined>(undefined)
  const paint = useRef<HTMLPreElement>(null)
  const lines = useMemo(() => copy === undefined ? undefined : configLines(copy), [copy])
  const numbers = useRef<HTMLPreElement>(null)
  const changes = useMemo(() => comparing && copy !== undefined ? copyChanges(text, copy) : undefined, [comparing, text, copy])
  const matches = useMemo(() => copyMatches(copy ?? "", find), [copy, find])
  const result = copy === undefined ? undefined : replaceInCopy(copy, find, replacement)
  const at = matches[current]
  const selected = at === undefined || copy === undefined ? undefined : replaceInCopy(copy, find, replacement, at)

  const [line, setLine] = useState("")
  const lineCount = useMemo(() => copy?.split("\n").length ?? 0, [copy])
  const validLine = /^[1-9][0-9]*$/.test(line) && Number(line) <= lineCount

  function jump() {
    const field = editor.current
    if (!field || saving || !validLine) return
    const index = Number(line) - 1
    let start = 0
    for (let i = 0; i < index; i++) start = field.value.indexOf("\n", start) + 1
    replaced.current = undefined
    setCurrent(-1)
    // Keep the draft intact if the next keystroke inserts text.
    field.focus()
    field.setSelectionRange(start, start)
    field.scrollLeft = 0
    centerLine(field, index)
  }

  function centerLine(field: HTMLTextAreaElement, index: number) {
    field.scrollTop = index * parseFloat(getComputedStyle(field).lineHeight) - field.clientHeight / 2
  }

  function move(step: number, focus = true) {
    const field = editor.current
    if (!field || !matches.length) return
    const index = stepMatch(matches, current, step, replaced.current)
    replaced.current = undefined
    const at = matches[index]
    field.setSelectionRange(at, at + find.length)
    // From the search field, Enter would otherwise type over the selected match.
    if (focus) field.focus()
    // setSelectionRange doesn't reveal offscreen matches. Lines never wrap;
    // measure the prefix with the editor font so tabs and wide glyphs count.
    const prefix = field.value.slice(0, at)
    const style = getComputedStyle(field)
    const measure = document.createElement("span")
    Object.assign(measure.style, { position: "fixed", visibility: "hidden", whiteSpace: "pre",
      font: style.font, tabSize: style.tabSize })
    measure.textContent = prefix.slice(prefix.lastIndexOf("\n") + 1)
    document.body.append(measure)
    field.scrollLeft = measure.offsetWidth - field.clientWidth / 3
    measure.remove()
    centerLine(field, prefix.split("\n").length - 1)
    setCurrent(index)
  }

  function changeCopy(value: string, range?: [number, number]) {
    if (saving) return
    setRejected(false)
    replaced.current = range
    setCopy(value)
    setCurrent(-1)
  }

  // The modal keeps the guest selector and refresh controls out of reach.
  // Browser navigation must also account for inactive, unsaved tabs.
  const dirty = copy !== undefined && copy !== text
  useEffect(() => {
    if (!dirty && !saving) return
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = true
    }
    window.addEventListener("beforeunload", warn)
    return () => window.removeEventListener("beforeunload", warn)
  }, [dirty, saving])

  // The dialog unmounts between tabs. Keep the selection and viewport with
  // this draft so a selected match stays visible when the user comes back.
  const position = useRef<Pick<HTMLTextAreaElement,
    "selectionStart" | "selectionEnd" | "selectionDirection" | "scrollTop" | "scrollLeft">>()
  const rememberPosition = useMemo(() => (pane: HTMLDivElement | null) => {
    const field = editor.current
    if (!field) return
    if (!pane) {
      const { selectionStart, selectionEnd, selectionDirection, scrollTop, scrollLeft } = field
      position.current = { selectionStart, selectionEnd, selectionDirection, scrollTop, scrollLeft }
    } else if (position.current) {
      const { selectionStart, selectionEnd, selectionDirection, scrollTop, scrollLeft } = position.current
      field.setSelectionRange(selectionStart, selectionEnd, selectionDirection)
      field.scrollTo(scrollLeft, scrollTop)
    }
  }, [])

  // Keep the draft and revision in this editor only. Unmount its dialog
  // while another file is active, and discard the state when the tab closes.
  if (tabs && !tabs.active) return null
  return (
    <Dialog open={copy !== undefined} onOpenChange={open => {
      if (saving || tabs?.busy) return
      if (!open && copy !== text && !window.confirm(t("vmLxc.files.discard"))) return
      setComparing(false)
      if (!open && config) return config.close()
      setCopy(open ? text : undefined)
      setCurrent(-1)
      replaced.current = undefined
      setFind("")
      setLine("")
      setReplacement("")
    }}>
      {!config && <DialogTrigger asChild>
        <Button size="sm" variant="outline" className="h-8">{t("vmLxc.files.editCopy")}</Button>
      </DialogTrigger>}
      <DialogContent className={tabs
        ? "max-h-[95dvh] w-[96vw] max-w-7xl grid-cols-1 overflow-auto lg:grid-cols-[minmax(16rem,28%)_minmax(0,1fr)]"
        : "max-h-[95dvh] w-[96vw] max-w-3xl overflow-auto"}>
        {tabs && <fieldset className="min-w-0 pr-5 lg:border-r lg:pr-4" disabled={saving}>{tabs.controls}</fieldset>}
        <div className="grid grid-cols-1 min-w-0 content-start gap-4">
        <DialogTitle className="break-all pr-6">{path}</DialogTitle>
        <DialogDescription role={rejected ? "alert" : undefined} className={rejected ? "text-destructive" : undefined}>
          {t(config ? "vmLxc.files.configHint" : "vmLxc.files.copyHint")}
        </DialogDescription>
        {backup && <p role="status" className="break-all text-sm">{t("vmLxc.files.saved", { backup })}</p>}
        {config && !saving && !saveError && copy === text && !comparing &&
          <ConfigHistory vmid={config.vmid} path={path} onLoad={value => {
            changeCopy(value)
            setComparing(value !== text && copyChanges(text, value) !== null)
          }} />}
        {saveError && <p role="alert" className="text-sm text-destructive">{t("vmLxc.files.saveError")}</p>}
        <div className={comparing ? "hidden" : "flex flex-wrap gap-2"}>
          <Input className="min-w-32 flex-1" value={find} onChange={e => { setFind(e.target.value); setCurrent(-1); replaced.current = undefined }}
            onKeyDown={e => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                e.preventDefault()
                move(e.shiftKey ? -1 : 1, false)
              }
            }}
            aria-label={t("vmLxc.files.exact")} placeholder={t("vmLxc.files.exact")}
            autoComplete="off" autoCapitalize="off" spellCheck={false} maxLength={256} />
          <Button size="icon" variant="outline" disabled={!matches.length}
            aria-label={t("vmLxc.files.previous")} title={t("vmLxc.files.previous")} onClick={() => move(-1)}>
            <ChevronUp className="h-4 w-4" />
          </Button>
          <Button size="icon" variant="outline" disabled={!matches.length}
            aria-label={t("vmLxc.files.next")} title={t("vmLxc.files.next")} onClick={() => move(1)}>
            <ChevronDown className="h-4 w-4" />
          </Button>
          <span role="status" className="self-center text-xs tabular-nums text-muted-foreground">
            {find && (!matches.length ? t("vmLxc.files.noMatches") : current >= 0 &&
              t("vmLxc.files.match", { current: current + 1, total: matches.length }))}
          </span>
          <div className="flex items-center gap-1">
            <Input className="w-24 bg-background" inputMode="numeric" autoComplete="off"
              aria-label={t("vmLxc.files.goLine")} placeholder={`1–${lineCount}`} aria-invalid={!!line && !validLine}
              disabled={saving} value={line} onChange={event => setLine(event.target.value)}
              onKeyDown={event => {
                if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  jump()
                }
              }} />
            <Button variant="outline" disabled={saving || !validLine} onClick={jump}>{t("vmLxc.files.goLine")}</Button>
          </div>
        </div>
        <div className={comparing ? "hidden" : "flex flex-wrap gap-2"}>
          <Input className="min-w-32 flex-1" value={replacement} onChange={e => setReplacement(e.target.value)}
            aria-label={t("vmLxc.files.with")} placeholder={t("vmLxc.files.with")}
            autoComplete="off" autoCapitalize="off" spellCheck={false} maxLength={256} />
          <Button variant="outline" disabled={selected == null || selected === copy}
            onClick={() => { if (selected != null) changeCopy(selected, [at, at + replacement.length]) }}>{t("vmLxc.files.replaceOne")}</Button>
          <Button variant="outline" disabled={result == null || result === copy}
            onClick={() => { if (result != null) changeCopy(result) }}>{t("vmLxc.files.replace")}</Button>
        </div>
        {config && !saving && !saveError && copy === text && !comparing &&
          <PbsPreview vmid={config.vmid} path={path} text={text} onLoad={value => {
            changeCopy(value)
            setComparing(copyChanges(text, value) !== null)
          }} />}
        {!comparing && result === null && <p role="alert">{t("vmLxc.files.replace")} · {t("vmLxc.files.tooLong")}</p>}
        {changes === null && <p role="alert">{t("vmLxc.files.compareLimit")}</p>}
        {changes && (
          <div className="min-w-0 space-y-2">
            <p className="text-sm">{t("vmLxc.files.compareHint")}</p>
            <pre tabIndex={0} aria-label={t("vmLxc.files.compare")}
              className="h-[42dvh] overflow-auto rounded border bg-card p-2 text-sm leading-6">
              {changes.map(({ added, number, line }, index) => (
                <span key={index} className={added ? "text-green-700 dark:text-green-300" : "text-red-700 dark:text-red-300"}>
                  {added ? "+" : "-"}{number} {line}{"\n"}
                </span>
              ))}
            </pre>
          </div>
        )}
        <div ref={tabs && !comparing ? rememberPosition : undefined}
          className={comparing ? "hidden" : "flex h-[42dvh] min-w-0 overflow-hidden rounded border font-mono text-sm leading-6"}>
          <pre aria-hidden ref={numbers} className="overflow-hidden bg-muted px-2 py-2 text-right text-muted-foreground">
            {Array.from({ length: lineCount }, (_, i) => i + 1).join("\n")}
          </pre>
          <div className="relative min-w-0 flex-1 overflow-hidden bg-background">
            <pre aria-hidden ref={paint} className="pointer-events-none absolute inset-0 whitespace-pre p-2 forced-colors:hidden">
              {lines?.map(({ tone, prefix, rest }, i) => (
                <span key={i}>
                  <span className={tone === "comment" ? "text-muted-foreground" : tone === "section"
                    ? "text-purple-700 dark:text-purple-300" : "text-blue-700 dark:text-blue-300"}>{prefix}</span>
                  {rest}{i < lines.length - 1 ? "\n" : ""}
                </span>
              ))}
            </pre>
            <textarea ref={editor} aria-label={t("vmLxc.files.editCopy")} className={`relative block h-full w-full resize-none bg-transparent p-2 ${lines ? "text-transparent caret-foreground selection:bg-blue-600 selection:text-white forced-colors:text-foreground" : ""}`}
              disabled={saving} value={copy ?? ""} spellCheck={false} autoComplete="off" autoCapitalize="off" wrap="off" maxLength={65536}
              onScroll={e => {
                const { scrollLeft, scrollTop } = e.currentTarget
                if (numbers.current) numbers.current.scrollTop = scrollTop
                if (paint.current) paint.current.style.transform = `translate(${-scrollLeft}px, ${-scrollTop}px)`
              }}
              onSelect={e => {
                const { selectionStart, selectionEnd } = e.currentTarget
                setCurrent(selectionEnd - selectionStart === find.length ? matches.indexOf(selectionStart) : -1)
              }}
              onChange={e => changeCopy(e.target.value)} />
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled={copy === text} onClick={() => setComparing(!comparing)}>
            {t(comparing ? "vmLxc.files.editCopy" : "vmLxc.files.compare")}
          </Button>
          {download && <Button variant={config ? "outline" : "default"} disabled={saving} onClick={() => { if (copy !== undefined) download(copy) }}>{t("vmLxc.files.saveCopy")}</Button>}
          {config && <Button disabled={saving || tabs?.busy || saveError || copy === text} onClick={save}>{t("actions.save")}</Button>}
        </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}

const tones = {
  error: "text-red-700 dark:text-red-300",
  warning: "text-amber-800 dark:text-amber-300",
  info: "text-sky-800 dark:text-sky-300",
  muted: "text-muted-foreground",
  plain: "",
}

type Snapshot = {
  text: string
  journal?: { service: string, priority: string, timestamp?: number, ioError?: boolean, activity?: "ssh" | "sudo" }[]
  pveTasks?: { type: string, start: number, end: number }[]
}

// Use trusted field positions, never timestamps parsed from message text.
// Filtering or a new follow snapshot can remove the last matching line.
export type JournalEvent = { start: number, line: number } & (
  { activity: "ssh" | "sudo" } | { type: string, end: number }
)

export const utc = (seconds: number) => new Date(seconds * 1000).toISOString().slice(0, 19).replace("T", " ")

function nearbyTasks({ tasks, visible, entries }: {
  tasks: NonNullable<Snapshot["pveTasks"]>
  visible: { number: number }[]
  entries: NonNullable<Snapshot["journal"]>
}) {
  return tasks.flatMap(task => {
    let line = 0
    let distance = 301
    for (const { number } of visible) {
      const stamp = entries[number - 1]?.timestamp
      if (stamp === undefined) continue
      const gap = Math.max(task.start - stamp, stamp - task.end, 0)
      if (gap < distance) {
        line = number
        distance = gap
      }
    }
    return line ? [{ ...task, line }] : []
  })
}

function TaskContext({ nearby }: { nearby: ReturnType<typeof nearbyTasks> }) {
  const t = useT()
  if (!nearby.length) return null
  return <details className="mx-3 mb-2 rounded border p-2 text-xs">
    <summary className="cursor-pointer font-medium">{t("vmLxc.files.nearbyTasks")} ({nearby.length})</summary>
    <p className="my-1 text-muted-foreground">{t("vmLxc.files.nearbyHint")}</p>
    <ul className="max-h-36 overflow-auto font-mono">
      {nearby.map(({ type, start, end, line }, index) =>
        <li key={index}>#{line} · {type} · {utc(start)} – {utc(end)} UTC</li>)}
    </ul>
  </details>
}

const levels = ["emergency", "alert", "critical", "error", "warning", "notice", "info", "debug"]
const journalTones = ["error", "error", "error", "error", "warning", "info", "info", "muted"] as const

// Never retain file contents across tabs, refreshes or guest changes.
function Preview({ endpoint, file, vmid, vmJournal, readBody, onTimeline }: {
  endpoint: string, file: GuestFile, vmid: number, vmJournal: boolean, readBody?: string, onTimeline?: (events: JournalEvent[]) => void
}) {
  const t = useT()
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [service, setService] = useState("")
  const [priority, setPriority] = useState("")
  const [activity, setActivity] = useState("")
  const text = snapshot?.text
  const entries = snapshot?.journal
  const [state, setState] = useState<"loading" | "ready" | "following" | "failed">("loading")
  const journal = file.key === "journal"
  const log = journal || file.path.startsWith("/var/log/")
  const following = state === "following"
  const scroller = useRef<HTMLDivElement>(null)
  const [query, setQuery] = useState("")
  const [context, setContext] = useState(false)
  const [current, setCurrent] = useState(0)
  const selected = useRef<HTMLElement>(null)
  // Filter the current snapshot before counting matches. Preserve line numbers
  // and a selected service even when it rotates out of the follow window.
  const services = useMemo(() => [...new Set([service, ...(entries ?? []).map(entry => entry.service)])]
    .filter(Boolean).sort(), [entries, service])
  const { rows, count } = useMemo(() => searchPreview(text ?? "", query, i =>
    (!service || entries?.[i]?.service === service) && (!priority || entries?.[i]?.priority === priority) &&
    (!activity || (activity === "access" ? !!entries?.[i]?.activity : entries?.[i]?.activity === activity))),
    [text, query, service, priority, activity, entries])
  const index = count ? current % count : 0
  useEffect(() => {
    if (following && !query && scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight
    // Scroll only the pane to the match, not the dialog that contains it.
    const pane = scroller.current, mark = selected.current
    if (!pane || !mark) return
    const p = pane.getBoundingClientRect(), m = mark.getBoundingClientRect()
    if (m.top < p.top) pane.scrollTop -= p.top - m.top
    else if (m.bottom > p.top + pane.clientHeight) pane.scrollTop += m.bottom - p.top - pane.clientHeight
    if (m.left < p.left) pane.scrollLeft -= p.left - m.left
    else if (m.right > p.left + pane.clientWidth) pane.scrollLeft += m.right - p.left - pane.clientWidth
  }, [index, query, context, following, text, service, priority, activity])

  function move(step: number) {
    if (count) setCurrent(index => (index + step + count) % count)
  }

  useEffect(() => {
    if (state !== "loading" && !following) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    let timeout: number
    function stopIfHidden() {
      if (following && document.hidden) {
        controller.abort()
        setState("ready")
      }
    }
    async function read() {
      stopIfHidden()
      if (signal.aborted) return
      timeout = window.setTimeout(() => {
        controller.abort()
        setSnapshot(undefined)
        setState("failed")
      }, FILE_REQUEST_TIMEOUT)
      try {
        const result = await fetchApi<Snapshot>(endpoint, readBody ? { signal, method: "POST", body: readBody } : { signal })
        if (signal.aborted) return
        if (readBody && typeof result?.text !== "string") throw new Error()
        setSnapshot(result)
        // The API returns a bounded snapshot. Replace it, including on
        // rotation, and never overlap reads or append duplicate lines.
        if (following) timer = window.setTimeout(read, 5000)
        else setState("ready")
      } catch {
        if (!signal.aborted) {
          setSnapshot(undefined)
          setState("failed")
        }
      } finally {
        window.clearTimeout(timeout)
      }
    }
    document.addEventListener("visibilitychange", stopIfHidden)
    void read()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.clearTimeout(timeout)
      document.removeEventListener("visibilitychange", stopIfHidden)
    }
  }, [endpoint, readBody, following, state])

  const visible = useMemo(() => query && !context ? rows.filter(row => row.offsets.length) : rows, [query, context, rows])
  const nearby = useMemo(() => entries && snapshot?.pveTasks
    ? nearbyTasks({ tasks: snapshot.pveTasks, visible, entries }) : [], [snapshot, visible, entries])

  // Only share labels and positions with the board. A filter, rotation,
  // failed follow or unmount must also remove the old activity.
  useEffect(() => {
    if (!onTimeline || !entries) return
    const events: JournalEvent[] = [...nearby]
    for (const { number } of visible) {
      const entry = entries[number - 1]
      if (entry?.activity && entry.timestamp !== undefined) {
        events.push({ activity: entry.activity, start: entry.timestamp, line: number })
      }
    }
    onTimeline(events)
    return () => onTimeline([])
  }, [onTimeline, entries, nearby, visible])

  if (state === "failed") return <p role="alert" className="p-4 text-sm text-destructive">{t(vmJournal ? "vmLxc.files.vmError" : "vmLxc.files.error")}</p>
  if (text === undefined) return <p role="status" className="p-4 text-sm">{t("app.loading")}</p>
  const guest = vmJournal ? "vm" : "ct"
  const filename = `${guest}-${vmid}-${file.key.replace(/[^a-z0-9_-]/gi, "")}`
  function download(copy?: string) {
    saveLocal(copy ?? visible.map(row => row.line).join("\n"), "text/plain", `${filename}-${copy === undefined ? "preview" : "copy"}.txt`)
  }
  function exportJournal() {
    if (!entries || !visible.length || !window.confirm(t("vmLxc.files.confirmExport"))) return
    saveLocal(journalExport(guest, vmid, visible, entries), "application/json", `${filename}-preview.json`)
  }
  const label = t(context ? "vmLxc.files.find" : "vmLxc.files.filter")
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 p-3">
        <span className="text-xs text-muted-foreground">
          {t(journal ? "vmLxc.files.journal" : log ? "vmLxc.files.last" : "vmLxc.files.first")}
        </span>
        <div className="flex items-center gap-1">
          {!log && <CopyEditor text={text} path={file.path} download={download} />}
          {log && (
            <Button size="sm" variant="outline" aria-pressed={following} onClick={() => setState(following ? "ready" : "following")}
              className="h-8 gap-1.5 aria-pressed:border-blue-500 aria-pressed:bg-blue-500/10">
              {following ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
              {t(following ? "vmLxc.consoleLog.pause" : "vmLxc.consoleLog.follow")}
            </Button>
          )}
          {journal && entries && (
            <Button size="sm" variant="outline" className="h-8" onClick={exportJournal} disabled={!visible.length}
              aria-label={`${t("vmLxc.files.download")} (JSON)`} title={`${t("vmLxc.files.download")} (JSON)`}>
              <Download className="mr-1 h-4 w-4" />JSON
            </Button>
          )}
          <Button size="icon" variant="outline" className="h-8 w-8" onClick={() => download()} disabled={!visible.length}
            aria-label={t("vmLxc.files.download")} title={t("vmLxc.files.download")}>
            <Download className="h-4 w-4" />
          </Button>
        </div>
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
      {journal && entries && (
        <div className="flex flex-wrap gap-2 px-3 pb-2">
          <OptionSelect ariaLabel={t("systemLogs.filters.byService")} className="h-8 min-w-0 max-w-full sm:w-56"
            value={service && ":" + service} onChange={value => { setService(value.slice(1)); setCurrent(0) }}
            options={[{ value: "", label: t("systemLogs.filters.allServices") },
              ...services.map(name => ({ value: ":" + name, label: name }))]} />
          <OptionSelect ariaLabel={t("systemLogs.filters.byLevel")} className="h-8 min-w-0 max-w-full sm:w-44"
            value={priority} onChange={value => { setPriority(value); setCurrent(0) }}
            options={[{ value: "", label: t("systemLogs.filters.allLevels") },
              ...levels.map((level, value) => ({ value, label: t(`systemLogs.levels.${level}`) }))]} />
          <OptionSelect ariaLabel={t("vmLxc.files.byActivity")} className="h-8 min-w-0 max-w-full sm:w-52"
            value={activity} onChange={value => { setActivity(value); setCurrent(0) }}
            options={[{ value: "", label: t("vmLxc.files.allActivity") },
              { value: "access", label: t("vmLxc.files.sshAndSudo") },
              { value: "ssh", label: t("vmLxc.files.sshAccepted") },
              { value: "sudo", label: t("vmLxc.files.sudoCommand") }]} />
        </div>
      )}
      {query && (
        <div className="flex flex-wrap items-center gap-1 px-3 pb-2">
          <Button size="sm" variant="outline" aria-pressed={context} onClick={() => setContext(!context)}
            className="mr-auto h-8 text-xs aria-pressed:border-blue-500 aria-pressed:bg-blue-500/10">
            {t("vmLxc.files.context")}
          </Button>
          <span role="status" className="text-xs tabular-nums text-muted-foreground">
            {count ? t("vmLxc.files.match", { current: index + 1, total: count }) : t("vmLxc.files.noMatches")}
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
      {journal && <TaskContext nearby={nearby} />}
      {journal && visible.some(row => entries?.[row.number - 1]?.ioError) && (
        <p className="px-3 pb-2 text-xs text-muted-foreground">{t("vmLxc.files.ioHint")}</p>
      )}
      {journal && visible.some(row => entries?.[row.number - 1]?.activity) && (
        <p className="px-3 pb-2 text-xs text-muted-foreground">{t("vmLxc.files.activityHint")}</p>
      )}
      <div ref={scroller} className="max-h-96 overflow-auto bg-muted/40 py-2" tabIndex={0} role="region" aria-label={file.path}>
        {!rows.length && <p className="p-2 text-sm text-muted-foreground">{t("vmLxc.files.noLines")}</p>}
        {visible.map(({ number, line, first, offsets }) => {
          // A single repeated character can have 65,536 matches. Only the
          // current one needs an element, and guest data remains plain text.
          const start = offsets[index - first]
          const field = start === undefined && previewPrefix(file.key, line, entries?.[number - 1]?.service)
          const entry = entries?.[number - 1]
          const level = entry?.priority
          const tone = entries ? (level ? journalTones[Number(level)] : "plain") : previewTone(line, log)
          return (
            <div className="flex font-mono text-xs leading-5" key={number}>
              <span aria-hidden className="w-12 shrink-0 select-none pr-3 text-right text-muted-foreground">{number}</span>
              {entry?.ioError && (
                <span className="mr-2 shrink-0 rounded bg-destructive/10 px-1 font-semibold text-destructive">
                  {t("vmLxc.files.ioError")}
                </span>
              )}
              {entry?.activity && (
                <span className="mr-2 shrink-0 rounded bg-primary/10 px-1 font-semibold text-primary">
                  {t(entry.activity === "ssh" ? "vmLxc.files.sshAccepted" : "vmLxc.files.sudoCommand")}
                </span>
              )}
              <span className={`whitespace-pre pr-3 ${tones[tone]}`}>
                {start !== undefined ? (
                  <>{line.slice(0, start)}<mark ref={selected} className="bg-primary text-primary-foreground">
                    {line.slice(start, start + query.length)}
                  </mark>{line.slice(start + query.length)}</>
                ) : field ? (
                  <>{line.slice(0, field.start)}<span className="text-violet-700 dark:text-violet-300">
                    {line.slice(field.start, field.end)}
                  </span>{line.slice(field.end)}</>
                ) : line}
              </span>
            </div>
          )
        })}
      </div>
    </>
  )
}

// The picker and the guest panel both disable Refresh while loading. Release it
// on timeout, but ignore a late response after a retry, guest change or close.
export function readFileInventory<T>(path: string, timeoutMs: number, loaded: (value: T) => void, failed: () => void) {
  const controller = new AbortController()
  const { signal } = controller
  const timer = window.setTimeout(() => {
    controller.abort()
    failed()
  }, timeoutMs)
  fetchApi<T>(path, { signal }).then(value => {
    if (!signal.aborted) loaded(value)
  }).catch(() => { if (!signal.aborted) failed() }).finally(() => window.clearTimeout(timer))
  return () => {
    window.clearTimeout(timer)
    controller.abort()
  }
}

export function LxcFilesPanel({ vmid, vmJournal = false }: { vmid: number, vmJournal?: boolean }) {
  const t = useT()
  const [listing, setListing] = useState<Listing>()
  const [failed, setFailed] = useState(false)
  const lastInstance = useRef("")
  const activeTab = useRef<HTMLDivElement>(null)
  const [{ opened, active }, setTabs] = useState<FileTabs>({ opened: [], active: "" })
  const [revision, setRevision] = useState(0)
  const base = vmJournal ? `/api/qemu/${vmid}/journal` : `/api/lxc/${vmid}/files`

  useEffect(() => {
    return readFileInventory<Listing>(base, FILE_REQUEST_TIMEOUT, result => {
      if (lastInstance.current !== result.instance) {
        setTabs({ opened: [], active: "" })
      } else {
        const available = new Set(result.files.map(file => file.key))
        setTabs(prev => keepTabs(prev, key => available.has(key)))
      }
      lastInstance.current = result.instance
      setListing(result)
    }, () => setFailed(true))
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
    <PbsInstance.Provider value={listing}>
    <div className="min-w-0 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">{t(vmJournal ? "vmLxc.files.vmHint" : "vmLxc.files.hint")}</p>
        <Button size="sm" variant="outline" onClick={refresh} disabled={!listing && !failed}>
          <RefreshCw className="mr-2 h-4 w-4" />{t("actions.refresh")}
        </Button>
      </div>
      {listing?.configEditor && !vmJournal && <ConfigInstance.Provider value={listing.instance}>
        <ConfigBrowser key={listing.instance} instance={listing.instance} vmid={vmid} />
      </ConfigInstance.Provider>}
      {failed ? <p role="alert" className="text-sm text-destructive">{t(vmJournal ? "vmLxc.files.vmError" : "vmLxc.files.error")}</p>
        : !listing ? <p role="status">{t("app.loading")}</p>
        : !listing.files.length ? <p className="text-sm">{t("vmLxc.files.empty")}</p>
        : <div className="grid overflow-hidden rounded-lg border md:grid-cols-[auto_minmax(0,1fr)]">
          <div className="max-h-44 overflow-auto border-b p-1 md:max-h-none md:border-b-0 md:border-r">
            <FileFolders files={listing.files} active={active} onOpen={open} />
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
            {file ? <Preview key={file.key} file={file} vmid={vmid} vmJournal={vmJournal}
              endpoint={`${base}?key=${file.key}&instance=${listing.instance}`} />
              : <div className="flex items-center justify-center gap-2 p-6 text-sm text-muted-foreground">
                <FolderOpen className="h-4 w-4" />{t(vmJournal ? "vmLxc.files.vmSelect" : "vmLxc.files.select")}
              </div>}
          </div>
        </div>}
    </div>
    </PbsInstance.Provider>
  )
}

export { Preview as JournalPreview }
