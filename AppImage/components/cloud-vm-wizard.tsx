"use client"

import { useEffect, useRef, useState, type ComponentProps, type FormEvent, type ReactNode } from "react"
import { ArrowLeft, ArrowRight, Check, ChevronDown, ChevronRight, Circle, ClipboardCheck, HardDrive, Info, KeyRound, Loader2, Network, Plus, Server, TriangleAlert, X } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { Button } from "./ui/button"
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "./ui/dialog"
import { Input } from "./ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select"
import { Switch } from "./ui/switch"
import { Progress } from "./ui/progress"
import { Textarea } from "./ui/textarea"

// A virtual machine, or a template, from the official cloud image of a Linux
// distribution, or a clone of a template with a Cloud-Init drive. The
// installed engine (scripts/vm/cloud_vm.py) checks the plan, pins it to the
// image's published checksum and runs it as native tasks.
const API = "/api/cloud-vm/v1"
const RECEIPT = "proxmenux.cloudVm.operation.v1"
const HEADER = "X-ProxMenux-Cloud-VM-Receipt"
const groups = [
  { key: "system", icon: Server },
  { key: "access", icon: KeyRound },
  { key: "resources", icon: HardDrive },
  { key: "network", icon: Network },
  { key: "review", icon: ClipboardCheck },
]
const primary = "bg-blue-500 hover:bg-blue-600 text-white"
const switchClass = "data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border"
const finalStates = new Set(["succeeded", "failed", "partial", "not_submitted"])
const rejected = new Set(["confirmation_required", "plan_changed", "warnings_unaccepted", "invalid_field",
  "bridge_unavailable", "cpu_too_old_for_image", "image_unavailable", "import_storage_unavailable",
  "node_not_local", "request_conflict", "storage_unavailable", "target_operation_pending", "vlan_unsupported", "vmid_in_use",
  "template_unavailable", "disk_too_small", "password_too_weak", "vm_running", "vm_not_prepared"])
const knownErrors = new Set([...rejected, "password_mismatch", "invalid_ssh_key", "receipt_invalid", "storage_unavailable_browser"])

type Access = "password" | "ssh_key" | "both"
type Source = "image" | "template"
type Image = { id: string; name: string; user: string; cpu: string; icon: string }
type Template = { vmid: number; name: string; os: "linux" | "windows"; user: string; disk_gib: number; cores: number
  memory_mib: number; bridge: string | null; vlan: number | null; storage: string }
type Prepared = { vmid: number; name: string; status: string }
type Context = {
  node: string; architecture: string; next_vmid: number
  defaults: { cores: number; memory_mib: number; disk_gib: number; bridge: string }
  images: Image[]; storages: { id: string; type: string; avail: number }[]
  import_storage: string | null; snippet_storage: string | null; can_add_content: boolean
  bridges: Record<string, { vlan_supported: boolean }>
  templates: Template[]; prepared: Prepared[]
}
type Draft = {
  vmid: string; image: string; template: string; mode: "vm" | "template"; name: string; start: boolean; onboot: boolean; agent: boolean
  user: string; access: Access; keys: string
  storage: string; disk: string; cores: string; ram: string; cpu: string
  bridge: string; vlan: string; staticIp: boolean; cidr: string; gateway: string; dns: string
}
type Summary = {
  node: string; vmid: number; name: string; mode: "vm" | "template"; image_name: string; image_file: string
  user: string; access: Access; ssh_keys: number; storage: string; disk_gib: number; cores: number; memory_mib: number
  cpu: string; bridge: string; vlan: number | null; network: { mode: string; cidr?: string; gateway?: string; nameservers?: string[] }
  start: boolean; onboot: boolean; agent_installed: boolean; added_content: string[]; import_storage: string
  template_name?: string; template_os?: "linux" | "windows"; template_disk_gib?: number
}
type Plan = { check: string; receipt: string; summary: Summary; warnings: string[] }
type Receipt = { ticket: string; title?: string; detail?: string }
type Operation = { vmid: number; status: string; phase: string; steps: string[]; progress: number | null
  reason?: string | null; created: boolean; mode?: string | null; name?: string | null; warned: string[] }

function Choice({ value, onChange, options, placeholder, label }: {
  value: string; onChange: (value: string) => void; options: { value: string; label?: string }[]
  placeholder?: string; label?: string
}) {
  const known = options.some(option => option.value === value) ? value : ""
  return <Select value={known} onValueChange={onChange}>
    <SelectTrigger className="w-full min-w-0 [&>span]:truncate" aria-label={label}><SelectValue placeholder={placeholder} /></SelectTrigger>
    <SelectContent>
      {options.map(option => <SelectItem key={option.value} value={option.value}>{option.label ?? option.value}</SelectItem>)}
    </SelectContent>
  </Select>
}

function errorCode(error: unknown) {
  return (error as { body?: { error?: string } })?.body?.error ?? "unavailable"
}

function gib(bytes: number) {
  return `${(bytes / 1024 ** 3).toFixed(1)} GiB`
}

function cpuChoices(image: Image | undefined) {
  return (image?.cpu === "x86-64-v3" ? ["x86-64-v3", "host"] : ["x86-64-v2-AES", "x86-64-v3", "host"])
}

