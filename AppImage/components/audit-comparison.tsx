"use client"

import { useCallback, useEffect, useState } from "react"
import { Badge } from "./ui/badge"
import { Button } from "./ui/button"
import {
  ArrowDownRight, ArrowUpRight, ChevronDown, ChevronRight, Flag, Loader2,
  MinusCircle, PlusCircle, ShieldOff, TrendingUp,
} from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT, useI18n } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"

/**
 * How this assessment differs from an earlier one.
 *
 * A single run says what the host is like now. It cannot say whether
 * that is better or worse than last week, which is the question anyone
 * maintaining a machine actually asks — and the one that turns an audit
 * from a snapshot into a record.
 *
 * The distinction the engine draws and this view keeps: a finding that
 * stopped being reported because the host was fixed is not the same as
 * one that stopped because somebody accepted it. Both leave the list;
 * only the first is progress, and merging them would tell the reader a
 * problem went away when the decision was to live with it.
 *
 * The same care applies to a finding that is still reported. One that
 * was already failing has not appeared now, so it is shown as having got
 * worse or better with where it came from, rather than as new — reading
 * "new" against work that lowered a critical to a warning would punish
 * exactly the reader who fixed something.
 *
 * It sits inside the assessment rather than in a view of its own,
 * because "what changed since last time" is context for the run being
 * read, not a separate place to visit.
 */

interface Finding {
  check_id: string
  area: string
  classification: string
  // Only the findings that moved carry where they came from.
  previous_classification?: string
  previous_affected?: number
  affected_count?: number
}

export type LxcActivity = Record<string, {
  kills: number | null
  journal_no_stop?: boolean
  started?: string
  task?: "vzstart" | "vzreboot"
  tls?: { date: string; state: "expired" | "soon" | "later" } | null
} | null>

const KEY_CHANGES = ["added", "removed", "modified", "firewallOn", "firewallOff"] as const

type SettingDelta = Partial<Record<typeof KEY_CHANGES[number], string[]>>

interface Comparison {
  vm_keys?: Record<string, SettingDelta | null>
  backup_exclusions?: { type: "lxc" | "qemu"; vmid: number; volume: string }[]
  lxc_keys?: Record<string, SettingDelta>
  lxc_changes?: Record<string, string[]>
  lxc_oom_increases?: Record<string, number>
  from: string
  to: string
  new: Finding[]
  worse: Finding[]
  better: Finding[]
  resolved: Finding[]
  accepted: Finding[]
  unchanged: Finding[]
  retired: Finding[]
  unverified: Finding[]
}

/** What moved, in the reader's terms: the gravity when that is what
 *  changed, otherwise how many objects the finding now covers. */
function movement(f: Finding, t: (k: string) => string): string | null {
  if (!f.previous_classification) return null
  if (f.previous_classification !== f.classification) {
    return `${t(`audit.classifications.${f.previous_classification}`)} → ${t(
      `audit.classifications.${f.classification}`,
    )}`
  }
  if (f.previous_affected === undefined || f.affected_count === undefined) return null
  return `${f.previous_affected} → ${f.affected_count}`
}

const GROUPS = [
  { key: "new", Icon: PlusCircle, tone: "text-amber-500" },
  { key: "worse", Icon: ArrowUpRight, tone: "text-red-400" },
  { key: "better", Icon: ArrowDownRight, tone: "text-emerald-400" },
  { key: "resolved", Icon: MinusCircle, tone: "text-green-500" },
  { key: "accepted", Icon: ShieldOff, tone: "text-indigo-400" },
  { key: "retired", Icon: Flag, tone: "text-muted-foreground" },
] as const

function SettingChanges({ details }: { details: SettingDelta }) {
  const t = useT()
  return (
    <dl className="w-full space-y-0.5 text-xs">
      {KEY_CHANGES.map(action => {
        const keys = details[action]
        return keys?.length ? (
          <div key={action} className="flex flex-wrap gap-x-2">
            <dt className="text-muted-foreground">{t(`audit.activity.${action}`)}</dt>
            <dd className="break-all font-mono">{keys.join(", ")}</dd>
          </div>
        ) : null
      })}
    </dl>
  )
}

