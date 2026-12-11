"use client"

import { useEffect, useState } from "react"
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from "./ui/dialog"
import { Input } from "./ui/input"
import { ScrollArea } from "./ui/scroll-area"
import { Badge } from "./ui/badge"
import { PackageOpen, Search } from "lucide-react"
import { fetchApi } from "@/lib/api-config"
import { useT } from "@/lib/i18n/provider"

interface UpgradablePackage {
  name: string
  installed: string
  version: string
  origin: string
}

interface UpdatesResponse {
  count: number
  packages: UpgradablePackage[]
}

interface AvailableUpdatesModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

// The packages the update of the host would upgrade or install, the same
// plan the overview and the health monitor count. It only shows them.
export function AvailableUpdatesModal({ open, onOpenChange }: AvailableUpdatesModalProps) {
  const t = useT()
  const [data, setData] = useState<UpdatesResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [filter, setFilter] = useState("")

  useEffect(() => {
    if (!open) {
      setFilter("")
      return
    }
    let cancelled = false
    setLoading(true)
    setError(null)
    fetchApi<UpdatesResponse>("/api/system/updates")
      .then((res) => { if (!cancelled) setData(res) })
      .catch(() => { if (!cancelled) setError(t("overview.updates.loadFailed")) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const query = filter.trim().toLowerCase()
  const packages = (data?.packages ?? []).filter((p) => !query || p.name.toLowerCase().includes(query))
  const gridCols = "grid-cols-[minmax(0,1fr)_minmax(0,1fr)] sm:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)]"

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl" onOpenAutoFocus={(e) => e.preventDefault()}>
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <PackageOpen className="h-5 w-5 text-yellow-500" />
            {t("overview.updates.title")}
            {data ? <span className="text-muted-foreground font-normal">({data.count})</span> : null}
          </DialogTitle>
          <DialogDescription className="text-xs">{t("overview.updates.description")}</DialogDescription>
        </DialogHeader>

        <div className="relative mb-2">
          <Search className="absolute left-2 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
          <Input
            placeholder={t("overview.updates.filterPlaceholder")}
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            className="pl-8 h-8 text-sm"
          />
        </div>

        {error ? (
          <div className="text-sm text-red-500 py-4">{error}</div>
        ) : (
          <ScrollArea className="h-[440px] border border-border rounded-md">
            <div
              className={`grid items-center gap-x-3 px-3 py-2 text-[10px] font-medium uppercase tracking-wider text-muted-foreground border-b border-border bg-card sticky top-0 z-10 ${gridCols}`}
            >
              <div>{t("overview.updates.package")}</div>
              <div className="hidden sm:block">{t("overview.updates.installed")}</div>
              <div>{t("overview.updates.available")}</div>
            </div>
            {packages.length === 0 && !loading ? (
              <div className="text-center py-8 text-sm text-muted-foreground">
                {data && data.count === 0 ? t("overview.updates.none") : t("overview.updates.noMatches")}
              </div>
            ) : (
              packages.map((p) => (
                <div
                  key={p.name}
                  className={`grid items-center gap-x-3 px-3 py-1.5 text-xs border-b border-border/50 ${gridCols}`}
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="font-mono truncate" title={p.name}>{p.name}</span>
                    {/* A new package, such as a new kernel, that the update installs. */}
                    {!p.installed ? (
                      <Badge variant="outline" className="shrink-0 text-[10px] px-1.5 py-0 bg-blue-500/10 text-blue-500 border-blue-500/20">
                        {t("overview.updates.new")}
                      </Badge>
                    ) : null}
                    {p.origin.toLowerCase().includes("security") ? (
                      <Badge variant="outline" className="shrink-0 text-[10px] px-1.5 py-0 bg-red-500/10 text-red-500 border-red-500/20">
                        {t("overview.updates.security")}
                      </Badge>
                    ) : null}
                  </div>
                  <div className="hidden sm:block font-mono text-muted-foreground truncate" title={p.installed}>{p.installed || "—"}</div>
                  <div className="font-mono text-foreground truncate" title={p.version}>{p.version}</div>
                </div>
              ))
            )}
          </ScrollArea>
        )}
      </DialogContent>
    </Dialog>
  )
}