function forImage(draft: Draft, context: Context, id: string): Draft {
  const image = context.images.find(item => item.id === id)
  const previous = context.images.find(item => item.id === draft.image)
  const suggested = (value?: Image) => value ? (draft.mode === "template" ? "tpl-" : "") + value.id.replace(/\./g, "-") : ""
  const cpu = context.architecture !== "amd64" ? "" : cpuChoices(image).includes(draft.cpu) ? draft.cpu : cpuChoices(image)[0]
  return { ...draft, image: id, cpu,
    name: !draft.name || draft.name === suggested(previous) ? suggested(image) : draft.name,
    user: !draft.user || draft.user === previous?.user ? image?.user ?? "" : draft.user }
}

function initialDraft(context: Context): Draft {
  const d = context.defaults
  return {
    vmid: String(context.next_vmid), image: "", template: "", mode: "vm", name: "", start: true, onboot: false, agent: true,
    user: "", access: "ssh_key", keys: "",
    storage: context.storages[0]?.id ?? "", disk: String(d.disk_gib), cores: String(d.cores), ram: String(d.memory_mib),
    cpu: context.architecture === "amd64" ? "x86-64-v2-AES" : "",
    bridge: context.bridges[d.bridge] ? d.bridge : Object.keys(context.bridges)[0] ?? "", vlan: "",
    staticIp: false, cidr: "", gateway: "", dns: "",
  }
}

function forTemplate(draft: Draft, context: Context, vmid: string): Draft {
  const template = context.templates.find(item => String(item.vmid) === vmid)
  if (!template) return draft
  const base = template.name.replace(/^tpl-/, "").slice(0, 60)
  const storage = context.storages.some(item => item.id === template.storage) ? template.storage : draft.storage
  const bridge = template.bridge && context.bridges[template.bridge] ? template.bridge : draft.bridge
  return { ...draft, template: vmid, name: `${base}-1`, user: template.user, cores: String(template.cores),
    ram: String(template.memory_mib), disk: String(template.disk_gib), storage, bridge,
    vlan: template.vlan ? String(template.vlan) : "", access: template.os === "windows" ? "password" : draft.access }
}

// Windows refuses a password below its default complexity, and the clone
// would start without its user: 8 characters of three kinds at least.
function windowsPassword(value: string) {
  const kinds = [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].filter(pattern => pattern.test(value)).length
  return value.length >= 8 && kinds >= 3
}

function networkFor(draft: Draft) {
  const servers = draft.dns.split(/[\s,]+/).map(value => value.trim()).filter(Boolean)
  return draft.staticIp
    ? { mode: "static", cidr: draft.cidr.trim(), gateway: draft.gateway.trim(), ...(servers.length && { nameservers: servers }) }
    : { mode: "dhcp" }
}

function cloneSpecFor(context: Context, draft: Draft) {
  return {
    node: context.node, vmid: Number(draft.vmid), template: Number(draft.template), name: draft.name.trim(),
    cores: Number(draft.cores), memory_mib: Number(draft.ram), disk_gib: Number(draft.disk), storage: draft.storage,
    bridge: draft.bridge, vlan: draft.vlan ? Number(draft.vlan) : null, network: networkFor(draft),
    user: draft.user.trim(), access: draft.access,
    ssh_keys: draft.access === "password" ? [] : draft.keys.split(/\r?\n/).map(key => key.trim()).filter(Boolean),
    start: draft.start, onboot: draft.onboot,
  }
}

function specFor(context: Context, draft: Draft) {
  const add: string[] = []
  if (!context.import_storage) add.push("import")
  if ((draft.agent || draft.access !== "ssh_key") && !context.snippet_storage && context.can_add_content) add.push("snippets")
  const servers = draft.dns.split(/[\s,]+/).map(value => value.trim()).filter(Boolean)
  return {
    node: context.node, vmid: Number(draft.vmid), image: draft.image, mode: draft.mode, name: draft.name.trim(),
    cores: Number(draft.cores), memory_mib: Number(draft.ram), disk_gib: Number(draft.disk), cpu: draft.cpu,
    storage: draft.storage, bridge: draft.bridge, vlan: draft.vlan ? Number(draft.vlan) : null,
    network: draft.staticIp
      ? { mode: "static", cidr: draft.cidr.trim(), gateway: draft.gateway.trim(), ...(servers.length && { nameservers: servers }) }
      : { mode: "dhcp" },
    user: draft.user.trim(), access: draft.access,
    ssh_keys: draft.access === "password" ? [] : draft.keys.split(/\r?\n/).map(key => key.trim()).filter(Boolean),
    agent: draft.agent, start: draft.mode === "vm" && draft.start, onboot: draft.onboot, add_content: add,
  }
}

type StepState = "pending" | "running" | "done" | "warned" | "failed" | "uncertain"

function stepStates(operation: Operation | null): { phase: string; state: StepState }[] {
  const status = operation?.status ?? "awaiting"
  if (!operation || status === "awaiting" || status === "not_submitted") {
    return [{ phase: "submit", state: status === "not_submitted" ? "failed" : "running" }, { phase: "download", state: "pending" }]
  }
  const steps = operation.steps
  const current = operation.phase === "queued" ? 0 : Math.max(0, steps.indexOf(operation.phase))
  const state: StepState = status === "succeeded" ? "done" : status === "running" ? "running"
    : status === "unknown" ? "uncertain" : "failed"
  return [{ phase: "submit", state: "done" }, ...steps.map((phase, index) => {
    const finished: StepState = operation.warned.includes(phase) ? "warned" : "done"
    if (index < current) return { phase, state: finished }
    if (index > current) return { phase, state: "pending" as StepState }
    return { phase, state: state === "done" ? finished : state }
  })]
}

