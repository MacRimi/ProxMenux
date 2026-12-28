"use client"

import { useEffect, useState } from "react"
import { Loader2 } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { Button } from "./ui/button"
import { Checkbox } from "./ui/checkbox"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "./ui/dialog"

export type LxcTarget = { vmid: number; identity: string; tls?: boolean; lynis_report?: boolean }
type Choice = LxcTarget & { name: string; os: string }

// Mounted only for this dialog. Cancelling or starting another assessment
// must never carry an earlier selection into the new run.
export function AuditLxc({ vm, onClose, onRun }: { vm: boolean; onClose: () => void; onRun: (targets: LxcTarget[]) => void }) {
  const t = useT()
  const [inventory, setInventory] = useState<{ targets: Choice[]; limit: number } | null>(null)
  const [selected, setSelected] = useState<Choice[]>([])
  const [optedIn, setOptedIn] = useState<number[]>([])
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
          <DialogDescription>{vm ? <>{t("audit.vm.description")} {t("audit.lxc.wildcardTcp")} {t("audit.lxc.nftInput")}</> : <>{t("audit.lxc.description")} {t("audit.lxc.sshRoot")} {t("audit.lxc.sshFailures")} {t("audit.lxc.wildcardTcp")} {t("audit.lxc.emptyPasswords")} {t("audit.lxc.nftInput")} {t("audit.lxc.fail2ban")} {t("audit.lxc.lynisReport")}</>}</DialogDescription>
        </DialogHeader>
        {failed ? <p role="alert" className="text-sm text-destructive">{vm ? t("audit.vm.unavailable") : t("audit.lxc.unavailable")}</p>
          : !inventory ? <Loader2 className="h-5 w-5 animate-spin" />
          : !inventory.targets.length ? <p className="text-sm text-muted-foreground">{vm ? t("audit.vm.empty") : t("audit.lxc.empty")}</p>
          : <fieldset className="min-w-0 space-y-2">
              <legend className="text-sm font-medium">{t(vm ? "audit.vm.select" : "audit.lxc.select", { limit: String(inventory.limit) })}</legend>
              {!vm && <p className="text-xs text-muted-foreground">{t("audit.activity.notice")}</p>}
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
                    </div>
                  )
                })}
              </div>
            </fieldset>}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>{t("audit.lynis.cancel")}</Button>
          <Button disabled={!selected.length}
            onClick={() => onRun(selected.map(({ vmid, identity }) => {
              if (!optedIn.includes(vmid)) return { vmid, identity }
              return vm ? { vmid, identity, lynis_report: true } : { vmid, identity, tls: true }
            }))}>
            {t("audit.run")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
