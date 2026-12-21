import type {
  Analysis, Attempt, Health, JobDetail, JobList, JobResult, MetricsSummary, RecoveryAction, WhoAmI,
} from './types'

const BASE = '/api/v1'
const KEY_STORAGE = 'rescueai.apiKey'

/** Error with the backend's uniform envelope: {"error": {code, message, correlation_id}}. */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly correlationId: string | null
  readonly details: { loc: (string | number)[]; msg: string }[]

  constructor(status: number, code: string, message: string, correlationId: string | null,
    details: { loc: (string | number)[]; msg: string }[] = []) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.correlationId = correlationId
    this.details = details
  }
}

// The operator key lives in sessionStorage: it survives reloads but not closing the tab.
export const apiKeyStore = {
  get: (): string | null => sessionStorage.getItem(KEY_STORAGE),
  set: (key: string) => sessionStorage.setItem(KEY_STORAGE, key),
  clear: () => sessionStorage.removeItem(KEY_STORAGE),
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const key = apiKeyStore.get()
  if (key) headers['X-API-Key'] = key

  let response: Response
  try {
    response = await fetch(`${BASE}${path}`, {
      method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(0, 'network_error', 'Cannot reach the RescueAI API. Is it running?', null)
  }

  const text = await response.text()
  let data: unknown = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
  }
  if (!response.ok) {
    const envelope = (data as { error?: { code?: string; message?: string; correlation_id?: string; details?: [] } } | null)?.error
    throw new ApiError(
      response.status,
      envelope?.code ?? 'http_error',
      envelope?.message ?? `Request failed with HTTP ${response.status}.`,
      envelope?.correlation_id ?? response.headers.get('X-Correlation-ID'),
      envelope?.details ?? [],
    )
  }
  return data as T
}

export interface JobQuery {
  status?: string
  job_type?: string
  limit?: number
  offset?: number
}

function query(params: object): string {
  const search = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') search.set(k, String(v))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const api = {
  health: (signal?: AbortSignal) => request<Health>('GET', '/health', undefined, signal),
  whoami: () => request<WhoAmI>('GET', '/auth/whoami'),
  metrics: (windowHours: number, signal?: AbortSignal) =>
    request<MetricsSummary>('GET', `/metrics/summary${query({ window_hours: windowHours })}`, undefined, signal),
  listJobs: (q: JobQuery, signal?: AbortSignal) => request<JobList>('GET', `/jobs${query(q)}`, undefined, signal),
  getJob: (id: string, signal?: AbortSignal) => request<JobDetail>('GET', `/jobs/${id}`, undefined, signal),
  attempts: (id: string, signal?: AbortSignal) =>
    request<{ job_id: string; items: Attempt[] }>('GET', `/jobs/${id}/attempts`, undefined, signal),
  recoveryActions: (id: string, signal?: AbortSignal) =>
    request<{ job_id: string; items: RecoveryAction[] }>('GET', `/jobs/${id}/recovery-actions`, undefined, signal),
  analyses: (id: string, signal?: AbortSignal) =>
    request<{ job_id: string; items: Analysis[] }>('GET', `/jobs/${id}/analyses`, undefined, signal),
  result: (id: string, signal?: AbortSignal) => request<JobResult>('GET', `/jobs/${id}/result`, undefined, signal),
  createJob: (body: unknown) => request<JobDetail>('POST', '/jobs', body),
  retry: (id: string, body: { reason?: string; analysis_id?: string; expected_attempt_count?: number }) =>
    request<JobDetail>('POST', `/jobs/${id}/retry`, body),
  cancel: (id: string, reason?: string) => request<JobDetail>('POST', `/jobs/${id}/cancel`, reason ? { reason } : {}),
  analyze: (id: string) => request<{ deduplicated: boolean; message: string }>('POST', `/jobs/${id}/analyze`),
  feedback: (jobId: string, analysisId: string, rating: string, comment?: string) =>
    request<Analysis>('POST', `/jobs/${jobId}/analyses/${analysisId}/feedback`, { rating, comment }),
}
