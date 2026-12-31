import { fetchApi } from './api-config'

export interface GuestBackup {
  volid: string
  storage: string
  type: string
  size: number
  size_human: string
  timestamp: number
  date: string
  notes?: string
  protected?: boolean
  verification?: "ok" | "failed" | "unknown"
}

export type BackupChanges = Record<"added" | "modified" | "removed", string[]>
type BackupRef = Pick<GuestBackup, "storage" | "type" | "volid">

export async function compareGuestBackup(
  vmid: number, backup: BackupRef, signal: AbortSignal, target?: BackupRef,
): Promise<BackupChanges> {
  const query = new URLSearchParams({ kind: backup.type, storage: backup.storage, volid: backup.volid })
  if (target) {
    if (!target.storage || !target.volid || target.type !== backup.type || target.volid === backup.volid) {
      throw new Error("comparisonUnavailable")
    }
    query.set("target_storage", target.storage)
    query.set("target_volid", target.volid)
  }
  const result = await fetchApi<BackupChanges>(`/api/vms/${vmid}/backups/compare?${query}`, { signal })
  // An incomplete response must never appear as an unchanged configuration.
  for (const keys of [result.added, result.modified, result.removed]) {
    if (!Array.isArray(keys) || keys.some(key => typeof key !== "string" || !key)) throw new Error("comparisonUnavailable")
  }
  return result
}

export interface PackageEvent { time: string; action: string; package: string }

export async function packageHistory(vmid: number, backup: GuestBackup, signal: AbortSignal) {
  const query = new URLSearchParams({ storage: backup.storage, volid: backup.volid })
  if (backup.type === "qemu") query.set("kind", "qemu")
  const data = await fetchApi<{ timestamp: number; events: PackageEvent[] }>(
    `/api/vms/${vmid}/backups/packages?${query}`, { signal })
  if (data.timestamp !== backup.timestamp || !Array.isArray(data.events) || data.events.length > 200 ||
      data.events.some(event => !event || typeof event.time !== "string" || typeof event.package !== "string" ||
        !["install", "upgrade", "remove", "purge"].includes(event.action))) throw new Error("historyUnavailable")
  return data.events
}

export interface FileHistory {
  timestamp: number
  limited: boolean
  files: { path: string; modified: number }[]
}

export async function changedFiles(vmid: number, backup: GuestBackup, signal: AbortSignal) {
  const query = new URLSearchParams({ storage: backup.storage, volid: backup.volid })
  if (backup.type === "qemu") query.set("kind", "qemu")
  const data = await fetchApi<FileHistory>(`/api/vms/${vmid}/backups/changed-files?${query}`, { signal })
  if (data.timestamp !== backup.timestamp || typeof data.limited !== "boolean" ||
      !Array.isArray(data.files) || data.files.length > 100 ||
      data.files.some(item => !item || typeof item.path !== "string" || !item.path.startsWith("/etc/") ||
        !Number.isSafeInteger(item.modified) || item.modified <= backup.timestamp ||
        !Number.isFinite(new Date(item.modified * 1000).getTime()))) throw new Error("historyUnavailable")
  return data
}

export interface BackupDeletionResult {
  volid: string
  status: 'deleted' | 'pending' | 'unconfirmed'
  task?: string
  error?: string
}

// Exposed separately so callers can invalidate their inventory even after a
// lost POST response. Never retry the destructive request automatically.
export async function deleteGuestBackups(vmid: number, backups: GuestBackup[]): Promise<BackupDeletionResult[]> {
  const response = await fetchApi<{ results: BackupDeletionResult[] }>(`/api/vms/${vmid}/backups/delete`, {
    method: 'POST',
    body: JSON.stringify({ confirm: true, backups: backups.map(({ volid, storage }) => ({ volid, storage })) }),
    // Up to 20 archives, checked first and then deleted four at a time.
    signal: AbortSignal.timeout(300_000),
  })
  if (!Array.isArray(response.results) || response.results.length !== backups.length ||
      response.results.some((result, index) => result.volid !== backups[index].volid ||
        !['deleted', 'pending', 'unconfirmed'].includes(result.status))) throw new Error('deletionUnconfirmed')

  return Promise.all(response.results.map(async result => {
    if (result.status !== 'pending' || !result.task) return result
    const deadline = Date.now() + 120_000
    let failures = 0
    while (Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 1500))
      try {
        const status = await fetchApi<BackupDeletionResult>(
          `/api/vms/${vmid}/backups/delete-status?task=${encodeURIComponent(result.task!)}`,
          { signal: AbortSignal.timeout(10_000) },
        )
        if (status.volid !== result.volid || !['deleted', 'pending', 'unconfirmed'].includes(status.status)) break
        if (status.status !== 'pending') return status
        failures = 0
      } catch {
        if (++failures >= 3) break
      }
    }
    return { ...result, status: 'unconfirmed', error: 'deletionUnconfirmed' }
  }))
}
