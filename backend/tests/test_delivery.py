"""My orders, trips and the delivery flow (FR-3.4a, FR-3.4b, FR-3.5 to FR-3.9, DF-1 to DF-11, FR-4.10, FR-4.11,
FR-5.6, FR-5.7, FR-9.2, FR-9.3)."""

import json
from datetime import timedelta

import pytest
from botocore.exceptions import ClientError

from conftest import ASSIGNMENT_NOW
from warmlink.allocation import run as runs
from warmlink.delivery import handler, location, orders as delivery
from warmlink.shared import db
from warmlink.shared.enums import RunTrigger
from warmlink.shared.models import Bundle, Order, Point, User

AT = ASSIGNMENT_NOW + timedelta(hours=2)


class FakeTracker:
    def __init__(self):
        self.positions: dict[str, dict] = {}

    def batch_update_device_position(self, TrackerName, Updates):  # noqa: N803 (boto3 names)
        for u in Updates:
            self.positions[u["DeviceId"]] = {"Position": u["Position"], "SampleTime": u["SampleTime"]}
        return {"Errors": []}

    def get_device_position(self, TrackerName, DeviceId):  # noqa: N803
        if DeviceId not in self.positions:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "none"}}, "GetDevicePosition")
        return self.positions[DeviceId]


@pytest.fixture
def world(queues, monkeypatch):
    runs.start(RunTrigger.SCHEDULED, ASSIGNMENT_NOW)
    [msg] = queues("allocation")
    runs.run_instance(msg["runId"], msg["instance"])
    tracker = FakeTracker()
    monkeypatch.setattr(location, "_geo", lambda: tracker)
    monkeypatch.setenv("TRACKER_NAME", "test-tracker")
    monkeypatch.setattr(delivery, "now", lambda: AT)
    return tracker


def call(route: str, sub: str, order_id: str | None = None, body: dict | None = None) -> dict:
    event = {
        "routeKey": route,
        "body": json.dumps(body) if body is not None else None,
        "pathParameters": {"orderId": order_id} if order_id else None,
        "requestContext": {"authorizer": {"jwt": {"claims": {"sub": sub}}}},
    }
    r = handler.handler(event, None)
    return {"status": r["statusCode"], "body": json.loads(r["body"]) if r["body"] else None}


def all_orders() -> list[Order]:
    return sorted((Order.model_validate(db.from_ddb(i)) for i in db.table("Orders").scan()["Items"]), key=lambda o: o.order_id)


def order(oid: str) -> Order:
    return delivery.load(oid)


def user(uid: str) -> User:
    return User.model_validate(db.from_ddb(db.table("Users").get_item(Key={"userId": uid})["Item"]))


def volunteers() -> list[User]:
    return [u for u in (User.model_validate(db.from_ddb(i)) for i in db.table("Users").scan()["Items"]) if u.volunteer]


def bundle(wid: str, bid: str) -> Bundle:
    return Bundle.model_validate(db.from_ddb(db.table("Bundles").get_item(Key={"warehouseId": wid, "bundleId": bid})["Item"]))


def confirm(o: Order, vid: str) -> Order:
    """What the accept processor does, without the pings: tested in test_matching."""
    db.table("Orders").update_item(
        Key={"orderId": o.order_id}, UpdateExpression="SET volunteerId = :v, #s = :c, acceptedAt = :a",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":v": vid, ":c": "confirmed", ":a": AT.isoformat()},
    )
    db.table("TripCounters").update_item(
        Key={"volunteerId": vid, "date": AT.astimezone(ASSIGNMENT_NOW.tzinfo).date().isoformat()},
        UpdateExpression="SET confirmedTrips = if_not_exists(confirmedTrips, :z) + :one, expiresAtEpoch = :e",
        ExpressionAttributeValues={":z": 0, ":one": 1, ":e": 9999999999},
    )
    return order(o.order_id)


def stand_at(tracker: FakeTracker, vid: str, p: Point, ago=timedelta(0)) -> None:
    tracker.positions[vid] = {"Position": [p.lng, p.lat], "SampleTime": AT - ago}


