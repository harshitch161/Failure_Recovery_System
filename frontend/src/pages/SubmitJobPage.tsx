import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import type { JobType } from '../api/types'
import { ErrorNotice } from '../components/ui'

const SCENARIOS = [
  { value: 'succeed', label: 'Succeeds', help: 'Runs normally.' },
  { value: 'flaky', label: 'Flaky, then recovers', help: 'Fails transiently N times, then succeeds via automatic retry.' },
  { value: 'fail_transient', label: 'Upstream outage', help: 'Every attempt fails with a retryable error → DEAD_LETTER.' },
  { value: 'fail_permanent', label: 'Invalid input', help: 'Non-retryable validation error → FAILED immediately.' },
  { value: 'timeout', label: 'Exceeds time limit', help: 'Runs past the execution deadline → TIMED_OUT, retried.' },
  { value: 'crash', label: 'Worker crash', help: 'Kills the worker process mid-attempt; the sweeper recovers the job.' },
  { value: 'none', label: 'No simulation', help: 'Plain job without fault injection.' },
]

const BASE_PAYLOAD: Record<JobType, Record<string, unknown>> = {
  api_call: { url: 'https://inventory.example.com/v1/sync', method: 'POST', timeout_seconds: 5 },
  etl: { source_dataset: 'orders_raw', target_table: 'orders_clean', batch_size: 500 },
  report: { report_type: 'job_stats', period_days: 7, output_format: 'json' },
}

export function SubmitJobPage() {
  const navigate = useNavigate()
  const [jobType, setJobType] = useState<JobType>('api_call')
  const [scenario, setScenario] = useState('flaky')
  const [failures, setFailures] = useState(2)
  const [durationMs, setDurationMs] = useState(800)
  const [maxAttempts, setMaxAttempts] = useState(4)
  const [idempotencyKey, setIdempotencyKey] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  const body = useMemo(() => {
    const payload: Record<string, unknown> = { ...BASE_PAYLOAD[jobType] }
    if (scenario !== 'none') {
      payload.simulate = { outcome: scenario, failures_before_success: failures, duration_ms: durationMs }
    }
    const request: Record<string, unknown> = { job_type: jobType, payload, max_attempts: maxAttempts }
    if (idempotencyKey.trim()) request.idempotency_key = idempotencyKey.trim()
    return request
  }, [jobType, scenario, failures, durationMs, maxAttempts, idempotencyKey])

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const job = await api.createJob(body)
      navigate(`/jobs/${job.id}`)
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
    }
  }

  const help = SCENARIOS.find((s) => s.value === scenario)?.help

  return (
    <div className="page narrow">
      <h1>Submit a demo job</h1>
      <p className="muted">Fault injection makes every recovery path reproducible. The request below is exactly what is sent to <code>POST /api/v1/jobs</code>.</p>
      <form className="form" onSubmit={submit}>
        <label>
          <span>Job type</span>
          <select value={jobType} onChange={(e) => setJobType(e.target.value as JobType)}>
            <option value="api_call">api_call: call an external API</option>
            <option value="etl">etl: batch load (idempotent per batch)</option>
            <option value="report">report: aggregate job statistics</option>
          </select>
        </label>
        <label>
          <span>Scenario</span>
          <select value={scenario} onChange={(e) => setScenario(e.target.value)}>
            {SCENARIOS.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
          {help && <small className="muted">{help}</small>}
        </label>
        {(scenario === 'flaky' || scenario === 'crash') && (
          <label>
            <span>Failing attempts before success</span>
            <input type="number" min={1} max={9} value={failures} onChange={(e) => setFailures(Number(e.target.value))} />
          </label>
        )}
        {scenario !== 'none' && (
          <label>
            <span>Simulated work per attempt (ms)</span>
            <input type="number" min={0} max={30000} step={100} value={durationMs} onChange={(e) => setDurationMs(Number(e.target.value))} />
          </label>
        )}
        <label>
          <span>Max attempts</span>
          <input type="number" min={1} max={10} value={maxAttempts} onChange={(e) => setMaxAttempts(Number(e.target.value))} />
        </label>
        <label>
          <span>Idempotency key <small className="muted">(optional)</small></span>
          <input value={idempotencyKey} placeholder="e.g. order-1001" onChange={(e) => setIdempotencyKey(e.target.value)} />
        </label>
        <pre className="code">{JSON.stringify(body, null, 2)}</pre>
        {error != null && <ErrorNotice error={error} />}
        <button className="btn btn-primary" type="submit" disabled={busy}>{busy ? 'Submitting…' : 'Submit job'}</button>
      </form>
    </div>
  )
}
