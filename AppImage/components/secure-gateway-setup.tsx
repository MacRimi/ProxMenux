"use client"

import { Fragment, useState, useEffect, useRef } from "react"
import { Button } from "./ui/button"
import { Input } from "./ui/input"
import { Label } from "./ui/label"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card"
import { Checkbox } from "./ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog"
import {
  ShieldCheck, Globe, ExternalLink, Loader2, CheckCircle, XCircle,
  Play, Square, RotateCw, Trash2, FileText, ChevronRight, ChevronDown,
  AlertTriangle, Info, Network, Eye, EyeOff, Settings, Wifi, Key,
  ArrowUpCircle,
} from "lucide-react"
import { fetchApi } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { useAccess } from "../lib/access"
import { ScriptTerminalModal } from "./script-terminal-modal"
import { SecureGatewayOciCard, isTailscaleApiToken, ociErrorKey, type OciGatewayInfo } from "./secure-gateway-oci-card"

const CATALOG_RUN_SCRIPT = "/usr/local/share/proxmenux/scripts/catalog/run_item.sh"

// The settings an OCI gateway is logged in with, kept while its installer runs.
interface OciConnectConfig {
  auth_key: string
  hostname: string
  advertise_routes: string[]
  exit_node: boolean
  accept_routes: boolean
  access_mode?: string
}

type OciConnectFailure = { ok: false; error: string; vmid: number | null; code?: string }
type OciConnectResult =
  | { ok: true; needsApproval: boolean; config: OciConnectConfig }
  | OciConnectFailure

// Refusals the wizard can retry with other settings or a bit later.
const OCI_RETRY_CODES = new Set(["invalid_input", "not_running", "busy", "tailscale_login_failed", "tailscale_not_answering"])
// The same rules as the backend applies to a login.
const OCI_AUTH_KEY_RE = /^tskey-\S+$/
const OCI_AUTH_KEY_MAX = 512
const OCI_HOSTNAME_RE = /^[a-zA-Z0-9-]{1,63}$/

const ipv4ToInt = (ip: string): number | null => {
  const parts = ip.split(".")
  if (parts.length !== 4) return null
  let value = 0
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part) || Number(part) > 255) return null
    value = value * 256 + Number(part)
  }
  return value
}

// Whether an advertised IPv4 route, such as 192.168.0.0/24, reaches the address.
const routeContains = (route: string, ip: string): boolean => {
  const [network, bits = "32"] = route.split("/")
  const prefix = Number(bits)
  const net = ipv4ToInt(network)
  const addr = ipv4ToInt(ip)
  if (net === null || addr === null || !Number.isInteger(prefix) || prefix < 0 || prefix > 32) return false
  const size = 2 ** (32 - prefix)
  return Math.floor(net / size) === Math.floor(addr / size)
}

interface NetworkInfo {
  interface: string
  type?: string
  address?: string
  ip?: string
  subnet: string
  prefixlen?: number
  recommended?: boolean
}

interface StorageInfo {
  name: string
  type: string
  total: number
  used: number
  avail: number
  active: boolean
  enabled: boolean
  recommended: boolean
}

interface AppStatus {
  state: "not_installed" | "running" | "stopped" | "error"
  health: string
  uptime_seconds: number
  last_check: string
  // The entry's container is gone or is another guest.
  stale?: boolean
  // Only the hostname or the settings of the container match the gateway.
  unverified?: boolean
  code?: string
  vmid?: number
  hostname?: string
  message?: string
}

interface ConfigSchema {
  [key: string]: {
    type: string
    label: string
    description: string
    placeholder?: string
    default?: any
    required?: boolean
    sensitive?: boolean
    env_var?: string
    help_url?: string
    help_text?: string
    options?: Array<{ value: string; label: string; description?: string }>
    depends_on?: { field: string; values: string[] }
    flag?: string
    warning?: string
    validation?: { pattern?: string; max_length?: number; message?: string }
  }
}

interface WizardStep {
  id: string
  title: string
  description: string
  fields?: string[]
}

