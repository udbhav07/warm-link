"""HLD L8: what an Admin sees across the system (FR-6.2 orders and requests, FR-6.3 runs, FR-6.5 flags), plus
cancelling a delivery and marking Unresolved goods lost (FR-6.5).

shortcut: every view scans its tables, fine at hackathon size; add status and run indexes before real use.
"""

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from warmlink.allocation import coldsnap
from warmlink.delivery import orders as delivery
from warmlink.shared import api, db
from warmlink.shared.enums import OrderStatus as S
from warmlink.shared.enums import Role
from warmlink.shared.http import ApiError, api_handler, caller, parse, respond
from warmlink.shared.models import AgentRun, AuditEntry, Bundle, Order, Request, User

ACTIVE = {S.CONFIRMED, S.TRIP_STARTED, S.AT_WAREHOUSE, S.WH_VOLUNTEER_REACHED, S.GOODS_GIVEN, S.GOODS_RECEIVED,
          S.AT_SHELTER, S.SHELTER_VOLUNTEER_REACHED, S.AWAITING_OTP}


class Names:
    """Place or person name per user ID; a removed account shows as such instead of failing the whole view."""

    def __init__(self) -> None:
        self._seen: dict[str, str] = {}

    def __call__(self, uid: str | None) -> str | None:
        if not uid:
            return None
        if uid not in self._seen:
            item = db.table("Users").get_item(Key={"userId": uid}).get("Item")
            u = User.model_validate(db.from_ddb(item)) if item else None
            self._seen[uid] = (u.place.org_name if u.place else u.name) if u else "(removed account)"
        return self._seen[uid]


def order_view(o: Order, name: Names) -> api.AdminOrderView:
    return api.AdminOrderView(
        order_id=o.order_id, run_id=o.run_id, status=o.status, warehouse=name(o.warehouse_id),
        shelter=name(o.shelter_id), volunteer=name(o.volunteer_id), weight_kg=o.weight_kg,
        bundles=[api.BundleQty(bundle_id=line.bundle_id, qty=line.qty) for line in o.lines], reason=o.reason,
        round=o.round, deadline=o.deadline, unassigned_reason=o.unassigned_reason,
        gps_unverified=o.gps_unverified_warehouse or o.gps_unverified_shelter, otp_attempts=o.otp_attempts,
        problem=o.problem,
        created_at=o.created_at,
    )


def _orders() -> list[Order]:
    return [Order.model_validate(db.from_ddb(i)) for i in db.all_pages(db.table("Orders").scan)]


def list_orders(status: str | None) -> api.AdminOrderList:
    name = Names()
    orders = [o for o in _orders() if not status or o.status == status]
    orders.sort(key=lambda o: o.created_at, reverse=True)
    return api.AdminOrderList(orders=[order_view(o, name) for o in orders])


def list_requests() -> api.AdminRequestList:
    name = Names()
    rows = [Request.model_validate(db.from_ddb(i)) for i in db.all_pages(db.table("Requests").scan)]
    rows.sort(key=lambda r: r.created_at, reverse=True)
    return api.AdminRequestList(requests=[
        api.AdminRequestView(shelter=name(r.shelter_id), request_id=r.request_id, status=r.status,
                             instructions=r.instructions, lines=r.lines, read_flagged=r.read_flagged,
                             created_at=r.created_at)
        for r in rows
    ])


def _run_view(run: AgentRun, order_count: int, name: Names) -> api.AdminRunView:
    return api.AdminRunView(
        run_id=run.run_id, trigger=run.trigger, status=run.status, started_at=run.started_at,
        finished_at=run.finished_at, error=run.error, instances=run.instances,
        left_out=[name(s) for s in run.left_out], order_count=order_count,
    )


def list_runs() -> api.AdminRunList:
    name = Names()
    rows = [AgentRun.model_validate(db.from_ddb(i)) for i in db.all_pages(db.table("AgentRuns").scan)]
    planned: dict[str, int] = {}
    for r in rows:
        # orders skipped at save (FR-7.3c) were never written, so they don't count
        planned[r.run_id] = planned.get(r.run_id, 0) + len(r.planned_order_ids) - len(r.skipped_order_ids)
    runs = sorted((r for r in rows if r.instance == "run"), key=lambda r: r.started_at, reverse=True)
    return api.AdminRunList(runs=[_run_view(r, planned[r.run_id], name) for r in runs])


