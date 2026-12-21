import { expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { App } from '../src/App'
import { card, click, fill, identity, mockApi, signIn, user } from './helpers/accounts'

const unauthorized = () => new Response(null, { status: 401 })
const csrf = () => Response.json({ csrf_token: 'pre' })

it('basic opens upload without requesting a session', () => {
  vi.stubEnv('VITE_AUTH_MODE', 'basic')
  const request = mockApi()
  render(<App/>)
  screen.getByText('Проверить заявку')
  expect(request).not.toHaveBeenCalled()
})

it('uses a single login error, handles 429 and renews pre-auth CSRF', async () => {
  const request = mockApi(unauthorized(), csrf(), unauthorized(), csrf(), new Response(null, { status: 429 }))
  render(<App/>)
  await signIn()
  await screen.findByText('Неверный логин или пароль.')
  await signIn()
  await screen.findByText(/Слишком много попыток/)
  expect(request.mock.calls.filter(([url]) => url === '/auth/csrf')).toHaveLength(2)
})

it('permits only password change and logout until the temporary password is replaced', async () => {
  const request = mockApi(unauthorized(), csrf(), Response.json({ ...identity, user: { ...user, must_change_password: true } }),
    Response.json({ user, csrf_token: 'rotated' }),
    Response.json({ enabled: false, catalog_version: 'ux.1', notice_version: 'pilot-notice.1' }),
    new Response(null, { status: 204 }))
  render(<App/>)
  await signIn()
  await screen.findByText('Смените временный пароль')
  expect(screen.queryByText('Мои заявки')).toBeNull()
  expect(screen.queryByText('Проверить заявку')).toBeNull()
  fill('Временный пароль', 'test')
  fill('Новый пароль', 'replacement-example')
  fill('Повторите новый пароль', 'replacement-example')
  click('Сменить пароль')
  await screen.findByText('Мои заявки')
  click('Выйти')
  await screen.findByText('Вход в систему')
  expect(request.mock.calls[3][0]).toBe('/auth/password/change')
  expect(request.mock.calls[5][0]).toBe('/auth/logout')
  expect(new Headers(request.mock.calls[5][1]?.headers).get('X-CSRF-Token')).toBe('rotated')
  expect(localStorage.length + sessionStorage.length).toBe(0)
})

it('clears diagnoses, card, URL and AI panel on download 401 and ignores a late AI response', async () => {
  history.replaceState(null, '', '?application=test-id')
  let finish!: (r: Response) => void
  const request = mockApi(Response.json(identity), Response.json({ enabled: false, catalog_version: 'ux.1', notice_version: 'pilot-notice.1' }),
    Response.json(card), new Promise(resolve => { finish = resolve }),
    unauthorized(), csrf(), Response.json({ ...identity, user: { ...user, id: '2' } }))
  render(<App/>)
  await screen.findByText('Тестовый диагноз')
  await screen.findByText('Разбор ИИ')
  click('Скачать отчёт Excel')
  await screen.findByText('Вход в систему')
  expect(location.search).toBe('')
  expect(request.mock.calls[3][1]?.signal?.aborted).toBe(true)
  await signIn()
  await screen.findByText('Мои заявки')
  await act(async () => finish(unauthorized()))
  expect(screen.queryByText('Тестовый диагноз')).toBeNull()
  expect(screen.queryByText('Разбор ИИ')).toBeNull()
  screen.getByText('Мои заявки')
})

it('aborts multipart on logout, releases the file and never replays the upload', async () => {
  let finish!: (r: Response) => void
  const request = mockApi(Response.json(identity), Response.json({ enabled: false, catalog_version: 'ux.1', notice_version: 'pilot-notice.1' }),
    new Promise(resolve => { finish = resolve }),
    new Response(null, { status: 204 }), csrf(), Response.json(identity))
  render(<App/>)
  await screen.findByText('Проверить заявку')
  fireEvent.change(document.querySelector('input[type=file]')!, { target: { files: [new File(['test'], 'private.xlsx')] } })
  click('Проверить заявку')
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3))
  click('Выйти')
  await signIn()
  await screen.findByText('Проверить заявку')
  await act(async () => finish(Response.json(card)))
  expect(request.mock.calls[2][1]?.signal?.aborted).toBe(true)
  expect((request.mock.calls[2][1]?.body as FormData).has('file')).toBe(false)
  expect(request.mock.calls.filter(([url]) => url === '/applications')).toHaveLength(1)
  expect(screen.queryByText('private.xlsx')).toBeNull()
  expect(screen.queryByText('Тестовый диагноз')).toBeNull()
})

it('discards the multipart body when the upload itself returns 401', async () => {
  const request = mockApi(Response.json(identity), Response.json({ enabled: false, catalog_version: 'ux.1', notice_version: 'pilot-notice.1' }),
    unauthorized(), csrf(), Response.json(identity))
  render(<App/>)
  await screen.findByText('Проверить заявку')
  fireEvent.change(document.querySelector('input[type=file]')!, { target: { files: [new File(['test'], 'expired.xlsx')] } })
  click('Проверить заявку')
  await screen.findByText('Вход в систему')
  expect((request.mock.calls[2][1]?.body as FormData).has('file')).toBe(false)
  await signIn()
  await screen.findByText('Проверить заявку')
  expect(screen.queryByText('expired.xlsx')).toBeNull()
  expect(request.mock.calls.filter(([url]) => url === '/applications')).toHaveLength(1)
})
