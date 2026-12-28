"use client"

import { useEffect, useRef, useState } from "react"
import { Button } from "./ui/button"
import { Input } from "./ui/input"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog"
import {
  ShieldCheck, ExternalLink, Loader2, XCircle, Play, Square,
  RotateCw, RefreshCw, Trash2, AlertTriangle, Info, Wifi, Key, ArrowUpCircle,
  Network, Globe, Clock, PauseCircle, Settings2,
} from "lucide-react"
import { ScriptTerminalModal } from "./script-terminal-modal"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"
import { waitForVmControlTask } from "../lib/vm-control"
import { OCI_CANCELLED_EXIT_CODE, shouldRefreshOciAfterCompletion } from "../lib/script-completion"

// GET /api/oci/oci-gateway: a Tailscale OCI gateway of this node, either the
// official gateway or the Tailscale app of the catalog.
export interface OciGatewayInfo {
  kind: "oci"
  vmid: number
  variant?: "official" | "catalog"
  hostname: string
  image: string
  state: "running" | "stopped" | "unknown"
  onboot: boolean
  updates_blocked: boolean
  // Tailscale is logged in but stopped (WantRunning off) in the container.
  stopped?: boolean
  // Which saved gateway settings Tailscale no longer has, or null.
  settings_drift?: null | { fields: string[] }
  // The settings of the last successful connect, to pre-fill the next one.
  saved_settings?: null | { hostname: string; advertise_routes: string[]; exit_node: boolean; accept_routes: boolean }
  tailscale: null | {
    backend_state: string
    logged_in: boolean
    needs_approval: boolean
    online: boolean
    version?: string | null
    node_name?: string | null
    dns_name?: string | null
    ips?: string[]
    advertised_routes?: string[]
    approved_routes?: string[]
    exit_node?: { advertised: boolean; approved: boolean }
    accept_routes?: boolean
    key_expiry?: string | null
  }
  update: null | {
    app_id: string
    // null until the image was checked once.
    available: boolean | null
    installed_version?: string | null
    latest_version?: string | null
    checked_at?: string | null
    error?: string | null
  }
}

// Translation key, under securityPage.secureGateway, of a refused OCI
// gateway request, by its code.
const OCI_ERROR_KEYS: Record<string, string> = {
  invalid_input: "oci.errors.invalidInput",
  not_a_gateway: "oci.errors.notAGateway",
  not_running: "oci.errors.notRunning",
  busy: "oci.errors.busy",
  already_logged_in: "oci.errors.alreadyLoggedIn",
  not_logged_in: "oci.errors.notLoggedIn",
  tailscale_login_failed: "oci.errors.loginFailed",
  tailscale_not_connected: "oci.errors.notConnected",
  tailscale_not_answering: "oci.errors.notAnswering",
  login_once: "oci.errors.loginOnce",
  no_settings: "oci.errors.noSettings",
  apply_failed: "oci.errors.applyFailed",
}

// Translation key, under securityPage.secureGateway, of a drifted setting.
const DRIFT_FIELD_KEYS: Record<string, string> = {
  hostname: "oci.driftFields.hostname",
  routes: "oci.driftFields.advertiseRoutes",
  exit_node: "oci.driftFields.exitNode",
  accept_routes: "oci.driftFields.acceptRoutes",
}

export function ociErrorKey(code: unknown): string | null {
  return typeof code === "string" && Object.prototype.hasOwnProperty.call(OCI_ERROR_KEYS, code)
    ? OCI_ERROR_KEYS[code]
    : null
}

// Tailscale API access tokens also start with tskey- but cannot log a node in.
export function isTailscaleApiToken(key: string): boolean {
  return key.trim().startsWith("tskey-api-")
}

interface Props {
  gateway: OciGatewayInfo
  // Reads the gateway again; `force` also checks for an image update.
  onReload: (force?: boolean) => Promise<unknown>
  // Opens the setup wizard to log Tailscale in on this container.
  onConnect: (vmid: number) => void
  formatLastChecked: (iso?: string) => string
  // Why the last login from the wizard did not finish there.
  notice?: string
  onClearNotice?: () => void
}

type ManageAction = "update" | "remove"

