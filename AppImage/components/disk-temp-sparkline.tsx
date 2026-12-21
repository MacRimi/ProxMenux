"use client"

import { useEffect, useState } from "react"
import { fetchApi } from "@/lib/api-config"

interface TempPoint {
  timestamp: number
  value: number
}

const WIDTH = 72
const HEIGHT = 22
const POINTS = 48
// The collector writes a reading every few minutes; this is enough to follow it.
const REFRESH_MS = 5 * 60 * 1000

// The last day of a disk's temperature as a small line, drawn in the colour of
// the class it gets (the temperature beside it), so the trend reads at a glance.
export function DiskTempSparkline({ diskName, className = "" }: { diskName: string; className?: string }) {
  const [points, setPoints] = useState<number[]>([])

  useEffect(() => {
    let cancelled = false
    const load = () =>
      fetchApi<{ data: TempPoint[] }>(`/api/disk/${encodeURIComponent(diskName)}/temperature/history?timeframe=day`)
        .then((result) => {
          if (cancelled) return
          const values = (result?.data || []).map((point) => point.value).filter((value) => value > 0)
          // At most POINTS values, each the mean of its slice of the day.
          const step = Math.max(1, values.length / POINTS)
          const reduced: number[] = []
          for (let start = 0; start < values.length; start += step) {
            const slice = values.slice(Math.floor(start), Math.floor(start + step))
            if (slice.length) reduced.push(slice.reduce((sum, value) => sum + value, 0) / slice.length)
          }
          setPoints(reduced)
        })
        .catch(() => { if (!cancelled) setPoints([]) })
    load()
    const id = setInterval(load, REFRESH_MS)
    return () => { cancelled = true; clearInterval(id) }
  }, [diskName])

  if (points.length < 2) return null
  const min = Math.min(...points)
  const max = Math.max(...points)
  // A flat day stays a flat line in the middle instead of filling the box.
  const range = Math.max(max - min, 4)
  const base = (min + max) / 2 - range / 2
  const xy = points.map((value, index) => [
    (index / (points.length - 1)) * WIDTH,
    HEIGHT - 2 - ((value - base) / range) * (HEIGHT - 4),
  ])
  const line = xy.map(([x, y], index) => `${index ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ")
  const area = `${line} L${WIDTH},${HEIGHT} L0,${HEIGHT} Z`

  return (
    <svg width={WIDTH} height={HEIGHT} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} aria-hidden="true"
      className={`shrink-0 overflow-visible ${className}`}>
      <path d={area} fill="currentColor" opacity={0.12} />
      <path d={line} fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  )
}
