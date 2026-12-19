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


def test_giving_up_restores_the_exact_request_quantities(run_id):
    o = started(run_id)[0]
    rid = o.lines[0].request_id
    get = lambda: Request.model_validate(db.from_ddb(db.table("Requests").get_item(Key={"shelterId": o.shelter_id, "requestId": rid})["Item"]))
    before = {x.line_no: x.open_qty for x in get().lines}
    agent3.unassign(order(o.order_id), AT, "after_round_4", expect_started=AT)
    give = {}
    for x in o.lines:
        if x.request_id == rid:
            give[x.line_no] = give.get(x.line_no, 0) + x.qty
    after = get()
    assert {x.line_no: x.open_qty for x in after.lines} == {n: before[n] + give.get(n, 0) for n in before}
    full = all(x.open_qty == x.qty for x in after.lines)
    assert after.status == ("open" if full else "partly_fulfilled")


def test_a_cancel_during_a_close_keeps_the_re_entry(run_id):
    o = started(run_id)[0]
    confirm(o, "V-race")
    delivery.volunteer_cancel(order(o.order_id), "race", AT)  # roundStartedAt removed, re-entry queued
    assert agent3.unassign(o, AT + WINDOW, "after_round_4", expect_started=AT) == "noop"  # close read the old entry
    assert order(o.order_id).status == "awaiting_volunteer"


def test_the_sweep_goes_on_past_a_bad_order(run_id, monkeypatch):
    first, *rest = started(run_id)
    real = agent3.close
    monkeypatch.setattr(agent3, "close", lambda oid, *a: (_ for _ in ()).throw(RuntimeError("boom")) if oid == first.order_id else real(oid, *a))
    done = agent3.sweep(AT + WINDOW + agent3.STUCK_AFTER + timedelta(minutes=1))
    assert done["failed"] == 1 and done["closed"] >= 1


def test_a_round_due_in_quiet_hours_is_given_up_even_when_swept_at_six(run_id):
    o = started(run_id)[0]
    due_at_night = AT.replace(hour=21, minute=50)
    db.table("Orders").update_item(Key={"orderId": o.order_id}, UpdateExpression="SET roundStartedAt = :t",
                                   ExpressionAttributeValues={":t": due_at_night.isoformat()})
    agent3.sweep(AT + timedelta(days=1))  # 06:00 next day
    assert order(o.order_id).unassigned_reason == "quiet_hours"


def test_the_handler_reads_the_timer_payload(run_id, monkeypatch):
    o = started(run_id)[0]
    monkeypatch.setattr(agent3, "_now", lambda: AT + WINDOW)
    assert agent3.handler({"action": "close", "orderId": o.order_id, "round": 1, "startedAt": AT.isoformat()}, None) == "round_2"


def test_an_order_whose_place_is_gone_gives_its_stock_back(run_id):
    o = started(run_id)[0]
    db.table("Users").delete_item(Key={"userId": o.shelter_id})
    assert agent3.close(o.order_id, 1, AT, AT + WINDOW) == "unassigned"
    assert order(o.order_id).unassigned_reason == "place_missing"
