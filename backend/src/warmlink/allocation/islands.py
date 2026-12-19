"""Island builder (FR-7.0a, plan §2.1b). Plain code that runs before any Agent-1 instance.

A shelter and a warehouse are linked when the warehouse holds stock for one of the shelter's open lines and the pair
is usable (volunteer supply, someone can carry a piece). Goods can't cross between connected components, so those
splits lose nothing. Only an island over the size limit is cut further, with Louvain community detection, and the
pairs that cut removes are reported for the run record.
"""

from dataclasses import dataclass, field

import networkx as nx

from warmlink.allocation.inputs import Instance, Pair, usable

LOUVAIN_SEED = 7  # fixed, so the same data always splits the same way


@dataclass(frozen=True)
class Island:
    shelters: frozenset[str]
    warehouses: frozenset[str]


@dataclass
class IslandPlan:
    islands: list[Island]
    left_out: list[str]  # shelters with open lines but no usable pair this run
    cut_pairs: list[Pair] = field(default_factory=list)  # lost to a Louvain split; logged on the run


def _graph(inst: Instance) -> nx.Graph:
    g = nx.Graph()
    lines_by_shelter: dict[str, set] = {}
    for line in inst.lines:
        lines_by_shelter.setdefault(line.shelter_id, set()).add(line.item)
    for row in inst.stock:
        for s, items in lines_by_shelter.items():
            if row.item in items and usable(inst, (row.warehouse_id, s), row):
                g.add_edge(("W", row.warehouse_id), ("S", s))
    return g


def _shelters(nodes) -> int:
    return sum(1 for kind, _ in nodes if kind == "S")


def _split(g: nx.Graph, nodes: set, max_shelters: int) -> list[set]:
    if _shelters(nodes) <= max_shelters:
        return [nodes]
    parts = nx.community.louvain_communities(g.subgraph(nodes), seed=LOUVAIN_SEED)
    if len(parts) == 1:
        # Louvain found no community structure; cut by shelter ID so the instance still fits.
        ordered = sorted(nodes, key=lambda n: (n[0] != "S", n[1]))
        shelters = [n for n in ordered if n[0] == "S"]
        parts = [set(shelters[i : i + max_shelters]) for i in range(0, len(shelters), max_shelters)]
        parts[0] |= {n for n in nodes if n[0] == "W"}
    return [piece for part in parts for piece in _split(g, set(part), max_shelters)]


def build_islands(inst: Instance, max_shelters: int) -> IslandPlan:
    g = _graph(inst)
    islands, cut = [], []
    for component in nx.connected_components(g):
        parts = _split(g, set(component), max_shelters)
        where = {n: i for i, part in enumerate(parts) for n in part}
        for a, b in g.subgraph(component).edges:
            w, s = (a, b) if a[0] == "W" else (b, a)
            if where[w] != where[s]:
                cut.append((w[1], s[1]))
        for part in parts:
            shelters = frozenset(n for kind, n in part if kind == "S")
            warehouses = frozenset(n for kind, n in part if kind == "W")
            # A piece without both sides can't allocate anything; its shelters fall into left_out below.
            if shelters and warehouses:
                islands.append(Island(shelters, warehouses))
    linked = {s for i in islands for s in i.shelters}
    left_out = sorted({line.shelter_id for line in inst.lines} - linked)
    islands.sort(key=lambda i: min(i.shelters))
    return IslandPlan(islands, left_out, sorted(cut))


def batch(islands: list[Island], max_shelters: int) -> list[list[Island]]:
    """Small islands share one Agent-1 instance, first-fit-decreasing up to the same shelter limit."""
    bins: list[list[Island]] = []
    for island in sorted(islands, key=lambda i: (-len(i.shelters), min(i.shelters))):
        for b in bins:
            if sum(len(i.shelters) for i in b) + len(island.shelters) <= max_shelters:
                b.append(island)
                break
        else:
            bins.append([island])
    return bins