export function LxcObservations({ activity, changes, details, increases }: {
  activity: LxcActivity
  changes?: Comparison["lxc_changes"]
  details?: Comparison["lxc_keys"]
  increases?: Comparison["lxc_oom_increases"]
}) {
  const t = useT()
  return (
    <section className="rounded-md border px-3 py-2 text-sm">
      <h4 className="mb-1 font-medium">{t("audit.activity.title")}</h4>
      {Object.entries(activity).map(([id, row]) => (
        <div key={id} className="flex flex-wrap items-center gap-2 py-1">
          <span className="font-mono">LXC {id}</span>
          {row?.started && (
            <span className="text-muted-foreground">
              {t("audit.activity.started", { date: row.started })}
              {(row.task === "vzstart" || row.task === "vzreboot") && ` · ${t(`audit.activity.${row.task}`)}`}
            </span>
          )}
          {row?.journal_no_stop === true && (
            <span className="text-amber-700 dark:text-amber-300">{t("audit.activity.journalNoStop")}</span>
          )}
          {row?.kills == null
            ? <span className="text-muted-foreground">{t("audit.activity.unread")}</span>
            : <span className={row.kills ? "font-medium text-amber-700 dark:text-amber-300" : "text-muted-foreground"}>
                {t("audit.activity.oom", { count: String(row.kills) })}
              </span>}
          {row?.kills != null && increases && increases[id] > 0 && (
            <Badge variant="outline">{t("audit.activity.oomIncrease", { count: String(increases[id]) })}</Badge>
          )}
          {row && "tls" in row && (
            <Badge variant="outline" className={row.tls?.state === "expired" ? "text-destructive" :
              row.tls?.state === "soon" ? "text-amber-700 dark:text-amber-300" : ""}>
              {row.tls ? t(`audit.activity.${row.tls.state}`, { date: row.tls.date }) : t("audit.activity.noTls")}
            </Badge>
          )}
          {changes?.[id]?.map(key => (
            <Badge variant="outline" key={key}>{t(`audit.activity.${key}`)}</Badge>
          ))}
          {changes?.[id] && details?.[id] && (
            <SettingChanges details={details[id]} />
          )}
        </div>
      ))}
      <p className="mt-1 text-xs text-muted-foreground">{t("audit.activity.note")}</p>
    </section>
  )
}

