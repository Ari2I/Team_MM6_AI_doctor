import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchApi, uploadApplication } from '../src/api'
import { login, me, patchUser } from '../src/auth-api'
import { parseAuditPage, parseIdentity, parseUserPage } from '../src/auth-contract'
import { connectSession, resetSession, sessionSignal } from '../src/auth-session'
import { parseApplicationList } from '../src/contract'

const user = { id: '1', login: 'demo', role: 'secretary', is_active: true, must_change_password: false }
const request = vi.fn<typeof fetch>()
const expired = vi.fn()
let disconnect: () => void
beforeEach(() => {
  request.mockReset()
  expired.mockClear()
  vi.stubGlobal('fetch', request)
  disconnect = connectSession(expired, vi.fn())
})
afterEach(() => disconnect())

it('uses pre-auth CSRF and the rotated token for PATCH and multipart, never on GET', async () => {
  request.mockResolvedValueOnce(Response.json({ csrf_token: 'pre' }))
    .mockResolvedValueOnce(Response.json({ user, csrf_token: 'current' }))
    .mockResolvedValueOnce(Response.json(user))
    .mockResolvedValueOnce(new Response(null, { status: 403 }))
  resetSession((await login('demo', 'example', sessionSignal())).csrf_token)
  await patchUser('1', { is_active: true }, sessionSignal())
  await expect(uploadApplication(new File([], 'test.xlsx'), sessionSignal())).rejects.toThrow('Недостаточно прав')
  expect(request.mock.calls.map(([url, init]) => [url, init?.credentials, new Headers(init?.headers).get('X-CSRF-Token')]))
    .toEqual([['/auth/csrf', 'include', null], ['/auth/login', 'include', 'pre'],
      ['/auth/users/1', 'include', 'current'], ['/applications', 'include', 'current']])
  expect(request.mock.calls[3][1]?.body).toBeInstanceOf(FormData)
  expect(new Headers(request.mock.calls[3][1]?.headers).has('Content-Type')).toBe(false)
  for (const [, options] of request.mock.calls.slice(1)) {
    expect(options).toMatchObject({ mode: 'same-origin', referrerPolicy: 'strict-origin', redirect: 'error' })
  }
})

it('accepts the ADR /me shape and refreshes CSRF', async () => {
  request.mockResolvedValueOnce(Response.json(user)).mockResolvedValueOnce(Response.json({ csrf_token: 'new' }))
  expect(await me(sessionSignal())).toEqual({ user, csrf_token: 'new' })
})

it.each([[403, 'Недостаточно прав'], [404, 'Заявка не найдена'], [503, 'Сервис временно недоступен'],
  [429, 'Повторите попытку позже']] as const)('handles %s without leaking details', async (status, message) => {
  request.mockResolvedValueOnce(new Response('internal', { status }))
  await expect(fetchApi('/applications/1', {})).rejects.toThrow(message)
})

it('ignores late 401 after switching identity', async () => {
  request.mockResolvedValueOnce(new Response(null, { status: 401 }))
  const previous = fetchApi('/applications/1', {})
  resetSession()
  await expect(previous).rejects.toMatchObject({ name: 'AbortError' })
  expect(expired).not.toHaveBeenCalled()
})

it('rejects malformed pages, nested fields, role, token and errors', async () => {
  expect(() => parseIdentity({ user, csrf_token: 1 })).toThrow()
  expect(() => parseUserPage({ items: [{ ...user, role: 'root' }], next_cursor: null })).toThrow()
  expect(() => parseUserPage({ items: [user], next_cursor: 2 })).toThrow()
  expect(() => parseAuditPage({ items: [{ user_agent: {} }], next_cursor: null })).toThrow()
  expect(() => parseApplicationList([{}])).toThrow()
  request.mockResolvedValueOnce(Response.json({ errors: [{ message: 'invalid' }] }, { status: 422 }))
  await expect(fetchApi('/applications', {})).rejects.toMatchObject({ issues: [] })
})
