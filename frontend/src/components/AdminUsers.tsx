import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { createUser, patchUser, userAction, users } from '../auth-api'
import type { Role, User } from '../auth-contract'
import { useAdminRequest } from './useAdminRequest'

const roles = { secretary: 'Секретарь', admin: 'Администратор' }
function TemporaryPassword() {
  return <label>Временный пароль
    <input type="password" autoComplete="new-password" name="temporary_password" required minLength={15} maxLength={128}/>
  </label>
}

export function AdminUsers() {
  const [rows, setRows] = useState<User[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const { busy, error, run } = useAdminRequest()

  async function load(signal: AbortSignal, after?: string) {
    const page = await users(signal, after)
    if (signal.aborted) return
    setRows(previous => after ? [...previous, ...page.items] : page.items)
    setCursor(page.next_cursor)
  }
  useEffect(() => { void run(signal => load(signal)) }, [run])

  function update(action: (signal: AbortSignal) => Promise<unknown>, form?: HTMLFormElement) {
    setNotice('')
    void run(async signal => {
      await action(signal)
      if (signal.aborted) return
      form?.reset()
      setNotice('Изменения сохранены.')
      await load(signal)
    })
  }
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    update(signal => createUser(String(data.get('login')), data.get('role') as Role,
      String(data.get('temporary_password')), signal), event.currentTarget)
  }
  function reset(event: FormEvent<HTMLFormElement>, user: User) {
    event.preventDefault()
    const password = String(new FormData(event.currentTarget).get('temporary_password'))
    if (window.confirm('Сбросить пароль и завершить все сеансы пользователя ' + user.login + '?')) {
      update(signal => userAction(user.id, 'reset-password', signal, password), event.currentTarget)
    }
  }

  return <section className="card account-list">
    <h1>Пользователи</h1>
    <details>
      <summary>Создать пользователя</summary>
      <form onSubmit={create}>
        <fieldset className="account-fields" disabled={busy}>
          <label>Логин<input name="login" autoComplete="off" required minLength={3} maxLength={64}
            pattern="[A-Za-z0-9._\-]+" title="Латинские буквы, цифры, точка, дефис и подчёркивание"/></label>
          <label>Роль<select name="role"><option value="secretary">Секретарь</option><option value="admin">Администратор</option></select></label>
          <TemporaryPassword/>
          <button className="button primary">Создать</button>
        </fieldset>
      </form>
    </details>
    {error && <p role="alert" className="field-error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {busy && <p role="status">Загрузка…</p>}
    {rows.map(user => {
      const role = user.role === 'admin' ? 'secretary' : 'admin'
      return <div key={user.id} className="account-row">
        <div><strong>{user.login}</strong> · {roles[user.role]}
          <small>{user.is_active ? 'Активен' : 'Отключён'}{user.must_change_password && ' · Требуется смена пароля'}</small>
          <small>ID {user.id}</small>
        </div>
        <details>
          <summary>Управление · {user.login}</summary>
          <fieldset disabled={busy} className="account-fields">
            <button className="button secondary" onClick={() => {
              if (user.is_active && !window.confirm('Отключить пользователя ' + user.login + '?')) return
              update(signal => patchUser(user.id, { is_active: !user.is_active }, signal))
            }}>{user.is_active ? 'Отключить' : 'Включить'}</button>
            <button className="button secondary" onClick={() => {
              if (window.confirm('Назначить пользователю ' + user.login + ' роль «' + roles[role] + '»?')) {
                update(signal => patchUser(user.id, { role }, signal))
              }
            }}>Назначить роль «{roles[role]}»</button>
            <button className="button secondary" onClick={() => update(signal => userAction(user.id, 'unlock', signal))}>
              Разблокировать</button>
            <button className="button secondary" onClick={() => {
              if (window.confirm('Завершить все сеансы пользователя ' + user.login + '?')) {
                update(signal => userAction(user.id, 'sessions/revoke-all', signal))
              }
            }}>Отозвать сессии</button>
            <form className="account-fields" onSubmit={event => reset(event, user)}>
              <TemporaryPassword/>
              <button className="button secondary">Сбросить пароль</button>
            </form>
          </fieldset>
        </details>
      </div>
    })}
    {cursor && <button className="button secondary" disabled={busy}
      onClick={() => run(signal => load(signal, cursor))}>Ещё пользователи</button>}
  </section>
}
