"""Deterministic diagnosis used whenever the LLM is unavailable, disabled, over budget or returns
something invalid. Rule-based on the error types the recovery engine already recorded, so it is
predictable, free and instant. Its confidence values are fixed heuristics, not probabilities."""

from rescueai.ai.schemas import Diagnosis
from rescueai.db.enums import FailureCategory as C
from rescueai.db.enums import RecommendedAction as A
from rescueai.db.models import Job, JobAttempt

# error type -> (category, action, confidence, cause template)
_RULES: dict[str, tuple[C, A, float, str]] = {
    "WorkerLost": (C.WORKER_INTERRUPTED, A.RETRY, 0.7,
                   "The worker stopped heart-beating mid-attempt (crash, OOM kill or restart)."),
    "ExecutionTimeoutError": (C.EXECUTION_TIMEOUT, A.RETRY_LATER, 0.6,
                              "The attempt exceeded its execution time limit."),
    "SoftTimeLimitExceeded": (C.EXECUTION_TIMEOUT, A.RETRY_LATER, 0.6,
                              "The attempt exceeded its execution time limit."),
    "UpstreamTimeoutError": (C.NETWORK_TIMEOUT, A.RETRY_LATER, 0.7,
                             "An upstream dependency did not respond in time."),
    "TimeoutError": (C.NETWORK_TIMEOUT, A.RETRY_LATER, 0.6, "A network operation timed out."),
    "ReadTimeout": (C.NETWORK_TIMEOUT, A.RETRY_LATER, 0.6, "A network read timed out."),
    "ConnectTimeout": (C.NETWORK_TIMEOUT, A.RETRY_LATER, 0.6, "A connection attempt timed out."),
    "UpstreamUnavailableError": (C.UPSTREAM_UNAVAILABLE, A.CHECK_DEPENDENCY, 0.7,
                                 "An upstream dependency was unavailable or returned 5xx."),
    "ConnectionError": (C.UPSTREAM_UNAVAILABLE, A.CHECK_DEPENDENCY, 0.6,
                        "A connection to a dependency failed."),
    "RateLimitedError": (C.RATE_LIMITED, A.RETRY_LATER, 0.8,
                         "The upstream rate-limited the requests (HTTP 429)."),
    "InvalidJobInputError": (C.INVALID_INPUT, A.FIX_INPUT_AND_RESUBMIT, 0.8,
                             "The job input failed validation; retrying cannot help."),
    "ValidationError": (C.INVALID_INPUT, A.FIX_INPUT_AND_RESUBMIT, 0.7,
                        "Data failed schema validation."),
    "ValueError": (C.INVALID_INPUT, A.FIX_INPUT_AND_RESUBMIT, 0.5,
                   "A value was invalid for the operation."),
    "UpstreamRejectedError": (C.CONFIGURATION_ERROR, A.FIX_CONFIGURATION, 0.6,
                              "The upstream rejected the request (4xx)."),
    "JobConfigurationError": (C.CONFIGURATION_ERROR, A.FIX_CONFIGURATION, 0.7,
                              "The job or platform is misconfigured."),
    "OperationalError": (C.DEPENDENCY_FAILURE, A.CHECK_DEPENDENCY, 0.6,
                         "The database connection failed during the attempt."),
}  # fmt: skip


def fallback_diagnosis(job: Job, failures: list[JobAttempt]) -> Diagnosis:
    if not failures:
        return Diagnosis(
            category=C.UNKNOWN,
            probable_root_cause="No failed attempt is recorded for this job.",
            evidence=[f"Job status is {job.status} after {job.attempt_count} attempt(s)."],
            recommended_action=A.NO_ACTION,
            action_explanation="There is no failure to diagnose.",
            confidence=0.2,
            requires_human_approval=True,
        )
    last = failures[-1]
    error_type = last.error_type or "Unknown"
    category, action, confidence, cause = _RULES.get(
        error_type,
        (C.UNKNOWN, A.ESCALATE_TO_HUMAN, 0.3,
         f"Unrecognised error type {error_type}; may be a defect in the job handler."),
    )  # fmt: skip
    same = sum(1 for a in failures if a.error_type == last.error_type)
    evidence = [
        f"Attempt {last.attempt_number} ended {last.status} with {error_type} "
        f"({'retryable' if last.retryable else 'not retryable'}).",
        f"{same} of {len(failures)} failed attempt(s) had the same error type.",
        f"Job is {job.status} after {job.attempt_count}/{job.max_attempts} attempts.",
    ]
    if same == len(failures) and len(failures) >= 3:
        confidence = min(0.9, confidence + 0.1)  # a consistent pattern is stronger evidence
    if job.status == "DEAD_LETTER" and action is A.RETRY:
        action = A.RETRY_LATER
    return Diagnosis(
        category=category,
        probable_root_cause=cause,
        evidence=evidence,
        recommended_action=action,
        action_explanation=(
            "Rule-based recommendation from the recorded error type (AI analysis unavailable)."
        ),
        confidence=confidence,
        requires_human_approval=False,  # tightened by enforce_safety
    )
