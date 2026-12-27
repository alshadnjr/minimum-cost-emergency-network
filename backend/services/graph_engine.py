"""
Graph engine for the API: whole-number weights, step traces for the simulator,
spanning-forest results, optimality checks, and the time/distance compromise sweep.

The algorithms themselves live in `src/mst_core.py`.
"""
import math
from typing import Any, Dict, List, Optional, Tuple

from src.mst_core import (
    DisjointSetUnion,
    PrimState,
    haversine_km,
    iter_edges,
    kruskal_steps,
    prim_steps,
)


def round_half_up(val: float) -> int:
    """Deterministic round half up to nearest integer."""
    return int(math.floor(val + 0.5))


def haversine_integer_mm(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    """Compute Haversine distance as integer millimetres."""
    d_km = haversine_km(lat1, lon1, lat2, lon2)
    return round_half_up(d_km * 1_000_000.0)


def canonical_edge_endpoints(u: Any, v: Any) -> Tuple[Any, Any]:
    """Return endpoints ordered as (min(u, v), max(u, v))."""
    u_str, v_str = str(u), str(v)
    return (u, v) if u_str <= v_str else (v, u)


def make_edge_key(weight: int, u: Any, v: Any) -> Tuple[int, Any, Any]:
    """Strict total edge ordering key: (weight, min(u, v), max(u, v))."""
    c_u, c_v = canonical_edge_endpoints(u, v)
    return (int(weight), str(c_u), str(c_v))


class _Trace:
    """Records algorithm steps in the simulator's event format. Does nothing when disabled."""

    def __init__(self, algorithm: str, enabled: bool, expected_edges: int, max_rejections: Optional[int]):
        self.algorithm = algorithm
        self.events: Optional[List[Dict[str, Any]]] = [] if enabled else None
        self.expected_edges = expected_edges
        self.max_rejections = max_rejections
        self.rejections = 0

    def add(self, event_type: str, action: str, u: Any, v: Any, total: int, accepted_count: int, **extra: Any) -> None:
        if self.events is None:
            return
        if event_type == "EDGE_REJECTED":
            self.rejections += 1
            if self.max_rejections is not None and self.rejections > self.max_rejections:
                return
        self.events.append({
            "sequence_number": len(self.events) + 1,
            "algorithm": self.algorithm,
            "event_type": event_type,
            "action": action,
            "u": u,
            "v": v,
            "source_vertex_id": u,
            "target_vertex_id": v,
            "edge_id": None,
            "edge_weight": 0,
            "accepted": event_type != "EDGE_REJECTED",
            "running_total": total,
            "current_tree_weight": total,
            "accepted_edge_count": accepted_count,
            "total_required_edges": self.expected_edges,
            "remaining_edge_count": max(0, self.expected_edges - accepted_count),
            **extra,
        })


def _edge_fields(edge: Any, u: Any, v: Any) -> Dict[str, Any]:
    return {
        "edge_id": f"{u}_{v}",
        "weight": edge.weight,
        "edge_weight": edge.weight,
        "edge_key": (edge.weight, edge.low, edge.high),
    }


def _result(
    algorithm: str, tree: List[Dict[str, Any]], total: int, vertices: List[Any],
    components: Dict[Any, List[Any]], trace: _Trace, **extra: Any
) -> Dict[str, Any]:
    return {
        "algorithm": algorithm,
        "mst_edges": tree,
        "edges": tree,
        "edge_count": len(tree),
        "expected_edge_count": max(0, len(vertices) - len(components)),
        "total_integer_weight": total,
        "is_connected": len(components) <= 1,
        "num_components": len(components),
        "components": components,
        "trace": trace.events,
        **extra,
    }


def _tree_name(components: Dict[Any, List[Any]]) -> str:
    return "Minimum Spanning Tree (MST)" if len(components) <= 1 else "Minimum Spanning Forest (MSF)"


def _load_edges(edges: List[Dict[str, Any]], weight_key: str) -> list:
    return list(iter_edges((int(e[weight_key]), e["u"], e["v"], e) for e in edges))


def kruskal_mst(
    vertices: List[Any],
    edges: List[Dict[str, Any]],
    weight_key: str = "weight",
    track_trace: bool = False,
    max_rejections: Optional[int] = None
) -> Dict[str, Any]:
    """
    Kruskal's algorithm. Returns a minimum spanning tree, or a forest if the graph is disconnected.
    With track_trace=True, also returns the step events used by the simulator.
    """
    dsu = DisjointSetUnion(vertices)
    trace = _Trace("kruskal", track_trace, max(0, len(vertices) - 1), max_rejections)
    tree: List[Dict[str, Any]] = []
    total = 0

    def telemetry() -> Dict[str, Any]:
        return {
            "component_count": dsu.num_components,
            "dsu_find_ops": dsu.find_ops,
            "dsu_union_ops": dsu.union_ops,
        }

    trace.add(
        "START", "START", None, None, 0, 0, **telemetry(),
        reason=f"Kruskal's algorithm initialized. {len(edges)} candidate links sorted; "
               f"{dsu.num_components} initial disjoint singleton components.")

    for step in kruskal_steps(sorted(_load_edges(edges, weight_key)), dsu):
        edge, root_u, root_v = step.edge, step.root_u, step.root_v
        if step.accepted:
            tree.append(edge.data)
            total += edge.weight
        if not track_trace:
            continue
        shared = {
            **_edge_fields(edge, edge.u, edge.v),
            **telemetry(),
            "rank": step.rank,
            "comp_u": str(root_u),
            "comp_v": str(root_v),
            "component_u": str(root_u),
            "component_v": str(root_v),
            "dsu_components_remaining": dsu.num_components,
        }
        if step.accepted:
            trace.add(
                "EDGE_ACCEPTED", "ACCEPT", edge.u, edge.v, total, len(tree), **shared, step=len(tree),
                reason=f"Rank #{step.rank}: Minimum available link connecting disjoint components "
                       f"({root_u} ≠ {root_v}). DSU successfully merged components.")
        else:
            trace.add(
                "EDGE_REJECTED", "REJECT", edge.u, edge.v, total, len(tree), **shared, comp=str(root_u),
                reason=f"Rank #{step.rank}: Cycle chord detected. Both endpoints already connected "
                       f"in component {root_u}. Edge rejected.")

    components = dsu.get_components()
    trace.expected_edges = len(tree)
    trace.add(
        "COMPLETED", "COMPLETED", None, None, total, len(tree), **telemetry(),
        dsu_components_remaining=len(components),
        reason=f"Kruskal's algorithm completed. Generated {_tree_name(components)} with {len(tree)} edges "
               f"across {len(components)} component(s).")
    return _result(
        "kruskal", tree, total, vertices, components, trace,
        dsu_ops={"find": dsu.find_ops, "union": dsu.union_ops})


def prim_mst(
    vertices: List[Any],
    edges: List[Dict[str, Any]],
    weight_key: str = "weight",
    start_vertex: Optional[Any] = None,
    track_trace: bool = False,
    max_rejections: Optional[int] = None
) -> Dict[str, Any]:
    """
    Prim's algorithm, grown from start_vertex (or the first vertex by name if not given).
    If the graph is disconnected, the result is a forest covering every component.
    With track_trace=True, also returns the step events used by the simulator.
    """
    if start_vertex not in vertices:
        start_vertex = min(vertices, key=str, default=None)
    state = PrimState()
    trace = _Trace("prim", track_trace, max(0, len(vertices) - 1), max_rejections)
    tree: List[Dict[str, Any]] = []
    total = 0

    def telemetry(visited: int, heap_size: int) -> Dict[str, Any]:
        return {
            "visited_vertex_count": visited,
            "cut_visited_count": visited,
            "heap_size": heap_size,
            "heap_ops": state.heap_ops,
        }

    if vertices:
        trace.add(
            "START", "START", start_vertex, start_vertex, 0, 0, **telemetry(1, 0),
            reason=f"Prim's algorithm initialized with deterministic root vertex '{start_vertex}'.")

    # A trace also shows the leftover queue entries being discarded after the tree is complete
    steps = prim_steps(
        vertices, _load_edges(edges, weight_key), state, start_vertex, stop_when_complete=not track_trace)
    for step in steps:
        edge, s, t = step.edge, step.source, step.target
        if step.accepted:
            tree.append(edge.data)
            total += edge.weight
        if not track_trace:
            continue
        shared = {**_edge_fields(edge, s, t), **telemetry(len(state.visited), step.heap_size)}
        if step.accepted:
            trace.add(
                "EDGE_ACCEPTED", "ACCEPT", s, t, total, len(tree), **shared, step=len(tree),
                reason=f"Step #{len(tree)}: Minimal crossing edge ({edge.weight}) from tree cut to unvisited "
                       f"vertex '{t}'. Edge accepted and '{t}' added to tree.")
        else:
            trace.add(
                "EDGE_REJECTED", "SKIP", s, t, total, len(tree), **shared,
                reason=f"Destination vertex '{t}' is already part of the visited tree cut. Candidate link "
                       f"({s} ⟷ {t}) skipped as a stale priority-queue entry.")

    components = {f"component_{i}": members for i, members in enumerate(state.components, start=1)}
    if vertices:
        trace.expected_edges = len(tree)
        trace.add(
            "COMPLETED", "COMPLETED", None, None, total, len(tree), **telemetry(len(state.visited), 0),
            reason=f"Prim's algorithm completed. Generated {_tree_name(components)} spanning "
                   f"{len(state.visited)} facilities across {len(components)} component(s).")
    return _result("prim", tree, total, vertices, components, trace, heap_ops=state.heap_ops)


class LCABinaryLiftingOracle:
    """
    Independent LCA Binary Lifting Oracle.
    Preprocesses spanning tree in O(V log V) to answer max-edge queries along
    any tree path in O(log V) time, strictly using (weight, min(u, v), max(u, v)) keys.
    """
    def __init__(self, vertices: List[Any], tree_edges: List[Dict[str, Any]], weight_key: str = "weight"):
        self.vertices = sorted(vertices, key=lambda x: str(x))
        self.n = len(self.vertices)
        self.v_to_idx = {v: i for i, v in enumerate(self.vertices)}
        self.weight_key = weight_key

        self.adj = [[] for _ in range(self.n)]
        for e in tree_edges:
            u_idx = self.v_to_idx.get(e["u"])
            v_idx = self.v_to_idx.get(e["v"])
            if u_idx is not None and v_idx is not None:
                w = int(e[weight_key])
                key = make_edge_key(w, e["u"], e["v"])
                self.adj[u_idx].append((v_idx, key))
                self.adj[v_idx].append((u_idx, key))

        # Max depth
        self.max_log = max(1, math.ceil(math.log2(max(2, self.n))) + 1)
        self.up = [[-1] * self.max_log for _ in range(self.n)]
        self.max_key = [[(-1, "", "")] * self.max_log for _ in range(self.n)]
        self.depth = [-1] * self.n

        # Preprocess each tree component (forest), parents before children. A loop rather than
        # recursion, because a long chain of facilities would exceed Python's recursion limit.
        for root in range(self.n):
            if self.depth[root] != -1:
                continue
            stack = [(root, -1, 0, (-1, "", ""))]
            while stack:
                node, parent, depth, key_to_parent = stack.pop()
                self._visit(node, parent, depth, key_to_parent)
                stack.extend((child, node, depth + 1, key) for child, key in self.adj[node] if child != parent)

    def _visit(self, u: int, p: int, d: int, edge_key_to_p: Tuple[int, Any, Any]):
        self.depth[u] = d
        self.up[u][0] = p
        self.max_key[u][0] = edge_key_to_p

        for j in range(1, self.max_log):
            anc = self.up[u][j - 1]
            if anc != -1:
                self.up[u][j] = self.up[anc][j - 1]
                self.max_key[u][j] = max(self.max_key[u][j - 1], self.max_key[anc][j - 1])
            else:
                self.up[u][j] = -1
                self.max_key[u][j] = self.max_key[u][j - 1]

    def query_max_key_on_path(self, u_val: Any, v_val: Any) -> Tuple[bool, Tuple[int, Any, Any]]:
        """Return (path_exists, max_edge_key) on tree path between u and v."""
        u = self.v_to_idx.get(u_val)
        v = self.v_to_idx.get(v_val)
        if u is None or v is None:
            return False, (-1, "", "")

        # Check if in same component
        root_u = u
        for j in range(self.max_log - 1, -1, -1):
            if self.up[root_u][j] != -1:
                root_u = self.up[root_u][j]

        root_v = v
        for j in range(self.max_log - 1, -1, -1):
            if self.up[root_v][j] != -1:
                root_v = self.up[root_v][j]

        if root_u != root_v:
            return False, (-1, "", "")

        if self.depth[u] < self.depth[v]:
            u, v = v, u

        res_key = (-1, "", "")
        diff = self.depth[u] - self.depth[v]
        for j in range(self.max_log):
            if (diff >> j) & 1:
                res_key = max(res_key, self.max_key[u][j])
                u = self.up[u][j]

        if u == v:
            return True, res_key

        for j in range(self.max_log - 1, -1, -1):
            if self.up[u][j] != self.up[v][j]:
                res_key = max(res_key, self.max_key[u][j], self.max_key[v][j])
                u = self.up[u][j]
                v = self.up[v][j]

        res_key = max(res_key, self.max_key[u][0], self.max_key[v][0])
        return True, res_key

    def verify_cycle_property(self, candidate_edges: List[Dict[str, Any]], tree_edges: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Verify cycle property on all non-tree chords."""
        tree_set = {canonical_edge_endpoints(e["u"], e["v"]) for e in tree_edges}
        violations = []
        chords_tested = 0

        for e in candidate_edges:
            pair = canonical_edge_endpoints(e["u"], e["v"])
            if pair in tree_set:
                continue

            chords_tested += 1
            w = int(e[self.weight_key])
            chord_key = make_edge_key(w, e["u"], e["v"])
            has_path, max_tree_key = self.query_max_key_on_path(e["u"], e["v"])

            if has_path:
                # Cycle property requirement: chord_key >= max_tree_key
                if chord_key < max_tree_key:
                    violations.append({
                        "chord": pair,
                        "chord_key": chord_key,
                        "max_tree_key": max_tree_key,
                        "discrepancy": max_tree_key[0] - chord_key[0]
                    })

        max_viol = max((v["discrepancy"] for v in violations), default=0)
        return {
            "chords_tested": chords_tested,
            "violations_count": len(violations),
            "max_violation": max_viol,
            "is_optimal": len(violations) == 0,
            "violations": violations
        }


def validate_mst_structural(vertices: List[Any], tree_edges: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate structural tree invariants: coverage, edge count, acyclicity, connectivity."""
    dsu = DisjointSetUnion(vertices)
    has_cycle = False
    
    for e in tree_edges:
        u, v = e["u"], e["v"]
        if not dsu.union(u, v):
            has_cycle = True

    components = dsu.get_components()
    num_components = len(components)
    expected_forest_edges = max(0, len(vertices) - num_components)
    
    # A graph is connected iff num_components <= 1
    is_connected = (num_components <= 1)
    # A valid spanning forest is acyclic and contains exactly |V| - c edges
    is_valid_forest = (not has_cycle) and (len(tree_edges) == expected_forest_edges)
    # A valid spanning tree MUST be connected and have exactly |V| - 1 edges
    is_valid_tree = is_valid_forest and is_connected and (len(vertices) <= 1 or len(tree_edges) == len(vertices) - 1)

    return {
        "is_valid_tree": is_valid_tree,
        "is_valid_forest": is_valid_forest,
        "is_connected": is_connected,
        "vertex_count": len(vertices),
        "edge_count": len(tree_edges),
        "expected_edge_count": expected_forest_edges,
        "has_cycle": has_cycle,
        "num_components": num_components,
        "components": components
    }


def compute_compromise_tradeoff_sweep(
    vertices: List[Any],
    candidate_edges: List[Dict[str, Any]],
    time_weight_key: str = "duration_ds",
    dist_weight_key: str = "distance_dm"
) -> Dict[str, Any]:
    """
    Compromise Multi-Objective Optimization Mode.
    1. Computes T* = time-optimal MST total
    2. Computes D* = distance-optimal MST total
    3. For k in 0..10:
       N_e = k * S_T(e) * D* + (10 - k) * S_D(e) * T*
       Runs Kruskal with exact integer arithmetic
       Calculates Regrets: R_T = (T_tree / T*) - 1, R_D = (D_tree / D*) - 1
    """
    # 1. Pure Time MST
    res_time = kruskal_mst(vertices, candidate_edges, weight_key=time_weight_key)
    t_star = res_time["total_integer_weight"]

    # 2. Pure Distance MST
    res_dist = kruskal_mst(vertices, candidate_edges, weight_key=dist_weight_key)
    d_star = res_dist["total_integer_weight"]

    if t_star <= 0 or d_star <= 0:
        return {
            "status": "UNAVAILABLE",
            "reason": f"Reference optimum totals non-positive: T*={t_star}, D*={d_star}",
            "t_star": t_star,
            "d_star": d_star,
            "tradeoff_points": []
        }

    points = []
    # Test if pure objective trees coincide
    time_edge_set = {canonical_edge_endpoints(e["u"], e["v"]) for e in res_time["mst_edges"]}
    dist_edge_set = {canonical_edge_endpoints(e["u"], e["v"]) for e in res_dist["mst_edges"]}
    coincide = (time_edge_set == dist_edge_set)

    for k in range(11):
        lambda_val = k / 10.0
        # Compute exact integer composite weight
        compromise_edges = []
        for e in candidate_edges:
            s_t = int(e[time_weight_key])
            s_d = int(e[dist_weight_key])
            n_e = k * s_t * d_star + (10 - k) * s_d * t_star
            e_copy = dict(e)
            e_copy["compromise_weight"] = n_e
            compromise_edges.append(e_copy)

        res_comp = kruskal_mst(vertices, compromise_edges, weight_key="compromise_weight")
        
        # Calculate actual time and distance sum of this compromise tree
        tree_t = sum(int(e[time_weight_key]) for e in res_comp["mst_edges"])
        tree_d = sum(int(e[dist_weight_key]) for e in res_comp["mst_edges"])

        regret_t_pct = ((tree_t / t_star) - 1.0) * 100.0
        regret_d_pct = ((tree_d / d_star) - 1.0) * 100.0

        points.append({
            "k": k,
            "lambda": lambda_val,
            "tree_time_ds": tree_t,
            "tree_time_min": round(tree_t / 1200.0, 2),
            "tree_dist_dm": tree_d,
            "tree_dist_km": round(tree_d / 20000.0, 2),
            "regret_time_pct": round(max(0.0, regret_t_pct), 2),
            "regret_dist_pct": round(max(0.0, regret_d_pct), 2),
            "edge_count": len(res_comp["mst_edges"]),
            "edges": res_comp["mst_edges"]
        })

    return {
        "status": "COMPUTED",
        "t_star_ds": t_star,
        "t_star_min": round(t_star / 1200.0, 2),
        "d_star_dm": d_star,
        "d_star_km": round(d_star / 20000.0, 2),
        "pure_objectives_coincide": coincide,
        "tradeoff_points": points
    }

