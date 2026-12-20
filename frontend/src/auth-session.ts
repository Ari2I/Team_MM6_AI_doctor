import { RequestError, setAccountTransport } from './api'
import { isIssue, isRecord } from './contract'
import type { Issue } from './contract'
import { parseCSRF } from './auth-contract'

export class AccountError extends RequestError {
  constructor(readonly status: number, message: string, readonly code?: string, issues?: Issue[]) {
    super(message, issues)
  }
}
export function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Не удалось выполнить запрос.'
}

const messages: Record<string, string> = {
  csrf_failed: 'Обновите страницу и повторите действие.',
  must_change_password: 'Сначала смените временный пароль.',
  password_policy: 'Пароль не соответствует требованиям.',
  current_password_invalid: 'Неверный текущий пароль.',
  login_exists: 'Этот логин уже занят.',
  last_admin: 'Должен остаться хотя бы один активный администратор.',
}

function failure(path: string, status: number, value: unknown): AccountError {
  const issues: Issue[] = isRecord(value) && Array.isArray(value.errors) && value.errors.every(isIssue)
    ? value.errors : []
  const code = issues[0]?.code
  const application = path.startsWith('/applications')
  let message = 'Не удалось выполнить запрос. Повторите попытку позднее.'
  if (status === 503) message = 'Сервис временно недоступен. Повторите попытку позже.'
  else if (status === 429) message = 'Слишком много попыток. Повторите попытку позже.'
  else if (status === 401) message = path === '/auth/login' ? 'Неверный логин или пароль.' : 'Требуется вход в систему.'
  else if (status === 404) message = application ? 'Заявка не найдена.' : 'Запрошенный ресурс не найден.'
  else if (code && Object.hasOwn(messages, code)) message = messages[code]
  else if (status === 403) message = 'Недостаточно прав.'
  else if (application && status < 500 && issues.length) {
    return new AccountError(status, 'Сервер не смог выполнить запрос.', code, issues)
  } else if (status === 422) message = 'Проверьте заполнение полей.'
  return new AccountError(status, message, code)
}

// Each identity gets a new controller. A late 401 must never log out the next identity.
let lifetime = new AbortController()
let token = ''
export function resetSession(csrf = '') {
  lifetime.abort()
  lifetime = new AbortController()
  token = csrf
}
export function cancelWork() { resetSession(token) }
export function sessionSignal() { return lifetime.signal }

export function connectSession(onExpired: () => void, onPasswordRequired: () => void) {
  async function send(path: string, options: RequestInit, accepted: number[]): Promise<Response> {
    const signal = options.signal ? AbortSignal.any([lifetime.signal, options.signal]) : lifetime.signal
    signal.throwIfAborted()
    const headers = new Headers(options.headers)
    if (!['GET', 'HEAD'].includes(options.method ?? 'GET')) {
      if (!token) {
        const response = await send('/auth/csrf', { signal }, [])
        const data: unknown = await response.json().catch(() => null)
        signal.throwIfAborted()
        token = parseCSRF(data)
      }
      headers.set('X-CSRF-Token', token)
    }
    const body = options.body
    const clearFile = () => { if (body instanceof FormData) body.delete('file') }
    signal.addEventListener('abort', clearFile, { once: true })
    let response: Response
    try {
      // The page's no-referrer policy can turn Origin into "null" on POST/PATCH.
      // Keep the origin for CSRF validation without sending the application URL.
      response = await fetch(path, { ...options, headers, signal, credentials: 'include',
        mode: 'same-origin', referrerPolicy: 'strict-origin', cache: 'no-store', redirect: 'error' })
    } catch {
      signal.throwIfAborted()
      throw new RequestError('Не удалось связаться с сервером. Проверьте соединение и повторите попытку.')
    } finally {
      signal.removeEventListener('abort', clearFile)
      clearFile()
    }
    signal.throwIfAborted()
    if (response.ok || accepted.includes(response.status)) return response
    const data: unknown = response.status === 401 ? null : await response.json().catch(() => null)
    signal.throwIfAborted()
    const error = failure(path, response.status, data)
    if (response.status === 401 && path !== '/auth/login') onExpired()
    if (error.code === 'must_change_password') onPasswordRequired()
    if (error.code === 'csrf_failed' || path === '/auth/login') token = ''
    throw error
  }
  setAccountTransport(send)
  return () => {
    resetSession()
    setAccountTransport()
  }
}
