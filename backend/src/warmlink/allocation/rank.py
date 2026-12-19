"""Rank needs (FR-7.3 step 1). Pure code; its warehouse choices are also the default picks the AI step starts from and
falls back to (FR-7.3b), so they must pass the full check by construction.

Only stock a shelter can actually receive is counted: a usable pair (inputs.usable). Each counted piece comes off one
warehouse's stock straight away, so two shelters are never counted against the same piece.
- Pass A: every shelter gets one piece of its most urgent line before anyone gets a second.
- Pass B: the rest go one piece at a time to the highest priority, recomputed after every piece.
Every tie has a fixed order (FR-7.3 "Ties"), so the same data always gives the same result.
"""

from dataclasses import dataclass, field

from warmlink.allocation.inputs import Instance, Line, StockRow, usable
from warmlink.shared.config import DEFAULTS


@dataclass
class Pick:
    shelter_id: str
    request_id: str
    line_no: int
    warehouse_id: str
    row: StockRow
    qty: int


@dataclass
class RankResult:
    picks: list[Pick]
    still_open: dict[tuple[str, int], int]  # (request_id, line_no) -> qty left open
    trace: list[str] = field(default_factory=list)


def rank(
    inst: Instance,
    weights: tuple[float, float, float] = tuple(DEFAULTS["allocation/priority_weights"]),
    days_cap: int = int(DEFAULTS["allocation/days_waiting_cap"]),
    cost_factor: float = float(DEFAULTS["allocation/cost_factor"]),
) -> RankResult:
    w_urgency, w_days, w_fill = weights
    left = {row.key: row.available for row in inst.stock}
    need = {line.key: line.open_qty for line in inst.lines}
    taken: dict[tuple, int] = {}  # (shelter, request, line_no, warehouse, row key) -> qty
    rows = {row.key: row for row in inst.stock}
    trace: list[str] = []

    def cost(w: str, s: str) -> float:
        return inst.distance((w, s)) * (1 + cost_factor / inst.supply[(w, s)].count)

    # Candidate rows per line, cheapest first: reference cost, then distance, then warehouse ID, then type.
    candidates: dict[tuple[str, int], list[StockRow]] = {}
    for line in inst.lines:
        ok = [r for r in inst.stock if r.item == line.item and usable(inst, (r.warehouse_id, line.shelter_id), r)]
        ok.sort(key=lambda r: (cost(r.warehouse_id, line.shelter_id), inst.distance((r.warehouse_id, line.shelter_id)), r.warehouse_id, r.type or ""))
        candidates[line.key] = ok

    # FR-7.1: lines with no reachable stock are left out of ranking (they stay Open), so they can't take a shelter's
    # Pass A turn, set its Pass A order, or dilute its fill ratio.
    lines = [line for line in inst.lines if candidates[line.key]]
    demand: dict[str, int] = {}
    for line in lines:
        demand[line.shelter_id] = demand.get(line.shelter_id, 0) + line.open_qty
    got = dict.fromkeys(demand, 0)

    def source(line: Line) -> StockRow | None:
        return next((r for r in candidates[line.key] if left[r.key] > 0), None)

    def give(line: Line, row: StockRow) -> None:
        left[row.key] -= 1
        need[line.key] -= 1
        got[line.shelter_id] += 1
        k = (line.shelter_id, line.request_id, line.line_no, row.warehouse_id, row.key)
        taken[k] = taken.get(k, 0) + 1

    days = {line.key: min(line.days_waiting, days_cap) for line in lines}
    by_shelter: dict[str, list[Line]] = {}
    for line in lines:
        by_shelter.setdefault(line.shelter_id, []).append(line)

    # Pass A: shelters by top urgency, then longest wait, then ID; each takes its most urgent line.
    order_a = sorted(
        by_shelter,
        key=lambda s: (-max(l.urgency for l in by_shelter[s]), -max(days[l.key] for l in by_shelter[s]), s),
    )
    for s in order_a:
        line = min(by_shelter[s], key=lambda l: (-l.urgency, l.request_id, l.line_no))  # ties: lowest line number
        row = source(line)
        if row:
            give(line, row)
            trace.append(f"A {s} {line.request_id}#{line.line_no} u{line.urgency}: 1 from {row.warehouse_id}")
        else:
            trace.append(f"A {s} {line.request_id}#{line.line_no}: no reachable stock")

    # Pass B: one piece at a time by priority; ties by longer wait, shelter ID, request, line.
    while True:
        best = None
        for line in lines:
            if need[line.key] <= 0 or source(line) is None:
                continue
            fill = got[line.shelter_id] / demand[line.shelter_id]
            priority = w_urgency * line.urgency + w_days * days[line.key] + w_fill * (1 - fill)
            order = (-round(priority, 9), -days[line.key], line.shelter_id, line.request_id, line.line_no)
            if best is None or order < best[0]:
                best = (order, line, priority)
        if best is None:
            break
        _, line, priority = best
        row = source(line)
        give(line, row)
        trace.append(f"B {line.shelter_id} {line.request_id}#{line.line_no} p={priority:.2f}: 1 from {row.warehouse_id}")

    picks = [
        Pick(shelter_id=s, request_id=r, line_no=n, warehouse_id=w, row=rows[rk], qty=q)
        for (s, r, n, w, rk), q in sorted(taken.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2], kv[0][3], str(kv[0][4])))
    ]
    return RankResult(picks, {k: q for k, q in need.items() if q > 0}, trace)