def run_detail(run_id: str) -> api.AdminRunDetail:
    rows = [AgentRun.model_validate(db.from_ddb(i))
            for i in db.all_pages(db.table("AgentRuns").query, KeyConditionExpression=Key("runId").eq(run_id))]
    run = next((r for r in rows if r.instance == "run"), None)
    if not run:
        raise ApiError(404, "not_found", "No such run.")
    name = Names()
    orders = sorted((o for o in _orders() if o.run_id == run_id), key=lambda o: o.order_id)
    return api.AdminRunDetail(**_run_view(run, len(orders), name).model_dump(),
                              orders=[order_view(o, name) for o in orders])


FLAGGED = {S.OTP_FLAGGED: "otp_lockout", S.EXPIRED: "no_show", S.UNASSIGNED: "unassigned", S.UNRESOLVED: "unresolved"}
# Flags Admin can dismiss: the record stays, nothing else to do. OTP lockouts and Unresolved goods need an action
# (cancel, Goods returned, Mark lost) and clear when it's taken; weather and cold snaps clear themselves.
HANDLEABLE = {"problem_report": "Orders", "no_show": "Orders", "unassigned": "Orders", "gps_unverified": "Orders",
              "weight_estimate": "Bundles", "urgency_read": "Requests"}


def raised(kind: str, row) -> list[str]:
    """The marks this flag needs to be hidden: empty when the row isn't raising it. GPS is marked per side, so a
    later I'm here at the other stop still shows."""
    if kind == "gps_unverified":
        if row.status not in ACTIVE:
            return []
        return [k for k, on in (("gps_unverified:warehouse", row.gps_unverified_warehouse),
                                ("gps_unverified:shelter", row.gps_unverified_shelter)) if on]
    on = {"problem_report": lambda: bool(row.problem), "no_show": lambda: row.status == S.EXPIRED,
          "unassigned": lambda: row.status == S.UNASSIGNED, "weight_estimate": lambda: row.weight_flagged,
          "urgency_read": lambda: row.read_flagged}.get(kind)
    return [kind] if on and on() else []


def _flag(flags: list, row, **kw) -> None:
    keys = raised(kw["kind"], row) or [kw["kind"]]
    if any(k not in row.handled_flags for k in keys):
        flags.append(api.AdminFlag(can_handle=kw["kind"] in HANDLEABLE, **kw))


def list_flags() -> api.AdminFlagList:
    name, flags = Names(), []
    weather = db.table("Config").get_item(Key={"pk": coldsnap.WEATHER_KEY}).get("Item")
    if weather and not weather.get("ok", True):  # FR-7.6: no cold snap can trigger while the forecast is down
        flags.append(api.AdminFlag(kind="weather_down", entity_id=coldsnap.WEATHER_KEY, place="Open-Meteo",
                                   note="; ".join(weather.get("errors") or []) or "forecast failed"))
    for district in sorted(coldsnap.active_districts()):
        flags.append(api.AdminFlag(kind="cold_snap", entity_id=f"coldsnap#{district}", place=district,
                                   note="Blankets and sweaters get urgency +2 while it lasts"))
    for o in _orders():
        where = f"{name(o.warehouse_id)} to {name(o.shelter_id)}"
        if o.problem:
            _flag(flags, o, kind="problem_report", entity_id=o.order_id, place=where, note=o.problem)
        if o.status in FLAGGED:
            note = {"otp_lockout": f"{o.otp_attempts} wrong delivery codes", "no_show": f"{name(o.volunteer_id)} didn't pick up",
                    "unassigned": f"No volunteer ({o.unassigned_reason or 'after round 4'})",
                    "unresolved": "Cancelled after Goods given: waiting for Goods returned"}[FLAGGED[o.status]]
            _flag(flags, o, kind=FLAGGED[o.status], entity_id=o.order_id, place=where, note=note)
        elif o.status in ACTIVE and (o.gps_unverified_warehouse or o.gps_unverified_shelter):
            _flag(flags, o, kind="gps_unverified", entity_id=o.order_id, place=where, note=f"{name(o.volunteer_id)} used I'm here")
    for b in (Bundle.model_validate(db.from_ddb(i)) for i in db.all_pages(db.table("Bundles").scan)):
        if b.weight_flagged:
            _flag(flags, b, kind="weight_estimate", entity_id=b.bundle_id, place=name(b.warehouse_id),
                  note="Weight is the category mid-range: the estimate failed")
    for r in (Request.model_validate(db.from_ddb(i)) for i in db.all_pages(db.table("Requests").scan)):
        if r.read_flagged:
            _flag(flags, r, kind="urgency_read", entity_id=r.request_id, place=name(r.shelter_id),
                  note="Urgency defaulted to 3: reading the instructions failed")
    return api.AdminFlagList(flags=flags)


