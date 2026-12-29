"use client"

import { useEffect, useRef, useState } from "react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { Button } from "./ui/button"

interface Attempt {
  id: number
  app: string
  mode: "custom" | "unattended"
  result: "running" | "completed" | "failed" | "cancelled" | "interrupted"
  started: string
  finished: string | null
  seconds: number | null
  installer_exit?: number | null
  paused: number
}

const endpoint = "/api/catalog/collections/queue-history"

export function useQueueHistory(enabled: boolean, reviewing: boolean, terminal: boolean) {
  const [rows, setRows] = useState<Attempt[]>([])
  const [error, setError] = useState(false)
  const [conflict, setConflict] = useState(false)
  const [saving, setSaving] = useState(false)
  const request = useRef<AbortController | null>(null)
  const current = rows[0]
  const running = current?.result === "running"

  async function load(action?: { id: number; paused: boolean }) {
    if (!enabled || (request.current && !action)) return
    // A background poll must not swallow a pause click.
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const timeout = window.setTimeout(() => controller.abort(), 15000)
    if (action) setSaving(true)
    try {
      const result = await fetchApi<{ history: Attempt[] }>(endpoint, {
        signal: controller.signal,
        ...(action && { method: "PUT", body: JSON.stringify(action) }),
      })
      if (!Array.isArray(result.history)) throw Error()
      if (request.current === controller) {
        setRows(result.history)
        setError(false)
      }
    } catch {
      if (request.current === controller) {
        setError(true)
        if (action) setConflict(true)
      }
    } finally {
      window.clearTimeout(timeout)
      if (request.current === controller) {
        request.current = null
        setSaving(false)
      }
    }
  }

  useEffect(() => {
    if (enabled) void load()
    else setRows([])
    const timer = enabled && (terminal || running)
      ? window.setInterval(() => void load(), 2000) : undefined
    return () => {
      window.clearInterval(timer)
      request.current?.abort()
      request.current = null
    }
  }, [enabled, reviewing, terminal, running])

  function retry() {
    setConflict(false)
    void load()
  }
  return { rows, current, running, error, conflict, saving, load, retry,
    blocked: running || !!current?.paused || error || conflict }
}

export function QueueHistory({ state, terminal = false }: {
  state: ReturnType<typeof useQueueHistory>
  terminal?: boolean
}) {
  const t = useT()
  const { current, rows, running, error, saving, load } = state
  if (error || state.conflict) return (
    <div role="alert" className="flex flex-wrap gap-2 text-sm text-destructive">
      {t(state.conflict ? "catalog.later.changed" : "catalog.later.failed")}
      <Button size="sm" variant="outline" onClick={state.retry}>{t("catalog.later.check")}</Button>
    </div>
  )
  if (!current || (terminal && !running && !current.paused)) return null
  return (
    <div className="grid min-w-0 gap-2 text-sm">
      {(running || !!current.paused) && (
        <div className="flex flex-wrap items-center gap-2">
          {running && <strong className="break-all">{current.app}</strong>}
          {!!current.paused && <span role="status">{t("catalog.later.paused")}</span>}
          {!current.paused || !running ? (
            <Button size="sm" variant="outline" disabled={saving}
              onClick={() => void load({ id: current.id, paused: !current.paused })}>
              {t(current.paused ? "catalog.later.resume" : "catalog.later.pause")}
            </Button>
          ) : null}
        </div>
      )}
      {!terminal && (
        <details>
          <summary className="cursor-pointer hover:underline">{t("catalog.later.history")}</summary>
          <ol className="max-h-72 overflow-auto">
            {rows.map(row => (
              <li key={row.id} className="break-words border-b border-border py-2">
                <strong>{row.app}</strong> · {t(`catalog.later.${row.mode}`)} · {t(`catalog.later.${row.result === "failed" ? "failure" : row.result}`)}
                <div className="text-xs tabular-nums text-muted-foreground">
                  {new Date(row.started).toLocaleString()}
                  {row.finished && <> → {new Date(row.finished).toLocaleString()} · {row.seconds} s</>}
                  {row.installer_exit != null && <div>{t("catalog.later.installerExit", { code: row.installer_exit })}</div>}
                </div>
              </li>
            ))}
          </ol>
        </details>
      )}
    </div>
  )
}
