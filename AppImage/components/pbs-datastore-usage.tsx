"use client"

import type { CSSProperties } from "react"
import { CalendarClock } from "lucide-react"
import { Badge } from "./ui/badge"
import { Progress } from "./ui/progress"
import { formatStorage } from "../lib/utils"
import { useT, useI18n } from "../lib/i18n/provider"
import { PBSProblemMessage } from "./pbs-problem-message"
import { measureText } from "../lib/measure-text"
import { LIST_ROW_STATIC, LIST_TRACK } from "./list-rows"

export interface PBSDatastore {
  name: string
  path?: string
  total?: number | null
  used?: number | null
  avail?: number | null
  error?: string
  error_code?: string
  "backend-type"?: string
  "estimated-full-date"?: number
  "gc-status"?: {
    upid?: string | null
    "removed-bytes"?: number
    "pending-bytes"?: number
    "index-data-bytes"?: number
    "disk-bytes"?: number
  } | null
}

// Like PBS, compare the index and chunk sizes from the same garbage collection.
// The live datastore usage includes other data and cannot stand in for either.
function lastGcFactor(store: PBSDatastore) {
  const indexed = store["gc-status"]?.["index-data-bytes"] ?? 0
  const disk = store["gc-status"]?.["disk-bytes"] ?? 0
  if (!Number.isSafeInteger(indexed) || !Number.isSafeInteger(disk) || indexed <= 0 || disk <= 0) return null
  return indexed / disk
}

export function datastorePercent(store: PBSDatastore): number | null {
  if (store.total == null || store.used == null || store.total <= 0) return null
  return (store.used / store.total) * 100
}

// Same thresholds and colours as the PVE storage cards.
export function usageTone(percent: number): { bar: string; text: string; used: string } {
  if (percent > 90) return { bar: "[&>div]:bg-red-500", text: "text-red-500", used: "text-red-400" }
  if (percent > 75) return { bar: "[&>div]:bg-yellow-500", text: "text-yellow-500", used: "text-yellow-400" }
  return { bar: "[&>div]:bg-blue-500", text: "text-muted-foreground", used: "text-blue-400" }
}

const gib = (bytes: number) => formatStorage(bytes / 1024 ** 3)

// A datastore without a readable capacity keeps its message: it is never shown as empty.
export function DatastoreUsageRow({ store, compact = false }: { store: PBSDatastore; compact?: boolean }) {
  const t = useT()
  const percent = datastorePercent(store)
  if (percent == null) {
    return <div className="space-y-1">
      <div className="flex items-center justify-between gap-2 text-sm">
        <span className="font-medium text-foreground truncate">{store.name}</span>
        <span className="text-xs text-muted-foreground">—</span>
      </div>
      <PBSProblemMessage className="text-xs text-amber-500" problem={{ code: store.error_code }} raw={store.error} fallback="pbs.capacityUnavailable" />
    </div>
  }
  const tone = usageTone(percent)
  return <div className="space-y-1">
    <div className="flex items-center justify-between gap-2 text-sm">
      <span className="font-medium text-foreground truncate">{store.name}</span>
      <span className={`text-xs font-semibold tabular-nums ${tone.text}`}>{percent.toFixed(1)}%</span>
    </div>
    <Progress value={percent} className={`${compact ? "h-1.5" : "h-2"} ${tone.bar}`} />
    {!compact && <div className="flex justify-between text-xs text-muted-foreground tabular-nums">
      <span>{gib(store.used!)} / {gib(store.total!)}</span>
      <span>{t("pbs.free")}: <span className="font-semibold text-green-500">{gib(store.avail ?? store.total! - store.used!)}</span></span>
    </div>}
  </div>
}

// One row per datastore, on the columns of the storage lists of the PVE
// Monitor: name and type, usage bar, used and total, free and state, with its
// path and the date it is expected to be full below. The parent sets the
// shared column widths with datastoreColumns().
export function datastoreColumns(stores: PBSDatastore[], t: (key: string) => string): CSSProperties {
  const nameWidth = measureText(stores.map((store) => store.name), 500, 14)
  const typeWidth = measureText(stores.map((store) => store["backend-type"] || t("pbs.datastoreType")), 600, 12)
  return {
    "--name-w": nameWidth ? `min(${Math.ceil(nameWidth) + 2}px, 22rem)` : "10rem",
    "--type-w": typeWidth ? `${Math.ceil(typeWidth) + 22}px` : "5rem",
    "--name-col": "calc(var(--name-w) + var(--type-w) + 0.75rem)",
  } as CSSProperties
}

