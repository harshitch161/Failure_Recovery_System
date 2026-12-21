import { api } from '../api/client'
import { useApi } from '../hooks/useApi'

export function HealthIndicator() {
  const { data, error } = useApi((signal) => api.health(signal), [], 10_000)
  if (error && !data) return <span className="health"><span className="dot dot-bad" /> API unreachable</span>
  if (!data) return <span className="health"><span className="dot dot-muted" /> Checking…</span>
  const down = Object.entries(data.checks).filter(([, c]) => c.status !== 'ok').map(([n]) => n)
  return (
    <span className="health" title={Object.entries(data.checks).map(([n, c]) => `${n}: ${c.status}`).join('\n')}>
      <span className={`dot ${down.length ? 'dot-bad' : 'dot-ok'}`} />
      {down.length ? `Degraded: ${down.join(', ')}` : `Healthy · v${data.version}`}
    </span>
  )
}
