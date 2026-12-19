"""HTTP API (payload v2) plumbing: body parsing at the trust boundary, the caller's identity, JSON responses.

Every handler returns ErrorResponse on failure (api.py rules). Unexpected errors are logged and return a bare 500,
never a stack trace.
"""

import base64
import json
import logging
from collections.abc import Callable
from functools import wraps

from pydantic import BaseModel, ValidationError

from warmlink.shared import db
from warmlink.shared.api import ErrorResponse
from warmlink.shared.enums import Role, UserStatus
from warmlink.shared.models import User

log = logging.getLogger()
log.setLevel(logging.INFO)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def respond(status: int, body: BaseModel | dict | None = None) -> dict:
    if isinstance(body, BaseModel):
        payload = body.model_dump(mode="json", by_alias=True, exclude_none=True)
    else:
        payload = body
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": "" if payload is None else json.dumps(payload),
    }


def api_handler(fn: Callable[[dict], dict]) -> Callable[[dict, object], dict]:
    @wraps(fn)
    def wrapper(event: dict, context: object) -> dict:
        try:
            return fn(event)
        except ApiError as e:
            return respond(e.status, ErrorResponse(code=e.code, message=e.message))
        except ValidationError as e:
            fields = ", ".join(".".join(str(p) for p in err["loc"]) or "body" for err in e.errors())
            return respond(400, ErrorResponse(code="invalid_request", message=f"Check these fields: {fields}"))
        except Exception:
            log.exception("unhandled error on %s", event.get("routeKey"))
            return respond(500, ErrorResponse(code="server_error", message="Something went wrong. Try again."))

    return wrapper


def parse[M: BaseModel](event: dict, model: type[M]) -> M:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        raise ApiError(400, "invalid_request", "Body must be JSON.") from None
    return model.model_validate(data)


def caller(event: dict, *roles: Role) -> User:
    """The signed-in user, from the JWT the authorizer already verified. Deactivated users are refused (FR-6.6)."""
    claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
    item = db.table("Users").get_item(Key={"userId": claims["sub"]}).get("Item")
    if not item:
        raise ApiError(403, "not_allowed", "Your account is not set up yet.")
    user = User.model_validate(db.from_ddb(item))
    if user.status != UserStatus.ACTIVE:
        raise ApiError(403, "not_allowed", "Your account is deactivated.")
    if roles and user.role not in roles:
        raise ApiError(403, "not_allowed", "You can't do that with this account.")
    return user
