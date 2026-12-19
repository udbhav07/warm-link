"""Agent-2 Round 1 and accepting pings (FR-3.1 to FR-3.4, FR-8.1, FR-8.2, FR-8.2a, FR-8.2b, FR-8.4, Q7)."""

import json
from datetime import timedelta

import pytest

from conftest import ASSIGNMENT_NOW
from warmlink.allocation import run as runs
from warmlink.matching import accept, agent2, pings_api
from warmlink.matching.rules import fit, pickup_deadline, quiet
from warmlink.shared import db
from warmlink.shared.enums import RunTrigger
from warmlink.shared.models import Order, Ping, Point, StayLocation, User, VolunteerProfile

AT = ASSIGNMENT_NOW + timedelta(hours=1)  # 06:00 IST, just after quiet hours


@pytest.fixture
def run_id(queues):
    started = runs.start(RunTrigger.SCHEDULED, ASSIGNMENT_NOW)
    [msg] = queues("allocation")
    runs.run_instance(msg["runId"], msg["instance"])
    queues("round1")
    return started["runId"]


def call(route: str, sub: str, order_id: str | None = None, body: dict | None = None) -> dict:
    event = {
        "routeKey": route,
        "body": json.dumps(body) if body is not None else None,
        "pathParameters": {"orderId": order_id} if order_id else None,
        "requestContext": {"authorizer": {"jwt": {"claims": {"sub": sub}}}},
    }
    r = pings_api.handler(event, None)
    return {"status": r["statusCode"], "body": json.loads(r["body"]) if r["body"] else None}


def pings_of(order_id: str) -> list[Ping]:
    items = db.table("Pings").query(KeyConditionExpression="orderId = :o", ExpressionAttributeValues={":o": order_id})["Items"]
    return [Ping.model_validate(db.from_ddb(i)) for i in items]


def order(order_id: str) -> Order:
    return Order.model_validate(db.from_ddb(db.table("Orders").get_item(Key={"orderId": order_id})["Item"]))


def user(uid: str) -> User:
    return User.model_validate(db.from_ddb(db.table("Users").get_item(Key={"userId": uid})["Item"]))


def all_orders() -> list[Order]:
    return [Order.model_validate(db.from_ddb(i)) for i in db.table("Orders").scan()["Items"]]


# ---------------------------------------------------------------- the rule


def _profile(**kw) -> VolunteerProfile:
    base = dict(stay_locations=[StayLocation(label="Home", point=Point(lat=17.40, lng=78.40))], carry_capacity_kg=10,
                max_trip_km=10, max_stay_to_warehouse_km=10, trips_per_day=1)
    return VolunteerProfile(**(base | kw))


WH, SH = Point(lat=17.42, lng=78.40), Point(lat=17.45, lng=78.40)  # ~2.2 km stay->wh, ~3.3 km trip


def test_weight_tolerance_grows_by_round():
    assert fit(_profile(), 10.2, WH, SH, 1, 0) is not None  # +2% fits Round 1 (3%)
    assert fit(_profile(), 10.5, WH, SH, 1, 0) is None  # +5% doesn't
    round2 = _profile(stay_locations=[StayLocation(label="Far", point=Point(lat=17.375, lng=78.40))])  # ~5 km away
    assert fit(round2, 10.5, WH, SH, 2, 0) is not None  # +5% fits Round 2 (10%)


def test_band_is_stay_to_warehouse_only():
    near = _profile()
    assert fit(near, 5, WH, SH, 1, 0).stay_km < 5
    assert fit(near, 5, WH, SH, 2, 0) is None  # 2.2 km is below Round 2's 4 km band


def test_round_4_allows_one_extra_trip():
    far = _profile(stay_locations=[StayLocation(label="Far", point=Point(lat=17.32, lng=78.40))], max_stay_to_warehouse_km=20)
    assert fit(far, 5, WH, SH, 4, 1) is not None and fit(far, 5, WH, SH, 4, 2) is None
    assert fit(_profile(), 5, WH, SH, 1, 1) is None  # Rounds 1-3: no extra