function clock(ms: number) {
  const seconds = Math.max(0, Math.round(ms / 1000))
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`
}

function TaskLog({ ticket, phase, live, t }: { ticket: string; phase: string; live: boolean; t: (key: string) => string }) {
  const [lines, setLines] = useState<string[]>([])
  const [missing, setMissing] = useState(false)
  const view = useRef<HTMLPreElement>(null)
  const shown = useRef(0)
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function read() {
      try {
        for (;;) {
          const page = await fetchApi<{ lines: string[]; next_offset: number | null }>(
            `${API}/log?phase=${phase}&offset=${shown.current}`, { headers: { [HEADER]: ticket }, signal: controller.signal })
          if (controller.signal.aborted) return
          shown.current += page.lines.length
          if (page.lines.length) setLines(current => [...current, ...page.lines])
          setMissing(false)
          if (page.next_offset === null) break
        }
      } catch {
        if (controller.signal.aborted) return
        setMissing(true)
      }
      if (live) timer = setTimeout(read, 2000)
    }
    void read()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [ticket, phase, live])
  useEffect(() => { if (view.current) view.current.scrollTop = view.current.scrollHeight }, [lines])
  if (!lines.length) return missing || !live
    ? <p className="text-xs text-muted-foreground">{t("logUnavailable")}</p>
    : <Loader2 className="h-3 w-3 animate-spin text-muted-foreground" aria-hidden="true" />
  return <pre ref={view} className="max-h-56 overflow-auto whitespace-pre-wrap break-all rounded-md border border-border bg-background p-2 font-mono text-[11px] leading-relaxed text-muted-foreground">
    {lines.join("\n")}
  </pre>
}

function OperationProgress({ receipt, operation, t }: { receipt: Receipt; operation: Operation | null; t: (key: string) => string }) {
  const steps = stepStates(operation)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [now, setNow] = useState(() => Date.now())
  const times = useRef<Record<string, { from?: number; to?: number }>>({})
  const seen = Date.now()
  for (const { phase, state } of steps) {
    const time = times.current[phase] ??= {}
    if (state === "running" && time.from === undefined) time.from = seen
    if (state !== "running" && state !== "pending" && time.from !== undefined && time.to === undefined) time.to = seen
  }
  const running = steps.some(step => step.state === "running")
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [running])
  const label = (phase: string) => t("phase." + (phase === "create" && operation?.mode === "template" ? "createTemplate" : phase))
  const icon = (state: StepState) => ({
    pending: <Circle className="h-4 w-4 text-muted-foreground/50" />,
    running: <Loader2 className="h-4 w-4 animate-spin text-blue-500" />,
    uncertain: <Loader2 className="h-4 w-4 animate-spin text-amber-500" />,
    done: <Check className="h-4 w-4 text-green-500" />,
    warned: <TriangleAlert className="h-4 w-4 text-amber-500" />,
    failed: <X className="h-4 w-4 text-destructive" />,
  })[state]
  return <ol className="space-y-1" aria-label={t("steps")}>
    {steps.map(({ phase, state }) => {
      const time = times.current[phase]
      const elapsed = time?.from !== undefined ? clock((time.to ?? now) - time.from) : ""
      // Settings and disk growth are not Proxmox tasks: they have no task log.
      const logged = !["submit", "configure", "resize"].includes(phase) && state !== "pending"
      const shown = open[phase] ?? state === "failed"
      return <li key={phase} className="rounded-md px-2 py-1.5">
        <div className="flex items-center gap-3">
          <span className="flex h-5 w-5 shrink-0 items-center justify-center" aria-hidden="true">{icon(state)}</span>
          <span className={`min-w-0 flex-1 text-sm ${state === "pending" ? "text-muted-foreground" : state === "failed" ? "text-destructive" : ""}`}>
            {label(phase)}
          </span>
          <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{elapsed}</span>
        </div>
        {phase === "download" && state === "running" && <div className="ml-8 mt-2 flex items-center gap-3">
          {typeof operation?.progress === "number"
            ? <Progress value={operation.progress} className="h-2 [&>div]:bg-blue-500" aria-label={label(phase)} />
            : <div className="h-2 w-full overflow-hidden rounded-full bg-secondary" aria-hidden="true">
              <div className="h-full w-1/3 animate-pulse rounded-full bg-blue-500" />
            </div>}
          <span className="w-10 shrink-0 text-right text-xs tabular-nums text-muted-foreground">
            {typeof operation?.progress === "number" ? `${operation.progress}%` : ""}
          </span>
        </div>}
        {logged && <div className="ml-8 mt-1 space-y-1">
          <button type="button" className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
            aria-expanded={shown} onClick={() => setOpen(current => ({ ...current, [phase]: !shown }))}>
            {shown ? <ChevronDown className="h-3 w-3" aria-hidden="true" /> : <ChevronRight className="h-3 w-3" aria-hidden="true" />}
            {t(shown ? "hideLog" : "showLog")}
          </button>
          {shown && <TaskLog ticket={receipt.ticket} phase={phase} live={state === "running" || state === "uncertain"} t={t} />}
        </div>}
      </li>
    })}
  </ol>
}

// Opened by its own button, or by a caller that holds `open` (the Catalog tab).
// One button for every virtual machine ProxMenux creates; the wizard asks
// whether it comes from a cloud image or from a template. A caller such as the
// Catalog can open it with the origin already chosen.
export function CloudVmCreate({ open: held, onOpenChange, onCreated, source: initial = "image" }: {
  open?: boolean; onOpenChange?: (open: boolean) => void; onCreated?: () => void; source?: Source
}) {
  const t = useT()
  const [own, setOwn] = useState(false)
  const [editing, setEditing] = useState(false)
  const [source, setSource] = useState<Source>(initial)
  const open = held ?? own
  useEffect(() => { if (open) setSource(initial) }, [open, initial])
  function changeOpen(next: boolean) {
    if (held === undefined) setOwn(next)
    onOpenChange?.(next)
  }
  return <Dialog open={open} onOpenChange={changeOpen}>
    {held === undefined && <DialogTrigger asChild>
      <Button className="w-full shrink-0 sm:w-auto" size="sm" variant="secondary">
        <Plus className="mr-1.5 h-4 w-4" aria-hidden="true" />{t("cloudVm.createVm")}
      </Button>
    </DialogTrigger>}
    <DialogContent className={`max-h-[90dvh] w-[calc(100%_-_2rem)] max-w-2xl overflow-y-auto p-4 sm:p-6 ${editing
      ? "bg-accent [&_input:not([readonly])]:bg-background [&_textarea]:bg-background [&_[role=combobox]]:bg-background" : ""}`}>
      <DialogHeader className="pr-6">
        <DialogTitle className="flex items-center gap-2">
          <Server className="h-5 w-5 shrink-0 text-blue-500" aria-hidden="true" />
          {t(source === "template" ? "cloudVm.createFromTemplate" : "cloudVm.create")}
        </DialogTitle>
        <DialogDescription>{t(source === "template" ? "cloudVm.templateDescription" : "cloudVm.description")}</DialogDescription>
      </DialogHeader>
      {open && <CloudVmWizard source={source} onSource={setSource} onEditing={setEditing} onCreated={onCreated} />}
    </DialogContent>
  </Dialog>
}

function CloudVmWizard({ source, onSource, onEditing, onCreated }: {
  source: Source; onSource: (source: Source) => void; onEditing: (editing: boolean) => void; onCreated?: () => void
}) {
  const translate = useT()
  const t = (key: string) => translate("cloudVm." + key)
  const [context, setContext] = useState<Context | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [step, setStep] = useState(0)
  const [password, setPassword] = useState("")
  const [confirmation, setConfirmation] = useState("")
  const [plan, setPlan] = useState<Plan | null>(null)
  const [receipt, setReceipt] = useState<Receipt | null>(null)
  const [operation, setOperation] = useState<Operation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [refresh, setRefresh] = useState(0)
  const [converting, setConverting] = useState<number | null>(null)
  const revision = useRef(0)
  const submitting = useRef(false)
  const notified = useRef(false)
  const lastPlan = useRef<Plan | null>(null)
  if (plan) lastPlan.current = plan
  const state = operation?.status
  const chosen = source === "template" ? context?.templates.find(item => String(item.vmid) === draft?.template) : undefined
  const windows = chosen?.os === "windows"

  useEffect(() => {
    const controller = new AbortController()
    try {
      const saved = sessionStorage.getItem(RECEIPT)
      if (saved) {
        setReceipt(JSON.parse(saved) as Receipt)
        return
      }
    } catch {
      setError("storage_unavailable_browser")
      return
    }
    fetchApi<Context>(API + "/context", { signal: controller.signal }).then(data => {
      setContext(data)
      setDraft(initialDraft(data))
    }).catch(error => { if (!controller.signal.aborted) setError(errorCode(error)) })
    return () => controller.abort()
  }, [refresh])

  const editing = Boolean(context && draft && !receipt && step < 4)
  useEffect(() => { onEditing(editing) }, [editing, onEditing])
  useEffect(() => {
    if (step === 4 && !plan && !busy && !error && !receipt && context && draft) void checkPlan()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, plan, busy, error, receipt, context, draft])

  useEffect(() => {
    if (!receipt || (state && finalStates.has(state))) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function status() {
      try {
        const data = await fetchApi<Operation>(API + "/status", { headers: { [HEADER]: receipt!.ticket }, signal: controller.signal })
        if (controller.signal.aborted) return
        setOperation(data)
        setError("")
        if (!finalStates.has(data.status)) timer = setTimeout(status, 1500)
      } catch (error) {
        if (controller.signal.aborted) return
        const code = errorCode(error)
        setError(code)
        if (code !== "receipt_invalid") timer = setTimeout(status, 5000)
      }
    }
    void status()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [receipt, state])

  useEffect(() => {
    if ((state === "succeeded" || state === "partial") && !notified.current) {
      notified.current = true
      onCreated?.()
    }
  }, [state, onCreated])

  function invalidate() {
    revision.current++
    setPlan(null)
    setError("")
  }

  function update(patch: Partial<Draft>) {
    invalidate()
    setDraft(current => current && { ...current, ...patch })
  }

  async function next(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !context || !draft) return
    if (step === 0 && !(source === "template" ? draft.template : draft.image)) return setError("invalid_field")
    if (draft.access !== "ssh_key" && (step === 1 || step === 4) && (password.length < 5 || password !== confirmation)) {
      setStep(1)
      return setError(password.length < 5 ? "invalid_field" : "password_mismatch")
    }
    if (draft.access !== "ssh_key" && (step === 1 || step === 4) && windows && !windowsPassword(password)) {
      setStep(1)
      return setError("password_too_weak")
    }
    if (step === 1 && draft.access !== "password" && (/PRIVATE KEY/.test(draft.keys) || !draft.keys.trim())) {
      return setError("invalid_ssh_key")
    }
    if (step === 2 && !draft.storage) return setError("invalid_field")
    if (step < 4) {
      setError("")
      return setStep(step + 1)
    }
    await checkPlan()
  }

  async function checkPlan() {
    if (busy || !context || !draft) return
    invalidate()
    const current = revision.current
    setBusy(true)
    try {
      const result = source === "template"
        ? await fetchApi<Plan>(API + "/template/plan", { method: "POST", body: JSON.stringify({ spec: cloneSpecFor(context, draft) }) })
        : await fetchApi<Plan>(API + "/plan", { method: "POST", body: JSON.stringify({ spec: specFor(context, draft) }) })
      if (current === revision.current) setPlan(result)
    } catch (error) {
      setError(errorCode(error))
    } finally {
      setBusy(false)
    }
  }

  async function create() {
    if (!plan || busy || submitting.current) return
    submitting.current = true
    setBusy(true)
    setError("")
    const summary = plan.summary
    const pending: Receipt = {
      ticket: plan.receipt,
      title: `${summary.mode === "template" ? t("template") : "VM"} ${summary.vmid} · ${summary.name}`,
      detail: [source === "template" ? `${t("template")} ${summary.template_name}` : summary.image_name,
        `${summary.storage} · ${summary.disk_gib} GiB`, `${summary.cores} CPU · ${summary.memory_mib} MiB`].join(" · "),
    }
    try {
      try {
        sessionStorage.setItem(RECEIPT, JSON.stringify(pending))
      } catch {
        setError("storage_unavailable_browser")
        return
      }
      setReceipt(pending)
      setOperation(await fetchApi<Operation>(API + (source === "template" ? "/template/create" : "/create"), {
        method: "POST",
        body: JSON.stringify({ check: plan.check, confirmed: true, accepted_warnings: plan.warnings,
          ...(summary.access !== "ssh_key" && { password }) }),
      }))
    } catch (error) {
      const code = errorCode(error)
      if (rejected.has(code)) {
        sessionStorage.removeItem(RECEIPT)
        setReceipt(null)
        setPlan(null)
      }
      setError(code)
    } finally {
      setPassword("")
      setConfirmation("")
      setBusy(false)
      submitting.current = false
    }
  }

  async function loadKey(file: File | undefined) {
    if (!file) return
    try {
      if (file.size > 32768) throw new Error()
      const key = (await file.text()).trim()
      if (!key || /PRIVATE KEY/.test(key)) throw new Error()
      invalidate()
      setDraft(current => current && { ...current, keys: [current.keys.trim(), key].filter(Boolean).join("\n") })
    } catch {
      setError("invalid_ssh_key")
    }
  }

  function chooseSource(next: Source, mode: Draft["mode"] = "vm") {
    if (next === source || !context) return
    invalidate()
    setPassword("")
    setConfirmation("")
    setDraft({ ...initialDraft(context), mode })
    setStep(0)
    onSource(next)
  }

  // A prepared Windows machine, stopped after Sysprep, becomes a template.
  async function convert(machine: Prepared) {
    if (!context || busy || submitting.current) return
    submitting.current = true
    setBusy(true)
    setError("")
    try {
      const checked = await fetchApi<{ check: string; receipt: string; warnings: string[] }>(API + "/convert/plan", {
        method: "POST", body: JSON.stringify({ spec: { node: context.node, vmid: machine.vmid } }) })
      const pending: Receipt = { ticket: checked.receipt, title: `${t("template")} ${machine.vmid} · ${machine.name}`,
        detail: t("convertDetail") }
      try {
        sessionStorage.setItem(RECEIPT, JSON.stringify(pending))
      } catch {
        setError("storage_unavailable_browser")
        return
      }
      setReceipt(pending)
      setOperation(await fetchApi<Operation>(API + "/convert/run", { method: "POST",
        body: JSON.stringify({ check: checked.check, confirmed: true, accepted_warnings: checked.warnings }) }))
    } catch (error) {
      const code = errorCode(error)
      if (rejected.has(code)) {
        sessionStorage.removeItem(RECEIPT)
        setReceipt(null)
      }
      setError(code)
    } finally {
      setConverting(null)
      setBusy(false)
      submitting.current = false
    }
  }

  function clearResult() {
    sessionStorage.removeItem(RECEIPT)
    setOperation(null)
    setReceipt(null)
    setContext(null)
    setDraft(null)
    setStep(0)
    invalidate()
    notified.current = false
    setRefresh(value => value + 1)
  }

  const errorMessage = error && <p role="alert" className="rounded-md border border-destructive/40 p-2 text-sm text-destructive">
    {t(knownErrors.has(error) ? "error." + error : "error.unavailable")}
  </p>

  if (receipt) {
    const final = Boolean(state && finalStates.has(state))
    const outcome = state && state !== "running" && state !== "awaiting"
      ? t(operation?.reason && state !== "succeeded" ? "reason." + (operation.reason.endsWith("_failed") || operation.reason.endsWith("_timeout")
        ? operation.reason.replace(/_timeout$/, "_failed") : "other") : "status." + state) : ""
    const tone = state === "succeeded" ? "border-green-500/40 text-green-600 dark:text-green-400"
      : state === "failed" || state === "not_submitted" ? "border-destructive/40 text-destructive"
        : state === "partial" ? "border-amber-500/40 text-amber-600 dark:text-amber-400" : "border-border text-muted-foreground"
    return <div className="space-y-3">
      <div className="rounded-lg border border-border bg-card p-3 sm:p-4">
        {receipt.title && <div className="mb-3 border-b border-border pb-3">
          <p className="break-all font-semibold">{receipt.title}</p>
          {receipt.detail && <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">{receipt.detail}</p>}
        </div>}
        <OperationProgress receipt={receipt} operation={operation} t={t} />
      </div>
      {outcome && <p role="status" className={`rounded-md border p-2 text-sm ${tone}`}>{outcome}</p>}
      {state === "running" && <p className="text-xs text-muted-foreground">{t("closeHint")}</p>}
      {state === "partial" && <p className="text-sm text-muted-foreground">{t("partialHelp")}</p>}
      {errorMessage}
      <div className="flex flex-wrap justify-end gap-2">
        <DialogClose asChild><Button type="button" variant="outline">{t("close")}</Button></DialogClose>
        {(final || error === "receipt_invalid") && <Button type="button" className={primary} onClick={clearResult}>{t("newDraft")}</Button>}
      </div>
    </div>
  }

  if (!context || !draft) return <div className="space-y-3">
    {errorMessage || <p role="status" className="text-sm text-muted-foreground">{t("loading")}</p>}
    {error && <Button type="button" variant="outline" onClick={() => { setError(""); setRefresh(value => value + 1) }}>{t("retry")}</Button>}
  </div>

  const field = (key: string, child: ReactNode, help?: string) => <label className="block space-y-1 text-sm">
    <span>{t(key)}</span>{child}{help && <span className="block text-xs text-muted-foreground">{help}</span>}
  </label>
  const input = (name: "vmid" | "name" | "user" | "disk" | "cores" | "ram" | "vlan" | "cidr" | "gateway" | "dns",
    label: string, options: ComponentProps<typeof Input> = {}) =>
    field(label, <Input value={draft[name]} onChange={event => update({ [name]: event.target.value })} {...options} />)
  const check = (key: "start" | "onboot" | "agent" | "staticIp", label: string) =>
    <label className="flex items-center gap-3 text-sm">
      <Switch className={switchClass} checked={draft[key]} onCheckedChange={checked => update({ [key]: checked })} />{t(label)}
    </label>
  const number = (min: number, max: number) => ({ type: "number", min, max, step: 1, required: true })
  const image = context.images.find(item => item.id === draft.image)
  const shown = plan ?? (busy ? lastPlan.current : null)
  const summary = shown?.summary
  const yesNo = (value: boolean) => t(value ? "yes" : "no")
  const rows = summary ? [
    source === "template"
      ? [t("system"), `${summary.node} · VM ${summary.vmid} · ${summary.name}`,
        `${t("templateSource")} · ${summary.template_name} (${summary.template_os === "windows" ? "Windows" : "Linux"})`,
        `${t("start")} · ${yesNo(summary.start)} / ${t("onboot")} · ${yesNo(summary.onboot)}`]
      : [t("system"), `${summary.node} · ${summary.mode === "template" ? t("template") : "VM"} ${summary.vmid} · ${summary.name}`,
        `${summary.image_name} · ${summary.image_file}`,
        summary.mode === "vm" ? `${t("start")} · ${yesNo(summary.start)} / ${t("onboot")} · ${yesNo(summary.onboot)}` : "",
        `${t("agent")} · ${t(summary.agent_installed ? "agentInstalled" : "agentNotInstalled")}`],
    [t("access"), `${t("user")} · ${summary.user}`, t("access_" + summary.access) + (summary.ssh_keys ? ` · ${summary.ssh_keys} ${t("keys")}` : "")],
    [t("resources"), `${summary.storage} · ${summary.disk_gib} GiB`,
      `${t("cores")} · ${summary.cores} / RAM · ${summary.memory_mib} MiB${summary.cpu ? ` / CPU · ${summary.cpu}` : ""}`],
    [t("network"), [summary.bridge, summary.vlan && `VLAN ${summary.vlan}`, summary.network.cidr ?? "DHCP", summary.network.gateway].filter(Boolean).join(" · "),
      summary.network.nameservers?.length ? `DNS · ${summary.network.nameservers.join(", ")}` : ""],
  ] : []

  return <>
    <ol className="grid grid-cols-5 gap-1" aria-label={t("steps")}>
      {groups.map(({ key, icon: Icon }, index) => <li key={key} aria-current={index === step ? "step" : undefined}
        className={`flex min-w-0 flex-col items-center gap-1 rounded-md px-0.5 py-2 text-center text-[10px] sm:px-1 sm:text-xs ${step === index ? "bg-blue-500/10 font-medium text-blue-600 dark:text-blue-400" : "text-muted-foreground"}`}>
        <Icon className="h-4 w-4" aria-hidden="true" />{t(key)}
      </li>)}
    </ol>
    <form className="space-y-3" onSubmit={next}>
      <fieldset disabled={busy} className="space-y-3">
        {step === 0 && <div role="radiogroup" aria-label={t("sourceLabel")} className="grid grid-cols-2 gap-2">
          {(["image", "template"] as const).map(option => <button key={option} type="button" role="radio" aria-checked={source === option}
            onClick={() => chooseSource(option)}
            className={`rounded-md border px-3 py-2 text-left text-sm transition-colors ${source === option
              ? "border-blue-500 bg-blue-500/10 font-medium text-blue-600 dark:text-blue-400" : "border-border hover:bg-muted"}`}>
            {t(option === "image" ? "sourceImage" : "sourceTemplate")}
          </button>)}
        </div>}
        {step === 0 && source === "template" && <>
          <div className="grid gap-3 sm:grid-cols-2">
            {field("node", <Input readOnly value={context.node} />)}
            {input("vmid", "vmid", number(100, 999999999))}
          </div>
          {context.templates.length
            ? field("templateSource", <Choice value={draft.template} label={t("templateSource")} placeholder={t("selectTemplate")}
              onChange={value => { invalidate(); setDraft(current => current && forTemplate(current, context, value)) }}
              options={context.templates.map(item => ({ value: String(item.vmid),
                label: `${item.vmid} · ${item.name} · ${item.os === "windows" ? "Windows" : "Linux"}` }))} />, t("templateSourceHelp"))
            : <div role="note" className="space-y-2 rounded-md border p-3 text-sm text-muted-foreground">
              <p>{t("noTemplates")}</p>
              <p>{t("noTemplatesLinux")}</p>
              <Button type="button" size="sm" variant="outline" onClick={() => chooseSource("image", "template")}>
                {t("templateFromImage")}
              </Button>
              <p>{t("noTemplatesWindows")}</p>
            </div>}
          {input("name", "name", { required: true, maxLength: 63, pattern: "[A-Za-z0-9]([A-Za-z0-9\\-]{0,61}[A-Za-z0-9])?" })}
          <div className="space-y-2">
            {check("start", "start")}
            {check("onboot", "onboot")}
          </div>
          {context.prepared.length > 0 && <section className="space-y-2 rounded-md border p-2">
            <h3 className="text-sm font-semibold">{t("preparedTitle")}</h3>
            <p className="text-xs text-muted-foreground">{t("preparedHelp")}</p>
            {context.prepared.map(machine => <div key={machine.vmid} className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <span className="min-w-0 [overflow-wrap:anywhere]">{machine.vmid} · {machine.name}
                {machine.status !== "stopped" && <span className="block text-xs text-muted-foreground">{t("preparedRunning")}</span>}</span>
              {machine.status === "stopped" && (converting === machine.vmid
                ? <Button type="button" size="sm" className={primary} disabled={busy} onClick={() => void convert(machine)}>{t("confirmConvert")}</Button>
                : <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => setConverting(machine.vmid)}>{t("convert")}</Button>)}
            </div>)}
          </section>}
        </>}
        {step === 0 && source === "image" && <>
          <div className="grid gap-3 sm:grid-cols-2">
            {field("node", <Input readOnly value={context.node} />)}
            {input("vmid", "vmid", number(100, 999999999))}
          </div>
          {field("image", <Choice value={draft.image} label={t("image")} placeholder={t("selectImage")}
            onChange={value => { invalidate(); setDraft(current => current && forImage(current, context, value)) }}
            options={context.images.map(item => ({ value: item.id, label: item.name }))} />, t("imageHelp"))}
          {field("mode", <Choice value={draft.mode} label={t("mode")} onChange={value => {
            invalidate()
            setDraft(current => {
              if (!current) return current
              const mode = value as Draft["mode"]
              const base = current.image.replace(/\./g, "-")
              const name = current.name === base || current.name === "tpl-" + base ? (mode === "template" ? "tpl-" : "") + base : current.name
              return { ...current, mode, name }
            })
          }} options={[{ value: "vm", label: t("mode_vm") }, { value: "template", label: t("mode_template") }]} />,
          draft.mode === "template" ? t("templateHelp") : undefined)}
          {input("name", "name", { required: true, maxLength: 63, pattern: "[A-Za-z0-9]([A-Za-z0-9\\-]{0,61}[A-Za-z0-9])?" })}
          <div className="space-y-2">
            {draft.mode === "vm" && check("start", "start")}
            {check("onboot", "onboot")}
            {check("agent", "agent")}
            {draft.agent && !context.snippet_storage && <p className="pl-12 text-xs text-muted-foreground">
              {t(context.can_add_content ? "snippetsAdded" : "snippetsUnavailable")}</p>}
          </div>
        </>}
        {step === 1 && <>
          {windows
            ? field("user", <Input readOnly value={draft.user} />, t("windowsUserHelp"))
            : input("user", "user", { required: true, maxLength: 32, pattern: "[a-z_][a-z0-9_\\-]{0,31}" })}
          {field("access", <Choice value={draft.access} label={t("access")} onChange={value => {
            setPassword("")
            setConfirmation("")
            update({ access: value as Access })
          }} options={(["ssh_key", "password", "both"] as const).map(mode => ({ value: mode, label: t("access_" + mode) }))} />)}
          {windows && draft.access !== "ssh_key" && <p className="text-xs text-muted-foreground">{t("windowsPasswordHelp")}</p>}
          {draft.access !== "ssh_key" && <div className="grid gap-3 sm:grid-cols-2">
            {field("password", <Input type="password" autoComplete="new-password" required minLength={5} maxLength={256}
              value={password} onChange={event => { invalidate(); setPassword(event.target.value) }} />)}
            {field("confirmPassword", <Input type="password" autoComplete="new-password" required maxLength={256}
              value={confirmation} onChange={event => { invalidate(); setConfirmation(event.target.value) }} />)}
          </div>}
          {draft.access !== "password" && <>
            {field("publicKeys", <Textarea required maxLength={32768} value={draft.keys} onChange={event => update({ keys: event.target.value })} />)}
            {field("keyFile", <Input type="file" accept=".pub,.txt" onChange={event => {
              void loadKey(event.target.files?.[0])
              event.target.value = ""
            }} />)}
          </>}
        </>}
        {step === 2 && <div className="grid gap-3 sm:grid-cols-2">
          {field("storage", <Choice value={draft.storage} onChange={value => update({ storage: value })} label={t("storage")}
            placeholder={t("selectStorage")} options={context.storages.map(storage => ({ value: storage.id, label: `${storage.id} · ${gib(storage.avail)}` }))} />)}
          {input("disk", "disk", number(chosen?.disk_gib ?? 4, 65536))}
          {input("cores", "cores", number(1, 512))}
          {input("ram", "ram", number(256, 4194304))}
          {source === "image" && context.architecture === "amd64" && field("cpu", <Choice value={draft.cpu} label={t("cpu")} onChange={value => update({ cpu: value })}
            options={cpuChoices(image).map(value => ({ value, label: t("cpu_" + value) }))} />)}
        </div>}
        {step === 3 && <>
          {field("bridge", <Choice value={draft.bridge} onChange={value => update({ bridge: value, vlan: "" })} label={t("bridge")}
            options={Object.keys(context.bridges).map(bridge => ({ value: bridge }))} />)}
          {context.bridges[draft.bridge]?.vlan_supported && input("vlan", "vlan", { ...number(1, 4094), required: false })}
          {check("staticIp", "staticIp")}
          {draft.staticIp && <div className="grid gap-3 sm:grid-cols-2">
            {input("cidr", "cidr", { required: true, placeholder: "192.0.2.10/24" })}
            {input("gateway", "gateway", { required: true, placeholder: "192.0.2.1" })}
            {input("dns", "dns", { placeholder: t("hostDns") })}
          </div>}
        </>}
        {step === 4 && <>
          {!summary && busy && <p role="status" className="flex items-center gap-2 rounded-md border bg-card p-3 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />{t("checking")}
          </p>}
          {summary && shown && <div className={`space-y-2 transition-opacity ${plan ? "" : "opacity-60"}`}>
            {rows.map(([label, ...values], index) => <section key={label} className="rounded-md border p-2">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">{label}</h3>
                <Button type="button" size="sm" variant="ghost" onClick={() => { invalidate(); setStep(index) }}>{t("edit")}</Button>
              </div>
              {values.filter(Boolean).map((value, valueIndex) => <p className="text-sm text-muted-foreground [overflow-wrap:anywhere]" key={valueIndex}>{value}</p>)}
            </section>)}
            {(summary.added_content ?? []).map(content => <p key={content} role="note"
              className="flex items-start gap-2 rounded-md border border-blue-500/40 bg-blue-500/10 p-2 text-sm text-blue-700 dark:text-blue-300">
              <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />{t("contentAdded_" + content)}
            </p>)}
            {shown.warnings.map(warning => <p key={warning} role="note"
              className="flex items-start gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-sm text-amber-700 dark:text-amber-300">
              <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />{t("warning." + warning)}
            </p>)}
            <p className="text-xs text-muted-foreground">{t(source === "template" ? "cloneNote" : "checksumNote")}</p>
          </div>}
        </>}
      </fieldset>
      {errorMessage}
      <div className="flex flex-wrap justify-between gap-2 border-t pt-3">
        <DialogClose asChild><Button type="button" variant="outline">{t("cancel")}</Button></DialogClose>
        <div className="flex flex-wrap justify-end gap-2">
          {step > 0 && <Button type="button" variant="outline" disabled={busy}
            onClick={() => { invalidate(); setStep(step - 1) }}><ArrowLeft className="mr-1 h-4 w-4" />{t("back")}</Button>}
          {step < 4 && <Button type="submit" className={primary}
            disabled={busy || (step === 0 && !(source === "template" ? draft.template : draft.image))}>
            {t("next")}<ArrowRight className="ml-1 h-4 w-4" />
          </Button>}
          {step === 4 && !plan && <Button type="submit" className={primary} disabled={busy}>{t(busy ? "checking" : "check")}</Button>}
          {step === 4 && plan && <Button type="button" className={primary} disabled={busy} onClick={() => void create()}>
            {t(plan.summary.mode === "template" ? "confirmTemplate" : "confirmCreate")}
          </Button>}
        </div>
      </div>
    </form>
  </>
}
