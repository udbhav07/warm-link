"""Agent-3 rounds 2 to 4, giving an order up, re-entry after a cancel, and the missed-timer sweep (FR-8.3 to FR-8.7)."""

import json
from datetime import UTC, timedelta

import boto3

from test_delivery import confirm
from test_matching import AT, all_orders, order, pings_of, run_id  # noqa: F401  (run_id is a fixture)
from warmlink.delivery import orders as delivery
from warmlink.matching import agent2, agent3, timers
from warmlink.shared import db
from warmlink.shared.models import Bundle, Request

WINDOW = timers.window()


def schedules() -> list[dict]:
    s = boto3.client("scheduler", region_name="ap-south-1")
    return [s.get_schedule(Name=x["Name"]) for x in s.list_schedules()["Schedules"]]


def timer_for(order_id: str, action: str = "close", round_: int = 1) -> dict:
    [t] = [s for s in schedules() if (i := json.loads(s["Target"]["Input"]))["orderId"] == order_id
           and i["action"] == action and i["round"] == round_]
    return t


def started(run_id: str) -> list:
    agent2.round1(run_id, AT)
    return [o for o in all_orders() if o.round_started_at]


def test_round1_leaves_a_close_timer_per_order(run_id):
    for o in started(run_id):
        t = timer_for(o.order_id)
        fire = AT + (WINDOW if pings_of(o.order_id) else timers.SOON)
        assert t["ScheduleExpression"] == f"at({fire.astimezone(UTC):%Y-%m-%dT%H:%M:%S})" and t["ActionAfterCompletion"] == "DELETE"
        assert json.loads(t["Target"]["Input"]) == {"action": "close", "orderId": o.order_id, "round": 1, "startedAt": AT.isoformat()}


def test_closing_a_round_opens_the_next_band_without_repeating_anyone(run_id):
    o = started(run_id)[0]
    before = {p.volunteer_id for p in pings_of(o.order_id)}
    later = AT + WINDOW
    assert agent3.close(o.order_id, 1, AT, later) == "round_2"
    after = order(o.order_id)
    assert after.round == 2 and after.round_started_at == later
    round2 = [p for p in pings_of(o.order_id) if p.round == 2]
    assert not {p.volunteer_id for p in round2} & before  # FR-8.4
    assert json.loads(timer_for(o.order_id, "close", 2)["Target"]["Input"])["startedAt"] == later.isoformat()


def test_a_duplicate_or_late_timer_changes_nothing(run_id):
    o = started(run_id)[0]
    later = AT + WINDOW
    assert agent3.close(o.order_id, 1, AT, later) == "round_2"
    assert agent3.close(o.order_id, 1, AT, later) == "noop"  # the same timer twice
    assert agent3.close(o.order_id, 2, AT, later) == "noop"  # not this round entry's timer
    assert order(o.order_id).round == 2


def test_a_taken_order_is_left_alone(run_id):
    o = started(run_id)[0]
    vid = pings_of(o.order_id)[0].volunteer_id if pings_of(o.order_id) else "V01"
    confirm(o, vid)
    assert agent3.close(o.order_id, 1, AT, AT + WINDOW) == "noop"
    assert order(o.order_id).status == "confirmed"


def test_after_round_4_the_order_gives_everything_back(run_id):
    o = started(run_id)[0]
    bundles_before = {i["bundleId"]: Bundle.model_validate(db.from_ddb(i)) for i in db.table("Bundles").scan()["Items"]}
    at = AT
    for r in (1, 2, 3):
        assert agent3.close(o.order_id, r, order(o.order_id).round_started_at, at + WINDOW) == f"round_{r + 1}"
        at += WINDOW
    assert agent3.close(o.order_id, 4, order(o.order_id).round_started_at, at + WINDOW) == "unassigned"
    gone = order(o.order_id)
    assert gone.status == "unassigned" and gone.unassigned_reason == "after_round_4" and gone.round_started_at is None
    for line in o.lines:  # FR-8.5: pieces Available again, request lines Open again
        b = Bundle.model_validate(db.from_ddb(db.table("Bundles").get_item(Key={"warehouseId": o.warehouse_id, "bundleId": line.bundle_id})["Item"]))
        assert b.available_count == bundles_before[line.bundle_id].available_count + sum(
            x.qty for x in o.lines if x.bundle_id == line.bundle_id)
        req = Request.model_validate(db.from_ddb(db.table("Requests").get_item(Key={"shelterId": o.shelter_id, "requestId": line.request_id})["Item"]))
        assert next(x for x in req.lines if x.line_no == line.line_no).open_qty >= line.qty
    notes = {i["userId"] for i in db.table("Notifications").scan()["Items"] if i["type"] == "order_unassigned"}
    assert notes == {o.warehouse_id, o.shelter_id}
    assert agent3.close(o.order_id, 4, None, at + 2 * WINDOW) == "noop"  # a repeat doesn't give stock back twice


def test_no_round_runs_into_quiet_hours(run_id):
    o = started(run_id)[0]
    late = AT.replace(hour=22, minute=10)  # AT is in IST; the window would end in quiet hours
    assert agent3.close(o.order_id, 1, AT, late) == "unassigned"
    assert order(o.order_id).unassigned_reason == "quiet_hours"


def test_a_volunteer_cancel_re_enters_the_same_round(run_id):
    o = started(run_id)[0]
    vid = "V-cancel"
    confirm(o, vid)
    delivery.volunteer_cancel(order(o.order_id), "flat tyre", AT + timedelta(minutes=5))
    back = order(o.order_id)
    assert back.status == "awaiting_volunteer" and back.round == 1 and back.round_started_at is None
    t = timer_for(o.order_id, "reenter")
    assert json.loads(t["Target"]["Input"])["round"] == 1
    when = AT + timedelta(minutes=6)
    assert agent3.reenter(o.order_id, 1, when) == "round_1"
    assert order(o.order_id).round_started_at == when  # a fresh window (FR-8.7)
    assert agent3.reenter(o.order_id, 1, when) == "noop"


def test_the_sweep_closes_rounds_whose_timer_never_fired(run_id):
    o = started(run_id)[0]
    assert agent3.sweep(AT + WINDOW) == {"closed": 0, "reentered": 0}  # still inside the window
    done = agent3.sweep(AT + WINDOW + agent3.STUCK_AFTER + timedelta(minutes=1))
    assert done["closed"] >= 1 and order(o.order_id).round == 2
    assert agent3.sweep(AT.replace(hour=22, minute=30)) == {"skipped": "quiet_hours"}
