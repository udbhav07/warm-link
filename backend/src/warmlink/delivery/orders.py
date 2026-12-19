"""Delivery steps on one order (DF-1 to DF-11, FR-3.7, FR-4.10, FR-4.11, FR-5.6, FR-5.7, plan §2.4).

Every step is one conditional update from the expected previous status (shared/transitions.py says who may take
it). Steps that move stock change the order and its bundles in one transaction: Goods given moves Reserved to
Handed over, a correct OTP moves Handed over to Delivered (FR-4.5).
"""

import hashlib
import hmac
import logging
import secrets
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from botocore.exceptions import ClientError

from warmlink.matching import timers
from warmlink.matching.rules import ist_date
from warmlink.shared import db
from warmlink.shared.config import DEFAULTS
from warmlink.shared.enums import Actor, OrderStatus as S
from warmlink.shared.http import ApiError
from warmlink.shared.models import AuditEntry, Notification, Order
from warmlink.shared.transitions import BEFORE_GOODS_GIVEN, can_transition

log = logging.getLogger()

# The volunteer is out on a trip: tracking runs and a new trip can't start (FR-9.2).
ON_TRIP = (S.TRIP_STARTED, S.AT_WAREHOUSE, S.WH_VOLUNTEER_REACHED, S.GOODS_GIVEN, S.GOODS_RECEIVED, S.AT_SHELTER,
           S.SHELTER_VOLUNTEER_REACHED, S.AWAITING_OTP)


def now() -> datetime:
    return datetime.now(UTC)


def load(order_id: str) -> Order:
    item = db.table("Orders").get_item(Key={"orderId": order_id}, ConsistentRead=True).get("Item")
    if not item:
        raise ApiError(404, "not_found", "No such delivery.")
    return Order.model_validate(db.from_ddb(item))


def _changed() -> ApiError:
    return ApiError(409, "status_changed", "This delivery has moved on. Refresh and try again.")


def _cancelled(e: ClientError) -> bool:
    """A failed condition means someone else moved the order first; anything else is a real error."""
    code = e.response["Error"]["Code"]
    if code == "ConditionalCheckFailedException":
        return True
    if code == "TransactionCanceledException":
        reasons = [r.get("Code") for r in e.response.get("CancellationReasons") or []]
        # TransactionConflict: another write (e.g. the deadline sweeper) hit the order at the same moment
        moved = ("ConditionalCheckFailed", "TransactionConflict")
        return any(r in moved for r in reasons) and all(r in (*moved, "None", None) for r in reasons)
    return False


def order_update(order: Order, to: S, actor: Actor, set_extra: str = "", remove: str = "", values: dict | None = None,
                 cond: str = "") -> dict:
    if not can_transition(order.status, to, actor):
        raise ApiError(409, "status_changed", "That step isn't possible for this delivery right now.")
    expr = "SET #s = :to" + (f", {set_extra}" if set_extra else "") + (f" REMOVE {remove}" if remove else "")
    return {
        "TableName": db.table("Orders").name, "Key": {"orderId": order.order_id},
        "UpdateExpression": expr, "ConditionExpression": "#s = :from" + (f" AND {cond}" if cond else ""),
        "ExpressionAttributeNames": {"#s": "status"},
        "ExpressionAttributeValues": {":to": to.value, ":from": order.status.value, **(values or {})},
    }


def advance(order: Order, to: S, actor: Actor, *, set_extra: str = "", remove: str = "", values: dict | None = None,
            also: list[dict] | None = None, cond: str = "") -> None:
    """One step, optionally with more items in the same transaction (stock moves, the trip counter)."""
    update = order_update(order, to, actor, set_extra, remove, values, cond)
    try:
        if also:
            db.table("Orders").meta.client.transact_write_items(TransactItems=[{"Update": update}, *also])
        else:
            u = {k: v for k, v in update.items() if k != "TableName"}
            db.table("Orders").update_item(**u)
    except ClientError as e:
        if _cancelled(e):
            raise _changed() from None
        raise


