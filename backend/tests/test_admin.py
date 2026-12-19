"""Admin views (FR-6.2 orders and requests, FR-6.3 runs with reasons, FR-6.5 flags)."""

import json
from datetime import UTC, datetime

import pytest

from conftest import ASSIGNMENT_NOW
from warmlink.admin import handler
from warmlink.allocation import run as runs
from warmlink.shared import db
from warmlink.shared.enums import RunTrigger
from warmlink.shared.models import User


@pytest.fixture
def ran(queues):
    db.table("Users").put_item(Item=db.to_ddb(User(
        user_id="A1", role="admin", name="Admin", phone="+919899999990", email="a1@example.com",
        created_at=datetime.now(UTC)).to_item()))
    run_id = runs.start(RunTrigger.SCHEDULED, ASSIGNMENT_NOW)["runId"]
    [msg] = queues("allocation")
    runs.run_instance(msg["runId"], msg["instance"])
    return run_id


def call(route: str, sub: str = "A1", run_id: str | None = None, query: dict | None = None) -> dict:
    event = {"routeKey": route, "body": None, "queryStringParameters": query,
             "pathParameters": {"runId": run_id} if run_id else None,
             "requestContext": {"authorizer": {"jwt": {"claims": {"sub": sub}}}}}
    r = handler.handler(event, None)
    return {"status": r["statusCode"], "body": json.loads(r["body"]) if r["body"] else None}


def test_runs_list_and_detail_show_orders_with_reasons(ran):
    [run] = call("GET /admin/runs")["body"]["runs"]
    assert run["runId"] == ran and run["orderCount"] > 0
    assert run["leftOut"] == ["Patancheru Shelter"]  # S6 has no usable pair (fixture)
    detail = call("GET /admin/runs/{runId}", run_id=ran)["body"]
    assert len(detail["orders"]) == run["orderCount"]
    assert all(o["reason"] and o["warehouse"] and o["shelter"] for o in detail["orders"])
    assert "otpHash" not in json.dumps(detail)
    assert call("GET /admin/runs/{runId}", run_id="nope")["status"] == 404


def test_orders_filter_by_status_and_requests_resolve_shelter_names(ran):
    every = call("GET /admin/orders")["body"]["orders"]
    assert every and {o["status"] for o in every} == {"awaiting_volunteer"}
    assert call("GET /admin/orders", query={"status": "completed"})["body"]["orders"] == []
    reqs = call("GET /admin/requests")["body"]["requests"]
    assert {r["shelter"] for r in reqs} >= {"Begumpet Night Shelter"}


