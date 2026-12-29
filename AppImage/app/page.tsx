"use client"

import { useState, useEffect } from "react"
import { LxcFilesPage } from "../components/lxc-files-page"
import { ProxmoxDashboard } from "../components/proxmox-dashboard"
import { ShellConfirmation } from "../components/shell-confirmation"
import { Login } from "../components/login"
import { AuthSetup } from "../components/auth-setup"
import { getApiUrl } from "../lib/api-config"
import { completeOIDCLogin } from "../lib/oidc-login"
import { AccessProvider, FULL_ACCESS, withAreas, type AccessMode, type Capabilities } from "../lib/access"
import { adoptPveSession } from "../components/pve-login"
import { useI18n } from "../lib/i18n/provider"

export default function Home() {
  const { t, setDefaultLanguage } = useI18n()
  const [authStatus, setAuthStatus] = useState<{
    loading: boolean
    authEnabled: boolean
    authConfigured: boolean
    authenticated: boolean
    accessMode: AccessMode
    capabilities: Capabilities
    setupCodeRequired: boolean
    pveAuth: boolean
    localAccount: boolean
    oidcOnly?: boolean
    filesPage?: boolean
    pbs: boolean
  }>({
    loading: true,
    authEnabled: false,
    authConfigured: false,
    authenticated: false,
    accessMode: "password",
    capabilities: FULL_ACCESS,
    setupCodeRequired: false,
    pveAuth: false,
    localAccount: true,
    pbs: false,
  })

  useEffect(() => {
    checkAuthStatus()
  }, [])

  // A Proxmox VE ticket lasts two hours: renew it as the Proxmox VE web
  // interface does, well before it expires.
  useEffect(() => {
    if (!authStatus.authEnabled || !authStatus.authenticated || !authStatus.pveAuth) return
    let cancelled = false
    const renew = async () => {
      const token = localStorage.getItem("proxmenux-auth-token") || ""
      if (!token.startsWith("PVE:")) return
      try {
        const response = await fetch(getApiUrl("/api/auth/pve/renew"), {
          method: "POST", headers: { Authorization: `Bearer ${token}` },
        })
        const data = await response.json().catch(() => ({}))
        // A logout or another tab may have replaced this session during the request.
        if (cancelled || localStorage.getItem("proxmenux-auth-token") !== token) return
        if (response.status === 401) {
          localStorage.removeItem("proxmenux-auth-token")
          setAuthStatus(current => ({ ...current, authenticated: false }))
        } else if (response.ok && typeof data.ticket === "string" && data.ticket.startsWith("PVE:")) {
          localStorage.setItem("proxmenux-auth-token", data.ticket)
        }
      } catch {
        // The next attempt, or the next check of the session, decides.
      }
    }
    const timer = setInterval(renew, 10 * 60 * 1000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [authStatus.authEnabled, authStatus.authenticated, authStatus.pveAuth])

  const checkAuthStatus = async (retried = false): Promise<void> => {
    try {
      await completeOIDCLogin()
      const token = localStorage.getItem("proxmenux-auth-token")
      const response = await fetch(getApiUrl("/api/auth/status"), {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      })

      // 401 here means the token is present but invalid — typically signed
      // under a previous jwt_secret (rotated on AppImage upgrade or fresh
      // install). If we let this fall into the catch below, the dashboard
      // would render and every authenticated component would fire its own
      // 401 in parallel, flooding the backend logs and looping reloads.
      // Drop the dead token and force the Login screen instead.
      if (response.status === 401) {
        try {
          localStorage.removeItem("proxmenux-auth-token")
        } catch {
          // private browsing — best-effort
        }
        setAuthStatus({
          loading: false,
          authEnabled: true,
          authConfigured: true,
          authenticated: false,
          accessMode: "password",
          capabilities: FULL_ACCESS,
          setupCodeRequired: false,
          pveAuth: false,
          localAccount: true,
          pbs: false,
        })
        return
      }

      // Check if response is valid JSON before parsing
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`)
      }

      const contentType = response.headers.get("content-type")
      if (!contentType || !contentType.includes("application/json")) {
        throw new Error("Response is not JSON")
      }

      const data = await response.json()
      setDefaultLanguage(data.default_language)

      // Signed in to the Proxmox web interface of this host: that session
      // signs in here too.
      if (data.pve_auth && data.auth_enabled && !data.authenticated && !retried && await adoptPveSession()) {
        return checkAuthStatus(true)
      }

      const authenticated = data.auth_enabled ? data.authenticated : true

      // Clear the 401 cascade-prevention flag when we successfully end
      // up in the authenticated state. The flag is meant to dedupe a
      // burst of 401s during a single page load; once we've confirmed
      // the user is in, a future 401 (token rotation, restart, etc.)
      // should be allowed to reload again. Without this, a stale flag
      // can prevent the post-2FA dashboard from recovering from any
      // transient 401 and leaves the UI blocked.
      if (authenticated) {
        try {
          sessionStorage.removeItem("proxmenux-auth-401-handled")
        } catch {
          // private browsing — best-effort
        }
      }

      setAuthStatus({
        loading: false,
        authEnabled: data.auth_enabled,
        authConfigured: data.auth_configured,
        authenticated,
        // Require an explicit signed-in PVE admin response, never the
        // compatibility defaults used while authentication is unavailable.
        filesPage: new URLSearchParams(window.location.search).get("view") === "lxc-files"
          && data.product === "pve" && data.auth_enabled === true && authenticated === true
          && (data.access_mode === "password" || data.access_mode === "proxmox")
          && data.capabilities?.admin === true && data.capabilities?.areas?.guests !== false,
        accessMode: data.access_mode || (data.auth_configured ? "password" : "undecided"),
        capabilities: withAreas(data.capabilities),
        setupCodeRequired: !!data.setup_code_required,
        pveAuth: !!data.pve_auth,
        oidcOnly: !!data.oidc_only,
        localAccount: data.local_account ?? !!data.auth_enabled,
        pbs: data.product === "pbs",
      })
    } catch {
      // API not available - assume no auth configured (silent fail, no console error)
      setAuthStatus({
        loading: false,
        authEnabled: false,
        authConfigured: false,
        authenticated: true,
        accessMode: "password",
        capabilities: FULL_ACCESS,
        setupCodeRequired: false,
        pveAuth: false,
        localAccount: true,
        pbs: false,
      })
    }
  }

  const handleAuthComplete = () => {
    checkAuthStatus()
  }

  const handleLoginSuccess = () => {
    checkAuthStatus()
  }

  if (authStatus.loading) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center">
        <div className="flex flex-col items-center gap-4">
          <div className="relative">
            <div className="h-12 w-12 rounded-full border-2 border-muted"></div>
            <div className="absolute inset-0 h-12 w-12 rounded-full border-2 border-transparent border-t-primary animate-spin"></div>
          </div>
          <div className="text-sm font-medium text-foreground">{t("app.loading")}</div>
          <p className="text-xs text-muted-foreground">{t("app.connecting")}</p>
        </div>
      </div>
    )
  }

  // Until someone chooses how to reach the Monitor, only the first-run
  // screen exists: nothing behind it loads.
  if (authStatus.accessMode === "undecided") {
    return (
      <div className="min-h-screen bg-background">
        <AuthSetup onComplete={handleAuthComplete} setupCodeRequired={authStatus.setupCodeRequired} pbs={authStatus.pbs} />
      </div>
    )
  }

  if (authStatus.authEnabled && !authStatus.authenticated) {
    return <Login onLogin={handleLoginSuccess} pveAuth={authStatus.pveAuth} localAccount={authStatus.localAccount}
      oidcOnly={authStatus.oidcOnly} pbs={authStatus.pbs} />
  }

  return (
    <AccessProvider value={{ mode: authStatus.accessMode, capabilities: authStatus.capabilities }}>
      <ShellConfirmation />
      {authStatus.filesPage ? <LxcFilesPage /> : <ProxmoxDashboard />}
    </AccessProvider>
  )
}
