"use client"

import { useState } from "react"
import * as Tooltip from "@radix-ui/react-tooltip"
import { Check, ExternalLink } from "lucide-react"
import { useT } from "../lib/i18n/provider"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog"

export interface CommunityTest { by?: string; date?: string; report?: string; digest?: string; scenario?: string }

export interface Verification { laboratory?: boolean; community?: CommunityTest }

// The real tests the CLI uses mark an OCI application as verified. The label
// opens the details of what was tested and stays plain in the card, sheet and
// the header of an installed OCI container.
const VERIFICATION_REPORT = /^https:\/\/github\.com\/MacRimi\/ProxMenux\/(?:issues\/\d+|discussions\/\d+(?:#discussioncomment-\d+)?)$/

export function verificationReport(report?: string) {
  return typeof report === "string" && VERIFICATION_REPORT.test(report) ? report : ""
}

function VerificationDialog({ name, verification, onClose }: {
  name: string; verification?: Verification | null; onClose: () => void
}) {
  const t = useT()
  const laboratory = Boolean(verification?.laboratory)
  const community = verification?.community
  const report = verificationReport(community?.report)
  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent overlayClassName="z-[60]" className="z-[60] max-h-[calc(100dvh-2rem)] max-w-lg overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Check className="h-4 w-4 flex-shrink-0 text-green-500" aria-hidden="true" />
            {t("catalog.verification.title", { name })}
          </DialogTitle>
          <DialogDescription>{t("catalog.verification.intro")}</DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 text-sm">
          {laboratory && (
            <section className="grid gap-1 rounded-md border border-border border-l-[3px] border-l-green-500 bg-muted/30 px-3 py-2.5">
              <h3 className="m-0 text-sm font-semibold">{t("catalog.verification.laboratoryTitle")}</h3>
              <p className="m-0 text-muted-foreground">{t("catalog.verification.laboratoryBody")}</p>
            </section>
          )}
          {community && (
            <section className="grid gap-2 rounded-md border border-border border-l-[3px] border-l-cyan-500 bg-muted/30 px-3 py-2.5">
              <h3 className="m-0 text-sm font-semibold">{t("catalog.verification.communityTitle")}</h3>
              <dl className="m-0 grid gap-2">
                {community.by && (
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{t("catalog.verification.testedBy")}</dt>
                    <dd className="m-0">@{community.by}</dd>
                  </div>
                )}
                {community.date && (
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{t("catalog.verification.date")}</dt>
                    <dd className="m-0">{community.date}</dd>
                  </div>
                )}
                {community.digest && (
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{t("catalog.verification.image")}</dt>
                    <dd className="m-0 break-all"><code className="font-mono text-xs">{community.digest}</code></dd>
                  </div>
                )}
                {community.scenario && (
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{t("catalog.verification.scenario")}</dt>
                    <dd className="m-0 whitespace-pre-line [overflow-wrap:anywhere]">{community.scenario}</dd>
                  </div>
                )}
                {report && (
                  <div className="grid gap-0.5">
                    <dt className="text-xs text-muted-foreground">{t("catalog.verification.report")}</dt>
                    <dd className="m-0">
                      <a href={report} target="_blank" rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 text-sky-500 hover:underline">
                        {t("catalog.verification.reportLink")}<ExternalLink className="h-3 w-3" aria-hidden="true" />
                      </a>
                    </dd>
                  </div>
                )}
              </dl>
            </section>
          )}
          <section className="grid gap-1">
            <h3 className="m-0 text-sm font-semibold">{t("catalog.verification.scopeTitle")}</h3>
            <p className="m-0 text-muted-foreground">{t("catalog.verification.scopeBody")}</p>
          </section>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>{t("actions.close")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function OciVerifiedMark({ name, tested, verification, size = "card" }: {
  name: string; tested?: boolean; verification?: Verification | null; size?: "card" | "header"
}) {
  const t = useT()
  const [details, setDetails] = useState(false)
  if (tested === false || (!tested && !verification)) return null
  const header = size === "header"
  return (
    <>
      <Tooltip.Provider delayDuration={250}>
        <Tooltip.Root>
          <Tooltip.Trigger asChild>
            <button type="button" data-catalog-verified
              aria-label={t("catalog.verification.open", { name })}
              aria-haspopup="dialog"
              // A window that opens puts the focus here: the hint is for hover only.
              onFocus={event => event.preventDefault()}
              onClick={event => { event.stopPropagation(); setDetails(true) }}
              className={`pointer-events-auto inline-flex items-center rounded-sm font-medium text-green-500 hover:text-green-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${header ? "gap-1 text-xs leading-none" : "gap-0.5"}`}>
              <Check className={header ? "h-4 w-4 flex-shrink-0" : "h-3 w-3"} aria-hidden="true" />{t("catalog.tested")}
            </button>
          </Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Content sideOffset={6} collisionPadding={8}
              className="pointer-events-none z-[70] max-w-72 rounded-md border border-border bg-popover px-2 py-1 text-xs text-popover-foreground shadow-sm">
              {t("catalog.verification.hover")}
            </Tooltip.Content>
          </Tooltip.Portal>
        </Tooltip.Root>
      </Tooltip.Provider>
      {details && <VerificationDialog name={name} verification={verification} onClose={() => setDetails(false)} />}
    </>
  )
}