@pytest.fixture
def mine(world):
    o = all_orders()[0]
    v = volunteers()[0]
    return confirm(o, v.user_id), v.user_id


def walk_to_shelter(tracker, o: Order, vid: str) -> None:
    assert call("POST /trips", vid, body={"orderIds": [o.order_id]})["status"] == 200
    stand_at(tracker, vid, user(o.warehouse_id).place.point)
    assert call("POST /orders/{orderId}/reached-warehouse", vid, o.order_id, {})["status"] == 200
    assert call("POST /orders/{orderId}/volunteer-reached", o.warehouse_id, o.order_id)["status"] == 200
    assert call("POST /orders/{orderId}/goods-given", o.warehouse_id, o.order_id)["status"] == 200
    assert call("POST /orders/{orderId}/goods-received", vid, o.order_id)["status"] == 200
    stand_at(tracker, vid, user(o.shelter_id).place.point)
    assert call("POST /orders/{orderId}/reached-shelter", vid, o.order_id, {})["status"] == 200
    assert call("POST /orders/{orderId}/volunteer-reached", o.shelter_id, o.order_id)["status"] == 200
    assert call("POST /orders/{orderId}/goods-delivered", vid, o.order_id)["status"] == 200


# ---------------------------------------------------------------- the whole flow


def test_full_delivery_moves_stock_and_completes_on_the_right_code(world, mine):
    o, vid = mine
    reserved = {line.bundle_id: bundle(o.warehouse_id, line.bundle_id).reserved_count for line in o.lines}
    walk_to_shelter(world, o, vid)
    for line in o.lines:
        b = bundle(o.warehouse_id, line.bundle_id)
        assert b.handed_over_count >= line.qty and b.reserved_count == reserved[line.bundle_id] - sum(
            x.qty for x in o.lines if x.bundle_id == line.bundle_id)
    code = call("GET /orders/{orderId}/otp", o.shelter_id, o.order_id)["body"]["code"]
    assert call("GET /orders/{orderId}/otp", o.shelter_id, o.order_id)["status"] == 409  # shown once
    assert call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": code})["body"]["status"] == "completed"
    done = order(o.order_id)
    assert done.status == "completed" and done.otp_hash is None and done.completed_at is not None
    for bid in {line.bundle_id for line in o.lines}:
        b = bundle(o.warehouse_id, bid)
        assert b.handed_over_count == 0 and b.delivered_count == sum(x.qty for x in o.lines if x.bundle_id == bid)
    assert [h["orderId"] for h in call("GET /me/history", vid)["body"]["orders"]] == [o.order_id]
    assert call("GET /me/orders", vid)["body"]["orders"] == []


def test_volunteer_never_sees_otp_fields(world, mine):
    o, vid = mine
    walk_to_shelter(world, o, vid)
    call("GET /orders/{orderId}/otp", o.shelter_id, o.order_id)
    [view] = call("GET /me/orders", vid)["body"]["orders"]
    assert not {k for k in view if "otp" in k.lower()}
    assert view["codeTriesLeft"] == 5 and view["warehouse"]["address"] and view["shelter"]["phone"]  # FR-3.5, FR-3.6


def test_five_wrong_codes_flag_the_delivery_and_regenerate_keeps_the_count(world, mine):
    o, vid = mine
    walk_to_shelter(world, o, vid)
    code = call("GET /orders/{orderId}/otp", o.shelter_id, o.order_id)["body"]["code"]
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    for left in (4, 3):
        r = call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": wrong})
        assert r["status"] == 400 and f"{left} tries left" in r["body"]["message"]
    new = call("POST /orders/{orderId}/otp/regenerate", o.shelter_id, o.order_id)["body"]["code"]
    assert call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": code})["status"] in (400, 423)  # old code is dead
    wrong = f"{(int(new) + 1) % 10**6:06d}"
    call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": wrong})
    assert call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": wrong})["status"] == 423
    assert order(o.order_id).status == "otp_flagged"
    assert call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": new})["status"] == 409  # no way back to completed


