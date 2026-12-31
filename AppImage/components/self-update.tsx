"use client"

import { useEffect, useRef, useState } from "react"
import * as Confirm from "@radix-ui/react-alert-dialog"
import { Button } from "./ui/button"
import { getAuthToken } from "@/lib/api-config"
import { useT } from "@/lib/i18n/provider"
import { useAccess } from "@/lib/access"

type Channel = "stable" | "beta"
type Release = { available: string | null; state: "available" | "current" | "unknown"; checked_at: string | null }
export type Versions = Release & {
  channel: Channel
  installed: string | null
  channels?: Record<Channel, Release>
  show_all_channels?: boolean
}
type Plan = { channel: Channel; expected_channel: Channel; installed: string; expected_version: string }
type Job = { state: string; started_at: string | null }
type Step = "running" | "connecting" | "failed" | "uncertain" | "changed" | "completed"
const base = "/api/proxmenux/self-update/"
const key = "proxmenux.selfUpdate.pending"

function remember(job: Pending | null) {
  try {
    if (job) sessionStorage.setItem(key, JSON.stringify(job))
    else sessionStorage.removeItem(key)
  } catch { /* Still follow the update in memory when storage is disabled. */ }
}

type Pending = { previous: string | null; started: string | null }
function resume(): Pending | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || "null")
    const valid = (v: unknown) => v === null || typeof v === "string"
    return saved && valid(saved.previous) && valid(saved.started) ? saved : null
  } catch { return null }
}

function verified(release?: Release) {
  return release && ["available", "current"].includes(release.state) &&
    release.checked_at && Number.isFinite(Date.parse(release.checked_at)) &&
    release.available && /^\d+(?:\.\d+){1,5}$/.test(release.available) ? release.available : null
}

function targetPlan(value: Versions | null, channel: Channel): Plan | null {
  if (!value?.installed || !value.channels || value.state === "unknown") return null
  const release = value.channels[channel]
  const version = verified(release)
  if (!version) return null
  if (value.channel === channel) {
    if (value.state !== "available" || release.state !== "available" || value.available !== version) return null
  } else if (value.channel === "stable" && value.show_all_channels !== true) return null
  return { channel, expected_channel: value.channel, installed: value.installed, expected_version: version }
}

// All retries are reads. A network error on POST may mean that Monitor is
// already restarting, so never submit it again or trust a previous result.
async function request(url: string, body?: Plan & { confirm: true; confirm_channel_change: boolean }) {
  const token = getAuthToken()
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), body ? 30000 : 8000)
  try {
    const response = await fetch(url, {
      method: body ? "POST" : "GET", signal: controller.signal, cache: "no-store",
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: body && JSON.stringify(body),
    })
    if (body && response.status >= 400 && response.status < 500) return null
    if (response.status !== (body ? 202 : 200)) throw Error("unavailable")
    const job: Job = await response.json()
    if (!job || (job.started_at !== null && typeof job.started_at !== "string") || !["idle", "running", "success", "failed", "cancelled", "unknown"].includes(job.state)) throw Error("invalid")
    return job
  } finally { clearTimeout(timeout) }
}

function follow(job: Job | null, pending: Pending): Step {
  if (!job?.started_at || job.started_at === pending.previous) return "connecting"
  if (pending.started && pending.started !== job.started_at) return "uncertain"
  if (job.state === "running") return "running"
  if (job.state === "success") return "completed"
  if (job.state === "failed" || job.state === "cancelled") return "failed"
  return "connecting"
}

