"""Warehouse bundles (L6) and shelter requests (L7) against moto DynamoDB. FR-4.1 to FR-4.6, FR-5.1 to FR-5.4."""

import json
from datetime import UTC, datetime

import pytest

from warmlink.shared import db
from warmlink.shared.ids import is_bundle_id
from warmlink.shared.models import User
from warmlink.shelter import handler as shelter
from warmlink.warehouse import handler as warehouse

PLACE = {"orgName": "Place", "address": "Hyderabad", "point": {"lat": 17.4, "lng": 78.4}}


@pytest.fixture
def users(ddb):
    rows = {
        "W1": User(user_id="W1", role="warehouse", name="M", phone="+919800000001", email="w1@example.com", state="Telangana", district="Hyderabad", place=PLACE, created_at=datetime.now(UTC)),
        "W2": User(user_id="W2", role="warehouse", name="M", phone="+919800000002", email="w2@example.com", state="Telangana", district="Hyderabad", place=PLACE, created_at=datetime.now(UTC)),
        "S1": User(user_id="S1", role="shelter", name="C", phone="+919800000003", email="s1@example.com", state="Telangana", district="Hyderabad", place=PLACE, created_at=datetime.now(UTC)),
        "V1": User(user_id="V1", role="volunteer", name="V", phone="+919800000004", email="v1@example.com", created_at=datetime.now(UTC)),
    }
    for u in rows.values():
        db.table("Users").put_item(Item=db.to_ddb(u.to_item()))
    return rows


def call(handler, route: str, sub: str, body: dict | None = None, id_: str | None = None, query: dict | None = None) -> dict:
    event = {
        "routeKey": route,
        "body": json.dumps(body) if body is not None else None,
        "pathParameters": {"id": id_} if id_ else None,
        "queryStringParameters": query,
        "requestContext": {"authorizer": {"jwt": {"claims": {"sub": sub}}}},
    }
    r = handler.handler(event, None)
    return {"status": r["statusCode"], "body": json.loads(r["body"]) if r["body"] else None}


def add_bundle(sub="W1", **fields) -> dict:
    return call(warehouse, "POST /bundles", sub, {"category": "blankets", "size": "double", "count": 10} | fields)


def reserve(bundle: dict, qty: int) -> None:
    """What Agent-1 does: move pieces from Available to Reserved."""
    db.table("Bundles").update_item(
        Key={"warehouseId": bundle["warehouseId"], "bundleId": bundle["bundleId"]},
        UpdateExpression="SET availableCount = availableCount - :q, reservedCount = reservedCount + :q",
        ExpressionAttributeValues={":q": qty},
    )


# ---------------------------------------------------------------- bundles


def test_new_bundle_gets_a_unique_id_and_all_pieces_available(users):
    r = add_bundle(type=" Woollen ")
    b = r["body"]
    assert r["status"] == 201 and is_bundle_id(b["bundleId"])
    assert (b["availableCount"], b["reservedCount"], b["type"]) == (10, 0, "Woollen")
    assert 0.8 <= b["pieceWeightKg"] <= 3.0  # within the blanket range until the estimator runs
    assert db.table("Config").get_item(Key={"pk": f"bundle#{b['bundleId']}"})["Item"]["warehouseId"] == "W1"


@pytest.mark.parametrize(
    "fields",
    [
        {"category": "shirts", "size": "double"},  # size not valid for the category (FR-4.2)
        {"category": "others", "size": "box"},  # Others needs its description
        {"category": "blankets", "size": "single", "otherDescription": "x"},  # description only for Others
        {"count": 0},
        {"type": "x" * 31},
    ],
)
def test_bundle_fields_are_checked(users, fields):
    assert add_bundle(**fields)["status"] == 400


def test_inventory_lists_own_bundles_with_filters(users):
    add_bundle(type="Woollen")
    add_bundle(category="shirts", size="adult_m", type="T-shirt")
    add_bundle(sub="W2")
    mine = call(warehouse, "GET /bundles", "W1")["body"]["bundles"]
    assert len(mine) == 2 and {b["warehouseId"] for b in mine} == {"W1"}
    assert [b["category"] for b in call(warehouse, "GET /bundles", "W1", query={"type": "t-sh"})["body"]["bundles"]] == ["shirts"]
    assert len(call(warehouse, "GET /bundles", "W1", query={"category": "blankets", "size": "double"})["body"]["bundles"]) == 1


def test_edit_and_delete_only_when_every_piece_is_available(users):
    b = add_bundle()["body"]
    edited = call(warehouse, "PATCH /bundles/{id}", "W1", {"category": "blankets", "size": "single", "count": 12}, b["bundleId"])
    assert edited["status"] == 200 and edited["body"]["availableCount"] == 12

    reserve(edited["body"], 4)
    assert call(warehouse, "PATCH /bundles/{id}", "W1", {"category": "blankets", "size": "single", "count": 20}, b["bundleId"])["status"] == 409
    assert call(warehouse, "DELETE /bundles/{id}", "W1", id_=b["bundleId"])["status"] == 409


def test_delete_frees_the_bundle_id(users):
    b = add_bundle()["body"]
    assert call(warehouse, "DELETE /bundles/{id}", "W1", id_=b["bundleId"])["status"] == 204
    assert "Item" not in db.table("Config").get_item(Key={"pk": f"bundle#{b['bundleId']}"})