export function SecureGatewaySetup() {
  const { capabilities } = useAccess()
  const t = useT()
  const sg = (key: string, params?: Record<string, string | number>) => t(`securityPage.secureGateway.${key}`, params)
  const maybeSg = (key: string, fallback?: string) => {
    const fullKey = `securityPage.secureGateway.${key}`
    const value = t(fullKey)
    return value === fullKey ? fallback || "" : value
  }
  const fieldText = (fieldName: string, part: string, fallback?: string) =>
    maybeSg(`schema.${fieldName}.${part}`, fallback)
  const optionText = (fieldName: string, value: string, part: string, fallback?: string) =>
    maybeSg(`schema.${fieldName}.options.${value}.${part}`, fallback)
  const stepText = (step: WizardStep, part: "title" | "description") =>
    maybeSg(`steps.${step.id}.${part}`, step[part])
  // Text of a failed or refused gateway operation, translated by its code.
  const failureText = (body: any, fallback: string) => {
    const params = {
      detail: String(body?.detail ?? ""),
      vmid: String(body?.vmid ?? ""),
      hostname: String(body?.hostname ?? ""),
    }
    const removable: Record<string, string> = {
      package_install_failed: "packageInstallFailed",
      tailscale_login_failed: "tailscaleLoginFailed",
      tailscale_not_connected: "tailscaleNotConnected",
      start_failed: "startFailed",
      lxc_config_failed: "lxcConfigFailed",
    }
    const identity: Record<string, string> = {
      identity_gone: "identityGone",
      identity_other: "identityOther",
      identity_unverified: "identityUnverified",
    }
    if (body?.code && removable[body.code]) {
      return sg(`errors.${removable[body.code]}${body.removed ? "" : "Kept"}`, params)
    }
    if (body?.code && identity[body.code]) return sg(`errors.${identity[body.code]}`, params)
    return body?.message || fallback
  }

  // State
  const [loading, setLoading] = useState(true)
  const [runtimeAvailable, setRuntimeAvailable] = useState(false)
  // Surface initial-data load failures. Wizard rendering depends on
  // wizardSteps being populated; if loadInitialData throws, we previously
  // ended up with `loading=false` and an empty wizard, which read as a
  // broken UI. Keep the error message so we can show a retry button.
  const [loadError, setLoadError] = useState<string | null>(null)
  const [appStatus, setAppStatus] = useState<AppStatus>({ state: "not_installed", health: "unknown", uptime_seconds: 0, last_check: "" })
  const [configSchema, setConfigSchema] = useState<ConfigSchema | null>(null)
  const [wizardSteps, setWizardSteps] = useState<WizardStep[]>([])
  const [networks, setNetworks] = useState<NetworkInfo[]>([])
  const [storages, setStorages] = useState<StorageInfo[]>([])
  
  // Wizard state
  const [showWizard, setShowWizard] = useState(false)
  const [currentStep, setCurrentStep] = useState(0)
  const [config, setConfig] = useState<Record<string, any>>({})
  const [deploying, setDeploying] = useState(false)
  const [deployProgress, setDeployProgress] = useState("")
  const [deployError, setDeployError] = useState("")
  
  // Installed state
  const [actionLoading, setActionLoading] = useState<string | null>(null)
  const [actionError, setActionError] = useState("")
  const [showLogs, setShowLogs] = useState(false)
  const [logs, setLogs] = useState("")
  const [logsLoading, setLogsLoading] = useState(false)
  const [showRemoveConfirm, setShowRemoveConfirm] = useState(false)
  const [showAuthKey, setShowAuthKey] = useState(false)
  
  // Post-deploy confirmation
  const [showPostDeployInfo, setShowPostDeployInfo] = useState(false)
  const [deployedConfig, setDeployedConfig] = useState<Record<string, any>>({})
  // The tailnet asks its admin to approve new devices.
  const [deviceApproval, setDeviceApproval] = useState(false)
  
  // Host IP for "Host Only" mode
  const [hostIp, setHostIp] = useState("")
  
  // Update Auth Key
  const [showUpdateAuthKey, setShowUpdateAuthKey] = useState(false)
  const [newAuthKey, setNewAuthKey] = useState("")
  const [updateAuthKeyLoading, setUpdateAuthKeyLoading] = useState(false)
  const [updateAuthKeyError, setUpdateAuthKeyError] = useState("")
  const [authKeyNotice, setAuthKeyNotice] = useState("")

  // Sprint 14.6: Tailscale / Alpine package update flow.
  //   `updateInfo`: result of GET /api/oci/installed/<id>/update-check.
  //                 `null` until the first probe lands.
  //   `updateApplying`: true while POST /update is running. Long op
  //                     (apk upgrade can take 1-3 min on slow links).
  //   `updateError` / `updateResultMsg`: surfaced as a small banner
  //                 so the user gets explicit feedback.
  const [updateInfo, setUpdateInfo] = useState<{
    available: boolean
    current_version?: string | null
    latest_version?: string | null
    packages?: Array<{ name: string; current: string; latest: string }>
    last_checked_iso?: string
    error?: string | null
  } | null>(null)
  const [updateApplying, setUpdateApplying] = useState(false)
  const [updateError, setUpdateError] = useState<string | null>(null)
  const [updateResultMsg, setUpdateResultMsg] = useState<string | null>(null)
  
  // Password visibility
  const [visiblePasswords, setVisiblePasswords] = useState<Set<string>>(new Set())

  // OCI gateways: the official gateway and the Tailscale app of the catalog.
  const [installKind, setInstallKind] = useState<"lxc" | "oci">("lxc")
  const [ociAvailable, setOciAvailable] = useState<boolean | null>(null)
  const [ociGateways, setOciGateways] = useState<OciGatewayInfo[]>([])
  const [ociAdvanced, setOciAdvanced] = useState(false)
  const [ociInstallOpen, setOciInstallOpen] = useState(false)
  const [ociResult, setOciResult] = useState<OciConnectResult | null>(null)
  // The wizard logs in an OCI gateway that is already installed.
  const [connectVmid, setConnectVmid] = useState<number | null>(null)
  // Why the last OCI login ended without the wizard, shown on its card.
  const [ociNotice, setOciNotice] = useState<{ vmid: number; text: string } | null>(null)
  const ociPendingRef = useRef<OciConnectConfig | null>(null)
  const ociExitRef = useRef<number | undefined>(undefined)
  const ociConnectingRef = useRef(false)
  // The wizard settings before Connect pre-filled those of the container.
  const settingsBeforeConnectRef = useRef<Record<string, any> | null>(null)

  useEffect(() => {
    loadInitialData()
  }, [])

  // Show the result of an OCI install once its terminal is closed.
  useEffect(() => {
    if (ociInstallOpen || !ociResult) return
    setOciResult(null)
    if (ociResult.ok) {
      finishConnected(ociResult.config, ociResult.needsApproval)
    } else {
      handleOciFailure(ociResult)
    }
  }, [ociInstallOpen, ociResult])

  // The gateway was updated from the Updates tab of its container: read the
  // update state and the status again so this card agrees with it.
  useEffect(() => {
    const refresh = (event: Event) => {
      const detail = (event as CustomEvent).detail || {}
      if (detail.appId !== "secure-gateway" || detail.source === "card") return
      void loadUpdateInfo(true)
      void loadStatus()
    }
    window.addEventListener("proxmenuxManagedAppUpdated", refresh)
    return () => window.removeEventListener("proxmenuxManagedAppUpdated", refresh)
  }, [])

  const loadInitialData = async () => {
    setLoading(true)
    setLoadError(null)
    try {
      // Secure Gateway uses standard LXC, not OCI containers
      // So we don't require PVE 9.1+ - it works on any Proxmox version
      setRuntimeAvailable(true)
      // The OCI probe runs on its own: the OCI option stays off until it answers.
      void loadOciGateway()
      
      // The definition, the status, the networks and the storages do not
      // depend on each other: ask for them at once and apply them in order.
      const [catalogRes, , networksRes, storagesRes] = await Promise.all([
        fetchApi<any>("/api/oci/catalog/secure-gateway"),
        loadStatus(),
        fetchApi<any>("/api/oci/networks"),
        fetchApi<any>("/api/oci/storages"),
      ])

      if (catalogRes.success && catalogRes.app) {
        setConfigSchema(catalogRes.app.config_schema || {})
        setWizardSteps(catalogRes.app.ui?.wizard_steps || [])
        
        // Set defaults
        const defaults: Record<string, any> = {}
        for (const [key, field] of Object.entries(catalogRes.app.config_schema || {})) {
          if (field.default !== undefined) {
            defaults[key] = field.default
          }
        }
        setConfig(defaults)
      }

      if (networksRes.success) {
        setNetworks(networksRes.networks || [])
        // Get host IP for "Host Only" mode
        const primaryNetwork = networksRes.networks?.find((n: NetworkInfo) => n.recommended) || networksRes.networks?.[0]
        // Backend returns "ip" field with the host IP address
        const hostIpValue = primaryNetwork?.ip || primaryNetwork?.address
        if (hostIpValue) {
          // Remove CIDR notation if present (e.g., "192.168.0.55/24" -> "192.168.0.55")
          const ip = hostIpValue.split("/")[0]
          setHostIp(ip)
        }
      }

      if (storagesRes.success && storagesRes.storages?.length > 0) {
        setStorages(storagesRes.storages)
        // Set default storage (first recommended one)
        const recommended = storagesRes.storages.find((s: StorageInfo) => s.recommended) || storagesRes.storages[0]
        if (recommended) {
          setConfig(prev => ({ ...prev, storage: recommended.name }))
        }
      }
    } catch (err) {
      console.error("Failed to load data:", err)
      setLoadError(err instanceof Error ? err.message : sg("errors.loadWizardFailed"))
    } finally {
      setLoading(false)
    }
  }

  const loadStatus = async () => {
    try {
      const statusRes = await fetchApi("/api/oci/status/secure-gateway")
      if (statusRes.success) {
        setAppStatus(statusRes.status)
        // Once we know the gateway is installed, kick off the update
        // probe in the background. It hits the 24h-cached endpoint, so
        // repeating this on every status reload is essentially free.
        if (statusRes.status?.state && statusRes.status.state !== "not_installed") {
          loadUpdateInfo()
        }
      }
    } catch (err) {
      // Not installed is ok
    }
  }

  // The Tailscale OCI gateways of this node. A Monitor without the route
  // leaves the OCI option off.
  const loadOciGateway = async (force = false): Promise<OciGatewayInfo[] | null> => {
    try {
      const res = await fetchApi<any>(`/api/oci/oci-gateway${force ? "?force=1" : ""}`)
      if (!res?.success) return null
      const list: OciGatewayInfo[] = Array.isArray(res.gateways)
        ? res.gateways
        : res.gateway ? [res.gateway] : []
      setOciAvailable(!!res.available)
      setOciGateways(list)
      return list
    } catch {
      setOciAvailable((prev) => prev ?? false)
      return null
    }
  }

  // The routes the gateway advertises, from the access mode.
  const buildRoutes = (cfg: Record<string, any>): string[] | undefined => {
    if (cfg.access_mode === "host_only" && hostIp) return [`${hostIp}/32`]
    if (cfg.access_mode === "proxmox_network" && !cfg.advertise_routes?.length) {
      const recommendedNetwork = networks.find((n) => n.recommended) || networks[0]
      if (recommendedNetwork) return [recommendedNetwork.subnet]
    }
    // For "custom", the user has already selected networks manually
    return cfg.advertise_routes
  }

  const defaultHostname = () => String(configSchema?.hostname?.default || "proxmox-gateway")

  // Connect is over: the wizard gets back the settings it had.
  const restoreWizardSettings = () => {
    const saved = settingsBeforeConnectRef.current
    if (!saved) return
    settingsBeforeConnectRef.current = null
    setConfig((prev) => ({ ...prev, ...saved }))
  }

  // The access scope and options of the last successful connect, with the
  // routes mapped back to the scope that produces them.
  const savedConnectSettings = (saved: NonNullable<OciGatewayInfo["saved_settings"]>) => {
    const routes = Array.isArray(saved.advertise_routes) ? saved.advertise_routes : []
    const recommended = (networks.find((n) => n.recommended) || networks[0])?.subnet
    let access_mode = "custom"
    if (routes.length === 1 && hostIp && routes[0] === `${hostIp}/32`) access_mode = "host_only"
    else if (routes.length === 1 && recommended && routes[0] === recommended) access_mode = "proxmox_network"
    return {
      access_mode,
      advertise_routes: access_mode === "host_only" ? [] : [...routes],
      exit_node: !!saved.exit_node,
      accept_routes: !!saved.accept_routes,
    }
  }

  const ociConnectConfig = (): OciConnectConfig => ({
    auth_key: String(config.auth_key || "").trim(),
    hostname: String(config.hostname || defaultHostname()),
    advertise_routes: buildRoutes(config) || [],
    exit_node: !!config.exit_node,
    accept_routes: !!config.accept_routes,
    access_mode: config.access_mode,
  })

  // Text of a refused or failed OCI login, translated by its code.
  const ociFailureText = (body: any, fallback: string, vmid: number) => {
    const key = ociErrorKey(body?.code)
    if (key) return sg(key, { vmid })
    return body?.message || fallback
  }

  // Why the login settings would be refused, or "".
  const ociConfigError = (cfg: OciConnectConfig) => {
    if (!cfg.auth_key) return sg("errors.authKeyRequired")
    if (isTailscaleApiToken(cfg.auth_key)) return sg("oci.errors.apiTokenNotAuthKey")
    if (!OCI_AUTH_KEY_RE.test(cfg.auth_key) || cfg.auth_key.length > OCI_AUTH_KEY_MAX) return sg("oci.errors.invalidAuthKey")
    if (!OCI_HOSTNAME_RE.test(cfg.hostname)) return sg("oci.errors.invalidHostname")
    return ""
  }

  // Why the auth step cannot be left, or "". The LXC kind only refuses API tokens.
  const authStepError = () => {
    if (isOciInstall || connectVmid !== null) return ociConfigError(ociConnectConfig())
    if (isTailscaleApiToken(String(config.auth_key || ""))) return sg("oci.errors.apiTokenNotAuthKey")
    return ""
  }

  const connectOci = async (vmid: number, cfg: OciConnectConfig): Promise<OciConnectResult> => {
    try {
      const { access_mode: _mode, ...body } = cfg
      const res = await fetchApi<any>(`/api/oci/oci-gateway/${vmid}/connect`, {
        method: "POST",
        body: JSON.stringify(body),
      })
      if (!res?.success) {
        return { ok: false, error: ociFailureText(res, sg("errors.deploymentFailed"), vmid), vmid, code: res?.code }
      }
      if (typeof res.onboot === "boolean") {
        setOciGateways((prev) => prev.map((g) => (g.vmid === vmid ? { ...g, onboot: res.onboot } : g)))
      }
      return { ok: true, needsApproval: !!res.needs_approval, config: { ...cfg, auth_key: "" } }
    } catch (err: any) {
      return {
        ok: false,
        error: ociFailureText(err?.body, err?.message || sg("errors.deploymentFailed"), vmid),
        vmid,
        code: err?.body?.code,
      }
    } finally {
      void loadOciGateway()
    }
  }

  // After the installer: find the new official gateway, then log it in.
  // A Tailscale app of the catalog is never taken for it.
  const locateAndConnect = async (cfg: OciConnectConfig): Promise<OciConnectResult> => {
    setDeployProgress(sg("oci.locating"))
    let gateway: OciGatewayInfo | null = null
    for (let attempt = 0; attempt < 5 && !gateway; attempt++) {
      if (attempt) await new Promise((resolve) => setTimeout(resolve, 2000))
      const list = await loadOciGateway()
      gateway = list?.find((g) => g.variant === "official")
        ?? (list?.length === 1 && !list[0].variant ? list[0] : null)
    }
    if (!gateway) return { ok: false, error: sg("oci.notFound"), vmid: null }
    setConnectVmid(gateway.vmid)
    setDeployProgress(sg("oci.connecting"))
    return connectOci(gateway.vmid, cfg)
  }

  // Same closing as an LXC deploy: the key leaves the state and the
  // approval steps are shown.
  const finishConnected = (cfg: OciConnectConfig, needsDeviceApproval: boolean) => {
    setConfig((prev) => ({ ...prev, auth_key: "" }))
    setShowWizard(false)
    setDeploying(false)
    setCurrentStep(0)
    setConnectVmid(null)
    setInstallKind("lxc")
    restoreWizardSettings()
    setDeviceApproval(needsDeviceApproval)
    const needsApproval = cfg.access_mode && cfg.access_mode !== "none"
    if (needsApproval || needsDeviceApproval) {
      setDeployedConfig({ ...cfg, auth_key: "" })
      setShowPostDeployInfo(true)
    }
  }

  // A failed OCI login. The wizard stays only when a retry can work;
  // otherwise the card shows why and offers what applies to the node.
  const handleOciFailure = (result: OciConnectFailure) => {
    setDeploying(false)
    if (result.vmid !== null && !(result.code && OCI_RETRY_CODES.has(result.code))) {
      setShowWizard(false)
      setCurrentStep(0)
      setConnectVmid(null)
      setInstallKind("lxc")
      setDeployError("")
      setConfig((prev) => ({ ...prev, auth_key: "" }))
      restoreWizardSettings()
      setOciNotice({ vmid: result.vmid, text: result.error })
      void loadOciGateway()
      return
    }
    setDeployError(result.error)
    if (result.vmid !== null) setConnectVmid(result.vmid)
    setShowWizard(true)
  }

  const handleOciDeploy = async () => {
    if (deploying) return
    const cfg = ociConnectConfig()
    const configError = ociConfigError(cfg)
    if (configError) {
      setDeployError(configError)
      return
    }
    setDeployError("")
    setOciNotice(null)
    if (connectVmid !== null) {
      setDeploying(true)
      setDeployProgress(sg("oci.connecting"))
      const result = await connectOci(connectVmid, cfg)
      if (result.ok) {
        finishConnected(result.config, result.needsApproval)
      } else {
        handleOciFailure(result)
      }
      return
    }
    ociPendingRef.current = cfg
    ociExitRef.current = undefined
    ociConnectingRef.current = false
    setOciResult(null)
    setDeploying(true)
    setDeployProgress(sg("oci.installing"))
    setShowWizard(false)
    setOciInstallOpen(true)
  }

  const handleOciInstallComplete = (exitCode?: number) => {
    ociExitRef.current = exitCode
    const cfg = ociPendingRef.current
    ociPendingRef.current = null
    if (exitCode !== 0 || !cfg || ociConnectingRef.current) return
    ociConnectingRef.current = true
    void locateAndConnect(cfg).then(setOciResult)
  }

  const handleOciInstallClose = () => {
    // The auth key is not kept once the installer is closed.
    ociPendingRef.current = null
    setConfig((prev) => ({ ...prev, auth_key: "" }))
    setOciInstallOpen(false)
    if (ociExitRef.current === 0 && ociConnectingRef.current) {
      // Still logging in: show the progress until the result arrives.
      if (!ociResult) setShowWizard(true)
      return
    }
    setDeploying(false)
    setDeployError(ociExitRef.current === 130 ? "" : sg("oci.installFailed"))
    setShowWizard(true)
    void loadOciGateway()
  }

  const openConnectWizard = (vmid: number) => {
    const authIndex = wizardSteps.findIndex((s) => s.id === "auth")
    const gateway = ociGateways.find((g) => g.vmid === vmid)
    const saved = gateway?.saved_settings || null
    // The saved hostname, else the container's own, not the one of the LXC gateway.
    const own = String(gateway?.hostname || "").trim()
    const savedHostname = String(saved?.hostname || "").trim()
    const hostname = OCI_HOSTNAME_RE.test(savedHostname) ? savedHostname : OCI_HOSTNAME_RE.test(own) ? own : defaultHostname()
    if (!settingsBeforeConnectRef.current) {
      settingsBeforeConnectRef.current = Object.fromEntries(
        ["hostname", "access_mode", "advertise_routes", "exit_node", "accept_routes"].map((name) => [name, config[name]]),
      )
    }
    setInstallKind("oci")
    setConnectVmid(vmid)
    setConfig((prev) => ({ ...prev, auth_key: "", hostname, ...(saved ? savedConnectSettings(saved) : {}) }))
    setDeployError("")
    setOciNotice(null)
    setCurrentStep(Math.max(0, authIndex))
    setShowWizard(true)
  }

  // Pull the cached update-check from the backend. The server-side
  // cache is 24h, so this is cheap to call on mount. After applying
  // an update we pass `force=true` so the panel doesn't keep
  // rendering the pre-update "available" state from a stale cache
  // entry.
  const loadUpdateInfo = async (force = false) => {
    try {
      const url = force
        ? "/api/oci/installed/secure-gateway/update-check?force=1"
        : "/api/oci/installed/secure-gateway/update-check"
      const res: any = await fetchApi(url)
      if (res?.success) {
        setUpdateInfo({
          available: !!res.available,
          current_version: res.current_version,
          latest_version: res.latest_version,
          packages: res.packages,
          last_checked_iso: res.last_checked_iso,
          error: res.error || null,
        })
      }
    } catch {
      // Silent — the panel just won't show the update line.
    }
  }

  const handleApplyUpdate = async () => {
    setUpdateApplying(true)
    setUpdateError(null)
    setUpdateResultMsg(null)
    try {
      const res: any = await fetchApi("/api/oci/installed/secure-gateway/update", {
        method: "POST",
      })
      if (res?.success) {
        setUpdateResultMsg(res.message || sg("messages.updateApplied"))
        // Re-probe with force=true so the panel flips back to "No
        // updates available" immediately, bypassing the 24h server
        // cache which may still hold the pre-apply "available" entry.
        await loadUpdateInfo(true)
        // Status may briefly show "stopped" if tailscale was restarted —
        // refresh that too so the action buttons render the right state.
        await loadStatus()
        // The Updates tab of the gateway container reads it again.
        window.dispatchEvent(new CustomEvent("proxmenuxManagedAppUpdated", { detail: { appId: "secure-gateway", source: "card" } }))
      } else {
        setUpdateError(res?.message || sg("errors.updateFailed"))
      }
    } catch (err) {
      setUpdateError(err instanceof Error ? err.message : sg("errors.networkUpdateFailed"))
    } finally {
      setUpdateApplying(false)
    }
  }

  const handleDeploy = async () => {
    // Concurrency guard. The button is also `disabled={deploying}`, but
    // a screen reader, a fast double-tap on a high-latency link, or an
    // automated test can fire two clicks before React re-renders the
    // disabled state. The handler-level guard makes it impossible to
    // submit a second deploy while one is still in flight. Audit Tier 6
    // — `secure-gateway-setup.tsx` action buttons sin guard.
    if (deploying) return
    if (isOciInstall || connectVmid !== null) return handleOciDeploy()
    const keyError = authStepError()
    if (keyError) {
      setDeployError(keyError)
      return
    }
    setDeploying(true)
    setDeployError("")
    setDeployProgress(sg("messages.preparingDeployment"))

    try {
      // Validate required fields
      const step = wizardSteps[currentStep]
      if (step?.fields) {
        for (const fieldName of step.fields) {
          const field = configSchema?.[fieldName]
          if (field?.required && !config[fieldName]) {
            setDeployError(sg("errors.fieldRequired", { field: fieldText(fieldName, "label", field.label) }))
            setDeploying(false)
            return
          }
        }
      }

      // Prepare config based on access_mode
      const deployConfig: Record<string, any> = { ...config, advertise_routes: buildRoutes(config) }

      setDeployProgress(sg("messages.creatingLxc"))
      
      const result = await fetchApi<any>("/api/oci/deploy", {
        method: "POST",
        body: JSON.stringify({
          app_id: "secure-gateway",
          config: deployConfig
        })
      })

      if (!result.success) {
        // Make runtime errors more user-friendly
        let errorMsg = result.message || sg("errors.deploymentFailed")
        if (errorMsg.includes("9.1") || errorMsg.includes("OCI") || errorMsg.includes("not supported")) {
          errorMsg = sg("errors.ociRequiresPve")
        }
        setDeployError(errorMsg)
        setDeploying(false)
        return
      }

      setDeployProgress(sg("messages.gatewayDeployed"))
      const needsDeviceApproval = !!result.needs_approval

      // Wipe the Tailscale auth_key from React state so it's no longer
      // reachable from a future XSS / state-inspection. The key only needs
      // to live in memory for the duration of the deploy POST. Audit
      // residual #11 — secure-gateway auth_key persistence.
      setConfig((prev) => ({ ...prev, auth_key: "" }))

      // Wait and reload status, then show post-deploy info
      setTimeout(async () => {
        await loadStatus()
        setShowWizard(false)
        setDeploying(false)
        setCurrentStep(0)
        
        // Show post-deploy confirmation - always show when access mode is set (routes need approval)
        const needsApproval = deployConfig.access_mode && deployConfig.access_mode !== "none"
        setDeviceApproval(needsDeviceApproval)
        if (needsApproval || needsDeviceApproval) {
          // Ensure advertise_routes is set for the dialog
          const finalConfig = { ...deployConfig }
          if (deployConfig.access_mode === "host_only" && hostIp) {
            finalConfig.advertise_routes = [`${hostIp}/32`]
          }
          setDeployedConfig(finalConfig)
          setShowPostDeployInfo(true)
        }
      }, 2000)

    } catch (err: any) {
      // A container that failed to set up, start or log in is removed.
      setDeployError(failureText(err?.body, err?.message || sg("errors.deploymentFailed")))
      setDeploying(false)
    }
  }

  const handleAction = async (action: "start" | "stop" | "restart" | "adopt") => {
    if (actionLoading) return
    setActionLoading(action)
    setActionError("")
    try {
      await fetchApi(`/api/oci/installed/secure-gateway/${action}`, {
        method: "POST"
      })
    } catch (err: any) {
      setActionError(failureText(err?.body, err?.message || sg("errors.actionFailed")))
    } finally {
      await loadStatus()
      setActionLoading(null)
    }
  }

  const handleUpdateAuthKey = async () => {
    if (!newAuthKey.trim()) {
      setUpdateAuthKeyError(sg("errors.authKeyRequired"))
      return
    }
    if (isTailscaleApiToken(newAuthKey)) {
      setUpdateAuthKeyError(sg("oci.errors.apiTokenNotAuthKey"))
      return
    }
    
    if (updateAuthKeyLoading) return
    setUpdateAuthKeyLoading(true)
    setUpdateAuthKeyError("")

    try {
      const result = await fetchApi<any>("/api/oci/installed/secure-gateway/update-auth-key", {
        method: "POST",
        body: JSON.stringify({
          auth_key: newAuthKey.trim()
        })
      })
      
      if (!result.success) {
        setUpdateAuthKeyError(result.message || sg("errors.updateAuthKeyFailed"))
        setUpdateAuthKeyLoading(false)
        return
      }
      
      // Success - close dialog and reload status
      setShowUpdateAuthKey(false)
      setNewAuthKey("")
      setAuthKeyNotice(result.needs_approval ? sg("authKey.needsApproval") : "")
      await loadStatus()
    } catch (err: any) {
      setUpdateAuthKeyError(failureText(err?.body, err?.message || sg("errors.updateAuthKeyFailed")))
    } finally {
      setUpdateAuthKeyLoading(false)
    }
  }

  const handleRemove = async () => {
    if (actionLoading) return
    setActionLoading("remove")
    setActionError("")
    try {
      const result = await fetchApi("/api/oci/installed/secure-gateway?remove_data=false", {
        method: "DELETE"
      })
      if (result.success) {
        setAppStatus({ state: "not_installed", health: "unknown", uptime_seconds: 0, last_check: "" })
        setShowRemoveConfirm(false)
      }
    } catch (err: any) {
      setShowRemoveConfirm(false)
      setActionError(failureText(err?.body, err?.message || sg("errors.actionFailed")))
    } finally {
      setActionLoading(null)
    }
  }

  const loadLogs = async () => {
    setLogsLoading(true)
    try {
      const result = await fetchApi("/api/oci/installed/secure-gateway/logs?lines=100")
      if (result.success) {
        setLogs(result.logs || sg("logs.empty"))
      }
    } catch (err) {
      setLogs(sg("logs.failed"))
    } finally {
      setLogsLoading(false)
    }
  }

  const formatUptime = (seconds: number): string => {
    if (seconds < 60) return `${seconds}s`
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m`
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`
    return `${Math.floor(seconds / 86400)}d ${Math.floor((seconds % 86400) / 3600)}h`
  }

  // Format an ISO timestamp as a friendly "HH:MM" / "yesterday HH:MM" /
  // date-only string. Used in the Updates panel — the user wants to know
  // "how stale is this number" without seeing the raw 2026-05-09T10:23Z.
  const formatLastChecked = (iso?: string): string => {
    if (!iso) return sg("values.never")
    const d = new Date(iso)
    if (isNaN(d.getTime())) return t("common.unknown")
    const now = Date.now()
    const ageMs = now - d.getTime()
    const sameDay = new Date(now).toDateString() === d.toDateString()
    const yesterday = new Date(now - 86_400_000).toDateString() === d.toDateString()
    const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    if (sameDay) return time
    if (yesterday) return sg("values.yesterdayAt", { time })
    if (ageMs < 7 * 86_400_000) {
      return d.toLocaleDateString([], { weekday: "short" }) + " " + time
    }
    return d.toLocaleDateString([], { month: "short", day: "numeric" })
  }

  // An edited key or hostname makes the last refusal stale.
  const setTextField = (fieldName: string, value: string) => {
    setConfig({ ...config, [fieldName]: value })
    if (fieldName === "auth_key" || fieldName === "hostname") setDeployError("")
  }

  const renderField = (fieldName: string) => {
    const field = configSchema?.[fieldName]
    if (!field) return null
    const translatedLabel = fieldText(fieldName, "label", field.label)
    const translatedDescription = fieldText(fieldName, "description", field.description)
    const translatedPlaceholder = fieldText(fieldName, "placeholder", field.placeholder)
    const translatedWarning = fieldText(fieldName, "warning", field.warning)
    const translatedHelpText = fieldText(fieldName, "helpText", field.help_text)

    // Check depends_on
    if (field.depends_on) {
      const depValue = config[field.depends_on.field]
      if (!field.depends_on.values.includes(depValue)) {
        return null
      }
    }

    const isVisible = visiblePasswords.has(fieldName)

    switch (field.type) {
      case "password":
        return (
          <div key={fieldName} className="space-y-2">
            <Label htmlFor={fieldName} className="text-sm font-medium">
              {translatedLabel}
              {field.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            <div className="relative">
              <Input
                id={fieldName}
                type={isVisible ? "text" : "password"}
                value={config[fieldName] || ""}
                onChange={(e) => setTextField(fieldName, e.target.value)}
                placeholder={translatedPlaceholder}
                className="pr-10 bg-background border-border"
              />
              <button
                type="button"
                onClick={() => {
                  const newSet = new Set(visiblePasswords)
                  if (isVisible) newSet.delete(fieldName)
                  else newSet.add(fieldName)
                  setVisiblePasswords(newSet)
                }}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
              >
                {isVisible ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            <p className="text-xs text-muted-foreground">{translatedDescription}</p>
            {field.help_url && (
              <a
                href={field.help_url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs text-cyan-500 hover:text-cyan-400 inline-flex items-center gap-1"
              >
                {translatedHelpText || sg("learnMore")} <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>
        )

      case "text":
        return (
          <div key={fieldName} className="space-y-2">
            <Label htmlFor={fieldName} className="text-sm font-medium">
              {translatedLabel}
              {field.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            <Input
              id={fieldName}
              type="text"
              value={config[fieldName] || ""}
              onChange={(e) => setTextField(fieldName, e.target.value)}
              placeholder={translatedPlaceholder}
              className="bg-background border-border"
            />
            <p className="text-xs text-muted-foreground">{translatedDescription}</p>
          </div>
        )

      case "select":
        // Special handling for access_mode to auto-select networks
        const handleSelectChange = (value: string) => {
          const newConfig = { ...config, [fieldName]: value }
          
          // When access_mode changes to proxmox_network, auto-select the recommended network
          if (fieldName === "access_mode" && value === "proxmox_network") {
            const recommendedNetwork = networks.find((n) => n.recommended) || networks[0]
            if (recommendedNetwork) {
              newConfig.advertise_routes = [recommendedNetwork.subnet]
            }
          }
          // Clear routes when switching to host_only
          if (fieldName === "access_mode" && value === "host_only") {
            newConfig.advertise_routes = []
          }
          // Clear routes when switching to custom (user will select manually)
          if (fieldName === "access_mode" && value === "custom") {
            newConfig.advertise_routes = []
          }
          
          setConfig(newConfig)
        }
        
        return (
          <div key={fieldName} className="space-y-3">
            <Label className="text-sm font-medium">
              {translatedLabel}
              {field.required && <span className="text-red-500 ml-1">*</span>}
            </Label>
            <div className="space-y-2">
              {field.options?.map((opt) => (
                <div
                  key={opt.value}
                  onClick={() => handleSelectChange(opt.value)}
                  className={`p-3 rounded-lg border cursor-pointer transition-colors ${
                    config[fieldName] === opt.value
                      ? "border-cyan-500 bg-cyan-500/10"
                      : "border-border hover:border-muted-foreground/50"
                  }`}
                >
                  <div className="flex items-center gap-3">
                    <div className={`w-4 h-4 rounded-full border-2 flex items-center justify-center ${
                      config[fieldName] === opt.value ? "border-cyan-500" : "border-muted-foreground"
                    }`}>
                      {config[fieldName] === opt.value && (
                        <div className="w-2 h-2 rounded-full bg-cyan-500" />
                      )}
                    </div>
                    <div className="flex-1">
                      <p className="font-medium text-sm">{optionText(fieldName, opt.value, "label", opt.label)}</p>
                      {opt.description && (
                        <p className="text-xs text-muted-foreground">{optionText(fieldName, opt.value, "description", opt.description)}</p>
                      )}
                      {/* Show selected network for proxmox_network */}
                      {fieldName === "access_mode" && opt.value === "proxmox_network" && config[fieldName] === "proxmox_network" && (
                        <p className="text-xs text-cyan-400 mt-1 flex items-center gap-1">
                          <Network className="h-3 w-3" />
                          {networks.find((n) => n.recommended)?.subnet || networks[0]?.subnet || sg("noNetworkDetected")}
                        </p>
                      )}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )

      case "networks":
        return (
          <div key={fieldName} className="space-y-3">
            <Label className="text-sm font-medium">
              {translatedLabel}
            </Label>
            <p className="text-xs text-muted-foreground">{translatedDescription}</p>
            <div className="space-y-2 max-h-48 overflow-y-auto">
              {networks.length === 0 ? (
                <p className="text-sm text-muted-foreground p-3 bg-muted/30 rounded">
                  {sg("noNetworksDetected")}
                </p>
              ) : (
                networks.map((net) => {
                  const selected = (config[fieldName] || []).includes(net.subnet)
                  return (
                    <div
                      key={net.subnet}
                      onClick={() => {
                        const current = config[fieldName] || []
                        const updated = selected
                          ? current.filter((s: string) => s !== net.subnet)
                          : [...current, net.subnet]
                        setConfig({ ...config, [fieldName]: updated })
                      }}
                      className={`p-3 rounded-lg border cursor-pointer transition-colors flex items-center gap-3 ${
                        selected
                          ? "border-cyan-500 bg-cyan-500/10"
                          : "border-border hover:border-muted-foreground/50"
                      }`}
                    >
                      <Checkbox checked={selected} className="pointer-events-none" />
                      <div className="flex-1">
                        <div className="flex items-center gap-2">
                          <Network className="h-4 w-4 text-muted-foreground" />
                          <span className="font-mono text-sm">{net.subnet}</span>
                          {net.recommended && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-green-500/10 text-green-500">
                              {sg("recommended")}
                            </span>
                          )}
                        </div>
                        <p className="text-xs text-muted-foreground">
                          {net.interface} ({net.type})
                        </p>
                      </div>
                    </div>
                  )
                })
              )}
            </div>
          </div>
        )

      case "boolean":
        return (
          <div key={fieldName} className="space-y-2">
            <div
              onClick={() => setConfig({ ...config, [fieldName]: !config[fieldName] })}
              className={`p-3 rounded-lg border cursor-pointer transition-colors flex items-start gap-3 ${
                config[fieldName]
                  ? "border-cyan-500 bg-cyan-500/10"
                  : "border-border hover:border-muted-foreground/50"
              }`}
            >
              <Checkbox checked={config[fieldName] || false} className="pointer-events-none mt-0.5" />
              <div>
                <p className="font-medium text-sm">{translatedLabel}</p>
                <p className="text-xs text-muted-foreground">{translatedDescription}</p>
                {field.warning && config[fieldName] && (
                  <p className="text-xs text-cyan-400 mt-2 flex items-start gap-1.5 bg-cyan-500/10 p-2 rounded">
                    <Info className="h-3 w-3 mt-0.5 flex-shrink-0" />
                    {translatedWarning}
                  </p>
                )}
              </div>
            </div>
          </div>
        )

      default:
        return null
    }
  }

  // Why the OCI option cannot be chosen, if it cannot. Only an official
  // gateway takes its place; a Tailscale app of the catalog does not.
  const ociBlockingGateway = ociGateways.find((g) => g.variant !== "catalog")
  const ociBlockedReason = ociAvailable !== true
    ? sg("kind.ociUnavailable")
    : ociBlockingGateway
      ? sg("kind.ociAlreadyInstalled", { vmid: ociBlockingGateway.vmid })
      : ""
  const isOciInstall = installKind === "oci" && !ociBlockedReason

  const renderKindChooser = () => {
    const options: Array<{ value: "lxc" | "oci"; label: string; description: string; disabledReason: string }> = [
      { value: "lxc", label: sg("kind.lxc"), description: sg("kind.lxcDescription"), disabledReason: "" },
      { value: "oci", label: sg("kind.oci"), description: sg("kind.ociDescription"), disabledReason: ociBlockedReason },
    ]
    const selected = isOciInstall ? "oci" : "lxc"
    return (
      <div className="space-y-3">
        <Label className="text-sm font-medium">{sg("kind.title")}</Label>
        <div className="space-y-2">
          {options.map((opt) => {
            const active = selected === opt.value
            const disabled = !!opt.disabledReason
            return (
              <div
                key={opt.value}
                role="radio"
                aria-checked={active}
                aria-disabled={disabled}
                onClick={() => { if (!disabled) setInstallKind(opt.value) }}
                className={`p-3 rounded-lg border transition-colors ${
                  disabled
                    ? "border-border opacity-60 cursor-not-allowed"
                    : active
                      ? "border-cyan-500 bg-cyan-500/10 cursor-pointer"
                      : "border-border hover:border-muted-foreground/50 cursor-pointer"
                }`}
              >
                <div className="flex items-start gap-3">
                  <div className={`mt-0.5 w-4 h-4 rounded-full border-2 flex items-center justify-center flex-shrink-0 ${
                    active ? "border-cyan-500" : "border-muted-foreground"
                  }`}>
                    {active && <div className="w-2 h-2 rounded-full bg-cyan-500" />}
                  </div>
                  <div className="flex-1">
                    <div className="flex items-center gap-2">
                      <p className="font-medium text-sm">{opt.label}</p>
                      {opt.value === "lxc" && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-green-500/10 text-green-500">
                          {sg("recommended")}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-muted-foreground">{opt.description}</p>
                    {disabled && (
                      <p className="text-xs text-yellow-500 pt-1 flex items-start gap-1">
                        <AlertTriangle className="h-3 w-3 mt-0.5 flex-shrink-0" />
                        {opt.disabledReason}
                      </p>
                    )}
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      </div>
    )
  }

  const renderWizardContent = () => {
    const step = wizardSteps[currentStep]
    if (!step) return null
    const deployErrorBox = deployError ? (
      <div className="bg-red-500/10 border border-red-500/20 rounded-lg p-3">
        <p className="text-sm text-red-500 flex items-center gap-2">
          <XCircle className="h-4 w-4 flex-shrink-0" />
          {deployError}
        </p>
      </div>
    ) : null

    if (step.id === "intro") {
      return (
        <div className="space-y-6">
          <div className="flex justify-center">
            <div className="w-20 h-20 rounded-full bg-cyan-500/10 flex items-center justify-center">
              <ShieldCheck className="h-10 w-10 text-cyan-500" />
            </div>
          </div>
          <div className="text-center space-y-2">
            <h3 className="text-lg font-semibold">{sg("wizard.introTitle")}</h3>
            <p className="text-sm text-muted-foreground max-w-md mx-auto">
              {sg("wizard.introDescription")}
            </p>
          </div>
          <div className="bg-muted/30 rounded-lg p-4 space-y-3">
            <h4 className="text-sm font-medium">{sg("wizard.whatYouGet")}</h4>
            <ul className="space-y-2 text-sm text-muted-foreground">
              <li className="flex items-center gap-2">
                <CheckCircle className="h-4 w-4 text-green-500 flex-shrink-0" />
                {sg("wizard.benefitMonitorAnywhere")}
              </li>
              <li className="flex items-center gap-2">
                <CheckCircle className="h-4 w-4 text-green-500 flex-shrink-0" />
                {sg("wizard.benefitProxmoxUi")}
              </li>
              <li className="flex items-center gap-2">
                <CheckCircle className="h-4 w-4 text-green-500 flex-shrink-0" />
                {sg("wizard.benefitVmLxc")}
              </li>
              <li className="flex items-center gap-2">
                <CheckCircle className="h-4 w-4 text-green-500 flex-shrink-0" />
                {sg("wizard.benefitEncryption")}
              </li>
              <li className="flex items-center gap-2">
                <CheckCircle className="h-4 w-4 text-green-500 flex-shrink-0" />
                {sg("wizard.benefitNoPorts")}
              </li>
            </ul>
          </div>
          {connectVmid === null && renderKindChooser()}
          <div className="bg-cyan-500/10 border border-cyan-500/20 rounded-lg p-3">
            <p className="text-xs text-cyan-400 flex items-start gap-2">
              <Info className="h-4 w-4 flex-shrink-0 mt-0.5" />
              {sg("wizard.tailscaleAccountBefore")}{" "}
              <a href="https://tailscale.com" target="_blank" rel="noopener noreferrer" className="underline hover:text-cyan-300">
                tailscale.com
              </a>
            </p>
          </div>
        </div>
      )
    }

    if (step.id === "deploy") {
      // The OCI installer asks for its own storage. The flow stays OCI while
      // the installed container is being logged in.
      const ociFlow = connectVmid !== null
        || (installKind === "oci" && (isOciInstall || deploying || ociInstallOpen))
      return (
        <div className="space-y-6">
          <div className="text-center space-y-2">
            <h3 className="text-lg font-semibold">{sg("wizard.reviewDeploy")}</h3>
            <p className="text-sm text-muted-foreground">
              {connectVmid !== null
                ? sg("oci.connectDescription", { vmid: connectVmid })
                : ociFlow ? sg("oci.reviewDescription") : sg("wizard.reviewDescription")}
            </p>
          </div>
          
          {/* Storage selector */}
          {!ociFlow && storages.length > 1 && (
            <div className="space-y-3">
              <Label className="text-sm font-medium">{sg("wizard.storageLocation")}</Label>
              <p className="text-xs text-muted-foreground">{sg("wizard.storageDescription")}</p>
              <div className="space-y-2">
                {storages.filter(s => s.active && s.enabled).map((storage) => (
                  <div
                    key={storage.name}
                    onClick={() => setConfig({ ...config, storage: storage.name })}
                    className={`p-3 rounded-lg border cursor-pointer transition-colors ${
                      config.storage === storage.name
                        ? "border-cyan-500 bg-cyan-500/10"
                        : "border-border hover:border-muted-foreground/50"
                    }`}
                  >
                    <div className="flex items-center gap-3">
                      <div className={`w-4 h-4 rounded-full border-2 flex items-center justify-center ${
                        config.storage === storage.name ? "border-cyan-500" : "border-muted-foreground"
                      }`}>
                        {config.storage === storage.name && (
                          <div className="w-2 h-2 rounded-full bg-cyan-500" />
                        )}
                      </div>
                      <div className="flex-1">
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-sm">{storage.name}</span>
                          <span className="text-xs text-muted-foreground">({storage.type})</span>
                          {storage.recommended && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-green-500/10 text-green-500">
                              {sg("recommended")}
                            </span>
                          )}
                        </div>
                        <p className="text-xs text-muted-foreground">
                          {sg("wizard.gbAvailable", { amount: (storage.avail / 1024 / 1024 / 1024).toFixed(1) })}
                        </p>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="bg-muted/30 rounded-lg p-4 space-y-3">
            <h4 className="text-sm font-medium">{sg("wizard.configurationSummary")}</h4>
            <div className="space-y-2 text-sm">
              <div className="flex justify-between gap-4">
                <span className="text-muted-foreground">{sg("kind.title")}:</span>
                <span className="text-right">{ociFlow ? sg("kind.oci") : sg("kind.lxc")}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted-foreground">{sg("wizard.hostname")}:</span>
                <span className="font-mono">{config.hostname || defaultHostname()}</span>
              </div>
              {!ociFlow && storages.length > 1 && (
                <div className="flex justify-between">
                  <span className="text-muted-foreground">{sg("wizard.storage")}:</span>
                  <span className="font-mono">{config.storage || storages[0]?.name}</span>
                </div>
              )}
              <div className="flex justify-between">
                <span className="text-muted-foreground">{sg("wizard.accessMode")}:</span>
                <span>{config.access_mode === "host_only" ? sg("wizard.accessModes.hostOnly") : config.access_mode === "proxmox_network" ? sg("wizard.accessModes.proxmoxNetwork") : sg("wizard.accessModes.customNetworks")}</span>
              </div>
              {config.access_mode === "host_only" && hostIp && (
                <div className="flex justify-between">
                  <span className="text-muted-foreground">{sg("wizard.hostAccess")}:</span>
                  <span className="text-right font-mono text-xs">{hostIp}/32</span>
                </div>
              )}
              {(config.access_mode === "proxmox_network" || config.access_mode === "custom") && config.advertise_routes?.length > 0 && (
                <div className="flex justify-between">
                  <span className="text-muted-foreground">{sg("wizard.networks")}:</span>
                  <span className="text-right font-mono text-xs">{config.advertise_routes.join(", ")}</span>
                </div>
              )}
              <div className="flex justify-between">
                <span className="text-muted-foreground">{sg("wizard.exitNode")}:</span>
                <span>{config.exit_node ? sg("values.yes") : sg("values.no")}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted-foreground">{sg("wizard.acceptRoutes")}:</span>
                <span>{config.accept_routes ? sg("values.yes") : sg("values.no")}</span>
              </div>
            </div>
          </div>

          {isOciInstall && connectVmid === null && !deploying && (
            <div className="space-y-3">
              <div
                onClick={() => setOciAdvanced(!ociAdvanced)}
                className={`p-3 rounded-lg border cursor-pointer transition-colors flex items-start gap-3 ${
                  ociAdvanced
                    ? "border-cyan-500 bg-cyan-500/10"
                    : "border-border hover:border-muted-foreground/50"
                }`}
              >
                <Checkbox checked={ociAdvanced} className="pointer-events-none mt-0.5" />
                <div>
                  <p className="font-medium text-sm">{sg("oci.advancedInstall")}</p>
                  <p className="text-xs text-muted-foreground">{sg("oci.advancedInstallDescription")}</p>
                </div>
              </div>
              <p className="text-xs text-muted-foreground flex items-start gap-2">
                <Info className="h-4 w-4 flex-shrink-0 mt-0.5" />
                {sg("oci.reviewNote")}
              </p>
            </div>
          )}

          {/* Approval notice */}
          {(config.access_mode && config.access_mode !== "none") && !deploying && (
            <div className="bg-cyan-500/10 border border-cyan-500/20 rounded-lg p-3 space-y-2">
              <p className="text-xs text-cyan-400 flex items-start gap-2">
                <Info className="h-4 w-4 flex-shrink-0 mt-0.5" />
                <span>
                  <strong>{sg("wizard.important")}:</strong> {sg("wizard.approvalRequired")}
                  {config.exit_node && <span> {sg("wizard.exitNodeApprovalRequired")}</span>}
                </span>
              </p>
              <p className="text-xs text-muted-foreground ml-6">
                {sg("wizard.showAfterDeploy")}
              </p>
            </div>
          )}

          {deploying && (
            <div className="bg-cyan-500/10 border border-cyan-500/20 rounded-lg p-4">
              <div className="flex items-center gap-3">
                <Loader2 className="h-5 w-5 text-cyan-500 animate-spin" />
                <span className="text-sm">{deployProgress}</span>
              </div>
            </div>
          )}

          {deployErrorBox}
        </div>
      )
    }

    // Regular step with fields
    return (
      <div className="space-y-6">
        <div className="text-center space-y-2">
          <h3 className="text-lg font-semibold">{stepText(step, "title")}</h3>
          <p className="text-sm text-muted-foreground">{stepText(step, "description")}</p>
        </div>
        <div className="space-y-4">
          {step.fields?.map((fieldName) => renderField(fieldName))}
        </div>
        {deployErrorBox}
      </div>
    )
  }

  // Loading state
  if (loading) {
    return (
      <Card className="border-border bg-card">
        <CardHeader className="pb-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-cyan-500" />
            <CardTitle className="text-base">{sg("title")}</CardTitle>
          </div>
        </CardHeader>
        <CardContent>
          <div className="flex items-center justify-center py-8">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        </CardContent>
      </Card>
    )
  }

  // Initial data load failed — show the error and a retry button instead
  // of an empty wizard. Without this, a transient network error or 401
  // dropped the user into a wizard with zero steps and no signal.
  if (loadError) {
    return (
      <Card className="border-border bg-card">
        <CardHeader className="pb-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-cyan-500" />
            <CardTitle className="text-base">{sg("title")}</CardTitle>
          </div>
        </CardHeader>
        <CardContent>
          <div className="space-y-3 py-2">
            <p className="text-sm text-red-500">{sg("errors.couldNotLoadSetupData")} {loadError}</p>
            <Button size="sm" variant="outline" onClick={() => loadInitialData()}>
              {sg("retry")}
            </Button>
          </div>
        </CardContent>
      </Card>
    )
  }

  // The address of this host that the deployed routes reach, for its links.
  const postDeployRoutes: string[] = Array.isArray(deployedConfig.advertise_routes) ? deployedConfig.advertise_routes : []
  const postDeployHostIp = [hostIp, ...networks.map((n) => String(n.ip || n.address || "").split("/")[0])]
    .find((ip) => ip && postDeployRoutes.some((route) => routeContains(String(route), ip))) || ""
  // Logging in an installed OCI gateway starts at the auth step.
  const minWizardStep = connectVmid !== null ? Math.max(0, wizardSteps.findIndex((s) => s.id === "auth")) : 0
  // Dialogs every branch needs: an OCI install or login can finish after its
  // gateway replaced the card that opened it. The key keeps them, and the
  // install terminal with its session, mounted when the page changes branch.
  const sharedDialogs = (
    <Fragment key="shared-dialogs">
      {/* Wizard Dialog */}
      <Dialog open={showWizard} onOpenChange={(open) => {
        if (!deploying) {
          setShowWizard(open)
          if (!open) {
            setCurrentStep(0)
            setDeployError("")
            setInstallKind("lxc")
            setConnectVmid(null)
            setConfig((prev) => ({ ...prev, auth_key: "" }))
            restoreWizardSettings()
          }
        }
      }}>
        <DialogContent className="max-w-lg max-h-[90vh] sm:max-h-[85vh] flex flex-col p-0 gap-0">
          {/* Fixed Header */}
          <div className="shrink-0 px-6 pt-6 pb-4 border-b border-border">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <ShieldCheck className="h-5 w-5 text-cyan-500" />
                {connectVmid !== null ? sg("oci.connectTitle") : sg("wizard.setupTitle")}
              </DialogTitle>
            </DialogHeader>

            {/* Progress indicator - filter out "options" step if using Proxmox Only */}
            <div className="flex items-center gap-1 mt-4">
              {wizardSteps
                .filter((step) => !(config.access_mode === "host_only" && step.id === "options"))
                .map((step, idx) => {
                  // Recalculate the actual step index accounting for skipped steps
                  const actualIdx = wizardSteps.findIndex((s) => s.id === step.id)
                  const adjustedCurrentStep = config.access_mode === "host_only" 
                    ? (currentStep > wizardSteps.findIndex((s) => s.id === "options") ? currentStep - 1 : currentStep)
                    : currentStep
                  return (
                    <div
                      key={step.id}
                      className={`flex-1 h-1 rounded-full transition-colors ${
                        idx < adjustedCurrentStep ? "bg-cyan-500" :
                        idx === adjustedCurrentStep ? "bg-cyan-500" :
                        "bg-muted"
                      }`}
                    />
                  )
                })}
            </div>
          </div>

          {/* Scrollable Content */}
          <div className="flex-1 overflow-y-auto px-6 py-4 min-h-0">
            {renderWizardContent()}
          </div>

          {/* Fixed Footer with Navigation */}
          <div className="shrink-0 flex justify-between px-6 py-4 border-t border-border bg-background">
            <Button
              variant="outline"
              onClick={() => {
                // Skip "options" step when going back if using "Proxmox Only"
                let prevStep = currentStep - 1
                if (config.access_mode === "host_only" && wizardSteps[prevStep]?.id === "options") {
                  prevStep = prevStep - 1
                }
                setDeployError("")
                setCurrentStep(Math.max(minWizardStep, prevStep))
              }}
              disabled={currentStep <= minWizardStep || deploying}
            >
              {sg("actions.back")}
            </Button>
            
            {currentStep < wizardSteps.length - 1 ? (
              <Button
                onClick={() => {
                  if (wizardSteps[currentStep]?.id === "auth") {
                    const authError = authStepError()
                    if (authError) {
                      setDeployError(authError)
                      return
                    }
                  }
                  setDeployError("")
                  // Skip "options" step when using "Proxmox Only"
                  let nextStep = currentStep + 1
                  if (config.access_mode === "host_only" && wizardSteps[nextStep]?.id === "options") {
                    nextStep = nextStep + 1
                  }
                  setCurrentStep(nextStep)
                }}
                className="bg-cyan-600 hover:bg-cyan-700"
              >
                {sg("actions.continue")}
                <ChevronRight className="h-4 w-4 ml-1" />
              </Button>
            ) : (
              <Button
                onClick={handleDeploy}
                disabled={deploying}
                className="bg-cyan-600 hover:bg-cyan-700"
              >
                {deploying ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin mr-2" />
                    {sg("actions.deploying")}
                  </>
                ) : connectVmid !== null ? (
                  <>
                    <Wifi className="h-4 w-4 mr-2" />
                    {sg("oci.connect")}
                  </>
                ) : (
                  <>
                    <Play className="h-4 w-4 mr-2" />
                    {sg("actions.deployGateway")}
                  </>
                )}
              </Button>
            )}
          </div>
        </DialogContent>
      </Dialog>

      {/* Post-Deploy Info Dialog */}
      <Dialog open={showPostDeployInfo} onOpenChange={setShowPostDeployInfo}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <CheckCircle className="h-5 w-5 text-green-500" />
              {sg("postDeploy.title")}
            </DialogTitle>
            <DialogDescription>
              {sg("postDeploy.description")}
            </DialogDescription>
          </DialogHeader>
          
          <div className="space-y-4">
            {deviceApproval && (
              <div className="bg-yellow-500/10 border border-yellow-500/20 rounded-lg p-3">
                <p className="text-sm text-yellow-500 flex items-start gap-2">
                  <AlertTriangle className="h-4 w-4 flex-shrink-0 mt-0.5" />
                  {sg("postDeploy.deviceApproval")}
                </p>
              </div>
            )}
            <div className="bg-cyan-500/10 border border-cyan-500/20 rounded-lg p-4">
              <p className="text-sm font-medium text-cyan-400 flex items-center gap-2 mb-2">
                <Info className="h-4 w-4" />
                {sg("postDeploy.nextStep")}
              </p>
              <p className="text-sm text-muted-foreground mb-3">
                {sg("postDeploy.approveDescription")}
              </p>
              <ul className="space-y-2 text-sm">
                {deployedConfig.advertise_routes?.length > 0 && (
                  <li className="flex items-start gap-2">
                    <Network className="h-4 w-4 text-cyan-500 mt-0.5 flex-shrink-0" />
                    <div>
                      <span className="font-medium">{sg("postDeploy.subnetRoutes")}:</span>
                      <span className="text-muted-foreground ml-1">
                        {deployedConfig.advertise_routes.join(", ")}
                      </span>
                    </div>
                  </li>
                )}
                {deployedConfig.exit_node && (
                  <li className="flex items-start gap-2">
                    <Globe className="h-4 w-4 text-cyan-500 mt-0.5 flex-shrink-0" />
                    <div>
                      <span className="font-medium">{sg("postDeploy.exitNode")}:</span>
                      <span className="text-muted-foreground ml-1">
                        {sg("postDeploy.routeAllTraffic")}
                      </span>
                    </div>
                  </li>
                )}
              </ul>
            </div>
            
            <div className="bg-muted/30 rounded-lg p-4 space-y-2">
              <p className="text-sm font-medium">{sg("postDeploy.howToApprove")}</p>
              <ol className="text-sm text-muted-foreground space-y-2 list-decimal list-inside">
                <li>{sg("postDeploy.stepOpenAdmin")}</li>
                <li>{sg("postDeploy.stepFindBefore")} <span className="font-mono text-cyan-400">{deployedConfig.hostname || defaultHostname()}</span> {sg("postDeploy.stepFindAfter")}</li>
                <li>{sg("postDeploy.stepOpenDetails")}</li>
                <li>{sg("postDeploy.stepSubnetsBefore")} <strong>Subnets</strong> {sg("postDeploy.stepSubnetsMiddle")} <strong>Edit</strong> {sg("postDeploy.stepSubnetsAfter")}</li>
                {deployedConfig.exit_node && (
                  <li>{sg("postDeploy.stepRoutingBefore")} <strong>Routing Settings</strong>, {sg("postDeploy.stepRoutingMiddle")} <strong>Exit Node</strong></li>
                )}
              </ol>
            </div>
            
            {postDeployHostIp && (
              <div className="bg-green-500/10 border border-green-500/20 rounded-lg p-3">
                <p className="text-xs text-green-400">
                  {sg("postDeploy.accessAfterApproval")}{" "}
                  <span className="font-mono">{postDeployHostIp}:8006</span> (Proxmox UI) {sg("postDeploy.or")}{" "}
                  <span className="font-mono">{postDeployHostIp}:8008</span> (ProxMenux Monitor) {sg("postDeploy.fromAnyDevice")}
                </p>
              </div>
            )}
          </div>
          
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setShowPostDeployInfo(false)}>
              {sg("postDeploy.doLater")}
            </Button>
            <Button
              onClick={() => {
                window.open("https://login.tailscale.com/admin/machines", "_blank")
                setShowPostDeployInfo(false)
              }}
              className="bg-cyan-600 hover:bg-cyan-700"
            >
              {sg("tailscale.openAdmin")}
              <ExternalLink className="h-4 w-4 ml-2" />
            </Button>
          </div>
        </DialogContent>
      </Dialog>

      {/* OCI install: the same terminal as the Catalog tab. */}
      {ociInstallOpen && (
        <ScriptTerminalModal
          open
          onClose={handleOciInstallClose}
          onComplete={handleOciInstallComplete}
          scriptPath={CATALOG_RUN_SCRIPT}
          scriptName="catalog_run_item"
          title={sg("oci.installTerminalTitle")}
          description={sg("oci.installTerminalDescription")}
          params={{ KIND: "oci", ITEM: "tailscale-gateway", ADVANCED: ociAdvanced ? "1" : "0" }}
          cancelledExitCode={130}
        />
      )}
    </Fragment>
  )

  // Keyed for the same reason: the terminals of these cards stay open.
  const ociCard = ociGateways.length ? (
    <Fragment key="oci-cards">
      {ociGateways.map((gw) => (
        <SecureGatewayOciCard
          key={gw.vmid}
          gateway={gw}
          onReload={loadOciGateway}
          onConnect={openConnectWizard}
          notice={ociNotice?.vmid === gw.vmid ? ociNotice.text : undefined}
          onClearNotice={() => setOciNotice(null)}
          formatLastChecked={formatLastChecked}
        />
      ))}
    </Fragment>
  ) : null

  // Installed state
  if (appStatus.state !== "not_installed") {
    // Nothing is done to a container that is not known to be the gateway.
    const managed = !appStatus.stale && !appStatus.unverified
    const isRunning = appStatus.state === "running"
    const isStopped = appStatus.state === "stopped"
    const isError = appStatus.state === "error"

    return (
      <>
        <Card className="border-border bg-card">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <ShieldCheck className="h-5 w-5 text-cyan-500" />
                <CardTitle className="text-base">{sg("title")}</CardTitle>
                <span className="text-[10px] px-1.5 py-0.5 rounded bg-cyan-500/10 text-cyan-400 font-medium">
                  {sg("kind.badgeLxc")}
                </span>
              </div>
              <div className={`flex items-center gap-1.5 px-2 py-1 rounded-full text-xs font-medium ${
                isRunning ? "bg-green-500/10 text-green-500" :
                isStopped ? "bg-yellow-500/10 text-yellow-500" :
                "bg-red-500/10 text-red-500"
              }`}>
                {isRunning ? <Wifi className="h-3 w-3" /> :
                 isStopped ? <Square className="h-3 w-3" /> :
                 <XCircle className="h-3 w-3" />}
                {isRunning ? sg("status.connected") : isStopped ? sg("status.stopped") : sg("status.error")}
              </div>
            </div>
            <CardDescription>{sg("installed.description")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {/* Status info */}
            {isRunning && appStatus.uptime_seconds > 0 && (
              <div className="text-xs text-muted-foreground">
                {sg("installed.uptime")}: {formatUptime(appStatus.uptime_seconds)}
              </div>
            )}

            {!managed && (
              <div className="bg-yellow-500/10 border border-yellow-500/20 rounded-lg p-3 space-y-2">
                <p className="text-xs text-yellow-500 flex items-start gap-1.5">
                  <AlertTriangle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                  {appStatus.unverified
                    ? sg("installed.unverifiedNotice", { vmid: String(appStatus.vmid ?? ""), hostname: appStatus.hostname || "" })
                    : failureText(appStatus, sg("status.error"))}
                </p>
                {appStatus.unverified && capabilities.guests && (<Button
                  size="sm"
                  variant="outline"
                  onClick={() => handleAction("adopt")}
                  disabled={actionLoading !== null}
                >
                  {actionLoading === "adopt" ? (
                    <Loader2 className="h-4 w-4 animate-spin mr-1" />
                  ) : (
                    <CheckCircle className="h-4 w-4 mr-1" />
                  )}
                  {sg("actions.adopt")}
                </Button>)}
              </div>
            )}

            {actionError && (
              <div className="text-xs text-red-400 flex items-start gap-1.5">
                <XCircle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                {actionError}
              </div>
            )}

            {authKeyNotice && managed && (
              <div className="text-xs text-cyan-400 flex items-start gap-1.5">
                <Info className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                {authKeyNotice}
              </div>
            )}

            {/* Actions */}
            <div className="flex flex-wrap gap-2">
              {managed && isStopped && (
                capabilities.guests && (<Button
                  size="sm"
                  onClick={() => handleAction("start")}
                  disabled={actionLoading !== null}
                  className="bg-green-600 hover:bg-green-700"
                >
                  {actionLoading === "start" ? (
                    <Loader2 className="h-4 w-4 animate-spin mr-1" />
                  ) : (
                    <Play className="h-4 w-4 mr-1" />
                  )}
                  {sg("actions.start")}
                </Button>)
              )}
              {managed && isRunning && (
                <>
                  {capabilities.guests && (<Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleAction("stop")}
                    disabled={actionLoading !== null}
                  >
                    {actionLoading === "stop" ? (
                      <Loader2 className="h-4 w-4 animate-spin mr-1" />
                    ) : (
                      <Square className="h-4 w-4 mr-1" />
                    )}
                    {sg("actions.stop")}
                  </Button>)}
                  {capabilities.guests && (<Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleAction("restart")}
                    disabled={actionLoading !== null}
                  >
                    {actionLoading === "restart" ? (
                      <Loader2 className="h-4 w-4 animate-spin mr-1" />
                    ) : (
                      <RotateCw className="h-4 w-4 mr-1" />
                    )}
                    {sg("actions.restart")}
                  </Button>)}
                </>
              )}
              {managed && capabilities.guests && (<Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setShowLogs(true)
                  loadLogs()
                }}
              >
                <FileText className="h-4 w-4 mr-1" />
                {sg("actions.logs")}
              </Button>)}
              {capabilities.admin && (<Button
                size="sm"
                variant="outline"
                className="text-red-500 hover:text-red-400 hover:bg-red-500/10"
                onClick={() => setShowRemoveConfirm(true)}
                disabled={actionLoading !== null}
              >
                <Trash2 className="h-4 w-4 mr-1" />
                {sg("actions.remove")}
              </Button>)}
            </div>

            {/* Updates panel — only when we have a probe result. The
                cached 24h backend means this stays cheap; the user
                doesn't see anything during the very first load. */}
            {managed && updateInfo && !updateInfo.error && (
              <div className="pt-2 border-t border-border space-y-2">
                {updateInfo.available ? (
                  <>
                    <div className="flex items-center justify-between gap-2">
                      <div className="text-xs text-muted-foreground">
                        {sg("updates.lastChecked")}: {formatLastChecked(updateInfo.last_checked_iso)} ·{" "}
                        <span className="text-purple-400 font-medium">
                          {sg("updates.tailscaleAvailable", { version: updateInfo.latest_version || "" })}
                        </span>
                      </div>
                    </div>
                    {capabilities.update && (<Button
                      size="sm"
                      onClick={handleApplyUpdate}
                      disabled={updateApplying || actionLoading !== null}
                      className="bg-purple-600/15 hover:bg-purple-600/25 border border-purple-500/40 text-purple-300 hover:text-purple-200"
                    >
                      {updateApplying ? (
                        <Loader2 className="h-4 w-4 animate-spin mr-1.5" />
                      ) : (
                        <ArrowUpCircle className="h-4 w-4 mr-1.5" />
                      )}
                      {updateApplying
                        ? sg("updates.updating")
                        : sg("updates.updateToVersion", { version: updateInfo.latest_version || "" })}
                    </Button>)}
                    {updateInfo.packages && updateInfo.packages.length > 1 && (
                      <div className="text-[11px] text-muted-foreground">
                        {sg("updates.otherPackagesPending", { count: updateInfo.packages.length - 1 })}
                      </div>
                    )}
                  </>
                ) : (
                  <div className="text-xs text-muted-foreground">
                    {sg("updates.lastChecked")}: {formatLastChecked(updateInfo.last_checked_iso)}
                    {updateInfo.current_version
                      ? ` · Tailscale v${updateInfo.current_version}`
                      : ""}
                    {" · "}
                    <span className="text-green-500/80">{sg("updates.noneAvailable")}</span>
                  </div>
                )}
                {updateError && (
                  <div className="text-xs text-red-400 flex items-start gap-1.5">
                    <XCircle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                    {updateError}
                  </div>
                )}
                {updateResultMsg && !updateError && (
                  <div className="text-xs text-green-400 flex items-start gap-1.5">
                    <CheckCircle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                    {updateResultMsg}
                  </div>
                )}
              </div>
            )}

            {/* Update Auth Key button */}
            <div className="pt-2 border-t border-border flex items-center justify-between">
              {managed && capabilities.admin && (<Button
                size="sm"
                variant="ghost"
                onClick={() => setShowUpdateAuthKey(true)}
                disabled={actionLoading !== null}
                className="text-xs h-7 px-2"
              >
                <Key className="h-3 w-3 mr-1" />
                {sg("authKey.update")}
              </Button>)}
              <a
                href="https://login.tailscale.com/admin/machines"
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs text-cyan-500 hover:text-cyan-400 inline-flex items-center gap-1"
              >
                {sg("tailscale.openAdmin")} <ExternalLink className="h-3 w-3" />
              </a>
            </div>
          </CardContent>
        </Card>

        {ociCard}

        {/* Logs Dialog */}
        <Dialog open={showLogs} onOpenChange={setShowLogs}>
          <DialogContent className="max-w-2xl">
            <DialogHeader>
              <DialogTitle>{sg("logs.title")}</DialogTitle>
              <DialogDescription>{sg("logs.description")}</DialogDescription>
            </DialogHeader>
            <div className="bg-black/50 rounded-lg p-4 max-h-96 overflow-auto">
              {logsLoading ? (
                <div className="flex items-center justify-center py-8">
                  <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
                </div>
              ) : (
                <pre className="text-xs font-mono text-green-400 whitespace-pre-wrap">
                  {logs || sg("logs.empty")}
                </pre>
              )}
            </div>
            <div className="flex justify-end">
              <Button variant="outline" size="sm" onClick={loadLogs}>
                <RotateCw className="h-4 w-4 mr-1" />
                {t("actions.refresh")}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* Remove Confirm Dialog */}
        <Dialog open={showRemoveConfirm} onOpenChange={setShowRemoveConfirm}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{sg("remove.title")}</DialogTitle>
              <DialogDescription>
                {appStatus.unverified
                  ? sg("remove.unverifiedDescription", { vmid: String(appStatus.vmid ?? "") })
                  : appStatus.stale
                    ? sg("remove.staleDescription", { vmid: String(appStatus.vmid ?? "") })
                    : sg("remove.description")}
              </DialogDescription>
            </DialogHeader>
            <div className="flex justify-end gap-2">
              <Button variant="outline" onClick={() => setShowRemoveConfirm(false)}>
                {t("actions.cancel")}
              </Button>
              <Button
                variant="destructive"
                onClick={handleRemove}
                disabled={actionLoading === "remove"}
              >
                {actionLoading === "remove" ? (
                  <Loader2 className="h-4 w-4 animate-spin mr-1" />
                ) : (
                  <Trash2 className="h-4 w-4 mr-1" />
                )}
                {sg("actions.remove")}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {/* Update Auth Key Dialog */}
        <Dialog open={showUpdateAuthKey} onOpenChange={(open) => {
          setShowUpdateAuthKey(open)
          if (!open) {
            setNewAuthKey("")
            setUpdateAuthKeyError("")
          }
        }}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Key className="h-5 w-5 text-cyan-500" />
                {sg("authKey.update")}
              </DialogTitle>
              <DialogDescription>
                {sg("authKey.description")}
              </DialogDescription>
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
              
              {updateAuthKeyError && (
                <div className="bg-red-500/10 border border-red-500/20 rounded-lg p-3">
                  <p className="text-xs text-red-500">{updateAuthKeyError}</p>
                </div>
              )}
            </div>
            
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" onClick={() => setShowUpdateAuthKey(false)}>
                {t("actions.cancel")}
              </Button>
              <Button
                onClick={handleUpdateAuthKey}
                disabled={updateAuthKeyLoading || !newAuthKey.trim()}
                className="bg-cyan-600 hover:bg-cyan-700"
              >
                {updateAuthKeyLoading ? (
                  <Loader2 className="h-4 w-4 animate-spin mr-2" />
                ) : (
                  <Key className="h-4 w-4 mr-2" />
                )}
                {sg("authKey.updateKey")}
              </Button>
            </div>
          </DialogContent>
        </Dialog>

        {sharedDialogs}
      </>
    )
  }

  // OCI gateways and no LXC one: their cards take the place of this one.
  // Without an official gateway, one can still be deployed next to them.
  if (ociCard) {
    return (
      <>
        {ociCard}
        {!ociBlockingGateway && capabilities.admin && (
          <div>
            <Button
              variant="outline"
              onClick={() => {
                setInstallKind("lxc")
                setShowWizard(true)
              }}
            >
              <ShieldCheck className="h-4 w-4 mr-2" />
              {sg("notInstalled.deploy")}
            </Button>
          </div>
        )}
        {sharedDialogs}
      </>
    )
  }

  // Not installed state
  return (
    <>
      <Card className="border-border bg-card">
        <CardHeader className="pb-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-cyan-500" />
            <CardTitle className="text-base">{sg("title")}</CardTitle>
          </div>
          <CardDescription>{sg("notInstalled.subtitle")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">
            {sg("notInstalled.description")}
          </p>

          {capabilities.admin && (<Button
            onClick={() => {
              setInstallKind("lxc")
              setShowWizard(true)
            }}
            className="bg-cyan-600 hover:bg-cyan-700"
          >
            <ShieldCheck className="h-4 w-4 mr-2" />
            {sg("notInstalled.deploy")}
          </Button>)}
        </CardContent>
      </Card>

      {sharedDialogs}
    </>
  )
}
