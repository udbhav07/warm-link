"""L7 requests: raise, list, edit, correct the read-back and cancel (FR-5.1 to FR-5.4, FR-5.2a).

Every write is conditioned on the request's version, so an edit can't overwrite an Agent-1 allocation that landed
after the shelter loaded the request (and Agent-1 does the same in reverse).
"""

from datetime import UTC, datetime

from botocore.exceptions import ClientError

from warmlink.shared import api, db
from warmlink.shared.enums import RequestStatus
from warmlink.shared.http import ApiError
from warmlink.shared.ids import new_request_id
from warmlink.shared.models import Request, RequestLine, User

CLOSED = (RequestStatus.CANCELLED, RequestStatus.FULFILLED)


def _lines(inputs: list[api.RequestLineInput]) -> list[RequestLine]:
    # shortcut: urgency 3 and no type preference until the request reader (L10, build step 3) reads the instructions.
    return [RequestLine(line_no=n, open_qty=i.qty, **i.model_dump()) for n, i in enumerate(inputs, start=1)]


def create(user: User, body: api.CreateRequestRequest) -> Request:
    now = datetime.now(UTC)
    request = Request(
        shelter_id=user.user_id,
        request_id=new_request_id(now),
        instructions=body.instructions.strip(),
        lines=_lines(body.lines),
        created_at=now,
    )
    db.table("Requests").put_item(Item=db.to_ddb(request.to_item()), ConditionExpression="attribute_not_exists(requestId)")
    return request


def list_for(user: User) -> list[Request]:
    table, items = db.table("Requests"), []
    kwargs = {"KeyConditionExpression": "shelterId = :s", "ExpressionAttributeValues": {":s": user.user_id}, "ScanIndexForward": False}
    while True:
        page = table.query(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return [Request.model_validate(db.from_ddb(i)) for i in items]
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _get(user: User, request_id: str) -> Request:
    item = db.table("Requests").get_item(Key={"shelterId": user.user_id, "requestId": request_id}).get("Item")
    if not item:
        raise ApiError(404, "not_found", "No such request.")
    return Request.model_validate(db.from_ddb(item))


def _save(old: Request, new: Request) -> Request:
    new = new.model_copy(update={"version": old.version + 1})
    Request.model_validate(new.model_dump())  # re-check the row invariants after the change
    try:
        db.table("Requests").put_item(
            Item=db.to_ddb(new.to_item()), ConditionExpression="version = :v", ExpressionAttributeValues={":v": old.version}
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, "conflict", "This request just changed. Reload it and try again.") from None
        raise
    return new


def edit(user: User, request_id: str, body: api.PatchRequestRequest) -> Request:
    old = _get(user, request_id)
    if old.status in CLOSED:
        raise ApiError(409, "closed", "This request is closed.")
    new = old.model_copy(deep=True)
    if body.instructions is not None:
        new.instructions = body.instructions.strip()
    if body.lines is not None:
        if old.allocated:
            # shortcut: no line edits once anything is allocated; the shelter cancels the rest and raises a new request.
            raise ApiError(409, "allocated", "Part of this request is already in an order. Cancel the rest and raise a new request.")
        new.lines = _lines(body.lines)
    by_no = {line.line_no: line for line in new.lines}
    for fix in body.corrections:
        if fix.line_no not in by_no:
            raise ApiError(400, "invalid_request", f"There is no line {fix.line_no}.")
        by_no[fix.line_no].urgency = fix.urgency
        by_no[fix.line_no].type_preference = fix.type_preference
    return _save(old, new)


def cancel(user: User, request_id: str) -> Request:
    """Cancels whatever is not yet in an order; orders already made carry on (FR-5.4)."""
    old = _get(user, request_id)
    if old.status in CLOSED:
        raise ApiError(409, "closed", "This request is closed.")
    new = old.model_copy(deep=True)
    for line in new.lines:
        line.open_qty = 0
    new.status = RequestStatus.CANCELLED
    return _save(old, new)
