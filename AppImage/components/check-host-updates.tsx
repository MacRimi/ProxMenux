"use client"

import { useRef, useState } from "react"
import { RefreshCw } from "lucide-react"
import { Button } from "./ui/button"
import { useAccess } from "../lib/access"
import { useT } from "../lib/i18n/provider"
import {
  refreshCheckHostUpdates,
  type HostUpdatesCheckFailure,
  type HostUpdatesCheckResult,
} from "../lib/host-updates-check"

export interface HostUpdatesCheckError {
  message: string
  detail?: string | null
}

// "Check now" for the host: refreshes the package lists and recounts the
// pending updates. Only profiles that may update the host can start it.
export function useHostUpdatesCheck(onChecked?: (result: HostUpdatesCheckResult) => void) {
  const t = useT()
  const { capabilities } = useAccess()
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState<HostUpdatesCheckError | null>(null)
  const [result, setResult] = useState<HostUpdatesCheckResult | null>(null)
  const busy = useRef(false)

  const check = async () => {
    if (busy.current) return
    busy.current = true
    setChecking(true)
    setError(null)
    try {
      const checked = await refreshCheckHostUpdates()
      setResult(checked)
      onChecked?.(checked)
    } catch (caught) {
      const failure = caught as HostUpdatesCheckFailure
      if (failure.status === 429) setError({ message: t("overview.updates.checkRunning") })
      else if (failure.status === 409) setError({ message: t("overview.updates.checkBusy") })
      else if (failure.message === "checkStillRunning") setError({ message: t("overview.updates.checkStillRunning") })
      else setError({ message: t("overview.updates.checkFailed"), detail: failure.detail })
    } finally {
      busy.current = false
      setChecking(false)
    }
  }

  return { canCheck: capabilities.update, checking, error, result, check }
}

export type HostUpdatesCheck = ReturnType<typeof useHostUpdatesCheck>

export function CheckHostUpdatesButton({ checking, onClick, className }: {
  checking: boolean
  onClick: () => void
  className?: string
}) {
  const t = useT()
  return (
    <Button
      size="sm"
      variant="outline"
      className={className}
      disabled={checking}
      title={t("overview.updates.checkNowHelp")}
      onClick={onClick}
    >
      <RefreshCw className={`h-4 w-4 mr-1.5 ${checking ? "animate-spin" : ""}`} />
      {checking ? t("overview.updates.checking") : t("overview.updates.checkNow")}
    </Button>
  )
}

export function HostUpdatesCheckMessage({ error, className = "" }: { error: HostUpdatesCheckError | null; className?: string }) {
  if (!error) return null
  return (
    <div role="alert" className={`text-xs text-amber-400 ${className}`}>
      <p>{error.message}</p>
      {error.detail ? <p className="mt-0.5 font-mono text-[11px] text-muted-foreground break-words">{error.detail}</p> : null}
    </div>
  )
}
