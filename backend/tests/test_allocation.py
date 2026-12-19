"""Allocation in code: supply, islands, rank, pack, full check (FR-7.0a, FR-7.1, FR-7.3, FR-7.3b).

The Assignment fixture is the oracle for the end-to-end result; the small synthetic cases pin each rule.
"""

import json
from datetime import datetime
from pathlib import Path

import pytest

from warmlink.allocation.check import check
from warmlink.allocation.inputs import BundleStock, Instance, Line, StockRow, Supply, build_instance, item_key, pair_supply
from warmlink.allocation.islands import Island, batch, build_islands
from warmlink.allocation.pack import pack
from warmlink.allocation.plan import RunFailed, plan_instance
from warmlink.allocation.rank import rank
from warmlink.shared.models import Bundle, Point, Request, User

FIXTURE = Path(__file__).parent / "fixtures" / "assignment"
NOW = datetime.fromisoformat("2026-12-21T05:00:00+05:30")


@pytest.fixture(scope="module")
def seed():
    return json.loads((FIXTURE / "seed.json").read_text())


@pytest.fixture(scope="module")
def expected():
    return json.loads((FIXTURE / "expected.json").read_text())


@pytest.fixture(scope="module")
def assignment(seed):
    users = lambda k: [User.model_validate(x) for x in seed[k]]
    return build_instance(
        users("warehouses"),
        users("shelters"),
        users("volunteers"),
        [Bundle.model_validate(b) for b in seed["bundles"]],
        [Request.model_validate(r) for r in seed["requests"]],
        datetime.fromisoformat(seed["runAt"]),
    )


# ---------------------------------------------------------------- the Assignment


def test_assignment_islands(assignment, expected):
    plan = build_islands(assignment, max_shelters=40)
    assert [sorted(i.shelters | i.warehouses) for i in plan.islands] == expected["islands"]
    assert plan.left_out == expected["leftOut"] and plan.cut_pairs == []


def test_assignment_rank(assignment, expected):
    result = rank(assignment)
    got = sorted((p.shelter_id, p.request_id, p.line_no, p.warehouse_id, p.row.item[0], p.row.item[1], p.row.type, p.qty) for p in result.picks)
    want = sorted((r["shelterId"], r["requestId"], r["lineNo"], r["warehouseId"], r["category"], r["size"], r["type"], r["qty"]) for r in expected["rank"])
    assert got == want
    assert {f"{r}#{n}": q for (r, n), q in result.still_open.items()} == expected["stillOpen"]


def test_assignment_boxes(assignment, expected):
    plan = plan_instance(assignment, "run1", NOW)
    row_of = {b.bundle_id: row for row in assignment.stock for b in row.bundles}

    def shape(warehouse, shelter, weight, lines):
        return (warehouse, shelter, round(weight, 2), tuple(sorted(lines)))

    got = []
    for o in plan.orders:
        merged: dict[tuple, int] = {}
        for ol in o.lines:
            row = row_of[ol.bundle_id]
            k = (ol.request_id, ol.line_no, row.item[0], row.item[1], row.type)
            merged[k] = merged.get(k, 0) + ol.qty
        got.append(shape(o.warehouse_id, o.shelter_id, o.weight_kg, [(*k, q) for k, q in merged.items()]))
    want = [
        shape(b["warehouseId"], b["shelterId"], b["weightKg"], [(l["requestId"], l["lineNo"], l["category"], l["size"], l["type"], l["qty"]) for l in b["lines"]])
        for b in expected["boxes"]
    ]
    assert sorted(got) == sorted(want)
    assert [o.order_id for o in plan.orders] == [f"run1#{n}" for n in range(1, len(plan.orders) + 1)]
    assert all(o.reason and o.status == "awaiting_volunteer" for o in plan.orders)


def test_assignment_is_repeatable(assignment):
    a = plan_instance(assignment, "run1", NOW)
    b = plan_instance(assignment, "run1", NOW)
    assert [o.to_item() for o in a.orders] == [o.to_item() for o in b.orders]


