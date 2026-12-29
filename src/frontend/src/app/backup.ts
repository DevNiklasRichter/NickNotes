import { useEffect, useEffectEvent, useRef } from 'react'
import type { NoteBaseBackupResponse } from '../contracts/apiContracts'
import { ApiError, apiRequest } from './apiClient'

const FIRST_CHECK_MS = 60_000
const CHECK_MS = 60 * 60_000
/** Sent by the settings so that switching the weekly backup on makes the first one right away. */
export const BACKUP_SETTINGS_EVENT = 'nicknotes:backup-settings'

export type BackupNotice = { text: string; warning: boolean }

export function requestBackup(backendUrl: string, folder: string, automatic: boolean): Promise<NoteBaseBackupResponse> {
  return apiRequest<NoteBaseBackupResponse>(backendUrl, '/notebase/backup', { method: 'POST', body: JSON.stringify({ folder, automatic }) })
}

export function backupNotice(result: NoteBaseBackupResponse): BackupNotice {
  const skipped = result.skipped ?? []
  if (!skipped.length) return { text: `NoteBase gesichert: ${result.path}`, warning: false }
  const missing = skipped.length === 1 ? `eine Datei war nicht lesbar (${skipped[0]})` : `${skipped.length} Dateien waren nicht lesbar (z. B. ${skipped[0]})`
  return { text: `NoteBase gesichert, aber ${missing}: ${result.path}`, warning: true }
}

type WeeklyBackupOptions = {
  backendUrl: string
  /** The open NoteBase; '' while none is loaded. */
  vaultPath: string
  onDone: (notice: BackupNotice) => void
  onFailed: (message: string) => void
}

/** Weekly backup while NickNotes runs (also hidden in the tray). The backend decides whether one is due. */
export function useWeeklyBackup({ backendUrl, vaultPath, onDone, onFailed }: WeeklyBackupOptions): void {
  const running = useRef(false)
  // A disconnected drive is reported once, not every hour.
  const reported = useRef('')
  const check = useEffectEvent(async () => {
    if (running.current) return
    running.current = true
    try {
      const settings = await window.nicknotes?.getDesktopSettings?.()
      if (!settings?.weeklyBackup || !settings.backupFolder) return
      const result = await requestBackup(backendUrl, settings.backupFolder, true)
      reported.current = ''
      if (result.created) onDone(backupNotice(result))
    } catch (error) {
      // Switching the NoteBase or a starting service is no failed backup; the next round tries again.
      if (!(error instanceof ApiError) || error.status === 0 || error.code === 'session.stale') return
      if (reported.current !== error.message) onFailed(`Wöchentliche Sicherung: ${error.message}`)
      reported.current = error.message
    } finally {
      running.current = false
    }
  })

  useEffect(() => {
    if (!vaultPath || !backendUrl) return
    const run = () => void check()
    const first = window.setTimeout(run, FIRST_CHECK_MS)
    const timer = window.setInterval(run, CHECK_MS)
    window.addEventListener(BACKUP_SETTINGS_EVENT, run)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
      window.removeEventListener(BACKUP_SETTINGS_EVENT, run)
    }
  }, [backendUrl, vaultPath])
}