def test_warehouses_cannot_touch_each_others_bundles(users):
    b = add_bundle()["body"]
    assert call(warehouse, "DELETE /bundles/{id}", "W2", id_=b["bundleId"])["status"] == 404


def test_bundle_id_collision_retries(users, monkeypatch):
    first = add_bundle()["body"]["bundleId"]
    ids = iter([first, "ZZZZZZ"])
    monkeypatch.setattr("warmlink.warehouse.bundles.new_bundle_id", lambda: next(ids))
    assert add_bundle()["body"]["bundleId"] == "ZZZZZZ"


@pytest.mark.parametrize("sub", ["S1", "V1"])
def test_only_warehouses_reach_inventory(users, sub):
    assert add_bundle(sub=sub)["status"] == 403


# ---------------------------------------------------------------- requests

REQUEST = {
    "instructions": "2 sweaters are urgent, 2 people are sick from the cold. If possible 5 of the 10 shirts as T-shirts.",
    "lines": [
        {"category": "sweaters", "size": "adult_m", "qty": 2},
        {"category": "shirts", "size": "adult_l", "qty": 10},
    ],
}


def new_request(sub="S1", body=REQUEST) -> dict:
    return call(shelter, "POST /requests", sub, body)


def test_new_request_is_open_with_default_read_back(users):
    r = new_request()
    body = r["body"]
    assert r["status"] == 201 and body["status"] == "open" and body["version"] == 0
    assert [(l["lineNo"], l["openQty"], l["urgency"]) for l in body["lines"]] == [(1, 2, 3), (2, 10, 3)]


def test_request_needs_instructions_and_lines(users):
    assert new_request(body={"instructions": "", "lines": REQUEST["lines"]})["status"] == 400
    assert new_request(body={"instructions": "x", "lines": []})["status"] == 400
    assert new_request(body={"instructions": "x" * 501, "lines": REQUEST["lines"]})["status"] == 400


def test_shelter_corrects_the_read_back(users):
    rid = new_request()["body"]["requestId"]
    fix = {"corrections": [{"lineNo": 1, "urgency": 5}, {"lineNo": 2, "urgency": 2, "typePreference": {"type": "T-shirt", "qty": 5}}]}
    lines = call(shelter, "PATCH /requests/{id}", "S1", fix, rid)["body"]["lines"]
    assert (lines[0]["urgency"], lines[1]["typePreference"]) == (5, {"type": "T-shirt", "qty": 5})
    too_many = {"corrections": [{"lineNo": 2, "urgency": 2, "typePreference": {"type": "T-shirt", "qty": 11}}]}
    assert call(shelter, "PATCH /requests/{id}", "S1", too_many, rid)["status"] == 400
    assert call(shelter, "PATCH /requests/{id}", "S1", {"corrections": [{"lineNo": 9, "urgency": 1}]}, rid)["status"] == 400


def test_lines_can_be_replaced_until_something_is_allocated(users):
    rid = new_request()["body"]["requestId"]
    one_line = {"lines": [{"category": "blankets", "size": "single", "qty": 3}]}
    assert len(call(shelter, "PATCH /requests/{id}", "S1", one_line, rid)["body"]["lines"]) == 1

    db.table("Requests").update_item(  # Agent-1 allocates 1 of the 3
        Key={"shelterId": "S1", "requestId": rid}, UpdateExpression="SET #l[0].openQty = :o, version = version + :one",
        ExpressionAttributeNames={"#l": "lines"}, ExpressionAttributeValues={":o": 2, ":one": 1},
    )
    assert call(shelter, "PATCH /requests/{id}", "S1", one_line, rid)["status"] == 409
    assert call(shelter, "PATCH /requests/{id}", "S1", {"instructions": "Still cold"}, rid)["status"] == 200


def test_stale_edit_is_refused(users, monkeypatch):
    rid = new_request()["body"]["requestId"]
    from warmlink.shelter import requests as module

    real_get = module._get
    monkeypatch.setattr(module, "_get", lambda user, request_id: real_get(user, request_id).model_copy(update={"version": 7}))
    assert call(shelter, "PATCH /requests/{id}", "S1", {"instructions": "Edited"}, rid)["status"] == 409


def test_cancel_closes_what_is_not_in_an_order(users):
    rid = new_request()["body"]["requestId"]
    r = call(shelter, "POST /requests/{id}/cancel", "S1", id_=rid)["body"]
    assert r["status"] == "cancelled" and {l["openQty"] for l in r["lines"]} == {0}
    assert call(shelter, "POST /requests/{id}/cancel", "S1", id_=rid)["status"] == 409
    assert call(shelter, "PATCH /requests/{id}", "S1", {"instructions": "x"}, rid)["status"] == 409


def test_requests_list_newest_first_and_only_own(users, monkeypatch):
    first = new_request()["body"]["requestId"]
    second = new_request()["body"]["requestId"]
    listed = [r["requestId"] for r in call(shelter, "GET /requests", "S1")["body"]["requests"]]
    assert set(listed) == {first, second} and listed == sorted(listed, reverse=True)
    assert call(shelter, "PATCH /requests/{id}", "S1", {"instructions": "x"}, "R-not-mine")["status"] == 404


@pytest.mark.parametrize("sub", ["W1", "V1"])
def test_only_shelters_reach_requests(users, sub):
    assert new_request(sub=sub)["status"] == 403
