"""Agent-1 inputs for one run (FR-7.1), built in code from table rows. Nothing here calls Bedrock.

- Volunteers become per-pair capacity lists, never individual records sent onward.
- Identical bundles (same warehouse, category, size, description, type) merge into one stock row.
- Request lines carry their stored urgency and preference; the raw instructions are never used here.
"""

import math
from dataclasses import dataclass
from datetime import datetime
from statistics import median

from warmlink.shared.config import DEFAULTS, ROUNDS
from warmlink.shared.models import Bundle, Point, Request, TypePreference, User

Pair = tuple[str, str]  # (warehouse_id, shelter_id)
ItemKey = tuple[str, str, str]  # (category, size, other description) - what "size must match exactly" compares


def km(a: Point, b: Point) -> float:
    """Straight-line (haversine) distance; used everywhere except live tracking (CONTRACTS.md choice 3)."""
    lat1, lng1, lat2, lng2 = map(math.radians, (a.lat, a.lng, b.lat, b.lng))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def item_key(category: str, size: str, other_description: str | None) -> ItemKey:
    return (category, size.strip().lower(), (other_description or "").strip().lower())


@dataclass(frozen=True)
class Line:
    shelter_id: str
    request_id: str
    line_no: int
    item: ItemKey
    urgency: int
    open_qty: int
    days_waiting: int
    type_preference: TypePreference | None = None
    cold: bool = False  # urgency boosted by an active cold snap in the shelter's district (FR-7.6)

    @property
    def key(self) -> tuple[str, int]:
        return (self.request_id, self.line_no)


@dataclass(frozen=True)
class BundleStock:
    bundle_id: str
    available: int
    piece_weight_kg: float


@dataclass(frozen=True)
class StockRow:
    """Merged identical bundles at one warehouse (FR-7.1)."""

    warehouse_id: str
    item: ItemKey
    type: str | None
    bundles: tuple[BundleStock, ...]

    @property
    def key(self) -> tuple[str, ItemKey, str]:
        return (self.warehouse_id, self.item, self.type or "")

    @property
    def available(self) -> int:
        return sum(b.available for b in self.bundles)

    @property
    def piece_weight_kg(self) -> float:
        # Estimates of "identical" bundles can differ slightly; the heaviest keeps every box within capacity.
        return max(b.piece_weight_kg for b in self.bundles)


@dataclass(frozen=True)
class Supply:
    """Volunteers who can deliver on one pair, as capacities only (FR-7.1)."""

    capacities: tuple[float, ...]

    @property
    def count(self) -> int:
        return len(self.capacities)

    @property
    def median_kg(self) -> float:
        return median(self.capacities)

    @property
    def max_kg(self) -> float:
        return max(self.capacities)


@dataclass
class Instance:
    """Everything one Agent-1 instance needs, and nothing else."""

    warehouses: dict[str, Point]
    shelters: dict[str, Point]
    lines: list[Line]
    stock: list[StockRow]
    supply: dict[Pair, Supply]
    names: dict[str, str]

    def distance(self, pair: Pair) -> float:
        return km(self.warehouses[pair[0]], self.shelters[pair[1]])

    def subset(self, shelters: set[str], warehouses: set[str]) -> "Instance":
        return Instance(
            warehouses={w: p for w, p in self.warehouses.items() if w in warehouses},
            shelters={s: p for s, p in self.shelters.items() if s in shelters},
            lines=[line for line in self.lines if line.shelter_id in shelters],
            stock=[row for row in self.stock if row.warehouse_id in warehouses],
            supply={p: s for p, s in self.supply.items() if p[0] in warehouses and p[1] in shelters},
            names=self.names,
        )


def pair_supply(warehouses: list[User], shelters: list[User], volunteers: list[User]) -> dict[Pair, Supply]:
    """FR-7.1 with the loosest round's tolerances: Available on, a stay location inside the supply radius of the
    warehouse and within the volunteer's own max + tolerance, and the trip within their max trip + tolerance."""
    radius = float(DEFAULTS["allocation/supply_radius_km"])
    slack = 1 + max(r.distance_tolerance for r in ROUNDS)
    out: dict[Pair, list[float]] = {}
    for v in volunteers:
        p = v.volunteer
        if p is None or not p.available or v.status != "active":
            continue
        for w in warehouses:
            to_wh = min(km(stay.point, w.place.point) for stay in p.stay_locations)
            if to_wh > radius or to_wh > p.max_stay_to_warehouse_km * slack:
                continue
            for s in shelters:
                if km(w.place.point, s.place.point) <= p.max_trip_km * slack:
                    out.setdefault((w.user_id, s.user_id), []).append(p.carry_capacity_kg)
    return {pair: Supply(tuple(caps)) for pair, caps in out.items()}


def merge_stock(bundles: list[Bundle]) -> list[StockRow]:
    rows: dict[tuple, list[BundleStock]] = {}
    for b in bundles:
        if b.available_count <= 0:
            continue
        key = (b.warehouse_id, item_key(b.category, b.size, b.other_description), (b.type or "").strip() or None)
        rows.setdefault(key, []).append(BundleStock(b.bundle_id, b.available_count, b.piece_weight_kg))
    return [StockRow(w, item, type_, tuple(bs)) for (w, item, type_), bs in sorted(rows.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or ""))]


COLD_ITEMS = ("blankets", "sweaters")


def open_lines(requests: list[Request], run_at: datetime, cold_shelters: frozenset[str] = frozenset()) -> list[Line]:
    """Cold-snap boost (FR-7.6): added here as the lines are read, never stored on them."""
    boost = int(DEFAULTS["cold_snap/urgency_boost"])
    return [
        Line(
            shelter_id=r.shelter_id,
            request_id=r.request_id,
            line_no=line.line_no,
            item=item_key(line.category, line.size, line.other_description),
            urgency=min(5, line.urgency + boost) if (cold := r.shelter_id in cold_shelters and line.category in COLD_ITEMS) else line.urgency,
            cold=cold,
            open_qty=line.open_qty,
            days_waiting=max(0, (run_at - r.created_at).days),
            type_preference=line.type_preference,
        )
        for r in requests
        if r.status in ("open", "partly_fulfilled")
        for line in r.lines
        if line.open_qty > 0
    ]


def build_instance(
    warehouses: list[User], shelters: list[User], volunteers: list[User], bundles: list[Bundle], requests: list[Request], run_at: datetime,
    cold_shelters: frozenset[str] = frozenset(),
) -> Instance:
    return Instance(
        warehouses={w.user_id: w.place.point for w in warehouses},
        shelters={s.user_id: s.place.point for s in shelters},
        lines=open_lines(requests, run_at, cold_shelters),
        stock=merge_stock(bundles),
        supply=pair_supply(warehouses, shelters, volunteers),
        names={u.user_id: u.place.org_name for u in [*warehouses, *shelters]},
    )


def usable(inst: Instance, pair: Pair, row: StockRow) -> bool:
    """A pair is offered only with volunteer supply and someone able to carry one piece (FR-7.3 step 2)."""
    s = inst.supply.get(pair)
    return s is not None and s.count > 0 and s.max_kg >= row.piece_weight_kg
