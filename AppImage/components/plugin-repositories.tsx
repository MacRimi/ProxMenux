"use client"

// The sources of the plugins of the Catalog, opened from the Catalog settings.

import { useEffect, useState } from "react"
import { AlertTriangle, GitBranch, Loader2, Plus, RefreshCw, Trash2 } from "lucide-react"
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./ui/dialog"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"

interface Repository {
  key: string
  url: string
  name: string
  maintainer: string
  official: boolean
  fetched_at: number
  error: string
}

interface RepositoryPlugin { repository: string; id: string; problems: string[] }

// Where the plugins of the Catalog come from: the official ones and the git
// repositories added. Adding, removing or checking one acts at once.
export function PluginRepositoriesDialog({ open, onOpenChange, onChanged }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onChanged: () => void
}) {
  const t = useT()
  const [repositories, setRepositories] = useState<Repository[]>([])
  const [items, setItems] = useState<RepositoryPlugin[]>([])
  const [loading, setLoading] = useState(true)
  const [url, setUrl] = useState("")
  const [busy, setBusy] = useState("")
  const [removing, setRemoving] = useState("")
  const [error, setError] = useState("")

  const load = async () => {
    try {
      const data = await fetchApi<{ repositories: Repository[]; plugins: RepositoryPlugin[] }>("/api/plugins/catalog")
      setRepositories(Array.isArray(data?.repositories) ? data.repositories : [])
      setItems(Array.isArray(data?.plugins) ? data.plugins : [])
    } catch {
      setError(t("plugins.repositories.loadFailed"))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { if (open) load() }, [open]) // eslint-disable-line react-hooks/exhaustive-deps

  const act = async (what: string, path: string, init: RequestInit) => {
    setBusy(what)
    setError("")
    try {
      await fetchApi(path, { headers: { "Content-Type": "application/json" }, ...init })
      onChanged()
      return true
    } catch (e) {
      setError(e instanceof Error ? e.message : t("plugins.repositories.failed"))
      return false
    } finally {
      setBusy("")
      await load()
    }
  }

  const add = async () => {
    if (await act("add", "/api/plugins/repositories", { method: "POST", body: JSON.stringify({ url: url.trim() }) })) setUrl("")
  }
  const remove = async (key: string) => {
    setRemoving("")
    await act(`remove:${key}`, `/api/plugins/repositories/${encodeURIComponent(key)}`, { method: "DELETE" })
  }
  const refresh = () => act("refresh", "/api/plugins/repositories/refresh", { method: "POST", body: "{}" })

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl w-[calc(100vw-1.5rem)] max-h-[calc(100dvh-24px)] overflow-y-auto">
        <div className="flex items-center justify-between gap-3 pr-8">
          <div className="flex items-center gap-2">
            <GitBranch className="h-5 w-5 text-purple-500" />
            <DialogTitle>{t("plugins.repositories.title")}</DialogTitle>
          </div>
          {repositories.some((r) => !r.official) && (
            <button
              className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors flex items-center gap-1.5 disabled:opacity-50"
              onClick={refresh}
              disabled={!!busy}
            >
              <RefreshCw className={`h-3 w-3 ${busy === "refresh" ? "animate-spin" : ""}`} />
              {t("plugins.repositories.refresh")}
            </button>
          )}
        </div>
        <DialogDescription>{t("plugins.repositories.description")}</DialogDescription>
        <div className="space-y-4">
        {loading ? (
          <div className="flex items-center justify-center py-8">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        ) : repositories.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("plugins.repositories.empty")}</p>
        ) : (
          <div className="space-y-2">
            {repositories.map((repo) => {
              const own = items.filter((i) => i.repository === repo.key)
              const invalid = own.filter((i) => i.problems.length > 0)
              return (
                <div key={repo.key} className="flex flex-col gap-2 rounded-md border border-border bg-card p-3 sm:flex-row sm:items-start">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{repo.name}</span>
                      {repo.official ? (
                        <span className="rounded-full border border-green-500/30 bg-green-500/10 px-2 py-0.5 text-[11px] font-semibold text-green-500">{t("plugins.repositories.official")}</span>
                      ) : (
                        <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] font-semibold text-amber-500">{t("plugins.repositories.unreviewed")}</span>
                      )}
                    </div>
                    {repo.url && <div className="text-xs text-muted-foreground font-mono break-all">{repo.url}</div>}
                    <div className="text-xs text-muted-foreground">
                      {[repo.official ? t("plugins.repositories.officialNote") : repo.maintainer, t("plugins.repositories.count", { count: own.length - invalid.length }),
                        repo.fetched_at ? t("plugins.repositories.checked", { date: new Date(repo.fetched_at * 1000).toLocaleString() }) : ""]
                        .filter(Boolean).join(" · ")}
                    </div>
                    {repo.error && (
                      <div className="mt-1 flex items-start gap-1 text-xs text-amber-500">
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                        <span>{repo.error}</span>
                      </div>
                    )}
                    {invalid.map((i) => (
                      <div key={i.id} className="mt-1 flex items-start gap-1 text-xs text-amber-500">
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                        <span>{t("plugins.repositories.invalid", { id: i.id })}: {i.problems.join(", ")}</span>
                      </div>
                    ))}
                    {removing === repo.key && (
                      <p className="mt-1 text-xs text-muted-foreground">{t("plugins.repositories.removeNote")}</p>
                    )}
                  </div>
                  {!repo.official && (
                    removing === repo.key ? (
                      <div className="flex items-center gap-2">
                        <button
                          className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors text-muted-foreground"
                          onClick={() => setRemoving("")}
                        >
                          {t("actions.cancel")}
                        </button>
                        <button
                          className="h-7 px-3 text-xs rounded-md bg-red-600 hover:bg-red-700 text-white transition-colors disabled:opacity-50"
                          onClick={() => remove(repo.key)}
                          disabled={!!busy}
                        >
                          {t("plugins.repositories.remove")}
                        </button>
                      </div>
                    ) : (
                      <button
                        className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors flex items-center gap-1.5 disabled:opacity-50"
                        onClick={() => setRemoving(repo.key)}
                        disabled={!!busy}
                      >
                        <Trash2 className="h-3 w-3" />
                        {t("plugins.repositories.remove")}
                      </button>
                    )
                  )}
                </div>
              )
            })}
          </div>
        )}

        <div className="space-y-2">
          <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs text-amber-500">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
            <span>{t("plugins.repositories.warning")}</span>
          </div>
          <div className="flex gap-2">
            <input
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://github.com/…"
              aria-label={t("plugins.repositories.address")}
              spellCheck={false}
              className="h-9 min-w-0 flex-1 rounded-md border border-border bg-background px-3 font-mono text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
            />
            <button
              className="h-9 px-3 text-sm rounded-md bg-blue-600 hover:bg-blue-700 text-white transition-colors disabled:opacity-50 flex items-center gap-1.5"
              onClick={add}
              disabled={!!busy || !url.trim().startsWith("https://")}
            >
              {busy === "add" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
              {t("plugins.repositories.add")}
            </button>
          </div>
        </div>
        {error && <p className="text-sm text-red-500">{error}</p>}
        </div>
      </DialogContent>
    </Dialog>
  )
}
