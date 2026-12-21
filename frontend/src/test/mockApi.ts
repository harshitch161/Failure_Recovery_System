import { vi } from 'vitest'
import type { JobDetail, JobSummary } from '../api/types'

type Handler = (url: URL, init: RequestInit) => { status?: number; body?: unknown }
export type MockRoute = Handler | { status?: number; body?: unknown }

/** Route-based fetch mock. Keys are "METHOD /path" (path without the /api/v1 prefix). */
export function mockApi(routes: Record<string, MockRoute>) {
  const calls: { method: string; url: URL; init: RequestInit }[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), 'http://localhost')
    const method = (init.method ?? 'GET').toUpperCase()
    calls.push({ method, url, init })
    const key = `${method} ${url.pathname.replace('/api/v1', '')}`
    const route = routes[key]
    if (!route) return new Response(JSON.stringify({ error: { code: 'not_found', message: `no mock for ${key}` } }), { status: 404 })
    const { status = 200, body } = typeof route === 'function' ? route(url, init) : route
    return new Response(body === undefined ? '' : JSON.stringify(body), {
      status, headers: { 'Content-Type': 'application/json', 'X-Correlation-ID': 'corr-test' },
    })
  })
  vi.stubGlobal('fetch', fetchMock)
  return calls
}

export function job(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    id: '11111111-2222-3333-4444-555555555555',
    job_type: 'api_call',
    status: 'DEAD_LETTER',
    attempt_count: 3,
    max_attempts: 3,
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:01:00Z',
    started_at: '2026-12-01T10:00:01Z',
    completed_at: '2026-12-01T10:01:00Z',
    duration_ms: 59000,
    payload: { url: 'https://api.example.com', method: 'GET' },
    idempotency_key: null,
    next_retry_at: null,
    cancel_requested: false,
    correlation_id: 'abc',
    ...overrides,
  }
}

export function summary(overrides: Partial<JobSummary> = {}): JobSummary {
  const { payload: _p, idempotency_key: _i, next_retry_at: _n, cancel_requested: _c, correlation_id: _r, ...rest } = job(overrides)
  return rest
}
