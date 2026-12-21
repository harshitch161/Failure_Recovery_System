import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import type { MetricsSummary } from '../api/types'
import { JobTable } from '../components/JobTable'
import { EmptyState, ErrorNotice, Panel, Spinner } from '../components/ui'
import { formatDuration, humanize } from '../format'
import { useApi } from '../hooks/useApi'

const WINDOWS = [
  { hours: 1, label: '1h' },
  { hours: 24, label: '24h' },
  { hours: 168, label: '7d' },
]

function Metric({ label, value, hint, tone }: { label: string; value: string | number; hint?: string; tone?: string }) {
  return (
    <div className={`metric ${tone ? `metric-${tone}` : ''}`}>
      <div className="metric-label">{label}</div>
      <div className="metric-value">{value}</div>
      {hint && <div className="metric-hint">{hint}</div>}
    </div>
  )
}

function BarList({ items, empty }: { items: { label: string; count: number }[]; empty: string }) {
  if (items.length === 0) return <p className="muted">{empty}</p>
  const max = Math.max(...items.map((i) => i.count))
  return (
    <ul className="barlist">
      {items.map((item) => (
        <li key={item.label}>
          <span className="barlist-label">{item.label}</span>
          <span className="barlist-track"><span className="barlist-fill" style={{ width: `${(item.count / max) * 100}%` }} /></span>
          <span className="barlist-count">{item.count}</span>
        </li>
      ))}
    </ul>
  )
}

function Metrics({ m }: { m: MetricsSummary }) {
  const s = m.jobs_by_status
  const active = s.PENDING + s.QUEUED + s.RUNNING
  const rate = m.recovery_rate === null ? '—' : `${Math.round(m.recovery_rate * 100)}%`
  return (
    <>
      <div className="metrics">
        <Metric label="Jobs" value={m.jobs_total} hint={`${m.attempts_total} attempts`} />
        <Metric label="In flight" value={active} hint={`${s.RUNNING} running`} tone="info" />
        <Metric label="Retrying" value={s.RETRY_SCHEDULED} hint={`${m.retries} retries so far`} tone="warn" />
        <Metric label="Succeeded" value={s.SUCCEEDED} tone="ok" />
        <Metric label="Failed / dead-lettered" value={`${s.FAILED} / ${s.DEAD_LETTER}`} tone="bad" />
        <Metric label="Recovery rate" value={rate}
          hint={`${m.recovered} of ${m.jobs_with_failures} jobs with failures (${m.recovered_automatically} auto, ${m.recovered_manually} manual)`} />
        <Metric label="Attempt p50 / p95" value={`${formatDuration(m.durations.p50_ms)} / ${formatDuration(m.durations.p95_ms)}`}
          hint={`${m.durations.count} successful attempts`} />
        <Metric label="Outbox backlog" value={m.outbox_unpublished}
          hint={m.outbox_oldest_unpublished_age_seconds === null ? 'nothing waiting' : `oldest ${Math.round(m.outbox_oldest_unpublished_age_seconds)}s`}
          tone={m.outbox_oldest_unpublished_age_seconds !== null && m.outbox_oldest_unpublished_age_seconds > 30 ? 'bad' : undefined} />
      </div>
      <div className="grid-2">
        <Panel title="Failures by error type">
          <BarList items={m.failures_by_error_type.map((e) => ({ label: e.error_type, count: e.count }))} empty="No failed attempts in this window." />
        </Panel>
        <Panel title="Diagnosed failure categories">
          <BarList items={m.failure_categories.map((c) => ({ label: humanize(c.category), count: c.count }))} empty="No analyses in this window." />
          <p className="muted small">
            Analyses: {m.analyses_by_source.llm ?? 0} by LLM, {m.analyses_by_source.fallback ?? 0} by the rule-based fallback.
          </p>
        </Panel>
      </div>
    </>
  )
}

export function DashboardPage() {
  const [windowHours, setWindowHours] = useState(24)
  const metrics = useApi((signal) => api.metrics(windowHours, signal), [windowHours], 5000)
  const recent = useApi((signal) => api.listJobs({ limit: 8 }, signal), [], 5000)

  return (
    <div className="page">
      <div className="page-header">
        <div>
          <h1>Overview</h1>
          <p className="muted">Jobs created in the last {WINDOWS.find((w) => w.hours === windowHours)?.label}. Refreshes every 5 s.</p>
        </div>
        <div className="segmented" role="group" aria-label="Observation window">
          {WINDOWS.map((w) => (
            <button key={w.hours} className={w.hours === windowHours ? 'active' : ''} onClick={() => setWindowHours(w.hours)}>
              {w.label}
            </button>
          ))}
        </div>
      </div>

      {metrics.error != null && !metrics.data && <ErrorNotice error={metrics.error} onRetry={metrics.reload} />}
      {!metrics.data && !metrics.error && <Spinner />}
      {metrics.data && <Metrics m={metrics.data} />}

      <Panel title="Recent jobs" actions={<Link to="/jobs" className="btn btn-small">All jobs →</Link>}>
        {recent.error != null && !recent.data && <ErrorNotice error={recent.error} onRetry={recent.reload} />}
        {recent.data && recent.data.items.length === 0 && (
          <EmptyState title="No jobs yet">
            <Link to="/submit">Submit a demo job</Link> to see the pipeline in action.
          </EmptyState>
        )}
        {recent.data && recent.data.items.length > 0 && <JobTable jobs={recent.data.items} />}
      </Panel>
    </div>
  )
}