def test_within_limits_come_before_tolerance():
    exact, over = fit(_profile(), 9, WH, SH, 1, 0), fit(_profile(), 10.2, WH, SH, 1, 0)
    assert not exact.needs_tolerance and over.needs_tolerance and exact.order < over.order


def test_quiet_hours_and_deadline():
    assert quiet(ASSIGNMENT_NOW) and not quiet(AT)
    assert pickup_deadline(AT).astimezone(ASSIGNMENT_NOW.tzinfo).strftime("%H:%M") == "16:30"  # later than +90 min
    late = ASSIGNMENT_NOW + timedelta(hours=11)  # 16:00 IST: 16:30 is too soon, so accept + 90 min
    assert pickup_deadline(late).astimezone(ASSIGNMENT_NOW.tzinfo).strftime("%H:%M") == "17:30"


# ---------------------------------------------------------------- Agent-2


def test_round1_pings_only_eligible_volunteers_at_most_ten(run_id):
    result = agent2.round1(run_id, AT)
    assert result["orders"] == 8 and result["pings"] > 0
    for o in all_orders():
        assert order(o.order_id).round_started_at is not None
        wh, sh = user(o.warehouse_id), user(o.shelter_id)
        pings = pings_of(o.order_id)
        assert len(pings) <= 10
        for p in pings:
            v = user(p.volunteer_id)
            assert v.volunteer.available  # FR-3.0
            assert fit(v.volunteer, o.weight_kg, wh.place.point, sh.place.point, 1, 0) is not None


def test_round1_is_idempotent(run_id):
    first = agent2.round1(run_id, AT)
    again = agent2.round1(run_id, AT + timedelta(minutes=1))
    assert again["orders"] == 0 and sum(len(pings_of(o.order_id)) for o in all_orders()) == first["pings"]


def test_quiet_hours_put_the_message_back(run_id, monkeypatch):
    sent = []
    monkeypatch.setattr(agent2, "_now", lambda: ASSIGNMENT_NOW)  # 05:00 IST
    monkeypatch.setattr(agent2.boto3, "client", lambda name: type("S", (), {"send_message": lambda self, **kw: sent.append(kw)})())
    out = agent2.handler({"Records": [{"messageId": "1", "body": json.dumps({"runId": run_id})}]}, None)
    assert out == {"batchItemFailures": []} and sent[0]["DelaySeconds"] == 900
    assert all(order(o.order_id).round_started_at is None for o in all_orders())


# ---------------------------------------------------------------- accept (FR-3.4)


def _pinged_twice(run_id) -> tuple[Order, list[Ping]]:
    agent2.round1(run_id, AT)
    for o in all_orders():
        ps = pings_of(o.order_id)
        if len(ps) >= 2:
            return o, ps
    pytest.skip("fixture has no order pinged to two volunteers")


def _accept_and_process(monkeypatch, sub: str, ping: Ping, at=AT) -> dict:
    monkeypatch.setattr(pings_api, "_now", lambda: at)
    r = call("POST /pings/{orderId}/accept", sub, ping.order_id, {"pingId": ping.ping_id})
    if r["status"] == 202:
        accept.process(ping.order_id, sub, ping.ping_id, at)
    return r


def test_first_accept_wins_and_the_second_loses(run_id, monkeypatch):
    o, (p1, p2, *_) = _pinged_twice(run_id)
    assert _accept_and_process(monkeypatch, p1.volunteer_id, p1)["body"] == {"status": "pending"}
    _accept_and_process(monkeypatch, p2.volunteer_id, p2)
    assert call("GET /pings/{orderId}/status", p1.volunteer_id, o.order_id)["body"] == {"status": "won"}
    assert call("GET /pings/{orderId}/status", p2.volunteer_id, o.order_id)["body"] == {"status": "lost"}
    got = order(o.order_id)
    assert got.volunteer_id == p1.volunteer_id and got.status == "confirmed" and got.deadline is not None
    counter = db.table("TripCounters").get_item(Key={"volunteerId": p1.volunteer_id, "date": "2026-12-21"})["Item"]
    assert counter["confirmedTrips"] == 1


