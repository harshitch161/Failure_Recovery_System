from typing import Annotated

from fastapi import APIRouter, Header

from rescueai.api.auth import API_KEY_HEADER, auth_required, resolve_actor
from rescueai.db.enums import ActorType
from rescueai.schemas.metrics import WhoAmI

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/whoami", response_model=WhoAmI, summary="Check an API key")
def whoami(x_api_key: Annotated[str | None, Header(alias=API_KEY_HEADER)] = None) -> WhoAmI:
    """Tells the dashboard whether privileged actions need a key and whether the given key works.
    No key => 200 with ``authenticated: false``; an invalid key => 401."""
    if not x_api_key and auth_required():
        # Not an error: the dashboard asks this to decide whether to show "read-only".
        return WhoAmI(
            auth_required=True, authenticated=False, actor_type="ANONYMOUS", actor_id=None
        )
    actor = resolve_actor(x_api_key)
    return WhoAmI(
        auth_required=auth_required(),
        authenticated=actor.type == ActorType.USER,
        actor_type=actor.type.value,
        actor_id=actor.id,
    )
