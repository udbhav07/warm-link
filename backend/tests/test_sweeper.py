"""Pickup deadline sweeper (FR-3.8): no-shows expire and give everything back; a volunteer at the warehouse gets 30 min."""

from datetime import timedelta

from test_delivery import AT, call, mine, order, stand_at, user, world  # noqa: F401  (mine, world are fixtures)
from warmlink.delivery import sweeper
from warmlink.shared import db
from warmlink.shared.models import Bundle, Request

DEADLINE = AT + timedelta(hours=1)


def set_deadline(oid: str, when=DEADLINE) -> None:
    db.table("Orders").update_item(Key={"orderId": oid}, UpdateExpression="SET deadline = :d",
                                   ExpressionAttributeValues={":d": when.isoformat()})


def bundle(o, bid) -> Bundle:
    return Bundle.model_validate(db.from_ddb(db.table("Bundles").get_item(Key={"warehouseId": o.warehouse_id, "bundleId": bid})["Item"]))


def test_a_no_show_expires_and_gives_everything_back(world, mine):
    o, vid = mine
    set_deadline(o.order_id)
    bid = o.lines[0].bundle_id
    qty = sum(x.qty for x in o.lines if x.bundle_id == bid)
    before = bundle(o, bid)
    trips = db.table("TripCounters").scan()["Items"][0]["confirmedTrips"]
    assert sweeper.sweep(DEADLINE - timedelta(minutes=1)) == {"expired": 0, "failed": 0}
    assert sweeper.sweep(DEADLINE + timedelta(minutes=1)) == {"expired": 1, "failed": 0}
    assert order(o.order_id).status == "expired"
    after = bundle(o, bid)
    assert (after.available_count, after.reserved_count) == (before.available_count + qty, before.reserved_count - qty)
    req = Request.model_validate(db.from_ddb(db.table("Requests").get_item(
        Key={"shelterId": o.shelter_id, "requestId": o.lines[0].request_id})["Item"]))
    assert next(x for x in req.lines if x.line_no == o.lines[0].line_no).open_qty >= o.lines[0].qty
    told = {i["userId"] for i in db.table("Notifications").scan()["Items"] if i["type"] == "order_expired"}
    assert told == {vid, o.warehouse_id, o.shelter_id}
    assert db.table("TripCounters").scan()["Items"][0]["confirmedTrips"] == trips  # a no-show keeps the trip
    assert any(i["action"] == "no_show" for i in db.table("AuditLog").scan()["Items"])
    assert sweeper.sweep(DEADLINE + timedelta(hours=1))["expired"] == 0  # never twice


def test_a_volunteer_at_the_warehouse_gets_30_more_minutes(world, mine):
    o, vid = mine
    assert call("POST /trips", vid, body={"orderIds": [o.order_id]})["status"] == 200
    stand_at(world, vid, user(o.warehouse_id).place.point)
    assert call("POST /orders/{orderId}/reached-warehouse", vid, o.order_id, {})["status"] == 200
    set_deadline(o.order_id)
    assert sweeper.sweep(DEADLINE + timedelta(minutes=20))["expired"] == 0
    assert sweeper.sweep(DEADLINE + timedelta(minutes=31))["expired"] == 1


def test_goods_given_is_never_expired(world, mine):
    o, vid = mine
    assert call("POST /trips", vid, body={"orderIds": [o.order_id]})["status"] == 200
    stand_at(world, vid, user(o.warehouse_id).place.point)
    call("POST /orders/{orderId}/reached-warehouse", vid, o.order_id, {})
    call("POST /orders/{orderId}/volunteer-reached", o.warehouse_id, o.order_id)
    assert call("POST /orders/{orderId}/goods-given", o.warehouse_id, o.order_id)["status"] == 200
    set_deadline(o.order_id)
    assert sweeper.sweep(DEADLINE + timedelta(hours=2))["expired"] == 0
    assert order(o.order_id).status == "goods_given"


def test_a_step_that_lands_first_wins(world, mine):
    o, vid = mine
    set_deadline(o.order_id)
    stale = order(o.order_id)
    assert call("POST /trips", vid, body={"orderIds": [o.order_id]})["status"] == 200  # status moved on
    assert sweeper.expire(stale, DEADLINE + timedelta(minutes=1)) is False
    assert order(o.order_id).status == "trip_started"


def test_a_fresh_deadline_after_a_re_accept_is_kept(world, mine):
    o, vid = mine
    set_deadline(o.order_id)
    stale = order(o.order_id)
    set_deadline(o.order_id, DEADLINE + timedelta(hours=3))  # cancelled and re-accepted meanwhile
    assert sweeper.expire(stale, DEADLINE + timedelta(minutes=1)) is False
    assert order(o.order_id).status == "confirmed"


def test_a_failed_notice_still_counts_as_expired(world, mine, monkeypatch):
    o, vid = mine
    set_deadline(o.order_id)
    monkeypatch.setattr(sweeper, "notify", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("throttled")))
    assert sweeper.sweep(DEADLINE + timedelta(minutes=1)) == {"expired": 1, "failed": 0}
