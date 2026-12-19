"""Delivery endpoints for all three roles (HLD L5 delivery steps, L6/L7 delivery views, L9 location; FR-3.4a to
FR-3.9, DF-1 to DF-11, FR-4.8 to FR-4.11, FR-5.5 to FR-5.7).

Volunteer   GET /me/orders, GET /me/history, POST /trips, POST /location,
            POST /orders/{orderId}/reached-warehouse | goods-received | reached-shelter | goods-delivered | otp | cancel
Warehouse   GET /warehouse/orders, POST /orders/{orderId}/volunteer-reached | goods-given | goods-returned
Shelter     GET /shelter/deliveries, POST /orders/{orderId}/volunteer-reached, GET /orders/{orderId}/otp,
            POST /orders/{orderId}/otp/regenerate
Both places GET /orders/{orderId}, GET /orders/{orderId}/location
"""

import itertools
import secrets
from datetime import datetime

from boto3.dynamodb.conditions import Key

from warmlink.allocation.inputs import km
from warmlink.delivery import location, orders
from warmlink.delivery.orders import ON_TRIP
from warmlink.shared import api, db
from warmlink.shared.config import DEFAULTS
from warmlink.shared.enums import Actor, OrderStatus as S, Role
from warmlink.shared.http import ApiError, api_handler, caller, log, parse, respond
from warmlink.shared.models import Order, User

GROUP_KM = 2  # FR-3.4b
ACTIVE = (S.CONFIRMED, *ON_TRIP)
HISTORY = (S.COMPLETED, S.OTP_FLAGGED, S.EXPIRED, S.CANCELLED, S.UNRESOLVED, S.RETURNED, S.LOST)


def _user(uid: str, cache: dict[str, User]) -> User:
    if uid not in cache:
        item = db.table("Users").get_item(Key={"userId": uid}).get("Item")
        if not item:
            raise ApiError(404, "not_found", "A place on this delivery no longer exists.")
        cache[uid] = User.model_validate(db.from_ddb(item))
    return cache[uid]


def _party(u: User) -> api.Party:
    return api.Party(name=u.place.org_name, address=u.place.address, point=u.place.point, phone=u.phone)


def _bundles(o: Order) -> list[api.BundleQty]:
    return [api.BundleQty(bundle_id=line.bundle_id, qty=line.qty) for line in o.lines]


def volunteer_view(o: Order, cache: dict[str, User]) -> api.VolunteerOrderView:
    wh, sh = _user(o.warehouse_id, cache), _user(o.shelter_id, cache)
    left = int(DEFAULTS["delivery/otp_max_attempts"]) - o.otp_attempts if o.status == S.AWAITING_OTP else None
    return api.VolunteerOrderView(
        order_id=o.order_id, status=o.status, weight_kg=o.weight_kg, piece_count=sum(line.qty for line in o.lines),
        bundles=_bundles(o), warehouse_area=wh.district or "", shelter_area=sh.district or "", trip_id=o.trip_id,
        deadline=o.deadline, code_tries_left=left, warehouse=_party(wh), shelter=_party(sh),
    )


def place_view(o: Order, me: User, cache: dict[str, User]) -> api.PlaceOrderView:
    v = _user(o.volunteer_id, cache) if o.volunteer_id else None
    at_warehouse = me.role == Role.WAREHOUSE
    return api.PlaceOrderView(
        order_id=o.order_id, status=o.status, weight_kg=o.weight_kg, bundles=_bundles(o),
        type_preferences=o.type_preferences, deadline=o.deadline,
        volunteer=api.Contact(name=v.name, phone=v.phone) if v else None,
        warehouse=None if at_warehouse else _party(_user(o.warehouse_id, cache)),
        shelter=_party(_user(o.shelter_id, cache)) if at_warehouse else None,
        gps_unverified=o.gps_unverified_warehouse if at_warehouse else o.gps_unverified_shelter,
        problem=None if at_warehouse else o.problem,  # FR-5.8: the report goes to Admin, not the warehouse
        created_at=o.created_at,
    )


def _query(index: str, field: str, value: str) -> list[Order]:
    t, kw, out = db.table("Orders"), {"IndexName": index, "KeyConditionExpression": Key(field).eq(value)}, []
    while True:
        page = t.query(**kw)
        out += [Order.model_validate(db.from_ddb(i)) for i in page["Items"]]
        if "LastEvaluatedKey" not in page:
            return out
        kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _mine(order_id: str, me: User) -> Order:
    o = orders.load(order_id)
    owner = {Role.VOLUNTEER: o.volunteer_id, Role.WAREHOUSE: o.warehouse_id, Role.SHELTER: o.shelter_id}.get(me.role)
    if owner != me.user_id:
        raise ApiError(404, "not_found", "No such delivery.")  # same answer as missing: don't confirm it exists
    return o


# ---------------------------------------------------------------- volunteer


