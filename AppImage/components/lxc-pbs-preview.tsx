"use client"

import { createContext, useContext, useEffect, useRef, useState } from "react"
import { useT } from "@/lib/i18n/provider"
import { fetchApi } from "../lib/api-config"
import type { GuestBackup } from "../lib/guest-backup-archives"
import { Button } from "./ui/button"

export const PbsInstance = createContext<{ instance: string, created?: number } | undefined>(undefined)

// Mounted only for a clean draft. Edits and navigation cancel pending previews.
export function PbsPreview({ vmid, path, text, onLoad }: {
  vmid: number, path: string, text: string, onLoad: (value: string) => void
}) {
  const source = useContext(PbsInstance)
  const t = useT()
  const pending = useRef<AbortController | null>(null)
  const [backups, setBackups] = useState<GuestBackup[]>()
  const [status, setStatus] = useState<"busy" | "failed" | "same">()

  useEffect(() => () => pending.current?.abort(), [])

  async function load(volid?: string) {
    if (!source?.created || pending.current) return
    const { instance, created } = source
    const controller = new AbortController()
    pending.current = controller
    const { signal } = controller
    setStatus("busy")
    try {
      if (volid) {
        const body = JSON.stringify({ action: "pbs", path, instance, volid })
        const result = await fetchApi<{ text: string }>(`/api/lxc/${vmid}/config-files`, { method: "POST", signal, body })
        if (signal.aborted) return
        if (typeof result.text !== "string") throw new Error()
        setStatus(result.text === text ? "same" : undefined)
        if (result.text !== text) onLoad(result.text)
      } else {
        const result = await fetchApi<{ vmid?: number, incomplete?: boolean, backups: GuestBackup[] }>(
          `/api/vms/${vmid}/backups?fresh=1`, { signal })
        if (signal.aborted) return
        if (result.incomplete || (result.vmid != null && result.vmid !== vmid)) throw new Error()
        setBackups(result.backups.filter(b => b.type === "lxc" && b.verification !== "failed" && b.timestamp >= created &&
          b.volid.startsWith(`${b.storage}:backup/ct/${vmid}/`)))
        setStatus(undefined)
      }
    } catch {
      if (!signal.aborted) setStatus("failed")
    } finally {
      pending.current = null
    }
  }

  if (!source?.created) return null
  return <div className="space-y-1">
    <Button size="sm" variant="outline" aria-expanded={!!backups} disabled={status === "busy"}
      onClick={() => {
        if (!backups) return void load()
        setBackups(undefined)
        setStatus(undefined)
      }}>{t("vmLxc.files.pbs")}</Button>
    {status === "busy" && <span role="status">{t("app.loading")}</span>}
    {status === "failed" && <p role="alert">{t("vmLxc.files.pbsError")}</p>}
    {status === "same" && <p role="status">{t("vmLxc.files.pbsSame")}</p>}
    {backups && (backups.length ? <>
      <p className="text-sm text-muted-foreground">{t("vmLxc.files.pbsHint")}</p>
      <div className="flex max-h-36 flex-wrap gap-1 overflow-y-auto">
        {backups.map(({ storage, volid }) => <Button key={volid} size="sm" variant="outline"
          className="h-auto max-w-full whitespace-normal break-all" disabled={status === "busy"}
          onClick={() => load(volid)}>{storage} · {volid.split("/").pop()}</Button>)}
      </div>
    </> : <p>{t("vmLxc.files.pbsEmpty")}</p>)}
  </div>
}
