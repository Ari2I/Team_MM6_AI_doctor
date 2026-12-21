import { isRecord } from './contract'

export type Role = 'secretary' | 'admin'
export type User = {
  id: string
  login: string
  role: Role
  is_active: boolean
  must_change_password: boolean
}
export type AuditEvent = {
  id: string
  occurred_at: string
  actor_user_id: string | null
  action: string
  object_type: string
  object_id: string | null
  outcome: string
  ip_address: string | null
  user_agent: string
  details: Record<string, unknown>
}
type Page<T> = { items: T[]; next_cursor: string | null }
export type UserPage = Page<User>
export type AuditPage = Page<AuditEvent>
export type Identity = { user: User; csrf_token: string }
export const invalidResponse = 'Сервер вернул ответ в неподдерживаемом формате.'

function text(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}
const nullable = (value: unknown) => value === null || text(value)

export function parseUser(value: unknown): User {
  if (!isRecord(value) || !text(value.id) || !text(value.login) ||
      (value.role !== 'admin' && value.role !== 'secretary') ||
      typeof value.is_active !== 'boolean' || typeof value.must_change_password !== 'boolean') {
    throw new Error(invalidResponse)
  }
  const { id, login, role, is_active, must_change_password } = value
  return { id, login, role, is_active, must_change_password }
}

export function parseCSRF(value: unknown): string {
  if (!isRecord(value) || !text(value.csrf_token)) throw new Error(invalidResponse)
  return value.csrf_token
}
export function parseIdentity(value: unknown): Identity {
  if (!isRecord(value)) throw new Error(invalidResponse)
  return { user: parseUser(value.user), csrf_token: parseCSRF(value) }
}

function parseEvent(value: unknown): AuditEvent {
  if (!isRecord(value) || !text(value.id) || !text(value.occurred_at) ||
      !Number.isFinite(Date.parse(value.occurred_at)) || !nullable(value.actor_user_id) ||
      !text(value.action) || !text(value.object_type) || !nullable(value.object_id) ||
      !text(value.outcome) || !nullable(value.ip_address) || typeof value.user_agent !== 'string' ||
      !isRecord(value.details)) throw new Error(invalidResponse)
  return value as AuditEvent
}

function parsePage<T>(value: unknown, parse: (item: unknown) => T): Page<T> {
  if (!isRecord(value) || !Array.isArray(value.items) ||
      !(value.next_cursor === null || text(value.next_cursor))) throw new Error(invalidResponse)
  return { items: value.items.map(parse), next_cursor: value.next_cursor }
}
export const parseUserPage = (value: unknown): UserPage => parsePage(value, parseUser)
export const parseAuditPage = (value: unknown): AuditPage => parsePage(value, parseEvent)