def start_trip(me: User, order_ids: list[str], at: datetime) -> list[Order]:
    """DF-1, FR-3.4b: one order, or a group from nearby warehouses to nearby shelters within carry capacity."""
    if len(set(order_ids)) != len(order_ids):
        raise ApiError(400, "invalid_request", "Each order can be in the trip once.")
    if any(o.status in ON_TRIP for o in _query("byVolunteerStatus", "volunteerId", me.user_id)):
        raise ApiError(409, "trip_active", "Finish your current trip first.")
    group = [_mine(oid, me) for oid in order_ids]
    if any(o.status != S.CONFIRMED for o in group):
        raise ApiError(409, "status_changed", "Only confirmed orders that haven't started can go in a trip.")
    cache: dict[str, User] = {}
    for side in ("warehouse_id", "shelter_id"):
        points = {getattr(o, side): _user(getattr(o, side), cache).place.point for o in group}
        if any(km(a, b) > GROUP_KM for a, b in itertools.combinations(points.values(), 2)):
            place = "warehouses" if side == "warehouse_id" else "shelters"
            raise ApiError(409, "too_far_apart", f"These orders' {place} are more than {GROUP_KM} km apart.")
    # Plain capacity applies to groups only (§8): one order may carry a round's weight allowance it was matched on.
    if len(group) > 1 and sum(o.weight_kg for o in group) > me.volunteer.carry_capacity_kg:
        raise ApiError(409, "too_heavy", f"Together these weigh more than your {me.volunteer.carry_capacity_kg:g} kg.")
    trip_id = "T" + at.strftime("%Y%m%d%H%M%S") + secrets.token_hex(2)
    # All orders start together or none do: one transaction, each from Confirmed.
    rest = [{"Update": orders.order_update(o, S.TRIP_STARTED, Actor.VOLUNTEER, "tripId = :t", values={":t": trip_id})}
            for o in group[1:]]
    orders.advance(group[0], S.TRIP_STARTED, Actor.VOLUNTEER, set_extra="tripId = :t", values={":t": trip_id}, also=rest)
    return [orders.load(oid) for oid in order_ids]


def reached(me: User, o: Order, body: api.ReachedRequest, at: datetime, *, shelter: bool) -> None:
    """DF-3, DF-7, FR-9.3: within 100 m of the last fresh position, or I'm here (GPS unverified, logged)."""
    frm, to = (S.GOODS_RECEIVED, S.AT_SHELTER) if shelter else (S.TRIP_STARTED, S.AT_WAREHOUSE)
    if o.status != frm:
        raise ApiError(409, "status_changed", "That step isn't possible for this delivery right now.")
    place = _user(o.shelter_id if shelter else o.warehouse_id, {}).place.point
    flag = "gpsUnverifiedShelter" if shelter else "gpsUnverifiedWarehouse"
    if body.im_here:
        orders.advance(o, to, Actor.VOLUNTEER, set_extra=f"{flag} = :t", values={":t": True})
        orders.audit(o, me.user_id, "im_here", at, to=to, gps_unverified=True)
        return
    if body.point is not None and body.accuracy_m > location.REACHED_M:
        raise ApiError(409, "no_position", "Your GPS is too rough to place you here. Tap I'm here so the staff can confirm you.")
    if body.point is not None:
        # Positions always come from the phone (the tracker's too); a fix rougher than the radius proves nothing.
        # The tracker's filter may skip a fix from someone standing still, so the tap's own fix decides; it is
        # stored too, best effort, for the place's live view.
        d = km(body.point, place) * 1000
        try:
            location.record(me.user_id, body.point, body.accuracy_m, at)
        except Exception:
            log.warning("tracker refused the reached fix for %s", o.order_id, exc_info=True)
    else:
        d = location.distance_m(me.user_id, place, at)
    if d is None:
        raise ApiError(409, "no_position", "We can't see your location. Tap I'm here so the staff can confirm you.")
    if d > location.REACHED_M:
        raise ApiError(409, "not_there", f"You're about {d:.0f} m away. Get within {location.REACHED_M} m, or tap I'm here.")
    orders.advance(o, to, Actor.VOLUNTEER)


