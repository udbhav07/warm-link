"""One Agent-1 instance's plan, in code (plan §2.1a steps 1, 2, 5, 7 and the reason fallback of step 6).

The AI steps (warehouse picks, reasons) slot in between once Bedrock is available; until then, and whenever the AI
fails, rank's default picks and template reasons are used, which is exactly the FR-7.3b fallback.
"""

from dataclasses import dataclass, field
from datetime import datetime

from warmlink.allocation.check import check
from warmlink.allocation.inputs import Instance
from warmlink.allocation.pack import Box, pack
from warmlink.allocation.rank import Pick, rank
from warmlink.shared.ids import order_id
from warmlink.shared.models import Order


class RunFailed(Exception):
    """The full check failed on code-built output: nothing may be saved (FR-7.3b)."""


@dataclass
class InstancePlan:
    orders: list[Order]
    still_open: dict[tuple[str, int], int]
    trace: list[str] = field(default_factory=list)


def template_reason(inst: Instance, box: Box, lines_by_key: dict) -> str:
    """FR-7.4 fallback, built from the decision trace."""
    parts = []
    for ol in box.lines:
        line = lines_by_key[(ol.request_id, ol.line_no)]
        category, size, other = line.item
        what = other or category
        parts.append(f"{ol.qty} {what} {size.replace('_', ' ')} (urgency {line.urgency})")
    shelter = inst.names.get(box.shelter_id, box.shelter_id)
    warehouse = inst.names.get(box.warehouse_id, box.warehouse_id)
    km = inst.distance((box.warehouse_id, box.shelter_id))
    alert = "cold-wave alert; " if any(lines_by_key[(ol.request_id, ol.line_no)].cold for ol in box.lines) else ""
    return f"{alert}{shelter}: {', '.join(parts)}; default pick, stock at {warehouse}, {km:.1f} km"[:500]


def build_orders(inst: Instance, run_id: str, boxes: list[Box], now: datetime, id_prefix: str | None = None) -> list[Order]:
    lines_by_key = {line.key: line for line in inst.lines}
    orders = []
    for n, box in enumerate(boxes, start=1):
        prefs = []
        for key in dict.fromkeys((ol.request_id, ol.line_no) for ol in box.lines):
            pref = lines_by_key[key].type_preference
            if pref:
                packed = sum(ol.qty for ol in box.lines if (ol.request_id, ol.line_no) == key)
                prefs.append(pref.model_copy(update={"qty": min(pref.qty, packed)}))
        orders.append(
            Order(
                order_id=order_id(id_prefix or run_id, n),
                run_id=run_id,
                warehouse_id=box.warehouse_id,
                shelter_id=box.shelter_id,
                lines=box.lines,
                weight_kg=box.weight_kg,
                type_preferences=prefs,
                reason=template_reason(inst, box, lines_by_key),
                created_at=now,
            )
        )
    return orders


def plan_instance(
    inst: Instance, run_id: str, now: datetime, picks: list[Pick] | None = None, id_prefix: str | None = None
) -> InstancePlan:
    """id_prefix keeps order IDs unique across a run's instances (e.g. "run#2" gives "run#2#1")."""
    ranked = rank(inst)
    packed = pack(inst, picks if picks is not None else ranked.picks)
    orders = build_orders(inst, run_id, packed.boxes, now, id_prefix)
    errors = check(inst, orders)
    if errors:
        raise RunFailed("; ".join(errors))
    # From the orders actually built, so supplied (AI) picks that cover less than rank's are reported too.
    still_open = {line.key: line.open_qty for line in inst.lines}
    for order in orders:
        for ol in order.lines:
            still_open[(ol.request_id, ol.line_no)] -= ol.qty
    return InstancePlan(orders, {k: q for k, q in still_open.items() if q > 0}, ranked.trace)