def test_a_retried_accept_from_the_winner_is_confirmed_again(run_id, monkeypatch):
    o, (p1, *_) = _pinged_twice(run_id)
    _accept_and_process(monkeypatch, p1.volunteer_id, p1)
    assert _accept_and_process(monkeypatch, p1.volunteer_id, p1)["body"] == {"status": "won"}
    assert accept.process(o.order_id, p1.volunteer_id, p1.ping_id, AT) == "won"
    counter = db.table("TripCounters").get_item(Key={"volunteerId": p1.volunteer_id, "date": "2026-12-21"})["Item"]
    assert counter["confirmedTrips"] == 1  # counted once


def test_an_expired_ping_cant_be_accepted(run_id, monkeypatch):
    _, (p1, *_) = _pinged_twice(run_id)
    assert _accept_and_process(monkeypatch, p1.volunteer_id, p1, at=AT + timedelta(minutes=16))["status"] == 410


def test_a_taken_order_disappears_from_other_volunteers_pings(run_id, monkeypatch):
    o, (p1, p2, *_) = _pinged_twice(run_id)
    monkeypatch.setattr(pings_api, "_now", lambda: AT)
    assert o.order_id in {p["orderId"] for p in call("GET /pings", p2.volunteer_id)["body"]["pings"]}
    _accept_and_process(monkeypatch, p1.volunteer_id, p1)
    assert o.order_id not in {p["orderId"] for p in call("GET /pings", p2.volunteer_id)["body"]["pings"]}


def test_ping_view_has_areas_not_addresses(run_id, monkeypatch):
    _, (p1, *_) = _pinged_twice(run_id)
    monkeypatch.setattr(pings_api, "_now", lambda: AT)
    view = call("GET /pings", p1.volunteer_id)["body"]["pings"][0]
    assert set(view) == {"orderId", "pingId", "round", "warehouseArea", "shelterArea", "stayToWarehouseKm", "tripKm", "weightKg", "pieceCount", "expiresAt"}


def test_trip_limit_makes_a_later_accept_lose(run_id, monkeypatch):
    agent2.round1(run_id, AT)
    by_volunteer: dict[str, list[Ping]] = {}
    for o in all_orders():
        for p in pings_of(o.order_id):
            by_volunteer.setdefault(p.volunteer_id, []).append(p)
    vid, ps = next(((v, ps) for v, ps in by_volunteer.items() if len(ps) >= user(v).volunteer.trips_per_day + 1), (None, None))
    if vid is None:
        pytest.skip("no volunteer pinged for more orders than their trips per day")
    results = []
    for p in ps[: user(vid).volunteer.trips_per_day + 1]:
        _accept_and_process(monkeypatch, vid, p)
        results.append(call("GET /pings/{orderId}/status", vid, p.order_id)["body"]["status"])
    assert results[-1] == "lost" and results.count("won") == user(vid).volunteer.trips_per_day


def test_dismissed_ping_cant_be_accepted(run_id, monkeypatch):
    _, (p1, *_) = _pinged_twice(run_id)
    monkeypatch.setattr(pings_api, "_now", lambda: AT)
    assert call("POST /pings/{orderId}/dismiss", p1.volunteer_id, p1.order_id)["status"] == 204
    assert _accept_and_process(monkeypatch, p1.volunteer_id, p1)["status"] == 409


def test_accept_goes_on_the_fifo_queue_grouped_by_order(run_id, monkeypatch, queues):
    _, (p1, *_) = _pinged_twice(run_id)
    monkeypatch.setattr(pings_api, "_now", lambda: AT)
    call("POST /pings/{orderId}/accept", p1.volunteer_id, p1.order_id, {"pingId": p1.ping_id})
    assert queues("accepts") == [{"orderId": p1.order_id, "volunteerId": p1.volunteer_id, "pingId": p1.ping_id}]
