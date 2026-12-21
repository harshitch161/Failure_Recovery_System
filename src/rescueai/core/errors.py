"""Domain exceptions. The API layer maps them to HTTP responses (see ``api/errors.py``)."""


class AppError(Exception):
    """Base class for errors that are expected and safe to describe to API callers."""

    status_code = 500
    code = "internal_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class JobNotFoundError(NotFoundError):
    def __init__(self, job_id: object) -> None:
        super().__init__(f"Job {job_id} was not found.")


class IdempotencyConflictError(ConflictError):
    code = "idempotency_conflict"

    def __init__(self) -> None:
        super().__init__(
            "This idempotency key was already used with a different request. "
            "Use a new key for a different job, or resend the original request unchanged."
        )


class InvalidStateError(ConflictError):
    """The job is not in a state that allows the requested operation."""

    code = "invalid_state"


class InvalidTransitionError(InvalidStateError):
    code = "invalid_transition"

    def __init__(self, from_status: object, to_status: object) -> None:
        super().__init__(f"A job cannot move from {from_status} to {to_status}.")
        self.from_status = from_status
        self.to_status = to_status


class StaleStateError(ConflictError):
    """Optimistic-concurrency check failed: the job changed since the caller last read it."""

    code = "stale_state"


class AnalysisNotFoundError(NotFoundError):
    def __init__(self, job_id: object) -> None:
        super().__init__(f"No analysis exists yet for job {job_id}.")


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"
    headers = {"WWW-Authenticate": "ApiKey"}  # noqa: RUF012 - read-only class constant


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"


class AuthNotConfiguredError(AppError):
    status_code = 503
    code = "auth_not_configured"

    def __init__(self) -> None:
        super().__init__("Privileged operations are disabled: OPERATOR_API_KEYS is not configured.")
