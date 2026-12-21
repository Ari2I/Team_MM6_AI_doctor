import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { App } from '../src/App'
import { click, fill, identity, mockApi, user } from './helpers/accounts'

const admin = { ...identity, user: { ...user, id: '2', login: 'operator', role: 'admin' } }
const page = () => Response.json({ items: [user], next_cursor: null })

it('keeps applications out of admin UI including bookmarked URLs and manages users', async () => {
  history.replaceState(null, '', '?application=test-id')
  const request = mockApi(Response.json(admin), page(), Response.json(user, { status: 201 }), page(),
    Response.json(user), page(), Response.json(user), page(), ...Array.from({ length: 3 }, () =>
      [new Response(null, { status: 204 }), page()]).flat())
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  render(<App/>)
  await screen.findByText('demo')
  expect(location.search).toBe('')
  expect(screen.queryByText('Мои заявки')).toBeNull()
  expect(screen.queryByText('Проверить заявку')).toBeNull()
  fireEvent.click(screen.getByText('Создать пользователя'))
  fill('Логин', 'new-user')
  const form = screen.getByLabelText('Логин').closest('form')!
  fireEvent.change(within(form).getByLabelText('Временный пароль'), { target: { value: 'temporary-example' } })
  click('Создать')
  await screen.findByText('Изменения сохранены.')
  fireEvent.click(screen.getByText('Управление · demo'))
  for (const label of ['Отключить', 'Назначить роль «Администратор»', 'Разблокировать', 'Отозвать сессии', 'Сбросить пароль']) {
    if (label === 'Сбросить пароль') {
      const reset = screen.getByText(label).closest('form')!
      fireEvent.change(within(reset).getByLabelText('Временный пароль'), { target: { value: 'temporary-example' } })
    }
    click(label)
    await screen.findByText('Изменения сохранены.')
    await waitFor(() => expect(screen.queryByText('Загрузка…')).toBeNull())
  }
  expect(request.mock.calls.filter(([url]) => String(url).startsWith('/applications'))).toHaveLength(0)
  const writes = request.mock.calls.filter(([, options]) => options?.method !== 'GET')
  expect(writes.map(([url]) => url)).toEqual(['/auth/users', '/auth/users/1', '/auth/users/1',
    '/auth/users/1/unlock', '/auth/users/1/sessions/revoke-all', '/auth/users/1/reset-password'])
  expect(writes.every(([, options]) => new Headers(options?.headers).get('X-CSRF-Token') === 'test')).toBe(true)
  expect(writes[1][1]?.body).toBe('{"is_active":false}')
  expect(writes[2][1]?.body).toBe('{"role":"admin"}')
})

it('escapes audit data, keeps filters on pagination and downloads JSONL with credentials', async () => {
  const event = { id: '1', actor_user_id: null, occurred_at: '2026-01-01T00:00:00Z', action: 'login.failure',
    object_type: 'user', object_id: null, outcome: 'denied', ip_address: null,
    user_agent: '<img src=x onerror=alert(1)>', details: { code: '<script>test</script>' } }
  const events = { items: [event], next_cursor: 'a+b' }
  const request = mockApi(Response.json(admin), page(), Response.json(events), Response.json(events),
    Response.json({ items: [], next_cursor: null }),
    new Response('{}', { headers: { 'Content-Type': 'application/x-ndjson' } }))
  const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  vi.stubGlobal('URL', class extends URL { static createObjectURL() { return 'blob:test' } static revokeObjectURL() {} })
  render(<App/>)
  await screen.findByText('demo')
  click('Журнал аудита')
  await screen.findByText(/<img src=x/)
  expect(document.querySelector('img,script')).toBeNull()
  fill('Действие', 'login.failure')
  fill('С', '2026-01-01T00:00')
  fill('По', '2026-01-02T00:00')
  click('Применить')
  await screen.findByText('Ещё события')
  click('Ещё события')
  await waitFor(() => expect(screen.queryByText('Загрузка…')).toBeNull())
  expect(request.mock.calls[4][0]).toContain('cursor=a%2Bb')
  expect(request.mock.calls[4][0]).toContain('action=login.failure')
  click('Скачать JSONL')
  await screen.findByText(/оставьте только фильтр/)
  fill('Действие', '')
  click('Скачать JSONL')
  await waitFor(() => expect(download).toHaveBeenCalledOnce())
  expect(request.mock.calls[5][0]).toMatch(/^\/auth\/audit\/export\?from=.*&to=/)
  expect(request.mock.calls[5][1]?.credentials).toBe('include')
})
