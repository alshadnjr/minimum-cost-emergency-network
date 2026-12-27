"""The dashboard and the API must give the same answer, because they share one engine."""
import json
import random
import sqlite3
from itertools import combinations
from pathlib import Path

import pandas as pd
import pytest

from backend.services import graph_engine as api
from backend.services import simulator_service as sim
from src import mst_core, mst_network, transportation_cost
from src.validation import validate_mst

ROOT = Path(__file__).resolve().parent.parent
FACILITIES = ROOT / "data" / "processed" / "emergency_facilities.csv"


def links(rows):
    return {frozenset((r["u"], r["v"])) for r in rows}


def random_nodes(seed):
    rnd = random.Random(seed)
    # A coarse grid gives many equal distances and some facilities at the same place
    places = [(12.9 + rnd.randint(0, 3) / 100, 77.5 + rnd.randint(0, 3) / 100) for _ in range(12)]
    return pd.DataFrame({
        "facility_id": [f"n{i}" for i in range(12)],
        "facility_name": "x",
        "facility_type": "hospital",
        "latitude": [p[0] for p in places],
        "longitude": [p[1] for p in places],
    })


def test_there_is_only_one_implementation():
    assert api.haversine_km is mst_network.haversine_km is transportation_cost.haversine_km is mst_core.haversine_km
    for module in (api, mst_network):
        assert module.kruskal_steps is mst_core.kruskal_steps
        assert module.prim_steps is mst_core.prim_steps


@pytest.mark.parametrize("seed", range(20))
def test_all_four_entry_points_choose_the_same_links(seed):
    nodes = random_nodes(seed)
    table = mst_network.build_complete_edges(nodes)
    # Whole numbers, so ties are exact in both formats
    table["weight_km"] = (table["weight_km"] * 1000).round()
    prim, prim_total = mst_network.prim_mst(nodes, table)
    kruskal, kruskal_total = mst_network.kruskal_mst(nodes, table)

    ids = nodes.facility_id.tolist()
    edges = [{"u": e.u, "v": e.v, "weight": int(e.weight_km)} for e in table.itertuples()]
    api_prim, api_kruskal = api.prim_mst(ids, edges, start_vertex="n5"), api.kruskal_mst(ids, edges)

    assert len(links(prim.to_dict("records"))) == 11
    assert (
        links(prim.to_dict("records")) == links(kruskal.to_dict("records"))
        == links(api_prim["edges"]) == links(api_kruskal["edges"])
    )
    assert prim_total == kruskal_total == api_prim["total_integer_weight"] == api_kruskal["total_integer_weight"]


def test_full_dataset_matches_the_published_results():
    nodes = mst_network.load_facilities(FACILITIES)
    rows = nodes[["facility_id", "latitude", "longitude"]].itertuples(index=False, name=None)
    edges = [
        {"u": a[0], "v": b[0], "weight": api.haversine_integer_mm(a[1], a[2], b[1], b[2])}
        for a, b in combinations(rows, 2)
    ]
    result = api.kruskal_mst(nodes.facility_id.tolist(), edges)
    assert len(edges) == 786_885
    assert result["edge_count"] == 1254
    assert result["total_integer_weight"] / 1e6 == pytest.approx(480.1784, abs=0.0001)

    for name in ("prim", "kruskal"):
        published = pd.read_csv(ROOT / "results" / f"{name}_mst_edges.csv")
        assert links(published.to_dict("records")) == links(result["edges"])
        assert all(validate_mst(nodes, published).values())

        trace = json.loads((ROOT / "results" / "trace_cache" / f"global_{name}_trace.json").read_text(encoding="utf-8"))
        accepted = [e for e in trace["events"] if e["event_type"] == "EDGE_ACCEPTED"]
        assert {frozenset((e["source_vertex_id"], e["target_vertex_id"])) for e in accepted} == links(result["edges"])


def test_prim_really_starts_where_it_says():
    edges = [{"u": "a", "v": "b", "weight": 1}, {"u": "b", "v": "c", "weight": 2}]
    trace = api.prim_mst(["a", "b", "c"], edges, start_vertex="c", track_trace=True)["trace"]
    assert [(e["event_type"], e["u"], e["v"]) for e in trace[:3]] == [
        ("START", "c", "c"), ("EDGE_ACCEPTED", "c", "b"), ("EDGE_ACCEPTED", "b", "a"),
    ]


