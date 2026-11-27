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

export function describeLastCheck(iso: string | null, t: Translate): string {
  return iso ? new Date(iso).toLocaleString() : t("settings.lxcUpdateDetection.never")
}

/** A check that is already due runs on the collector's next cycle, within a minute. */
export function describeNextCheck(iso: string | null, t: Translate, now = Date.now()): string {
  if (!iso || new Date(iso).getTime() <= now) return t("settings.lxcUpdateDetection.soon")
  return new Date(iso).toLocaleString()
}
