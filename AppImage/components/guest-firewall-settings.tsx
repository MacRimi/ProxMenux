"use client"

import { useEffect, useRef, useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { SWITCH_CLASS } from "./edit-controls"
import { FIREWALL_LOG_LEVELS, FIREWALL_SAVE_CLASS } from "./firewall-rule-form"
import { OptionSelect } from "./option-select"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog"
import { Switch } from "./ui/switch"
import { fetchApi } from "@/lib/api-config"
import { readGuestFirewall } from "@/lib/guest-firewall-read"
import { useT } from "@/lib/i18n/provider"

export type FirewallGuest = { vmid: number; node: string; type: string }
// PVE.FirewallOptions uses the same guest defaults for LXCs and VMs.
// The API schema lists DHCP as off, but both firewall backends default to on.
// Keep these labels separate from the nulls that remove explicit overrides.
const protocolAndFilterOptions = [
  { name: "dhcp", defaultOn: true },
  { name: "ndp", defaultOn: true },
  { name: "radv", defaultOn: false },
  { name: "macfilter", defaultOn: true },
  { name: "ipfilter", defaultOn: false },
] as const
type FirewallOptions = {
  enabled: boolean
  policy_in: string
  policy_out: string
  log_level_in: string
  log_level_out: string
} & Partial<Record<(typeof protocolAndFilterOptions)[number]["name"], boolean | null>>
type Snapshot = FirewallGuest & {
  settings: FirewallOptions
  interfaces: { name: string; flag: boolean | null; pending: string | null }[]
  revision: string
}
type Draft = { options: FirewallOptions; interfaces: Record<string, boolean> }
type SaveResult = FirewallGuest & { saved: boolean; pending: string[] }

const scope = "vmLxc.firewall"
const policies = ["ACCEPT", "DROP", "REJECT"]
const logLevels = ["nolog", ...FIREWALL_LOG_LEVELS]
function FirewallSwitch({ checked, onCheckedChange }: {
  checked: boolean
  onCheckedChange: (checked: boolean) => void
}) {
  const t = useT()
  return (
    <span className="flex shrink-0 items-center gap-2">
      <span aria-hidden="true" className={`text-xs ${checked ? "text-emerald-700 dark:text-emerald-400" : "text-muted-foreground"}`}>
        {t(`${scope}.flag.${checked ? "on" : "off"}`)}
      </span>
      <Switch className={SWITCH_CLASS} checked={checked} onCheckedChange={onCheckedChange} />
    </span>
  )
}

export function GuestFirewallSettings({ guest, missingPrerequisite, onClose, onSaved, onUncertain }: {
  guest: FirewallGuest
  missingPrerequisite: boolean
  onClose: () => void
  onSaved: (result: SaveResult) => void
  onUncertain: () => void
}) {
  const t = useT()
  const { vmid, node, type } = guest
  const url = `/api/vms/${vmid}/firewall/settings`
  const lxc = type === "lxc"
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [draft, setDraft] = useState<Draft>()
  const [error, setError] = useState<string>()
  const [saving, setSaving] = useState(false)
  const [readAttempt, setReadAttempt] = useState(0)
  const submitting = useRef(false)

  useEffect(() => {
    const controller = new AbortController()
    const query = new URLSearchParams({ node, type })
    readGuestFirewall<Snapshot>("settings", `${url}?${query}`, controller, () => {
      setError("readTimeout")
    }).then(data => {
      if (controller.signal.aborted) return
      if (data?.vmid !== vmid || data.node !== node || data.type !== type) {
        setError("guestChanged")
        return
      }
      setSnapshot(data)
      setDraft({
        options: data.settings,
        interfaces: Object.fromEntries(data.interfaces.flatMap(nic =>
          !nic.pending && nic.flag !== null ? [[nic.name, nic.flag]] : [])),
      })
    }).catch((failure: { status?: number; body?: { error?: string } }) => {
      if (!controller.signal.aborted) setError(failure.body?.error === "guest_changed" ? "guestChanged"
        : failure.status === 401 || failure.status === 403 ? "denied" : "readError")
    })
    return () => controller.abort()
  }, [node, type, url, readAttempt, vmid])

  const close = () => {
    if (!submitting.current) onClose()
  }

  const optionChanges = Object.fromEntries(Object.entries(draft?.options ?? {}).filter(([key, value]) =>
    snapshot?.settings[key as keyof FirewallOptions] !== value))
  const flagChanges = Object.fromEntries((snapshot?.interfaces ?? []).flatMap(nic => {
    const flag = draft?.interfaces[nic.name]
    return flag !== undefined && flag !== nic.flag ? [[nic.name, flag]] : []
  }))
  const ready = draft && snapshot && (Object.keys(optionChanges).length > 0 || Object.keys(flagChanges).length > 0)
  const canSave = Boolean(ready && !saving)
  const enabling = optionChanges.enabled === true

  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (!ready || submitting.current) return
    submitting.current = true
    setSaving(true)
    setError(undefined)
    try {
      const data = await fetchApi<SaveResult>(url, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          node, type, revision: snapshot.revision,
          options: optionChanges, interfaces: flagChanges,
        }),
      })
      if (!data?.saved || data.vmid !== vmid || data.node !== node || data.type !== type) {
        throw new Error("Unexpected firewall settings response")
      }
      onSaved(data)
    } catch (error) {
      const failure = error as { status?: number; body?: { error?: string; applied?: string[] } }
      const code = failure.body?.error
      const key = failure.body?.applied?.length ? "settingsPartial"
        : code === "guest_changed" ? "guestChanged"
        : code === "firewall_settings_changed" ? "settingsChanged"
        : code === "firewall_settings_invalid" ? "settingsInvalid"
        : failure.status === 401 || failure.status === 403 ? "denied" : "settingsUncertain"
      setError(key)
      if (key !== "settingsInvalid") {
        setSnapshot(undefined)
        setDraft(undefined)
        onUncertain()
      }
    } finally {
      submitting.current = false
      setSaving(false)
    }
  }
  const setOption = <K extends keyof FirewallOptions>(key: K, value: FirewallOptions[K]) => {
    setDraft(current => current && { ...current, options: { ...current.options, [key]: value } })
  }
  const names = ["policy_in", "policy_out", "log_level_in", "log_level_out"] as const
  const on = t(`${scope}.overrideOn`)
  const off = t(`${scope}.overrideOff`)
  const overrideChoices = (defaultOn: boolean) => [
    { value: "", label: `${t(`${scope}.overrideDefault`)} (${defaultOn ? on : off})` },
    { value: "on", label: on },
    { value: "off", label: off },
  ]

  return (
    <Dialog open onOpenChange={open => { if (!open) close() }}>
      <DialogContent className="max-h-[90dvh] w-[calc(100%-1.25rem)] max-w-lg overflow-y-auto p-4 sm:p-5"
        hideClose overlayClassName="bg-black/40">
        <DialogHeader>
          <DialogTitle>{t(`${scope}.configure`)}</DialogTitle>
          <DialogDescription>{t(`${scope}.settingsDescription`,
            { guest: `${lxc ? "LXC" : "VM"} ${vmid}`, node })}</DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={save}>
          {!snapshot && !error && <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
            <Loader2 className="size-4 animate-spin" />{t(`${scope}.reading`)}
          </p>}
          {error && <p role="alert" className="rounded-md border border-amber-500/30 p-2 text-sm">{t(`${scope}.${error}`)}</p>}
          <fieldset className="space-y-3 disabled:opacity-60" disabled={saving}>
            {draft && <>
              <label className="flex items-center justify-between gap-3 rounded-md border p-3 text-sm font-medium">
                {t(`${scope}.guest`)}
                <FirewallSwitch checked={draft.options.enabled} onCheckedChange={value => setOption("enabled", value)} />
              </label>
              <div className="grid gap-3 sm:grid-cols-2">
                {names.map(name => <div className="space-y-1.5" key={name}>
                  <p className="text-xs font-medium text-muted-foreground">{t(`${scope}.setting.${name}`)}</p>
                  <OptionSelect value={draft.options[name]} onChange={value => setOption(name, value)}
                    ariaLabel={t(`${scope}.setting.${name}`)}
                    options={name.startsWith("policy") ? policies.map(value => ({ value, label: `${value} · ${t(`${scope}.action.${value}`)}` }))
                      : logLevels.map(value => ({ value, label: value === "nolog" ? t(`${scope}.noLog`) : value }))} />
                </div>)}
              </div>
              {protocolAndFilterOptions.some(({ name }) => draft.options[name] !== undefined) && <div className="space-y-2.5">
                <h3 className="text-sm font-medium">{t(`${scope}.protocolsAndFilters`)}</h3>
                <p className="text-xs text-muted-foreground">{t(`${scope}.overrideHelp`)}</p>
                <div className="grid gap-3 sm:grid-cols-2">
                  {protocolAndFilterOptions.map(({ name, defaultOn }) => {
                    const value = draft.options[name]
                    if (value === undefined) return null
                    const label = t(`${scope}.setting.${name}`)
                    return <div key={name} className="min-w-0 space-y-1.5">
                      <p className="text-xs font-medium text-muted-foreground">{label}</p>
                      <OptionSelect ariaLabel={label} value={value === null ? "" : value ? "on" : "off"}
                        className="h-auto min-h-9 text-left [&>span]:line-clamp-none [&>svg]:shrink-0"
                        onChange={choice => setOption(name, choice ? choice === "on" : null)}
                        options={overrideChoices(defaultOn)} />
                    </div>
                  })}
                </div>
                {draft.options.ipfilter !== undefined &&
                  <p className="text-xs text-muted-foreground">{t(`${scope}.ipFilterHelp`)}</p>}
              </div>}
              <div>
                <p className="mb-1.5 text-sm font-medium">{t(`${scope}.interfaces`)}</p>
                {snapshot?.interfaces.length ? <ul className="divide-y rounded-md border">
                  {snapshot.interfaces.map(nic => <li key={nic.name} className="flex justify-between gap-2 px-3 py-2 text-sm">
                    <label className="flex w-full items-center justify-between gap-2">
                      <span className="font-mono">{nic.name}</span>
                      {nic.pending || nic.flag === null
                        ? <span className="text-xs text-muted-foreground">{t(`${scope}.${nic.pending ? "settingsNicPending" : "interfacesUnknown"}`)}</span>
                        : <FirewallSwitch checked={draft.interfaces[nic.name]} onCheckedChange={flag => setDraft(current =>
                          current && { ...current, interfaces: { ...current.interfaces, [nic.name]: flag } })} />}
                    </label>
                  </li>)}
                </ul> : <p className="text-sm text-muted-foreground">{t(`${scope}.interfacesEmpty`)}</p>}
              </div>
            </>}
          </fieldset>
          {ready && <p className="rounded-md border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs text-foreground">
            {t(`${scope}.settingsImpact`)}
            {enabling && <> {t(`${scope}.enableImpact`)}</>}
            {enabling && missingPrerequisite && <> {t(`${scope}.settingsPrerequisite`)}</>}
          </p>}
          <DialogFooter className="gap-2 sm:space-x-0">
            <Button type="button" variant="outline" disabled={saving} onClick={close}>{t("actions.cancel")}</Button>
            {!snapshot && error && error !== "guestChanged" && error !== "denied"
              ? <Button type="button" onClick={() => { setError(undefined); setReadAttempt(current => current + 1) }}>{t(`${scope}.refresh`)}</Button>
              : <Button type="submit" disabled={!canSave} variant={canSave ? "outline" : "default"}
                className={`gap-2 ${canSave ? FIREWALL_SAVE_CLASS : "bg-muted text-muted-foreground"}`}>
                {saving && <Loader2 className="size-4 animate-spin" />}
                {t("actions.save")}
              </Button>}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
