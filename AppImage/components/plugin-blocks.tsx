"use client"

// The blocks plugins add to a Monitor page: drawn here with the Monitor's own
// components from the last result of each plugin's collector. Nothing of the
// plugin runs in the page; every value is shown as text.

import { useEffect, useState } from "react"
import { AlertTriangle, Puzzle } from "lucide-react"
import { Card } from "./ui/card"
import { fetchApi } from "../lib/api-config"
import { useI18n } from "../lib/i18n/provider"
import { formatBytes } from "../lib/utils"

type Scalar = string | number | boolean | null
type Row = Record<string, Scalar>

interface Field { label?: string; value?: string; key?: string; unit?: string; format?: string }
interface Piece extends Field {
  piece: "stat" | "key_value" | "table" | "status_list" | "progress" | "badge" | "text"
  items?: Field[]
  rows?: string
  columns?: Field[]
  max?: string | number
}
interface Result { status: string; message: string; values: Record<string, Scalar>; rows: Record<string, Row[]>; at: number }
interface Block { plugin: string; plugin_name: string; icon: string; id: string; title: string; layout: Piece[]; result: Result | null }

const ICON_PREFIX = "data:image/svg+xml;base64,"
const REFRESH_MS = 60000
const NEUTRAL = "border-border bg-muted/40 text-muted-foreground"
// The states a status list or a badge colours and names; any other value is
// shown as it comes, without colour.
const KNOWN_STATUS = ["ok", "warning", "critical", "error", "off"]
const STATUS_CLASS: Record<string, string> = {
  ok: "border-green-500/30 bg-green-500/10 text-green-500",
  warning: "border-amber-500/30 bg-amber-500/10 text-amber-500",
  critical: "border-red-500/30 bg-red-500/10 text-red-500",
  error: "border-red-500/30 bg-red-500/10 text-red-500",
  off: NEUTRAL,
}

function StatusBadge({ status }: { status: string }) {
  const { t } = useI18n()
  return (
    <span className={`flex-shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${STATUS_CLASS[status] || NEUTRAL}`}>
      {KNOWN_STATUS.includes(status) ? t(`plugins.blocks.status.${status}`) : status || "—"}
    </span>
  )
}

function useFormat() {
  const { t } = useI18n()
  return (value: Scalar | undefined, format?: string, unit?: string) => {
    if (value === null || value === undefined || value === "") return "—"
    let text: string
    if (format === "bytes" && typeof value === "number") text = formatBytes(value)
    else if (format === "percent" && typeof value === "number") text = `${value.toFixed(1)} %`
    else if (format === "boolean") text = value ? t("plugins.blocks.yes") : t("plugins.blocks.no")
    else if (format === "date") {
      const date = typeof value === "number" ? new Date(value * 1000) : new Date(String(value))
      text = Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString()
    } else if (format === "duration" && typeof value === "number") {
      const days = Math.floor(value / 86400), hours = Math.floor((value % 86400) / 3600), minutes = Math.floor((value % 3600) / 60)
      text = days ? `${days}d ${hours}h` : hours ? `${hours}h ${minutes}m` : `${minutes}m`
    } else if (typeof value === "number") text = Number.isInteger(value) ? value.toLocaleString() : value.toLocaleString(undefined, { maximumFractionDigits: 2 })
    else if (typeof value === "boolean") text = value ? t("plugins.blocks.yes") : t("plugins.blocks.no")
    else text = String(value)
    return unit && format !== "bytes" && format !== "percent" ? `${text} ${unit}` : text
  }
}

