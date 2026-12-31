"use client"

import { useEffect, useRef, useState } from "react"
import { canChangeTools, canInstallFail2ban, BanSummary, Fail2banBatch } from "./fail2ban-batch"
import { Loader2 } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { Button } from "./ui/button"
import { Checkbox } from "./ui/checkbox"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "./ui/dialog"

export type LxcTarget = { vmid: number; identity: string; access?: boolean; tls?: boolean; lynis_report?: boolean; ssh_root?: boolean; ssh_failures?: boolean }
export type Choice = LxcTarget & { name: string; os: string }

// Mounted only for this dialog. Cancelling or starting another assessment
// must never carry an earlier selection into the new run.
export function AuditLxc({ vm, onClose, onRun }: { vm: boolean; onClose: () => void; onRun: (targets: LxcTarget[]) => void }) {
  const t = useT()
  const [inventory, setInventory] = useState<{ targets: Choice[]; limit: number } | null>(null)
  const [selected, setSelected] = useState<Choice[]>([])
  const [optedIn, setOptedIn] = useState<number[]>([])
  const [access, setAccess] = useState<number[]>([])
  const [vmTls, setVmTls] = useState<number[]>([])
  const [vmSshRoot, setVmSshRoot] = useState<number[]>([])
  const [vmSshFailures, setVmSshFailures] = useState<number[]>([])
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let active = true
    fetchApi(vm ? "/api/audit/vm-targets" : "/api/audit/lxc-targets").then((data: any) => {
      if (!active) return
      if (data?.success) setInventory(data)
      else setFailed(true)
    }).catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [vm])

  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{vm ? t("audit.vm.title") : t("audit.lxc.title")}</DialogTitle>
          <DialogDescription>{vm ? <>{t("audit.vm.description")} {t("audit.lxc.fail2ban")} {t("audit.lxc.emptyPasswords")} {t("audit.lxc.wildcardTcp")} {t("audit.lxc.nftInput")}</> : <>{t("audit.lxc.description")} {t("audit.lxc.sshRoot")} {t("audit.lxc.sshFailures")} {t("audit.lxc.wildcardTcp")} {t("audit.lxc.emptyPasswords")} {t("audit.lxc.nftInput")} {t("audit.lxc.fail2ban")} {t("audit.lxc.lynisReport")}</>}</DialogDescription>
        </DialogHeader>
        {failed ? <p role="alert" className="text-sm text-destructive">{vm ? t("audit.vm.unavailable") : t("audit.lxc.unavailable")}</p>
          : !inventory ? <Loader2 className="h-5 w-5 animate-spin" />
          : !inventory.targets.length ? <p className="text-sm text-muted-foreground">{vm ? t("audit.vm.empty") : t("audit.lxc.empty")}</p>
          : <fieldset className="min-w-0 space-y-2">
              <legend className="text-sm font-medium">{t(vm ? "audit.vm.select" : "audit.lxc.select", { limit: String(inventory.limit) })}</legend>
              <p className="text-xs text-muted-foreground">{t(vm ? "audit.activity.vmNotice" : "audit.activity.notice")}</p>
              <div className="max-h-[42vh] space-y-1 overflow-y-auto">
                {inventory.targets.map(item => {
                  const checked = selected.includes(item)
                  const disabled = !checked && selected.length >= inventory.limit
                  return (
                    <div key={item.vmid} className="rounded-md border border-border bg-card">
                      <label className="flex items-center gap-3 p-3 text-sm has-[:disabled]:opacity-50 cursor-pointer hover:bg-black/5 dark:hover:bg-white/5">
                        <Checkbox checked={checked} disabled={disabled}
                          onCheckedChange={value => {
                            setSelected(value === true ? [...selected, item] : selected.filter(c => c !== item))
                            setAccess(old => old.filter(id => id !== item.vmid))
                            setVmTls(old => old.filter(id => id !== item.vmid))
                            setVmSshRoot(old => old.filter(id => id !== item.vmid))
                            setVmSshFailures(old => old.filter(id => id !== item.vmid))
                            setOptedIn(old => old.filter(id => id !== item.vmid))
                          }} />
                        <span className="min-w-0 [overflow-wrap:anywhere]">{vm ? "VM" : "LXC"} {item.vmid} · {item.name || item.os}</span>
                      </label>
                      {checked && (
                        <label className="flex items-center gap-2 px-3 pb-3 pl-10 text-xs cursor-pointer">
                          <Checkbox checked={optedIn.includes(item.vmid)}
                            onCheckedChange={value => setOptedIn(old => value === true
                              ? [...old, item.vmid] : old.filter(id => id !== item.vmid))} />
                          {t(vm ? "audit.vm.lynisOpt" : "audit.activity.tlsOpt", { id: String(item.vmid) })}
                        </label>
                      )}
                      {checked && vm && (
                        <label className="flex items-center gap-2 px-3 pb-3 pl-10 text-xs cursor-pointer">
                          <Checkbox checked={vmTls.includes(item.vmid)}
                            onCheckedChange={value => setVmTls(old => value === true
                              ? [...old, item.vmid] : old.filter(id => id !== item.vmid))} />
                          {t("audit.vm.tlsOpt", { id: String(item.vmid) })}
                        </label>
                      )}
                      {checked && vm && (
                        <label className="flex items-center gap-2 px-3 pb-3 pl-10 text-xs cursor-pointer">
                          <Checkbox checked={vmSshRoot.includes(item.vmid)}
                            onCheckedChange={value => setVmSshRoot(old => value === true
                              ? [...old, item.vmid] : old.filter(id => id !== item.vmid))} />
                          {t("audit.vm.sshRootOpt", { id: String(item.vmid) })}
                        </label>
                      )}
                      {checked && vm && (
                        <label className="flex items-center gap-2 px-3 pb-3 pl-10 text-xs cursor-pointer">
                          <Checkbox checked={vmSshFailures.includes(item.vmid)}
                            onCheckedChange={value => setVmSshFailures(old => value === true
                              ? [...old, item.vmid] : old.filter(id => id !== item.vmid))} />
                          {t("audit.vm.sshFailuresOpt", { id: String(item.vmid) })}
                        </label>
                      )}
                      {checked && (
                        <label className="flex items-center gap-2 px-3 pb-3 pl-10 text-xs cursor-pointer">
                          <Checkbox checked={access.includes(item.vmid)}
                            onCheckedChange={value => setAccess(old => value === true
                              ? [...old, item.vmid] : old.filter(id => id !== item.vmid))} />
                          {t("audit.lxc.accessOpt", { id: String(item.vmid) })}
                        </label>
                      )}
                    </div>
                  )
                })}
              </div>
            </fieldset>}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>{t("audit.lynis.cancel")}</Button>
          <Button disabled={!selected.length}
            onClick={() => onRun(selected.map(({ vmid, identity }) => {
              const target: LxcTarget = { vmid, identity }
              if (access.includes(vmid)) target.access = true
              if (vm && optedIn.includes(vmid)) target.lynis_report = true
              if (vm && vmSshRoot.includes(vmid)) target.ssh_root = true
              if (vm && vmSshFailures.includes(vmid)) target.ssh_failures = true
              if ((vm ? vmTls : optedIn).includes(vmid)) target.tls = true
              return target
            }))}>
            {t("audit.run")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

type ToolAction = "install" | "enable" | "disable" | "scan"
type Inspection = { writable: boolean; job: string; fail2ban: string; timer: string; lynis?: string; bans: string[] | null; jails?: { name: string; bans: string[] }[] | null }
type ToolResult = { result: string } | Inspection

export type { Inspection, ToolResult }

// The live view never enters the assessment, report or session cache.
export function LxcTools({ vm = false, onClose }: { vm?: boolean; onClose: () => void }) {
  const t = useT()
  const kind = vm ? "VM" : "LXC"
  const label = (name: string) => vm && ["title", "notice", "schedule", "scanFailed", "jobFailed", "unknown"].includes(name)
    ? t(`audit.vmTools.${name}`) : t(`audit.tools.${name}`)
  const [inventory, setInventory] = useState<Choice[] | null>(null)
  const [limit, setLimit] = useState(0)
  const [batch, setBatch] = useState(false)
  const inFlight = useRef(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const [rows, setRows] = useState<Record<number, ToolResult>>({})
  const [confirm, setConfirm] = useState<{ item: Choice; action: ToolAction } | null>(null)
  useEffect(() => {
    let active = true
    fetchApi<{ targets: Choice[]; limit: number }>(vm ? "/api/audit/vm-targets" : "/api/audit/lxc-targets").then(data => {
      if (active) { setInventory(data.targets); setLimit(data.limit) }
    }).catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [vm])

  async function run({ vmid, identity }: Choice, action: ToolAction | "inspect") {
    if (inFlight.current) return
    inFlight.current = true
    setConfirm(null)
    setBusy(true)
    try {
      const row = await fetchApi<ToolResult>(vm ? "/api/audit/vm-tools" : "/api/audit/lxc-tools", {
        method: "POST", body: JSON.stringify({ target: { vmid, identity }, action, confirm: action !== "inspect" }),
      })
      setRows(old => ({ ...old, [vmid]: row }))
    } catch {
      setRows(old => ({ ...old, [vmid]: { result: "unknown" } }))
    } finally { inFlight.current = false; setBusy(false) }
  }

  if (batch && inventory) return <Fail2banBatch vm={vm} inventory={inventory} limit={limit}
    onResult={(id, row) => setRows(old => ({ ...old, [id]: row }))}
    onClose={() => setBatch(false)} />

  return <Dialog open onOpenChange={open => {
    if (!open && !busy) {
      if (confirm) setConfirm(null)
      else onClose()
    }
  }}>
    <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
      <DialogHeader>
        <DialogTitle>{label("title")}</DialogTitle>
        <DialogDescription>{label("notice")}</DialogDescription>
      </DialogHeader>
      {confirm ? <>
        <p className="text-sm break-words">{kind} {confirm.item.vmid} · {confirm.item.name} — {label(confirm.action)}</p>
        <p className="text-sm text-muted-foreground">{label(confirm.action === "install" ? "risk" : confirm.action === "scan" ? "scanHint" : "schedule")}</p>
        <DialogFooter>
          <Button variant="outline" onClick={() => setConfirm(null)}>{t("actions.cancel")}</Button>
          <Button className="whitespace-normal h-auto" onClick={() => run(confirm.item, confirm.action)}>{label(confirm.action)}</Button>
        </DialogFooter>
      </> : <>
        {!!inventory?.length && limit > 0 && <Button variant="outline" disabled={busy}
          className="whitespace-normal h-auto" onClick={() => setBatch(true)}>{t(vm ? "audit.vmTools.batch" : "audit.batch.title")}</Button>}
        {busy && <Loader2 role="status" aria-label={t("app.loading")} className="size-4 animate-spin" />}
        {failed ? <p role="alert">{t(vm ? "audit.vm.unavailable" : "audit.lxc.unavailable")}</p> : !inventory ? t("app.loading") : !inventory.length ? t(vm ? "audit.vm.empty" : "audit.lxc.empty") :
          inventory.map(item => {
            const row = rows[item.vmid]
            const button = (action: ToolAction) => <Button variant="outline" size="sm" disabled={busy}
              className="h-auto whitespace-normal" onClick={() => setConfirm({ item, action })}>{label(action)}</Button>
            return <section key={item.vmid} className="space-y-2 rounded-md border p-3 text-sm">
              <div className="flex items-center justify-between flex-wrap gap-2">
                <strong className="break-all">{kind} {item.vmid} · {item.name || item.os}</strong>
                <Button variant="outline" size="sm" disabled={busy} onClick={() => run(item, "inspect")}>
                  {row ? t("actions.refresh") : label("inspect")}
                </Button>
              </div>
              {row && ("result" in row ? <p role="status">{label(row.result)}</p> : <>
                <Fail2banStatus {...row} />
                <p>lynis.timer · {label(row.timer)}</p>
                {row.lynis && <p>lynis.service · {label(row.lynis)}</p>}
                {row.lynis === "failed" && <p role="alert">{label("scanFailed")}</p>}
                {row.job === "failed" && <p role="alert">{label("jobFailed")}</p>}
                {row.job === "unknown" && <p role="status">{label("unknown")}</p>}
                {row.job === "pending" ? <p>{label("pending")}</p> : canChangeTools(row) &&
                  <div className="flex flex-wrap gap-2">
                    {canInstallFail2ban(row) && button("install")}
                    {(row.lynis === "idle" || row.lynis === "failed") && button("scan")}
                    {row.timer !== "missing" && row.timer !== "unknown" && <>
                      {row.timer !== "active" && button("enable")}
                      {row.timer !== "inactive" && button("disable")}
                    </>}
                  </div>}
              </>)}
            </section>
          })}
        {!busy && <BanSummary vm={vm} rows={rows} />}
        <DialogFooter><Button variant="outline" disabled={busy} onClick={onClose}>{t("actions.close")}</Button></DialogFooter>
      </>}
    </DialogContent>
  </Dialog>
}

// Only the live tools view receives jail names and addresses. Older Monitor
// versions return the unique addresses without a breakdown.
export function Fail2banStatus({ fail2ban, bans, jails }: Pick<Inspection, "fail2ban" | "bans" | "jails">) {
  const t = useT()
  const blocked = t("audit.tools.bans")
  const protections = t("securityPage.fail2ban.jails")
  return <>
    <p>Fail2ban · {t(`audit.tools.${fail2ban}`)} · {blocked} {bans?.length ?? "—"}</p>
    {fail2ban === "active" && !bans && <p role="alert">{t("audit.tools.noReply")}</p>}
    {jails && (jails.length === 0 ? <p>{protections} 0</p> :
      <details>
        <summary className="cursor-pointer">{protections} ({jails.length})</summary>
        <ul className="max-h-48 space-y-1 overflow-y-auto break-all pl-3">
          {jails.map(jail => <li key={jail.name}>
            <strong>{jail.name}</strong> · {blocked} {jail.bans.length}
            {!!jail.bans.length && <p className="text-muted-foreground">{jail.bans.join(", ")}</p>}
          </li>)}
        </ul>
      </details>)}
  </>
}
