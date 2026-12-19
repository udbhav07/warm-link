"""Pickup deadline sweeper (FR-3.8, plan §2.2, HLD L17): a confirmed order not handed over by its own deadline is a
no-show. It expires, its pieces go back to Available and its request lines to Open, and everyone is told.

A volunteer standing at the warehouse right now (at_warehouse, wh_volunteer_reached) gets 30 more minutes.
The volunteer keeps the day's trip: a no-show doesn't give it back.
"""

import json
import logging
from datetime import UTC, datetime, timedelta

from boto3.dynamodb.conditions import Key

from warmlink.delivery.orders import audit, notify
from warmlink.matching.agent3 import give_back
from warmlink.shared import db
from warmlink.shared.enums import OrderStatus as S
from warmlink.shared.models import Order

log = logging.getLogger()
log.setLevel(logging.INFO)

GRACE = timedelta(minutes=30)
AT_THE_WAREHOUSE = (S.AT_WAREHOUSE, S.WH_VOLUNTEER_REACHED)
NOT_HANDED_OVER = (S.CONFIRMED, S.TRIP_STARTED, *AT_THE_WAREHOUSE)


def _orders(status: S) -> list[Order]:
    kwargs = {"IndexName": "byStatusDeadline", "KeyConditionExpression": Key("status").eq(status.value)}
    out = []
    while True:  # deadlines carry an IST offset, so they're compared as times here, not as strings in the query
        page = db.table("Orders").query(**kwargs)
        out += [Order.model_validate(db.from_ddb(i)) for i in page["Items"]]
        if "LastEvaluatedKey" not in page:
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def expire(o: Order, at: datetime) -> bool:
    update = {
        "TableName": db.table("Orders").name, "Key": {"orderId": o.order_id},
        # the deadline too: a cancel and re-accept by the same volunteer meanwhile gives a fresh deadline
        "UpdateExpression": "SET #s = :x", "ConditionExpression": "#s = :from AND volunteerId = :v AND deadline = :d",
        "ExpressionAttributeNames": {"#s": "status"},
        "ExpressionAttributeValues": {":x": S.EXPIRED.value, ":from": o.status.value, ":v": o.volunteer_id,
                                      ":d": o.deadline.isoformat()},
    }
    if not give_back(o, update):
        return False  # a step landed first (Goods given, a cancel): not a no-show
    try:  # committed: a failed notice must not count the order as failed (it is expired and won't be seen again)
        audit(o, "system", "no_show", at, to=S.EXPIRED)
        text = f"Delivery {o.order_id} wasn't picked up by its deadline and was cancelled. Its items go back into the next run."
        for uid in (o.volunteer_id, o.warehouse_id, o.shelter_id):
            notify(uid, "order_expired", text, o.order_id, at)
    except Exception:
        log.exception(json.dumps({"event": "expire_notice_failed", "orderId": o.order_id}))
    log.info(json.dumps({"event": "order_expired", "orderId": o.order_id, "from": o.status.value}))
    return True


def sweep(at: datetime) -> dict:
    done = {"expired": 0, "failed": 0}
    for status in NOT_HANDED_OVER:
        for o in _orders(status):
            if o.deadline is None or o.deadline + (GRACE if status in AT_THE_WAREHOUSE else timedelta(0)) > at:
                continue
            try:  # one bad order must not stop the rest
                done["expired"] += expire(o, at)
            except Exception:
                done["failed"] += 1
                log.exception(json.dumps({"event": "expire_failed", "orderId": o.order_id}))
    return done


def handler(_event, _context):
    return sweep(datetime.now(UTC))
