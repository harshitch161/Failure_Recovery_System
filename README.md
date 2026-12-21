# RescueAI

AI-assisted background-job failure detection, diagnosis and recovery platform (portfolio project).

FastAPI accepts jobs → PostgreSQL stores them with a **transactional outbox** → a **dispatcher**
publishes to Redis → **Celery workers** execute them → a **deterministic recovery engine**
classifies failures, retries with backoff + jitter, dead-letters exhausted jobs and recovers
crashed workers → an **AI service** (OpenAI, with a rule-based fallback) diagnoses failures and
*recommends* actions that a human may take → a **React dashboard** shows everything.

📘 **New here? Read the illustrated guide: [RescueAI Explained (PDF)](docs/RescueAI-Explained.pdf)**, from "what is a job?" to interview-level detail.

Docs: [Architecture](docs/ARCHITECTURE.md) · [Reliability scenarios](docs/RELIABILITY.md) ·
[API & demo](docs/API.md) · [Interview notes](docs/INTERVIEW.md)

## Quick start (Docker Compose)

```bash
cp .env.example .env          # set POSTGRES_PASSWORD and the same value in DATABASE_URL
# optional: OPENAI_API_KEY=...   OPERATOR_API_KEYS=me:<python -c "import secrets;print(secrets.token_hex(24))">
docker compose up -d --build
docker compose ps             # postgres, redis, api, worker, dispatcher, frontend: healthy; migrate: Exited (0)
```

* Dashboard: <http://localhost:8080> · API docs: <http://localhost:8000/docs>
* Health: `curl localhost:8000/api/v1/health`
* Scale workers: `docker compose up -d --scale worker=3`

| Service | Role |
|---|---|
| `postgres` | Source of truth: jobs, attempts, recovery actions, analyses, audit, outbox |
| `redis` | Celery broker + short-lived AI budget / circuit-breaker counters only |
| `migrate` | One-shot `alembic upgrade head` |
| `api` | FastAPI (`/api/v1`) |
| `dispatcher` | Outbox relay, retry scheduler, stale-job sweeper (`python -m rescueai.worker.dispatcher`) |
| `worker` | Celery: executes jobs and AI analyses |
| `frontend` | nginx serving the React build, proxying `/api` |

## Demo in 60 seconds

Open the dashboard → **Submit** → pick a scenario (*Flaky, then recovers*, *Upstream outage*,
*Invalid input*, *Exceeds time limit*, *Worker crash*) → watch the job page: attempts, recovery
timeline, AI diagnosis, retry/cancel buttons. Curl equivalents are in [docs/API.md](docs/API.md).

## Development

Prerequisites: Docker (Compose v2), Python 3.12, [uv](https://docs.astral.sh/uv/), Node 20+.

```bash
uv sync
docker compose up -d postgres redis
uv run alembic upgrade head
uv run uvicorn rescueai.main:create_app --factory --reload      # API on :8000
uv run celery -A rescueai.worker.celery_app:celery_app worker -P solo --loglevel=INFO   # (-P solo on Windows)
uv run python -m rescueai.worker.dispatcher
cd frontend && npm ci && npm run dev                           # dashboard on :5173 (proxies /api)
```

## Tests and checks

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest                                   # unit tests (no services)
# integration: real PostgreSQL + Redis + a real Celery worker. Use a separate Redis DB (15) so a
# running Compose worker cannot consume test messages. Use 127.0.0.1, not localhost, on Windows.
DATABASE_URL=postgresql+psycopg://rescueai:<password>@127.0.0.1:5432/rescueai \
REDIS_URL=redis://127.0.0.1:6379/15 uv run pytest -m "integration or not integration" --cov=rescueai
cd frontend && npm test && npm run build
```

Last local run: **517 backend tests passed (96% coverage)**, 15 frontend tests passed, ruff/mypy
strict clean. CI (`.github/workflows/ci.yml`) runs the same with PostgreSQL/Redis service
containers and builds both Docker images. Tests never read your `.env` (`RESCUEAI_ENV_FILE=""`).

## Configuration

All settings are environment variables; see [.env.example](.env.example) (placeholders only).
Key ones: `OPENAI_API_KEY` (unset ⇒ fallback analyses), `OPERATOR_API_KEYS` (auth for
retry/cancel/analyze/feedback; required in production), `DEFAULT_MAX_ATTEMPTS`,
`RETRY_BASE_DELAY_SECONDS`, `STALE_RUNNING_AFTER_SECONDS`, `AI_DAILY_TOKEN_BUDGET`.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Jobs stay `PENDING` | Dispatcher not running: `docker compose logs dispatcher`. Rows wait safely in `outbox_events`. |
| Jobs stay `QUEUED` | No worker consuming: `docker compose logs worker`. After `STALE_QUEUED_AFTER_SECONDS` they are re-dispatched. |
| Job stuck `RUNNING` | Worker died; the sweeper recovers it after `STALE_RUNNING_AFTER_SECONDS`. |
| Analyses say `fallback` / `ai_disabled` | No `OPENAI_API_KEY`. Other reasons: `timeout`, `rate_limited`, `invalid_output`, `budget_exhausted`, `circuit_open`. |
| `401` on retry/cancel | Set the key in the dashboard header (or `X-API-Key`). `503 auth_not_configured` = production without keys. |
| `relation "jobs" does not exist` | `docker compose run --rm migrate`. |
| Host tooling hangs connecting on Windows | Use `127.0.0.1` instead of `localhost` in URLs. |
| Integration tests hang / messages vanish | A Compose worker is consuming them: use `REDIS_URL=.../15` or stop the worker. |
| `permission denied to create database` (tests) | `ALTER ROLE <user> CREATEDB;` |

## Known limitations

See [docs/RELIABILITY.md](docs/RELIABILITY.md#limitations). In short: at-least-once execution
(never exactly-once); external side effects are only as idempotent as the upstream honours the
`Idempotency-Key`; single-region, no rate limiting on job submission; job submission is
unauthenticated; API keys are static (no rotation/RBAC); the model's confidence is uncalibrated;
not deployed or load-tested beyond local Docker.
