"use client"

import { useEffect, useState } from "react"
import useSWR from "swr"
import { AlertTriangle, ArrowRight, CheckCircle2, Loader2, RefreshCw, Shield } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useI18n } from "../lib/i18n/provider"
import { Button } from "./ui/button"
import { Switch } from "./ui/switch"

type PackageState = {
  available: boolean | null
  count: number | null
  security_count: number | null
  package_lists_status: "fresh" | "stale" | "expired" | "unknown"
  package_lists_age_seconds: number | null
}

export type VmUpdateSummary = PackageState & { last_check: string }

type Observation = PackageState & {
  checked_at: string
  os: "debian" | "ubuntu"
  package_lists_valid_until: number | null
  packages: { name: string; current: string; latest: string; security: boolean }[]
}

type VmState = {
  vmid: number
  instance: string | null
  enabled: boolean
  update_check: Observation | null
}

type Props = {
  vmid: number
  running: boolean
  onChange: () => void
}

type OneTimeCheck = { instance: string; check: Observation }
type Action = "enable" | "disable" | "check"

// The same limits the server applies to a saved result.
const RESULT_SECONDS = 48 * 60 * 60
const PUBLICATION_SECONDS = 72 * 60 * 60

// The server rechecks saved results on GET. A one-time result lives only in this
// tab, so the browser has to retire it even if the user leaves the tab open.
function oneTimeLifetimeSeconds(check: Observation): number {
  if (check.package_lists_status !== "fresh") return RESULT_SECONDS

  // A fresh result also ends when its lists turn old or reach APT's
  // Valid-Until. Use the server's check time to avoid client clock skew.
  const remaining = Math.min(RESULT_SECONDS, PUBLICATION_SECONDS - (check.package_lists_age_seconds ?? 0))
  const deadline = check.package_lists_valid_until
  if (deadline == null) return remaining

  const checkedAt = Date.parse(check.checked_at) / 1000
  return Math.min(remaining, deadline - checkedAt)
}

