"use client"

import { useState, type ReactNode } from "react"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card"
import { Switch } from "./ui/switch"
import { Check, HardDrive, Settings2, type LucideIcon } from "lucide-react"
import { useT } from "../lib/i18n/provider"
import { useGroupDisksByController } from "../lib/storage-display"

export function StorageDisplayCard() {
  const t = useT()
  const [groupByController, setGroupByController] = useGroupDisksByController()
  return (
    <DisplayPreferenceCard
      id="group-disks-by-controller"
      icon={HardDrive}
      title={t("settings.storageDisplay.title")}
      description={t("settings.storageDisplay.description")}
      label={t("settings.storageDisplay.groupByController")}
      enabled={groupByController}
      onSave={setGroupByController}
    />
  )
}

export function DisplayPreferenceCard({
  id, icon: Icon, title, description, label, enabled, onSave, children,
}: {
  id: string
  children?: ReactNode
  icon: LucideIcon
  title: string
  description: string
  label: string
  enabled: boolean
  onSave: (enabled: boolean) => boolean | void
}) {
  const t = useT()
  const [editMode, setEditMode] = useState(false)
  const [pending, setPending] = useState<boolean | null>(null)
  const [failed, setFailed] = useState(false)
  const [saved, setSaved] = useState(false)

  const handleCancel = () => {
    setPending(null)
    setFailed(false)
    setEditMode(false)
  }

  const handleSave = () => {
    if (pending !== null && pending !== enabled && onSave(pending) === false) {
      setFailed(true)
      return
    }
    setPending(null)
    setEditMode(false)
    setFailed(false)
    setSaved(true)
    setTimeout(() => setSaved(false), 2000)
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <Icon className="h-5 w-5 shrink-0 text-blue-500" />
            <CardTitle>{title}</CardTitle>
          </div>
          <div className="flex items-center gap-2">
            {saved && (
              <span className="flex items-center gap-1 text-xs text-green-500">
                <Check className="h-3.5 w-3.5" />
                {t("status.saved")}
              </span>
            )}
            {editMode ? (
              <>
                <button
                  className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors text-muted-foreground"
                  onClick={handleCancel}
                >
                  {t("actions.cancel")}
                </button>
                <button
                  className="h-7 px-3 text-xs rounded-md bg-blue-600 hover:bg-blue-700 text-white transition-colors disabled:opacity-50 flex items-center gap-1.5"
                  onClick={handleSave}
                  disabled={pending === null || pending === enabled}
                >
                  <Check className="h-3 w-3" />
                  {t("actions.save")}
                </button>
              </>
            ) : (
              <button
                className="h-7 px-3 text-xs rounded-md border border-border bg-background hover:bg-muted transition-colors flex items-center gap-1.5"
                onClick={() => { setSaved(false); setEditMode(true) }}
              >
                <Settings2 className="h-3 w-3" />
                {t("actions.edit")}
              </button>
            )}
          </div>
        </div>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent className={editMode ? "bg-accent" : undefined}>
        <div className="text-foreground flex items-center justify-between gap-4">
          <label htmlFor={id}>{label}</label>
          <Switch
            id={id}
            checked={pending ?? enabled}
            disabled={!editMode}
            onCheckedChange={(checked) => setPending(checked)}
            className={`data-[state=checked]:bg-blue-600 data-[state=unchecked]:bg-input border border-border ${!editMode ? "opacity-60" : ""}`}
          />
        </div>
        {failed && <p role="alert" className="text-sm text-destructive">{t("status.saveFailed")}</p>}
      </CardContent>
      {children}
    </Card>
  )
}
