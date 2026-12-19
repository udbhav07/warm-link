"""Agent-2 (FR-8.1, FR-8.2, FR-8.4): Round 1 pings for one Agent-1 run's orders, then stop.

round1 message {runId} -> the run's planned orders still awaiting Round 1 -> claim each (roundStartedAt) -> up to 10
eligible volunteers within 0-5 km, best first -> one Ping row each (+ an in-app notification).
"""

import json
import logging
import os
from datetime import UTC, datetime, timedelta

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from warmlink.matching import timers
from warmlink.matching.rules import Fit, fit, ist_date, quiet
from warmlink.shared import db
from warmlink.shared.config import DEFAULTS
from warmlink.shared.enums import OrderStatus, Role, UserStatus
from warmlink.shared.ids import ping_id
from warmlink.shared.models import Notification, Order, Ping, User

log = logging.getLogger()
log.setLevel(logging.INFO)

MAX_PINGS = 10  # FR-8.2
QUIET_RECHECK = 900  # SQS's longest delay; a quiet-hours message comes back every 15 min until 06:00


def _now() -> datetime:
    return datetime.now(UTC)


def _all(call, **kwargs) -> list[dict]:
    items = []
    while True:
        page = call(**kwargs)
        items += page["Items"]
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def volunteers() -> list[User]:
    # shortcut: filtered scan, as in allocation.data; add a byRole index before real use.
    items = _all(db.table("Users").scan, FilterExpression=Attr("role").eq(Role.VOLUNTEER.value) & Attr("status").eq(UserStatus.ACTIVE.value))
    users = [User.model_validate(db.from_ddb(i)) for i in items]
    return [u for u in users if u.volunteer is not None and u.volunteer.available]  # FR-3.0, FR-8.2b


def trips_today(volunteer_id: str, at: datetime) -> int:
    item = db.table("TripCounters").get_item(Key={"volunteerId": volunteer_id, "date": ist_date(at)}).get("Item")
    return int(item["confirmedTrips"]) if item else 0


def already_pinged(order_id: str) -> set[str]:
    items = _all(db.table("Pings").query, KeyConditionExpression=Key("orderId").eq(order_id), ProjectionExpression="volunteerId")
    return {i["volunteerId"] for i in items}


def choose(order: Order, places: dict[str, User], vols: list[User], round_: int, at: datetime, skip: set[str],
           cache: dict[str, int] | None = None) -> list[tuple[User, Fit]]:
    """Eligible volunteers for one order and round, best first, at most MAX_PINGS (FR-8.2, FR-8.4)."""
    cache = {} if cache is None else cache

    def trips(vid: str) -> int:
        if vid not in cache:
            cache[vid] = trips_today(vid, at)
        return cache[vid]

    wh, sh = places[order.warehouse_id].place.point, places[order.shelter_id].place.point
    found = []
    for v in vols:
        # Cheap check first (trips assumed 0), so the trip counter is read only for volunteers in range.
        if v.user_id in skip or fit(v.volunteer, order.weight_kg, wh, sh, round_, 0) is None:
            continue
        f = fit(v.volunteer, order.weight_kg, wh, sh, round_, trips(v.user_id))
        if f:
            found.append((v, f))
    found.sort(key=lambda vf: (vf[1].order, vf[0].user_id))
    return found[:MAX_PINGS]


