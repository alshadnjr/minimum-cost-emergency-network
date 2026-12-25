import random
from itertools import combinations

import pandas as pd
import pytest

from src.mst_network import (
    build_complete_edges,
    haversine_km,
    kruskal_mst,
    prim_mst,
)
from src.validation import validate_mst


def make_nodes(coords):
    return pd.DataFrame(
        {
            "facility_id": [f"n{i}" for i in range(len(coords))],
            "facility_name": [f"Facility {i}" for i in range(len(coords))],
            "facility_type": ["hospital"] * len(coords),
            "latitude": [c[0] for c in coords],
            "longitude": [c[1] for c in coords],
        }
    )


def brute_force_min_total(nodes, edges):
    """Independent reference: try every (V-1)-edge subset, keep spanning trees."""
    ids = nodes.facility_id.tolist()
    rows = list(edges.itertuples(index=False))
    best = None
    for subset in combinations(rows, len(ids) - 1):
        parent = {x: x for x in ids}

        def find(x):
            while parent[x] != x:
                x = parent[x]
            return x

        ok = True
        for e in subset:
            a, b = find(e.u), find(e.v)
            if a == b:
                ok = False
                break
            parent[b] = a
        if ok:
            total = sum(e.weight_km for e in subset)
            if best is None or total < best:
                best = total
    return best


# ---------- Haversine ----------

def test_haversine_same_point_is_zero():
    assert haversine_km(12.97, 77.59, 12.97, 77.59) == 0.0


def test_haversine_is_symmetric():
    a = haversine_km(12.97, 77.59, 13.05, 77.65)
    b = haversine_km(13.05, 77.65, 12.97, 77.59)
    assert a == pytest.approx(b)


def test_haversine_one_degree_latitude():
    # 1 degree of latitude is about 111.195 km on a sphere of radius 6371.0088 km
    assert haversine_km(0, 0, 1, 0) == pytest.approx(111.195, rel=1e-3)


# ---------- MST algorithms ----------

SMALL = [(12.90, 77.50), (12.95, 77.60), (13.00, 77.55), (13.05, 77.70)]


def test_small_graph_matches_brute_force():
    nodes = make_nodes(SMALL)
    edges = build_complete_edges(nodes)
    _, pt = prim_mst(nodes, edges)
    _, kt = kruskal_mst(nodes, edges)
    ref = brute_force_min_total(nodes, edges)
    assert pt == pytest.approx(ref)
    assert kt == pytest.approx(ref)


@pytest.mark.parametrize("seed", range(5))
def test_random_graphs_prim_kruskal_brute_force_agree(seed):
    rnd = random.Random(seed)
    coords = [
        (12.85 + rnd.random() * 0.3, 77.45 + rnd.random() * 0.3) for _ in range(6)
    ]
    nodes = make_nodes(coords)
    edges = build_complete_edges(nodes)
    _, pt = prim_mst(nodes, edges)
    _, kt = kruskal_mst(nodes, edges)
    ref = brute_force_min_total(nodes, edges)
    assert pt == pytest.approx(ref)
    assert kt == pytest.approx(ref)


def test_duplicate_coordinates_zero_weight_edge():
    nodes = make_nodes([(12.9, 77.5), (12.9, 77.5), (13.0, 77.6)])
    edges = build_complete_edges(nodes)
    assert (edges.weight_km == 0).any()
    p, pt = prim_mst(nodes, edges)
    k, kt = kruskal_mst(nodes, edges)
    assert len(p) == len(k) == 2
    assert pt == pytest.approx(kt)
    assert pt == pytest.approx(brute_force_min_total(nodes, edges))


def test_disconnected_graph_raises():
    nodes = make_nodes(SMALL)
    edges = build_complete_edges(nodes)
    # keep only edges among n0, n1, n2 so n3 is isolated
    partial = edges[(edges.u != "n3") & (edges.v != "n3")]
    with pytest.raises(ValueError):
        prim_mst(nodes, partial)
    with pytest.raises(ValueError):
        kruskal_mst(nodes, partial)


# ---------- Validation module ----------

def test_validation_passes_on_correct_msts():
    nodes = make_nodes(SMALL)
    edges = build_complete_edges(nodes)
    p, _ = prim_mst(nodes, edges)
    k, _ = kruskal_mst(nodes, edges)
    assert all(validate_mst(nodes, p).values())
    assert all(validate_mst(nodes, k).values())


def test_validation_detects_cycle_and_bad_edge_count():
    nodes = make_nodes(SMALL)
    edges = build_complete_edges(nodes)
    # Build a 3-edge subgraph with a real triangle cycle (n0-n1-n2-n0) and isolated n3.
    cyc_edges = edges[
        ((edges.u == "n0") & (edges.v == "n1"))
        | ((edges.u == "n1") & (edges.v == "n2"))
        | ((edges.u == "n0") & (edges.v == "n2"))
    ].copy()
    assert len(cyc_edges) == len(nodes) - 1
    result = validate_mst(nodes, cyc_edges)
    assert result["edge_count_is_V_minus_1"] is True
    assert result["acyclic"] is False
    assert result["connected_and_spans_all_facilities"] is False
    assert not all(result.values())


def test_validation_detects_unknown_facility_id():
    nodes = make_nodes(SMALL)
    edges = build_complete_edges(nodes)
    p, _ = prim_mst(nodes, edges)
    bad = p.copy()
    bad.loc[0, "u"] = "does_not_exist"
    assert not validate_mst(nodes, bad)["endpoints_are_valid_facility_ids"]


def test_validation_detects_wrong_weight():
    nodes = make_nodes(SMALL)
    edges = build_complete_edges(nodes)
    p, _ = prim_mst(nodes, edges)
    bad = p.copy()
    bad.loc[0, "weight_km"] = bad.loc[0, "weight_km"] + 5.0
    assert not validate_mst(nodes, bad)["stored_weights_match_haversine"]
