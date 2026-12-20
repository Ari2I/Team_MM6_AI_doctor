import { fetchApi, saveDownload } from './api'
import { isRecord } from './contract'
import { invalidResponse, parseAuditPage, parseCSRF, parseIdentity, parseUser, parseUserPage } from './auth-contract'
import type { Identity, Role } from './auth-contract'

async function json(path: string, signal: AbortSignal, body?: object, method = body ? 'POST' : 'GET') {
  const response = await fetchApi('/auth/' + path, { method, signal,
    ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  const value: unknown = await response.json().catch(() => null)
  signal.throwIfAborted()
  return value
}

export async function me(signal: AbortSignal): Promise<Identity> {
  const value = await json('me', signal)
  // The deployed /me rotates CSRF. ADR 0001 also describes a bare User.
  if (isRecord(value) && 'user' in value) return parseIdentity(value)
  const user = parseUser(value)
  return { user, csrf_token: parseCSRF(await json('csrf', signal)) }
}
export async function login(login: string, password: string, signal: AbortSignal) {
  return parseIdentity(await json('login', signal, { login, password }))
}
export async function changePassword(current_password: string, new_password: string, signal: AbortSignal) {
  return parseIdentity(await json('password/change', signal, { current_password, new_password }))
}
async function postEmpty(path: string, signal: AbortSignal, body?: object) {
  const response = await fetchApi('/auth/' + path, { method: 'POST', signal,
    ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) })
  if (response.status !== 204) throw new Error(invalidResponse)
}
export const logout = (signal: AbortSignal) => postEmpty('logout', signal)

function page(params: URLSearchParams, cursor?: string) {
  params.set('limit', '50')
  if (cursor) params.set('cursor', cursor)
  return params.toString()
}
export async function users(signal: AbortSignal, cursor?: string) {
  return parseUserPage(await json('users?' + page(new URLSearchParams(), cursor), signal))
}
export async function createUser(login: string, role: Role, temporary_password: string, signal: AbortSignal) {
  return parseUser(await json('users', signal, { login, role, temporary_password }))
}
export async function patchUser(id: string, patch: { role: Role } | { is_active: boolean }, signal: AbortSignal) {
  return parseUser(await json('users/' + encodeURIComponent(id), signal, patch, 'PATCH'))
}
export function userAction(id: string, action: 'unlock' | 'sessions/revoke-all' | 'reset-password',
  signal: AbortSignal, temporary_password?: string) {
  return postEmpty('users/' + encodeURIComponent(id) + '/' + action, signal,
    action === 'reset-password' ? { temporary_password } : undefined)
}
export type Filters = Partial<Record<'from' | 'to' | 'actor_user_id' | 'action' | 'outcome', string>>
export async function audit(filters: Filters, signal: AbortSignal, cursor?: string) {
  return parseAuditPage(await json('audit?' + page(new URLSearchParams(filters), cursor), signal))
}
// A4 supports only a time range and limit for the JSONL stream.
export async function exportAudit(from: string, to: string, signal: AbortSignal) {
  const params = new URLSearchParams({ from, to, limit: '10000' })
  const response = await fetchApi('/auth/audit/export?' + params, { signal })
  if (response.headers.get('Content-Type')?.split(';')[0] !== 'application/x-ndjson') throw new Error(invalidResponse)
  await saveDownload(response, 'audit.jsonl', signal)
}
