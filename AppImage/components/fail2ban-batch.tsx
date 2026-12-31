"use client"

import { useEffect, useRef, useState } from "react"
import { Loader2 } from "lucide-react"
import { fetchApi, getAuthToken } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import type { Choice, Inspection, ToolResult } from "./audit-lxc"
import { Button } from "./ui/button"
import { Checkbox } from "./ui/checkbox"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "./ui/dialog"

type Props = {
  inventory: Choice[]
  limit: number
  onResult: (id: number, row: ToolResult) => void
  onClose: () => void
}

// The tools API blocks every change while the installation job is running
// or its status cannot be verified. Apply this to both dialogs.
export function canChangeTools(row: Inspection) {
  return row.writable && ["missing", "inactive", "failed"].includes(row.job)
}

export function canInstallFail2ban(row: Inspection) {
  return canChangeTools(row) && ["missing", "inactive", "partial", "failed"].includes(row.fail2ban)
}

// A renewed Proxmox VE ticket keeps its account, so compare that part only.
const sessionKey = () => {
  const token = getAuthToken()
  return token?.startsWith("PVE:") ? token.split(":", 2).join(":") : token
}

// A batch is a sequence of ordinary admin requests. Each one still has its
// own identity check, reservation, transient unit and activity log entry.
export function Fail2banBatch({ inventory, limit, onResult, onClose }: Props) {
  const t = useT()
  const label = (name: string) => t(`audit.tools.${name}`)
  const [selected, setSelected] = useState<Choice[]>([])
  const [rows, setRows] = useState<Record<number, ToolResult>>({})
  const [confirm, setConfirm] = useState(false)
  const [current, setCurrent] = useState<number | null>(null)
  const [session] = useState(sessionKey)
  const running = useRef(false)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const busy = current !== null
  const eligible = selected.filter(({ vmid }) => {
    const row = rows[vmid]
    return row && "writable" in row && canInstallFail2ban(row)
  })

  async function run(action: "inspect" | "install") {
    const items = action === "inspect" ? selected : eligible
    if (running.current || !items.length || items.length > limit || (action === "install" && !confirm)) return
    running.current = true
    setConfirm(false)
    try {
      for (const { vmid, identity } of items) {
        if (!mounted.current) break
        setCurrent(vmid)
        let row: ToolResult
        try {
          if (!session || session !== sessionKey()) throw new Error("Session changed")
          row = await fetchApi<ToolResult>("/api/audit/lxc-tools", {
            method: "POST", body: JSON.stringify({ target: { vmid, identity }, action, confirm: action === "install" }),
          })
        } catch {
          row = { result: "unknown" }
        }
        if (!mounted.current) break
        setRows(old => ({ ...old, [vmid]: row }))
        onResult(vmid, row)
      }
    } finally {
      running.current = false
      if (mounted.current) setCurrent(null)
    }
  }

  function close() {
    if (running.current) return
    if (confirm) setConfirm(false)
    else onClose()
  }

  return <Dialog open onOpenChange={open => { if (!open) close() }}>
    <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
      <DialogHeader>
        <DialogTitle>{t("audit.batch.title")}</DialogTitle>
        <DialogDescription>{confirm ? label("risk") : t("audit.batch.notice")}</DialogDescription>
      </DialogHeader>
      {confirm ? <ul className="text-sm break-all">
        {eligible.map(item => <li key={item.vmid}>LXC {item.vmid} · {item.name || item.os}</li>)}
      </ul> : <fieldset disabled={busy} className="min-w-0 space-y-2">
        <legend className="text-sm">{t("audit.lxc.select", { limit: String(limit) })}</legend>
        <div className="max-h-[42vh] space-y-2 overflow-y-auto">
          {inventory.map(item => {
            const checked = selected.includes(item)
            const row = rows[item.vmid]
            return <div key={item.vmid} className="rounded-md border p-3 text-sm">
              <label className="flex items-center gap-2 break-all has-[:disabled]:opacity-50">
                <Checkbox checked={checked} disabled={busy || (!checked && selected.length >= limit)}
                  onCheckedChange={value => {
                    setSelected(value === true ? [...selected, item] : selected.filter(c => c !== item))
                    setRows(old => { const next = { ...old }; delete next[item.vmid]; return next })
                  }} />
                LXC {item.vmid} · {item.name || item.os}
                {current === item.vmid && <Loader2 role="status" aria-label={t("app.loading")} className="size-4 animate-spin" />}
              </label>
              {row && <div role="status" className="mt-1 text-muted-foreground">
                {"result" in row ? label(row.result) : <>
                  Fail2ban · {label(row.fail2ban)}
                  {!row.writable && <p>{t("audit.batch.readOnly")}</p>}
                  {row.job === "pending" && <p>{label("pending")}</p>}
                  {row.job === "unknown" && <p>{label("unknown")}</p>}
                  {row.job === "failed" && <p>{label("jobFailed")}</p>}
                </>}
              </div>}
            </div>
          })}
        </div>
      </fieldset>}
      <DialogFooter className="flex-wrap gap-2">
        <Button variant="outline" disabled={busy} onClick={close}>{t("actions.cancel")}</Button>
        {!confirm && <Button variant="outline" disabled={busy || !selected.length}
          onClick={() => run("inspect")}>{label("inspect")}</Button>}
        {!!eligible.length && <Button disabled={busy} className="h-auto whitespace-normal"
          onClick={() => confirm ? run("install") : setConfirm(true)}>{label("install")} ({eligible.length})</Button>}
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
