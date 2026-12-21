# Reliability scenarios

Delivery is **at-least-once**; business execution is **effectively-once where handlers are
idempotent**; state transitions are **durable and serialized** by row locks in PostgreSQL. Nothing
here is exactly-once. Every scenario has a reproducible test (file in brackets).

| # | Failure | Expected / observed behaviour | Mechanism | Test |
|---|---|---|---|---|
| 1 | Worker crashes before executing | Message redelivered (acks_late); if lost, QUEUED job re-dispatched after `STALE_QUEUED_AFTER_SECONDS` | acks_late, stale-QUEUED sweep | `test_dispatcher::test_lost_broker_message_is_redispatched` |
| 2 | Worker crashes mid-execution | Attempt → INTERRUPTED (`WorkerLost`), retry scheduled, counts against budget; always-crashing job dead-letters | heartbeat + stale-RUNNING sweeper | `test_execution::test_worker_crash_is_recovered_by_the_sweeper`, `..._always_crashes_...`; verified live with a real `os._exit` |
| 3 | Side effect done, crash before ack/commit | Rerun skips already-loaded ETL batches; no duplicates | `ON CONFLICT DO NOTHING` per batch; `Idempotency-Key` header for external APIs | `test_execution::test_etl_resume_after_crash_does_not_duplicate_batches` |
| 4 | DB commit ok, Redis publish fails | Job waits in outbox (`publish_attempts`, `last_error`); published when Redis returns | transactional outbox | `test_dispatcher::test_broker_outage_keeps_events_for_later`, `test_infrastructure_faults::test_real_unreachable_broker_keeps_outbox_rows` |
| 5 | Message delivered twice | One attempt; duplicate dropped | row lock + state check + `expected_attempt` fence + unique running-attempt index | `test_execution::test_duplicate_delivery_executes_once`, `..._concurrent_duplicate_...`, `test_celery_e2e::test_redelivered_message_...` |
| 6 | Two clients retry simultaneously | Exactly one 202, rest 409; one outbox row | `SELECT FOR UPDATE` + state check; optional `expected_attempt_count` | `test_recovery_api::test_concurrent_retry_requests_create_exactly_one_retry` |
| 7 | Job RUNNING past deadline | Cooperative deadline → TIMED_OUT (retryable); Celery soft/hard limits as backstop; hung worker → sweeper | checkpoints, time limits, heartbeat | `test_execution::test_timeout_is_recorded_as_timed_out_and_retried` |
| 8 | PostgreSQL unavailable | API 503 + `Retry-After`; worker task retried with countdown; state untouched | error handler, `self.retry` on `OperationalError` | `test_infrastructure_faults::test_api_returns_503...`, `..._worker_task_retries...` |
| 9 | Redis unavailable | API still accepts jobs (DB only); health 503; outbox drains later | outbox | `test_infrastructure_faults::test_api_accepts_jobs_while_redis_is_down` |
| 10 | OpenAI timeout / invalid output | Fallback analysis with reason; job state unaffected; circuit breaker opens after repeated failures | strict validation, fallback, guard | `test_ai_service::test_bad_output_or_outage_falls_back_deterministically`, `test_budget_and_circuit_breaker` |
| 11 | Permanent error looks retryable | Unknown exceptions are NOT retried; even misclassified retryables stop at `max_attempts` (hard ceiling 10) | conservative classifier, budget | `test_recovery_policy::test_unknown_exceptions_...`, `test_recovery_api::test_hard_ceiling_of_ten_attempts` |
| 12 | Retry budget exhausted | DEAD_LETTER, full history kept, auto-analysis queued | policy | `test_execution::test_exhausted_retries_reach_dead_letter_with_full_history` |
| + | Slow worker presumed dead | Its late result is discarded (lost ownership), no double success | `locked_by` fencing at finish | `test_execution::test_lost_ownership_discards_the_late_result` |
| + | Finish transaction fails midway | Nothing partial committed; sweeper recovers | single transaction | `test_execution::test_finish_transaction_failure_leaves_consistent_state` |

## Limitations

* A crash between an external side effect and the DB commit re-runs the attempt; safety then
  depends on the upstream honouring `Idempotency-Key` (simulated api_call jobs make no real calls
  unless the host is in `API_CALL_ALLOWED_HOSTS`).
* Heartbeat staleness compares worker and dispatcher clocks (Python UTC); large clock skew between
  hosts would make the sweeper too eager or too slow.
* Retry granularity is the dispatcher poll interval (1 s by default).
* Redis has no password in the dev Compose file (bound to localhost).
* Job submission is unauthenticated; idempotency keys are global; no submission rate limit.
* Operator API keys are static env values: no rotation, scopes or RBAC.
* AI confidence is not calibrated; fallback confidences are fixed heuristics.
