import { fetchApi } from "./api-config"

// Allow for cold PVE ticket validation, the guest ACL check and up to
// three more 10 s requests. The overview reads in parallel.
const timeoutMs = {
  log: 35_000,
  rules: 35_000,
  status: 45_000,
  "rule-options": 55_000,
  settings: 55_000,
  objects: 55_000,
}

// Only for GETs. A timeout ends the wait even if fetch ignores cancellation.
// A tab change, close or verified replacement must cancel the timer silently.
export function readGuestFirewall<T>(
  section: keyof typeof timeoutMs, url: string, controller: AbortController, onTimeout: () => void,
) {
  const { signal } = controller
  const timer = window.setTimeout(() => {
    if (signal.aborted) return
    controller.abort()
    onTimeout()
  }, timeoutMs[section])
  const clear = () => window.clearTimeout(timer)
  signal.addEventListener("abort", clear, { once: true })
  return fetchApi<T>(url, { signal }).finally(clear)
}
