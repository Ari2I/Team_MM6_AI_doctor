import { useState } from 'react'
import type { ItemDetails } from '../contract'
import { submitPilotEvaluation } from '../pilot-api'
import type { PilotEventLogger } from '../pilot-api'

type Props = {
  applicationId: string
  attemptId?: string | null
  exampleCode?: string
  exampleVersion?: string
  items: ItemDetails[]
  onPilotEvent?: PilotEventLogger
  onFinished?: () => void
}

export function IndependentEvaluationPanel({ applicationId, attemptId, exampleCode = 'unspecified',
  exampleVersion = 'unspecified', items, onPilotEvent, onFinished }: Props) {
  const pairs = items.flatMap(item => item.checks
    .filter(check => check.item_id && check.diagnosis_id)
    .map(check => ({ item, check, key: `${check.item_id}:${check.diagnosis_id}` })))
  const [values, setValues] = useState<Record<string, string>>({})
  const [seen, setSeen] = useState<Record<string, string>>({})
  const [saved, setSaved] = useState<Set<string>>(new Set())
  const [status, setStatus] = useState('')

  async function save() {
    setStatus('Отправляем…')
    try {
      await Promise.all(pairs.map(pair => submitPilotEvaluation({
        applicationId, attemptId, exampleCode, exampleVersion, pairCode: pair.key,
        itemId: pair.check.item_id!, diagnosisId: pair.check.diagnosis_id!, phase: 'independent',
        category: values[pair.key] || undefined,
        seenBefore: seen[pair.key] === 'yes' ? true : seen[pair.key] === 'no' ? false : undefined,
      }, new AbortController().signal)))
      setSaved(new Set(pairs.map(pair => pair.key)))
      setStatus('Независимые оценки сохранены.')
      onPilotEvent?.('app.completed', { phase: 'independent' })
      onFinished?.()
    } catch {
      setStatus('Не удалось сохранить оценки. Повторите попытку.')
    }
  }

  if (!pairs.length) return null
  return <section className="card pilot-independent" aria-label="Независимая оценка">
    <h3>Независимая оценка до просмотра разбора</h3>
    <p className="muted">Выберите категорию по собственному мнению. Пропуск допустим.</p>
    {pairs.map(pair => <div className="pilot-independent-row" key={pair.key}>
      <strong>{pair.item.drug_name ?? 'Препарат'} · {pair.check.diagnosis}</strong>
      <label>Категория
        <select disabled={saved.has(pair.key)} value={values[pair.key] ?? ''}
          onChange={event => setValues(current => ({ ...current, [pair.key]: event.target.value }))}>
          <option value="">Пропуск</option><option value="А">А</option><option value="Б">Б</option>
          <option value="В">В</option><option value="undetermined">Нужна сверка</option>
        </select>
      </label>
      <label>Видели ответ раньше?
        <select disabled={saved.has(pair.key)} value={seen[pair.key] ?? ''}
          onChange={event => setSeen(current => ({ ...current, [pair.key]: event.target.value }))}>
          <option value="">Не отвечать</option><option value="yes">Да</option><option value="no">Нет</option>
        </select>
      </label>
    </div>)}
    <div className="actions">
      <button className="button primary" disabled={status === 'Отправляем…' || saved.size === pairs.length}
        onClick={() => { void save() }}>Сохранить и продолжить</button>
      <button className="button secondary" disabled={status === 'Отправляем…'}
        onClick={() => { setStatus('Независимая оценка пропущена.'); onFinished?.() }}>
        Пропустить
      </button>
    </div>
    {status && <small role="status">{status}</small>}
  </section>
}
