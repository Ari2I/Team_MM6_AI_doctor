import { fetchApi } from './api'

export type PilotConfig = { enabled: boolean, catalog_version: 'ux.1', notice_version: string }
export type PilotAttempt = { id: string, pilot_id: string, example_code: string, example_version: string, retry_of: string | null }
export type PilotEvent = {
  event_id: string
  attempt_id: string
  catalog_version: 'ux.1'
  event_name: string
  source: 'frontend'
  sequence_no: number
  status?: string
  reason_code?: string
  duration_ms?: number
  payload?: Record<string, unknown>
}

export async function pilotConfig(signal: AbortSignal): Promise<PilotConfig> {
  const response = await fetchApi('/pilot/config', { signal })
  return await response.json() as PilotConfig
}

export async function createPilotAttempt(
  body: { pilot_id: string, example_code: string, example_version: string }, signal: AbortSignal,
): Promise<PilotAttempt> {
  const response = await fetchApi('/pilot/attempts', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
  })
  return await response.json() as PilotAttempt
}

export async function sendPilotEvents(events: PilotEvent[], signal: AbortSignal): Promise<void> {
  await fetchApi('/pilot/events', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ events }), signal,
  })
}
