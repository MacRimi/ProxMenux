"use client"

import { useEffect, useState } from "react"
import { Boxes, Info, Loader2, Settings2, CheckCircle2 } from "lucide-react"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card"
import { Badge } from "./ui/badge"
import { Input } from "./ui/input"
import { Label } from "./ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select"
import { fetchApi } from "../lib/api-config"
import { useI18n } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"
import {
  describeLastCheck, describeNextCheck, LXC_CHECK_INTERVALS, type LxcUpdateSchedule,
} from "../lib/lxc-update-schedule"

interface DetectionResponse {
  success: boolean
  enabled?: boolean
  message?: string
  purged?: number
}

export function LxcUpdateDetection() {
  const { capabilities } = useAccess()
  const { t, language } = useI18n()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [enabled, setEnabled] = useState<boolean>(true)
  const [pending, setPending] = useState<boolean>(true)
  const [editMode, setEditMode] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [lastPurged, setLastPurged] = useState<number | null>(null)
  const [schedule, setSchedule] = useState<LxcUpdateSchedule | null>(null)
  const [pendingInterval, setPendingInterval] = useState(24)
  const [pendingAnchor, setPendingAnchor] = useState("")

  function applySchedule(data: LxcUpdateSchedule) {
    setSchedule(data)
    setPendingInterval(data.interval_hours)
    setPendingAnchor(data.anchor)
  }

  useEffect(() => {
    let cancelled = false
    // The card keeps working without the schedule; its fields stay hidden.
    fetchApi<LxcUpdateSchedule>("/api/lxc-updates/schedule")
      .then(data => {
        if (!cancelled) applySchedule(data)
      })
      .catch(() => {})
    fetchApi<DetectionResponse>("/api/lxc-updates/detection")
      .then(data => {
        if (cancelled) return
        if (data.success && typeof data.enabled === "boolean") {
          setEnabled(data.enabled)
          setPending(data.enabled)
        } else {
          setError(data.message || t("settings.lxcUpdateDetection.loadFailed"))
        }
      })
      .catch(e => {
        if (!cancelled) setError(t("settings.lxcUpdateDetection.loadFailed"))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [])

  const scheduleChanged = schedule !== null
    && (pendingInterval !== schedule.interval_hours || pendingAnchor !== schedule.anchor)
  const hasChanges = pending !== enabled || scheduleChanged

  function handleEdit() {
    setEditMode(true)
    setError(null)
    setSaved(false)
    setLastPurged(null)
  }

  function handleCancel() {
    setPending(enabled)
    if (schedule) applySchedule(schedule)
    setEditMode(false)
    setError(null)
    setLastPurged(null)
  }

  async function handleSave() {
    if (!hasChanges) {
      setEditMode(false)
      return
    }
    setSaving(true)
    setError(null)
    setSaved(false)
    setLastPurged(null)
    try {
      if (pending !== enabled) {
        const data = await fetchApi<DetectionResponse>("/api/lxc-updates/detection", {
          method: "POST",
          body: JSON.stringify({ enabled: pending }),
        })
        if (!data.success) {
          setError(data.message || t("settings.lxcUpdateDetection.saveFailed"))
          return
        }
        setEnabled(pending)
        if (!pending && typeof data.purged === "number" && data.purged > 0) {
          setLastPurged(data.purged)
        }
        // Notify the Notifications section so it hides/shows the
        // lxc_updates_available toggle in real time.
        if (typeof window !== "undefined") {
          window.dispatchEvent(
            new CustomEvent("proxmenux:lxc-detection-changed", { detail: { enabled: pending } }),
          )
        }
      }
      if (scheduleChanged) {
        try {
          applySchedule(await fetchApi<LxcUpdateSchedule>("/api/lxc-updates/schedule", {
            method: "POST",
            body: JSON.stringify({ interval_hours: pendingInterval, anchor: pendingAnchor }),
          }))
        } catch {
          setError(t("settings.lxcUpdateDetection.scheduleSaveFailed"))
          return
        }
      }
      setEditMode(false)
      setSaved(true)
      setTimeout(() => setSaved(false), 3000)
    } catch (e) {
      setError(t("settings.lxcUpdateDetection.saveFailed"))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-start justify-between gap-3">
          {/* Icon and title stay together; on narrow screens only the badge wraps below. */}
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <div className="flex items-center gap-2 min-w-0">
              <Boxes className="h-5 w-5 text-purple-500 shrink-0" />
              <CardTitle className="leading-tight">{t("settings.lxcUpdateDetection.title")}</CardTitle>
            </div>
            {enabled ? (
              <Badge variant="outline" className="text-[10px] border-green-500/30 text-green-500">
                {t("status.active")}
              </Badge>
            ) : (
              <Badge variant="outline" className="text-[10px] border-muted-foreground/30 text-muted-foreground">
                {t("status.disabled")}
              </Badge>
            )}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {saved && (
              <span className="flex items-center gap-1 text-xs text-green-500">
                <CheckCircle2 className="h-3.5 w-3.5" />
                {t("status.saved")}
              </span>
            )}
            {error && !editMode && (
              <span
                className="flex items-center gap-1 text-xs text-red-500 max-w-[40ch] truncate"
                title={error}
              >
                {t("status.saveFailed")}: {error}
              </span>
            )}
            {editMode ? (
              <>
                <button
                  className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors text-muted-foreground"
                  onClick={handleCancel}
                  disabled={saving}
                >
                  {t("actions.cancel")}
                </button>
                <button
                  className="h-7 px-3 text-xs rounded-md bg-blue-600 hover:bg-blue-700 text-white transition-colors disabled:opacity-50 flex items-center gap-1.5"
                  onClick={handleSave}
                  disabled={saving || !hasChanges}
                >
                  {saving ? <Loader2 className="h-3 w-3 animate-spin" /> : <CheckCircle2 className="h-3 w-3" />}
                  {t("actions.save")}
                </button>
              </>
            ) : (
              capabilities.update && (<button
                className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors flex items-center gap-1.5"
                onClick={handleEdit}
                disabled={loading}
              >
                <Settings2 className="h-3 w-3" />
                {t("actions.edit")}
              </button>)
            )}
          </div>
        </div>
        <CardDescription>
          {t("settings.lxcUpdateDetection.descriptionStart")}{" "}
          (<code>apt list --upgradable</code> / <code>apk list -u</code>)
          {t("settings.lxcUpdateDetection.descriptionEnd")}
        </CardDescription>
      </CardHeader>

      <CardContent
        className={`space-y-5${
          editMode
            ? " bg-accent [&_input]:bg-background [&_textarea]:bg-background [&_[role=combobox]]:bg-background"
            : ""
        }`}
      >
        {/* ── Enable/Disable ── single-line label + toggle. The description
            paragraph was removed because the CardDescription above already
            covers the behaviour; on mobile that second paragraph forced
            the icon to top-align and made the toggle wrap awkwardly. */}
        <div className="flex items-center justify-between gap-3 py-2 px-1">
          <div className="flex items-center gap-2 min-w-0">
            <Boxes
              className={`h-4 w-4 shrink-0 ${pending ? "text-purple-500" : "text-muted-foreground"}`}
            />
            <span className="text-sm font-medium min-w-0 sm:truncate">{t("settings.lxcUpdateDetection.enableLabel")}</span>
          </div>
          <button
            className={`relative w-10 h-5 rounded-full transition-colors shrink-0 ${
              pending ? "bg-blue-600" : "bg-muted-foreground/20 border border-muted-foreground/40"
            } ${!editMode ? "opacity-60 cursor-not-allowed" : "cursor-pointer"}`}
            onClick={() => editMode && setPending(p => !p)}
            disabled={!editMode || saving}
            role="switch"
            aria-checked={pending}
            aria-label={t("settings.lxcUpdateDetection.enableLabel")}
          >
            <span
              className={`absolute top-0.5 left-0.5 h-4 w-4 rounded-full bg-white shadow transition-transform ${
                pending ? "translate-x-5" : "translate-x-0"
              }`}
            />
          </button>
        </div>

        {schedule && (
          <div className="space-y-4 px-1">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <Label htmlFor="lxc-check-interval" className="text-sm font-medium">
                {t("settings.lxcUpdateDetection.intervalLabel")}
              </Label>
              <Select
                value={String(pendingInterval)}
                onValueChange={value => setPendingInterval(Number(value))}
                disabled={!editMode || saving || !pending}
              >
                <SelectTrigger id="lxc-check-interval" className="h-9 w-44 text-sm">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {LXC_CHECK_INTERVALS.map(hours => (
                    <SelectItem key={hours} value={String(hours)}>
                      {t("settings.lxcUpdateDetection.everyHours", { hours })}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0">
                <Label htmlFor="lxc-check-anchor" className="text-sm font-medium">
                  {t("settings.lxcUpdateDetection.anchorLabel")}
                </Label>
                <p className="text-xs text-muted-foreground">{t("settings.lxcUpdateDetection.anchorHelp")}</p>
              </div>
              <Input
                id="lxc-check-anchor"
                type="time"
                value={pendingAnchor}
                onChange={e => setPendingAnchor(e.target.value)}
                disabled={!editMode || saving || !pending}
                className="h-9 w-28 text-sm font-mono"
              />
            </div>
            <p className="text-xs text-muted-foreground">
              {t("settings.lxcUpdateDetection.lastCheck", { time: describeLastCheck(schedule.last_check_finished_at, t, language) })}
              {" · "}
              {t("settings.lxcUpdateDetection.nextCheck", { time: describeNextCheck(schedule.next_check_at, t, language) })}
            </p>
            <div className="flex items-start gap-2 p-3 rounded-lg bg-muted/50 border border-border">
              <Info className="h-3.5 w-3.5 text-blue-400 shrink-0 mt-0.5" />
              <p className="text-[11px] text-muted-foreground leading-relaxed">
                {t("settings.lxcUpdateDetection.probeInfo")}
              </p>
            </div>
          </div>
        )}

        {lastPurged !== null && lastPurged > 0 && (
          <div className="flex items-start gap-2 p-3 rounded-lg bg-muted/50 border border-border">
            <Info className="h-3.5 w-3.5 text-blue-400 shrink-0 mt-0.5" />
            <p className="text-[11px] text-muted-foreground leading-relaxed">
              {t("settings.lxcUpdateDetection.purgedMessage", { count: lastPurged })}
            </p>
          </div>
        )}

        {error && editMode && (
          <div className="flex items-start gap-2 p-3 rounded-lg bg-amber-500/10 border border-amber-500/30">
            <Info className="h-3.5 w-3.5 text-amber-400 shrink-0 mt-0.5" />
            <p className="text-[11px] text-amber-500 leading-relaxed break-all">{error}</p>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