export function SelfUpdate({ value, getApiUrl, busy, onBusyChange }: {
  value: Versions | null; getApiUrl: (path: string) => string; busy: boolean; onBusyChange?: (active: boolean) => void
}) {
  const t = useT()
  const { mode, capabilities } = useAccess()
  const allowed = capabilities.update && mode !== "read_only" && mode !== "undecided"
  const canSwitch = allowed && capabilities.admin
  const [dialog, setDialog] = useState<Versions | null>(null)
  const [channel, setChannel] = useState<Channel>("stable")
  const [accepted, setAccepted] = useState(false)
  const [step, setStep] = useState<Step | null>(null)
  const [pending, setPending] = useState<Pending | null>(resume)
  const sending = useRef(false)
  const alive = useRef(false)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  useEffect(() => {
    if (!allowed || !pending) return
    let disposed = false, missed = 0, current = pending
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      const job = await request(getApiUrl(base + "status")).catch(() => null)
      if (disposed) return
      let result = follow(job, current)
      if (result === "running") {
        missed = 0
        if (!current.started) {
          current = { ...current, started: job!.started_at }
          remember(current)
        }
      }
      if (result === "connecting" && ++missed >= 30) result = "uncertain"
      setStep(result)
      if (result === "running" || result === "connecting") {
        timer = setTimeout(poll, 3000)
      } else {
        sending.current = false
        setPending(null)
        remember(null)
        window.dispatchEvent(new Event("proxmenux-updated"))
      }
    }
    void poll()
    return () => { disposed = true; clearTimeout(timer) }
  }, [pending, getApiUrl, allowed])

  const following = !!pending || step === "running" || step === "connecting"
  useEffect(() => {
    if (!following || !onBusyChange) return
    onBusyChange(true)
    return () => onBusyChange(false)
  }, [following, onBusyChange])

  if (!value && !step && !pending) return null
  const other = value?.channel === "beta" ? "stable" : "beta"
  const options: Channel[] = dialog ? [dialog.channel] : []
  const showOther = (v: Versions) => v.channels && (v.channel === "beta" || v.show_all_channels === true)
  if (dialog && canSwitch && showOther(dialog)) options.push(dialog.channel === "stable" ? "beta" : "stable")
  const canChoose = value && (targetPlan(value, value.channel) || (canSwitch && targetPlan(value, other)))
  const plan = targetPlan(dialog, channel)
  const switching = dialog?.channel !== channel
  const changed = !value || !dialog || value.channel !== dialog.channel || value.installed !== dialog.installed ||
    (!!plan && plan.expected_version !== targetPlan(value, channel)?.expected_version)
  const locked = busy || following
  const canSend = allowed && !locked && !changed && !!plan && (!switching || (canSwitch && accepted))
  const submit = async () => {
    if (sending.current || !canSend || !plan) return
    sending.current = true
    setDialog(null)
    setStep("connecting")
    // A tab may outlive a rollback to a Monitor whose run endpoint ignores
    // the requested channel. Require a channel-aware version reply first.
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 12000)
    const token = getAuthToken()
    const current = await fetch(getApiUrl("/api/health/proxmenux-version"), {
      headers: token ? { Authorization: `Bearer ${token}` } : {}, signal: controller.signal, cache: "no-store",
    }).then(response => response.ok ? response.json() : null).catch(() => null).finally(() => clearTimeout(timeout))
    const fresh = targetPlan(current, plan.channel)
    if (!alive.current) return
    if (!fresh || fresh.expected_channel !== plan.expected_channel || fresh.expected_version !== plan.expected_version ||
        fresh.installed !== plan.installed) {
      sending.current = false
      setStep("changed")
      window.dispatchEvent(new Event("proxmenux-updated"))
      return
    }
    const previous = await request(getApiUrl(base + "status")).catch(() => null)
    if (!alive.current) return
    if (!previous || previous.state === "unknown" || previous.state === "running") {
      sending.current = false
      setStep("changed")
      return
    }
    const tracking: Pending = { previous: previous.started_at, started: null }
    remember(tracking)
    try {
      const response = await request(getApiUrl(base + "run"), {
        ...plan, confirm: true, confirm_channel_change: switching && accepted,
      })
      if (!response) {
        remember(null)
        sending.current = false
        setStep("changed")
        window.dispatchEvent(new Event("proxmenux-updated"))
        return
      }
      tracking.started = response.started_at
      remember(tracking)
    } catch { /* Inspect status after a lost response. */ }
    if (alive.current) setPending(tracking)
  }
  return <div className="mx-3 text-xs">
    {value && showOther(value) && <p className="mt-2 text-muted-foreground">
      {t("healthStatus.versions." + other)} · {verified(value.channels?.[other]) ?? t("healthStatus.versions.unverified")}
    </p>}
    {allowed && <>
      {step && <p role="status" className="mt-2">{t("healthStatus.selfUpdate." + step)}</p>}
      {canChoose && !locked && <Button size="sm" className="mt-2" onClick={() => {
        setChannel(value.channel); setAccepted(false); setDialog(value)
      }}>{t("healthStatus.selfUpdate.open")}</Button>}
      {dialog && <Confirm.Root open onOpenChange={open => { if (!open) setDialog(null) }}><Confirm.Portal>
        <Confirm.Overlay className="fixed inset-0 bg-black/75 z-[70]" />
        <Confirm.Content className="fixed z-[80] w-[92vw] max-w-lg max-h-[90dvh] overflow-y-auto rounded-lg border bg-card text-foreground p-5 shadow-lg text-sm space-y-4"
          style={{ top: "50%", left: "50%", transform: "translate(-50%,-50%)" }}>
          <Confirm.Title className="text-base font-semibold">{t("healthStatus.versions.title")}</Confirm.Title>
          <Confirm.Description>{t("healthStatus.selfUpdate.impact")}</Confirm.Description>
          <p>{t("healthStatus.versions.installed")} · {t("healthStatus.versions." + dialog.channel)} · {dialog.installed}</p>
          <fieldset className="space-y-2"><legend>{t("healthStatus.selfUpdate.target")}</legend>
            {options.map(option =>
              <label key={option} className="flex items-center gap-2 min-h-9">
                <input type="radio" name="release" checked={channel === option} disabled={!verified(dialog.channels?.[option])}
                  onChange={() => { setChannel(option); setAccepted(false) }} />
                {t("healthStatus.versions." + option)} · {verified(dialog.channels?.[option]) ?? t("healthStatus.versions.unverified")}
              </label>)}
          </fieldset>
          {switching && <><p className="text-amber-500">{t("healthStatus.selfUpdate." + channel)}</p>
            <label className="flex items-center gap-2"><input type="checkbox" checked={accepted} onChange={event => setAccepted(event.target.checked)} />
              {t(channel === "beta" ? "healthStatus.selfUpdate.risk" : "healthStatus.selfUpdate.leave")}</label></>}
          {changed && <p role="alert">{t("healthStatus.selfUpdate.changed")}</p>}
          <div className="flex flex-wrap justify-end gap-2">
            <Confirm.Cancel asChild><Button variant="outline">{t("healthStatus.restart.cancel")}</Button></Confirm.Cancel>
            <Button disabled={!canSend} onClick={() => void submit()}>{t("healthStatus.selfUpdate.confirm")}</Button>
          </div>
        </Confirm.Content>
      </Confirm.Portal></Confirm.Root>}
    </>}
  </div>
}
