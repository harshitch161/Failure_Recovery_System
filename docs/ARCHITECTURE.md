# Architecture

Modular monolith, separate processes: **api**, **dispatcher**, **worker**. PostgreSQL is the
only durable state; Redis only carries messages and short-lived counters.

```mermaid
flowchart LR
  UI[React dashboard] -->|/api/v1| API[FastAPI]
  API -->|one transaction: job + outbox + audit| PG[(PostgreSQL)]
  D[Dispatcher] -->|SKIP LOCKED: outbox, due retries, stale jobs| PG
  D -->|publish| R[(Redis broker)]
  R --> W[Celery worker]
  W -->|claim / heartbeat / finish| PG
  W -->|analysis task| AI[AI service]
  AI -->|sanitized context| OAI[OpenAI API]
  AI -->|fallback on any failure| FB[Rule-based diagnosis]
  AI -->|store analysis| PG
  AI -.->|budget + circuit breaker| R
```

## Code layout (`src/rescueai`)

| Package | Responsibility |
|---|---|
| `api/` | Routers, auth (API keys), error envelope |
| `core/` | Settings, logging + redaction, correlation ids, sanitizer, body limit |
| `db/` | Models, enums, sessions (Alembic migrations in `/alembic`) |
| `repositories/` | All SQL (row locks, `SKIP LOCKED` scans, idempotent inserts) |
| `services/` | Use-cases that own transactions: `job_service`, `execution`, `dispatcher`, `metrics_service` |
| `recovery/` | **Deterministic**: state machine, classifier, backoff, policy |
| `jobs/` | Handlers (`api_call`, `etl`, `report`), fault simulation |
| `ai/` | Context builder, OpenAI client, schemas, safety policy, fallback, guard |
| `worker/` | Celery app, tasks, publisher, dispatcher process |

## Data model

`jobs` 1─N `job_attempts` (history, never deleted), `recovery_actions` (every decision, by
SYSTEM or a named operator), `failure_analyses` (LLM or fallback, feedback, outcome tracking);
`job_results` (one per succeeded job), `etl_batches` (idempotent sink), `audit_events`
(append-only, trigger-enforced), `outbox_events` (transactional outbox). All FKs `RESTRICT`.

## Job state machine (enforced in code AND by a PostgreSQL trigger)

```mermaid
stateDiagram-v2
  [*] --> PENDING
  PENDING --> QUEUED: relay published
  PENDING --> RUNNING: worker faster than relay commit
  QUEUED --> RUNNING: claimed
  QUEUED --> PENDING: message lost (re-dispatch)
  RUNNING --> SUCCEEDED
  RUNNING --> RETRY_SCHEDULED: retryable, budget left
  RUNNING --> FAILED: non-retryable
  RUNNING --> DEAD_LETTER: budget exhausted
  RUNNING --> CANCELLED: cancel honoured at checkpoint
  RETRY_SCHEDULED --> PENDING: due
  FAILED --> PENDING: manual retry
  DEAD_LETTER --> PENDING: manual retry
  PENDING --> CANCELLED
  QUEUED --> CANCELLED
  RETRY_SCHEDULED --> CANCELLED
```

`PENDING` always means "an outbox row is outstanding": every route into the queue goes through it.

## Failure recovery sequence

```mermaid
sequenceDiagram
  participant API
  participant PG as PostgreSQL
  participant D as Dispatcher
  participant R as Redis
  participant W as Worker
  API->>PG: INSERT job(PENDING) + outbox + audit (1 tx)
  D->>PG: SELECT outbox FOR UPDATE SKIP LOCKED
  D->>R: publish execute(job_id, expected_attempt=1)
  D->>PG: published_at, job QUEUED
  R->>W: deliver (acks_late)
  W->>PG: lock job, check state + attempt fence, RUNNING, attempt #1
  W->>W: handler (heartbeat thread renews lease)
  W-->>W: UpstreamTimeoutError
  W->>PG: attempt FAILED, classify, policy → RETRY_SCHEDULED(next_retry_at), recovery_action
  D->>PG: due → PENDING + outbox(expected_attempt=2)
  D->>R: publish
  R->>W: deliver
  W->>PG: attempt #2 SUCCEEDED + job_results (same tx)
  Note over W,PG: if retries run out → DEAD_LETTER + outbox(analysis) → AI task
```

## LLM vs deterministic engine

| Decided by code (deterministic) | Produced by the LLM (advisory) |
|---|---|
| Retryable or not, backoff, budget, dead-letter | Failure category (closed enum) |
| State transitions, locking, idempotency | Root cause + evidence text |
| Who may retry/cancel (API keys) | Recommended action (closed enum) |
| Whether approval is required (can only be tightened) | Confidence (uncalibrated) |

The LLM never executes anything; its output is strictly validated and stored as advice.
