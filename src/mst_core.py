"""Prim's and Kruskal's algorithms, written once and shared by every caller.

`src/mst_network.py` (dashboard and analysis, tables in km) and
`backend/services/graph_engine.py` (API, whole-number weights and step traces) both
run these generators and only shape the results.

Edges are ordered by (weight, smaller endpoint, larger endpoint). With that strict order
a graph has exactly one minimum spanning tree, so both algorithms return the same tree
even when weights are equal.

Standard library only, because the API image does not install pandas.
"""
import heapq
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

EARTH_KM = 6371.0088


class Edge(NamedTuple):
    """Sorts by weight, then endpoints. `index` settles exact duplicates before `u` is compared."""
    weight: float
    low: str
    high: str
    index: int
    u: Any
    v: Any
    data: Any


class KruskalStep(NamedTuple):
    accepted: bool
    rank: int
    edge: Edge
    root_u: Any
    root_v: Any


class PrimStep(NamedTuple):
    accepted: bool
    source: Any
    target: Any
    edge: Edge
    heap_size: int


@dataclass
class PrimState:
    """Progress of a run. `components` lists the vertices of each tree in visiting order."""
    visited: set = field(default_factory=set)
    components: List[List[Any]] = field(default_factory=list)
    heap_ops: int = 0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance over the Earth's surface in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    if a != a:
        raise ValueError(f"Coordinates must be numbers: ({lat1}, {lon1}) to ({lat2}, {lon2})")
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))


class DisjointSetUnion:
    """Tracks which vertices are connected, with union by rank and path compression."""

    def __init__(self, elements: Iterable[Any]):
        self.parent = {x: x for x in elements}
        self.rank = dict.fromkeys(self.parent, 0)
        self.num_components = len(self.parent)
        self.find_ops = 0
        self.union_ops = 0

    def find(self, x: Any) -> Any:
        self.find_ops += 1
        parent = self.parent
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    def union(self, x: Any, y: Any) -> bool:
        """Join two groups. Returns False if they were already joined."""
        self.union_ops += 1
        root_x, root_y = self.find(x), self.find(y)
        if root_x == root_y:
            return False
        if self.rank[root_x] < self.rank[root_y]:
            root_x, root_y = root_y, root_x
        self.parent[root_y] = root_x
        if self.rank[root_x] == self.rank[root_y]:
            self.rank[root_x] += 1
        self.num_components -= 1
        return True

    def connected(self, x: Any, y: Any) -> bool:
        return self.find(x) == self.find(y)

    def get_components(self) -> Dict[Any, List[Any]]:
        groups: Dict[Any, List[Any]] = {}
        for x in self.parent:
            groups.setdefault(self.find(x), []).append(x)
        return groups


def iter_edges(rows: Iterable[Tuple[float, Any, Any, Any]]) -> Iterator[Edge]:
    """Turn (weight, u, v, data) rows into edges, one at a time."""
    for index, (weight, u, v, data) in enumerate(rows):
        if weight != weight:
            raise ValueError(f"Edge {u} - {v} has no valid weight")
        low, high = str(u), str(v)
        if low > high:
            low, high = high, low
        yield Edge(weight, low, high, index, u, v, data)


def kruskal_steps(
    sorted_edges: Iterable[Edge], dsu: DisjointSetUnion, stop_when_complete: bool = True
) -> Iterator[KruskalStep]:
    """Take edges from lightest to heaviest, rejecting any that would close a cycle.

    Edges must arrive in order. They are read one at a time, so a caller with a large table
    can sort it first and never build the edges that are not needed.
    """
    for rank, edge in enumerate(sorted_edges, start=1):
        root_u, root_v = dsu.find(edge.u), dsu.find(edge.v)
        accepted = root_u != root_v
        if accepted:
            dsu.union(edge.u, edge.v)
        yield KruskalStep(accepted, rank, edge, root_u, root_v)
        if accepted and stop_when_complete and dsu.num_components == 1:
            return


def prim_steps(
    vertices: List[Any],
    edges: Iterable[Edge],
    state: PrimState,
    start: Optional[Any] = None,
    stop_when_complete: bool = True,
) -> Iterator[PrimStep]:
    """Grow a tree from `start`, always adding the lightest edge that leaves it.

    If some vertices cannot be reached, a new tree is started for them.
    """
    links: Dict[Any, List[Edge]] = {v: [] for v in vertices}
    for edge in edges:
        links[edge.u].append(edge)
        links[edge.v].append(edge)

    visited = state.visited
    roots = sorted(links, key=str)
    if start is not None:
        roots.insert(0, start)

    for root in roots:
        if root in visited:
            continue
        members = [root]
        state.components.append(members)
        visited.add(root)
        heap: List[Tuple[Edge, Any, Any]] = []
        newest = root
        while True:
            for edge in links[newest]:
                target = edge.v if edge.u == newest else edge.u
                if target not in visited:
                    heapq.heappush(heap, (edge, newest, target))
                    state.heap_ops += 1
            newest = None
            while heap and newest is None:
                edge, source, target = heapq.heappop(heap)
                state.heap_ops += 1
                accepted = target not in visited
                if accepted:
                    visited.add(target)
                    members.append(target)
                    newest = target
                yield PrimStep(accepted, source, target, edge, len(heap))
            if newest is None or (stop_when_complete and len(visited) == len(links)):
                break
