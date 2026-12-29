"use client"

import { useEffect, useState } from "react"
import { ArrowLeft, RefreshCw } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { LxcFilesPanel } from "./lxc-files-panel"
import { OptionSelect, type Option } from "./option-select"
import { Button } from "./ui/button"

export function LxcFilesPage() {
  const t = useT()
  const [choices, setChoices] = useState<Option[]>()
  const [selected, setSelected] = useState("")
  const [failed, setFailed] = useState(false)
  const [revision, setRevision] = useState(0)

  // No polling or automatic selection. An inventory refresh must never
  // redirect an open editor to a replacement container with the same ID.
  useEffect(() => {
    const controller = new AbortController()
    fetchApi<{ vmid: number; type: string; status: string; name: string; template?: boolean }[]>(
      "/api/vms", { signal: controller.signal }
    ).then(rows => {
      if (controller.signal.aborted) return
      const running = rows.filter(row => row.type === "lxc" && row.status === "running" &&
        !row.template && Number.isInteger(row.vmid) && row.vmid >= 100 && row.vmid <= 999999999)
      setChoices(running.sort((a, b) => a.vmid - b.vmid).map(row => ({
        value: String(row.vmid), label: `${row.vmid} · ${row.name}`,
      })))
    }).catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [revision])

  return <main className="mx-auto max-w-7xl space-y-4 p-4 md:p-8">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h1 className="text-xl font-semibold">{t("vmLxc.files.explorer")}</h1>
      <Button asChild size="sm" variant="outline">
        <a href="/"><ArrowLeft className="mr-2 h-4 w-4" />ProxMenux Monitor</a>
      </Button>
    </header>
    <div className="flex flex-wrap items-center gap-2">
      <OptionSelect ariaLabel={t("vmLxc.files.choose")} className="min-w-0 max-w-full sm:w-96"
        disabled={!choices?.length} value={selected} onChange={setSelected}
        options={[{ value: "", label: t("vmLxc.files.choose") }, ...(choices ?? [])]} />
      <Button size="sm" variant="outline" disabled={!choices && !failed} onClick={() => {
        setSelected("")
        setChoices(undefined)
        setFailed(false)
        setRevision(n => n + 1)
      }}>
        <RefreshCw className="mr-2 h-4 w-4" />{t("vmLxc.files.refreshGuests")}
      </Button>
    </div>
    {failed ? <p role="alert">{t("vmLxc.files.inventoryError")}</p>
      : !choices ? <p role="status">{t("app.loading")}</p>
      : !choices.length ? <p role="status">{t("vmLxc.files.noContainers")}</p>
      : selected ? <LxcFilesPanel key={selected} vmid={Number(selected)} />
      : <p className="text-sm text-muted-foreground">{t("vmLxc.files.pageHint")}</p>}
  </main>
}
