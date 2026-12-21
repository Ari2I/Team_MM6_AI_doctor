import { useCallback, useEffect, useRef, useState } from 'react'
import { errorText, sessionSignal } from '../auth-session'

export function useAdminRequest() {
  const current = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => () => current.current?.abort(), [])
  const run = useCallback(async (task: (signal: AbortSignal) => Promise<void>) => {
    current.current?.abort()
    current.current = new AbortController()
    const signal = AbortSignal.any([sessionSignal(), current.current.signal])
    setBusy(true)
    setError('')
    try {
      await task(signal)
    } catch (err) {
      if (!signal.aborted) setError(errorText(err))
    } finally {
      if (!signal.aborted) setBusy(false)
    }
  }, [])
  return { busy, error, run }
}