function PieceView({ piece, result }: { piece: Piece; result: Result }) {
  const format = useFormat()
  const values = result.values || {}
  const rows = (piece.rows && result.rows?.[piece.rows]) || []
  switch (piece.piece) {
    case "stat":
      return (
        <div className="grid gap-0.5">
          <span className="text-xs text-muted-foreground">{piece.label}</span>
          <span className="text-2xl font-semibold tabular-nums">{format(values[piece.value || ""], piece.format, piece.unit)}</span>
        </div>
      )
    case "key_value":
      return (
        <dl className="m-0 grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2 text-sm">
          {(piece.items || []).map((item, n) => (
            <div key={n} className="flex items-baseline justify-between gap-3 border-b border-dashed border-border/50 pb-1">
              <dt className="text-muted-foreground">{item.label}</dt>
              <dd className="m-0 text-right font-medium break-words">{format(values[item.value || ""], item.format, item.unit)}</dd>
            </div>
          ))}
        </dl>
      )
    case "table":
      return rows.length ? (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-left text-xs text-muted-foreground">
                {(piece.columns || []).map((column) => <th key={column.key} className="py-1.5 pr-4 font-medium">{column.label}</th>)}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, n) => (
                <tr key={n} className="border-b border-border/40 last:border-0">
                  {(piece.columns || []).map((column) => (
                    <td key={column.key} className="py-1.5 pr-4 tabular-nums">{format(row[column.key || ""], column.format, column.unit)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="m-0 text-sm text-muted-foreground">—</p>
    case "status_list":
      return (
        <ul className="m-0 grid gap-1.5 p-0 list-none text-sm">
          {rows.map((row, n) => (
            <li key={n} className="flex items-center justify-between gap-3">
              <span className="min-w-0">
                <span className="font-medium">{String(row.name ?? "")}</span>
                {row.detail != null && <span className="ml-2 text-muted-foreground">{String(row.detail)}</span>}
              </span>
              <StatusBadge status={String(row.status ?? "")} />
            </li>
          ))}
        </ul>
      )
    case "progress": {
      const value = Number(values[piece.value || ""])
      const max = typeof piece.max === "number" ? piece.max : Number(values[piece.max || ""])
      const percent = Number.isFinite(value) && max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0
      return (
        <div className="grid gap-1.5 text-sm">
          <div className="flex justify-between gap-3">
            <span className="text-muted-foreground">{piece.label}</span>
            <span className="font-medium tabular-nums">{format(value, piece.format, piece.unit)} / {format(max, piece.format, piece.unit)}</span>
          </div>
          <div className="h-2 rounded-full bg-muted overflow-hidden">
            <div className={`h-full ${percent >= 90 ? "bg-red-500" : percent >= 75 ? "bg-amber-500" : "bg-blue-500"}`} style={{ width: `${percent}%` }} />
          </div>
        </div>
      )
    }
    case "badge": {
      const value = String(values[piece.value || ""] ?? "")
      return (
        <div className="flex items-center gap-2 text-sm">
          {piece.label && <span className="text-muted-foreground">{piece.label}</span>}
          <StatusBadge status={value} />
        </div>
      )
    }
    case "text":
      return <p className="m-0 text-sm text-muted-foreground whitespace-pre-line">{String(values[piece.value || ""] ?? "")}</p>
    default:
      return null
  }
}

function BlockCard({ block }: { block: Block }) {
  const { t } = useI18n()
  const result = block.result
  return (
    <Card className="border-border/50 bg-card/50 p-6">
      <div className="mb-4 flex items-center gap-2">
        {block.icon.startsWith(ICON_PREFIX)
          ? <img src={block.icon} alt="" className="h-5 w-5 shrink-0 rounded-[3px]" />
          : <Puzzle className="h-5 w-5 shrink-0 text-primary" />}
        <h2 className="text-lg font-semibold">{block.title}</h2>
        <span title={t("plugins.blocks.from", { name: block.plugin_name })}
          className="ml-auto shrink-0 whitespace-nowrap rounded-full border border-border px-2 py-0.5 text-xs text-muted-foreground">
          {block.plugin_name}
        </span>
      </div>
      <div className="grid gap-4">
        {!result ? (
          <p className="m-0 text-sm text-muted-foreground">{t("plugins.blocks.waiting")}</p>
        ) : (
          <>
            {result.status !== "ok" && result.message && (
              <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs text-amber-500">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                <span>{result.message}</span>
              </div>
            )}
            <div className={block.layout.every((piece) => piece.piece === "stat") ? "grid grid-cols-2 sm:grid-cols-4 gap-4" : "grid gap-4"}>
              {block.layout.map((piece, n) => <PieceView key={n} piece={piece} result={result} />)}
            </div>
            <p className="m-0 text-[11px] text-muted-foreground">{t("plugins.blocks.updated", { date: new Date(result.at * 1000).toLocaleString() })}</p>
          </>
        )}
      </div>
    </Card>
  )
}

export function PluginBlocks({ page }: { page: string }) {
  const { language } = useI18n()
  const [blocks, setBlocks] = useState<Block[]>([])

  useEffect(() => {
    let cancelled = false
    const load = () => fetchApi<{ blocks: Block[] }>(`/api/plugins/blocks/${page}?lang=${encodeURIComponent(language)}`)
      .then((data) => { if (!cancelled) setBlocks(Array.isArray(data?.blocks) ? data.blocks : []) })
      .catch(() => {})
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => { cancelled = true; clearInterval(timer) }
  }, [page, language])

  if (!blocks.length) return null
  return (
    <div className="grid gap-4 md:gap-6">
      {blocks.map((block) => <BlockCard key={`${block.plugin}/${block.id}`} block={block} />)}
    </div>
  )
}