def test_flags_cover_lockouts_no_shows_and_unassigned(ran):
    orders = db.table("Orders").scan()["Items"]
    for o, status in zip(orders, ("otp_flagged", "expired", "unassigned")):
        db.table("Orders").update_item(Key={"orderId": o["orderId"]}, UpdateExpression="SET #s = :s",
                                       ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": status})
    db.table("Users").delete_item(Key={"userId": orders[0]["shelterId"]})  # a removed account must not break the view
    kinds = sorted(f["kind"] for f in call("GET /admin/flags")["body"]["flags"])
    assert kinds == ["no_show", "otp_lockout", "unassigned"]


@pytest.mark.parametrize("sub", ["W1", "S1", "V01"])
def test_only_admins_reach_admin_views(ran, sub):
    assert call("GET /admin/orders", sub=sub)["status"] == 403


def test_a_skipped_order_isnt_counted_in_the_run_list(ran):
    inst = next(i for i in db.table("AgentRuns").scan()["Items"] if i["instance"] != "run")
    gone = inst["plannedOrderIds"][0]
    db.table("AgentRuns").update_item(Key={"runId": inst["runId"], "instance": inst["instance"]},
                                      UpdateExpression="SET skippedOrderIds = :s", ExpressionAttributeValues={":s": [gone]})
    db.table("Orders").delete_item(Key={"orderId": gone})  # skipped at save: never written
    [run] = call("GET /admin/runs")["body"]["runs"]
    assert run["orderCount"] == len(call("GET /admin/runs/{runId}", run_id=ran)["body"]["orders"])


# ---------------------------------------------------------------- cancel, Goods returned, Lost (FR-6.5)

from warmlink.delivery import handler as place_handler  # noqa: E402
from warmlink.delivery import orders as delivery  # noqa: E402
from warmlink.shared.models import Bundle, Order, Request  # noqa: E402


def post(route: str, oid: str, body: dict | None = None) -> dict:
    event = {"routeKey": route, "body": json.dumps(body) if body else None, "pathParameters": {"id": oid},
             "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "A1"}}}}}
    r = handler.handler(event, None)
    return {"status": r["statusCode"], "body": json.loads(r["body"]) if r["body"] else None}


def first_order() -> Order:
    return Order.model_validate(db.from_ddb(sorted(db.table("Orders").scan()["Items"], key=lambda i: i["orderId"])[0]))


def counts(o: Order) -> dict:
    b = Bundle.model_validate(db.from_ddb(db.table("Bundles").get_item(
        Key={"warehouseId": o.warehouse_id, "bundleId": o.lines[0].bundle_id})["Item"]))
    return {"available": b.available_count, "reserved": b.reserved_count, "handedOver": b.handed_over_count,
            "unresolved": b.unresolved_count, "lost": b.lost_count}


def open_qty(o: Order) -> int:
    line = o.lines[0]
    r = Request.model_validate(db.from_ddb(db.table("Requests").get_item(
        Key={"shelterId": o.shelter_id, "requestId": line.request_id})["Item"]))
    return next(x.open_qty for x in r.lines if x.line_no == line.line_no)


def handed_over(o: Order) -> Order:
    """The order confirmed to V02 and its goods given, as the delivery flow leaves it."""
    db.table("Orders").update_item(Key={"orderId": o.order_id}, UpdateExpression="SET volunteerId = :v, acceptedAt = :a",
                                   ExpressionAttributeValues={":v": "V02", ":a": ASSIGNMENT_NOW.isoformat()})
    o = delivery.load(o.order_id)
    o = o.model_copy(update={"status": "goods_given"})
    db.table("Orders").meta.client.transact_write_items(TransactItems=[
        {"Update": {"TableName": db.table("Orders").name, "Key": {"orderId": o.order_id},
                    "UpdateExpression": "SET #s = :s", "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": {":s": "goods_given"}}},
        *delivery.move_stock(o, "reservedCount", "handedOverCount")])
    return delivery.load(o.order_id)


def test_cancel_before_pickup_gives_stock_requests_and_the_trip_back(ran):
    o = first_order()
    before, wanted = counts(o), open_qty(o)
    db.table("Orders").update_item(Key={"orderId": o.order_id},
                                   UpdateExpression="SET #s = :s, volunteerId = :v, acceptedAt = :a",
                                   ExpressionAttributeNames={"#s": "status"},
                                   ExpressionAttributeValues={":s": "confirmed", ":v": "V02", ":a": ASSIGNMENT_NOW.isoformat()})
    day = ASSIGNMENT_NOW.date().isoformat()
    db.table("TripCounters").put_item(Item={"volunteerId": "V02", "date": day, "confirmedTrips": 1})
    r = post("POST /admin/orders/{id}/cancel", o.order_id, {"reason": "shelter closed"})
    assert r["status"] == 200 and r["body"]["status"] == "cancelled"
    q = o.lines[0].qty
    assert counts(o)["available"] == before["available"] + q and counts(o)["reserved"] == before["reserved"] - q
    assert open_qty(o) == wanted + q
    assert db.table("TripCounters").get_item(Key={"volunteerId": "V02", "date": day})["Item"]["confirmedTrips"] == 0
    assert post("POST /admin/orders/{id}/cancel", o.order_id, {"reason": "again"})["status"] == 409


def test_cancel_after_handover_waits_as_unresolved_until_returned(ran):
    o = handed_over(first_order())
    q, wanted = o.lines[0].qty, open_qty(o)
    before = counts(o)
    assert post("POST /admin/orders/{id}/cancel", o.order_id, {"reason": "volunteer unreachable"})["body"]["status"] == "unresolved"
    assert counts(o)["unresolved"] == before["unresolved"] + q and counts(o)["handedOver"] == before["handedOver"] - q
    assert open_qty(o) == wanted  # the goods aren't back yet
    event = {"routeKey": "POST /orders/{orderId}/goods-returned", "body": None, "pathParameters": {"orderId": o.order_id},
             "requestContext": {"authorizer": {"jwt": {"claims": {"sub": o.warehouse_id}}}}}
    assert place_handler.handler(event, None)["statusCode"] == 200
    assert delivery.load(o.order_id).status == "returned"
    assert counts(o)["available"] == before["available"] + q and counts(o)["unresolved"] == before["unresolved"]
    assert open_qty(o) == wanted + q


def test_unresolved_goods_can_be_marked_lost_by_admin_only(ran):
    o = handed_over(first_order())
    post("POST /admin/orders/{id}/cancel", o.order_id, {"reason": "gone"})
    before, wanted = counts(o), open_qty(o)
    assert post("POST /admin/orders/{id}/mark-lost", o.order_id)["body"]["status"] == "lost"
    assert counts(o)["lost"] == before["lost"] + o.lines[0].qty and counts(o)["unresolved"] == before["unresolved"] - o.lines[0].qty
    assert counts(o)["available"] == before["available"]  # lost pieces never come back
    assert open_qty(o) == wanted + o.lines[0].qty  # but the shelter's need reopens
    assert post("POST /admin/orders/{id}/mark-lost", o.order_id)["status"] == 409


def test_cancel_needs_a_reason(ran):
    assert post("POST /admin/orders/{id}/cancel", first_order().order_id, {})["status"] == 400


def test_cancel_works_when_the_trip_counter_is_gone(ran):
    o = first_order()
    db.table("Orders").update_item(Key={"orderId": o.order_id},
                                   UpdateExpression="SET #s = :s, volunteerId = :v, acceptedAt = :a",
                                   ExpressionAttributeNames={"#s": "status"},
                                   ExpressionAttributeValues={":s": "confirmed", ":v": "V02", ":a": ASSIGNMENT_NOW.isoformat()})
    # no TripCounters row: it expired, or a demo reset removed it
    assert post("POST /admin/orders/{id}/cancel", o.order_id, {"reason": "late"})["body"]["status"] == "cancelled"


# ---------------------------------------------------------------- problem reports (FR-5.8)


def report(o: Order, text: str | None) -> int:
    event = {"routeKey": "POST /orders/{orderId}/problem", "body": json.dumps({"text": text} if text else {}),
             "pathParameters": {"orderId": o.order_id},
             "requestContext": {"authorizer": {"jwt": {"claims": {"sub": o.shelter_id}}}}}
    return place_handler.handler(event, None)["statusCode"]


def test_shelter_reports_a_problem_once_and_admin_sees_it(ran):
    o = first_order()
    assert report(o, "2 blankets missing") == 409  # not completed yet
    db.table("Orders").update_item(Key={"orderId": o.order_id}, UpdateExpression="SET #s = :s",
                                   ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": "completed"})
    assert report(o, None) == 400
    assert report(o, "2 blankets missing") == 200
    assert report(o, "and a sweater") == 409
    [flag] = [f for f in call("GET /admin/flags")["body"]["flags"] if f["kind"] == "problem_report"]
    assert flag["entityId"] == o.order_id and flag["note"] == "2 blankets missing"


def test_a_blank_report_is_refused_and_the_warehouse_never_sees_reports(ran):
    o = first_order()
    db.table("Orders").update_item(Key={"orderId": o.order_id}, UpdateExpression="SET #s = :s",
                                   ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": "completed"})
    assert report(o, "   ") == 400
    assert report(o, "wet blankets") == 200
    event = {"routeKey": "GET /orders/{orderId}", "body": None, "pathParameters": {"orderId": o.order_id},
             "requestContext": {"authorizer": {"jwt": {"claims": {"sub": o.warehouse_id}}}}}
    assert json.loads(place_handler.handler(event, None)["body"]).get("problem") is None


def handle(kind: str, entity_id: str, sub: str = "A1") -> dict:
    event = {"routeKey": "POST /admin/flags/handled", "body": json.dumps({"kind": kind, "entityId": entity_id}),
             "pathParameters": None, "requestContext": {"authorizer": {"jwt": {"claims": {"sub": sub}}}}}
    r = handler.handler(event, None)
    return {"status": r["statusCode"], "body": json.loads(r["body"])}


def test_admin_marks_flags_handled_once_and_they_stay_hidden(ran):
    o = first_order()
    db.table("Orders").update_item(Key={"orderId": o.order_id}, UpdateExpression="SET #s = :s, unassignedReason = :r",
                                   ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": "unassigned", ":r": "x"})
    b = db.table("Bundles").scan()["Items"][0]
    db.table("Bundles").update_item(Key={"warehouseId": b["warehouseId"], "bundleId": b["bundleId"]}, UpdateExpression="SET weightFlagged = :t",
                                    ExpressionAttributeValues={":t": True})
    r = db.table("Requests").scan()["Items"][0]
    db.table("Requests").update_item(Key={"shelterId": r["shelterId"], "requestId": r["requestId"]}, UpdateExpression="SET readFlagged = :t",
                                     ExpressionAttributeValues={":t": True})
    flags = {(f["kind"], f["entityId"]): f["canHandle"] for f in call("GET /admin/flags")["body"]["flags"]}
    assert flags[("unassigned", o.order_id)] and flags[("weight_estimate", b["bundleId"])] and flags[("urgency_read", r["requestId"])]

    for kind, eid in (("unassigned", o.order_id), ("weight_estimate", b["bundleId"]), ("urgency_read", r["requestId"])):
        out = handle(kind, eid)
        assert out["status"] == 200 and (kind, eid) not in {(f["kind"], f["entityId"]) for f in out["body"]["flags"]}
        assert handle(kind, eid)["status"] == 200  # a double tap is fine
    audit = db.table("AuditLog").scan()["Items"]
    assert sum(a["action"] == "flag_handled" for a in audit) == 3  # once each, not per tap
    assert handle("no_show", "nope")["status"] == 404
    assert handle("unresolved", o.order_id)["status"] == 400  # needs Goods returned or Mark lost, not dismissal
    assert handle("unassigned", o.order_id, sub="V02")["status"] == 403


def test_gps_marks_are_per_side_and_a_flag_must_be_raised_to_be_handled(ran):
    o = first_order()
    db.table("Orders").update_item(Key={"orderId": o.order_id}, UpdateExpression="SET #s = :s, volunteerId = :v",
                                   ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": "confirmed", ":v": "V02"})
    assert handle("gps_unverified", o.order_id)["status"] == 409  # nothing raised yet: no advance marks

    def gps(side: str) -> None:
        db.table("Orders").update_item(Key={"orderId": o.order_id}, UpdateExpression=f"SET gpsUnverified{side} = :t",
                                       ExpressionAttributeValues={":t": True})

    def shown() -> bool:
        return ("gps_unverified", o.order_id) in {(f["kind"], f["entityId"]) for f in call("GET /admin/flags")["body"]["flags"]}

    gps("Warehouse")
    assert shown() and handle("gps_unverified", o.order_id)["status"] == 200 and not shown()
    gps("Shelter")
    assert shown()  # I'm here at the shelter is new: it shows again
    assert handle("gps_unverified", o.order_id)["status"] == 200 and not shown()
