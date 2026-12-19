"""Agent-3 (FR-8.3 to FR-8.7): closes a round when its timer fires and opens the next band, or gives the order up.

close   {orderId, round, startedAt}  only if the order still waits in that exact round entry (a duplicate or late
                                     timer is a no-op); Round 4 or quiet hours -> unassigned, else the next band
reenter {orderId, round}             a volunteer cancelled: the same band again with a fresh window (FR-8.7)
sweep   {sweep: true}                every 30 min outside quiet hours: rounds whose timer never fired
Unassigned orders give their stock back to Available and their request lines back to Open (FR-8.5).
"""

import json
import logging
from datetime import UTC, datetime, timedelta

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from warmlink.delivery.orders import move_stock, notify
from warmlink.matching import agent2, timers
from warmlink.matching.rules import quiet
from warmlink.shared import db
from warmlink.shared.enums import OrderStatus as S, RequestStatus
from warmlink.shared.models import Order, Request, User

log = logging.getLogger()
log.setLevel(logging.INFO)

LAST_ROUND = 4
STUCK_AFTER = timedelta(minutes=5)  # past its window by this much, a round's timer is taken as missed


def _now() -> datetime:
    return datetime.now(UTC)


def _load(order_id: str) -> Order | None:
    item = db.table("Orders").get_item(Key={"orderId": order_id}, ConsistentRead=True).get("Item")
    return Order.model_validate(db.from_ddb(item)) if item else None


def _waiting(o: Order | None, round_: int) -> bool:
    return o is not None and o.status == S.AWAITING_VOLUNTEER and o.volunteer_id is None and o.round == round_


def _late(at: datetime) -> bool:
    """FR-8.6: no round may run into quiet hours."""
    return quiet(at) or quiet(at + timers.window())


