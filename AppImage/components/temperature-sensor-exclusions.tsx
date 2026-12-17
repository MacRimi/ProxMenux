"use client"

import { useCallback, useEffect, useState } from "react"
import { Check, Info, Loader2, Settings2, Thermometer } from "lucide-react"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card"
import { Badge } from "./ui/badge"
import { Switch } from "./ui/switch"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"

interface TemperatureSensor {
  sensor_id: string
  sensor_index: number
  chip_name: string
  sensor_label: string
  current: number | null
  high: number | null
  critical: number | null
  excluded: boolean
  present?: boolean
}

export function TemperatureSensorExclusions() {
  const { capabilities } = useAccess()
  const t = useT()
  const [sensors, setSensors] = useState<TemperatureSensor[]>([])
  const [loading, setLoading] = useState(true)
  const [editMode, setEditMode] = useState(false)
  const [pending, setPending] = useState<Map<string, boolean>>(new Map())
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState("")

  const load = useCallback(async () => {
    try {
      const data = await fetchApi<{ sensors: TemperatureSensor[] }>("/api/health/temperature-sensors")
      setSensors(data.sensors || [])
    } catch {
      setSensors([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const cancel = () => {
    setPending(new Map())
    setError("")
    setEditMode(false)
  }

  const save = async () => {
    if (pending.size === 0) {
      setEditMode(false)
      return
    }
    setSaving(true)
    setError("")
    try {
      for (const [sensorId, excluded] of pending.entries()) {
        const sensor = sensors.find((item) => item.sensor_id === sensorId)
        if (!sensor) continue
        if (excluded) {
          await fetchApi("/api/health/temperature-exclusions", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              sensor_id: sensor.sensor_id,
              chip_name: sensor.chip_name,
              sensor_label: sensor.sensor_label,
            }),
          })
        } else {
          await fetchApi(`/api/health/temperature-exclusions/${encodeURIComponent(sensor.sensor_id)}`, {
            method: "DELETE",
          })
        }
      }
      setPending(new Map())
      setEditMode(false)
      setSaved(true)
      window.setTimeout(() => setSaved(false), 2000)
      await load()
    } catch {
      setError(t("settings.temperatureExclusions.saveFailed"))
      await load()
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Thermometer className="h-5 w-5 text-amber-500" />
            <CardTitle>{t("settings.temperatureExclusions.title")}</CardTitle>
          </div>
          {!loading && sensors.length > 0 && (
            <div className="flex items-center gap-2">
              {saved && <span className="flex items-center gap-1 text-xs text-green-500"><Check className="h-3.5 w-3.5" />{t("status.saved")}</span>}
              {editMode ? (
                <>
                  <button className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors text-muted-foreground" onClick={cancel} disabled={saving}>
                    {t("actions.cancel")}
                  </button>
                  <button className="h-7 px-3 text-xs rounded-md bg-blue-600 hover:bg-blue-700 text-white transition-colors disabled:opacity-50 flex items-center gap-1.5" onClick={save} disabled={saving || pending.size === 0}>
                    {saving ? <Loader2 className="h-3 w-3 animate-spin" /> : <Check className="h-3 w-3" />}
                    {t("actions.save")}
                  </button>
                </>
              ) : capabilities.admin && (
                <button className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors flex items-center gap-1.5" onClick={() => setEditMode(true)}>
                  <Settings2 className="h-3 w-3" />{t("actions.edit")}
                </button>
              )}
            </div>
          )}
        </div>
        <CardDescription>{t("settings.temperatureExclusions.description")}</CardDescription>
      </CardHeader>
      <CardContent className={editMode ? "bg-accent" : undefined}>
        {loading ? (
          <div className="flex items-center justify-center py-8"><div className="animate-spin h-8 w-8 border-4 border-blue-500 border-t-transparent rounded-full" /></div>
        ) : sensors.length === 0 ? (
          <div className="text-center py-8"><Thermometer className="h-12 w-12 text-muted-foreground mx-auto mb-3 opacity-50" /><p className="text-muted-foreground">{t("settings.temperatureExclusions.empty")}</p></div>
        ) : (
          <div className="space-y-0">
            <div className="grid grid-cols-[1fr_auto] gap-4 pb-2 mb-1 border-b border-border">
              <span className="text-xs font-medium text-muted-foreground">{t("settings.temperatureExclusions.sensor")}</span>
              <span className="text-xs font-medium text-muted-foreground text-center w-28">{t("settings.temperatureExclusions.monitored")}</span>
            </div>
            <div className="max-h-[360px] overflow-y-auto divide-y divide-border/50">
              {sensors.map((sensor) => {
                const excluded = pending.has(sensor.sensor_id) ? pending.get(sensor.sensor_id)! : sensor.excluded
                const current = sensor.current === null ? "—" : `${sensor.current.toFixed(1)}°C`
                return (
                  <div key={`${sensor.sensor_id}-${sensor.sensor_index}`} className="grid grid-cols-[1fr_auto] gap-4 py-3 items-center">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={`font-medium ${excluded ? "text-muted-foreground" : ""}`}>{sensor.sensor_label}</span>
                        {excluded && <Badge variant="secondary" className="text-[10px] px-1.5 py-0 bg-blue-500/10 text-blue-400">{t("settings.temperatureExclusions.excluded")}</Badge>}
                        {sensor.present === false && <Badge variant="outline" className="text-[10px] px-1.5 py-0">{t("settings.temperatureExclusions.notDetected")}</Badge>}
                      </div>
                      <span className="text-xs text-muted-foreground break-all">{sensor.chip_name} · {current}</span>
                    </div>
                    <div className="flex justify-center w-28">
                      <Switch
                        checked={!excluded}
                        disabled={!editMode || saving}
                        onCheckedChange={(checked) => setPending((previous) => {
                          const next = new Map(previous)
                          if (!checked === sensor.excluded) next.delete(sensor.sensor_id)
                          else next.set(sensor.sensor_id, !checked)
                          return next
                        })}
                        className={`data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border ${!editMode ? "opacity-60" : ""}`}
                      />
                    </div>
                  </div>
                )
              })}
            </div>
            {error && <p className="mt-3 text-sm text-red-400">{error}</p>}
            <div className="flex items-start gap-2 mt-3 pt-3 border-t border-border">
              <Info className="h-3.5 w-3.5 text-blue-400 shrink-0 mt-0.5" />
              <p className="text-[11px] text-muted-foreground leading-relaxed">{t("settings.temperatureExclusions.help")}</p>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
