"""
Adversarial and Edge-Case Test Suite for DMGT MST Emergency Network
Verifies that all 15 required adversarial cases fail safely or handle boundary states correctly:
1. Empty graph
2. Single vertex
3. Two vertices
4. Duplicate coordinates
5. Equal edge weights
6. Disconnected graph
7. Isolated facility
8. Missing forward route
9. Missing reverse route
10. Missing both routes
11. Invalid coordinates
12. Corrupted spanning tree rejection
13. Incomplete routing matrix
14. Duplicate facility identifiers
15. Zero or invalid compromise references
"""
import pytest

from backend.services import routing_service as rs
from backend.services.graph_engine import (
    kruskal_mst, prim_mst, LCABinaryLiftingOracle,
    validate_mst_structural, compute_compromise_tradeoff_sweep,
    haversine_km, round_half_up
)
from src.mst_network import load_facilities


def test_adv_1_empty_graph():
    """Empty graph: |V| = 0, |E| = 0. Must return 0 edges, not raise unhandled exception."""
    res_k = kruskal_mst([], [])
    assert res_k["edge_count"] == 0
    assert res_k["total_integer_weight"] == 0
    assert res_k["num_components"] == 0

    res_p = prim_mst([], [], start_vertex=None)
    assert res_p["edge_count"] == 0
    assert res_p["total_integer_weight"] == 0


def test_adv_2_single_vertex():
    """Single vertex graph: |V| = 1, |E| = 0. Must return 0 edges, 1 component."""
    res_k = kruskal_mst(["A"], [])
    assert res_k["edge_count"] == 0
    assert res_k["total_integer_weight"] == 0
    assert res_k["num_components"] == 1

    res_p = prim_mst(["A"], [], start_vertex="A")
    assert res_p["edge_count"] == 0
    assert res_p["total_integer_weight"] == 0
    assert res_p["num_components"] == 1


def test_adv_3_two_vertices():
    """Two vertices with single edge: |V| = 2, |E| = 1. Must select exactly 1 edge."""
    edges = [{"u": "A", "v": "B", "weight": 500}]
    res_k = kruskal_mst(["A", "B"], edges)
    assert res_k["edge_count"] == 1
    assert res_k["total_integer_weight"] == 500

    res_p = prim_mst(["A", "B"], edges, start_vertex="A")
    assert res_p["edge_count"] == 1
    assert res_p["total_integer_weight"] == 500


def test_adv_4_duplicate_coordinates():
    """Duplicate coordinates: Haversine distance is 0. Edge weight is 0."""
    d = haversine_km(12.9716, 77.5946, 12.9716, 77.5946)
    assert d == 0.0
    w = round_half_up(d * 1e6)
    assert w == 0

    edges = [{"u": "A", "v": "B", "weight": 0}]
    res_k = kruskal_mst(["A", "B"], edges)
    assert res_k["edge_count"] == 1
    assert res_k["total_integer_weight"] == 0


def test_adv_5_equal_edge_weights():
    """Equal edge weights: strict tie-breaker (weight, min(u,v), max(u,v)) must produce identical edge sets."""
    vertices = ["A", "B", "C"]
    edges = [
        {"u": "A", "v": "B", "weight": 100},
        {"u": "B", "v": "C", "weight": 100},
        {"u": "A", "v": "C", "weight": 100},
    ]
    res_k = kruskal_mst(vertices, edges)
    res_p = prim_mst(vertices, edges, start_vertex="A")

    assert res_k["total_integer_weight"] == 200
    assert res_p["total_integer_weight"] == 200
    k_set = { (min(e["u"], e["v"]), max(e["u"], e["v"])) for e in res_k["mst_edges"] }
    p_set = { (min(e["u"], e["v"]), max(e["u"], e["v"])) for e in res_p["mst_edges"] }
    assert k_set == p_set


def test_adv_6_disconnected_graph():
    """Disconnected graph: 2 components, |V| = 4, |E_T| = |V| - c = 4 - 2 = 2 edges."""
    vertices = ["A", "B", "C", "D"]
    edges = [
        {"u": "A", "v": "B", "weight": 10},
        {"u": "C", "v": "D", "weight": 20},
    ]
    res_k = kruskal_mst(vertices, edges)
    assert res_k["is_connected"] is False
    assert res_k["num_components"] == 2
    assert res_k["edge_count"] == 2
    assert res_k["total_integer_weight"] == 30

    struct = validate_mst_structural(vertices, res_k["mst_edges"])
    assert struct["num_components"] == 2
    assert struct["expected_edge_count"] == 2
    assert struct["is_valid_tree"] is False  # A disconnected forest is NOT a valid tree
    assert struct["is_valid_forest"] is True  # Valid spanning forest invariant |V| - c
    assert struct["is_connected"] is False


def test_adv_7_isolated_facility():
    """Isolated facility with no incident edges: must form its own component without crash."""
    vertices = ["A", "B", "C_isolated"]
    edges = [{"u": "A", "v": "B", "weight": 15}]
    res_k = kruskal_mst(vertices, edges)
    assert res_k["num_components"] == 2
    assert res_k["edge_count"] == 1
    assert "C_isolated" in res_k["components"]


ROUTE_POINTS = [
    {"id": "incident_0", "latitude": 12.9781, "longitude": 77.5696},
    {"id": "fac_1", "latitude": 12.9800, "longitude": 77.5700},
    {"id": "fac_2", "latitude": 12.9900, "longitude": 77.5800},
]


