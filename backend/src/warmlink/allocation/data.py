"""Reads Agent-1's inputs from the tables. Only active accounts are read, and volunteers with Available off are dropped
later by inputs.pair_supply, so they never reach an agent (FR-3.0)."""

from boto3.dynamodb.conditions import Attr, Key

from warmlink.shared import db
from warmlink.shared.enums import Role, UserStatus
from warmlink.shared.models import Bundle, Request, User


def _all(call, **kwargs) -> list[dict]:
    items = []
    while True:
        page = call(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def places(role: Role, ids: set[str] | None = None) -> list[User]:
    table = db.table("Users")
    items = _all(table.query, IndexName="byRoleDistrict", KeyConditionExpression=Key("role").eq(role.value))
    users = [User.model_validate(db.from_ddb(i)) for i in items]
    return [u for u in users if u.status == UserStatus.ACTIVE and (ids is None or u.user_id in ids)]


def volunteers() -> list[User]:
    # shortcut: volunteers have no district, so they're not in byRoleDistrict; a filtered scan is fine at hackathon
    # size. Add a byRole index before real use.
    table = db.table("Users")
    items = _all(table.scan, FilterExpression=Attr("role").eq(Role.VOLUNTEER.value) & Attr("status").eq(UserStatus.ACTIVE.value))
    return [User.model_validate(db.from_ddb(i)) for i in items]


def bundles(warehouse_ids: set[str]) -> list[Bundle]:
    table = db.table("Bundles")
    out = []
    for w in sorted(warehouse_ids):
        out += [Bundle.model_validate(db.from_ddb(i)) for i in _all(table.query, KeyConditionExpression=Key("warehouseId").eq(w))]
    return out


def requests(shelter_ids: set[str]) -> list[Request]:
    table = db.table("Requests")
    out = []
    for s in sorted(shelter_ids):
        out += [Request.model_validate(db.from_ddb(i)) for i in _all(table.query, KeyConditionExpression=Key("shelterId").eq(s))]
    return out
