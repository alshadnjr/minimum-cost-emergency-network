"""
Test suite for scenario execution pipeline, OSRM road measurements,
dispatch ranking, MST validation, and compromise optimization.
"""
import pytest
from backend.services import scenario_service as ss
from backend.services import graph_engine as ge

pytestmark = pytest.mark.usefixtures("mock_osrm")


def test_scenario_pipeline_execution():
    """Test full 8-stage synchronous scenario execution for fire stations in Majestic."""
    sc_id = ss.create_and_run_scenario(
        incident_lat=12.9781,
        incident_lon=77.5696,
        incident_label="Majestic Railway Station",
        agency="fire",
        radius_km=6.0,
        optimization_mode="time",
        k_param=5,
        async_mode=False
    )
    assert sc_id is not None
    status = ss.get_scenario_status(sc_id)
    assert status["status"] in ("COMPLETED", "COMPLETED_WITH_WARNINGS")

    res = ss.get_scenario_result(sc_id)
    assert res is not None
    assert res["summary"]["total_candidates_in_radius"] > 0
    assert len(res["dispatch_ranking"]) > 0

    # Verify dispatch ranking ordering: travel_time_ds ascending
    dispatch = res["dispatch_ranking"]
    for i in range(len(dispatch) - 1):
        assert dispatch[i]["travel_time_ds"] <= dispatch[i + 1]["travel_time_ds"]
        assert dispatch[i]["rank"] == i + 1

    # Verify fuel model parameters
    assert dispatch[0]["fuel_rate_inr_km"] == 18.00
    assert "estimated fuel" in dispatch[0]["fuel_model_label"].lower()

    # Verify structural validity
    assert res["validation"]["structural"]["is_valid_tree"] is True

    # Verify LCA optimality
    assert res["validation"]["optimality"]["is_optimal"] is True


def test_corrupted_spanning_tree_rejection():
    """
    Corrupted tree test: A valid spanning tree with non-minimal edge weights
    must be accepted by structural validator but rejected by LCA cycle-property validator.
    """
    vertices = ["A", "B", "C", "D"]
    all_edges = [
        {"u": "A", "v": "B", "weight": 10},
        {"u": "B", "v": "C", "weight": 15},
        {"u": "C", "v": "D", "weight": 12},
        {"u": "D", "v": "A", "weight": 40}, # heavy chord
        {"u": "A", "v": "C", "weight": 14}, # lighter crossing
    ]

    # Deliberately choose non-minimal spanning tree using (D, A) w=40 instead of (A, C) w=14
    suboptimal_tree = [
        {"u": "A", "v": "B", "weight": 10},
        {"u": "B", "v": "C", "weight": 15},
        {"u": "D", "v": "A", "weight": 40},
    ]

    # 1. Structural validator must accept the tree
    struct = ge.validate_mst_structural(vertices, suboptimal_tree)
    assert struct["is_valid_tree"] is True
    assert struct["has_cycle"] is False
    assert struct["edge_count"] == 3

    # 2. LCA cycle-property validator must REJECT optimality
    oracle = ge.LCABinaryLiftingOracle(vertices, suboptimal_tree)
    cert = oracle.verify_cycle_property(all_edges, suboptimal_tree)
    assert cert["is_optimal"] is False
    assert cert["violations_count"] > 0


def test_algorithm_selection_modes():
    """Verify Automatic Selection, Prim, and Kruskal execution in scenario pipeline."""
    # 1. Explicit Prim's Algorithm
    sc_prim = ss.create_and_run_scenario(
        incident_lat=12.9781,
        incident_lon=77.5696,
        incident_label="Majestic",
        agency="fire",
        radius_km=5.0,
        optimization_mode="time",
        async_mode=False,
        algorithm="prim",
        bypass_cache=True,
    )
    res_prim = ss.get_scenario_result(sc_prim)
    assert res_prim["parameters"]["algorithm_selected"] == "prim"
    assert "prim" in res_prim["network_mst"]["algorithm"].lower()
    assert res_prim["validation"]["structural"]["is_valid_tree"] is True

    # 2. Explicit Kruskal's Algorithm
    sc_kruskal = ss.create_and_run_scenario(
        incident_lat=12.9781,
        incident_lon=77.5696,
        incident_label="Majestic",
        agency="fire",
        radius_km=5.0,
        optimization_mode="time",
        async_mode=False,
        algorithm="kruskal",
        bypass_cache=True,
    )
    res_kruskal = ss.get_scenario_result(sc_kruskal)
    assert res_kruskal["parameters"]["algorithm_selected"] == "kruskal"
    assert "kruskal" in res_kruskal["network_mst"]["algorithm"].lower()
    assert res_kruskal["validation"]["structural"]["is_valid_tree"] is True

    # 3. Automatic Selection
    sc_auto = ss.create_and_run_scenario(
        incident_lat=12.9781,
        incident_lon=77.5696,
        incident_label="Majestic",
        agency="fire",
        radius_km=5.0,
        optimization_mode="time",
        async_mode=False,
        algorithm="auto",
        bypass_cache=True,
    )
    res_auto = ss.get_scenario_result(sc_auto)
    assert res_auto["parameters"]["algorithm_selected"] in ("prim", "kruskal")
    assert "Automatic Selection" in res_auto["parameters"]["algorithm_rationale"]
    assert res_auto["validation"]["structural"]["is_valid_tree"] is True

    # Verify both algorithms yield the identical minimal tree weight
    assert res_prim["network_mst"]["total_integer_weight"] == res_kruskal["network_mst"]["total_integer_weight"]


@pytest.mark.parametrize("mode", ["time", "distance", "compromise"])
def test_path_figures_are_one_way_in_every_mode(mode):
    """With equal times both ways, a direct link is exactly as long as the direct trip."""
    scenario_id = ss.create_and_run_scenario(
        incident_lat=12.9781, incident_lon=77.5696, incident_label="Majestic", agency="fire",
        radius_km=6.0, optimization_mode=mode, async_mode=False, bypass_cache=True,
    )
    result = ss.get_scenario_result(scenario_id)
    direct = {r["facility_id"]: r for r in result["dispatch_ranking"]}
    links = {frozenset((e["u"], e["v"])): e for e in result["network_mst"]["edges"]}
    telemetry = result["network_position"]["node_telemetry"]

    assert any(t["hops"] == 1 for t in telemetry) and any(t["hops"] > 1 for t in telemetry)
    for item in telemetry:
        path = [links[frozenset(pair)] for pair in zip(item["tree_path"], item["tree_path"][1:])]
        assert item["tree_path_distance_km"] == pytest.approx(sum(e["d_avg_km"] for e in path), abs=0.01)
        assert item["tree_path_time_min"] == pytest.approx(sum(e["t_avg_min"] for e in path), abs=0.02)
        assert item["stretch_ratio"] >= 0.999
        if item["hops"] == 1:
            assert item["stretch_ratio"] == pytest.approx(1.0, abs=0.001)
            assert item["tree_path_distance_km"] == pytest.approx(
                direct[item["facility_id"]]["road_distance_km"], abs=0.002)
