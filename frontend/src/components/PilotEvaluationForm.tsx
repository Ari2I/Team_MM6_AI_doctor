import { useEffect, useState } from 'react'
import { submitPilotEvaluation } from '../pilot-api'
import type { PilotEventLogger } from '../pilot-api'

type Props = {
  applicationId: string
  attemptId?: string | null
  itemId: string
  diagnosisId: string
  onPilotEvent?: PilotEventLogger
  exampleCode?: string
  exampleVersion?: string
}

export function PilotEvaluationForm({ applicationId, attemptId, itemId, diagnosisId,
  exampleCode = 'unspecified', exampleVersion = 'unspecified', onPilotEvent }: Props) {
  const [category, setCategory] = useState('')
  const [agreement, setAgreement] = useState('')
  const [rating, setRating] = useState('')
  const [status, setStatus] = useState('')

  useEffect(() => {
    void submitPilotEvaluation({
      applicationId, attemptId, exampleCode, exampleVersion,
      pairCode: `${itemId}:${diagnosisId}`, itemId, diagnosisId, phase: 'shown',
    }, new AbortController().signal).catch(() => undefined)
  }, [applicationId, attemptId, exampleCode, exampleVersion, itemId, diagnosisId])

  async function submit() {
    if (!category) return
    setStatus('Отправляем…')
    try {
      await submitPilotEvaluation({
        applicationId, attemptId, exampleCode, exampleVersion,
        pairCode: `${itemId}:${diagnosisId}`, itemId, diagnosisId, phase: 'after_view',
        category, rating: rating ? Number(rating) : undefined,
        aCitationExplicit: agreement || undefined,
      }, new AbortController().signal)
      setStatus('Оценка сохранена.')
      onPilotEvent?.('app.review_submitted', { rating: rating ? Number(rating) : undefined })
    } catch {
      setStatus('Не удалось сохранить оценку. Повторите попытку.')
    }
  }

  return <div className="pilot-evaluation" aria-label="Оценка тестировщика">
    <strong>Оценка пары</strong>
    <label>Ваша категория
      <select value={category} onChange={event => setCategory(event.target.value)}>
        <option value="">Выберите</option><option value="А">А</option><option value="Б">Б</option>
        <option value="В">В</option><option value="undetermined">Нужна сверка</option>
      </select>
    </label>
    <label>Понятность результата
      <select value={rating} onChange={event => setRating(event.target.value)}>
        <option value="">Не оценивать</option>{[1, 2, 3, 4, 5].map(value => <option key={value} value={value}>{value}</option>)}
      </select>
    </label>
    <label>Для категории А цитата явно рекомендует этот препарат по диагнозу?
      <select value={agreement} onChange={event => setAgreement(event.target.value)}>
        <option value="">Не отвечать</option><option value="yes">Да</option>
        <option value="no">Нет</option><option value="unknown">Не могу определить</option>
      </select>
    </label>
    <button className="button secondary" disabled={!category || status === 'Отправляем…'} onClick={() => { void submit() }}>
      Сохранить оценку
    </button>
    {status && <small role="status">{status}</small>}
  </div>
}