def test_off_volunteers_are_never_counted(seed):
    users = lambda k: [User.model_validate(x) for x in seed[k]]
    vols = users("volunteers")
    off = [v for v in vols if not v.volunteer.available]
    assert off, "the fixture has volunteers with Available off"
    with_off = pair_supply(users("warehouses"), users("shelters"), vols)
    only_off = pair_supply(users("warehouses"), users("shelters"), off)
    assert only_off == {} and with_off


# ---------------------------------------------------------------- synthetic helpers

A, B = Point(lat=17.40, lng=78.40), Point(lat=17.41, lng=78.41)  # about 1.5 km apart
SHIRT = item_key("shirts", "adult_m", None)
BLANKET = item_key("blankets", "double", None)


def row(w: str, item=SHIRT, weight=0.3, *bundles: tuple[str, int], type_=None) -> StockRow:
    return StockRow(w, item, type_, tuple(BundleStock(b, n, weight) for b, n in bundles))


def line(s: str, req: str, no: int, qty: int, urgency: int, item=SHIRT, days=0) -> Line:
    return Line(s, req, no, item, urgency, qty, days)


def inst(lines, stock, supply, shelters=("X", "Y")) -> Instance:
    return Instance(
        warehouses={r.warehouse_id: A for r in stock},
        shelters={s: B for s in shelters},
        lines=lines,
        stock=stock,
        supply=supply,
        names={},
    )


# ---------------------------------------------------------------- rank (FR-7.3)


def test_worked_example_urgency_dominates_but_nobody_gets_zero():
    """FR-7.3: X has 10 at urgency 5, Y has 10 at urgency 1, 6 in stock -> X 5, Y 1."""
    i = inst(
        [line("X", "RX", 1, 10, 5), line("Y", "RY", 1, 10, 1)],
        [row("W", SHIRT, 0.3, ("AAAAA2", 6))],
        {("W", "X"): Supply((10,)), ("W", "Y"): Supply((10,))},
    )
    got = {p.shelter_id: p.qty for p in rank(i).picks}
    assert got == {"X": 5, "Y": 1}


def test_ties_break_by_wait_then_shelter_id():
    i = inst(
        [line("Y", "RY", 1, 5, 3, days=2), line("X", "RX", 1, 5, 3, days=0)],
        [row("W", SHIRT, 0.3, ("AAAAA2", 1))],
        {("W", "X"): Supply((10,)), ("W", "Y"): Supply((10,))},
    )
    assert [p.shelter_id for p in rank(i).picks] == ["Y"]  # waited longer
    i.lines = [line("Y", "RY", 1, 5, 3), line("X", "RX", 1, 5, 3)]
    assert [p.shelter_id for p in rank(i).picks] == ["X"]  # same wait: lower ID


def test_pair_nobody_can_carry_is_never_used():
    heavy = row("W", BLANKET, 12.0, ("AAAAA2", 3))
    i = inst([line("X", "RX", 1, 3, 5, BLANKET)], [heavy], {("W", "X"): Supply((8, 10))}, shelters=("X",))
    result = rank(i)
    assert result.picks == [] and result.still_open == {("RX", 1): 3}
    assert build_islands(i, 40).left_out == ["X"]


def test_cheapest_warehouse_first_by_reference_cost():
    near_few = StockRow("W1", SHIRT, None, (BundleStock("AAAAA2", 5, 0.3),))
    far_many = StockRow("W2", SHIRT, None, (BundleStock("AAAAA3", 5, 0.3),))
    i = Instance(
        warehouses={"W1": B, "W2": Point(lat=17.43, lng=78.41)},  # W1 next door, W2 about 2 km away
        shelters={"X": B},
        lines=[line("X", "RX", 1, 1, 3)],
        stock=[near_few, far_many],
        supply={("W1", "X"): Supply((10,)), ("W2", "X"): Supply(tuple([10] * 30))},
        names={},
    )
    # cost = distance x (1 + 3 / volunteers); W1 is ~0 km away so it wins despite having one volunteer.
    assert [p.warehouse_id for p in rank(i).picks] == ["W1"]


# ---------------------------------------------------------------- islands (FR-7.0a)


