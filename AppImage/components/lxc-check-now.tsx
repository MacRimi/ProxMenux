"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { Loader2, RefreshCw } from "lucide-react"
import { Button } from "./ui/button"
import { fetchApi } from "../lib/api-config"
import { useI18n } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"
import { useIsPbs } from "../lib/use-platform"
import { describeLastCheck, describeNextCheck, type LxcUpdateSchedule } from "../lib/lxc-update-schedule"

/** "Check now" in the VMs & LXCs header; its tooltip says when the automatic check ran and runs next. */
export function LxcCheckNow({ onFinished }: { onFinished: () => void }) {
  const { t, language } = useI18n()
  const { capabilities } = useAccess()
  const isPbs = useIsPbs()
  const [schedule, setSchedule] = useState<LxcUpdateSchedule | null>(null)
  const [error, setError] = useState<string | null>(null)
  const finished = useRef(onFinished)
  finished.current = onFinished
  const wasBusy = useRef(false)
  const busy = schedule?.state === "queued" || schedule?.state === "running"
  const cooldown = schedule?.cooldown_seconds ?? 0

  const load = useCallback(() => {
    fetchApi<LxcUpdateSchedule>("/api/lxc-updates/schedule")
      .then(setSchedule)
      .catch(() => setSchedule(null))
  }, [])

  useEffect(load, [load])

  // Follow a queued or running check; refresh the guest list once it ends.
  useEffect(() => {
    if (busy) {
      wasBusy.current = true
      const timer = window.setInterval(load, 3000)
      return () => window.clearInterval(timer)
    }
    if (wasBusy.current) {
      wasBusy.current = false
      finished.current()
    }
  }, [busy, load])

  // Enable the button again when the cooldown after the last check ends.
  useEffect(() => {
    if (busy || cooldown <= 0) return
    const timer = window.setTimeout(load, cooldown * 1000)
    return () => window.clearTimeout(timer)
  }, [busy, cooldown, load])

  async function checkNow() {
    setError(null)
    try {
      await fetchApi("/api/lxc-updates/check-now", { method: "POST" })
    } catch (e) {
      const status = (e as { status?: number }).status
      setError(t(status === 409 ? "vmLxc.checkNow.busy" : status === 429 ? "vmLxc.checkNow.cooldown" : "vmLxc.checkNow.failed"))
    }
    load()
  }

  if (isPbs || !schedule?.enabled || !capabilities.update) return null

  const label = busy ? t("vmLxc.checkNow.checking") : t("vmLxc.checkNow.button")
  const tooltip = [
    label,
    t("settings.lxcUpdateDetection.lastCheck", { time: describeLastCheck(schedule.last_check_finished_at, t, language) }),
    t("settings.lxcUpdateDetection.nextCheck", { time: describeNextCheck(schedule.next_check_at, t, language) }),
    ...(cooldown > 0 && !busy ? [t("vmLxc.checkNow.cooldown")] : []),
  ].join("\n")

  return (
    <>
      {/* The tooltip is on a wrapper: a disabled button gets no pointer events. */}
      <span className="flex" title={tooltip}>
        <Button variant="outline" size="icon" className="h-7 w-7" aria-label={label}
          disabled={busy || cooldown > 0} onClick={checkNow}>
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
        </Button>
      </span>
      {error && <span role="status" className="text-xs text-red-500">{error}</span>}
    </>
  )
}
