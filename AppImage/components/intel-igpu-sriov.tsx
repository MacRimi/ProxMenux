"use client"

// SR-IOV of the Intel iGPU in the GPU modal: its state, and the actions of
// scripts/gpu_tpu/intel_igpu_sriov.sh run in the terminal modal. Every
// action changes the host or gives a VM raw PCI access: admin only.
import { useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Loader2 } from "lucide-react"
import { fetchApi } from "@/lib/api-config"
import { cn } from "@/lib/utils"
import { ScriptTerminalModal } from "./script-terminal-modal"
import type { IntelSriovStatus, SriovVfDetail } from "../types/hardware"

type TFunction = (key: string, params?: Record<string, string | number>) => string

type SriovAction = "enable" | "set_vfs" | "assign" | "unassign" | "fix_lxc" | "disable"

interface PendingAction {
  action: SriovAction
  vf?: string
  vmid?: string
}

interface GuestEntry {
  vmid: number
  name: string
  status: string
  type: string
}

const SCRIPT_PATH = "/usr/local/share/proxmenux/scripts/gpu_tpu/intel_igpu_sriov.sh"
const ACTION_LABELS: Record<SriovAction, string> = {
  enable: "hardware.gpu.sriovEnable",
  set_vfs: "hardware.gpu.sriovChangeVfs",
  assign: "hardware.gpu.sriovAssignTitle",
  unassign: "hardware.gpu.sriovUnassignTitle",
  fix_lxc: "hardware.gpu.sriovFixLxc",
  disable: "hardware.gpu.sriovDisable",
}
const REASON_KEYS: Record<string, string> = {
  arch: "hardware.gpu.sriovReasonArch",
  pbs: "hardware.gpu.sriovReasonPbs",
  platform: "hardware.gpu.sriovReasonPlatform",
  no_sriov: "hardware.gpu.sriovReasonNoSriov",
  kernel: "hardware.gpu.sriovReasonKernel",
}

export function sriovStatusLabel(status: IntelSriovStatus, t: TFunction): { label: string; tone: string } {
  if (!status.supported && !status.managed) {
    return { label: t("hardware.gpu.sriovStatusNotSupported"), tone: "bg-muted text-muted-foreground" }
  }
  if (status.health === "pending_reboot") {
    return { label: t("hardware.gpu.sriovStatusRebootPending"), tone: "bg-amber-500/15 text-amber-500" }
  }
  if (status.managed && status.health === "vf_failed") {
    return { label: t("hardware.gpu.sriovStatusVfFailed"), tone: "bg-red-500/15 text-red-500" }
  }
  if (status.active_vfs > 0) {
    return {
      label: t("hardware.gpu.sriovStatusActive", { active: status.active_vfs, total: status.total_vfs }),
      tone: "bg-teal-500/15 text-teal-500",
    }
  }
  if (status.managed) {
    return { label: t("hardware.gpu.sriovStatusInactive"), tone: "bg-red-500/15 text-red-500" }
  }
  return { label: t("hardware.gpu.sriovStatusAvailable"), tone: "bg-blue-500/15 text-blue-500" }
}

interface IntelIgpuSriovProps {
  status: IntelSriovStatus
  vfs: SriovVfDetail[]
  canAdmin: boolean
  onChanged: () => void
  t: TFunction
}

