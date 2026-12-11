"use client"

import { useId, type ReactNode } from "react"
import { Check, ChevronDown, Plus, Zap } from "lucide-react"
import { useT } from "@/lib/i18n/provider"
import { OptionSelect } from "./option-select"
import { Button } from "./ui/button"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "./ui/dropdown-menu"
import { Input } from "./ui/input"
import { Label } from "./ui/label"

export const FIREWALL_SAVE_CLASS = "border-green-500/30 text-green-700 hover:bg-green-500/10 dark:text-green-400"
export const FIREWALL_ADD_CLASS = "bg-orange-600 hover:bg-orange-700 text-white"
// Native Proxmox LOGID order (0 through 7).
export const FIREWALL_LOG_LEVELS = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"] as const

export type FirewallRuleDraft = {
  direction: string
  action: string
  protocol: string
  dport: string
  source: string
  iface: string
  comment: string
  log?: string
  macro?: string
  dest?: string
  sport?: string
  "icmp-type"?: string
}

type AddressReference = {
  value: string
  name: string
  type: "alias" | "ipset"
  scope: "guest" | "dc" | "sdn"
}

export type GuestRuleOptions = {
  macros: string[]
  protocols: { value: string; number: number; ports: boolean }[]
  icmp_types: Record<string, string[]>
  address_references: AddressReference[] | null
  security_groups: string[] | null
}

type Props = {
  draft: FirewallRuleDraft
  onChange: (draft: FirewallRuleDraft) => void
  onCancel: () => void
  onSubmit: () => void
  saving: boolean
  interfaces: { value: string; label: string }[]
  targetField?: ReactNode
  description?: ReactNode
  submitDisabled?: boolean
  guestOptions?: GuestRuleOptions
  submitLabel?: string
  editing?: boolean
}

