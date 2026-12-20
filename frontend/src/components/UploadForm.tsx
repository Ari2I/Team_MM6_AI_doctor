import { useState } from 'react'
import type { DragEvent, FormEvent } from 'react'

type Props = {
  file: File | null
  busy: boolean
  onChoose: (file: File | null) => void
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
}

export function UploadForm({ file, busy, onChoose, onSubmit }: Props) {
  const [dragging, setDragging] = useState(false)
  const [dropError, setDropError] = useState('')

  function drop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault()
    setDragging(false)
    const dropped = event.dataTransfer.files[0]
    if (!dropped) return
    if (!dropped.name.toLowerCase().endsWith('.xlsx')) {
      setDropError('Нужен файл Excel с расширением .xlsx')
      return
    }
    setDropError('')
    onChoose(dropped)
  }

  return <form className="card upload" onSubmit={onSubmit}>
    <label
      className={'dropzone' + (dragging ? ' dragging' : '') + (file ? ' has-file' : '')}
      onDragOver={event => { event.preventDefault(); setDragging(true) }}
      onDragLeave={() => setDragging(false)}
      onDrop={drop}
    >
      <input className="visually-hidden" type="file" accept=".xlsx"
        onChange={event => { setDropError(''); onChoose(event.target.files?.[0] ?? null) }}/>
      <span className="dropzone-icon" aria-hidden="true">{file ? '✓' : '⇪'}</span>
      {file
        ? <span><strong>{file.name}</strong><small>Нажмите, чтобы выбрать другой файл</small></span>
        : <span><strong>Перетащите файл Excel сюда</strong><small>или нажмите, чтобы выбрать .xlsx на компьютере</small></span>}
    </label>
    {dropError && <p className="field-error" role="alert">{dropError}</p>}
    <p className="hint">
      Загрузите XLSX с четырьмя листами «Заявка», «Диагнозы», «Покупки» и «Связи».
    </p>

    <div className="upload-footer">
      <button className="button primary" type="submit" disabled={!file || busy}>
        {busy ? 'Обработка…' : 'Проверить заявку'}
      </button>
    </div>
  </form>
}