@pytest.mark.parametrize(
    "missing, expected",
    [
        ([], {("incident_0", "fac_1"), ("incident_0", "fac_2"), ("fac_1", "fac_2")}),
        ([(0, 1)], {("incident_0", "fac_2"), ("fac_1", "fac_2")}),
        ([(1, 0)], {("incident_0", "fac_2"), ("fac_1", "fac_2")}),
        ([(0, 1), (1, 0)], {("incident_0", "fac_2"), ("fac_1", "fac_2")}),
        ([(0, 1), (0, 2)], {("fac_1", "fac_2")}),
    ],
    ids=["none", "forward", "reverse", "both", "incident cut off"],
)
def test_adv_8_9_10_missing_routes_never_fabricated(mock_osrm, monkeypatch, missing, expected):
    """A link needs a road route both ways. The routing service must drop it otherwise."""
    table = {
        "code": "Ok",
        "durations": [[0, 60, 120], [66, 0, 90], [126, 96, 0]],
        "distances": [[0, 500, 1000], [520, 0, 800], [1020, 820, 0]],
    }
    for i, j in missing:
        table["durations"][i][j] = table["distances"][i][j] = None
    monkeypatch.setattr(rs, "query_osrm_table", lambda *args: table)

    edges = rs.get_pairwise_measurements(ROUTE_POINTS)["symmetric_edges"]
    assert {(e["u"], e["v"]) for e in edges} == expected
    if not missing:
        first = next(e for e in edges if e["v"] == "fac_1")
        assert (first["s_t_ds"], first["s_d_dm"]) == (1260, 10200)
        assert (first["t_avg_min"], first["d_avg_km"]) == (1.05, 0.51)


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
@pytest.mark.parametrize("position", range(4))
def test_adv_11_invalid_coordinates(bad, position):
    """Broken coordinates must fail loudly instead of giving a believable distance."""
    coords = [12.97, 77.59, 12.98, 77.60]
    coords[position] = bad
    with pytest.raises(ValueError):
        haversine_km(*coords)


def test_adv_11_extreme_coordinates():
    assert haversine_km(90.0, 0.0, 90.0, 0.0) == 0.0
    assert round(haversine_km(-90.0, 0.0, 90.0, 0.0), 1) == 20015.1


def test_adv_12_corrupted_spanning_tree():
    """LCA cycle property oracle must strictly detect and reject a corrupted non-minimal spanning tree."""
    vertices = [0, 1, 2, 3]
    all_edges = [
        {"u": 0, "v": 1, "weight": 10},
        {"u": 1, "v": 2, "weight": 10},
        {"u": 2, "v": 3, "weight": 10},
        {"u": 0, "v": 3, "weight": 100},  # Heavy edge
    ]
    suboptimal_tree = [
        {"u": 0, "v": 1, "weight": 10},
        {"u": 1, "v": 2, "weight": 10},
        {"u": 0, "v": 3, "weight": 100},  # Corrupted selection
    ]
    oracle = LCABinaryLiftingOracle(vertices, suboptimal_tree, weight_key="weight")
    cert = oracle.verify_cycle_property(all_edges, suboptimal_tree)
    assert cert["is_optimal"] is False
    assert cert["violations_count"] > 0
    assert cert["max_violation"] > 0


def test_adv_13_incomplete_routing_matrix():
    """Incomplete routing matrix: if pairs are missing, graph forms a forest, not an artificially connected tree."""
    vertices = [0, 1, 2]
    # Edge between 1 and 2 is missing due to unroutable null
    edges = [{"u": 0, "v": 1, "weight": 50}]
    res = kruskal_mst(vertices, edges)
    assert res["is_connected"] is False
    assert res["num_components"] == 2


def test_adv_14_duplicate_facility_identifiers(tmp_path):
    """A facility file that uses one ID twice must be rejected, not silently merged."""
    path = tmp_path / "facilities.csv"
    path.write_text(
        "facility_id,facility_name,facility_type,latitude,longitude\n"
        "F1,One,hospital,12.9,77.5\nF1,Two,hospital,12.8,77.6\n"
    )
    with pytest.raises(ValueError, match="Duplicate facility IDs"):
        load_facilities(path)


@pytest.mark.parametrize("algorithm", [kruskal_mst, prim_mst])
def test_adv_14_parallel_links_with_equal_weight(algorithm):
    """Two different links between the same places must not crash or both be used."""
    edges = [
        {"u": "F1", "v": "F2", "weight": 100, "road": "north"},
        {"u": "F2", "v": "F1", "weight": 100, "road": "south"},
    ]
    result = algorithm(["F1", "F2"], edges)
    assert result["edge_count"] == 1
    assert result["mst_edges"][0]["road"] == "north"


def test_adv_15_zero_or_invalid_compromise_references():
    """If reference T* or D* is zero or invalid, compromise mode must return UNAVAILABLE with explanation."""
    vertices = ["A", "B"]
    zero_edges = [{"u": "A", "v": "B", "duration_ds": 0, "distance_dm": 0}]
    tradeoff = compute_compromise_tradeoff_sweep(vertices, zero_edges)
    assert tradeoff["status"] == "UNAVAILABLE"
    assert "non-positive" in tradeoff["reason"]