export function VmPackageUpdates({ vmid, running, onChange }: Props) {
  const { t } = useI18n()
  const url = `/api/qemu/${vmid}/updates`
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState("")
  const [oneTime, setOneTime] = useState<OneTimeCheck | null>(null)

  // Polling reads cached state. Only the Check button requests a package scan.
  const { data, error, mutate } = useSWR<VmState>(url, key => fetchApi<VmState>(key), {
    refreshInterval: 30000,
    shouldRetryOnError: false,
  })
  const state = !error && data?.vmid === vmid ? data : undefined
  const instance = running ? state?.instance : null

  useEffect(() => {
    if (!oneTime) return
    const seconds = oneTimeLifetimeSeconds(oneTime.check)
    const timer = window.setTimeout(() => setOneTime(null), Math.max(0, seconds * 1000))
    return () => window.clearTimeout(timer)
  }, [oneTime])

  function failureMessage(err: unknown): string {
    // Keep guest output and raw API errors out of the dialog.
    const status = (err as { status?: number } | null)?.status
    if (status === 429) return t("vmLxc.updates.checkCooldown", { seconds: 60 })
    if (status === 422) return t("vmLxc.vmUpdates.unsupported")
    return t("vmLxc.vmUpdates.unavailable")
  }

  async function request(action: Action) {
    if (busy || !state) return
    // Disabling only removes registry state, so it also works on a stopped VM.
    if (action !== "disable" && !instance) return

    setBusy(true)
    setFailure("")
    setOneTime(null)
    try {
      if (action === "check" && instance) {
        const result = await fetchApi<Pick<VmState, "vmid" | "update_check">>(url, {
          method: "POST",
          body: JSON.stringify({ check: true, instance }),
        })
        if (!state.enabled && result.vmid === vmid && result.update_check) {
          setOneTime({ instance, check: result.update_check })
        }
      } else {
        const body = action === "disable" ? { enabled: false } : { enabled: true, instance }
        await fetchApi(url, { method: "PUT", body: JSON.stringify(body) })
      }
    } catch (err) {
      setFailure(failureMessage(err))
    }

    // A failed check can invalidate the saved result. Refresh both views
    // without retrying the guest command.
    try {
      onChange()
      await mutate()
    } catch {
      setFailure(t("vmLxc.vmUpdates.unavailable"))
    } finally {
      setBusy(false)
    }
  }

  function renderStatus() {
    if (failure || error) {
      return (
        <p role="alert" className="text-sm text-amber-600 dark:text-amber-400">
          {failure || t("vmLxc.vmUpdates.unavailable")}
        </p>
      )
    }
    if (!running) return <p>{t("vmLxc.vmUpdates.stopped")}</p>
    if (!state) return <Loader2 className="h-5 w-5 animate-spin" />
    if (!instance) return <p>{t("vmLxc.vmUpdates.unavailable")}</p>

    // A restart can leave the VMID unchanged. Never show a one-time result
    // from the previous QEMU process, or use it in place of a saved result.
    if (state.enabled && state.update_check) return <PackageResult check={state.update_check} />
    if (!state.enabled && oneTime?.instance === instance) return <PackageResult check={oneTime.check} />

    const hint = state.enabled ? "vmLxc.vmUpdates.noResult" : "vmLxc.vmUpdates.once"
    return <p className="text-sm text-muted-foreground">{t(hint)}</p>
  }

  return (
    <section className="space-y-4" aria-busy={busy}>
      <div className="rounded-lg border bg-muted/20 p-4 space-y-3">
        <div className="flex items-center justify-between gap-4">
          <label htmlFor="vm-update-enrollment" className="font-medium">{t("vmLxc.vmUpdates.enable")}</label>
          <Switch id="vm-update-enrollment" checked={!!state?.enabled}
            disabled={busy || !state || (!instance && !state.enabled)}
            onCheckedChange={enabled => void request(enabled ? "enable" : "disable")} />
        </div>
        <p className="text-sm text-muted-foreground">{t("vmLxc.vmUpdates.help")}</p>
        <Button size="sm" variant="outline" disabled={!instance || busy} onClick={() => void request("check")}>
          {busy ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-2 h-4 w-4" />}
          {t("vmLxc.updates.checkNow")}
        </Button>
      </div>
      <div aria-live="polite">{renderStatus()}</div>
    </section>
  )
}

function PackageSummary({ check }: { check: Observation }) {
  const { t } = useI18n()
  // Old indexes can still list updates. Only fresh ones can confirm zero.
  if (check.available === true && check.count != null) {
    return (
      <span className="text-violet-600 dark:text-violet-400">
        {t("vmLxc.updatesPanel.total", { count: check.count })} · {check.security_count} {t("vmLxc.updatesPanel.security")}
      </span>
    )
  }
  if (check.package_lists_status === "fresh" && check.available === false) {
    return (
      <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400">
        <CheckCircle2 className="h-4 w-4" /> {t("vmLxc.updates.osUpToDate")}
      </span>
    )
  }
  return <span>{t("vmLxc.updates.osStatusUnavailable")}</span>
}

function formatListAge(seconds: number | null, language: string): string {
  if (seconds == null) return "—"
  const format = new Intl.RelativeTimeFormat(language, { numeric: "auto" })
  if (seconds < 3600) return format.format(-Math.floor(seconds / 60), "minute")
  return format.format(-Math.floor(seconds / 3600), "hour")
}

function PackageResult({ check }: { check: Observation }) {
  const { t, language } = useI18n()
  const ageText = formatListAge(check.package_lists_age_seconds, language)
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 font-medium">
        <span>{check.os === "debian" ? "Debian" : "Ubuntu"} · {t("vmLxc.updates.osPackagesTitle")}</span>
        <PackageSummary check={check} />
      </div>
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted-foreground">
        <span>{t("vmLxc.updates.lastCheckedPrefix")} {new Date(check.checked_at).toLocaleString(language)}</span>
        <span>{t("vmLxc.vmUpdates.lists", { age: ageText })}</span>
      </div>
      {check.package_lists_status !== "fresh" && (
        <p className="flex items-start gap-2 rounded-md bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-300">
          <AlertTriangle className="h-4 w-4 shrink-0" /> {t(`vmLxc.vmUpdates.${check.package_lists_status}`)}
        </p>
      )}
      {check.packages.length > 0 && (
        <ul className="max-h-80 overflow-y-auto divide-y rounded-lg border text-sm">
          {check.packages.map((pkg, index) => (
            <li key={index} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
              <span className="flex min-w-0 items-center gap-2 font-medium break-all">
                {pkg.security && <Shield aria-label={t("vmLxc.updates.securityUpdateAria")} className="h-4 w-4 shrink-0 text-amber-500" />}
                {pkg.name}
              </span>
              <span className="flex min-w-0 items-center gap-2 break-all font-mono text-xs">
                <span className="text-muted-foreground">{pkg.current}</span><ArrowRight className="h-3 w-3 shrink-0" />{pkg.latest}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
