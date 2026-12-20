import { useEffect, useState } from 'react'
import { audit, exportAudit } from '../auth-api'
import type { Filters } from '../auth-api'
import type { AuditEvent } from '../auth-contract'
import { useAdminRequest } from './useAdminRequest'

function parameters(form: HTMLFormElement): Filters {
  const fields = new FormData(form)
  const result: Filters = {}
  for (const key of ['from', 'to', 'action', 'outcome', 'actor_user_id'] as const) {
    const value = String(fields.get(key) ?? '').trim()
    if (value) result[key] = key === 'from' || key === 'to' ? new Date(value).toISOString() : value
  }
  return result
}

export function AdminAudit() {
  const [rows, setRows] = useState<AuditEvent[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [filters, setFilters] = useState<Filters>({})
  const { busy, error, run } = useAdminRequest()

  async function load(signal: AbortSignal, params: Filters, after?: string) {
    if (!after) {
      setCursor(null)
      setRows([])
      setFilters(params)
    }
    const page = await audit(params, signal, after)
    if (signal.aborted) return
    setRows(previous => after ? [...previous, ...page.items] : page.items)
    setCursor(page.next_cursor)
  }
  useEffect(() => { void run(signal => load(signal, {})) }, [run])

  return <section className="card account-list">
    <h1>Журнал аудита</h1>
    <form onSubmit={event => {
      event.preventDefault()
      const params = parameters(event.currentTarget)
      const download = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'export'
      void run(async signal => {
        const { from, to, actor_user_id, action, outcome } = params
        if (from && to && from > to) throw new Error('Начало периода позже окончания.')
        if (!download) return load(signal, params)
        if (!from || !to) throw new Error('Для экспорта укажите начало и конец периода.')
        if (actor_user_id || action || outcome) throw new Error('Для экспорта оставьте только фильтр по времени.')
        await exportAudit(from, to, signal)
      })
    }}>
      <fieldset className="account-fields" disabled={busy}>
        <label>С<input type="datetime-local" name="from"/></label>
        <label>По<input type="datetime-local" name="to"/></label>
        <label>Действие<input name="action" maxLength={64} placeholder="login.success"/></label>
        <label>ID пользователя<input name="actor_user_id" placeholder="UUID"/></label>
        <label>Исход<input name="outcome" maxLength={32} placeholder="success"/></label>
        <button className="button primary">Применить</button>
        <button className="button secondary" value="export">Скачать JSONL</button>
      </fieldset>
    </form>
    <small>Время местное. Экспорт учитывает только период до 31 дня и содержит до 10 000 событий.</small>
    {error && <p role="alert" className="field-error">{error}</p>}
    {rows.map(item => <div className="account-row" key={item.id}>
      <div><strong>{item.action}</strong> · {item.outcome}
        <small>{new Date(item.occurred_at).toLocaleString('ru-RU')} · Пользователь {item.actor_user_id ?? '—'}</small>
        <small>Объект {item.object_type} {item.object_id}</small>
        <small>IP {item.ip_address ?? '—'} · User-Agent {item.user_agent || '—'}</small>
        {Object.keys(item.details).length > 0 && <small>{JSON.stringify(item.details)}</small>}
      </div>
    </div>)}
    {busy && <p role="status">Загрузка…</p>}
    {!busy && !error && !rows.length && <p>Событий за выбранный период нет.</p>}
    {cursor && <button className="button secondary" disabled={busy}
      onClick={() => run(signal => load(signal, filters, cursor))}>Ещё события</button>}
  </section>
}
