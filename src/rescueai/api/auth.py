"""API-key authentication for privileged operations (retry, cancel, analyze, feedback).

Keys come from OPERATOR_API_KEYS ("name:key,..."); the name becomes the audited actor id.
Comparison is constant-time. When no keys are configured, privileged endpoints are open ONLY
in the local/test environments (recorded as ANONYMOUS); in production they return 503 rather
than silently running unauthenticated.
"""

import hmac
from typing import Annotated

from fastapi import Depends, Header

from rescueai.core.config import get_settings
from rescueai.core.errors import AuthNotConfiguredError, UnauthorizedError
from rescueai.db.enums import ActorType
from rescueai.services.job_service import Actor

API_KEY_HEADER = "X-API-Key"


def auth_required() -> bool:
    settings = get_settings()
    return bool(settings.operator_keys) or settings.environment == "production"


def resolve_actor(api_key: str | None) -> Actor:
    settings = get_settings()
    keys = settings.operator_keys
    if not keys:
        if settings.environment in ("local", "test"):
            return Actor(ActorType.ANONYMOUS)
        raise AuthNotConfiguredError
    if not api_key:
        raise UnauthorizedError(f"This operation requires an {API_KEY_HEADER} header.")
    presented = api_key.encode()
    match: str | None = None
    for key, name in keys.items():
        # No early exit: every key is compared, so timing does not reveal which one is close.
        if hmac.compare_digest(key.encode(), presented):
            match = name
    if match is None:
        raise UnauthorizedError("Invalid API key.")
    return Actor(ActorType.USER, match)


def require_operator(
    x_api_key: Annotated[str | None, Header(alias=API_KEY_HEADER)] = None,
) -> Actor:
    return resolve_actor(x_api_key)


OperatorDep = Annotated[Actor, Depends(require_operator)]
