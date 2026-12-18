"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { Loader2, RefreshCw } from "lucide-react"
import { Button } from "./ui/button"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"
import { useIsPbs } from "../lib/use-platform"
import { describeLastCheck, describeNextCheck, type LxcUpdateSchedule } from "../lib/lxc-update-schedule"

/** VMs & LXCs header: when the automatic update check ran and runs next, and "Check now". */
export function LxcCheckNow({ onFinished }: { onFinished: () => void }) {
  const t = useT()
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

  if (isPbs || !schedule?.enabled) return null

  return (
    <div className="ml-auto flex flex-wrap items-center justify-end gap-x-3 gap-y-1 max-sm:w-full max-sm:justify-start">
      <span className="text-xs text-muted-foreground">
        {t("settings.lxcUpdateDetection.lastCheck", { time: describeLastCheck(schedule.last_check_finished_at, t) })}
        {" · "}
        {t("settings.lxcUpdateDetection.nextCheck", { time: describeNextCheck(schedule.next_check_at, t) })}
      </span>
      {capabilities.update && (
        <Button
          variant="outline"
          size="sm"
          className="max-sm:w-full"
          disabled={busy || cooldown > 0}
          title={cooldown > 0 ? t("vmLxc.checkNow.cooldown") : undefined}
          onClick={checkNow}
        >
          {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-1.5 h-4 w-4" />}
          {busy ? t("vmLxc.checkNow.checking") : t("vmLxc.checkNow.button")}
        </Button>
      )}
      {error && <span role="status" className="text-xs text-red-500">{error}</span>}
    </div>
  )
}