export function SecureGatewayOciCard({ gateway, onReload, onConnect, formatLastChecked, notice, onClearNotice }: Props) {
  const { capabilities } = useAccess()
  const t = useT()
  const sg = (key: string, params?: Record<string, string | number>) => t(`securityPage.secureGateway.${key}`, params)

  const [busy, setBusy] = useState<string | null>(null)
  const [actionError, setActionError] = useState("")
  const [checking, setChecking] = useState(false)
  const [manage, setManage] = useState<ManageAction | null>(null)
  const manageExitRef = useRef<number | undefined>(undefined)
  useEffect(() => { manageExitRef.current = undefined }, [manage])

  const [showAuthKey, setShowAuthKey] = useState(false)
  const [newAuthKey, setNewAuthKey] = useState("")
  const [authKeyLoading, setAuthKeyLoading] = useState(false)
  const [authKeyError, setAuthKeyError] = useState("")
  const [authKeyNotice, setAuthKeyNotice] = useState("")

  const { vmid, tailscale: ts, update } = gateway
  const isRunning = gateway.state === "running"
  const isStopped = gateway.state === "stopped"
  const loggedIn = !!ts?.logged_in
  // The official gateway logs in once: its key is not changed while it is logged in.
  const isOfficial = gateway.variant === "official"
  const tsStopped = isRunning && loggedIn && !!gateway.stopped
  const driftFields = isRunning && loggedIn && !tsStopped ? gateway.settings_drift?.fields || [] : []
  const kindBadge = gateway.variant === "official" ? sg("kind.badgeOciOfficial")
    : gateway.variant === "catalog" ? sg("kind.badgeOciCatalog")
    : sg("kind.badgeOci")

  const tsState = !ts ? null
    : !ts.logged_in ? "notLoggedIn"
    : gateway.stopped ? "stopped"
    : ts.needs_approval ? "needsApproval"
    : ts.online ? "connected"
    : "offline"

  const badge = isRunning && tsState === "connected"
    ? { className: "bg-green-500/10 text-green-500", icon: <Wifi className="h-3 w-3" />, label: sg("oci.state.connected") }
    : isRunning && (tsState === "needsApproval" || tsState === "notLoggedIn" || tsState === "stopped")
      ? { className: "bg-yellow-500/10 text-yellow-500", icon: <Clock className="h-3 w-3" />, label: sg(`oci.state.${tsState}`) }
      : isRunning
        ? { className: "bg-red-500/10 text-red-500", icon: <XCircle className="h-3 w-3" />, label: sg("oci.state.offline") }
        : isStopped
          ? { className: "bg-yellow-500/10 text-yellow-500", icon: <Square className="h-3 w-3" />, label: sg("status.stopped") }
          : { className: "bg-red-500/10 text-red-500", icon: <XCircle className="h-3 w-3" />, label: sg("status.error") }

  const version = ts?.version ? ts.version.split("-")[0] : ""
  const approved = new Set(ts?.approved_routes || [])
  const routes = ts?.advertised_routes || []
  const shortVersion = (value?: string | null) => value && !value.startsWith("sha256:") ? value : ""

  const control = async (action: "start" | "stop" | "reboot") => {
    if (busy) return
    setBusy(action)
    setActionError("")
    try {
      const accepted = await fetchApi<{ task: string }>(`/api/vms/${vmid}/control`, {
        method: "POST",
        body: JSON.stringify({ action }),
      })
      await waitForVmControlTask(vmid, action, accepted.task)
    } catch (err) {
      const message = err instanceof Error ? err.message : ""
      setActionError(message === "controlNotConfirmed" || !message ? t("vmLxc.errors.controlNotConfirmed") : message)
    } finally {
      await onReload()
      setBusy(null)
    }
  }

  // Brings a stopped Tailscale up, or puts the saved settings back.
  const applySettings = async () => {
    if (busy) return
    setBusy("apply")
    setActionError("")
    try {
      const result = await fetchApi<any>(`/api/oci/oci-gateway/${vmid}/apply-settings`, { method: "POST" })
      if (!result?.success) setActionError(failureText(result, sg("oci.errors.applyFailed")))
      else onClearNotice?.()
    } catch (err: any) {
      setActionError(failureText(err?.body, err?.message || sg("oci.errors.applyFailed")))
    } finally {
      await onReload()
      setBusy(null)
    }
  }

  const checkNow = async () => {
    if (checking) return
    setChecking(true)
    try {
      await onReload(true)
    } finally {
      setChecking(false)
    }
  }

  const failureText = (body: any, fallback: string) => {
    const key = ociErrorKey(body?.code)
    return key ? sg(key, { vmid }) : body?.message || fallback
  }

  const handleUpdateAuthKey = async () => {
    if (!newAuthKey.trim()) {
      setAuthKeyError(sg("errors.authKeyRequired"))
      return
    }
    if (isTailscaleApiToken(newAuthKey)) {
      setAuthKeyError(sg("oci.errors.apiTokenNotAuthKey"))
      return
    }
    if (authKeyLoading) return
    setAuthKeyLoading(true)
    setAuthKeyError("")
    try {
      const result = await fetchApi<any>(`/api/oci/oci-gateway/${vmid}/update-auth-key`, {
        method: "POST",
        body: JSON.stringify({ auth_key: newAuthKey.trim() }),
      })
      if (!result?.success) {
        setAuthKeyError(failureText(result, sg("errors.updateAuthKeyFailed")))
        return
      }
      setShowAuthKey(false)
      setNewAuthKey("")
      setAuthKeyNotice(result.needs_approval ? sg("authKey.needsApproval") : "")
      onClearNotice?.()
      await onReload()
    } catch (err: any) {
      setAuthKeyError(failureText(err?.body, err?.message || sg("errors.updateAuthKeyFailed")))
      // The node may have logged out meanwhile: the card then offers Connect.
      if (err?.body?.code === "not_logged_in" || err?.body?.code === "login_once") void onReload()
    } finally {
      setAuthKeyLoading(false)
    }
  }

  return (
    <>
      <Card className="border-border bg-card">
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <ShieldCheck className="h-5 w-5 text-cyan-500" />
              <CardTitle className="text-base">{sg("title")}</CardTitle>
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-cyan-500/10 text-cyan-400 font-medium">
                {kindBadge}
              </span>
            </div>
            <div className={`flex items-center gap-1.5 px-2 py-1 rounded-full text-xs font-medium shrink-0 ${badge.className}`}>
              {badge.icon}
              {badge.label}
            </div>
          </div>
          <CardDescription>{sg("oci.description")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="space-y-1 text-xs text-muted-foreground">
            <div>
              {sg("oci.container")}: <span className="font-mono">CT {vmid}</span>
              {gateway.hostname ? <> · <span className="font-mono">{gateway.hostname}</span></> : null}
            </div>
            {version && (
              <div>{sg("oci.version")}: <span className="font-mono">{version}</span></div>
            )}
            {isRunning && !ts && (
              <div className="text-yellow-500">{sg("oci.noTailscale")}</div>
            )}
          </div>

          {loggedIn && (routes.length > 0 || ts?.exit_node?.advertised) && (
            <div className="space-y-1.5 text-xs">
              {routes.length > 0 && (
                <div className="flex items-start gap-1.5">
                  <Network className="h-3.5 w-3.5 text-cyan-500 flex-shrink-0 mt-0.5" />
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <span className="text-muted-foreground">{sg("oci.routesAdvertised")}:</span>
                    {routes.map((route) => (
                      <span key={route} className="font-mono">
                        {route}{" "}
                        <span className={approved.has(route) ? "text-green-500" : "text-yellow-500"}>
                          ({approved.has(route) ? sg("oci.routeApproved") : sg("oci.routeInactive")})
                        </span>
                      </span>
                    ))}
                  </div>
                </div>
              )}
              {ts?.exit_node?.advertised && (
                <div className="flex items-center gap-1.5">
                  <Globe className="h-3.5 w-3.5 text-cyan-500 flex-shrink-0" />
                  <span className="text-muted-foreground">{sg("oci.exitNode")}:</span>
                  <span className={ts.exit_node.approved ? "text-green-500" : "text-yellow-500"}>
                    {ts.exit_node.approved ? sg("oci.routeApproved") : sg("oci.routePending")}
                  </span>
                </div>
              )}
            </div>
          )}

          {!gateway.onboot && (
            <div className="text-xs text-yellow-500 flex items-start gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
              {sg("oci.notOnboot")}
            </div>
          )}

          {tsStopped && (
            <div className="text-xs text-yellow-500 flex items-start gap-1.5">
              <PauseCircle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
              {sg("oci.stoppedNote")}
            </div>
          )}

          {driftFields.length > 0 && (
            <div className="text-xs text-yellow-500 flex items-start gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
              {sg("oci.settingsDrift", {
                fields: driftFields.map((f) => DRIFT_FIELD_KEYS[f] ? sg(DRIFT_FIELD_KEYS[f]) : f).join(", "),
              })}
            </div>
          )}

          {notice && (
            <div className="text-xs text-yellow-500 flex items-start gap-1.5">
              <AlertTriangle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
              {notice}
            </div>
          )}

          {actionError && (
            <div className="text-xs text-red-400 flex items-start gap-1.5">
              <XCircle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
              {actionError}
            </div>
          )}

          {authKeyNotice && (
            <div className="text-xs text-cyan-400 flex items-start gap-1.5">
              <Info className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
              {authKeyNotice}
            </div>
          )}

          <div className="flex flex-wrap gap-2">
            {isRunning && !loggedIn && capabilities.admin && (<Button
              size="sm"
              onClick={() => onConnect(vmid)}
              disabled={busy !== null}
              className="bg-cyan-600 hover:bg-cyan-700"
            >
              <Wifi className="h-4 w-4 mr-1" />
              {sg("oci.connect")}
            </Button>)}
            {tsStopped && capabilities.admin && (<Button
              size="sm"
              onClick={applySettings}
              disabled={busy !== null}
              className="bg-cyan-600 hover:bg-cyan-700"
            >
              {busy === "apply" ? <Loader2 className="h-4 w-4 animate-spin mr-1" /> : <Play className="h-4 w-4 mr-1" />}
              {sg("oci.bringUp")}
            </Button>)}
            {driftFields.length > 0 && capabilities.admin && (<Button
              size="sm"
              onClick={applySettings}
              disabled={busy !== null}
              className="bg-cyan-600 hover:bg-cyan-700"
            >
              {busy === "apply" ? <Loader2 className="h-4 w-4 animate-spin mr-1" /> : <Settings2 className="h-4 w-4 mr-1" />}
              {sg("oci.reapplySettings")}
            </Button>)}
            {isStopped && capabilities.guests && (<Button
              size="sm"
              onClick={() => control("start")}
              disabled={busy !== null}
              className="bg-green-600 hover:bg-green-700"
            >
              {busy === "start" ? <Loader2 className="h-4 w-4 animate-spin mr-1" /> : <Play className="h-4 w-4 mr-1" />}
              {sg("actions.start")}
            </Button>)}
            {isRunning && capabilities.guests && (
              <>
                <Button size="sm" variant="outline" onClick={() => control("stop")} disabled={busy !== null}>
                  {busy === "stop" ? <Loader2 className="h-4 w-4 animate-spin mr-1" /> : <Square className="h-4 w-4 mr-1" />}
                  {sg("actions.stop")}
                </Button>
                <Button size="sm" variant="outline" onClick={() => control("reboot")} disabled={busy !== null}>
                  {busy === "reboot" ? <Loader2 className="h-4 w-4 animate-spin mr-1" /> : <RotateCw className="h-4 w-4 mr-1" />}
                  {sg("actions.restart")}
                </Button>
              </>
            )}
            <Button size="sm" variant="outline" onClick={checkNow} disabled={checking || busy !== null}>
              <RefreshCw className={`h-4 w-4 mr-1 ${checking ? "animate-spin" : ""}`} />
              {checking ? sg("oci.checking") : sg("oci.checkNow")}
            </Button>
            {capabilities.admin && (<Button
              size="sm"
              variant="outline"
              className="text-red-500 hover:text-red-400 hover:bg-red-500/10"
              onClick={() => setManage("remove")}
              disabled={busy !== null}
            >
              <Trash2 className="h-4 w-4 mr-1" />
              {sg("actions.remove")}
            </Button>)}
          </div>

          {/* Image updates come from the OCI manager, as for any OCI app. */}
          {(gateway.updates_blocked || update) && (
            <div className="pt-2 border-t border-border space-y-2">
              {gateway.updates_blocked ? (
                <div className="text-xs text-yellow-500 flex items-start gap-1.5">
                  <AlertTriangle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                  {sg("oci.updatesBlocked")}
                </div>
              ) : update?.error ? (
                <div className="text-xs text-muted-foreground">
                  {sg("updates.lastChecked")}: {formatLastChecked(update.checked_at || undefined)} ·{" "}
                  <span className="text-red-400">{update.error}</span>
                </div>
              ) : update?.available ? (
                <>
                  <div className="text-xs text-muted-foreground">
                    {sg("updates.lastChecked")}: {formatLastChecked(update.checked_at || undefined)} ·{" "}
                    <span className="text-purple-400 font-medium">
                      {sg("oci.updateAvailable")}
                      {shortVersion(update.latest_version) ? ` (${shortVersion(update.latest_version)})` : ""}
                    </span>
                  </div>
                  {capabilities.update && (<Button
                    size="sm"
                    onClick={() => setManage("update")}
                    disabled={busy !== null}
                    className="bg-purple-600/15 hover:bg-purple-600/25 border border-purple-500/40 text-purple-300 hover:text-purple-200"
                  >
                    <ArrowUpCircle className="h-4 w-4 mr-1.5" />
                    {sg("oci.update")}
                  </Button>)}
                </>
              ) : update?.available === false ? (
                <div className="text-xs text-muted-foreground">
                  {sg("updates.lastChecked")}: {formatLastChecked(update.checked_at || undefined)}
                  {" · "}
                  <span className="text-green-500/80">{sg("updates.noneAvailable")}</span>
                </div>
              ) : update ? (
                <div className="text-xs text-muted-foreground">
                  {update.checked_at
                    ? `${sg("updates.lastChecked")}: ${formatLastChecked(update.checked_at)}`
                    : sg("oci.notChecked")}
                </div>
              ) : null}
            </div>
          )}

          <div className="pt-2 border-t border-border flex items-center justify-between gap-2">
            {isOfficial ? (
              <span className="text-xs text-muted-foreground flex items-start gap-1.5">
                <Info className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                {sg("oci.officialLoginNote")}
              </span>
            ) : isRunning && loggedIn && capabilities.admin ? (<Button
              size="sm"
              variant="ghost"
              onClick={() => setShowAuthKey(true)}
              disabled={busy !== null}
              className="text-xs h-7 px-2"
            >
              <Key className="h-3 w-3 mr-1" />
              {sg("authKey.update")}
            </Button>) : <span />}
            <a
              href="https://login.tailscale.com/admin/machines"
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-cyan-500 hover:text-cyan-400 inline-flex items-center gap-1 shrink-0"
            >
              {sg("tailscale.openAdmin")} <ExternalLink className="h-3 w-3" />
            </a>
          </div>
        </CardContent>
      </Card>

      <Dialog open={showAuthKey && !isOfficial} onOpenChange={(open) => {
        setShowAuthKey(open)
        if (!open) {
          setNewAuthKey("")
          setAuthKeyError("")
        }
      }}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Key className="h-5 w-5 text-cyan-500" />
              {sg("authKey.update")}
            </DialogTitle>
            <DialogDescription>{sg("authKey.description")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-2">
              <label className="text-sm font-medium">{sg("authKey.newKey")}</label>
              <Input
                type="password"
                value={newAuthKey}
                onChange={(e) => setNewAuthKey(e.target.value)}
                placeholder="tskey-auth-..."
                className="font-mono text-sm"
              />
              <p className="text-xs text-muted-foreground">
                {sg("authKey.generateAt")}{" "}
                <a
                  href="https://login.tailscale.com/admin/settings/keys"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-cyan-500 hover:text-cyan-400 underline"
                >
                  {sg("authKey.adminKeys")}
                </a>
              </p>
            </div>
            {authKeyError && (
              <div className="bg-red-500/10 border border-red-500/20 rounded-lg p-3">
                <p className="text-xs text-red-500">{authKeyError}</p>
              </div>
            )}
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setShowAuthKey(false)}>
              {t("actions.cancel")}
            </Button>
            <Button
              onClick={handleUpdateAuthKey}
              disabled={authKeyLoading || !newAuthKey.trim()}
              className="bg-cyan-600 hover:bg-cyan-700"
            >
              {authKeyLoading ? <Loader2 className="h-4 w-4 animate-spin mr-2" /> : <Key className="h-4 w-4 mr-2" />}
              {sg("authKey.updateKey")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      {/* Update or remove: the same OCI manager flow as the VM/LXC page. */}
      {manage && (
        <ScriptTerminalModal
          open
          onClose={() => {
            const action = manage
            setManage(null)
            if (!shouldRefreshOciAfterCompletion(manageExitRef.current)) return
            if (action === "remove") {
              void onReload()
              return
            }
            fetchApi(`/api/vms/${vmid}/apps/check`, { method: "POST" })
              .catch(() => undefined)
              .finally(() => { void onReload() })
          }}
          scriptPath="/usr/local/share/proxmenux/scripts/oci/manage_instance.sh"
          scriptName="oci_manage_instance"
          cancelledExitCode={OCI_CANCELLED_EXIT_CODE}
          onComplete={(exitCode) => { manageExitRef.current = exitCode }}
          title={manage === "update"
            ? sg(isOfficial ? "oci.updateTerminalTitle" : "oci.updateAppTerminalTitle")
            : sg(isOfficial ? "oci.removeTerminalTitle" : "oci.removeAppTerminalTitle")}
          description={isOfficial ? sg("oci.manageTerminalDescription") : sg("oci.manageAppTerminalDescription", { vmid })}
          params={{ VMID: String(vmid), ACTION: manage, KEEP_BACKUP: "" }}
        />
      )}
    </>
  )
}