def _cluster_instance(per_cluster: int) -> Instance:
    """Two clusters of shelters, each served by its own warehouse, joined by a single bridging pair."""
    lines, supply, shelters = [], {}, {}
    for c, w in enumerate(("WA", "WB")):
        for k in range(per_cluster):
            s = f"S{c}{k:02d}"
            shelters[s] = B
            lines.append(line(s, f"R{s}", 1, 1, 3))
            supply[(w, s)] = Supply((10,))
    supply[("WA", "S100")] = Supply((10,))  # the bridge
    return Instance(
        warehouses={"WA": A, "WB": A},
        shelters=shelters,
        lines=lines,
        stock=[row("WA", SHIRT, 0.3, ("AAAAA2", 100)), row("WB", SHIRT, 0.3, ("AAAAA3", 100))],
        supply=supply,
        names={},
    )


def test_big_island_is_split_and_the_cut_is_reported():
    plan = build_islands(_cluster_instance(30), max_shelters=40)
    assert len(plan.islands) == 2 and all(len(i.shelters) <= 40 for i in plan.islands)
    assert sum(len(i.shelters) for i in plan.islands) == 60 and plan.left_out == []
    assert plan.cut_pairs == [("WA", "S100")]
    assert build_islands(_cluster_instance(30), max_shelters=40).islands == plan.islands  # fixed seed


def test_small_island_is_not_split():
    plan = build_islands(_cluster_instance(15), max_shelters=40)
    assert len(plan.islands) == 1 and plan.cut_pairs == []


def test_small_islands_are_batched_up_to_the_limit():
    isl = lambda n, tag: Island(frozenset(f"{tag}{k}" for k in range(n)), frozenset({f"W{tag}"}))
    bins = batch([isl(10, "a"), isl(30, "b"), isl(15, "c"), isl(20, "d")], max_shelters=40)
    assert sorted(sorted(len(i.shelters) for i in b) for b in bins) == [[10, 30], [15, 20]]


# ---------------------------------------------------------------- pack (FR-7.3 step 3)


def _pack_case(qty: int, weight: float, caps: tuple[float, ...]):
    i = inst([line("X", "RX", 1, qty, 5, BLANKET)], [row("W", BLANKET, weight, ("AAAAA2", qty))], {("W", "X"): Supply(caps)}, shelters=("X",))
    return i, pack(i, rank(i).picks)


def test_boxes_stay_within_the_median_capacity():
    _, result = _pack_case(qty=10, weight=2.0, caps=(6, 10, 20))  # median 10 -> 5 blankets per box
    assert [b.weight_kg for b in result.boxes] == [10.0, 10.0] and result.unpacked == {}


def test_piece_heavier_than_median_gets_its_own_box_up_to_max():
    _, result = _pack_case(qty=2, weight=12.0, caps=(8, 10, 15))  # median 10, max 15
    assert [b.weight_kg for b in result.boxes] == [12.0, 12.0]


def test_no_more_boxes_than_volunteers_and_the_rest_stays_open():
    i, _ = _pack_case(qty=6, weight=5.0, caps=(10, 10))  # 2 volunteers, 2 boxes of 2 pieces
    plan = plan_instance(i, "run1", NOW)
    assert len(plan.orders) == 2 and plan.still_open == {("RX", 1): 2}


def test_merged_row_uses_the_fullest_bundles_first():
    i = inst(
        [line("X", "RX", 1, 7, 5)],
        [row("W", SHIRT, 0.3, ("SMAAA2", 2), ("BGGGG5", 5), ("MDDDD3", 3))],
        {("W", "X"): Supply((20,))},
        shelters=("X",),
    )
    [box] = pack(i, rank(i).picks).boxes
    assert [(l.bundle_id, l.qty) for l in box.lines] == [("BGGGG5", 5), ("MDDDD3", 2)]


# ---------------------------------------------------------------- full check (FR-7.3b)


