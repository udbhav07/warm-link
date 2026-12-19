"""Saving Agent-1 orders (FR-7.2, FR-7.3c): one transaction per order, grouped per item, safe to retry."""

from conftest import ASSIGNMENT, ASSIGNMENT_NOW
from warmlink.allocation import data
from warmlink.allocation.commit import Outcome, group, save
from warmlink.allocation.inputs import build_instance
from warmlink.allocation.plan import plan_instance
from warmlink.shared import db
from warmlink.shared.enums import Role
from warmlink.shared.models import Bundle, Request

SEED, NOW = ASSIGNMENT, ASSIGNMENT_NOW


def plan_from_tables():
    warehouses, shelters = data.places(Role.WAREHOUSE), data.places(Role.SHELTER)
    inst = build_instance(
        warehouses,
        shelters,
        data.volunteers(),
        data.bundles({w.user_id for w in warehouses}),
        data.requests({s.user_id for s in shelters}),
        NOW,
    )
    return plan_instance(inst, "run1", NOW)


def bundle(bundle_id: str) -> Bundle:
    b = next(x for x in SEED["bundles"] if x["bundleId"] == bundle_id)
    item = db.table("Bundles").get_item(Key={"warehouseId": b["warehouseId"], "bundleId": bundle_id})["Item"]
    return Bundle.model_validate(db.from_ddb(item))


def request(request_id: str) -> Request:
    r = next(x for x in SEED["requests"] if x["requestId"] == request_id)
    item = db.table("Requests").get_item(Key={"shelterId": r["shelterId"], "requestId": request_id})["Item"]
    return Request.model_validate(db.from_ddb(item))


def test_reading_tables_gives_the_same_plan_as_the_fixture(seeded):
    assert len(plan_from_tables().orders) == 8  # same as expected.json boxes


def test_saving_reserves_stock_and_lowers_open_quantities(seeded):
    plan = plan_from_tables()
    assert [save(o) for o in plan.orders] == [Outcome.SAVED] * len(plan.orders)
    for o in plan.orders:
        assert db.table("Orders").get_item(Key={"orderId": o.order_id}).get("Item")
    taken: dict[str, int] = {}
    for o in plan.orders:
        for line in o.lines:
            taken[line.bundle_id] = taken.get(line.bundle_id, 0) + line.qty
    for bundle_id, qty in taken.items():
        before = next(x for x in SEED["bundles"] if x["bundleId"] == bundle_id)["availableCount"]
        b = bundle(bundle_id)
        assert (b.available_count, b.reserved_count) == (before - qty, qty)
    still = {f"{r}#{n}": q for (r, n), q in plan.still_open.items()}
    touched = {line.request_id for o in plan.orders for line in o.lines}
    for r in SEED["requests"]:
        req = request(r["requestId"])
        for line in req.lines:
            assert line.open_qty == still.get(f"{req.request_id}#{line.line_no}", 0)
        left = any(line.open_qty for line in req.lines)
        want = "open" if req.request_id not in touched else ("partly_fulfilled" if left else "fulfilled")
        assert req.status == want, req.request_id


def test_two_lines_of_one_request_are_one_update(seeded):
    multi = next(o for o in plan_from_tables().orders if len({l.request_id for l in o.lines}) < len(o.lines))
    g = group(multi)
    assert len(g.requests) == 1 and len(next(iter(g.requests.values()))) == 2
    assert save(multi) == Outcome.SAVED  # DynamoDB would refuse the same item twice in one transaction


def test_a_retry_skips_orders_already_saved(seeded):
    plan = plan_from_tables()
    for o in plan.orders:
        save(o)
    snapshot = {b["bundleId"]: bundle(b["bundleId"]).available_count for b in SEED["bundles"]}
    assert [save(o) for o in plan.orders] == [Outcome.ALREADY_SAVED] * len(plan.orders)
    assert {b: bundle(b).available_count for b in snapshot} == snapshot  # nothing reserved twice


def test_stock_taken_since_planning_skips_the_order_and_keeps_it_open(seeded):
    plan = plan_from_tables()
    order = plan.orders[0]
    line = order.lines[0]
    w = order.warehouse_id
    db.table("Bundles").update_item(
        Key={"warehouseId": w, "bundleId": line.bundle_id},
        UpdateExpression="SET availableCount = :z",
        ExpressionAttributeValues={":z": 0},
    )
    before = request(line.request_id)
    assert save(order) == Outcome.SKIPPED
    assert not db.table("Orders").get_item(Key={"orderId": order.order_id}).get("Item")
    assert request(line.request_id).lines == before.lines  # no quantity moved


def test_a_cancelled_request_skips_the_order(seeded):
    order = plan_from_tables().orders[0]
    r = next(x for x in SEED["requests"] if x["requestId"] == order.lines[0].request_id)
    db.table("Requests").update_item(
        Key={"shelterId": r["shelterId"], "requestId": r["requestId"]},
        UpdateExpression="SET #s = :c",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":c": "cancelled"},
    )
    assert save(order) == Outcome.SKIPPED
