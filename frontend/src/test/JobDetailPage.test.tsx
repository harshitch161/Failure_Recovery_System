import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { Analysis } from '../api/types'
import { JobDetailPage } from '../pages/JobDetailPage'
import { job, mockApi, type MockRoute } from './mockApi'

const ID = job().id

const analysis: Analysis = {
  id: 'aaaa', job_id: ID, attempt_id: null, source: 'llm', fallback_reason: null,
  category: 'network_timeout', root_cause: 'Upstream timed out on every attempt.',
  evidence: ['3 of 3 attempts failed with UpstreamTimeoutError'], recommended_action_code: 'retry_later',
  recommended_action: 'Retry once the upstream recovers.', confidence: '0.80', requires_human_approval: false,
  model_name: 'gpt-test', prompt_version: 'diagnosis-v1', input_tokens: 10, output_tokens: 5,
  action_attempted: false, job_recovered: null, feedback_rating: null, feedback_comment: null,
  feedback_by: null, feedback_at: null, analyzed_at: '2026-12-01T10:02:00Z',
}

function baseRoutes(overrides: Record<string, MockRoute> = {}): Record<string, MockRoute> {
  return {
    [`GET /jobs/${ID}`]: { body: job() },
    [`GET /jobs/${ID}/attempts`]: { body: { job_id: ID, items: [
      { id: 'at1', attempt_number: 1, status: 'FAILED', error_type: 'UpstreamTimeoutError', error_message: 'did not respond within 5s', retryable: true, started_at: '2026-12-01T10:00:01Z', finished_at: '2026-12-01T10:00:06Z', duration_ms: 5000 },
    ] } },
    [`GET /jobs/${ID}/recovery-actions`]: { body: { job_id: ID, items: [
      { id: 'ra1', action_type: 'DEAD_LETTERED', actor_type: 'SYSTEM', actor_id: null, from_status: 'RUNNING', to_status: 'DEAD_LETTER', reason: 'retry budget exhausted (3/3 attempts)', analysis_id: null, attempt_id: 'at1', scheduled_for: null, details: {}, created_at: '2026-12-01T10:01:00Z' },
    ] } },
    [`GET /jobs/${ID}/analyses`]: { body: { job_id: ID, items: [analysis] } },
    [`GET /jobs/${ID}/result`]: { status: 404, body: { error: { code: 'not_found', message: 'no result' } } },
    ...overrides,
  }
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={[`/jobs/${ID}`]}>
      <Routes><Route path="/jobs/:jobId" element={<JobDetailPage />} /></Routes>
    </MemoryRouter>,
  )
}

describe('JobDetailPage', () => {
  it('shows attempts, recovery timeline and the AI diagnosis', async () => {
    mockApi(baseRoutes())
    renderPage()
    expect(await screen.findByText('did not respond within 5s')).toBeInTheDocument()
    expect(screen.getByText('retry budget exhausted (3/3 attempts)')).toBeInTheDocument()
    expect(await screen.findByText('Upstream timed out on every attempt.')).toBeInTheDocument()
    expect(screen.getByText(/not a calibrated probability/)).toBeInTheDocument()
    expect(screen.getByText('LLM · gpt-test')).toBeInTheDocument()
  })

  it('a failed retry shows the error and never a success message', async () => {
    mockApi(baseRoutes({
      [`POST /jobs/${ID}/retry`]: { status: 409, body: { error: { code: 'stale_state', message: 'The job changed since you last looked.', correlation_id: 'c-77' } } },
    }))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/The job changed since you last looked/)).toBeInTheDocument()
    expect(screen.getByText('c-77')).toBeInTheDocument()
    expect(screen.queryByText(/Retry queued/)).not.toBeInTheDocument()
  })

  it('a successful retry sends the optimistic-concurrency guard and confirms', async () => {
    const calls = mockApi(baseRoutes({
      [`POST /jobs/${ID}/retry`]: { status: 202, body: job({ status: 'PENDING', max_attempts: 6, completed_at: null }) },
    }))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/Retry queued. The job now has a budget of 6 attempts/)).toBeInTheDocument()
    const retryCall = calls.find((c) => c.method === 'POST')!
    expect(JSON.parse(String(retryCall.init.body))).toMatchObject({ expected_attempt_count: 3 })
  })

  it('cancel is disabled for finished jobs and retry for running ones', async () => {
    mockApi(baseRoutes({ [`GET /jobs/${ID}`]: { body: job({ status: 'RUNNING', completed_at: null }) } }))
    renderPage()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry' })).toBeDisabled())
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeEnabled()
  })

  it('feedback errors (e.g. missing key) are surfaced', async () => {
    mockApi(baseRoutes({
      [`POST /jobs/${ID}/analyses/aaaa/feedback`]: { status: 401, body: { error: { code: 'unauthorized', message: 'This operation requires an X-API-Key header.' } } },
    }))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Helpful' }))
    expect(await screen.findByText(/requires an X-API-Key header/)).toBeInTheDocument()
  })

  it('shows not-found for unknown jobs', async () => {
    mockApi({ [`GET /jobs/${ID}`]: { status: 404, body: { error: { code: 'not_found', message: 'Job not found' } } } })
    renderPage()
    expect(await screen.findByText('Job not found')).toBeInTheDocument()
  })
})
