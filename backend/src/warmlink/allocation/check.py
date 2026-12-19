"""The full accuracy check (FR-7.3b), run on finished orders before anything is saved.

Returns a list of plain-language errors; empty means the run may be saved. With rank's default picks a failure here
is a code bug, so the run fails rather than retrying through the AI.
"""

from warmlink.allocation.inputs import Instance
from warmlink.shared.models import Order


def check(inst: Instance, orders: list[Order]) -> list[str]:
    errors: list[str] = []
    owner = {b.bundle_id: row.warehouse_id for row in inst.stock for b in row.bundles}
    available = {b.bundle_id: b.available for row in inst.stock for b in row.bundles}
    open_qty = {line.key: line.open_qty for line in inst.lines}
    line_of = {line.key: line for line in inst.lines}
    item_of = {b.bundle_id: row.item for row in inst.stock for b in row.bundles}
    used: dict[str, int] = {}
    asked: dict[tuple[str, int], int] = {}
    for order in orders:
        pair = (order.warehouse_id, order.shelter_id)
        for line in order.lines:
            if owner.get(line.bundle_id) != order.warehouse_id:
                errors.append(f"{order.order_id}: bundle {line.bundle_id} is not stock at {order.warehouse_id}")
            used[line.bundle_id] = used.get(line.bundle_id, 0) + line.qty
            key = (line.request_id, line.line_no)
            wanted = line_of.get(key)
            if wanted is None or wanted.shelter_id != order.shelter_id:
                errors.append(f"{order.order_id}: request {key[0]} line {key[1]} is not an open line of {order.shelter_id}")
            elif item_of.get(line.bundle_id) not in (None, wanted.item):
                errors.append(f"{order.order_id}: bundle {line.bundle_id} doesn't match request {key[0]} line {key[1]} (size must match exactly)")
            asked[key] = asked.get(key, 0) + line.qty
        supply = inst.supply.get(pair)
        if supply is None or supply.count == 0:
            errors.append(f"{order.order_id}: no volunteer can deliver {pair[0]} -> {pair[1]}")
        elif supply.max_kg + 1e-9 < order.weight_kg:
            errors.append(f"{order.order_id}: {order.weight_kg} kg is more than any volunteer on {pair[0]} -> {pair[1]} can carry")
        if not order.reason.strip():
            errors.append(f"{order.order_id}: no reason")
    for bundle_id, qty in used.items():
        if bundle_id in available and qty > available[bundle_id]:
            errors.append(f"bundle {bundle_id}: {qty} allocated, only {available[bundle_id]} available")
    for key, qty in asked.items():
        if qty > open_qty.get(key, 0):
            errors.append(f"request {key[0]} line {key[1]}: {qty} allocated, only {open_qty.get(key, 0)} open")
    return errors
