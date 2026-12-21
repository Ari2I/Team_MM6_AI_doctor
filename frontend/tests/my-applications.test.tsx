import { expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { App } from '../src/App'
import { card, click, entry, identity, mockApi } from './helpers/accounts'

it('opens a saved application from the current user list and downloads the report', async () => {
  const request = mockApi(Response.json(identity), Response.json([entry]), Response.json(card),
    new Response(null, { status: 409 }), new Response('xlsx'))
  const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  vi.stubGlobal('URL', class extends URL { static createObjectURL() { return 'blob:test' } static revokeObjectURL() {} })
  render(<App/>)
  await screen.findByText('Мои заявки')
  click('Мои заявки')
  await screen.findByText('test.xlsx')
  click('Открыть заявку')
  await screen.findByText('Тестовый диагноз')
  click('Скачать отчёт Excel')
  await waitFor(() => expect(download).toHaveBeenCalledOnce())
  expect(request.mock.calls.map(([url]) => url)).toEqual(['/auth/me', '/applications?limit=21&offset=0',
    '/applications/test-id', '/applications/test-id/ai-report', '/applications/test-id/report.xlsx'])
})
