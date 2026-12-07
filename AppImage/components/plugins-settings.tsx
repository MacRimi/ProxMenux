"use client"

import { useEffect, useState } from "react"
import { AlertTriangle, Check, Loader2, Puzzle, Settings2 } from "lucide-react"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card"
import { Switch } from "./ui/switch"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"

interface PluginSummary {
  id: string
  name: string
  version: string
  author: string
  homepage: string
  page: string
  problems: string[]
  enabled: boolean
  tab: boolean
  app: { runtime: string; port: number } | null
  icon: string
}

type Pending = Record<string, { enabled: boolean; tab: boolean }>

const ICON_PREFIX = "data:image/svg+xml;base64,"
const PAGE_LABELS: Record<string, string> = {
  overview: "navigation.overview",
  storage: "navigation.storage",
  network: "navigation.network",
  hardware: "navigation.hardware",
  vms: "navigation.virtualMachines",
  backup: "navigation.backup",
  logs: "navigation.systemLogs",
  datastores: "pbs.datastores",
}
const SWITCH_CLASS = "data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border"

export function PluginsSettings() {
  const t = useT()
  const [plugins, setPlugins] = useState<PluginSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [editMode, setEditMode] = useState(false)
  const [pending, setPending] = useState<Pending>({})
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState("")

  const load = async () => {
    try {
      const data = await fetchApi<{ plugins: PluginSummary[] }>("/api/plugins")
      setPlugins(Array.isArray(data?.plugins) ? data.plugins : [])
      setError("")
    } catch {
      setError(t("plugins.settings.loadFailed"))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const current = (plugin: PluginSummary) => pending[plugin.id] ?? { enabled: plugin.enabled, tab: plugin.tab }
  const change = (plugin: PluginSummary, field: "enabled" | "tab", value: boolean) =>
    setPending((all) => ({ ...all, [plugin.id]: { ...current(plugin), [field]: value } }))

  const cancel = () => { setPending({}); setEditMode(false) }

  const save = async () => {
    setSaving(true)
    setError("")
    try {
      for (const plugin of plugins) {
        const next = pending[plugin.id]
        if (!next || (next.enabled === plugin.enabled && next.tab === plugin.tab)) continue
        await fetchApi(`/api/plugins/${encodeURIComponent(plugin.id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(next),
        })
      }
      setPending({})
      setEditMode(false)
      setSaved(true)
      setTimeout(() => setSaved(false), 2000)
    } catch {
      setError(t("plugins.settings.saveFailed"))
    } finally {
      setSaving(false)
      await load()
    }
  }

  const changed = plugins.some((p) => pending[p.id] && (pending[p.id].enabled !== p.enabled || pending[p.id].tab !== p.tab))

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Puzzle className="h-5 w-5 text-purple-500" />
            <CardTitle>{t("plugins.settings.title")}</CardTitle>
          </div>
          {!loading && plugins.length > 0 && (
            <div className="flex items-center gap-2">
              {saved && (
                <span className="flex items-center gap-1 text-xs text-green-500">
                  <Check className="h-3.5 w-3.5" />
                  {t("status.saved")}
                </span>
              )}
              {editMode ? (
                <>
                  <button
                    className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors text-muted-foreground"
                    onClick={cancel}
                    disabled={saving}
                  >
                    {t("actions.cancel")}
                  </button>
                  <button
                    className="h-7 px-3 text-xs rounded-md bg-blue-600 hover:bg-blue-700 text-white transition-colors disabled:opacity-50 flex items-center gap-1.5"
                    onClick={save}
                    disabled={saving || !changed}
                  >
                    {saving ? <Loader2 className="h-3 w-3 animate-spin" /> : <Check className="h-3 w-3" />}
                    {t("actions.save")}
                  </button>
                </>
              ) : (
                <button
                  className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors flex items-center gap-1.5"
                  onClick={() => setEditMode(true)}
                >
                  <Settings2 className="h-3 w-3" />
                  {t("actions.edit")}
                </button>
              )}
            </div>
          )}
        </div>
        <CardDescription>{t("plugins.settings.description")}</CardDescription>
      </CardHeader>
      <CardContent className={editMode ? "bg-accent" : undefined}>
        {loading ? (
          <div className="flex items-center justify-center py-8">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        ) : plugins.length === 0 ? (
          <p className="text-sm text-muted-foreground py-2">{t("plugins.settings.empty")}</p>
        ) : (
          <div className="space-y-2">
            {plugins.map((plugin) => {
              const value = current(plugin)
              const invalid = plugin.problems.length > 0
              return (
                <div key={plugin.id} className="flex flex-col gap-3 rounded-md border border-border bg-card p-3 sm:flex-row sm:items-center">
                  <div className="flex min-w-0 flex-1 items-center gap-3">
                    {plugin.icon.startsWith(ICON_PREFIX)
                      ? <img src={plugin.icon} alt="" className="h-8 w-8 shrink-0 rounded-md" />
                      : <Puzzle className="h-8 w-8 shrink-0 text-muted-foreground" />}
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{plugin.name}</span>
                        {plugin.version && <span className="text-xs text-muted-foreground font-mono">{plugin.version}</span>}
                      </div>
                      <div className="text-xs text-muted-foreground truncate">
                        {[plugin.author, PAGE_LABELS[plugin.page] ? t(PAGE_LABELS[plugin.page]) : plugin.page,
                          plugin.app?.port ? t("plugins.settings.port", { port: plugin.app.port }) : ""]
                          .filter(Boolean).join(" · ")}
                      </div>
                      {invalid && (
                        <div className="mt-1 flex items-start gap-1 text-xs text-amber-500">
                          <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                          <span>{t("plugins.settings.invalid")}: {plugin.problems.join(", ")}</span>
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-5 sm:justify-end">
                    <label className="flex items-center gap-2 text-sm">
                      <Switch
                        checked={value.enabled}
                        disabled={!editMode || invalid}
                        onCheckedChange={(checked) => change(plugin, "enabled", checked)}
                        className={SWITCH_CLASS}
                      />
                      {t("plugins.settings.enabled")}
                    </label>
                    {plugin.app && (
                      <label className="flex items-center gap-2 text-sm">
                        <Switch
                          checked={value.tab}
                          disabled={!editMode || invalid || plugin.app.runtime !== "host"}
                          onCheckedChange={(checked) => change(plugin, "tab", checked)}
                          className={SWITCH_CLASS}
                        />
                        {t("plugins.settings.tab")}
                      </label>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
        {error && <p className="mt-3 text-sm text-red-500">{error}</p>}
      </CardContent>
    </Card>
  )
}
