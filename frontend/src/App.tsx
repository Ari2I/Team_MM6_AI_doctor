import { useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import type { ApplicationCard, Issue } from './contract'
import { downloadReport, loadApplication, uploadApplication, RequestError } from './api'
import { ErrorBox, Loading } from './components/Notices'
import { ResultView } from './components/ResultView'
import { UploadForm } from './components/UploadForm'
import type { Identity, User } from './auth-contract'
import { logout, me } from './auth-api'
import { cancelWork, connectSession, errorText, resetSession, sessionSignal } from './auth-session'
import { createPilotAttempt, pilotConfig, sendPilotEvents } from './pilot-api'
import { LoginForm } from './components/LoginForm'
import { MyApplications } from './components/MyApplications'
import { AdminAudit } from './components/AdminAudit'
import { AdminUsers } from './components/AdminUsers'
import './auth.css'

function Header({ children }: { children?: ReactNode }) {
  return <header className="topbar">
      <div className="topbar-inner">
        <span className="brand-icon" aria-hidden="true">✚</span>
        <div className="brand-text"><strong>Врач</strong><small>Помощник комиссии по ТЖС</small></div>
        {children}
      </div>
    </header>
}

export function App() {
  const mode = import.meta.env.VITE_AUTH_MODE ?? 'basic'
  if (mode === 'basic') return <><Header/><Workspace/></>
  if (mode === 'accounts') return <Accounts/>
  return <p role="alert">Неизвестный режим авторизации.</p>
}

function Workspace() {
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<ApplicationCard | null>(null)
  const [issues, setIssues] = useState<Issue[]>([])
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const current = useRef<AbortController | null>(null)
  const [pilotEnabled, setPilotEnabled] = useState(false)
  const [pilotParticipation, setPilotParticipation] = useState<boolean | null>(null)
  const [pilotAttemptId, setPilotAttemptId] = useState<string | null>(null)
  const [pilotNoticeVersion, setPilotNoticeVersion] = useState('pilot-notice.1')
  const [pilotRetentionDays, setPilotRetentionDays] = useState(30)
  const [pilotExampleCode, setPilotExampleCode] = useState('unspecified')
  const [pilotExampleVersion, setPilotExampleVersion] = useState('unspecified')
  const pilotSequence = useRef(0)

  useEffect(() => {
    if (import.meta.env.VITE_AUTH_MODE !== 'accounts') return
    const controller = new AbortController()
    pilotConfig(controller.signal).then(config => {
      setPilotEnabled(config.enabled)
      setPilotNoticeVersion(config.notice_version)
      setPilotRetentionDays(config.retention_days)
      if (!config.enabled) setPilotParticipation(null)
    }).catch(() => undefined)
    return () => controller.abort()
  }, [])

  function pilotEvent(
    eventName: string, payload: Record<string, unknown> = {}, attemptOverride?: string,
  ) {
    const attemptId = attemptOverride ?? pilotAttemptId
    if (!pilotEnabled || pilotParticipation !== true || !attemptId) return
    const event = {
      event_id: crypto.randomUUID(), attempt_id: attemptId, catalog_version: 'ux.1' as const,
      event_name: eventName, source: 'frontend' as const, sequence_no: ++pilotSequence.current, payload,
    }
    void sendPilotEvents([event], new AbortController().signal).catch(() => undefined)
  }

  async function confirmPilotParticipation() {
    try {
      const attempt = await createPilotAttempt(
        {
          pilot_id: import.meta.env.VITE_PILOT_ID ?? 'pilot',
          example_code: import.meta.env.VITE_PILOT_EXAMPLE_CODE ?? 'unspecified',
          example_version: import.meta.env.VITE_PILOT_EXAMPLE_VERSION ?? 'unspecified',
        },
        new AbortController().signal,
      )
      setPilotAttemptId(attempt.id)
      setPilotExampleCode(attempt.example_code)
      setPilotExampleVersion(attempt.example_version)
      pilotSequence.current = 0
      setPilotParticipation(true)
      pilotEvent('app.notice_seen', { notice_version: pilotNoticeVersion }, attempt.id)
      pilotEvent('app.participation_confirmed', {}, attempt.id)
    } catch {
      setMessage('Не удалось включить сбор данных пилота. Можно продолжить без него.')
      setPilotParticipation(false)
    }
  }

  async function request(operation: (signal: AbortSignal) => Promise<ApplicationCard | void>,
    events: { success?: string, failure?: string } = {}) {
    if (current.current) {
      current.current.abort()
      pilotEvent('app.cancelled')
    }
    const controller = new AbortController()
    current.current = controller
    const signal = import.meta.env.VITE_AUTH_MODE === 'accounts'
      ? AbortSignal.any([controller.signal, sessionSignal()]) : controller.signal
    setBusy(true)
    setIssues([])
    setMessage('')
    const requestStarted = performance.now()
    try {
      const data = await operation(signal)
      if (signal.aborted) return
      if (events.success) pilotEvent(events.success, { duration_ms: Math.round(performance.now() - requestStarted) })
      if (data) {
        if (import.meta.env.VITE_AUTH_MODE === 'accounts') setFile(null)
        setResult(data)
        history.replaceState(null, '', '?application=' + encodeURIComponent(data.application.id))
      }
    } catch (error) {
      if (signal.aborted) return
      if (events.failure) pilotEvent(events.failure, {
        error_code: error instanceof RequestError ? error.issues[0]?.code ?? 'request_failed' : 'request_failed',
      })
      setMessage(error instanceof Error ? error.message : 'Не удалось выполнить запрос.')
      if (error instanceof RequestError) setIssues(error.issues)
    } finally {
      if (!signal.aborted) setBusy(false)
    }
  }

  useEffect(() => {
    const saved = new URLSearchParams(location.search).get('application')
    if (saved) void request(signal => loadApplication(saved, signal))
    return () => current.current?.abort()
  }, [])

  function choose(value: File | null) {
    current.current?.abort()
    setFile(value)
    setResult(null)
    setIssues([])
    setMessage('')
    setBusy(false)
    history.replaceState(null, '', location.pathname)
    if (value) pilotEvent('app.file_selected')
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!file) return
    setResult(null)
    void request(async signal => {
      let attemptId: string | undefined
      if (pilotEnabled && pilotParticipation === true) {
        const attempt = await createPilotAttempt(
          { pilot_id: import.meta.env.VITE_PILOT_ID ?? 'pilot',
            example_code: import.meta.env.VITE_PILOT_EXAMPLE_CODE ?? 'unspecified',
            example_version: import.meta.env.VITE_PILOT_EXAMPLE_VERSION ?? 'unspecified',
            retry_of: pilotAttemptId ?? undefined }, signal,
        )
        attemptId = attempt.id
        setPilotAttemptId(attempt.id)
        setPilotExampleCode(attempt.example_code)
        setPilotExampleVersion(attempt.example_version)
        pilotSequence.current = 0
      }
      pilotEvent('app.upload_started', {}, attemptId ?? undefined)
      return uploadApplication(file, signal, attemptId ?? undefined)
    }, { success: 'app.upload_succeeded', failure: 'app.upload_failed' })
  }

  // ---- Дальше только то, что видит пользователь. ----
  const hasError = message !== '' || issues.length > 0

  return <>
    <main>
      {pilotEnabled && pilotParticipation === null && <div className="notice warn" role="status">
        <strong>Тестовый режим</strong>
        <p>Цель — оценить качество рекомендаций и удобство работы на синтетических заявках. Сохраняются метаданные действий и оценки на {pilotRetentionDays} дней. Доступ имеют участники пилота и назначенные аналитики.</p>
        <button className="button primary" onClick={() => { void confirmPilotParticipation() }}>Участвовать</button>
        <button className="button secondary" onClick={() => {
          setPilotParticipation(false)
          pilotEvent('app.participation_declined')
        }}>Продолжить без сбора</button>
      </div>}
      {!result && !busy && <section className="intro">
        <div className="eyebrow">Материальная помощь</div>
        <h1>Проверка расходов по диагнозам</h1>
        <p>Загрузите Excel-заявку: система сопоставит купленные препараты с диагнозом и подготовит подсказки для комиссии. Анализ носит рекомендательный характер, решение принимает человек.</p>
      </section>}

      {!result && !busy && <UploadForm file={file} busy={busy} onChoose={choose} onSubmit={submit}/>}

      {busy && !result && <Loading/>}
      {hasError && <ErrorBox message={message} issues={issues}/>}

      {result && <ResultView key={result.application.id} card={result} busy={busy} pilotAttemptId={pilotAttemptId}
        pilotExampleCode={pilotExampleCode} pilotExampleVersion={pilotExampleVersion}
        pilotEnabled={pilotEnabled} pilotParticipation={pilotParticipation} onPilotEvent={pilotEvent}
        onDownload={() => {
          pilotEvent('app.report_requested', { application_id: result.application.id })
          void request(signal => downloadReport(result.application.id, signal), {
            success: 'app.report_received', failure: 'app.request_failed',
          })
        }}
        onReset={() => choose(null)}/>}
    </main>
  </>
}

