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

export type LxcTarget = { vmid: number; identity: string }
type Choice = LxcTarget & { name: string; os: string }

// Mounted only for this dialog. Cancelling or starting another assessment
// must never carry an earlier selection into the new run.
export function AuditLxc({ onClose, onRun }: { onClose: () => void; onRun: (targets: LxcTarget[]) => void }) {
  const t = useT()
  const [inventory, setInventory] = useState<{ targets: Choice[]; limit: number } | null>(null)
  const [selected, setSelected] = useState<Choice[]>([])
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let active = true
    fetchApi("/api/audit/lxc-targets").then((data: any) => {
      if (!active) return
      if (data?.success) setInventory(data)
      else setFailed(true)
    }).catch(() => { if (active) setFailed(true) })
    return () => { active = false }
  }, [])

  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("audit.lxc.title")}</DialogTitle>
          <DialogDescription>{t("audit.lxc.description")} {t("audit.lxc.sshRoot")} {t("audit.lxc.wildcardTcp")} {t("audit.lxc.emptyPasswords")} {t("audit.lxc.nftInput")} {t("audit.lxc.fail2ban")} {t("audit.lxc.lynisReport")}</DialogDescription>
        </DialogHeader>
        {failed ? <p role="alert" className="text-sm text-destructive">{t("audit.lxc.unavailable")}</p>
          : !inventory ? <Loader2 className="h-5 w-5 animate-spin" />
          : !inventory.targets.length ? <p className="text-sm text-muted-foreground">{t("audit.lxc.empty")}</p>
          : <fieldset className="min-w-0 space-y-2">
              <legend className="text-sm font-medium">{t("audit.lxc.select", { limit: String(inventory.limit) })}</legend>
              <div className="max-h-[42vh] space-y-1 overflow-y-auto">
                {inventory.targets.map(item => {
                  const checked = selected.includes(item)
                  const disabled = !checked && selected.length >= inventory.limit
                  return (
                    <label key={item.vmid} className="flex items-center gap-3 rounded-md border border-border bg-card p-3 text-sm has-[:disabled]:opacity-50 cursor-pointer hover:bg-black/5 dark:hover:bg-white/5">
                      <Checkbox checked={checked} disabled={disabled}
                        onCheckedChange={value => setSelected(value === true
                          ? [...selected, item] : selected.filter(c => c !== item))} />
                      <span className="min-w-0 [overflow-wrap:anywhere]">LXC {item.vmid} · {item.name || item.os}</span>
                    </label>
                  )
                })}
              </div>
            </fieldset>}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>{t("audit.lynis.cancel")}</Button>
          <Button disabled={!selected.length}
            onClick={() => onRun(selected.map(({ vmid, identity }) => ({ vmid, identity })))}>
            {t("audit.run")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
