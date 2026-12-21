/** GET /api/lxc-updates/schedule: when the automatic LXC and app update check runs. */
export interface LxcUpdateSchedule {
  success: boolean
  enabled: boolean
  interval_hours: number
  anchor: string
  last_check_started_at: string | null
  last_check_finished_at: string | null
  next_check_at: string | null
  state: "idle" | "queued" | "running"
  cooldown_seconds: number
}

export const LXC_CHECK_INTERVALS = [6, 12, 24] as const

type Translate = (key: string) => string

/** "2 hours ago", "in 4 hours": no clock time, as the host and the browser may be in different time zones. */
function relative(iso: string, language: string, now: number): string {
  const minutes = Math.round((new Date(iso).getTime() - now) / 60000)
  const format = new Intl.RelativeTimeFormat(language, { numeric: "auto" })
  if (Math.abs(minutes) < 60) return format.format(minutes, "minute")
  if (Math.abs(minutes) < 1440) return format.format(Math.round(minutes / 60), "hour")
  return format.format(Math.round(minutes / 1440), "day")
}

export function describeLastCheck(iso: string | null, t: Translate, language: string, now = Date.now()): string {
  return iso ? relative(iso, language, now) : t("settings.lxcUpdateDetection.never")
}

/** A check that is already due runs on the collector's next cycle, within a minute. */
export function describeNextCheck(iso: string | null, t: Translate, language: string, now = Date.now()): string {
  if (!iso || new Date(iso).getTime() <= now) return t("settings.lxcUpdateDetection.soon")
  return relative(iso, language, now)
}