def move_stock(order: Order, frm: str, to: str) -> list[dict]:
    """One update per bundle (a transaction can't touch an item twice), only if `frm` still holds the pieces."""
    qty: dict[str, int] = defaultdict(int)
    for line in order.lines:
        qty[line.bundle_id] += line.qty
    return [
        {"Update": {
            "TableName": db.table("Bundles").name, "Key": {"warehouseId": order.warehouse_id, "bundleId": bid},
            "UpdateExpression": f"SET {frm} = {frm} - :q, {to} = if_not_exists({to}, :zero) + :q",
            "ConditionExpression": f"{frm} >= :q",
            "ExpressionAttributeValues": {":q": q, ":zero": 0},
        }}
        for bid, q in sorted(qty.items())
    ]


def notify(user_id: str, kind: str, text: str, order_id: str, at: datetime) -> None:
    # shortcut: in-app rows only; push (SNS to FCM) comes with the Capacitor build (step 7).
    note = Notification(user_id=user_id, ts=at, type=kind, text=text, order_id=order_id,
                        expires_at_epoch=int((at + timedelta(days=30)).timestamp()))
    db.table("Notifications").put_item(Item=db.to_ddb(note.to_item()))


def audit(order: Order, actor_id: str, action: str, at: datetime, *, to: S | None = None, gps_unverified: bool = False,
          note: str | None = None) -> None:
    entry = AuditEntry(entity_id=order.order_id, ts=at, actor_id=actor_id, action=action, from_status=order.status.value,
                       to_status=to.value if to else None, gps_unverified=gps_unverified, note=note)
    db.table("AuditLog").put_item(Item=db.to_ddb(entry.to_item()))


# ---------------------------------------------------------------- volunteer cancel (FR-3.7)


def volunteer_cancel(order: Order, reason: str, at: datetime) -> None:
    """Back to awaiting a volunteer in its current round; stock stays Reserved; the trip goes back to the day the
    order was confirmed (FR-3.1)."""
    if order.status not in BEFORE_GOODS_GIVEN:
        raise ApiError(409, "too_late", "The goods are with you now. Call the shelter or Admin instead.")
    day = ist_date(order.accepted_at) if order.accepted_at else ist_date(at)
    trip_back = {"Update": {
        "TableName": db.table("TripCounters").name, "Key": {"volunteerId": order.volunteer_id, "date": day},
        "UpdateExpression": "SET confirmedTrips = confirmedTrips - :one",
        "ConditionExpression": "confirmedTrips > :zero",
        "ExpressionAttributeValues": {":one": 1, ":zero": 0},
    }}
    advance(order, S.AWAITING_VOLUNTEER, Actor.VOLUNTEER,
            remove="volunteerId, tripId, acceptedAt, deadline, gpsUnverifiedWarehouse, gpsUnverifiedShelter, roundStartedAt",
            values={}, also=[trip_back])
    try:  # FR-8.7: the same band again with a fresh window; a lost timer is caught by Agent-3's sweep
        timers.round_timer(order.order_id, order.round or 1, at + timers.SOON, started_at=None, action="reenter")
    except Exception:
        log.exception("re-entry timer for %s not created; the sweep will pick it up", order.order_id)
    audit(order, order.volunteer_id or "", "volunteer_cancel", at, to=S.AWAITING_VOLUNTEER, note=reason)
    notify(order.warehouse_id, "order_cancelled", f"The volunteer cancelled delivery {order.order_id}: {reason}",
           order.order_id, at)


# ---------------------------------------------------------------- OTP (FR-5.7, DF-10, DF-11)


def _otp_hash(order_id: str, code: str) -> str:
    return hmac.new(order_id.encode(), code.encode(), hashlib.sha256).hexdigest()


