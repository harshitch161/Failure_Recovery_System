import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

export interface ApiState<T> {
  data: T | null
  error: unknown
  reload: () => void
}

/**
 * Fetch on mount / when deps change; optional polling. Stale responses are discarded (abort),
 * and a failed poll keeps the last good data so the screen does not flicker to an error.
 * "Loading" is simply ``data === null && error === null``.
 */
export function useApi<T>(
  fetcher: (signal: AbortSignal) => Promise<T>,
  deps: unknown[],
  pollMs?: number | null,
): ApiState<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [tick, setTick] = useState(0)
  const fetcherRef = useRef(fetcher)
  useLayoutEffect(() => {
    fetcherRef.current = fetcher
  })

  const reload = useCallback(() => setTick((t) => t + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    fetcherRef.current(controller.signal)
      .then((result) => {
        setData(result)
        setError(null)
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return
        setError(err)
      })
    return () => controller.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])

  useEffect(() => {
    if (!pollMs) return
    const timer = setInterval(reload, pollMs)
    return () => clearInterval(timer)
  }, [pollMs, reload])

  return { data, error, reload }
}