def test_expired_code_is_refused(world, mine, monkeypatch):
    o, vid = mine
    walk_to_shelter(world, o, vid)
    code = call("GET /orders/{orderId}/otp", o.shelter_id, o.order_id)["body"]["code"]
    monkeypatch.setattr(delivery, "now", lambda: AT + timedelta(minutes=31))
    assert call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": code})["status"] == 410


# ---------------------------------------------------------------- reached check (FR-9.3)


def test_reached_needs_a_fresh_position_within_100_m_or_im_here(world, mine):
    o, vid = mine
    call("POST /trips", vid, body={"orderIds": [o.order_id]})
    wh = user(o.warehouse_id).place.point
    path = "POST /orders/{orderId}/reached-warehouse"
    assert call(path, vid, o.order_id, {})["body"]["code"] == "no_position"
    stand_at(world, vid, Point(lat=wh.lat + 0.002, lng=wh.lng))  # ~220 m
    assert call(path, vid, o.order_id, {})["body"]["code"] == "not_there"
    stand_at(world, vid, wh, ago=timedelta(minutes=11))
    assert call(path, vid, o.order_id, {})["body"]["code"] == "no_position"  # stale fix
    assert call(path, vid, o.order_id, {"imHere": True})["status"] == 200
    got = order(o.order_id)
    assert got.status == "at_warehouse" and got.gps_unverified_warehouse
    log = db.table("AuditLog").query(KeyConditionExpression="entityId = :o", ExpressionAttributeValues={":o": o.order_id})["Items"]
    assert any(e["action"] == "im_here" and e["gpsUnverified"] for e in log)
    assert call("GET /orders/{orderId}", o.warehouse_id, o.order_id)["body"]["gpsUnverified"] is True


def test_location_only_during_a_trip_and_only_for_the_orders_places(world, mine):
    o, vid = mine
    body = {"point": {"lat": 17.4, "lng": 78.4}, "accuracyM": 10, "ts": AT.isoformat()}
    assert call("POST /location", vid, body=body)["status"] == 409  # FR-9.2: not before Start trip
    assert call("GET /orders/{orderId}/location", o.warehouse_id, o.order_id)["status"] == 404
    call("POST /trips", vid, body={"orderIds": [o.order_id]})
    assert call("POST /location", vid, body=body)["status"] == 204
    assert call("GET /orders/{orderId}/location", o.shelter_id, o.order_id)["body"]["point"] == {"lat": 17.4, "lng": 78.4}
    other_wh = next(u.user_id for u in map(user, {x.warehouse_id for x in all_orders()}) if u.user_id != o.warehouse_id)
    assert call("GET /orders/{orderId}/location", other_wh, o.order_id)["status"] == 404


# ---------------------------------------------------------------- steps out of order and access


def test_steps_follow_the_order_and_belong_to_their_role(world, mine):
    o, vid = mine
    assert call("POST /orders/{orderId}/goods-given", o.warehouse_id, o.order_id)["status"] == 409  # not reached yet
    assert call("POST /orders/{orderId}/goods-received", vid, o.order_id)["status"] == 409
    stranger = volunteers()[1].user_id
    assert call("POST /orders/{orderId}/cancel", stranger, o.order_id, {"reason": "x"})["status"] == 404
    assert call("POST /orders/{orderId}/goods-given", o.shelter_id, o.order_id)["status"] == 404  # shelter can't


# ---------------------------------------------------------------- cancel (FR-3.7)


def test_cancel_before_goods_given_returns_the_order_and_the_trip(world, mine):
    o, vid = mine
    day = AT.astimezone(ASSIGNMENT_NOW.tzinfo).date().isoformat()
    assert call("POST /orders/{orderId}/cancel", vid, o.order_id, {"reason": "Bike broke down"})["status"] == 204
    got = order(o.order_id)
    assert got.status == "awaiting_volunteer" and got.volunteer_id is None and got.round == o.round
    assert db.table("TripCounters").get_item(Key={"volunteerId": vid, "date": day})["Item"]["confirmedTrips"] == 0
    notes = db.table("Notifications").query(KeyConditionExpression="userId = :u", ExpressionAttributeValues={":u": o.warehouse_id})["Items"]
    assert any("Bike broke down" in n["text"] for n in notes)
    for line in o.lines:
        assert bundle(o.warehouse_id, line.bundle_id).reserved_count >= line.qty  # stock stays with the order


