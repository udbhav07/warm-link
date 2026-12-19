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
