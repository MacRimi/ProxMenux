"use client"

import { History } from "lucide-react"
import { useI18n } from "@/lib/i18n/provider"

export type GuestSnapshot = { name: string; snaptime: number | null }

export function GuestSnapshotList({ snapshots }: { snapshots: GuestSnapshot[] }) {
  const { t, language } = useI18n()
  if (!snapshots.length) return null

  const now = Date.now()
  const date = new Intl.DateTimeFormat(language, { dateStyle: "medium", timeStyle: "short" })
  const relative = new Intl.RelativeTimeFormat(language, { numeric: "auto" })
  const age = (created: number) => {
    const minutes = Math.max(0, Math.floor((now - created) / 60000))
    if (created > now) return t("vmLxc.snapshots.future")
    if (minutes === 0) return relative.format(0, "second")
    if (minutes < 60) return relative.format(-minutes, "minute")
    if (minutes < 1440) return relative.format(-Math.floor(minutes / 60), "hour")
    return relative.format(-Math.floor(minutes / 1440), "day")
  }

  return (
    <section>
      <h4 className="flex items-center gap-2 text-sm font-semibold text-foreground mb-2 uppercase tracking-wide">
        <History className="h-4 w-4 text-blue-500" aria-hidden />
        {t("vmLxc.snapshots.title")} ({snapshots.length})
      </h4>
      <ul className="max-h-56 overflow-y-auto divide-y divide-border/60 text-sm">
        {snapshots.map(({ name, snaptime }) => (
          <li key={name} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 py-2">
            <span className="break-all font-medium">{name}</span>
            {snaptime ? (
              <time className="flex flex-wrap gap-x-3 text-xs tabular-nums" dateTime={new Date(snaptime * 1000).toISOString()}>
                <span className="text-muted-foreground">{date.format(snaptime * 1000)}</span>
                <span>{age(snaptime * 1000)}</span>
              </time>
            ) : <span className="text-xs text-muted-foreground">{t("vmLxc.snapshots.unknown")}</span>}
          </li>
        ))}
      </ul>
    </section>
  )
}
