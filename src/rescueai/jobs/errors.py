"""Exceptions job handlers raise to tell the recovery engine what kind of failure happened.

Handlers should raise these instead of generic exceptions: the classifier treats anything it
does not recognise as NON-retryable (retrying an unknown bug just burns the budget).
"""


class JobError(Exception):
    """Base class. ``retryable`` is the handler's own verdict on the failure."""

    retryable = False


class TransientJobError(JobError):
    """Temporary condition: the same input may succeed later."""

    retryable = True


class PermanentJobError(JobError):
    """Retrying with the same input cannot succeed."""

    retryable = False


class UpstreamTimeoutError(TransientJobError):
    pass


class UpstreamUnavailableError(TransientJobError):
    pass


class RateLimitedError(TransientJobError):
    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class InvalidJobInputError(PermanentJobError):
    pass


class UpstreamRejectedError(PermanentJobError):
    """The upstream refused the request (4xx other than 408/429)."""


class JobConfigurationError(PermanentJobError):
    pass


class ExecutionTimeoutError(TransientJobError):
    """The attempt ran past its execution deadline (checked cooperatively at checkpoints; the
    Celery soft time limit is the backstop for code that never reaches a checkpoint)."""


class JobCancelledError(Exception):
    """Raised by a handler that noticed a cancellation request at a safe checkpoint."""


class SimulatedCrash(BaseException):
    """Only used by tests to model a worker dying mid-attempt without killing the test process."""
