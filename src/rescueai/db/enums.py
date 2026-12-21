"""Domain enumerations persisted by the data layer.

Adding a member here requires an Alembic migration that updates the matching CHECK constraint.
"""

from enum import StrEnum


class JobType(StrEnum):
    API_CALL = "api_call"
    ETL = "etl"
    REPORT = "report"


class JobStatus(StrEnum):
    PENDING = "PENDING"  # persisted, not yet handed to the queue
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED = "FAILED"  # permanent failure
    DEAD_LETTER = "DEAD_LETTER"  # retries exhausted
    CANCELLED = "CANCELLED"


# States in which a job has finished (a manual retry may still leave FAILED / DEAD_LETTER).
FINAL_STATUSES = (
    JobStatus.SUCCEEDED,
    JobStatus.FAILED,
    JobStatus.DEAD_LETTER,
    JobStatus.CANCELLED,
)


class AttemptStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    INTERRUPTED = "INTERRUPTED"  # worker crashed / lost; detected by the recovery sweeper
    TIMED_OUT = "TIMED_OUT"


class ActorType(StrEnum):
    SYSTEM = "SYSTEM"  # the platform itself (recovery engine, workers)
    USER = "USER"  # an authenticated person (once auth exists)
    ANONYMOUS = "ANONYMOUS"  # an unauthenticated API caller (before auth exists)


class AnalysisSource(StrEnum):
    LLM = "llm"
    FALLBACK = "fallback"  # deterministic analysis used when the LLM is unavailable


class RecoveryActionType(StrEnum):
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    DEAD_LETTERED = "DEAD_LETTERED"
    MARKED_FAILED = "MARKED_FAILED"
    MANUAL_RETRY = "MANUAL_RETRY"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"
    INTERRUPTED_RECOVERED = "INTERRUPTED_RECOVERED"
    REDISPATCHED = "REDISPATCHED"  # a QUEUED job whose broker message was presumed lost


class FailureCategory(StrEnum):
    """Closed vocabulary for diagnoses (LLM output outside this set is rejected)."""

    NETWORK_TIMEOUT = "network_timeout"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    RATE_LIMITED = "rate_limited"
    INVALID_INPUT = "invalid_input"
    CONFIGURATION_ERROR = "configuration_error"
    EXECUTION_TIMEOUT = "execution_timeout"
    WORKER_INTERRUPTED = "worker_interrupted"
    DEPENDENCY_FAILURE = "dependency_failure"
    CODE_DEFECT = "code_defect"
    UNKNOWN = "unknown"


class RecommendedAction(StrEnum):
    """The only recommendations an analysis may make. None of them is executed automatically:
    a recommendation is advice to a human, and every action still passes the recovery policy."""

    RETRY = "retry"
    RETRY_LATER = "retry_later"
    FIX_INPUT_AND_RESUBMIT = "fix_input_and_resubmit"
    CHECK_DEPENDENCY = "check_dependency"
    FIX_CONFIGURATION = "fix_configuration"
    ESCALATE_TO_HUMAN = "escalate_to_human"
    NO_ACTION = "no_action"


class FeedbackRating(StrEnum):
    HELPFUL = "helpful"
    NOT_HELPFUL = "not_helpful"
    INCORRECT = "incorrect"
