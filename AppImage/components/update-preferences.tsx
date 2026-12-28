"use client"

import { useEffect, useState } from "react"
import { Check, Settings2 } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { CardContent } from "./ui/card"
import { Switch } from "./ui/switch"

type Preferences = {
  channel: "stable" | "beta"
  show_all_channels: boolean
  notify_beta: boolean
}

const endpoint = "/api/proxmenux/self-update/preferences"

async function preferences(options?: RequestInit): Promise<Preferences> {
  const data = await fetchApi<Preferences>(endpoint, options)
  if ((data?.channel !== "stable" && data?.channel !== "beta") ||
      typeof data.show_all_channels !== "boolean" || typeof data.notify_beta !== "boolean") {
    throw new Error("Invalid update preferences")
  }
  return { channel: data.channel, show_all_channels: data.channel === "beta" || data.show_all_channels, notify_beta: data.notify_beta }
}

// These preferences belong to the host. Editing them must not change the
// keyboard preference, which is local to this browser, or switch channels.
export function UpdatePreferences() {
  const t = useT()
  const [current, setCurrent] = useState<Preferences | null>(null)
  const [draft, setDraft] = useState<Preferences | null>(null)
  const [conflict, setConflict] = useState(false)
  const [reload, setReload] = useState(0)
  const [status, setStatus] = useState<"loading" | "unavailable" | "ready" | "saving" | "failed" | "saved">("loading")

  useEffect(() => {
    const controller = new AbortController()
    preferences({ signal: controller.signal }).then(data => {
      if (controller.signal.aborted) return
      setCurrent(data)
      setStatus("ready")
    }).catch(() => {
      if (!controller.signal.aborted) setStatus("unavailable")
    })
    return () => controller.abort()
  }, [reload])

  const saving = status === "saving"
  const values = draft ?? current
  const changed = draft && current && (draft.show_all_channels !== current.show_all_channels ||
    draft.notify_beta !== current.notify_beta)

  function cancel() {
    setDraft(null)
    setStatus("ready")
  }

  async function save() {
    if (!changed || saving || !current) return
    setStatus("saving")
    try {
      const expected = { show_all_channels: current.show_all_channels, notify_beta: current.notify_beta }
      const result = await preferences({ method: "POST", body: JSON.stringify({ ...draft, expected }) })
      setCurrent(result)
      setDraft(null)
      setStatus("saved")
      window.dispatchEvent(new Event("proxmenux-update-settings"))
    } catch (error) {
      if ((error as { status?: number } | null)?.status === 409) {
        setCurrent(null)
        setDraft(null)
        setConflict(true)
        setStatus("loading")
        setReload(n => n + 1)
        return
      }
      setStatus("failed")
    }
  }

  return (
    <CardContent className={draft ? "bg-accent" : undefined} onKeyDown={event => {
      if (event.key === "Escape" && draft && !saving) cancel()
    }}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-4">
        <h3 className="font-semibold">{t("settings.miscellaneous.updates")}</h3>
        <div className="flex items-center gap-2">
          {status === "saved" && <span role="status" className="text-xs text-green-500">{t("status.saved")}</span>}
          {current && (draft ? (
            <>
              <button type="button" className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted disabled:opacity-50"
                onClick={cancel} disabled={saving}>{t("actions.cancel")}</button>
              <button type="button" className="flex items-center gap-1.5 h-7 px-3 text-xs rounded-md bg-blue-600 hover:bg-blue-700 text-white disabled:opacity-50"
                onClick={save} disabled={!changed || saving}>
                <Check className="h-3 w-3" />{t(saving ? "status.saving" : "actions.save")}
              </button>
            </>
          ) : (
            <button type="button" className="flex items-center gap-1.5 h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted"
              onClick={() => { setConflict(false); setDraft(current); setStatus("ready") }}>
              <Settings2 className="h-3 w-3" />{t("actions.edit")}
            </button>
          ))}
        </div>
      </div>
      {conflict && <p role="alert" className="text-sm text-amber-600 dark:text-amber-400">{t("settings.miscellaneous.updatesConflict")}</p>}
      {status === "unavailable" && (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-destructive">
          {t("settings.miscellaneous.loadUpdatesFailed")}
          <button type="button" className="underline" onClick={() => { setStatus("loading"); setReload(n => n + 1) }}>
            {t("actions.retry")}
          </button>
        </div>
      )}
      {values && (
        <>
          <p className="text-sm text-muted-foreground">{values.channel === "beta" ? t("settings.miscellaneous.betaHint") : t("settings.miscellaneous.updatesHint")}</p>
          {(["show_all_channels", "notify_beta"] as const).map(key => (
            <div key={key} className="flex items-center justify-between gap-4 mt-3">
              <label htmlFor={key}>{key === "show_all_channels"
                ? t("settings.miscellaneous.allChannels") : t("settings.miscellaneous.notifyBeta")}</label>
              <Switch id={key} checked={values[key]} disabled={!draft || saving || (key === "show_all_channels" && values.channel === "beta")}
                className="data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border"
                onCheckedChange={checked => setDraft({ ...values, [key]: checked })} />
            </div>
          ))}
        </>
      )}
      {status === "failed" && <p role="alert" className="text-sm text-destructive">{t("status.saveFailed")}</p>}
    </CardContent>
  )
}