export function AuditComparison({ runId, isBaseline, onBaselineSet, activity }: {
  activity?: LxcActivity
  runId: string
  isBaseline: boolean
  onBaselineSet: () => void
}) {
  const { capabilities } = useAccess()
  const t = useT()
  const { language } = useI18n()
  const [comparison, setComparison] = useState<Comparison | null>(null)
  const [baseline, setBaseline] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // fetchApi turns a non-2xx response into an Error whose message is the
  // backend's own English prose and whose `body` carries the parsed
  // payload. Both paths therefore go through here: only the reason code
  // crosses into a view that exists in eight languages.
  const reason = (source: any): string => {
    const code = String(source?.reason ?? source?.body?.reason ?? "")
    const key = `audit.comparison.reasons.${code}`
    const translated = t(key)
    return translated !== key ? translated : t("audit.comparison.failed")
  }

  const load = useCallback(async () => {
    setLoading(true)
    try {
      // Asked for separately: a host with a single run answers the
      // comparison with an error, and inside a Promise.all that error
      // takes the status with it — leaving no way to tell a first
      // assessment from a comparison that genuinely failed, which is
      // how "two runs are required" reached a reader who had simply
      // never chosen a reference.
      const status: any = await fetchApi("/api/audit/status").catch(() => null)
      setBaseline(status?.baseline || null)

      // With no reference chosen there is nothing to compare against,
      // and asking anyway answered 400 — an error in the browser console
      // for the ordinary state of a host assessed for the first time.
      let diff: any = null
      let failure: unknown = null
      if (status?.baseline) {
        try {
          diff = await fetchApi(`/api/audit/compare?to=${encodeURIComponent(runId)}`)
        } catch (e) {
          failure = e
        }
      }
      setComparison(diff?.success ? diff : null)
      // Having no reference run yet is the ordinary state of a host
      // assessed for the first time, and the view already says so.
      const failed = failure ?? (diff?.success === false ? diff : null)
      setError(failed && status?.baseline ? reason(failed) : null)
    } finally {
      setLoading(false)
    }
  }, [runId])

  useEffect(() => { load() }, [load])

  const markBaseline = async () => {
    setSaving(true)
    try {
      const res: any = await fetchApi("/api/audit/baseline", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ run_id: runId }),
      })
      if (res?.success) { onBaselineSet(); await load() }
      else setError(reason(res))
    } catch (e) {
      setError(reason(e))
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return (
      <p className="flex items-center gap-2 text-xs text-muted-foreground">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        {t("audit.comparison.loading")}
      </p>
    )
  }

  const counts = comparison
    ? GROUPS.map((g) => ({ ...g, n: (comparison[g.key] || []).length }))
        .filter((g) => g.n > 0)
    : []
  const hasDetails = counts.length > 0 || !!comparison?.unchanged?.length
  const comparable = comparison && comparison.from !== comparison.to
  const current = comparable && comparison.to === runId ? comparison : undefined
  const changes = current?.lxc_changes
  const vmChanges = Object.entries(current?.vm_keys ?? {})
  const exclusions = current?.backup_exclusions ?? []
  const increases = current?.lxc_oom_increases
  const changedGuests = new Set([...Object.keys(changes ?? {}), ...Object.keys(increases ?? {})]).size

  return (
    <div className="space-y-2">
      {error && <p className="text-xs text-red-400">{error}</p>}

      {activity && <LxcObservations activity={activity} changes={changes} details={current?.lxc_keys} increases={increases} />}
      {vmChanges.map(([id, details]) => (
        <div key={id} className="rounded-md border px-3 py-2 text-sm">
          <span className="font-mono">VM {id}</span>
          {details ? <SettingChanges details={details} /> : (
            <span className="ml-2 text-muted-foreground">{t("audit.activity.unread")}</span>
          )}
        </div>
      ))}
      {exclusions.length > 0 && (
        <div className="space-y-1 text-sm">
          <p className="font-medium">{t("audit.comparison.exclusions")}</p>
          <ul className="flex max-h-32 flex-wrap gap-2 overflow-auto">
            {exclusions.map(({type, vmid, volume}) => (
              <li key={`${type}:${vmid}:${volume}`} className="rounded border px-2 py-1 font-mono text-xs">
                {type === "lxc" ? "LXC" : "VM"} {vmid} · {volume}
              </li>
            ))}
          </ul>
        </div>
      )}
      {!comparable ? (
        <p className="text-sm text-muted-foreground">
          {baseline ? t("audit.comparison.isBaseline") : t("audit.comparison.noBaseline")}
        </p>
      ) : (
        <>
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            disabled={!hasDetails}
            aria-expanded={hasDetails ? open : undefined}
            className="flex w-full flex-wrap items-center gap-2 rounded-md -mx-2 px-2 py-1
                       text-left enabled:hover:bg-white/5 transition-colors enabled:cursor-pointer"
          >
            {hasDetails && (open ? <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                  : <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />)}
            <TrendingUp className="h-4 w-4 shrink-0 text-blue-500" />
            <span className="text-sm text-muted-foreground">
              {t("audit.comparison.since", {
                date: baseline?.started_at
                  ? new Date(baseline.started_at * 1000).toLocaleDateString(language)
                  : t("audit.comparison.previousRun"),
              })}
            </span>
            {changedGuests > 0 && <Badge variant="outline">{t("audit.activity.changed")} · {changedGuests}</Badge>}
            {counts.length === 0 && !changedGuests && !vmChanges.length && !exclusions.length ? (
              <Badge variant="outline" className="text-sm">
                {t("audit.comparison.noChange")}
              </Badge>
            ) : counts.map(({ key, Icon, tone, n }) => (
              <Badge key={key} variant="outline" className={`text-sm gap-1.5 ${tone}`}>
                <Icon className="h-3.5 w-3.5" />
                {t(`audit.comparison.${key}`)}
                <span className="tabular-nums font-semibold">{n}</span>
              </Badge>
            ))}
          </button>

          {open && hasDetails && (
            <div className="space-y-3 pl-6">
              {GROUPS.filter((g) => (comparison[g.key] || []).length > 0).map(
                ({ key, Icon, tone }) => (
                  <div key={key}>
                    <p className={`flex items-center gap-1.5 text-sm font-medium mb-1 ${tone}`}>
                      <Icon className="h-3.5 w-3.5" />
                      {t(`audit.comparison.${key}`)}
                      <span className="font-normal text-muted-foreground">
                        — {t(`audit.comparison.${key}Note`)}
                      </span>
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {(comparison[key] || []).map((f) => {
                        const moved = movement(f, t)
                        return (
                          <Badge key={f.check_id} variant="outline" className="text-xs">
                            {t(`audit.checks.${f.check_id}.title`)}
                            {moved && (
                              <span className="ml-1.5 font-normal text-muted-foreground tabular-nums">
                                {moved}
                              </span>
                            )}
                          </Badge>
                        )
                      })}
                    </div>
                  </div>
                ),
              )}
              {(comparison.unchanged || []).length > 0 && (
                <p className="text-sm text-muted-foreground">
                  {t("audit.comparison.unchanged", {
                    count: String(comparison.unchanged.length),
                  })}
                </p>
              )}
            </div>
          )}
        </>
      )}

      {/* Choosing a reference is what makes every later run comparable,
          so the action lives beside the comparison it enables. */}
      {!isBaseline && (
        capabilities.admin && (<Button
          variant="outline"
          size="sm"
          onClick={markBaseline}
          disabled={saving}
          className="h-7 text-xs"
        >
          {saving
            ? <Loader2 className="h-3 w-3 mr-1.5 animate-spin" />
            : <Flag className="h-3 w-3 mr-1.5" />}
          {t("audit.comparison.setBaseline")}
        </Button>)
      )}
    </div>
  )
}
