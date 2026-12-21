"use client"

// The screenshots of a Catalog sheet, with the source of each one cited
// under it: the sheets of the applications and those of the plugins.

import { useState } from "react"
import { ChevronLeft, ChevronRight } from "lucide-react"
import { useT } from "../lib/i18n/provider"

export function Gallery({ shots: all, credits = [], name }: { shots: string[]; credits?: { label: string; url: string }[]; name: string }) {
  const t = useT()
  const [i, setI] = useState(0)
  // A shot that does not load is left out, and the gallery shows the next.
  const [broken, setBroken] = useState<Set<string>>(new Set())
  const shots = all.filter(s => !broken.has(s))
  const drop = (src: string) => setBroken(b => new Set(b).add(src))
  if (!shots.length) return null
  const at = i < shots.length ? i : 0
  const show = (n: number) => setI((n + shots.length) % shots.length)
  const credit = credits[all.indexOf(shots[at])]
  return (
    <div className="px-5 sm:px-6 grid gap-2.5">
      {/* The shot fills the frame by its width or by its height, whichever
          comes first, and never overflows it. */}
      <div className="relative w-full aspect-video max-h-[440px] rounded-lg border border-border bg-muted/30 overflow-hidden">
        {/* A shot narrower or lower than the frame leaves room at its sides:
            the same shot, enlarged and blurred, fills it with its colours. */}
        <img key={`${shots[at]}-backdrop`} src={shots[at]} alt="" aria-hidden
          className="absolute inset-0 h-full w-full scale-110 object-cover opacity-40 blur-2xl" />
        <img src={shots[at]} alt={`${name} ${at + 1}`} onError={() => drop(shots[at])} className="absolute inset-0 h-full w-full object-contain" />
        {shots.length > 1 && (
          <>
            <button type="button" onClick={() => show(at - 1)} aria-label="‹"
              className="absolute left-2.5 top-1/2 -translate-y-1/2 h-9 w-9 rounded-full border border-border bg-card/85 grid place-items-center hover:bg-card">
              <ChevronLeft className="h-4 w-4" />
            </button>
            <button type="button" onClick={() => show(at + 1)} aria-label="›"
              className="absolute right-2.5 top-1/2 -translate-y-1/2 h-9 w-9 rounded-full border border-border bg-card/85 grid place-items-center hover:bg-card">
              <ChevronRight className="h-4 w-4" />
            </button>
            <span className="absolute top-2.5 right-2.5 rounded-full border border-border bg-card/85 px-2 py-0.5 text-xs font-mono tabular-nums">{at + 1} / {shots.length}</span>
          </>
        )}
      </div>
      {credit?.label && (
        <p className="m-0 text-xs text-muted-foreground">
          {t("catalog.sheet.imageSource")}:{" "}
          <a href={credit.url} target="_blank" rel="noopener noreferrer" className="underline-offset-2 hover:underline break-all">{credit.label}</a>
        </p>
      )}
      {shots.length > 1 && (
        <div className="flex gap-2 overflow-x-auto pb-0.5">
          {shots.map((src, n) => (
            <button key={src} type="button" onClick={() => setI(n)} aria-current={n === at}
              className={`relative flex-shrink-0 h-[60px] w-24 rounded-md border-2 bg-muted/30 overflow-hidden ${n === at ? "border-foreground" : "border-transparent"}`}>
              <img src={src} alt="" onError={() => drop(src)} className="absolute inset-0 h-full w-full object-contain" />
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
