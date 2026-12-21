import { CONTRACT_ERROR, isIssue, isRecord, parseApplicationCard, parseApplicationList } from './contract'
import type { Issue } from './contract'
import { AI_REPORT_ERROR, parseAIReport } from './ai-report-contract'

const baseUrl = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')
export const apiUrl = (path: string) => baseUrl + path
export class RequestError extends Error {
  constructor(message: string, readonly issues: Issue[] = []) { super(message) }
}
// In accounts mode all callers (including AI and downloads) share the same session.
type Transport = (path: string, options: RequestInit, accepted: number[]) => Promise<Response>
let accountTransport: Transport | undefined
export function setAccountTransport(transport?: Transport) {
  accountTransport = transport
}
export async function fetchApi(path: string, options: RequestInit, acceptedStatuses: number[] = []): Promise<Response> {
  if (accountTransport) return accountTransport(path, options, acceptedStatuses)
  let response: Response
  try {
    response = await fetch(apiUrl(path), { credentials: 'include', ...options })
  } catch (error) {
    if (options.signal?.aborted) throw error
    throw new RequestError('Не удалось связаться с сервером. Проверьте соединение и повторите попытку.')
  }
  if (response.status === 401) throw new RequestError('Нужен вход в систему. Выполните вход и повторите запрос.')
  if (!response.ok && !acceptedStatuses.includes(response.status)) {
    const json: unknown = await response.json().catch(() => null)
    const issues = isRecord(json) && Array.isArray(json.errors) ? json.errors.filter(isIssue) : []
    throw new RequestError(issues.length ? 'Сервер не смог выполнить запрос:' : 'Не удалось выполнить запрос. Повторите попытку позднее.', issues)
  }
  return response
}
async function readCard(response: Response) {
  const json: unknown = await response.json().catch(() => { throw new RequestError(CONTRACT_ERROR) })
  return parseApplicationCard(json)
}
export async function listApplications(offset: number, limit: number, signal: AbortSignal) {
  const response = await fetchApi('/applications?limit=' + limit + '&offset=' + offset, { signal })
  return parseApplicationList(await response.json().catch(() => null))
}
export async function loadApplication(id: string, signal: AbortSignal) {
  return readCard(await fetchApi('/applications/' + encodeURIComponent(id), { signal }))
}
export async function loadAIReport(id: string, signal: AbortSignal) {
  const response = await fetchApi('/applications/' + encodeURIComponent(id) + '/ai-report', { signal }, [409])
  if (response.status === 409) return null
  const json: unknown = await response.json().catch(() => { throw new RequestError(AI_REPORT_ERROR) })
  return parseAIReport(json, id)
}
export async function uploadApplication(file: File, signal: AbortSignal, attemptId?: string) {
  const body = new FormData()
  body.set('file', file)
  if (attemptId) body.set('attempt_id', attemptId)
  const clear = () => body.delete('file')
  signal.addEventListener('abort', clear, { once: true })
  try {
    return await readCard(await fetchApi('/applications', { method: 'POST', body, signal }))
  } finally {
    signal.removeEventListener('abort', clear)
  }
}
export async function downloadReport(id: string, signal: AbortSignal): Promise<void> {
  const response = await fetchApi('/applications/' + encodeURIComponent(id) + '/report.xlsx', { signal })
  return saveDownload(response, 'application-' + id + '.xlsx', signal)
}
export async function saveDownload(response: Response, filename: string, signal: AbortSignal) {
  const blob = await response.blob()
  if (signal.aborted) return
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.append(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
