import type { ReactNode } from 'react'
import { ApiError } from '../api/client'
import type { AttemptStatus, JobStatus } from '../api/types'
import { humanize } from '../format'

const STATUS_TONE: Record<string, string> = {
  PENDING: 'neutral', QUEUED: 'neutral', RUNNING: 'info', RETRY_SCHEDULED: 'warn',
  SUCCEEDED: 'ok', FAILED: 'bad', DEAD_LETTER: 'bad', CANCELLED: 'muted',
  TIMED_OUT: 'warn', INTERRUPTED: 'warn',
}

export function StatusBadge({ status }: { status: JobStatus | AttemptStatus }) {
  return (
    <span className={`badge badge-${STATUS_TONE[status] ?? 'neutral'}`} data-testid="status-badge">
      {status === 'RUNNING' && <span className="pulse" aria-hidden />}
      {humanize(status)}
    </span>
  )
}

export function Tag({ tone = 'neutral', children }: { tone?: string; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>
}

export function Spinner({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="spinner" role="status">
      <span className="spinner-dot" aria-hidden /> {label}
    </div>
  )
}

export function ErrorNotice({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const apiError = error instanceof ApiError ? error : null
  const message = apiError?.message ?? (error instanceof Error ? error.message : 'Something went wrong.')
  return (
    <div className="notice notice-bad" role="alert">
      <div>
        <strong>{apiError?.status ? `Error ${apiError.status}` : 'Error'}:</strong> {message}
        {apiError?.details && apiError.details.length > 0 && (
          <ul className="error-details">
            {apiError.details.map((d, i) => (
              <li key={i}><code>{d.loc.join('.')}</code>: {d.msg}</li>
            ))}
          </ul>
        )}
        {apiError?.correlationId && (
          <div className="muted small">Correlation ID: <code>{apiError.correlationId}</code></div>
        )}
      </div>
      {onRetry && <button className="btn btn-small" onClick={onRetry}>Try again</button>}
    </div>
  )
}

export function Notice({ tone, children }: { tone: 'ok' | 'info' | 'warn' | 'bad'; children: ReactNode }) {
  return <div className={`notice notice-${tone}`} role="status">{children}</div>
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-title">{title}</div>
      {children && <div className="muted">{children}</div>}
    </div>
  )
}

export function Panel({ title, actions, children }: { title: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="panel">
      <header className="panel-header">
        <h2>{title}</h2>
        {actions && <div className="panel-actions">{actions}</div>}
      </header>
      <div className="panel-body">{children}</div>
    </section>
  )
}
