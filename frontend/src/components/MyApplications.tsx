import { useEffect, useState } from 'react'
import type { ApplicationEntry } from '../contract'
import { listApplications } from '../api'
import { errorText } from '../auth-session'

const status = { uploaded: 'Загружена', parsed: 'Обрабатывается', analyzed: 'Проверена', error: 'Ошибка' }
const size = 20

export function MyApplications({ open }: { open: (id: string) => void }) {
  const [rows, setRows] = useState<ApplicationEntry[]>([])
  const [offset, setOffset] = useState(0)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setBusy(true)
    setError('')
    listApplications(offset, size + 1, signal).then(items => {
      if (!signal.aborted) setRows(items)
    }).catch(err => {
      if (!signal.aborted) setError(errorText(err))
    }).finally(() => { if (!signal.aborted) setBusy(false) })
    return () => controller.abort()
  }, [offset])

  return <section className="card account-list">
    <h1>Мои заявки</h1>
    {busy ? <p role="status">Загрузка…</p> : error ? <p role="alert">{error}</p> : <>
      {!rows.length && <p>Заявок пока нет.</p>}
      {rows.slice(0, size).map(item => <div className="account-row" key={item.id}>
        <div><strong>{item.filename}</strong>
          <small>{new Date(item.created_at).toLocaleString('ru-RU')} · {status[item.status]}</small>
        </div>
        <button className="button secondary" onClick={() => open(item.id)}>Открыть заявку</button>
      </div>)}
    </>}
    <div className="actions">
      {offset > 0 && <button className="button secondary" disabled={busy} onClick={() => setOffset(offset - size)}>Назад</button>}
      {!error && rows.length > size && <button className="button secondary" disabled={busy} onClick={() => setOffset(offset + size)}>Далее</button>}
    </div>
  </section>
}