def test_no_cancel_after_goods_given(world, mine):
    o, vid = mine
    call("POST /trips", vid, body={"orderIds": [o.order_id]})
    call("POST /orders/{orderId}/reached-warehouse", vid, o.order_id, {"imHere": True})
    call("POST /orders/{orderId}/volunteer-reached", o.warehouse_id, o.order_id)
    call("POST /orders/{orderId}/goods-given", o.warehouse_id, o.order_id)
    assert call("POST /orders/{orderId}/cancel", vid, o.order_id, {"reason": "x"})["body"]["code"] == "too_late"


# ---------------------------------------------------------------- trips (FR-3.4a, FR-3.4b)


def _pair(close: bool):
    os_ = all_orders()
    for a in os_:
        for b in os_:
            if a.order_id < b.order_id:
                wd = location.km(user(a.warehouse_id).place.point, user(b.warehouse_id).place.point)
                sd = location.km(user(a.shelter_id).place.point, user(b.shelter_id).place.point)
                if (wd <= 2 and sd <= 2) == close:
                    return a, b
    pytest.skip("no such pair in the fixture")


def test_grouping_refuses_far_apart_places(world):
    a, b = _pair(close=False)
    v = volunteers()[0].user_id
    confirm(a, v), confirm(b, v)
    r = call("POST /trips", v, body={"orderIds": [a.order_id, b.order_id]})
    assert r["status"] == 409 and r["body"]["code"] in ("too_far_apart", "too_heavy")
    assert order(a.order_id).status == "confirmed" and order(b.order_id).status == "confirmed"


def test_grouping_nearby_orders_starts_both_together(world):
    a, b = all_orders()[:2]
    # Same places as order a, so only the weight rule decides (the fixture has no naturally close pair).
    db.table("Orders").update_item(Key={"orderId": b.order_id}, UpdateExpression="SET warehouseId = :w, shelterId = :s",
                                   ExpressionAttributeValues={":w": a.warehouse_id, ":s": a.shelter_id})
    v = volunteers()[0]
    confirm(a, v.user_id), confirm(order(b.order_id), v.user_id)
    total = a.weight_kg + b.weight_kg
    db.table("Users").update_item(Key={"userId": v.user_id}, UpdateExpression="SET volunteer.carryCapacityKg = :c",
                                  ExpressionAttributeValues={":c": int(total) - 1})
    assert call("POST /trips", v.user_id, body={"orderIds": [a.order_id, b.order_id]})["body"]["code"] == "too_heavy"
    db.table("Users").update_item(Key={"userId": v.user_id}, UpdateExpression="SET volunteer.carryCapacityKg = :c",
                                  ExpressionAttributeValues={":c": int(total) + 1})
    r = call("POST /trips", v.user_id, body={"orderIds": [a.order_id, b.order_id]})
    assert r["status"] == 200 and len({x["tripId"] for x in r["body"]["orders"]}) == 1
    assert {order(x).status for x in (a.order_id, b.order_id)} == {"trip_started"}
    assert call("POST /trips", v.user_id, body={"orderIds": [a.order_id]})["body"]["code"] == "trip_active"


def test_place_lists_show_only_their_own_deliveries(world, mine):
    o, _ = mine
    listed = call("GET /warehouse/orders", o.warehouse_id)["body"]["orders"]
    assert o.order_id in {x["orderId"] for x in listed}
    assert all(order(x["orderId"]).warehouse_id == o.warehouse_id for x in listed)
    [mine_view] = [x for x in listed if x["orderId"] == o.order_id]
    assert mine_view["volunteer"]["name"] and mine_view["shelter"]["address"] and "warehouse" not in mine_view
    assert call("GET /shelter/deliveries", o.warehouse_id)["status"] == 403
    assert o.order_id in {x["orderId"] for x in call("GET /shelter/deliveries", o.shelter_id)["body"]["orders"]}