def test_check_rejects_each_broken_rule(assignment):
    orders = plan_instance(assignment, "run1", NOW).orders
    first = orders[0]
    bad_bundle = first.model_copy(update={"lines": [first.lines[0].model_copy(update={"bundle_id": "ZZZZZZ"})]})
    too_many = first.model_copy(update={"lines": [first.lines[0].model_copy(update={"qty": 99})], "weight_kg": round(99 * first.lines[0].piece_weight_kg, 3)})
    no_reason = first.model_copy(update={"reason": " "})
    wrong_pair = first.model_copy(update={"shelter_id": "S6"})
    assert check(assignment, orders) == []
    for broken, words in [(bad_bundle, "not stock"), (too_many, "available"), (no_reason, "no reason"), (wrong_pair, "no volunteer")]:
        assert any(words in e for e in check(assignment, [broken])), words


def test_bad_picks_fail_the_run_instead_of_saving(assignment):
    picks = rank(assignment).picks
    picks[0].qty += 50  # more than the line has open
    with pytest.raises(RunFailed):
        plan_instance(assignment, "run1", NOW, picks=picks)


# ---------------------------------------------------------------- review fixes


def test_a_line_with_no_stock_doesnt_cost_its_shelter_the_pass_a_turn():
    """S's urgent blankets line has no stock anywhere; S must still get one shirt before T gets a second."""
    i = inst(
        [line("S", "RS", 1, 5, 5, BLANKET), line("S", "RS", 2, 5, 3), line("T", "RT", 1, 5, 4)],
        [row("W", SHIRT, 0.3, ("AAAAA2", 2))],
        {("W", "S"): Supply((10,)), ("W", "T"): Supply((10,))},
        shelters=("S", "T"),
    )
    result = rank(i)
    assert sorted((p.shelter_id, p.qty) for p in result.picks) == [("S", 1), ("T", 1)]
    assert result.still_open[("RS", 1)] == 5  # the unreachable line stays fully open


def test_check_rejects_a_line_billed_to_another_shelter_or_the_wrong_item(assignment):
    orders = plan_instance(assignment, "run1", NOW).orders
    o = orders[0]
    other = next(l for l in assignment.lines if l.shelter_id != o.shelter_id)
    stolen = o.model_copy(update={"lines": [o.lines[0].model_copy(update={"request_id": other.request_id, "line_no": other.line_no})]})
    assert any("not an open line of" in e for e in check(assignment, [stolen]))


def test_check_rejects_a_bundle_of_the_wrong_item():
    i = inst(
        [line("X", "RX", 1, 2, 5, BLANKET), line("X", "RX", 2, 2, 3)],
        [row("W", SHIRT, 0.3, ("AAAAA2", 5)), row("W", BLANKET, 2.0, ("AAAAA3", 5))],
        {("W", "X"): Supply((10,))},
        shelters=("X",),
    )
    o = plan_instance(i, "run1", NOW).orders[0]
    shirt = next(l for l in o.lines if l.bundle_id == "AAAAA2")
    swapped = o.model_copy(update={"lines": [shirt.model_copy(update={"line_no": 1})], "weight_kg": round(shirt.qty * 0.3, 3)})
    assert any("size must match" in e for e in check(i, [swapped]))


def test_a_split_never_makes_an_island_without_a_warehouse():
    """One hub, six shelters, limit four: shelters cut off from the hub are left out, not sent to an empty instance."""
    lines = [line(f"S{k}", f"R{k}", 1, 1, 3) for k in range(6)]
    i = Instance(
        warehouses={"W": A}, shelters={f"S{k}": B for k in range(6)}, lines=lines,
        stock=[row("W", SHIRT, 0.3, ("AAAAA2", 50))], supply={("W", f"S{k}"): Supply((10,)) for k in range(6)}, names={},
    )
    plan = build_islands(i, max_shelters=4)
    assert all(isl.warehouses for isl in plan.islands)
    assert sum(len(isl.shelters) for isl in plan.islands) + len(plan.left_out) == 6


def test_still_open_follows_the_picks_actually_used(assignment):
    fewer = rank(assignment).picks[1:]
    dropped = rank(assignment).picks[0]
    plan = plan_instance(assignment, "run1", NOW, picks=fewer)
    default = plan_instance(assignment, "run1", NOW)
    key = (dropped.request_id, dropped.line_no)
    assert plan.still_open.get(key, 0) == default.still_open.get(key, 0) + dropped.qty