export function IntelIgpuSriov({ status, vfs, canAdmin, onChanged, t }: IntelIgpuSriovProps) {
  const [pending, setPending] = useState<PendingAction | null>(null)
  const [vfCount, setVfCount] = useState<number>(1)
  const [guests, setGuests] = useState<GuestEntry[] | null>(null)
  const [run, setRun] = useState<{ params: Record<string, string>; action: SriovAction } | null>(null)

  const { label, tone } = sriovStatusLabel(status, t)
  const hostDriverOk = status.pf_driver === "i915" || status.pf_driver === "xe"
  const canEnable =
    status.supported && !status.managed && status.active_vfs === 0 && !status.pf_passthrough &&
    hostDriverOk && status.health !== "pending_reboot"
  const canAssign = status.managed && status.health === "active"

  const templateKey = (status.template_vmids ?? []).join(",")

  useEffect(() => {
    if (pending?.action !== "assign") return
    let cancelled = false
    setGuests(null)
    const templates = templateKey ? templateKey.split(",") : []
    fetchApi<GuestEntry[]>("/api/vms")
      .then((list) => {
        if (cancelled) return
        const vms = (Array.isArray(list) ? list : []).filter(
          (g) => g.type === "qemu" && !templates.includes(String(g.vmid)),
        )
        vms.sort((a, b) => a.vmid - b.vmid)
        setGuests(vms)
        setPending((p) => (p && !p.vmid && vms.length > 0 ? { ...p, vmid: String(vms[0].vmid) } : p))
      })
      .catch(() => {
        if (!cancelled) setGuests([])
      })
    return () => {
      cancelled = true
    }
  }, [pending?.action, templateKey])

  const open = (action: SriovAction, extra: Partial<PendingAction> = {}) => {
    const total = Math.max(status.total_vfs, 1)
    // Enable starts at 2 virtual GPUs, like the menu script.
    const wanted = action === "enable" ? 2 : status.configured_vfs || status.active_vfs || 1
    setVfCount(Math.min(Math.max(wanted, 1), total))
    setPending({ action, ...extra })
  }

  const confirm = () => {
    if (!pending) return
    const params: Record<string, string> = { EXECUTION_MODE: "web", SRIOV_ACTION: pending.action }
    if (pending.action === "enable" || pending.action === "set_vfs") params.SRIOV_VFS = String(vfCount)
    if (pending.vf) params.SRIOV_VF = pending.vf
    if ((pending.action === "assign" || pending.action === "unassign") && pending.vmid) {
      params.SRIOV_VMID = pending.vmid
    }
    if (pending.action === "assign" && !params.SRIOV_VMID) return
    setRun({ params, action: pending.action })
    setPending(null)
  }

  const description = (action: SriovAction, p: PendingAction): string => {
    switch (action) {
      case "enable":
        return t("hardware.gpu.sriovEnableDescription")
      case "set_vfs":
        return t("hardware.gpu.sriovSetVfsDescription")
      case "assign":
        return t("hardware.gpu.sriovAssignDescription", { vf: p.vf ?? "" })
      case "unassign":
        return t("hardware.gpu.sriovUnassignDescription", { vf: p.vf ?? "", vmid: p.vmid ?? "" })
      case "fix_lxc":
        return t("hardware.gpu.sriovFixLxcDescription")
      case "disable":
        return t("hardware.gpu.sriovDisableDescription")
    }
  }

  return (
    <div className="space-y-3">
      <h3 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide">
        {t("hardware.gpu.sriovSectionTitle")}
      </h3>
      <div className="rounded-lg border border-border/50 p-4 space-y-3">
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <span className="text-sm text-muted-foreground">{t("hardware.gpu.sriovStatusLabel")}</span>
          <span className={cn("inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-xs font-semibold", tone)}>
            <span className="h-1.5 w-1.5 rounded-full bg-current" />
            {label}
          </span>
        </div>
        {status.platform && (
          <p className="text-xs text-muted-foreground">
            {status.verified
              ? t("hardware.gpu.sriovPlatformVerified", { platform: status.platform })
              : t("hardware.gpu.sriovPlatformUnverified", { platform: status.platform })}
          </p>
        )}
        {status.kernel_too_old && (status.reason === "kernel" || status.managed) ? (
          <p className="text-sm text-muted-foreground">
            {t("hardware.gpu.sriovReasonKernelVersion", { min: status.min_kernel ?? "", kernel: status.kernel ?? "" })}
          </p>
        ) : (
          !status.supported && !status.managed && REASON_KEYS[status.reason] && (
            <p className="text-sm text-muted-foreground">{t(REASON_KEYS[status.reason])}</p>
          )
        )}
        {status.health === "pending_reboot" && (
          <p className="text-sm text-muted-foreground">{t("hardware.gpu.sriovPendingRebootHint")}</p>
        )}
        {status.managed && status.health === "inactive_driver" && (
          <p className="text-sm text-muted-foreground">{t("hardware.gpu.sriovInactiveHint")}</p>
        )}
        {status.managed && status.health === "vf_failed" && (
          <p className="text-sm text-muted-foreground">{t("hardware.gpu.sriovVfFailedHint")}</p>
        )}
        {status.managed && status.health === "active" && status.active_vfs !== status.configured_vfs && (
          <p className="text-sm text-amber-500">
            {t("hardware.gpu.sriovPartialHint", { configured: status.configured_vfs, active: status.active_vfs })}
          </p>
        )}
        {!status.managed && status.active_vfs > 0 && (
          <p className="text-sm text-muted-foreground">{t("hardware.gpu.sriovManualHint")}</p>
        )}
        {status.supported && !status.managed && status.pf_passthrough && (
          <p className="text-sm text-muted-foreground">
            {status.pf_passthrough_vmid
              ? t("hardware.gpu.sriovPassthroughHint", { vmid: status.pf_passthrough_vmid })
              : t("hardware.gpu.sriovPassthroughHintNoVm")}
          </p>
        )}

        {canAdmin && (canEnable || status.managed) && (
          <div className="flex flex-wrap gap-2 pt-1">
            {canEnable && (
              <Button size="sm" className="bg-teal-600 hover:bg-teal-700 text-white" onClick={() => open("enable")}>
                {t("hardware.gpu.sriovEnable")}
              </Button>
            )}
            {status.managed && (
              <>
                <Button size="sm" variant="outline" onClick={() => open("set_vfs")}>
                  {t("hardware.gpu.sriovChangeVfs")}
                </Button>
                <Button size="sm" variant="outline" onClick={() => open("fix_lxc")}>
                  {t("hardware.gpu.sriovFixLxc")}
                </Button>
                <Button size="sm" variant="outline" className="text-red-500 hover:text-red-500" onClick={() => open("disable")}>
                  {t("hardware.gpu.sriovDisable")}
                </Button>
              </>
            )}
          </div>
        )}
      </div>

      {vfs.length > 0 && (
        <div>
          <h3 className="text-sm font-semibold text-muted-foreground mb-3 uppercase tracking-wide">
            {t("hardware.gpu.virtualFunctions")}
          </h3>
          <div className="rounded-lg border border-border/50 divide-y divide-border/30 overflow-hidden">
            {vfs.map((vf) => (
              <div key={vf.bdf} className="flex items-center justify-between gap-3 px-4 py-2.5 hover:bg-muted/30 transition-colors">
                <span className="font-mono text-xs text-foreground">{vf.bdf}</span>
                <div className="flex items-center gap-3 flex-wrap justify-end">
                  <span
                    className={cn(
                      "font-mono text-[11px] px-2 py-0.5 rounded",
                      vf.driver === "vfio-pci"
                        ? "bg-purple-500/10 text-purple-500"
                        : vf.driver === "i915" || vf.driver === "xe"
                          ? "bg-teal-500/10 text-teal-500"
                          : "bg-muted text-muted-foreground",
                    )}
                  >
                    {vf.driver || t("hardware.values.unbound")}
                  </span>
                  {vf.consumer ? (
                    <span
                      className={cn(
                        "inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-xs font-medium",
                        vf.consumer.running ? "bg-green-500/10 text-green-500" : "bg-muted text-muted-foreground",
                      )}
                    >
                      <span className="h-1.5 w-1.5 rounded-full bg-current" />
                      {vf.consumer.type.toUpperCase()} {vf.consumer.id}
                      {vf.consumer.name && <span className="opacity-70">· {vf.consumer.name}</span>}
                    </span>
                  ) : (
                    <span className="text-xs text-muted-foreground italic">{t("hardware.values.unused")}</span>
                  )}
                  {canAdmin && canAssign && !vf.consumer && (
                    <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => open("assign", { vf: vf.bdf })}>
                      {t("hardware.gpu.sriovAssign")}
                    </Button>
                  )}
                  {canAdmin && status.managed && vf.consumer?.type === "vm" && (
                    <Button
                      size="sm"
                      variant="outline"
                      className="h-7 px-2 text-xs"
                      onClick={() => open("unassign", { vf: vf.bdf, vmid: vf.consumer?.id })}
                    >
                      {t("hardware.gpu.sriovUnassign")}
                    </Button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      <Dialog open={!!pending} onOpenChange={(value) => !value && setPending(null)}>
        <DialogContent className="max-w-md">
          {pending && (
            <>
              <DialogHeader>
                <DialogTitle>{t(ACTION_LABELS[pending.action])}</DialogTitle>
                <DialogDescription>{description(pending.action, pending)}</DialogDescription>
              </DialogHeader>
              {(pending.action === "enable" || pending.action === "set_vfs") && (
                <div className="space-y-2 py-2">
                  <label className="text-sm font-medium" htmlFor="sriov-vf-count">
                    {t("hardware.gpu.sriovVfsLabel")}
                  </label>
                  <select
                    id="sriov-vf-count"
                    className="w-full h-10 rounded-md border border-input bg-background px-3 text-sm"
                    value={vfCount}
                    onChange={(e) => setVfCount(Number(e.target.value))}
                  >
                    {Array.from({ length: Math.max(status.total_vfs, 1) }, (_, i) => i + 1).map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </select>
                  <p className="text-xs text-muted-foreground">{t("hardware.gpu.sriovVfsHelp")}</p>
                </div>
              )}
              {pending.action === "assign" && (
                <div className="space-y-2 py-2">
                  <label className="text-sm font-medium" htmlFor="sriov-vm">
                    {t("hardware.gpu.sriovSelectVm")}
                  </label>
                  {guests === null ? (
                    <div className="flex items-center gap-2 text-sm text-muted-foreground">
                      <Loader2 className="h-4 w-4 animate-spin" />
                      {t("hardware.gpu.sriovLoadingVms")}
                    </div>
                  ) : guests.length === 0 ? (
                    <p className="text-sm text-muted-foreground">{t("hardware.gpu.sriovNoVms")}</p>
                  ) : (
                    <select
                      id="sriov-vm"
                      className="w-full h-10 rounded-md border border-input bg-background px-3 text-sm"
                      value={pending.vmid ?? ""}
                      onChange={(e) => setPending({ ...pending, vmid: e.target.value })}
                    >
                      {guests.map((g) => (
                        <option key={g.vmid} value={String(g.vmid)}>
                          {g.vmid} · {g.name} · {g.status}
                        </option>
                      ))}
                    </select>
                  )}
                </div>
              )}
              <div className="flex justify-end gap-2 pt-2">
                <Button variant="outline" onClick={() => setPending(null)}>
                  {t("hardware.gpu.sriovCancel")}
                </Button>
                <Button
                  onClick={confirm}
                  disabled={pending.action === "assign" && !pending.vmid}
                  className={pending.action === "disable" ? "bg-red-600 hover:bg-red-700 text-white" : undefined}
                >
                  {t("hardware.gpu.sriovRun")}
                </Button>
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>

      {run && (
        <ScriptTerminalModal
          open={!!run}
          onClose={() => {
            setRun(null)
            onChanged()
          }}
          onComplete={() => onChanged()}
          scriptPath={SCRIPT_PATH}
          scriptName="intel_igpu_sriov"
          params={run.params}
          title={t("hardware.gpu.sriovScriptTitle")}
          description={t(ACTION_LABELS[run.action])}
        />
      )}
    </div>
  )
}
