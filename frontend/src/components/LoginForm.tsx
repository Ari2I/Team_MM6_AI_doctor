import { useState } from 'react'
import type { FormEvent } from 'react'
import type { Identity } from '../auth-contract'
import { changePassword, login } from '../auth-api'
import { errorText, sessionSignal } from '../auth-session'

type Props = { change?: boolean; onSuccess: (identity: Identity) => void }

export function LoginForm({ change, onSuccess }: Props) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    const password = String(data.get('password'))
    const next = String(data.get('new_password'))
    if (change && next !== data.get('confirm')) {
      setError('Новые пароли не совпадают.')
      return
    }
    const signal = sessionSignal()
    setBusy(true)
    setError('')
    try {
      const identity = change ? await changePassword(password, next, signal)
        : await login(String(data.get('login')), password, signal)
      if (!signal.aborted) onSuccess(identity)
    } catch (err) {
      if (signal.aborted) return
      form.reset()
      setError(errorText(err))
      setBusy(false)
    }
  }
  return <form className="card account-form account-fields" onSubmit={submit}>
    <h1>{change ? 'Смените временный пароль' : 'Вход в систему'}</h1>
    {!change && <label>Логин<input name="login" autoComplete="username" required maxLength={128}/></label>}
    <label>{change ? 'Временный пароль' : 'Пароль'}
      <input name="password" type="password" autoComplete="current-password" required maxLength={128}/>
    </label>
    {change && <>
      <label>Новый пароль<input name="new_password" type="password" autoComplete="new-password" required maxLength={128}/></label>
      <label>Повторите новый пароль<input name="confirm" type="password" autoComplete="new-password" required maxLength={128}/></label>
    </>}
    {error && <p className="field-error" role="alert">{error}</p>}
    <button className="button primary" disabled={busy}>{change ? 'Сменить пароль' : 'Войти'}</button>
  </form>
}
