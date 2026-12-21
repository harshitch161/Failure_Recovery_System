# API reference and demo

Base `/api/v1`. Errors: `{"error": {"code", "message", "correlation_id", "details"?}}`.
🔒 = requires `X-API-Key` when `OPERATOR_API_KEYS` is set (always in production).

| Method & path | Success | Notes |
|---|---|---|
| `POST /jobs` | 202 (200 idempotent replay) | 409 key reuse with different body, 422, 413 |
| `GET /jobs?status&job_type&created_after&created_before&limit&offset` | 200 | |
| `GET /jobs/{id}` · `/attempts` · `/recovery-actions` · `/result` | 200 | 404 |
| 🔒 `POST /jobs/{id}/retry` `{reason?, analysis_id?, expected_attempt_count?}` | 202 | 409 wrong state / stale / ceiling |
| 🔒 `POST /jobs/{id}/cancel` `{reason?}` | 202 (200 repeat) | 409 finished |
| 🔒 `POST /jobs/{id}/analyze` | 202 `{deduplicated}` | 409 no failures |
| `GET /jobs/{id}/analysis` · `/analyses` | 200 | 404 none yet |
| 🔒 `POST /jobs/{id}/analyses/{aid}/feedback` `{rating, comment?}` | 200 | |
| `GET /metrics/summary?window_hours=24` | 200 | definitions in `services/metrics_service.py` |
| `GET /health` | 200 / 503 | DB + Redis probes |
| `GET /auth/whoami` | 200 / 401 | |

## Demo scenarios (curl)

```bash
A=localhost:8000/api/v1; K='X-API-Key: <your key>'
job() { curl -s -X POST $A/jobs -H 'content-type: application/json' -d "$1"; echo; }

# 1. Recovers by automatic retry (fails twice, then succeeds)
job '{"job_type":"api_call","max_attempts":4,"payload":{"url":"https://inventory.example.com/sync","simulate":{"outcome":"flaky","failures_before_success":2}}}'
# 2. Dead-letter + automatic AI analysis
job '{"job_type":"api_call","max_attempts":2,"payload":{"url":"https://inventory.example.com/sync","simulate":{"outcome":"fail_transient"}}}'
# 3. Permanent failure: no retry
job '{"job_type":"etl","payload":{"source_dataset":"orders_raw","target_table":"orders_clean","simulate":{"outcome":"fail_permanent"}}}'
# 4. Real worker crash, recovered by the sweeper; ETL resumes without duplicating batches
job '{"job_type":"etl","payload":{"source_dataset":"orders_raw","target_table":"orders_clean","batch_size":250,"simulate":{"outcome":"crash","failures_before_success":1}}}'

curl -s $A/jobs/<id>/attempts; curl -s $A/jobs/<id>/recovery-actions; curl -s $A/jobs/<id>/analysis
curl -s -X POST $A/jobs/<id>/retry -H "$K" -H 'content-type: application/json' -d '{"reason":"upstream fixed"}'
curl -s "$A/metrics/summary?window_hours=24"

# Inspect in PostgreSQL
docker compose exec postgres psql -U rescueai -d rescueai -c \
  "select attempt_number,status,error_type,retryable,duration_ms from job_attempts where job_id='<id>' order by 1"
```

Observed on the local stack: scenario 1 → SUCCEEDED 3/4; 2 → DEAD_LETTER 2/2 with fallback
analysis `upstream_unavailable / check_dependency`; 3 → FAILED 1/5; 4 → worker child exited 137,
attempt 1 INTERRUPTED (WorkerLost), attempt 2 SUCCEEDED with `batches_already_loaded: 10`;
5 concurrent manual retries → one 202, four 409.