def _enter(o: Order, round_: int, at: datetime, *, expect_started: datetime | None) -> bool:
    """Claim a round entry: move to round_ with roundStartedAt = at, only from the entry we read."""
    cond = "#s = :w AND #r = :cur AND attribute_not_exists(volunteerId) AND " + (
        "roundStartedAt = :old" if expect_started else "attribute_not_exists(roundStartedAt)")
    values = {":w": S.AWAITING_VOLUNTEER.value, ":cur": o.round, ":n": round_, ":at": at.isoformat()}
    if expect_started:
        values[":old"] = expect_started.isoformat()
    try:
        db.table("Orders").update_item(
            Key={"orderId": o.order_id}, UpdateExpression="SET #r = :n, roundStartedAt = :at", ConditionExpression=cond,
            ExpressionAttributeNames={"#s": "status", "#r": "round"}, ExpressionAttributeValues=values,
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False  # someone else moved it first: their entry owns the round
        raise


def _places(o: Order) -> dict[str, User] | None:
    items = {pid: db.table("Users").get_item(Key={"userId": pid}).get("Item") for pid in (o.warehouse_id, o.shelter_id)}
    if not all(items.values()):
        log.error(json.dumps({"event": "order_place_missing", "orderId": o.order_id}))  # as Agent-2: skip, never ping
        return None
    return {pid: User.model_validate(db.from_ddb(i)) for pid, i in items.items()}


def _ping(o: Order, places: dict[str, User], round_: int, at: datetime) -> int:
    chosen = agent2.choose(o, places, agent2.volunteers(), round_, at, agent2.already_pinged(o.order_id))
    sent = agent2.send_pings(o, chosen, round_, at)
    log.info(json.dumps({"event": "round_started", "orderId": o.order_id, "round": round_, "pings": sent}))
    timers.after_pings(o.order_id, round_, at, sent)
    return sent


def close(order_id: str, round_: int, started_at: datetime | None, at: datetime) -> str:
    o = _load(order_id)
    if not _waiting(o, round_) or o.round_started_at is None or o.round_started_at != started_at:
        return "noop"  # taken, moved on, or a timer from an older entry of this round
    # A late close (the sweep at 06:00) is judged at the time the round was due too, so FR-8.6 still applies.
    if round_ >= LAST_ROUND or _late(at) or _late(started_at + timers.window()):
        return unassign(o, at, "after_round_4" if round_ >= LAST_ROUND else "quiet_hours", expect_started=started_at)
    places = _places(o)
    if places is None:  # it can never be delivered: free its stock and request lines
        return unassign(o, at, "place_missing", expect_started=started_at)
    if not _enter(o, round_ + 1, at, expect_started=started_at):
        return "noop"
    _ping(o, places, round_ + 1, at)
    return f"round_{round_ + 1}"


def reenter(order_id: str, round_: int, at: datetime) -> str:
    o = _load(order_id)
    if not _waiting(o, round_) or o.round_started_at is not None:
        return "noop"  # a duplicate, or already re-entered
    if _late(at):
        return unassign(o, at, "quiet_hours", expect_started=None)
    places = _places(o)
    if places is None:
        return unassign(o, at, "place_missing", expect_started=None)
    if not _enter(o, round_, at, expect_started=None):
        return "noop"
    _ping(o, places, round_, at)
    return f"round_{round_}"


# ---------------------------------------------------------------- giving an order up (FR-8.5, FR-8.6)


def _release(request: Request, give: dict[int, int]) -> dict | None:
    """Request lines back to Open, guarded by the version read; None when the shelter has cancelled it."""
    if request.status == RequestStatus.CANCELLED:
        return None  # shortcut: a cancelled request doesn't take the pieces back; they stay out of later runs
    sets, values = [], {":v": request.version, ":v1": request.version + 1}
    for i, line in enumerate(request.lines):
        if line.line_no in give:
            sets.append(f"#lines[{i}].openQty = :o{i}")
            values[f":o{i}"] = min(line.qty, line.open_qty + give[line.line_no])
    opened = all(values.get(f":o{i}", line.open_qty) == line.qty for i, line in enumerate(request.lines))
    values[":st"] = (RequestStatus.OPEN if opened else RequestStatus.PARTLY_FULFILLED).value
    return {"Update": {
        "TableName": db.table("Requests").name, "Key": {"shelterId": request.shelter_id, "requestId": request.request_id},
        "UpdateExpression": "SET " + ", ".join([*sets, "#status = :st", "version = :v1"]), "ConditionExpression": "version = :v",
        "ExpressionAttributeNames": {"#lines": "lines", "#status": "status"}, "ExpressionAttributeValues": values,
    }}


def give_back(o: Order, order_update: dict) -> bool:
    """One transaction: the order's own change, its pieces Reserved -> Available, its request lines back to Open.
    False when the order's own condition failed (someone else moved it first)."""
    give: dict[str, dict[int, int]] = {}
    for line in o.lines:
        give.setdefault(line.request_id, {})
        give[line.request_id][line.line_no] = give[line.request_id].get(line.line_no, 0) + line.qty
    for _attempt in range(3):  # a shelter edit can bump a request's version mid-way; read again and retry
        stock = move_stock(o, "reservedCount", "availableCount")
        items = [{"Update": order_update}, *stock]
        for rid, lines in sorted(give.items()):
            item = db.table("Requests").get_item(Key={"shelterId": o.shelter_id, "requestId": rid}, ConsistentRead=True).get("Item")
            if item and (u := _release(Request.model_validate(db.from_ddb(item)), lines)):
                items.append(u)
        try:
            db.table("Orders").meta.client.transact_write_items(TransactItems=items)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            reasons = [r.get("Code") for r in e.response.get("CancellationReasons") or []]
            if reasons and reasons[0] == "ConditionalCheckFailed":
                return False
            if "ConditionalCheckFailed" in reasons[1:1 + len(stock)]:
                raise RuntimeError(f"{o.order_id}: a bundle no longer holds the reserved pieces") from e
            if "ConditionalCheckFailed" not in reasons:
                raise  # throttling and the like: the timer or sweep tries again
    raise RuntimeError(f"could not release {o.order_id}: requests kept changing")


def unassign(o: Order, at: datetime, why: str, *, expect_started: datetime | None) -> str:
    """Only from the round entry the caller read: a cancel in between (roundStartedAt removed) must re-enter instead."""
    order_update = {
        "TableName": db.table("Orders").name, "Key": {"orderId": o.order_id},
        "UpdateExpression": "SET #s = :u, unassignedReason = :why REMOVE roundStartedAt",
        "ConditionExpression": "#s = :w AND attribute_not_exists(volunteerId) AND #r = :cur AND "
                               + ("roundStartedAt = :old" if expect_started else "attribute_not_exists(roundStartedAt)"),
        "ExpressionAttributeNames": {"#s": "status", "#r": "round"},
        "ExpressionAttributeValues": {":u": S.UNASSIGNED.value, ":w": S.AWAITING_VOLUNTEER.value, ":why": why, ":cur": o.round,
                                      **({":old": expect_started.isoformat()} if expect_started else {})},
    }
    if not give_back(o, order_update):
        return "noop"  # a volunteer took it, or another trigger gave it up first
    log.info(json.dumps({"event": "order_unassigned", "orderId": o.order_id, "why": why}))
    text = f"No volunteer was found for delivery {o.order_id}. Its items go back into the next allocation run."
    notify(o.warehouse_id, "order_unassigned", text, o.order_id, at)
    notify(o.shelter_id, "order_unassigned", text, o.order_id, at)
    return "unassigned"


# ---------------------------------------------------------------- missed timers


def sweep(at: datetime) -> dict:
    """Rounds whose timer never fired, and cancelled orders whose re-entry timer was lost (plan §2.2)."""
    if quiet(at):
        return {"skipped": "quiet_hours"}  # Agent-2 resumes Round 1 at 06:00; nothing may ping before then
    items = agent2._all(db.table("Orders").scan, FilterExpression=Attr("status").eq(S.AWAITING_VOLUNTEER.value))
    # shortcut: a scan; the byStatusDeadline index skips orders without a deadline. Add a byStatusRound index later.
    done = {"closed": 0, "reentered": 0}
    for item in items:
        o = Order.model_validate(db.from_ddb(item))
        try:  # one bad order must not stop the rest
            if o.round_started_at and o.round_started_at + timers.window() + STUCK_AFTER < at:
                done["closed"] += close(o.order_id, o.round or 1, o.round_started_at, at) != "noop"
            elif o.round_started_at is None and o.created_at + timedelta(minutes=30) < at:
                # shortcut: a cancel's time isn't stored, so a lost re-entry timer from quiet hours re-pings at 06:00
                # instead of being given up (FR-8.6); store cancelledAt if that matters.
                done["reentered"] += reenter(o.order_id, o.round or 1, at) != "noop"
        except Exception:
            done["failed"] = done.get("failed", 0) + 1
            log.exception(json.dumps({"event": "sweep_order_failed", "orderId": o.order_id}))
    return done


def handler(event, _context):
    at = _now()
    if event.get("sweep"):
        return sweep(at)
    started = datetime.fromisoformat(event["startedAt"]) if event.get("startedAt") else None
    if event["action"] == "reenter":
        return reenter(event["orderId"], int(event["round"]), at)
    return close(event["orderId"], int(event["round"]), started, at)
