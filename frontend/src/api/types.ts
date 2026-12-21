// Mirrors the backend's Pydantic response schemas (see /docs on the API).

export type JobStatus =
  | 'PENDING'
  | 'QUEUED'
  | 'RUNNING'
  | 'SUCCEEDED'
  | 'RETRY_SCHEDULED'
  | 'FAILED'
  | 'DEAD_LETTER'
  | 'CANCELLED'

export type JobType = 'api_call' | 'etl' | 'report'

export const JOB_STATUSES: JobStatus[] = [
  'PENDING', 'QUEUED', 'RUNNING', 'RETRY_SCHEDULED', 'SUCCEEDED', 'FAILED', 'DEAD_LETTER', 'CANCELLED',
]
export const JOB_TYPES: JobType[] = ['api_call', 'etl', 'report']
export const FINAL_STATUSES: JobStatus[] = ['SUCCEEDED', 'FAILED', 'DEAD_LETTER', 'CANCELLED']

export interface JobSummary {
  id: string
  job_type: JobType
  status: JobStatus
  attempt_count: number
  max_attempts: number
  created_at: string
  updated_at: string
  started_at: string | null
  completed_at: string | null
  duration_ms: number | null
}

export interface JobDetail extends JobSummary {
  payload: Record<string, unknown>
  idempotency_key: string | null
  next_retry_at: string | null
  cancel_requested: boolean
  correlation_id: string | null
}

export interface JobList {
  items: JobSummary[]
  total: number
  limit: number
  offset: number
}

export type AttemptStatus = 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'INTERRUPTED' | 'TIMED_OUT'

export interface Attempt {
  id: string
  attempt_number: number
  status: AttemptStatus
  error_type: string | null
  error_message: string | null
  retryable: boolean | null
  started_at: string
  finished_at: string | null
  duration_ms: number | null
}

export interface RecoveryAction {
  id: string
  action_type: string
  actor_type: 'SYSTEM' | 'USER' | 'ANONYMOUS'
  actor_id: string | null
  from_status: JobStatus | null
  to_status: JobStatus
  reason: string | null
  analysis_id: string | null
  attempt_id: string | null
  scheduled_for: string | null
  details: Record<string, unknown>
  created_at: string
}

export interface Analysis {
  id: string
  job_id: string
  attempt_id: string | null
  source: 'llm' | 'fallback'
  fallback_reason: string | null
  category: string
  root_cause: string
  evidence: string[]
  recommended_action_code: string
  recommended_action: string
  confidence: string
  requires_human_approval: boolean
  model_name: string | null
  prompt_version: string | null
  input_tokens: number | null
  output_tokens: number | null
  action_attempted: boolean
  job_recovered: boolean | null
  feedback_rating: 'helpful' | 'not_helpful' | 'incorrect' | null
  feedback_comment: string | null
  feedback_by: string | null
  feedback_at: string | null
  analyzed_at: string
}

export interface JobResult {
  job_id: string
  attempt_id: string | null
  result: Record<string, unknown>
  created_at: string
}

export interface MetricsSummary {
  window_hours: number
  window_start: string
  generated_at: string
  jobs_total: number
  jobs_by_status: Record<JobStatus, number>
  attempts_total: number
  retries: number
  failed_attempts: number
  failures_by_error_type: { error_type: string; count: number }[]
  failure_categories: { category: string; count: number }[]
  jobs_with_failures: number
  recovered: number
  recovered_automatically: number
  recovered_manually: number
  recovery_rate: number | null
  durations: { count: number; mean_ms: number | null; p50_ms: number | null; p95_ms: number | null; max_ms: number | null }
  analyses_by_source: Record<string, number>
  analysis_feedback: Record<string, number>
  outbox_unpublished: number
  outbox_oldest_unpublished_age_seconds: number | null
}

export interface Health {
  status: 'ok' | 'degraded'
  version: string
  checks: Record<string, { status: 'ok' | 'error'; latency_ms?: number; error_type?: string }>
}

export interface WhoAmI {
  auth_required: boolean
  authenticated: boolean
  actor_type: string
  actor_id: string | null
}
