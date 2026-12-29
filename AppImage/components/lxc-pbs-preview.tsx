"use client"

import { createContext, useContext, useEffect, useRef, useState } from "react"
import { useT } from "@/lib/i18n/provider"
import { fetchApi } from "../lib/api-config"
import type { GuestBackup } from "../lib/guest-backup-archives"
import { copyChanges } from "../lib/lxc-file-search"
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
  const [from, setFrom] = useState("")
  const [pair, setPair] = useState<{ to: string, changes: ReturnType<typeof copyChanges> }>()
  const [status, setStatus] = useState<"busy" | "failed" | "same">()

  useEffect(() => () => pending.current?.abort(), [])

  async function load(volid?: string) {
    if (!source?.created || pending.current) return
    const { instance, created } = source
    const controller = new AbortController()
    pending.current = controller
    const { signal } = controller
    setPair(undefined)
    setStatus("busy")
    try {
      if (volid) {
        async function read(volume: string) {
          const body = JSON.stringify({ action: "pbs", path, instance, volid: volume })
          const result = await fetchApi<{ text: string }>(`/api/lxc/${vmid}/config-files`, { method: "POST", signal, body })
          if (signal.aborted || typeof result.text !== "string") throw new Error()
          return result.text
        }
        // Both reads use the same live instance and path. Never put a
        // snapshot-to-snapshot comparison in the editable draft.
        if (from) {
          const before = await read(from)
          const after = await read(volid)
          setPair({ to: volid, changes: before === after ? [] : copyChanges(before, after) })
          setStatus(undefined)
        } else {
          const value = await read(volid)
          setStatus(value === text ? "same" : undefined)
          if (value !== text) onLoad(value)
        }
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
        setFrom("")
        setPair(undefined)
        setBackups(undefined)
        setStatus(undefined)
      }}>{t("vmLxc.files.pbs")}</Button>
    {status === "busy" && <span role="status">{t("app.loading")}</span>}
    {status === "failed" && <p role="alert">{t("vmLxc.files.pbsError")}</p>}
    {status === "same" && <p role="status">{t("vmLxc.files.pbsSame")}</p>}
    {backups && (backups.length ? <>
      {backups.length > 1 && <label className="block text-sm">
        {t("vmLxc.backups.compareFrom")}
        <select className="ml-1 max-w-full rounded border bg-card p-1" value={from} disabled={status === "busy"}
          onChange={event => {
            setFrom(event.target.value)
            setPair(undefined)
            setStatus(undefined)
          }}>
          <option value="">{t("vmLxc.backups.compareCurrent")}</option>
          {backups.map(({ volid }) => <option key={volid} value={volid}>{volid}</option>)}
        </select>
      </label>}
      <p className="text-sm text-muted-foreground">{t(from ? "vmLxc.files.pbsPair" : "vmLxc.files.pbsHint")}</p>
      <div className="flex max-h-36 flex-wrap gap-1 overflow-y-auto">
        {backups.map(({ storage, volid }) => <Button key={volid} size="sm" variant="outline"
          className="h-auto max-w-full whitespace-normal break-all" disabled={status === "busy" || from === volid}
          onClick={() => load(volid)}>{storage} · {volid.split("/").pop()}</Button>)}
      </div>
      {pair && <div className="break-all text-sm">
        <p>− {from}</p>
        <p>+ {pair.to}</p>
        {pair.changes === null ? <p role="alert">{t("vmLxc.files.compareLimit")}</p> :
          pair.changes.length === 0 ? <p role="status">{t("vmLxc.files.pbsEqual")}</p> :
          <pre tabIndex={0} aria-label={t("vmLxc.files.compare")} className="max-h-56 overflow-auto rounded border bg-card p-2">
            {pair.changes.map(({ added, number, line }, index) => (
              <span key={index} className={added ? "text-green-700 dark:text-green-300" : "text-red-700 dark:text-red-300"}>
                {added ? "+" : "-"}{number} {line}{"\n"}
              </span>
            ))}
          </pre>}
      </div>}
    </> : <p>{t("vmLxc.files.pbsEmpty")}</p>)}
  </div>
}
