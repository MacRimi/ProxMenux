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
  vm?: boolean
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
export function Fail2banBatch({ vm = false, inventory, limit, onResult, onClose }: Props) {
  const t = useT()
  const kind = vm ? "VM" : "LXC"
  const label = (name: string) => vm && (name === "unknown" || name === "jobFailed")
    ? t(`audit.vmTools.${name}`) : t(`audit.tools.${name}`)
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
          row = await fetchApi<ToolResult>(vm ? "/api/audit/vm-tools" : "/api/audit/lxc-tools", {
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
        <DialogTitle>{t(vm ? "audit.vmTools.batch" : "audit.batch.title")}</DialogTitle>
        <DialogDescription>{confirm ? label("risk") : t(vm ? "audit.vmTools.notice" : "audit.batch.notice")}</DialogDescription>
      </DialogHeader>
      {confirm ? <ul className="text-sm break-all">
        {eligible.map(item => <li key={item.vmid}>{kind} {item.vmid} · {item.name || item.os}</li>)}
      </ul> : <fieldset disabled={busy} className="min-w-0 space-y-2">
        <legend className="text-sm">{t(vm ? "audit.vm.select" : "audit.lxc.select", { limit: String(limit) })}</legend>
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
                {kind} {item.vmid} · {item.name || item.os}
                {current === item.vmid && <Loader2 role="status" aria-label={t("app.loading")} className="size-4 animate-spin" />}
              </label>
              {row && <div role="status" className="mt-1 text-muted-foreground">
                {"result" in row ? label(row.result) : <>
                  Fail2ban · {label(row.fail2ban)}
                  {row.fail2ban === "active" && !row.bans && <p>{label("noReply")}</p>}
                  {!vm && !row.writable && <p>{t("audit.batch.readOnly")}</p>}
                  {row.job === "pending" && <p>{label("pending")}</p>}
                  {row.job === "unknown" && <p>{label("unknown")}</p>}
                  {row.job === "failed" && <p>{label("jobFailed")}</p>}
                </>}
              </div>}
            </div>
          })}
        </div>
      </fieldset>}
      {!confirm && !busy && <BanSummary vm={vm} rows={rows} />}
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

// Use only the latest inspection of each LXC. A missing list is not an
// empty list, and older Monitors have addresses but no jail breakdown.
export function BanSummary({ vm = false, rows }: { vm?: boolean; rows: Record<number, ToolResult> }) {
  const t = useT()
  const kind = vm ? "VM" : "LXC"
  const addresses = new Map<string, string[]>()
  const missing: string[] = []
  const entries = Object.entries(rows)
  if (!entries.length) return null
  for (const [id, row] of entries) {
    if (!("bans" in row) || !row.bans) {
      missing.push(id)
      continue
    }
    const jails = new Map<string, string[]>()
    for (const jail of row.jails ?? []) {
      for (const ip of jail.bans) jails.set(ip, [...(jails.get(ip) ?? []), jail.name])
    }
    for (const ip of row.bans) {
      const names = jails.get(ip)
      const source = names ? `${kind} ${id} (${names.join(", ")})` : `${kind} ${id}`
      addresses.set(ip, [...(addresses.get(ip) ?? []), source])
    }
  }
  return <section className="min-w-0 space-y-1 break-all text-sm">
    <h3 className="font-semibold">{t("audit.tools.bans")} · {missing.length === entries.length ? "—" : addresses.size}</h3>
    {!!missing.length && <p className="text-muted-foreground">{t(vm ? "audit.vmTools.bansUnavailable" : "audit.tools.bansUnavailable")} · {missing.join(", ")}</p>}
    {!!addresses.size && <ul className="max-h-40 space-y-1 overflow-y-auto">
      {Array.from(addresses, ([address, sources]) => <li key={address}>
        <strong>{address}</strong> · {sources.join(" · ")}
      </li>)}
    </ul>}
  </section>
}
