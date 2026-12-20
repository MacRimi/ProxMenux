"use client"

import { useId, useRef, useState } from "react"
import { Loader2, Settings2 } from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { Button } from "./ui/button"
import { Label } from "./ui/label"
import { Switch } from "./ui/switch"

interface ProtectionProps {
  vmid: number
  installationId?: string
  blocked: boolean
  canEdit: boolean
  saving: boolean
  onSavingChange: (saving: boolean) => void
  onSaved: (blocked: boolean) => void
}

interface ProtectionResult {
  ok: boolean
  vmid: number
  installation_id: string
  updates_blocked: boolean
}

// Protection belongs to the installation, independently of any schedule.
// Only the main CT can change it. Other members show the same saved state.
export function OciUpdateProtection({
  vmid, installationId, blocked, canEdit, saving, onSavingChange, onSaved,
}: ProtectionProps) {
  const t = useT()
  const id = useId()
  const [draft, setDraft] = useState<boolean | null>(null)
  const [error, setError] = useState<string | null>(null)
  const inFlight = useRef(false)
  const editable = canEdit && !!installationId
  const editing = editable && draft !== null

  const save = async () => {
    if (!editing || saving || inFlight.current || draft === blocked) return
    inFlight.current = true
    onSavingChange(true)
    setError(null)
    try {
      const result = await fetchApi<ProtectionResult>(`/api/lxc/${vmid}/oci-update-protection`, {
        method: "PUT",
        body: JSON.stringify({ installation_id: installationId, expected_blocked: blocked, blocked: draft }),
      })
      if (result?.ok !== true || result.vmid !== vmid ||
          result.installation_id !== installationId || result.updates_blocked !== draft) {
        setError(t("vmLxc.ociUpdates.protectionChanged"))
        return
      }
      onSaved(draft)
    } catch (e) {
      const reason = (e as { body?: { error?: string } })?.body?.error
      setError(reason === "changed" ? t("vmLxc.ociUpdates.protectionChanged")
        : reason === "busy" ? t("vmLxc.ociUpdates.busyNote")
        : t("vmLxc.ociUpdates.protectionFailed"))
    } finally {
      setDraft(null)
      inFlight.current = false
      onSavingChange(false)
    }
  }

  return (
    <div className="mt-4 pt-4 border-t border-border/50 space-y-2">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <Label htmlFor={id} className="text-sm font-medium">
            {!editing && blocked ? t("vmLxc.ociUpdates.updatesBlocked") : t("vmLxc.ociUpdates.blockUpdates")}
          </Label>
          <p id={`${id}-help`} className="text-xs text-muted-foreground mt-0.5 leading-relaxed">
            {t("vmLxc.ociUpdates.protectionHelp")}
          </p>
        </div>
        <Switch
          id={id}
          aria-describedby={`${id}-help`}
          checked={editing ? draft : blocked}
          disabled={!editing || saving}
          onCheckedChange={setDraft}
          className="data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border"
        />
      </div>
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
      {editable && (
        <div className="flex justify-end gap-2">
          {!editing ? (
            <Button type="button" size="sm" variant="outline" className="h-8 text-xs" disabled={saving}
              onClick={() => { setError(null); setDraft(blocked) }}>
              <Settings2 className="h-3.5 w-3.5 mr-1.5" />
              {t("vmLxc.options.editButton")}
            </Button>
          ) : (
            <>
              <Button type="button" size="sm" variant="outline" className="h-8 text-xs" disabled={saving}
                onClick={() => setDraft(null)}>
                {t("vmLxc.options.cancelButton")}
              </Button>
              <Button type="button" size="sm" className="h-8 text-xs" disabled={saving || draft === blocked}
                onClick={save}>
                {saving && <Loader2 className="h-3.5 w-3.5 mr-1.5 animate-spin" />}
                {t("vmLxc.options.saveButton")}
              </Button>
            </>
          )}
        </div>
      )}
    </div>
  )
}
