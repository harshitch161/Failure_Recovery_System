import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ApiError, api } from '../api/client'
import { FINAL_STATUSES, type Analysis, type JobDetail } from '../api/types'
import { EmptyState, ErrorNotice, Notice, Panel, Spinner, StatusBadge, Tag } from '../components/ui'
import { formatDuration, formatTime, humanize, relativeTime } from '../format'
import { useApi } from '../hooks/useApi'

type Flash = { tone: 'ok' | 'info'; text: string } | { tone: 'error'; error: unknown } | null

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="field">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

function Actions({ job, latest, onDone }: { job: JobDetail; latest: Analysis | null; onDone: (f: Flash) => void }) {
  const [busy, setBusy] = useState<string | null>(null)
  const canRetry = job.status === 'FAILED' || job.status === 'DEAD_LETTER'
  const canCancel = !FINAL_STATUSES.includes(job.status) && !job.cancel_requested

  const run = async (name: string, action: () => Promise<string>) => {
    setBusy(name)
    try {
      onDone({ tone: 'ok', text: await action() })
    } catch (error) {
      onDone({ tone: 'error', error }) // never a success message on failure
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="row gap wrap">
      <button className="btn btn-primary" disabled={!canRetry || busy !== null}
        title={canRetry ? 'Queue the job again with extra attempts' : 'Only FAILED or DEAD_LETTER jobs can be retried'}
        onClick={() => run('retry', async () => {
          const updated = await api.retry(job.id, { expected_attempt_count: job.attempt_count, reason: 'Manual retry from dashboard' })
          return `Retry queued. The job now has a budget of ${updated.max_attempts} attempts.`
        })}>
        {busy === 'retry' ? 'Retrying…' : 'Retry'}
      </button>
      {latest && canRetry && (
        <button className="btn" disabled={busy !== null}
          title="Retry and record that you acted on the latest analysis"
          onClick={() => run('retry-ai', async () => {
            await api.retry(job.id, { expected_attempt_count: job.attempt_count, analysis_id: latest.id, reason: `Acting on analysis: ${latest.recommended_action_code}` })
            return 'Retry queued and linked to the analysis; its outcome will be tracked.'
          })}>
          Retry per analysis
        </button>
      )}
      <button className="btn btn-danger" disabled={!canCancel || busy !== null}
        onClick={() => run('cancel', async () => {
          const updated = await api.cancel(job.id, 'Cancelled from dashboard')
          return updated.status === 'CANCELLED' ? 'Job cancelled.' : 'Cancellation requested; the job stops at its next checkpoint.'
        })}>
        {busy === 'cancel' ? 'Cancelling…' : job.cancel_requested ? 'Cancel requested' : 'Cancel'}
      </button>
      <button className="btn" disabled={job.attempt_count === 0 || busy !== null}
        onClick={() => run('analyze', async () => (await api.analyze(job.id)).message.replace('{job_id}', job.id))}>
        {busy === 'analyze' ? 'Requesting…' : 'Analyze with AI'}
      </button>
    </div>
  )
}

function AnalysisPanel({ jobId, analyses, onChanged }: { jobId: string; analyses: Analysis[]; onChanged: () => void }) {
  const [feedbackError, setFeedbackError] = useState<unknown>(null)
  const latest = analyses[0]
  if (!latest) {
    return <EmptyState title="No analysis yet">Failed jobs are analyzed automatically; you can also press “Analyze with AI”.</EmptyState>
  }
  const confidence = Math.round(Number(latest.confidence) * 100)
  const sendFeedback = async (rating: string) => {
    setFeedbackError(null)
    try {
      await api.feedback(jobId, latest.id, rating)
      onChanged()
    } catch (error) {
      setFeedbackError(error)
    }
  }
  return (
    <div className="analysis">
      <div className="row gap wrap">
        <Tag tone={latest.source === 'llm' ? 'info' : 'neutral'}>
          {latest.source === 'llm' ? `LLM · ${latest.model_name}` : `Rule-based fallback · ${humanize(latest.fallback_reason ?? '')}`}
        </Tag>
        <Tag tone="neutral">{humanize(latest.category)}</Tag>
        {latest.requires_human_approval ? <Tag tone="warn">Needs human approval</Tag> : <Tag tone="ok">Low-risk recommendation</Tag>}
        <span className="muted small">{relativeTime(latest.analyzed_at)}</span>
      </div>
      <h3>Probable root cause</h3>
      <p>{latest.root_cause}</p>
      <h3>Evidence</h3>
      <ul className="evidence">{latest.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>
      <h3>Recommended action</h3>
      <p><code>{latest.recommended_action_code}</code> {latest.recommended_action}</p>
      <div className="confidence">
        <span className="muted small">Confidence {confidence}%</span>
        <span className="confidence-track"><span style={{ width: `${confidence}%` }} /></span>
        <span className="muted small">a subjective estimate, not a calibrated probability</span>
      </div>
      {latest.action_attempted && (
        <p className="small">
          Recommendation acted on · outcome: {latest.job_recovered === null ? 'pending' : latest.job_recovered ? 'job recovered' : 'job did not recover'}
        </p>
      )}
      <div className="row gap wrap feedback">
        <span className="muted small">Was this diagnosis useful?</span>
        {(['helpful', 'not_helpful', 'incorrect'] as const).map((r) => (
          <button key={r} className={`btn btn-small ${latest.feedback_rating === r ? 'btn-selected' : ''}`} onClick={() => sendFeedback(r)}>
            {humanize(r)}
          </button>
        ))}
        {latest.feedback_by && <span className="muted small">rated by {latest.feedback_by}</span>}
      </div>
      {feedbackError != null && <ErrorNotice error={feedbackError} />}
      {analyses.length > 1 && <p className="muted small">{analyses.length - 1} earlier analysis(es) on record.</p>}
    </div>
  )
}

export function JobDetailPage() {
  const { jobId = '' } = useParams()
  const [flash, setFlash] = useState<Flash>(null)
  const job = useApi((s) => api.getJob(jobId, s), [jobId], 3000)
  const final = job.data ? FINAL_STATUSES.includes(job.data.status) : false
  const poll = final ? 10_000 : 3000
  const attempts = useApi((s) => api.attempts(jobId, s), [jobId], poll)
  const actions = useApi((s) => api.recoveryActions(jobId, s), [jobId], poll)
  const analyses = useApi((s) => api.analyses(jobId, s), [jobId], 5000)
  const result = useApi((s) => api.result(jobId, s).catch((e: unknown) => {
    if (e instanceof ApiError && e.status === 404) return null
    throw e
  }), [jobId, job.data?.status], null)

  const reloadAll = () => [job, attempts, actions, analyses, result].forEach((x) => x.reload())

  if (job.error && !job.data) {
    return (
      <div className="page">
        <Link to="/jobs">← Jobs</Link>
        {job.error instanceof ApiError && job.error.status === 404
          ? <EmptyState title="Job not found">No job has the ID <code>{jobId}</code>.</EmptyState>
          : <ErrorNotice error={job.error} onRetry={job.reload} />}
      </div>
    )
  }
  if (!job.data) return <div className="page"><Spinner /></div>
  const j = job.data

  return (
    <div className="page">
      <Link to="/jobs" className="muted small">← Jobs</Link>
      <div className="page-header">
        <div>
          <h1 className="row gap"><span className="mono">{j.id}</span></h1>
          <div className="row gap wrap">
            <StatusBadge status={j.status} />
            <code>{j.job_type}</code>
            <span className="muted">Attempt {j.attempt_count} of {j.max_attempts}</span>
            {j.cancel_requested && <Tag tone="warn">Cancel requested</Tag>}
            {j.status === 'RETRY_SCHEDULED' && j.next_retry_at && <span className="muted">Next retry {relativeTime(j.next_retry_at)}</span>}
          </div>
        </div>
        <Actions job={j} latest={analyses.data?.items[0] ?? null} onDone={(f) => { setFlash(f); reloadAll() }} />
      </div>

      {flash && flash.tone === 'error' && <ErrorNotice error={flash.error} />}
      {flash && flash.tone !== 'error' && <Notice tone={flash.tone}>{flash.text}</Notice>}

      <div className="grid-2">
        <Panel title="Details">
          <dl className="fields">
            <Field label="Created">{formatTime(j.created_at)}</Field>
            <Field label="Started">{formatTime(j.started_at)}</Field>
            <Field label="Completed">{formatTime(j.completed_at)}</Field>
            <Field label="Duration">{formatDuration(j.duration_ms)}</Field>
            <Field label="Idempotency key">{j.idempotency_key ? <code>{j.idempotency_key}</code> : '—'}</Field>
            <Field label="Correlation ID">{j.correlation_id ? <code>{j.correlation_id}</code> : '—'}</Field>
          </dl>
          <h3>Payload</h3>
          <pre className="code">{JSON.stringify(j.payload, null, 2)}</pre>
        </Panel>
        <Panel title="AI diagnosis">
          {analyses.error != null && !analyses.data && <ErrorNotice error={analyses.error} />}
          {analyses.data ? <AnalysisPanel jobId={j.id} analyses={analyses.data.items} onChanged={analyses.reload} /> : !analyses.error && <Spinner />}
        </Panel>
      </div>

      <Panel title="Attempt history">
        {attempts.data && attempts.data.items.length === 0 && <EmptyState title="Not executed yet">The job is waiting for a worker.</EmptyState>}
        {attempts.data && attempts.data.items.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>#</th><th>Status</th><th>Error</th><th>Retryable</th><th>Started</th><th className="num">Duration</th></tr>
              </thead>
              <tbody>
                {attempts.data.items.map((a) => (
                  <tr key={a.id}>
                    <td className="num">{a.attempt_number}</td>
                    <td><StatusBadge status={a.status} /></td>
                    <td className="error-cell">
                      {a.error_type ? <><code>{a.error_type}</code><div className="muted small">{a.error_message}</div></> : '—'}
                    </td>
                    <td>{a.retryable === null ? '—' : a.retryable ? 'yes' : 'no'}</td>
                    <td>{formatTime(a.started_at)}</td>
                    <td className="num">{formatDuration(a.duration_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {attempts.error != null && !attempts.data && <ErrorNotice error={attempts.error} />}
      </Panel>

      <div className="grid-2">
        <Panel title="Recovery timeline">
          {actions.data && actions.data.items.length === 0 && <p className="muted">No recovery decisions yet.</p>}
          {actions.data && actions.data.items.length > 0 && (
            <ol className="timeline">
              {actions.data.items.map((a) => (
                <li key={a.id}>
                  <div className="row gap wrap">
                    <strong>{humanize(a.action_type)}</strong>
                    <span className="muted small">{a.from_status ?? '—'} → {a.to_status}</span>
                    <span className="muted small">by {a.actor_id ?? a.actor_type.toLowerCase()}</span>
                    <span className="muted small">{formatTime(a.created_at)}</span>
                  </div>
                  {a.reason && <div className="small">{a.reason}</div>}
                </li>
              ))}
            </ol>
          )}
        </Panel>
        <Panel title="Result">
          {result.data ? <pre className="code">{JSON.stringify(result.data.result, null, 2)}</pre>
            : <p className="muted">{j.status === 'SUCCEEDED' ? 'Loading…' : 'Available once the job succeeds.'}</p>}
        </Panel>
      </div>
    </div>
  )
}
