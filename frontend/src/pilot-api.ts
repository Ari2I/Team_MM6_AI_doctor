import { fetchApi } from './api'

export type PilotConfig = {
  enabled: boolean, catalog_version: 'ux.1', notice_version: string, retention_days: number
}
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
export type PilotEventLogger = (eventName: string, payload?: Record<string, unknown>) => void

export async function pilotConfig(signal: AbortSignal): Promise<PilotConfig> {
  const response = await fetchApi('/pilot/config', { signal })
  return await response.json() as PilotConfig
}

export async function createPilotAttempt(
  body: { pilot_id: string, example_code: string, example_version: string, retry_of?: string }, signal: AbortSignal,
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

export async function submitPilotEvaluation(value: {
  applicationId: string, attemptId?: string | null, exampleCode: string, exampleVersion: string,
  pairCode: string, itemId: string, diagnosisId: string, phase: 'independent' | 'shown' | 'after_view',
  category?: string, rating?: number, aCitationExplicit?: string, seenBefore?: boolean
}, signal: AbortSignal): Promise<void> {
  await fetchApi('/applications/' + encodeURIComponent(value.applicationId) + '/pilot-evaluations', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      attempt_id: value.attemptId, example_code: value.exampleCode, example_version: value.exampleVersion,
      pair_code: value.pairCode, item_id: value.itemId, diagnosis_id: value.diagnosisId,
      phase: value.phase, category: value.category, rating: value.rating,
      a_citation_explicit: value.aCitationExplicit, seen_before: value.seenBefore,
    }), signal,
  })
}

export async function submitPilotCompletion(value: {
  attemptId: string, exampleCode: string, exampleVersion: string,
  helped?: string, completionStage?: string, rating?: number
}, signal: AbortSignal): Promise<void> {
  await fetchApi('/pilot/completions', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      attempt_id: value.attemptId, example_code: value.exampleCode, example_version: value.exampleVersion,
      helped: value.helped, completion_stage: value.completionStage, rating: value.rating,
    }), signal,
  })
}
