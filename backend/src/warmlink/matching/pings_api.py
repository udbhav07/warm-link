"""Volunteer ping endpoints (HLD L5; FR-3.2, FR-3.3, FR-3.4).

GET /pings                        open pings: areas only, no addresses (FR-3.6)
POST /pings/{orderId}/accept      queued on the accepts FIFO queue (one order at a time), answers at once
GET /pings/{orderId}/status       pending | won | lost, polled every 2 s by the waiting screen
POST /pings/{orderId}/dismiss
"""

import json
import os
from datetime import UTC, datetime, timedelta

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from warmlink.allocation.inputs import km
from warmlink.shared import api, db
from warmlink.shared.config import DEFAULTS
from warmlink.shared.enums import AcceptStatus, OrderStatus, PingResponse, Role
from warmlink.shared.http import ApiError, api_handler, caller, parse, respond
from warmlink.shared.models import Order, Ping, User


def _now() -> datetime:
    return datetime.now(UTC)


def _window() -> timedelta:
    return timedelta(minutes=int(DEFAULTS["matching/ping_window_min"]))


def load_ping(order_id: str, volunteer_id: str) -> Ping:
    item = db.table("Pings").get_item(Key={"orderId": order_id, "volunteerId": volunteer_id}, ConsistentRead=True).get("Item")
    if not item:
        raise ApiError(404, "not_found", "No such ping.")
    return Ping.model_validate(db.from_ddb(item))


def _load(table: str, key: dict, model):
    item = db.table(table).get_item(Key=key).get("Item")
    return model.model_validate(db.from_ddb(item)) if item else None


def open_pings(me: User, now: datetime) -> list[api.PingView]:
    since = (now - _window()).isoformat()
    items = db.table("Pings").query(
        IndexName="byVolunteer", KeyConditionExpression=Key("volunteerId").eq(me.user_id) & Key("sentAt").gt(since)
    )["Items"]
    views = []
    for item in items:
        ping = Ping.model_validate(db.from_ddb(item))
        if ping.response != PingResponse.NONE:
            continue
        order = _load("Orders", {"orderId": ping.order_id}, Order)
        if order is None or order.status != OrderStatus.AWAITING_VOLUNTEER or order.volunteer_id:
            continue  # already taken: the ping just disappears
        wh = _load("Users", {"userId": order.warehouse_id}, User)
        sh = _load("Users", {"userId": order.shelter_id}, User)
        if wh is None or sh is None:
            continue
        views.append(
            api.PingView(
                order_id=order.order_id, ping_id=ping.ping_id, round=ping.round,
                warehouse_area=wh.district or "", shelter_area=sh.district or "",
                stay_to_warehouse_km=round(min(km(s.point, wh.place.point) for s in me.volunteer.stay_locations), 1),
                trip_km=round(km(wh.place.point, sh.place.point), 1),
                weight_kg=order.weight_kg, piece_count=sum(line.qty for line in order.lines),
                expires_at=ping.sent_at + _window(),
            )
        )
    return sorted(views, key=lambda v: v.expires_at)


def accept(me: User, order_id: str, body: api.AcceptRequest, now: datetime) -> api.AcceptStatusView:
    ping = load_ping(order_id, me.user_id)
    if body.ping_id != ping.ping_id:
        raise ApiError(400, "wrong_ping", "That ping is for another round.")
    if ping.response == PingResponse.ACCEPTED:
        if ping.accept_status in (None, AcceptStatus.PENDING):
            _enqueue(ping)  # the first send may have failed; the FIFO dedup id makes a repeat harmless
        return api.AcceptStatusView(status=ping.accept_status or AcceptStatus.PENDING)  # a retried Accept (Q7)
    if ping.response == PingResponse.DISMISSED:
        raise ApiError(409, "dismissed", "You dismissed this ping.")
    if now - ping.sent_at > _window():
        raise ApiError(410, "expired", "This ping has expired.")  # FR-3.3, checked from sentAt
    if not me.volunteer.available:
        raise ApiError(409, "unavailable", "Turn Available on to accept deliveries.")  # FR-3.0
    try:
        db.table("Pings").update_item(
            Key={"orderId": order_id, "volunteerId": me.user_id},
            UpdateExpression="SET #r = :acc, acceptStatus = :pending",
            ConditionExpression="#r = :none",
            ExpressionAttributeNames={"#r": "response"},
            ExpressionAttributeValues={":acc": PingResponse.ACCEPTED.value, ":pending": AcceptStatus.PENDING.value, ":none": PingResponse.NONE.value},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        now_ping = load_ping(order_id, me.user_id)
        if now_ping.response == PingResponse.ACCEPTED and now_ping.accept_status in (None, AcceptStatus.PENDING):
            _enqueue(now_ping)
        return api.AcceptStatusView(status=now_ping.accept_status or AcceptStatus.PENDING)
    _enqueue(ping)
    return api.AcceptStatusView(status=AcceptStatus.PENDING)


def _enqueue(ping: Ping) -> None:
    boto3.client("sqs").send_message(
        QueueUrl=os.environ["ACCEPTS_QUEUE_URL"],
        MessageBody=json.dumps({"orderId": ping.order_id, "volunteerId": ping.volunteer_id, "pingId": ping.ping_id}),
        MessageGroupId=ping.order_id,  # accepts for one order are handled strictly one at a time (FR-3.4)
        MessageDeduplicationId=ping.ping_id,
    )


def dismiss(me: User, order_id: str) -> None:
    load_ping(order_id, me.user_id)
    try:
        db.table("Pings").update_item(
            Key={"orderId": order_id, "volunteerId": me.user_id},
            UpdateExpression="SET #r = :d", ConditionExpression="#r = :none",
            ExpressionAttributeNames={"#r": "response"},
            ExpressionAttributeValues={":d": PingResponse.DISMISSED.value, ":none": PingResponse.NONE.value},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise ApiError(409, "already_answered", "You already answered this ping.") from None


@api_handler
def handler(event: dict) -> dict:
    me = caller(event, Role.VOLUNTEER)
    if me.volunteer is None:
        raise ApiError(403, "profile_incomplete", "Finish your volunteer profile first.")
    route, now = event["routeKey"], _now()
    order_id = (event.get("pathParameters") or {}).get("orderId", "")
    if route == "GET /pings":
        return respond(200, {"pings": [p.to_item() for p in open_pings(me, now)]})
    if route == "POST /pings/{orderId}/accept":
        return respond(202, accept(me, order_id, parse(event, api.AcceptRequest), now))
    if route == "GET /pings/{orderId}/status":
        return respond(200, api.AcceptStatusView(status=load_ping(order_id, me.user_id).accept_status or AcceptStatus.PENDING))
    if route == "POST /pings/{orderId}/dismiss":
        dismiss(me, order_id)
        return respond(204)
    raise ApiError(404, "not_found", "No such route.")
