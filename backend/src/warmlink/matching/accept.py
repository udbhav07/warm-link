"""Accept processor (HLD L21; FR-3.4 first accept wins, Q7, FR-3.1, FR-8.2a, FR-8.2b).

Reads the accepts FIFO queue (grouped per order, so one order's accepts run one at a time). One transaction:
the order gets this volunteer only if it still has none, the volunteer's trip counter for today goes up only if
below their limit for the ping's round, and the ping becomes won. Anything else makes the ping lost.
"""

import json
import logging
from datetime import UTC, datetime, timedelta

from botocore.exceptions import ClientError

from warmlink.delivery.orders import notify
from warmlink.matching.rules import fit, ist_date, pickup_deadline, rule
from warmlink.shared import db
from warmlink.shared.enums import AcceptStatus, OrderStatus, UserStatus
from warmlink.shared.models import Order, Ping, User

log = logging.getLogger()
log.setLevel(logging.INFO)


def _now() -> datetime:
    return datetime.now(UTC)


def _get(table: str, key: dict, model):
    item = db.table(table).get_item(Key=key, ConsistentRead=True).get("Item")
    return model.model_validate(db.from_ddb(item)) if item else None


def _set_ping(order_id: str, volunteer_id: str, status: AcceptStatus) -> None:
    db.table("Pings").update_item(
        Key={"orderId": order_id, "volunteerId": volunteer_id},
        UpdateExpression="SET acceptStatus = :s", ExpressionAttributeValues={":s": status.value},
    )


def process(order_id: str, volunteer_id: str, ping_id: str, now: datetime | None = None) -> AcceptStatus:
    now = now or _now()
    order = _get("Orders", {"orderId": order_id}, Order)
    ping = _get("Pings", {"orderId": order_id, "volunteerId": volunteer_id}, Ping)
    me = _get("Users", {"userId": volunteer_id}, User)
    if ping is None or ping.ping_id != ping_id:
        return AcceptStatus.LOST  # nothing of this volunteer's to mark
    if ping.accept_status == AcceptStatus.LOST:
        return AcceptStatus.LOST  # decided: a late re-sent message must not reverse what the volunteer was shown
    if order is None or me is None:
        _set_ping(order_id, volunteer_id, AcceptStatus.LOST)  # never leave the waiting screen pending
        return AcceptStatus.LOST
    if order.volunteer_id == volunteer_id:
        _set_ping(order_id, volunteer_id, AcceptStatus.WON)  # a retried Accept from the winner (Q7)
        return AcceptStatus.WON

    def lose(why: str) -> AcceptStatus:
        log.info(json.dumps({"event": "accept_lost", "orderId": order_id, "volunteerId": volunteer_id, "why": why}))
        _set_ping(order_id, volunteer_id, AcceptStatus.LOST)
        return AcceptStatus.LOST

    if order.volunteer_id or order.status != OrderStatus.AWAITING_VOLUNTEER:
        return lose("taken")
    if me.status != UserStatus.ACTIVE or me.volunteer is None or not me.volunteer.available:
        return lose("unavailable")  # FR-3.0
    wh = _get("Users", {"userId": order.warehouse_id}, User)
    sh = _get("Users", {"userId": order.shelter_id}, User)
    if wh is None or sh is None:
        return lose("place_missing")
    day = ist_date(now)
    counter = db.table("TripCounters").get_item(Key={"volunteerId": volunteer_id, "date": day}, ConsistentRead=True).get("Item")
    trips = int(counter["confirmedTrips"]) if counter else 0
    # Judged against the round the ping was sent in, so a Round 2 ping keeps its +10% weight allowance.
    if fit(me.volunteer, order.weight_kg, wh.place.point, sh.place.point, ping.round, trips) is None:
        return lose("over_limit")
    limit = me.volunteer.trips_per_day + rule(ping.round).extra_trips
    t = db.table("Orders")
    try:
        t.meta.client.transact_write_items(
            TransactItems=[
                {"Update": {
                    "TableName": t.name, "Key": {"orderId": order_id},
                    "UpdateExpression": "SET volunteerId = :v, #s = :confirmed, acceptedAt = :at, deadline = :dl",
                    "ConditionExpression": "attribute_not_exists(volunteerId) AND #s = :waiting",
                    "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": {
                        ":v": volunteer_id, ":confirmed": OrderStatus.CONFIRMED.value, ":waiting": OrderStatus.AWAITING_VOLUNTEER.value,
                        ":at": now.isoformat(), ":dl": pickup_deadline(now).isoformat(),
                    },
                }},
                {"Update": {
                    "TableName": db.table("TripCounters").name, "Key": {"volunteerId": volunteer_id, "date": day},
                    "UpdateExpression": "SET confirmedTrips = if_not_exists(confirmedTrips, :zero) + :one, expiresAtEpoch = :exp",
                    "ConditionExpression": "attribute_not_exists(confirmedTrips) OR confirmedTrips < :limit",
                    "ExpressionAttributeValues": {":zero": 0, ":one": 1, ":limit": limit,
                                                  ":exp": int((now + timedelta(days=3)).timestamp())},
                }},
                {"Update": {
                    "TableName": db.table("Pings").name, "Key": {"orderId": order_id, "volunteerId": volunteer_id},
                    "UpdateExpression": "SET acceptStatus = :won", "ExpressionAttributeValues": {":won": AcceptStatus.WON.value},
                }},
            ]
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        reasons = [r.get("Code") for r in e.response.get("CancellationReasons") or []]
        if "ConditionalCheckFailed" not in reasons:
            raise  # throttling or a conflict: SQS retries, the FIFO group keeps the order
        return lose("taken" if reasons[0] == "ConditionalCheckFailed" else "trip_limit")
    log.info(json.dumps({"event": "accept_won", "orderId": order_id, "volunteerId": volunteer_id, "round": ping.round}))
    notify(order.warehouse_id, "volunteer_confirmed", f"{me.name} will collect delivery {order_id}.", order_id, now)  # FR-4.8
    return AcceptStatus.WON


def handler(event, _context):
    """accepts FIFO queue. A failure stops that order's group (FIFO), so it is retried before any later accept."""
    failures = []
    for record in event.get("Records", []):
        body = json.loads(record["body"])
        try:
            process(body["orderId"], body["volunteerId"], body["pingId"])
        except Exception:
            log.exception(json.dumps({"event": "accept_error", **body}))
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