def issue_otp(order: Order, at: datetime, *, first_only: bool = False) -> tuple[str, datetime]:
    """A fresh code; only its hash is stored. The attempt count is kept (regenerate doesn't reset it).
    first_only (the shelter's plain view): only when no live code exists, checked in the write so two screens
    can't each issue one and leave the other showing a dead code."""
    if order.status != S.AWAITING_OTP:
        raise ApiError(409, "not_ready", "The code is shown once the volunteer taps Goods delivered.")
    code = f"{secrets.randbelow(10**6):06d}"
    expires = at + timedelta(minutes=int(DEFAULTS["delivery/otp_valid_min"]))
    try:
        db.table("Orders").update_item(
            Key={"orderId": order.order_id},
            UpdateExpression="SET otpHash = :h, otpExpiresAt = :e",
            ConditionExpression="#s = :awaiting" + (" AND (attribute_not_exists(otpHash) OR otpExpiresAt <= :now)" if first_only else ""),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":h": _otp_hash(order.order_id, code), ":e": expires.isoformat(), ":awaiting": S.AWAITING_OTP.value,
                                       **({":now": at.isoformat()} if first_only else {})},
        )
    except ClientError as e:
        if not _cancelled(e):
            raise
        if first_only and load(order.order_id).status == S.AWAITING_OTP:
            raise ApiError(409, "code_shown", "The code was already shown. Tap New code if you lost it.") from None
        raise _changed() from None
    return code, expires


def check_otp(order: Order, code: str, at: datetime) -> S:
    """COMPLETED on the right code; a wrong one uses up an attempt, and the last one flags it to Admin."""
    if order.status != S.AWAITING_OTP:
        raise _changed()
    if not order.otp_hash or not order.otp_expires_at:
        raise ApiError(409, "no_code_yet", "Ask the shelter to open the delivery and show the code.")
    if order.otp_attempts >= int(DEFAULTS["delivery/otp_max_attempts"]):
        raise ApiError(423, "otp_flagged", "Too many wrong codes. Admin has been told and will sort it out.")
    if order.otp_expires_at <= at:
        raise ApiError(410, "code_expired", "This code has expired. Ask the shelter for a new one.")
    if hmac.compare_digest(_otp_hash(order.order_id, code), order.otp_hash):
        # Re-checked in the write: the same live code, and no wrong guess counted since this one was read, so
        # parallel guesses can't beat the attempt limit and a regenerated (revoked) code can't complete.
        advance(order, S.COMPLETED, Actor.VOLUNTEER, set_extra="completedAt = :at", remove="otpHash, otpExpiresAt",
                values={":at": at.isoformat(), ":h": order.otp_hash, ":old": order.otp_attempts},
                cond="otpHash = :h AND otpExpiresAt > :at AND otpAttempts = :old",
                also=move_stock(order, "handedOverCount", "deliveredCount"))
        audit(order, order.volunteer_id or "", "completed", at, to=S.COMPLETED)
        return S.COMPLETED
    attempts = order.otp_attempts + 1
    flagged = attempts >= int(DEFAULTS["delivery/otp_max_attempts"])
    try:
        db.table("Orders").update_item(
            Key={"orderId": order.order_id},
            UpdateExpression="SET otpAttempts = :n" + (", #s = :flagged" if flagged else ""),
            ConditionExpression="#s = :awaiting AND otpAttempts = :old",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":n": attempts, ":old": order.otp_attempts, ":awaiting": S.AWAITING_OTP.value,
                                       **({":flagged": S.OTP_FLAGGED.value} if flagged else {})},
        )
    except ClientError as e:
        if _cancelled(e):
            raise _changed() from None
        raise
    if flagged:
        audit(order, order.volunteer_id or "", "otp_flagged", at, to=S.OTP_FLAGGED, note=f"{attempts} wrong codes")
        return S.OTP_FLAGGED
    return S.AWAITING_OTP
