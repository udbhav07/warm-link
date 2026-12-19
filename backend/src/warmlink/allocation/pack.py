"""Pack boxes (FR-7.3 step 3) and turn merged stock rows back into Bundle IDs (FR-7.1).

Per warehouse -> shelter pair, pieces go heaviest first into boxes no heavier than the pair's median volunteer
capacity, so at least half of them can take any box. A piece heavier than the median gets a box of its own, up to the
pair's largest capacity. A pair gets no more boxes than it has volunteers; whatever doesn't fit stays Open.
"""

from dataclasses import dataclass, field

from warmlink.allocation.inputs import Instance, StockRow
from warmlink.allocation.rank import Pick
from warmlink.shared.models import OrderLine

EPS = 1e-9


@dataclass
class Box:
    warehouse_id: str
    shelter_id: str
    lines: list[OrderLine] = field(default_factory=list)

    @property
    def weight_kg(self) -> float:
        return round(sum(line.qty * line.piece_weight_kg for line in self.lines), 3)


@dataclass
class PackResult:
    boxes: list[Box]
    unpacked: dict[tuple[str, int], int]  # (request_id, line_no) -> pieces that didn't fit, stay Open


@dataclass
class _Open:
    kg: float
    single: bool
    pieces: list[tuple[StockRow, str, int]]  # (row, request_id, line_no), one entry per piece


def pack(inst: Instance, picks: list[Pick]) -> PackResult:
    left = {row.key: {b.bundle_id: b.available for b in row.bundles} for row in inst.stock}
    boxes: list[Box] = []
    unpacked: dict[tuple[str, int], int] = {}
    pairs = sorted({(p.warehouse_id, p.shelter_id) for p in picks})
    for pair in pairs:
        supply = inst.supply[pair]
        pieces = [(p.row, p.request_id, p.line_no) for p in picks if (p.warehouse_id, p.shelter_id) == pair for _ in range(p.qty)]
        pieces.sort(key=lambda x: (-x[0].piece_weight_kg, x[1], x[2], x[0].type or ""))
        open_boxes: list[_Open] = []
        for piece in pieces:
            kg = piece[0].piece_weight_kg
            box = next((b for b in open_boxes if not b.single and b.kg + kg <= supply.median_kg + EPS), None)
            if box:
                box.kg += kg
                box.pieces.append(piece)
            elif len(open_boxes) < supply.count and kg <= supply.max_kg + EPS:
                open_boxes.append(_Open(kg, kg > supply.median_kg + EPS, [piece]))
            else:
                key = (piece[1], piece[2])
                unpacked[key] = unpacked.get(key, 0) + 1
        for ob in open_boxes:
            boxes.append(Box(pair[0], pair[1], _to_bundles(ob, left)))
    return PackResult(boxes, unpacked)


def _to_bundles(box: _Open, left: dict) -> list[OrderLine]:
    """Merged rows back to Bundle IDs, taking the bundles with the most Available pieces first (FR-7.1)."""
    counts: dict[tuple, int] = {}
    rows: dict[tuple, StockRow] = {}
    for row, request_id, line_no in box.pieces:
        k = (row.key, request_id, line_no)
        counts[k] = counts.get(k, 0) + 1
        rows[k] = row
    lines: list[OrderLine] = []
    for k, qty in counts.items():
        row = rows[k]
        weights = {b.bundle_id: b.piece_weight_kg for b in row.bundles}
        while qty:
            bundle_id = min(left[row.key], key=lambda b: (-left[row.key][b], b))
            # Out of stock only happens with bad picks; keep them visible so the full check rejects the run.
            n = min(qty, left[row.key][bundle_id]) if left[row.key][bundle_id] > 0 else qty
            left[row.key][bundle_id] -= n
            qty -= n
            lines.append(OrderLine(bundle_id=bundle_id, request_id=k[1], line_no=k[2], qty=n, piece_weight_kg=weights[bundle_id]))
    return lines