export function PBSDatastoreCard({ store }: { store: PBSDatastore }) {
  const t = useT()
  const { language } = useI18n()
  const percent = datastorePercent(store)
  const factor = percent == null || store.error || store.error_code ? null : lastGcFactor(store)
  const color = percent == null ? "blue" : percent > 90 ? "red" : percent > 75 ? "yellow" : "blue"
  const tone = color === "red" ? "text-red-400" : color === "yellow" ? "text-yellow-400" : "text-blue-400"
  const fullDate = store["estimated-full-date"]
  // PBS sends the largest 64-bit integer while it has no trend to estimate from.
  const fullDay = fullDate !== undefined && fullDate > 0 ? new Date(fullDate * 1000) : null
  const fullDateText = fullDay && !Number.isNaN(fullDay.getTime())
    ? fullDay.toLocaleDateString(language) : t("pbs.estimatedFullUnknown")
  const type = store["backend-type"] || t("pbs.datastoreType")
  const state = (
    <Badge className={`whitespace-nowrap ${store.error ? "bg-red-500/10 text-red-500 border-red-500/20" : "bg-green-500/10 text-green-500 border-green-500/20"}`}>
      {store.error ? t("storage.status.error") : t("storage.status.active")}
    </Badge>
  )
  return <div className={`rounded-lg px-3 py-2.5 text-sm ${store.error ? "border border-red-500/50 bg-red-500/5" : LIST_ROW_STATIC}`}>
    <div className="grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-1.5 md:grid-cols-[var(--name-col)_minmax(8rem,1fr)_9.5rem_8.5rem_6.5rem] md:gap-y-0">
      <div className="flex min-w-0 items-center gap-2">
        <span className="truncate font-medium md:w-[var(--name-w)] md:shrink-0" title={store.name}>{store.name}</span>
        <Badge className="w-[var(--type-w)] shrink-0 justify-center whitespace-nowrap bg-blue-500/10 text-blue-400 border-blue-500/20">{type}</Badge>
      </div>
      <div className="flex justify-end md:order-last">{state}</div>
      {percent != null ? <>
        <div className="col-span-2 flex items-center gap-2 md:col-span-1">
          <Progress value={percent} className={`h-1.5 flex-1 ${LIST_TRACK} ${color === "red" ? "[&>div]:bg-red-500" : color === "yellow" ? "[&>div]:bg-yellow-500" : "[&>div]:bg-blue-500"}`} />
          <span className="w-14 text-right tabular-nums font-medium">{percent.toFixed(1)}%</span>
        </div>
        <div className="tabular-nums text-muted-foreground md:text-right">
          <span className={tone}>{gib(store.used!)}</span>{" / "}{gib(store.total!)}
        </div>
        <div className={`text-right tabular-nums ${color === "blue" ? "text-green-400" : tone}`}>
          {gib(store.avail ?? store.total! - store.used!)}<span className="ml-1 text-muted-foreground">{t("storage.free").toLowerCase()}</span>
        </div>
      </> : (
        <PBSProblemMessage className="col-span-2 text-muted-foreground md:col-span-3" problem={{ code: store.error_code }} raw={store.error} fallback="pbs.capacityUnavailable" />
      )}
    </div>
    {(store.path || fullDate !== undefined || factor != null) && <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {store.path && <span className="truncate font-mono" title={store.path}>{store.path}</span>}
      {factor != null && <span>
        {t("pbs.lastGcDedup")} <span className="font-medium tabular-nums text-foreground">{factor.toLocaleString(language, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}×</span>
      </span>}
      {fullDate !== undefined && <span className="flex items-center">
        <CalendarClock className="mr-1.5 h-3.5 w-3.5" />{t("pbs.estimatedFull")}:
        <span className="ml-1 font-medium text-foreground">{fullDateText}</span>
      </span>}
    </div>}
  </div>
}
