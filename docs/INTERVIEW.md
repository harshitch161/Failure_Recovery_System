# Interview notes

**Pitch.** RescueAI runs background jobs and recovers from their failures. PostgreSQL is the
source of truth, Redis only transports messages, a deterministic engine owns every retry decision,
and an LLM only *advises* on root cause behind strict validation with a rule-based fallback.

**Key trade-offs**
* *Transactional outbox vs. publish-in-request*: the job and its message commit atomically; the
  relay publishes later (publish-then-mark ⇒ possible duplicate, never loss).
* *Retries scheduled in the DB, not Celery countdowns*: survive Redis loss; cost = poll granularity.
* *At-least-once + idempotency, not exactly-once*: fence messages (`expected_attempt`), lock rows,
  unique running attempt, idempotent sinks, `Idempotency-Key` upstream.
* *Heartbeat leases*: tell "slow" from "dead"; a presumed-dead worker's late result is discarded.
* *Conservative classifier*: unknown errors are not retried (budget is precious, bugs need humans).
* *State machine twice*: Python for good errors, a DB trigger so no code path can bypass it.
* *LLM boundaries*: closed enums, strict Pydantic re-validation, sanitized context (no payload
  values), approval only tightened, token budget + circuit breaker in Redis, `store=False`.

**Likely questions**
* What if Redis loses all messages? → stale-QUEUED sweep re-dispatches from the DB; retries live in PG.
* Two workers get the same message? → row lock + state/attempt fence; second is a no-op.
* Why not `SELECT ... FOR UPDATE` without SKIP LOCKED in the dispatcher? → multiple dispatchers would block/serialize.
* How do you measure recovery? → recovery rate = final jobs with ≥1 failed attempt that SUCCEEDED / all such final jobs; in-flight excluded.
* Can the AI retry a job? → No. It recommends; a human with a key acts; the policy still applies.
