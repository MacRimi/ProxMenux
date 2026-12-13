"use client"

import { useEffect, useRef, useState } from "react"
import { ChartNoAxesColumn, Loader2 } from "lucide-react"
import { useAccess } from "../lib/access"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { formatBytes } from "../lib/utils"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog"
import { Progress } from "./ui/progress"

type Report = {
  scanned?: boolean
  cached_only?: boolean
  filesystem?: { used: number; total: number }
  largest?: { path: string; bytes: number }[]
  sizes?: Record<string, number>
  split_store?: boolean
  docker?: { images?: string; build?: string }
}

const errors = new Set(["stopped", "busy", "target", "agent", "vmUnavailable", "unavailable"])

export function StorageUsage({ kind = "host", vmid = 0 }: { kind?: "host" | "lxc" | "qemu"; vmid?: number }) {
  const { capabilities } = useAccess()
  const translate = useT()
  const t = (id: string) => translate(`storageAnalysis.${id}`)
  const [open, setOpen] = useState(false)
  const [report, setReport] = useState<Report>()
  const [error, setError] = useState("")
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [kind, vmid])

  if (!capabilities.admin) return null

  async function inspect(scanVm = false) {
    const controller = new AbortController()
    request.current?.abort()
    request.current = controller
    setReport(undefined)
    setError("")
    setOpen(true)
    try {
      const result = await fetchApi<Report>(`/api/storage/analysis/${kind}/${vmid}${scanVm ? "?scan=1" : ""}`, {
        method: "POST", signal: controller.signal,
      })
      if (!controller.signal.aborted) setReport(result)
    } catch (e) {
      const code = (e as { body?: { error?: string } }).body?.error || ""
      if (!controller.signal.aborted) setError(errors.has(code) ? code : "unavailable")
    }
  }

  const fs = report?.filesystem
  const maxBytes = Math.max(report?.largest?.[0]?.bytes || 0, 1)
  const sizes = Object.entries(report?.sizes ?? {})
  const docker = report?.docker
  return (
    <>
      <Button type="button" size="sm" variant="outline" className="gap-1.5 h-auto py-1.5 whitespace-normal"
        onClick={() => void inspect()}>
        <ChartNoAxesColumn className="size-4 shrink-0" />
        {t("open")}
      </Button>
      <Dialog open={open} onOpenChange={value => {
        if (!value) request.current?.abort()
        setOpen(value)
      }}>
        <DialogContent className="max-w-xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{t("title")} · {kind === "host" ? t("host") : `${kind === "lxc" ? "LXC" : "VM"} ${vmid}`}</DialogTitle>
            <DialogDescription>{t(kind === "qemu" && !report?.scanned ? "guest" : "scope")}</DialogDescription>
          </DialogHeader>
          {error ? <p role="alert" className="text-sm text-amber-500">{t(error)}</p> : !report ? (
            <p role="status" className="flex items-center gap-2 text-sm"><Loader2 className="size-4 animate-spin" />{t("loading")}</p>
          ) : (
            <div className="space-y-5 text-sm tabular-nums">
              {fs && <div>
                <div className="mb-2 flex justify-between gap-2 font-medium">
                  <span>{t("used")}</span><span>{formatBytes(fs.used)} / {formatBytes(fs.total)}</span>
                </div>
                <Progress value={Math.min(100, 100 * fs.used / fs.total)} className="h-2" />
              </div>}
              {report.cached_only && <p role="alert" className="text-amber-500">{t("vmUnavailable")}</p>}
              {(kind !== "qemu" || report.scanned) && !report.largest && <p className="text-amber-500">{t("partial")}</p>}
              {!!report.largest?.length && <section>
                <h3 className="font-semibold mb-2">{t("largest")}</h3>
                {report.largest.map(row => (
                  <div key={row.path} className="grid grid-cols-[minmax(4rem,1fr)_2fr_6rem] items-center py-1 gap-3">
                    <bdi dir="ltr" className="truncate font-mono" title={row.path}>{row.path}</bdi>
                    <div className="bg-muted h-1.5 rounded"><div className="bg-sky-500 h-full rounded"
                      style={{ width: `${row.bytes * 100 / maxBytes}%` }} /></div>
                    <span className="text-right">{formatBytes(row.bytes)}</span>
                  </div>
                ))}
              </section>}
              {!!sizes.length && <section>
                <h3 className="font-semibold mb-2">{t("detail")}</h3>
                {sizes.map(([path, bytes]) => <div key={path} className="flex justify-between gap-2 py-1">
                  <code className="break-all">{path}</code><span className="shrink-0">{formatBytes(bytes)}</span>
                </div>)}
              </section>}
              {(docker?.images || docker?.build) && <section className="rounded-lg bg-muted/50 p-3 space-y-1">
                <h3 className="font-semibold">{t("estimate")}</h3>
                {docker.images && <div className="flex justify-between"><span>{t("images")}</span>{docker.images}</div>}
                {docker.build && <div className="flex justify-between"><span>{t("build")}</span>{docker.build}</div>}
              </section>}
              {report.split_store && report.sizes?.["/var/lib/containerd"] !== undefined &&
                <p className="text-amber-500">{t("split")}</p>}
            </div>
          )}
          {kind === "qemu" && !report?.scanned && (report || error === "agent" || error === "vmUnavailable") && (
            <div className="space-y-2 text-sm">
              <p>{t("vmHint")}</p>
              <Button type="button" variant="outline" onClick={() => void inspect(true)}>{t("vmScan")}</Button>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </>
  )
}