def test_empty_results_have_the_same_shape_as_normal_ones():
    normal = api.prim_mst(["a", "b"], [{"u": "a", "v": "b", "weight": 1}])
    assert set(api.prim_mst([], [])) == set(normal)
    nodes = random_nodes(0).iloc[:0]
    for algorithm in (mst_network.prim_mst, mst_network.kruskal_mst):
        tree, total = algorithm(nodes, mst_network.build_complete_edges(nodes))
        assert list(tree.columns) == mst_network.MST_COLUMNS
        assert total == 0


def test_a_missing_weight_is_an_error():
    nodes = random_nodes(1)
    table = mst_network.build_complete_edges(nodes)
    table.loc[3, "weight_km"] = float("nan")
    for algorithm in (mst_network.prim_mst, mst_network.kruskal_mst):
        with pytest.raises(ValueError, match="valid weight"):
            algorithm(nodes, table)


def test_long_chains_can_be_validated():
    ids = [f"n{i:05}" for i in range(3000)]
    edges = [{"u": a, "v": b, "weight": i} for i, (a, b) in enumerate(zip(ids, ids[1:]))]
    oracle = api.LCABinaryLiftingOracle(ids, edges)
    assert oracle.query_max_key_on_path(ids[10], ids[2500]) == (True, (2499 - 0, ids[2499], ids[2500]))


@pytest.fixture
def saved_scenario(monkeypatch, tmp_path):
    """A finished simulation: 1 min and 2 km each way to H1, then 3 min and 4 km on to H2."""
    def edge(u, v, minutes, km, score):
        return {"u": u, "v": v, "s_t_ds": minutes * 1200, "duration_ds": minutes * 1200,
                "s_d_dm": km * 20000, "distance_dm": km * 20000, "compromise_weight": score}

    path = tmp_path / "scenarios.db"
    monkeypatch.setattr(sim, "SCENARIOS_DB_PATH", path)

    def save(mode, edges=None):
        result = {
            "parameters": {"optimization_mode": mode},
            "incident": {"latitude": 12.97, "longitude": 77.59, "label": "Test"},
            "dispatch_ranking": [{"facility_id": "H1"}, {"facility_id": "H2"}],
            "candidate_edges": edges or [
                edge("incident_0", "H1", 1, 2, 5), edge("H1", "H2", 3, 4, 6), edge("incident_0", "H2", 9, 9, 99),
            ],
        }
        with sqlite3.connect(path) as db:
            db.execute("DROP TABLE IF EXISTS scenarios")
            db.execute("CREATE TABLE scenarios (scenario_id, incident_label, status, created_at, result_json)")
            db.execute("INSERT INTO scenarios VALUES ('s1', 'Test', 'COMPLETED', '2026', ?)", (json.dumps(result),))
    return save


@pytest.mark.parametrize("mode, total, first, unit", [
    ("time", "4.00 min", "1.00 min", "min"),
    ("distance", "6.000 km", "2.000 km", "km"),
    ("compromise", "11 score", "5 score", "score"),
])
@pytest.mark.parametrize("algorithm", ["prim", "kruskal"])
def test_simulator_shows_one_way_values_not_both_ways_added(saved_scenario, mode, total, first, unit, algorithm):
    saved_scenario(mode)
    trace = sim.SimulatorService.get_algorithm_trace("incident", algorithm)
    assert trace["final_tree_weight_formatted"] == total
    assert trace["events"][1]["edge_weight_formatted"] == first
    assert trace["weight_unit"] == unit


def test_simulator_does_not_invent_missing_weights(saved_scenario):
    saved_scenario("time", [{"u": "incident_0", "v": "H1"}, {"u": "H1", "v": "H2"}])
    with pytest.raises(ValueError, match="run it again"):
        sim.SimulatorService.get_algorithm_trace("incident", "kruskal")


def test_simulator_keeps_zero_length_links(saved_scenario):
    zero = {"s_t_ds": 0, "duration_ds": 0}
    saved_scenario("time", [{"u": "incident_0", "v": "H1", **zero}, {"u": "H1", "v": "H2", **zero}])
    assert sim.SimulatorService.get_algorithm_trace("incident", "prim")["final_tree_weight_formatted"] == "0.00 min"
