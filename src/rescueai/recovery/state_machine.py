"""The job state machine: the single definition of which status changes are legal.

The same table is enforced twice:

* in application code (``assert_transition``), which gives callers a clear 409, and
* in PostgreSQL by a trigger (migration ``b3c1d2e4f5a6``), so no code path, ad-hoc script or
  future bug can write an illegal transition. ``transition_pairs_sql()`` renders the table for
  the migration, and a test checks the migration still matches this module.

::

    PENDING ──relay──▶ QUEUED ──claim──▶ RUNNING ──▶ SUCCEEDED
       ▲                 │                 │
       │                 └─(lost msg)──▶ PENDING
       │                                   ├──▶ RETRY_SCHEDULED ──(due)──▶ PENDING
       │                                   ├──▶ FAILED       ──(manual retry)──▶ PENDING
       │                                   ├──▶ DEAD_LETTER  ──(manual retry)──▶ PENDING
       │                                   └──▶ CANCELLED (cooperative cancel)
    PENDING / QUEUED / RETRY_SCHEDULED ──cancel──▶ CANCELLED

``PENDING`` always means "an outbox row is outstanding for this job": every path that wants the
job executed goes back through PENDING, so there is exactly one way into the queue.
"""

from rescueai.core.errors import InvalidTransitionError
from rescueai.db.enums import JobStatus

S = JobStatus

ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    # PENDING -> RUNNING: a worker may receive the message before the relay commits QUEUED.
    S.PENDING: frozenset({S.QUEUED, S.RUNNING, S.CANCELLED}),
    # QUEUED -> PENDING: re-dispatch when the broker message is presumed lost.
    S.QUEUED: frozenset({S.RUNNING, S.PENDING, S.CANCELLED}),
    S.RUNNING: frozenset({S.SUCCEEDED, S.RETRY_SCHEDULED, S.FAILED, S.DEAD_LETTER, S.CANCELLED}),
    S.RETRY_SCHEDULED: frozenset({S.PENDING, S.CANCELLED}),
    S.FAILED: frozenset({S.PENDING}),  # manual retry only
    S.DEAD_LETTER: frozenset({S.PENDING}),  # manual retry only
    S.SUCCEEDED: frozenset(),
    S.CANCELLED: frozenset(),
}

# Jobs a worker may start: anything else means the message is stale or a duplicate.
CLAIMABLE_STATUSES = frozenset({S.PENDING, S.QUEUED})
CANCELLABLE_NOW = frozenset({S.PENDING, S.QUEUED, S.RETRY_SCHEDULED})
MANUALLY_RETRYABLE = frozenset({S.FAILED, S.DEAD_LETTER})


def can_transition(from_status: JobStatus, to_status: JobStatus) -> bool:
    return to_status in ALLOWED_TRANSITIONS[from_status]


def assert_transition(from_status: JobStatus, to_status: JobStatus) -> None:
    if not can_transition(from_status, to_status):
        raise InvalidTransitionError(from_status, to_status)


def transition_pairs() -> list[tuple[str, str]]:
    return sorted(
        (src.value, dst.value) for src, targets in ALLOWED_TRANSITIONS.items() for dst in targets
    )


def transition_pairs_sql() -> str:
    """``('PENDING','QUEUED'), ...`` for the PostgreSQL trigger."""
    return ", ".join(f"('{src}','{dst}')" for src, dst in transition_pairs())
