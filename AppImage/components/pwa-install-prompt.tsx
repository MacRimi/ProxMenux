"use client"

import { useCallback, useEffect, useState } from "react"
import { ExternalLink, Plus, Share, X } from "lucide-react"
import { useI18n } from "../lib/i18n/provider"

// ==========================================================
// PwaInstallPrompt
// ==========================================================
// Bottom-sheet shown on mobile when the Monitor is opened in
// a browser (not launched as an installed PWA). Two variants:
//   iOS Safari  → manual 3-step instructions
//   Android     → generic "browser menu → Add to Home Screen"
//
// No `beforeinstallprompt` handling: capturing the event to
// drive a custom Install button interacts badly with Chrome's
// own "Add to Home Screen" menu — Chromium degrades the manual
// path to a plain shortcut when a page has intercepted the
// event but hasn't yet called `prompt()`. Installation goes
// through the browser's own menu entry and produces a real PWA.
//
// Never shown on desktop, or when already running standalone.
// Dismissal options:
//   "Not now"          → temporary, hidden for 30 days
//   "Don't show again" → permanent (no expiry)
//   Backdrop / X       → session-only dismiss (reappears on
//                        the next page load)
// ==========================================================

const DISMISSED_FOREVER_KEY = "proxmenux-install-dismissed"
const DISMISSED_UNTIL_KEY = "proxmenux-install-dismissed-until"
const NOT_NOW_DAYS = 30

function isMobileDevice(): boolean {
  if (typeof window === "undefined") return false
  // Prefer feature detection (coarse pointer + touch) over UA sniffing,
  // and fall back to UA for the corner case where a mobile browser
  // reports fine pointer under a desktop-mode toggle.
  const coarse = window.matchMedia("(pointer: coarse)").matches
  const ua = navigator.userAgent
  const uaMobile = /Android|iPhone|iPad|iPod|Mobile|Opera Mini|BlackBerry|IEMobile/i.test(ua)
  return coarse || uaMobile
}

function isStandalone(): boolean {
  if (typeof window === "undefined") return false
  const displayModeStandalone = window.matchMedia("(display-mode: standalone)").matches
  const iosStandalone = (window.navigator as Navigator & { standalone?: boolean }).standalone === true
  return displayModeStandalone || iosStandalone
}

function isIOS(): boolean {
  if (typeof window === "undefined") return false
  const ua = navigator.userAgent
  // iPadOS 13+ reports as MacIntel — detect that too when maxTouchPoints > 1.
  const iPadMasqueradingAsMac =
    ua.includes("Macintosh") && (navigator as Navigator & { maxTouchPoints?: number }).maxTouchPoints! > 1
  return /iPhone|iPad|iPod/i.test(ua) || iPadMasqueradingAsMac
}