def volunteer_routes(event: dict, me: User, route: str, at: datetime) -> dict:
    if me.volunteer is None:
        raise ApiError(403, "profile_incomplete", "Finish your volunteer profile first.")
    cache: dict[str, User] = {}
    if route in ("GET /me/orders", "GET /me/history"):
        keep = ACTIVE if route == "GET /me/orders" else HISTORY
        mine = sorted((o for o in _query("byVolunteerStatus", "volunteerId", me.user_id) if o.status in keep),
                      key=lambda o: o.completed_at or o.accepted_at or o.created_at, reverse=route == "GET /me/history")
        return respond(200, api.VolunteerOrderList(orders=[volunteer_view(o, cache) for o in mine]))
    if route == "POST /trips":
        started = start_trip(me, parse(event, api.StartTripRequest).order_ids, at)
        return respond(200, api.VolunteerOrderList(orders=[volunteer_view(o, cache) for o in started]))
    if route == "POST /location":
        body = parse(event, api.LocationUpdate)
        if not any(o.status in ON_TRIP for o in _query("byVolunteerStatus", "volunteerId", me.user_id)):
            raise ApiError(409, "no_trip", "Tracking runs only during a trip.")  # FR-9.2
        location.record(me.user_id, body.point, body.accuracy_m, at)  # server time: a phone's clock can't fake freshness
        return respond(204)
    o = _mine(_order_id(event), me)
    if route == "POST /orders/{orderId}/reached-warehouse":
        reached(me, o, parse(event, api.ReachedRequest), at, shelter=False)
    elif route == "POST /orders/{orderId}/goods-received":
        orders.advance(o, S.GOODS_RECEIVED, Actor.VOLUNTEER)
    elif route == "POST /orders/{orderId}/reached-shelter":
        reached(me, o, parse(event, api.ReachedRequest), at, shelter=True)
    elif route == "POST /orders/{orderId}/goods-delivered":
        orders.advance(o, S.AWAITING_OTP, Actor.VOLUNTEER, set_extra="otpAttempts = if_not_exists(otpAttempts, :z)",
                       values={":z": 0})
        orders.notify(o.shelter_id, "show_code", "The volunteer has delivered. Open the delivery to show the code.",
                      o.order_id, at)
    elif route == "POST /orders/{orderId}/otp":
        result = orders.check_otp(o, parse(event, api.OtpSubmit).code, at)
        if result == S.AWAITING_OTP:
            left = volunteer_view(orders.load(o.order_id), cache).code_tries_left
            raise ApiError(400, "wrong_code", f"That code isn't right. {left} tries left.")
        if result == S.OTP_FLAGGED:
            raise ApiError(423, "otp_flagged", "Too many wrong codes. Admin has been told and will sort it out.")
    elif route == "POST /orders/{orderId}/cancel":
        orders.volunteer_cancel(o, parse(event, api.CancelRequest).reason, at)
    else:
        raise ApiError(404, "not_found", "No such route.")
    return respond(200, volunteer_view(orders.load(o.order_id), cache)) if route != "POST /orders/{orderId}/cancel" else respond(204)


# ---------------------------------------------------------------- warehouse and shelter


def place_routes(event: dict, me: User, route: str, at: datetime) -> dict:
    cache: dict[str, User] = {}
    if route in ("GET /warehouse/orders", "GET /shelter/deliveries"):
        if (route == "GET /warehouse/orders") != (me.role == Role.WAREHOUSE):
            raise ApiError(403, "not_allowed", "You can't do that with this account.")
        index, field = ("byWarehouseStatus", "warehouseId") if me.role == Role.WAREHOUSE else ("byShelterStatus", "shelterId")
        mine = sorted(_query(index, field, me.user_id), key=lambda o: o.created_at, reverse=True)
        return respond(200, api.PlaceOrderList(orders=[place_view(o, me, cache) for o in mine]))
    o = _mine(_order_id(event), me)
    if route == "GET /orders/{orderId}":
        return respond(200, place_view(o, me, cache))
    if route == "GET /orders/{orderId}/location":
        if o.status not in ON_TRIP or not o.volunteer_id:
            raise ApiError(404, "not_tracking", "The volunteer's location shows once their trip starts.")  # FR-4.8
        pos = location.last(o.volunteer_id)
        if pos is None:
            raise ApiError(404, "not_tracking", "No location from the volunteer yet.")
        return respond(200, api.PositionView(point=pos[0], ts=pos[1]))
    if route == "POST /orders/{orderId}/volunteer-reached":
        if me.role == Role.WAREHOUSE:
            orders.advance(o, S.WH_VOLUNTEER_REACHED, Actor.WAREHOUSE)  # FR-4.10
        else:
            orders.advance(o, S.SHELTER_VOLUNTEER_REACHED, Actor.SHELTER)  # FR-5.6
    elif route == "POST /orders/{orderId}/problem" and me.role == Role.SHELTER:
        orders.report_problem(o, parse(event, api.ProblemRequest).text, at)  # FR-5.8
    elif route == "POST /orders/{orderId}/goods-returned" and me.role == Role.WAREHOUSE:
        orders.goods_returned(o, me.user_id, at)  # FR-6.5: Unresolved goods are back on the shelf
    elif route == "POST /orders/{orderId}/goods-given" and me.role == Role.WAREHOUSE:
        orders.advance(o, S.GOODS_GIVEN, Actor.WAREHOUSE, also=orders.move_stock(o, "reservedCount", "handedOverCount"))
    elif route in ("GET /orders/{orderId}/otp", "POST /orders/{orderId}/otp/regenerate") and me.role == Role.SHELTER:
        code, expires = orders.issue_otp(o, at, first_only=route.startswith("GET"))
        return respond(200, api.OtpView(code=code, expires_at=expires))
    else:
        raise ApiError(404, "not_found", "No such route.")
    return respond(200, place_view(orders.load(o.order_id), me, cache))


def _order_id(event: dict) -> str:
    return (event.get("pathParameters") or {}).get("orderId", "")


@api_handler
def handler(event: dict) -> dict:
    me = caller(event, Role.VOLUNTEER, Role.WAREHOUSE, Role.SHELTER)
    route, at = event["routeKey"], orders.now()
    if me.role == Role.VOLUNTEER:
        return volunteer_routes(event, me, route, at)
    return place_routes(event, me, route, at)
