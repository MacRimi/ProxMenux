"use client"

import { useEffect, useRef, useState } from "react"
import { getApiUrl, getAuthToken } from "../lib/api-config"
import { useT } from "../lib/i18n/provider"
import { registerShellPrompt, type ShellChallenge } from "../lib/terminal-ws"
import { Button } from "./ui/button"
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./ui/dialog"
import { Input } from "./ui/input"

type Pending = ShellChallenge & { finish: (ticket: string | null) => void }

export function ShellConfirmation() {
  const t = useT()
  const [failed, setFailed] = useState(false)
  const [pending, setPending] = useState<Pending | null>(null)
  const active = useRef<Pending | null>(null)
  useEffect(() => {
    const unregister = registerShellPrompt(challenge => new Promise(resolve => {
      if (!challenge) {
        setFailed(true)
        return resolve(null)
      }
      if (active.current) return resolve(null)
      const request: Pending = { ...challenge, finish(ticket) {
        if (active.current !== request) return
        active.current = null
        setPending(null)
        resolve(ticket)
      } }
      active.current = request
      setPending(request)
    }))
    return () => {
      unregister()
      active.current?.finish(null)
    }
  }, [])

  if (failed) return <Dialog open onOpenChange={setFailed}>
    <DialogContent>
      <DialogTitle>{t("navigation.terminal")}</DialogTitle>
      <DialogDescription>{t("terminal.websocketError")}</DialogDescription>
    </DialogContent>
  </Dialog>
  return pending ? <ConfirmForm request={pending} /> : null
}

function ConfirmForm({ request }: { request: Pending }) {
  const t = useT()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [needsCode, setNeedsCode] = useState(request.requires_totp)

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = new FormData(event.currentTarget)
    setBusy(true)
    setError("")
    try {
      // A refused password must not sign out an otherwise valid session.
      const response = await fetch(getApiUrl("/api/terminal/ticket"), {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${getAuthToken()}` },
        body: JSON.stringify({ shell: true, username: request.username, password: form.get("password"), totp_token: form.get("code") }),
        cache: "no-store",
      })
      const data = await response.json()
      if (response.ok && data.ticket) return request.finish(data.ticket)
      if (response.ok && data.requires_totp) setNeedsCode(true)
      else if (response.status === 429) setError(t("login.tooManyAttempts"))
      else if (data.error === "invalid_credentials") setError(t(needsCode ? "login.invalidTotp" : "login.invalidCredentials"))
      else setError(t("login.loginFailed"))
    } catch {
      setError(t("login.loginFailed"))
    } finally {
      setBusy(false)
    }
  }

  return <Dialog open onOpenChange={open => { if (!open) request.finish(null) }}>
    <DialogContent className="sm:max-w-sm">
      <DialogTitle>{t("navigation.terminal")}</DialogTitle>
      <DialogDescription>{t("login.subtitle")} · {request.username}</DialogDescription>
      <form className="space-y-4" onSubmit={submit}>
        <label className="block">{t("login.password")}
          <Input name="password" type="password" autoComplete="off" autoFocus required />
        </label>
        {needsCode && <label className="block">{t("login.authenticationCode")}
          <Input name="code" autoComplete="one-time-code" required />
        </label>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => request.finish(null)}>{t("actions.cancel")}</Button>
          <Button disabled={busy}>{t("login.signIn")}</Button>
        </div>
      </form>
    </DialogContent>
  </Dialog>
}
