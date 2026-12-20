import { afterEach, vi } from 'vitest'
import { cleanup, fireEvent, screen } from '@testing-library/react'

export const user = { id: '1', login: 'demo', role: 'secretary', is_active: true, must_change_password: false }
export const identity = { user, csrf_token: 'test' }
export const entry = { id: 'test-id', filename: 'test.xlsx', status: 'analyzed', requires_review: true,
  created_at: '2026-12-01T12:00:00Z' }
export const card = { application: entry, items: [], diagnoses: ['Тестовый диагноз'], issues: [], disclaimer: 'Рекомендация' }
export function mockApi(...responses: (Response | Promise<Response>)[]) {
  const request = vi.fn<typeof fetch>()
  responses.forEach(response => request.mockImplementationOnce(async () => response))
  vi.stubGlobal('fetch', request)
  return request
}
export const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
export const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } })
export async function signIn() {
  await screen.findByText('Вход в систему')
  fill('Логин', 'demo')
  fill('Пароль', 'test')
  click('Войти')
}
afterEach(() => {
  cleanup()
  vi.unstubAllEnvs()
  history.replaceState(null, '', '/')
})
