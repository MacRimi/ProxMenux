import { fetchApi } from "./api-config"

export interface UpgradablePackage {
  name: string
  installed: string
  version: string
  origin: string
}

export interface HostUpdatesCheckResult {
  count: number
  packages: UpgradablePackage[]
}

interface HostUpdatesCheckStatus {
  state: "running" | "done" | "failed"
  error?: string | null
  count?: number
  packages?: UpgradablePackage[]
}

export type HostUpdatesCheckFailure = Error & { detail?: string | null; status?: number }

const POLL_MS = 2000
const DEADLINE_MS = 5 * 60_000

// Explicit action: refresh the host's package lists and count its updates
// again. The backend owns the job even if the browser closes; nothing is
// installed.
export async function refreshCheckHostUpdates(): Promise<HostUpdatesCheckResult> {
  const job = await fetchApi<{ job_id: string }>("/api/system/updates/refresh-check", { method: "POST" })
  const deadline = Date.now() + DEADLINE_MS
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS))
    const result = await fetchApi<HostUpdatesCheckStatus>(`/api/system/updates/refresh-check/${job.job_id}`)
    if (result.state === "failed") {
      const failure: HostUpdatesCheckFailure = new Error("checkFailed")
      failure.detail = result.error ?? null
      throw failure
    }
    if (result.state === "done") return { count: result.count ?? 0, packages: result.packages ?? [] }
  }
  throw new Error("checkStillRunning")
}