type Screen = 'checking' | 'login' | 'password' | 'work' | 'list' | 'users' | 'audit' | 'leaving' | 'failed'

function Accounts() {
  const [user, setUser] = useState<User | null>(null)
  const [screen, setScreen] = useState<Screen>('checking')
  const [message, setMessage] = useState('')
  const channel = useRef<BroadcastChannel | null>(null)

  function clear(screen: Screen) {
    history.replaceState(null, '', location.pathname)
    setUser(null)
    setMessage('')
    setScreen(screen)
  }
  function expire() {
    resetSession()
    clear('login')
  }
  function accept({ user, csrf_token }: Identity, restored = false) {
    if (!user.is_active) return expire()
    resetSession(csrf_token)
    if (!restored || user.role === 'admin' || user.must_change_password) history.replaceState(null, '', location.pathname)
    if (!restored) channel.current?.postMessage('changed')
    setUser(user)
    setScreen(user.must_change_password ? 'password' : user.role === 'admin' ? 'users' : 'work')
  }

  useEffect(() => {
    const disconnect = connectSession(expire, () => {
      cancelWork()
      history.replaceState(null, '', location.pathname)
      setScreen('password')
    })
    if (typeof BroadcastChannel !== 'undefined') {
      channel.current = new BroadcastChannel('vrach-auth')
      channel.current.onmessage = event => {
        expire()
        if (event.data === 'changed') {
          setScreen('failed')
          setMessage('Аккаунт изменился в другой вкладке.')
        }
      }
    }
    const signal = sessionSignal()
    me(signal).then(identity => {
      if (!signal.aborted) accept(identity, true)
    }).catch(err => {
      if (!signal.aborted) {
        setMessage(errorText(err))
        setScreen('failed')
      }
    })
    return () => { channel.current?.close(); disconnect() }
  }, [])

  async function leave() {
    cancelWork()
    clear('leaving')
    const signal = sessionSignal()
    try {
      await logout(signal)
      if (signal.aborted) return
      channel.current?.postMessage('logout')
      expire()
    } catch (err) {
      if (!signal.aborted) setMessage('Выход не подтверждён. ' + errorText(err))
    }
  }
  function navigate(next: Screen, id?: string) {
    if (screen === next) return
    history.replaceState(null, '', id ? '?application=' + encodeURIComponent(id) : location.pathname)
    setScreen(next)
  }
  const secretary = user?.role === 'secretary'
  const admin = user?.role === 'admin'
  return <>
    <Header>{user && <nav className="account-nav">
      <span>{user.login}</span>
      {screen !== 'password' && (secretary ? <>
        <button aria-current={screen === 'work' || undefined} onClick={() => navigate('work')}>Проверка</button>
        <button aria-current={screen === 'list' || undefined} onClick={() => navigate('list')}>Мои заявки</button>
      </> : <>
        <button aria-current={screen === 'users' || undefined} onClick={() => navigate('users')}>Пользователи</button>
        <button aria-current={screen === 'audit' || undefined} onClick={() => navigate('audit')}>Журнал аудита</button>
      </>)}
      <button onClick={leave}>Выйти</button>
    </nav>}</Header>
    {secretary && screen === 'work' ? <Workspace/> : <main>
      {screen === 'checking' && <p role="status">Проверяем вход…</p>}
      {screen === 'failed' && <div className="notice error" role="alert">{message}
        <button className="button secondary" onClick={() => location.reload()}>Обновить страницу</button></div>}
      {screen === 'leaving' && (message ? <div className="notice error" role="alert">{message}
        <button className="button secondary" onClick={leave}>Повторить выход</button></div> : <p role="status">Выходим…</p>)}
      {(screen === 'login' || screen === 'password') &&
        <LoginForm key={screen} change={screen === 'password'} onSuccess={accept}/>}
      {admin && screen === 'users' && <AdminUsers/>}
      {admin && screen === 'audit' && <AdminAudit/>}
      {secretary && screen === 'list' && <MyApplications open={id => navigate('work', id)}/>}
    </main>}
  </>
}
