import { useState } from 'react'
import { submitPilotCompletion } from '../pilot-api'
import type { PilotEventLogger } from '../pilot-api'

type Props = {
  attemptId: string
  exampleCode?: string
  exampleVersion?: string
  onPilotEvent?: PilotEventLogger
}

export function PilotCompletionForm({ attemptId, exampleCode = 'unspecified',
  exampleVersion = 'unspecified', onPilotEvent }: Props) {
  const [helped, setHelped] = useState('')
  const [stage, setStage] = useState('')
  const [rating, setRating] = useState('')
  const [status, setStatus] = useState('')

  async function submit() {
    setStatus('Отправляем…')
    try {
      await submitPilotCompletion({
        attemptId, exampleCode, exampleVersion, helped: helped || undefined,
        completionStage: stage || undefined, rating: rating ? Number(rating) : undefined,
      }, new AbortController().signal)
      setStatus('Обратная связь сохранена.')
      onPilotEvent?.('app.completed', { level: 'task' })
    } catch {
      setStatus('Не удалось сохранить обратную связь. Повторите попытку.')
    }
  }

  return <section className="card pilot-completion" aria-label="Завершение тестирования">
    <h3>Завершение тестирования</h3>
    <label>Удалось закончить самостоятельно?
      <select value={helped} onChange={event => setHelped(event.target.value)}>
        <option value="">Не отвечать</option><option value="yes">Да</option><option value="no">Нет</option>
      </select>
    </label>
    <label>На каком этапе потребовалась помощь?
      <select value={stage} onChange={event => setStage(event.target.value)}>
        <option value="">Не отвечать</option><option value="upload">Загрузка файла</option>
        <option value="analysis">Ожидание анализа</option><option value="result">Понимание результата</option>
        <option value="evaluation">Заполнение оценки</option>
      </select>
    </label>
    <label>Насколько понятен результат?
      <select value={rating} onChange={event => setRating(event.target.value)}>
        <option value="">Не оценивать</option>{[1, 2, 3, 4, 5].map(value =>
          <option key={value} value={value}>{value}</option>)}
      </select>
    </label>
    <button className="button secondary" disabled={status === 'Отправляем…'} onClick={() => { void submit() }}>
      Сохранить обратную связь
    </button>
    {status && <small role="status">{status}</small>}
  </section>
}