function RuleAddressField({ label, value, onChange, placeholder, hint, references, saving }: {
  label: string
  value: string
  onChange: (value: string) => void
  placeholder: string
  hint: string
  references: AddressReference[] | null
  saving: boolean
}) {
  const t = useT()
  const inputId = useId()
  const hintId = useId()
  return (
    <div className="min-w-0 space-y-1.5">
      <Label htmlFor={inputId} className="text-xs text-muted-foreground">{label}</Label>
      <Input id={inputId} aria-label={label} aria-describedby={hintId} placeholder={placeholder} value={value}
        onChange={event => onChange(event.target.value)} disabled={saving} className="h-9 text-sm" />
      <p id={hintId} className="text-[10px] text-muted-foreground">{hint}</p>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" variant="outline" size="sm" disabled={saving || !references?.length}
            className="h-auto max-w-full gap-1.5 whitespace-normal px-2 py-1 text-xs"
            aria-label={t("vmLxc.firewall.addressReferencesFor", { field: label })}>
            {t("vmLxc.firewall.chooseAddressReference")} <ChevronDown aria-hidden className="size-3 shrink-0" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="max-h-64 max-w-[calc(100vw-2rem)] overflow-y-auto">
          {references?.map(reference => (
            <DropdownMenuItem key={reference.value} textValue={reference.name} onSelect={() => onChange(reference.value)}
              className="flex flex-col items-start">
              <span className="break-all font-medium">{reference.name}</span>
              <span className="text-xs text-muted-foreground">
                {t(`vmLxc.firewall.addressReferenceType.${reference.type}`)} · {t(`vmLxc.firewall.addressReferenceScope.${reference.scope}`)}
              </span>
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}

export function FirewallRuleForm({
  draft, onChange, onCancel, onSubmit, saving, interfaces, targetField,
  description, submitDisabled, guestOptions, submitLabel, editing,
}: Props) {
  const t = useT()
  const st = (key: string) => t(`securityPage.${key}`)
  const gt = (key: string) => t(`vmLxc.firewall.${key}`)
  const icmpFamily = (protocol: string) => protocol === "icmpv6" ? "ipv6-icmp" : protocol
  const icmpTypes = guestOptions?.icmp_types[icmpFamily(draft.protocol)]
  const showPorts = !guestOptions || guestOptions.protocols.some(option => option.value === draft.protocol && option.ports)
  const setProtocol = (protocol: string, changes: Partial<FirewallRuleDraft> = {}) => {
    if (!guestOptions) {
      onChange({ ...draft, protocol, ...changes })
      return
    }
    const keepsPorts = guestOptions.protocols.some(option => option.value === protocol && option.ports) && showPorts
    const keepsIcmp = Boolean(icmpTypes) && icmpFamily(protocol) === icmpFamily(draft.protocol)
    onChange({
      ...draft, protocol, macro: "", dport: keepsPorts || keepsIcmp ? draft.dport : "",
      sport: keepsPorts ? draft.sport : "", "icmp-type": keepsIcmp ? draft["icmp-type"] : "",
      ...changes,
    })
  }
  const protocols = guestOptions ? [
    { value: "", label: gt("anyProtocol") },
    ...guestOptions.protocols.map(({ value, number }) => ({
      value, label: value === String(number) ? value : `${value} (${number})`,
    })),
  ] : [{ value: "tcp", label: "TCP" }, { value: "udp", label: "UDP" }, { value: "icmp", label: "ICMP (ping)" }]
  const macro = draft.macro ?? ""
  const icmpType = draft["icmp-type"] || draft.dport
  return (
    <div className={editing ? "space-y-3" : "border border-orange-500/30 rounded-lg p-4 bg-orange-500/5 space-y-4"}>
      {!editing && <div className="flex items-center gap-2 mb-1">
        <Plus className="h-4 w-4 text-orange-500" />
        <p className="text-sm font-semibold text-orange-500">{st("firewall.newRule")}</p>
      </div>}

      {description}
      {guestOptions && !guestOptions.address_references?.length &&
        <p className="text-xs text-muted-foreground">{gt(guestOptions.address_references
          ? "addressReferencesEmpty" : "addressReferencesUnavailable")}</p>}
      {!editing && <div className="space-y-1.5">
        <p className="text-[10px] text-muted-foreground uppercase tracking-wider">{st("firewall.quickPresets")}</p>
        <div className="flex flex-wrap gap-1.5">
          {[
            { label: "HTTP", port: "80", proto: "tcp", comment: st("firewall.presets.httpWeb") },
            { label: "HTTPS", port: "443", proto: "tcp", comment: st("firewall.presets.httpsWeb") },
            { label: "SSH", port: "22", proto: "tcp", comment: st("firewall.presets.sshRemoteAccess") },
            { label: "DNS", port: "53", proto: "udp", comment: "DNS" },
            { label: "SMTP", port: "25", proto: "tcp", comment: st("firewall.presets.smtpMail") },
            { label: "NFS", port: "2049", proto: "tcp", comment: "NFS" },
            { label: "SMB", port: "445", proto: "tcp", comment: "SMB/CIFS" },
            { label: "Ping", port: "", proto: "icmp", comment: st("firewall.presets.icmpPing") },
          ].map((preset) => (
            <Button
              key={preset.label}
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setProtocol(preset.proto, {
                dport: preset.port,
                comment: preset.comment,
                direction: "IN",
                action: "ACCEPT",
              })}
              className="h-6 text-[10px] px-2 text-muted-foreground border-border hover:text-orange-500 hover:border-orange-500/30 bg-transparent"
            >
              <Zap className="h-2.5 w-2.5 mr-1" />
              {preset.label}
            </Button>
          ))}
        </div>
      </div>}

      <div className="grid gap-3 sm:grid-cols-3">
        <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{st("firewall.fields.direction")}</Label>
          <OptionSelect value={draft.direction} onChange={direction => onChange({...draft, direction})}
            ariaLabel={st("firewall.fields.direction")} className="bg-card"
            options={[{ value: "IN", label: `IN (${st("firewall.incomingLower")})` },
                      { value: "OUT", label: `OUT (${st("firewall.outgoingLower")})` }]} />
        </div>
        <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{st("firewall.fields.action")}</Label>
          <OptionSelect value={draft.action} onChange={action => onChange({...draft, action})}
            ariaLabel={st("firewall.fields.action")} className="bg-card"
            options={[{ value: "ACCEPT", label: `ACCEPT (${st("firewall.allowLower")})` },
                      { value: "DROP", label: `DROP (${st("firewall.blockSilentlyLower")})` },
                      { value: "REJECT", label: `REJECT (${st("firewall.blockWithResponseLower")})` }]} />
        </div>
        <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{st("firewall.fields.protocol")}</Label>
          <OptionSelect value={draft.protocol} onChange={setProtocol} disabled={Boolean(macro)}
            ariaLabel={st("firewall.fields.protocol")} className="bg-card"
            options={protocols} />
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        {guestOptions && <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{gt("ruleMacro")}</Label>
          <OptionSelect value={macro} onChange={value => {
            if (value) setProtocol("", { macro: value })
            else onChange({ ...draft, macro: "" })
          }}
            ariaLabel={gt("ruleMacro")} className="bg-card"
            options={[{ value: "", label: gt("noMacro") }, ...guestOptions.macros.map(value => ({ value, label: value }))]} />
        </div>}
        {icmpTypes && !macro && <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{gt(icmpFamily(draft.protocol) === "icmp" ? "icmpType" : "icmpv6Type")}</Label>
          <OptionSelect value={icmpType} onChange={value => onChange({ ...draft, dport: "", "icmp-type": value })}
            ariaLabel={gt(icmpFamily(draft.protocol) === "icmp" ? "icmpType" : "icmpv6Type")} className="bg-card"
            options={[{ value: "", label: gt("anyIcmpType") },
                      ...icmpTypes.map(value => ({ value, label: value })),
                      ...(icmpType && !icmpTypes.includes(icmpType) ? [{ value: icmpType, label: icmpType }] : [])]} />
        </div>}
        {guestOptions && showPorts && !macro && <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{gt("sourcePort")}</Label>
          <Input aria-label={gt("sourcePort")} placeholder={st("firewall.placeholders.destinationPort")}
            value={draft.sport ?? ""} onChange={event => onChange({ ...draft, sport: event.target.value })}
            className="h-9 text-sm" />
          <p className="text-[10px] text-muted-foreground">{st("firewall.destinationPortHint")}</p>
        </div>}
        {showPorts && !macro && <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{st("firewall.fields.destinationPort")}</Label>
          <Input aria-label={st("firewall.fields.destinationPort")}
            placeholder={st("firewall.placeholders.destinationPort")}
            value={draft.dport}
            onChange={(e) => onChange({...draft, dport: e.target.value})}
            className="h-9 text-sm"
          />
          <p className="text-[10px] text-muted-foreground">{st("firewall.destinationPortHint")}</p>
        </div>}
        {guestOptions ? <RuleAddressField label={st("firewall.fields.sourceAddress")} value={draft.source}
          onChange={source => onChange({ ...draft, source })} placeholder={st("firewall.placeholders.sourceAddress")}
          hint={st("firewall.sourceAddressHint")} references={guestOptions.address_references} saving={saving} /> : <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{st("firewall.fields.sourceAddress")}</Label>
          <Input
            placeholder={st("firewall.placeholders.sourceAddress")}
            value={draft.source}
            onChange={(e) => onChange({...draft, source: e.target.value})}
            className="h-9 text-sm"
          />
          <p className="text-[10px] text-muted-foreground">{st("firewall.sourceAddressHint")}</p>
        </div>}
        {guestOptions && <RuleAddressField label={gt("destinationAddress")} value={draft.dest ?? ""}
          onChange={dest => onChange({ ...draft, dest })} placeholder={gt("destinationAddressPlaceholder")}
          hint={gt("destinationAddressHint")} references={guestOptions.address_references} saving={saving} />}
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label className="text-xs text-muted-foreground">{st("firewall.fields.interfaceOptional")}</Label>
          <OptionSelect value={draft.iface} onChange={iface => onChange({...draft, iface})}
            ariaLabel={st("firewall.fields.interfaceOptional")} className="bg-card"
            options={[{ value: "", label: st("firewall.anyInterface") },
                      ...interfaces]} />
        </div>
        {targetField}
        {draft.log !== undefined && (
          <div className="space-y-1.5">
            <Label className="text-xs text-muted-foreground">{t("vmLxc.firewall.ruleLogLevel")}</Label>
            <OptionSelect value={draft.log} onChange={log => onChange({ ...draft, log })}
              ariaLabel={t("vmLxc.firewall.ruleLogLevel")} className="bg-card"
              options={[{ value: "nolog", label: t("vmLxc.firewall.noLog") },
                        ...FIREWALL_LOG_LEVELS.map(value => ({ value, label: value }))]} />
          </div>
        )}
      </div>

      <div className="space-y-1.5">
        <Label className="text-xs text-muted-foreground">{st("firewall.fields.commentOptional")}</Label>
        <Input aria-label={st("firewall.fields.commentOptional")}
          placeholder={st("firewall.placeholders.comment")}
          value={draft.comment}
          onChange={(e) => onChange({...draft, comment: e.target.value})}
          className="h-9 text-sm"
        />
      </div>

      {guestOptions && !macro && !draft.protocol && !draft.source.trim() && !draft.dest?.trim() &&
        <p className="text-xs text-amber-700 dark:text-amber-300">{gt("ruleAllTraffic")}</p>}

      <div className="flex gap-2 justify-end">
        <Button
          variant="ghost"
          size="sm"
          onClick={onCancel}
          className="text-muted-foreground"
        >
          {t("actions.cancel")}
        </Button>
        <Button
          size="sm"
          disabled={saving || submitDisabled}
          onClick={onSubmit}
          variant={editing ? "outline" : "default"}
          className={editing ? FIREWALL_SAVE_CLASS : FIREWALL_ADD_CLASS}
        >
          {saving ? (
            <div className="animate-spin h-3.5 w-3.5 border-2 border-white border-t-transparent rounded-full mr-1" />
          ) : editing ? <Check className="h-3.5 w-3.5 mr-1" /> : (
            <Plus className="h-3.5 w-3.5 mr-1" />
          )}
          {submitLabel ?? st("firewall.addRule")}
        </Button>
      </div>
    </div>
  )
}