def _row(table: str, entity_id: str):
    """(key, model) of the flag's row, or None if it's gone."""
    if table == "Orders":
        item = db.table("Orders").get_item(Key={"orderId": entity_id}).get("Item")
        return ({"orderId": entity_id}, Order.model_validate(db.from_ddb(item))) if item else None
    if table == "Bundles":
        items = db.table("Bundles").query(IndexName="byBundleId", KeyConditionExpression=Key("bundleId").eq(entity_id))["Items"]
        item = items and db.table("Bundles").get_item(Key={"warehouseId": items[0]["warehouseId"], "bundleId": entity_id}).get("Item")
        return ({"warehouseId": item["warehouseId"], "bundleId": entity_id}, Bundle.model_validate(db.from_ddb(item))) if item else None
    items = db.all_pages(db.table("Requests").scan, FilterExpression=Attr("requestId").eq(entity_id))  # shortcut: scan, fine at demo size
    return ({"shelterId": items[0]["shelterId"], "requestId": entity_id}, Request.model_validate(db.from_ddb(items[0]))) if items else None


GONE = ApiError(404, "not_found", "That flag's order, bundle or request no longer exists.")


def mark_handled(kind: str, entity_id: str, admin_id: str, at) -> None:
    """Hides the flag from the Flags tab; the audit log keeps who handled it and when. shortcut: a bundle or request
    edit racing this can drop the mark, so the flag shows again and is handled again."""
    table = HANDLEABLE[kind]
    found = _row(table, entity_id)
    if found is None:
        raise GONE
    key, row = found
    keys = raised(kind, row)
    if not keys:
        raise ApiError(409, "not_raised", "That flag isn't showing any more. Reload the Flags tab.")
    new = [k for k in keys if k not in row.handled_flags]
    if not new:
        return  # already handled: a double tap is fine
    try:
        db.table(table).update_item(  # attribute_exists: never recreate a row deleted since the read
            Key=key, UpdateExpression="SET handledFlags = list_append(if_not_exists(handledFlags, :none), :k)",
            ConditionExpression=f"attribute_exists({next(iter(key))}) AND "
                                "(attribute_not_exists(handledFlags) OR NOT contains(handledFlags, :first))",
            ExpressionAttributeValues={":none": [], ":k": new, ":first": new[0]},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        if _row(table, entity_id) is None:
            raise GONE from None
        return  # the other tap won
    db.table("AuditLog").put_item(Item=db.to_ddb(AuditEntry(entity_id=entity_id, ts=at, actor_id=admin_id,
                                                             action="flag_handled", note=kind).to_item()))


@api_handler
def handler(event: dict) -> dict:
    me = caller(event, Role.ADMIN)
    route = event["routeKey"]
    params = event.get("queryStringParameters") or {}
    if route == "GET /admin/orders":
        return respond(200, list_orders(params.get("status")))
    if route == "GET /admin/requests":
        return respond(200, list_requests())
    if route == "GET /admin/runs":
        return respond(200, list_runs())
    if route == "GET /admin/runs/{runId}":
        return respond(200, run_detail(event["pathParameters"]["runId"]))
    if route == "GET /admin/flags":
        return respond(200, list_flags())
    if route == "POST /admin/flags/handled":
        body = parse(event, api.FlagHandledRequest)
        mark_handled(body.kind, body.entity_id, me.user_id, delivery.now())
        return respond(200, list_flags())
    if route == "POST /admin/cold-snap":
        return respond(200, coldsnap.simulate(parse(event, api.ColdSnapRequest).district, delivery.now()))
    if route in ("POST /admin/orders/{id}/cancel", "POST /admin/orders/{id}/mark-lost"):
        o, at = delivery.load(event["pathParameters"]["id"]), delivery.now()
        if route.endswith("/cancel"):
            delivery.admin_cancel(o, me.user_id, parse(event, api.CancelRequest).reason, at)
        else:
            delivery.mark_lost(o, me.user_id, at)
        return respond(200, order_view(delivery.load(o.order_id), Names()))
    raise ApiError(404, "not_found", "No such route.")
