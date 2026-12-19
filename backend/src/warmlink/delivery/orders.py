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
from warmlink.shared import db, push
from warmlink.shared.config import DEFAULTS
from warmlink.shared.enums import Actor, OrderStatus as S, RequestStatus
from warmlink.shared.http import ApiError
from warmlink.shared.models import AuditEntry, Notification, Order, Request
from warmlink.shared.transitions import AFTER_GOODS_GIVEN, BEFORE_GOODS_GIVEN, can_transition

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


def give_back(o: Order, order_update: dict, *, frm: str = "reservedCount", to: str = "availableCount",
              also: list[dict] | None = None) -> bool:
    """One transaction: the order's own change, its pieces `frm` -> `to`, its request lines back to Open, plus
    `also` (a trip counter). False when the order's own condition failed (someone else moved it first)."""
    give: dict[str, dict[int, int]] = {}
    for line in o.lines:
        give.setdefault(line.request_id, {})
        give[line.request_id][line.line_no] = give[line.request_id].get(line.line_no, 0) + line.qty
    for _attempt in range(3):  # a shelter edit can bump a request's version mid-way; read again and retry
        stock = move_stock(o, frm, to)
        items = [{"Update": order_update}, *stock, *(also or [])]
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
            extra = reasons[1 + len(stock):1 + len(stock) + len(also or [])]
            if "ConditionalCheckFailed" in extra:  # the trip counter is gone (TTL or reset): giving it back is best-effort
                log.warning("%s: trip counter not found, cancelling without giving the trip back", o.order_id)
                also = []
            elif "ConditionalCheckFailed" not in reasons and "TransactionConflict" not in reasons:
                raise  # throttling and the like: the timer or sweep tries again
            # otherwise a request version or a concurrent write moved: read again and retry
    raise RuntimeError(f"could not release {o.order_id}: requests kept changing")


def notify(user_id: str, kind: str, text: str, order_id: str, at: datetime) -> None:
    note = Notification(user_id=user_id, ts=at, type=kind, text=text, order_id=order_id,
                        expires_at_epoch=int((at + timedelta(days=30)).timestamp()))
    db.table("Notifications").put_item(Item=db.to_ddb(note.to_item()))
    push.send(user_id, text, {"type": kind, "orderId": order_id})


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
    trip_back = _trip_back(order, at)
    advance(order, S.AWAITING_VOLUNTEER, Actor.VOLUNTEER,
            remove="volunteerId, tripId, acceptedAt, deadline, gpsUnverifiedWarehouse, gpsUnverifiedShelter, roundStartedAt, "
                   "handledFlags",  # an active order only carries GPS marks: the next volunteer starts clean
            values={}, also=[trip_back])
    try:  # FR-8.7: the same band again with a fresh window; a lost timer is caught by Agent-3's sweep
        timers.round_timer(order.order_id, order.round or 1, at + timers.SOON, started_at=None, action="reenter")
    except Exception:
        log.exception("re-entry timer for %s not created; the sweep will pick it up", order.order_id)
    audit(order, order.volunteer_id or "", "volunteer_cancel", at, to=S.AWAITING_VOLUNTEER, note=reason)
    notify(order.warehouse_id, "order_cancelled", f"The volunteer cancelled delivery {order.order_id}: {reason}",
           order.order_id, at)


# ---------------------------------------------------------------- Admin cancel, Goods returned, Lost (FR-6.5, FR-4.5)


def _trip_back(order: Order, at: datetime) -> dict:
    day = ist_date(order.accepted_at) if order.accepted_at else ist_date(at)
    return {"Update": {
        "TableName": db.table("TripCounters").name, "Key": {"volunteerId": order.volunteer_id, "date": day},
        "UpdateExpression": "SET confirmedTrips = confirmedTrips - :one",
        "ConditionExpression": "confirmedTrips > :zero",
        "ExpressionAttributeValues": {":one": 1, ":zero": 0},
    }}


def admin_cancel(order: Order, admin_id: str, reason: str, at: datetime) -> S:
    """Before Goods given the pieces go back to Available and the request lines reopen, and the volunteer gets the
    trip back (TRIP-1). After it the goods are with the volunteer, so they wait as Unresolved."""
    if order.status in (S.AWAITING_VOLUNTEER, *BEFORE_GOODS_GIVEN):
        to = S.CANCELLED
        also = [_trip_back(order, at)] if order.volunteer_id else []
        if not give_back(order, order_update(order, to, Actor.ADMIN), also=also):
            raise _changed()
    elif order.status in AFTER_GOODS_GIVEN:
        to = S.UNRESOLVED
        advance(order, to, Actor.ADMIN, also=move_stock(order, "handedOverCount", "unresolvedCount"))
    else:
        raise ApiError(409, "status_changed", "This delivery has already ended.")
    audit(order, admin_id, "admin_cancel", at, to=to, note=reason)
    text = f"Admin cancelled delivery {order.order_id}: {reason}"
    for uid in {order.warehouse_id, order.shelter_id, order.volunteer_id} - {None}:
        try:  # the cancel has committed; a failed notice must not undo the answer
            notify(uid, "order_cancelled", text, order.order_id, at)
        except Exception:
            log.exception("cancel notice to %s failed", uid)
    return to


def report_problem(order: Order, text: str, at: datetime) -> None:
    """FR-5.8: one report per completed delivery; it shows on Admin's Flags."""
    if order.status != S.COMPLETED:
        raise ApiError(409, "not_completed", "You can report a problem once the delivery is complete.")
    try:
        db.table("Orders").update_item(
            Key={"orderId": order.order_id}, UpdateExpression="SET problem = :p, problemAt = :at",
            ConditionExpression="#s = :done AND attribute_not_exists(problem)", ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":p": text, ":at": at.isoformat(), ":done": S.COMPLETED.value},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, "already_reported", "A problem was already reported for this delivery.") from None
        raise
    audit(order, order.shelter_id, "problem_report", at, note=text)


def goods_returned(order: Order, warehouse_id: str, at: datetime) -> None:
    """The warehouse has the Unresolved goods back: Available again, and the request lines reopen."""
    if not give_back(order, order_update(order, S.RETURNED, Actor.WAREHOUSE), frm="unresolvedCount"):
        raise _changed()
    audit(order, warehouse_id, "goods_returned", at, to=S.RETURNED)


def mark_lost(order: Order, admin_id: str, at: datetime) -> None:
    """The goods are gone, but the shelter still needs them: its request lines reopen for the next run."""
    if not give_back(order, order_update(order, S.LOST, Actor.ADMIN), frm="unresolvedCount", to="lostCount"):
        raise _changed()
    audit(order, admin_id, "marked_lost", at, to=S.LOST)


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
