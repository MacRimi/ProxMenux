"use client"

import { useT } from "../lib/i18n/provider"
import { formatStorage } from "../lib/utils"

export interface ZfsPoolTotals {
  size_bytes: number
  allocated_bytes: number
  free_bytes: number
}

// Pool space is independent of the datasets registered as Proxmox storage.
export function ZfsPoolSummary({ totals, overview = false }: { totals?: ZfsPoolTotals | null; overview?: boolean }) {
  const t = useT()
  if (!totals || ![totals.size_bytes, totals.allocated_bytes, totals.free_bytes].every(
    value => Number.isFinite(value) && value >= 0,
  ) || totals.size_bytes === 0) return null

  return (
    <div className={overview ? "space-y-2 pb-3 border-b border-border" : "pt-2"}>
      {overview && <div className="text-xs font-medium text-muted-foreground">{t("storage.zfsPools")}</div>}
      <dl className="flex flex-wrap gap-x-6 gap-y-2 text-sm tabular-nums">
        {([
          ["storage.zfs.totalSize", totals.size_bytes],
          ["storage.allocated", totals.allocated_bytes],
          ["storage.free", totals.free_bytes],
        ] as const).map(([label, bytes]) => (
          <div key={label} className="flex-1">
            <dt className="text-xs text-muted-foreground">{t(label)}</dt>
            <dd className="font-semibold whitespace-nowrap">{formatStorage(bytes / 1024 ** 3)}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}
