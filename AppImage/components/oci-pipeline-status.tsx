import { useEffect, useState } from "react"
import { useT } from "../lib/i18n/provider"

export interface PipelineReport {
  source: string
  reported_at: number
  installed_digest: string
  stable: string
  candidate: string
  candidate_digest: string
  checks?: "passed" | "failed" | "pending"
  window_utc?: string
}

// A snapshot from the local adapter, separate from the registry result and actions.
export function OciPipelineStatus({ report, installed }: { report: PipelineReport, installed?: string | null }) {
  const t = useT()
  const expires = (report.reported_at + 86400) * 1000
  const [expired, setExpired] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), Math.max(0, expires - Date.now()))
    return () => clearTimeout(timer)
  }, [expires])
  if (expired || Date.now() >= expires) return null
  return (
    <section className="mt-3 space-y-1 border-t border-border/50 pt-3 text-xs text-muted-foreground break-words">
      <h4 className="font-medium text-foreground">
        {t("vmLxc.ociUpdates.pipeline")} · {report.source}
      </h4>
      <p>{new Date(report.reported_at * 1000).toLocaleString()}</p>
      {installed && <p>{t("vmLxc.appEditor.installedVersionLabel")} <code>{installed}</code></p>}
      <p>{t("vmLxc.ociUpdates.stable")} <code>{report.stable}</code></p>
      <p>{t("vmLxc.ociUpdates.candidate")} <code>{report.candidate}</code></p>
      <code className="block break-all">{report.candidate_digest}</code>
      {report.checks && <p>{t(`vmLxc.ociUpdates.checks.${report.checks}`)}</p>}
      {report.window_utc && <p>{t("vmLxc.ociUpdates.window")} {report.window_utc} UTC</p>}
      <p>{t("vmLxc.ociUpdates.reportOnly")}</p>
    </section>
  )
}