def claim_round(order: Order, at: datetime) -> bool:
    """Only one Agent-2 (or a duplicate message) starts a round for an order."""
    try:
        db.table("Orders").update_item(
            Key={"orderId": order.order_id},
            UpdateExpression="SET roundStartedAt = :at",
            ConditionExpression="#s = :waiting AND #r = :round AND attribute_not_exists(roundStartedAt)",
            ExpressionAttributeNames={"#s": "status", "#r": "round"},
            ExpressionAttributeValues={":at": at.isoformat(), ":waiting": OrderStatus.AWAITING_VOLUNTEER.value, ":round": order.round},
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False


def send_pings(order: Order, chosen: list[tuple[User, Fit]], round_: int, at: datetime) -> int:
    window = int(DEFAULTS["matching/ping_window_min"])
    sent = 0
    for v, f in chosen:
        ping = Ping(
            order_id=order.order_id, volunteer_id=v.user_id, ping_id=ping_id(order.order_id, v.user_id, round_),
            round=round_, sent_at=at, expires_at_epoch=int((at + timedelta(days=2)).timestamp()),
        )
        try:
            db.table("Pings").put_item(Item=db.to_ddb(ping.to_item()), ConditionExpression="attribute_not_exists(volunteerId)")
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            continue  # FR-8.4: never pinged twice for one order
        note = Notification(
            user_id=v.user_id, ts=at, type="ping", order_id=order.order_id,
            text=f"New delivery: {order.weight_kg:g} kg, {f.stay_km:.1f} km to the warehouse. Answer within {window} min.",
            expires_at_epoch=int((at + timedelta(days=30)).timestamp()),
        )
        db.table("Notifications").put_item(Item=db.to_ddb(note.to_item()))
        sent += 1
    # shortcut: push (SNS to FCM) arrives with the Capacitor build (step 7); until then the app polls GET /pings.
    return sent


def run_orders(run_id: str) -> list[Order]:
    rows = db.table("AgentRuns").query(KeyConditionExpression=Key("runId").eq(run_id), ConsistentRead=True)["Items"]
    ids = [oid for r in rows if r["instance"] != "run" for oid in r.get("plannedOrderIds", [])]
    orders = []
    for oid in ids:
        item = db.table("Orders").get_item(Key={"orderId": oid}, ConsistentRead=True).get("Item")
        if item:  # a skipped order (FR-7.3c) was planned but never written
            orders.append(Order.model_validate(db.from_ddb(item)))
    return orders


def round1(run_id: str, at: datetime | None = None) -> dict:
    at = at or _now()
    todo = [o for o in run_orders(run_id) if o.status == OrderStatus.AWAITING_VOLUNTEER and o.round == 1 and o.round_started_at is None]
    if not todo:
        return {"runId": run_id, "orders": 0, "pings": 0}
    vols = volunteers()
    place_ids = {o.warehouse_id for o in todo} | {o.shelter_id for o in todo}
    places = {}
    for pid in place_ids:
        item = db.table("Users").get_item(Key={"userId": pid}).get("Item")
        if item:
            places[pid] = User.model_validate(db.from_ddb(item))
    pings, trip_cache = 0, {}  # counters don't change during Agent-2 (only accepts raise them)
    for order in todo:
        if order.warehouse_id not in places or order.shelter_id not in places:
            log.error(json.dumps({"event": "order_place_missing", "orderId": order.order_id}))
            continue
        if not claim_round(order, at):
            continue
        chosen = choose(order, places, vols, 1, at, already_pinged(order.order_id), trip_cache)
        n = send_pings(order, chosen, 1, at)
        pings += n
        try:  # Agent-3 closes the round; with nobody eligible, almost at once (FR-8.3)
            timers.after_pings(order.order_id, 1, at, n)
        except Exception:
            log.exception(json.dumps({"event": "round_timer_failed", "orderId": order.order_id}))  # the sweep closes it
        log.info(json.dumps({"event": "round_started", "orderId": order.order_id, "round": 1, "pings": n}))
    return {"runId": run_id, "orders": len(todo), "pings": pings}


def handler(event, _context):
    """round1 queue. During quiet hours a message is put back with the longest delay until 06:00 IST (FR-8.1)."""
    failures = []
    for record in event.get("Records", []):
        body = json.loads(record["body"])
        try:
            if quiet(_now()):
                boto3.client("sqs").send_message(QueueUrl=os.environ["ROUND1_QUEUE_URL"], MessageBody=record["body"], DelaySeconds=QUIET_RECHECK)
                continue
            log.info(json.dumps({"event": "agent2_done", **round1(body["runId"])}))
        except Exception:
            log.exception(json.dumps({"event": "agent2_error", **body}))
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