export function PwaInstallPrompt() {
  const { language, t } = useI18n()
  const [open, setOpen] = useState(false)
  const [platform, setPlatform] = useState<"ios" | "android" | null>(null)
  // Chrome installs a web app only from a secure origin: over plain HTTP it
  // can add a shortcut, never the app. Say so instead of steps that fail.
  const [secure, setSecure] = useState(true)

  useEffect(() => {
    if (typeof window === "undefined") return
    if (!isMobileDevice() || isStandalone()) return

    try {
      if (localStorage.getItem(DISMISSED_FOREVER_KEY) === "1") return
      const untilRaw = localStorage.getItem(DISMISSED_UNTIL_KEY)
      if (untilRaw) {
        const until = Number.parseInt(untilRaw, 10)
        // Corrupt / non-numeric values fall through and the prompt shows,
        // which is the safe default.
        if (Number.isFinite(until) && until > Date.now()) return
      }
    } catch {
      // localStorage unavailable (private mode etc.) — treat as not dismissed.
    }

    setSecure(window.isSecureContext)
    setPlatform(isIOS() ? "ios" : "android")

    // A dialog of the dashboard (welcome tour, release notes) blocks pointer
    // events on everything outside it, so this prompt would show on top but
    // could not be tapped. Wait until no dialog is open, and confirm it a
    // moment later, since one dialog can open right after another closes.
    const dialogOpen = () => document.querySelector('[role="dialog"][data-state="open"]') !== null
    let timer: ReturnType<typeof setTimeout> | undefined
    // Dialogs mount in portals directly under <body> and announce their state
    // in data-state; the rest of the page changing does not reset the wait.
    const portals = new MutationObserver(() => schedule())
    const states = new MutationObserver(() => schedule())
    const stop = () => {
      portals.disconnect()
      states.disconnect()
      clearTimeout(timer)
    }
    const schedule = () => {
      clearTimeout(timer)
      timer = setTimeout(() => {
        if (dialogOpen()) return
        stop()
        setOpen(true)
      }, 800)
    }
    portals.observe(document.body, { childList: true })
    states.observe(document.body, { subtree: true, attributes: true, attributeFilter: ["data-state"] })
    schedule()
    return stop
  }, [])

  const handleNotNow = useCallback(() => {
    try {
      const until = Date.now() + NOT_NOW_DAYS * 24 * 60 * 60 * 1000
      localStorage.setItem(DISMISSED_UNTIL_KEY, String(until))
    } catch {
      // Best-effort; if localStorage fails the user will see the prompt
      // again next visit, which is the safe default.
    }
    setOpen(false)
  }, [])

  const handleNeverAgain = useCallback(() => {
    try {
      localStorage.setItem(DISMISSED_FOREVER_KEY, "1")
    } catch {
      // Best-effort; if localStorage fails the user will see the prompt
      // again next visit, which is the safe default.
    }
    setOpen(false)
  }, [])

  const handleClose = useCallback(() => {
    // Session-only dismiss: closing via X or backdrop does NOT persist,
    // so the prompt reappears on the next page load. Users who want to
    // silence it for longer must use "Not now" (30 d) or "Don't show again".
    setOpen(false)
  }, [])

  if (!open || !platform) return null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="pwa-install-title"
      className="fixed inset-0 z-[100] flex items-end justify-center bg-black/60 backdrop-blur-sm animate-in fade-in duration-200"
      // Stays usable even if another dialog opens and disables pointer events on the page.
      style={{ pointerEvents: "auto" }}
      onClick={(e) => {
        if (e.target === e.currentTarget) handleClose()
      }}
    >
      <div
        className="w-full max-w-md rounded-t-2xl bg-background text-foreground shadow-2xl border-t border-border animate-in slide-in-from-bottom duration-300"
        style={{ paddingBottom: "max(1.25rem, env(safe-area-inset-bottom))" }}
      >
        <div className="relative px-5 pt-5">
          <div className="mx-auto mb-3 h-1 w-10 rounded-full bg-border" aria-hidden="true" />
          {/* Hardened close button — the X wasn't reliably closing
              the sheet on iOS/Android. Fixes:
                * `stopPropagation` so the click never bubbles up to
                  the backdrop handler (which was seeing the target
                  and might have been running its own logic against
                  the same tap on some mobile browsers).
                * `z-10` puts it above any sibling absolute layers
                  (drag handle, headings) in case one silently ate
                  the tap.
                * 40 × 40 hit area — comfortable Apple/Google minimum
                  for a touch target; the 32 × 32 we had was fine on
                  desktop but easy to miss with a thumb.
                * `onPointerDown` as a secondary handler covers the
                  iOS Safari case where a fast tap on a nested
                  `<button>` inside a `role="dialog"` can lose the
                  click event to the parent overlay. */}
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); handleClose() }}
            onPointerDown={(e) => { e.stopPropagation() }}
            aria-label={t("actions.close")}
            className="absolute right-2 top-2 z-10 flex h-10 w-10 items-center justify-center rounded-full text-muted-foreground hover:bg-muted active:bg-muted transition-colors touch-manipulation"
          >
            <X className="h-5 w-5" />
          </button>

          <div className="mb-4 flex items-start gap-3.5">
            <div className="flex h-[52px] w-[52px] shrink-0 items-center justify-center rounded-xl bg-muted p-1 shadow-md">
              <img src="/icon.svg" alt="ProxMenux Monitor" className="h-full w-full object-contain" />
            </div>
            <div className="flex-1 min-w-0">
              <h3 id="pwa-install-title" className="text-[17px] font-bold leading-tight tracking-tight text-foreground">
                {t("pwaInstall.title")}
              </h3>
              <p className="mt-1 text-[13px] leading-snug text-muted-foreground">
                {platform === "ios"
                  ? t("pwaInstall.iosDescription")
                  : secure
                    ? t("pwaInstall.androidDescription")
                    : t("pwaInstall.insecure.description")}
              </p>
            </div>
          </div>

          {platform === "ios" ? (
            <ol className="mb-4 flex flex-col gap-2" role="list">
              <li className="flex items-center gap-3 rounded-xl bg-primary/10 px-3.5 py-3 text-[13.5px] leading-tight">
                <span className="flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-full bg-primary text-[11px] font-bold text-primary-foreground">
                  1
                </span>
                <span>
                  {t("pwaInstall.ios.stepShareBefore")}{" "}
                  <span className="inline-flex items-center gap-1 font-semibold text-primary">
                    <Share className="h-4 w-4" aria-hidden="true" />
                    {t("pwaInstall.ios.share")}
                  </span>{" "}
                  {t("pwaInstall.ios.stepShareAfter")}
                </span>
              </li>
              <li className="flex items-center gap-3 rounded-xl bg-primary/10 px-3.5 py-3 text-[13.5px] leading-tight">
                <span className="flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-full bg-primary text-[11px] font-bold text-primary-foreground">
                  2
                </span>
                <span>
                  {t("pwaInstall.ios.stepChooseBefore")}{" "}
                  <span className="inline-flex items-center gap-1 font-semibold text-primary">
                    <Plus className="h-4 w-4" aria-hidden="true" />
                    {t("pwaInstall.addToHomeScreen")}
                  </span>
                </span>
              </li>
              <li className="flex items-center gap-3 rounded-xl bg-primary/10 px-3.5 py-3 text-[13.5px] leading-tight">
                <span className="flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-full bg-primary text-[11px] font-bold text-primary-foreground">
                  3
                </span>
                <span>
                  {t("pwaInstall.ios.stepConfirmBefore")} <b>{t("pwaInstall.ios.add")}</b> {t("pwaInstall.ios.stepConfirmAfter")}
                </span>
              </li>
            </ol>
          ) : secure ? (
            <div className="mb-4 rounded-lg border border-border bg-muted/50 px-3.5 py-3 text-[13px] leading-relaxed text-muted-foreground">
              {t("pwaInstall.android.stepOpenMenu")} <b className="text-foreground">⋮</b> →{" "}
              <b className="text-foreground">{t("pwaInstall.installApp")}</b> {t("pwaInstall.android.or")}{" "}
              <b className="text-foreground">{t("pwaInstall.addToHomeScreen")}</b> → {t("pwaInstall.android.stepConfirm")}{" "}
              <b className="text-foreground">{t("pwaInstall.android.install")}</b>.
            </div>
          ) : (
            <div className="mb-4 flex flex-col gap-2 rounded-lg border border-border bg-muted/50 px-3.5 py-3 text-[13px] leading-relaxed text-muted-foreground">
              <p>{t("pwaInstall.insecure.howTo")}</p>
              <a
                href={`https://macrimi.github.io/ProxMenux/${language}/docs/monitor/access-auth/#https`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-semibold text-primary hover:underline"
              >
                {t("pwaInstall.insecure.docs")}
                <ExternalLink className="h-3 w-3" aria-hidden="true" />
              </a>
              <p>
                {t("pwaInstall.insecure.shortcut")} <b className="text-foreground">⋮</b> →{" "}
                <b className="text-foreground">{t("pwaInstall.addToHomeScreen")}</b>.
              </p>
            </div>
          )}

          <div className="mt-1 flex flex-col gap-1 border-t border-border pt-3">
            <button
              type="button"
              onClick={handleNotNow}
              className="rounded-lg py-2.5 text-center text-[13.5px] font-semibold text-muted-foreground hover:bg-muted transition-colors"
            >
              {t("pwaInstall.notNow")}
            </button>
            <button
              type="button"
              onClick={handleNeverAgain}
              className="rounded-lg py-2.5 text-center text-[13.5px] font-semibold text-amber-700 dark:text-amber-500 hover:bg-muted transition-colors"
            >
              {t("pwaInstall.neverAgain")}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