def test_a_regenerated_code_revokes_the_old_one_even_mid_check(world, mine, monkeypatch):
    o, vid = mine
    walk_to_shelter(world, o, vid)
    old = call("GET /orders/{orderId}/otp", o.shelter_id, o.order_id)["body"]["code"]
    stale = order(o.order_id)  # read before the shelter regenerates
    call("POST /orders/{orderId}/otp/regenerate", o.shelter_id, o.order_id)
    with pytest.raises(delivery.ApiError):
        delivery.check_otp(stale, old, AT)
    assert order(o.order_id).status == "awaiting_otp"


def test_a_right_guess_racing_a_wrong_one_cant_skip_the_count(world, mine):
    o, vid = mine
    walk_to_shelter(world, o, vid)
    code = call("GET /orders/{orderId}/otp", o.shelter_id, o.order_id)["body"]["code"]
    seen = order(o.order_id)  # both guesses read attempts = 0
    assert delivery.check_otp(seen, f"{(int(code) + 1) % 10**6:06d}", AT) == "awaiting_otp"
    with pytest.raises(delivery.ApiError):
        delivery.check_otp(seen, code, AT)  # its read is stale: one guess per counted attempt
    assert order(o.order_id).status == "awaiting_otp" and order(o.order_id).otp_attempts == 1


def test_one_order_matched_on_a_weight_allowance_can_still_start(world, mine):
    o, vid = mine
    db.table("Users").update_item(Key={"userId": vid}, UpdateExpression="SET volunteer.carryCapacityKg = :c",
                                  ExpressionAttributeValues={":c": max(1, int(o.weight_kg) - 1)})  # under the order
    assert call("POST /trips", vid, body={"orderIds": [o.order_id]})["status"] == 200


def test_two_plain_code_views_issue_only_one_code(world, mine):
    o, vid = mine
    walk_to_shelter(world, o, vid)
    stale = order(o.order_id)  # both screens loaded before either issued
    code, _ = delivery.issue_otp(stale, AT, first_only=True)
    with pytest.raises(delivery.ApiError) as e:
        delivery.issue_otp(stale, AT, first_only=True)
    assert e.value.code == "code_shown"
    assert call("POST /orders/{orderId}/otp", vid, o.order_id, {"code": code})["body"]["status"] == "completed"


def test_position_time_is_the_servers(world, mine):
    o, vid = mine
    call("POST /trips", vid, body={"orderIds": [o.order_id]})
    future = (AT + timedelta(hours=5)).isoformat()
    call("POST /location", vid, body={"point": {"lat": 17.4, "lng": 78.4}, "accuracyM": 5, "ts": future})
    assert world.positions[vid]["SampleTime"] == AT


def test_reached_uses_the_fix_sent_with_the_tap(world, mine):
    o, vid = mine
    call("POST /trips", vid, body={"orderIds": [o.order_id]})
    wh = user(o.warehouse_id).place.point
    far = {"lat": wh.lat + 0.01, "lng": wh.lng}
    stand_at(world, vid, wh, ago=timedelta(minutes=30))  # the tracker's last kept fix is stale
    r = call("POST /orders/{orderId}/reached-warehouse", vid, o.order_id, {"point": far, "accuracyM": 5})
    assert r["body"]["code"] == "not_there"
    r = call("POST /orders/{orderId}/reached-warehouse", vid, o.order_id, {"point": {"lat": wh.lat, "lng": wh.lng}, "accuracyM": 5})
    assert r["status"] == 200 and not order(o.order_id).gps_unverified_warehouse
    assert world.positions[vid]["SampleTime"] == AT  # also stored for the place's view


def test_a_rough_fix_cant_prove_arrival(world, mine):
    o, vid = mine
    call("POST /trips", vid, body={"orderIds": [o.order_id]})
    wh = user(o.warehouse_id).place.point
    r = call("POST /orders/{orderId}/reached-warehouse", vid, o.order_id, {"point": {"lat": wh.lat, "lng": wh.lng}, "accuracyM": 500})
    assert r["body"]["code"] == "no_position" and order(o.order_id).status == "trip_started"
