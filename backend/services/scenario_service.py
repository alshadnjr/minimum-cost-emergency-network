"""
Emergency Scenario Orchestrator and SQLite Persistence Service
Manages end-to-end incident scenario execution, candidate filtering,
road measurement collection, Prim/Kruskal optimization, LCA validation,
dispatch ranking, MST network-position analysis, algorithm tracing,
and OSRM road-route geometry retrieval for network map visualization.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
import math
import sqlite3
import time
import uuid

logger = logging.getLogger(__name__)
_SCENARIO_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="scenario-worker")
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from backend.services.audit_service import audit_facilities_dataset, normalize_agency
from backend.services.graph_engine import (
    haversine_km,
    kruskal_mst,
    prim_mst,
    validate_mst_structural,
    LCABinaryLiftingOracle,
    compute_compromise_tradeoff_sweep,
)
from backend.services.routing_service import (
    get_pairwise_measurements,
    fetch_mst_edge_geometries,
)

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DB_PATH = DATA_DIR / "scenarios.db"
MAX_PENDING_SCENARIOS = 8


def count_pending_scenarios() -> int:
    """Return the number of currently pending or running scenario jobs."""
    conn = get_scenario_db()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM scenarios WHERE status IN ('PENDING', 'RUNNING')"
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()

# Fuel rates per kilometer (assumed project parameters)
ASSUMED_FUEL_RATES = {
    "hospital_clinic": 12.50,
    "police": 6.25,
    "fire": 18.00,
}


def get_scenario_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scenarios (
                scenario_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL,
                stage_index INTEGER NOT NULL,
                stage_name TEXT NOT NULL,
                error_message TEXT,
                incident_lat REAL NOT NULL,
                incident_lon REAL NOT NULL,
                incident_label TEXT,
                agency TEXT NOT NULL,
                radius_km REAL NOT NULL,
                optimization_mode TEXT NOT NULL,
                k_param INTEGER NOT NULL,
                result_json TEXT,
                cache_key TEXT
            )
        """)
        # Ensure cache_key column exists if table existed previously
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(scenarios)")
        cols = [r[1] for r in cur.fetchall()]
        if "cache_key" not in cols:
            conn.execute("ALTER TABLE scenarios ADD COLUMN cache_key TEXT")
        if "incident_category" not in cols:
            conn.execute("ALTER TABLE scenarios ADD COLUMN incident_category TEXT DEFAULT 'Medical Emergency'")
    return conn


def clear_scenario_cache() -> int:
    """Explicitly invalidate and clear all cached scenario records."""
    conn = get_scenario_db()
    with conn:
        cur = conn.execute("DELETE FROM scenarios")
        deleted = cur.rowcount
    conn.close()
    return deleted


def compute_scenario_cache_key(
    incident_lat: float,
    incident_lon: float,
    agency: str,
    radius_km: float,
    optimization_mode: str,
    k_param: int,
    incident_category: str = "Medical Emergency",
    dataset_sha256: Optional[str] = None,
    routing_profile: str = "car",
    model_version: str = "v2.3",  # raise when results change, so old saved ones are not reused
    algorithm: str = "auto",
) -> str:
    """Generate deterministic provenance cache key based on all computation-relevant inputs."""
    norm_agency = normalize_agency(agency)
    if dataset_sha256 is None:
        from backend.services.data_service import data_service
        dataset_sha256 = data_service.dataset_sha256
    raw = (
        f"{incident_lat:.5f}_{incident_lon:.5f}_{norm_agency}_{radius_km:.2f}_"
        f"{optimization_mode}_{k_param}_{incident_category}_{algorithm.lower()}_{dataset_sha256}_"
        f"{routing_profile}_{model_version}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def calculate_kendall_tau_b(ranks_x: List[int], ranks_y: List[int]) -> float:
    """Calculate Kendall rank correlation coefficient tau-b between two rankings."""
    n = len(ranks_x)
    if n <= 1:
        return 1.0

    concordant = 0
    discordant = 0
    ties_x = 0
    ties_y = 0

    for i in range(n):
        for j in range(i + 1, n):
            dx = ranks_x[i] - ranks_x[j]
            dy = ranks_y[i] - ranks_y[j]

            if dx == 0 and dy == 0:
                ties_x += 1
                ties_y += 1
            elif dx == 0:
                ties_x += 1
            elif dy == 0:
                ties_y += 1
            elif (dx > 0 and dy > 0) or (dx < 0 and dy < 0):
                concordant += 1
            else:
                discordant += 1

    denom = math.sqrt((concordant + discordant + ties_x) * (concordant + discordant + ties_y))
    if denom == 0:
        return 0.0
    return round((concordant - discordant) / denom, 4)


def extract_tree_paths_and_stretch(
    incident_id: str,
    vertices: List[Any],
    tree_edges: List[Dict[str, Any]],
    directed_measurements: Dict[Tuple[str, str], Dict[str, int]]
) -> Dict[str, Any]:
    """
    Extract unique path from incident to every facility in the tree/forest.
    Computes path weight, one-way path time and distance, hops, parent, and stretch ratio.

    Links store both directions added together, so path time and distance are halved.
    The stretch ratio compares path time with direct travel time in every optimization mode.
    """
    adj = {v: [] for v in vertices}
    for e in tree_edges:
        u, v = e["u"], e["v"]
        adj[u].append((v, e))
        adj[v].append((u, e))

    from collections import deque
    queue = deque([incident_id])
    visited = {incident_id}
    parent_map = {incident_id: None}
    path_map = {incident_id: [incident_id]}
    hops_map = {incident_id: 0}
    weight_map = {incident_id: 0}
    time_map = {incident_id: 0}
    dist_map = {incident_id: 0}

    while queue:
        curr = queue.popleft()
        curr_dist = weight_map[curr]

        for nbr, edge_data in adj.get(curr, []):
            if nbr not in visited:
                visited.add(nbr)
                parent_map[nbr] = curr
                path_map[nbr] = path_map[curr] + [nbr]
                hops_map[nbr] = hops_map[curr] + 1
                weight_map[nbr] = curr_dist + edge_data.get("weight", 0)
                time_map[nbr] = time_map[curr] + edge_data["duration_ds"]
                dist_map[nbr] = dist_map[curr] + edge_data["distance_dm"]
                queue.append(nbr)

    telemetry = []
    for v in vertices:
        if v == incident_id:
            continue

        in_tree = v in visited
        path = path_map.get(v, [])
        hops = hops_map.get(v, None)
        cum_w = weight_map.get(v, None)
        parent = parent_map.get(v, None)

        # Direct measurement from facility to incident
        direct_fwd = directed_measurements.get((v, incident_id))
        direct_time_ds = direct_fwd.get("duration_ds") if direct_fwd else None
        direct_dist_dm = direct_fwd.get("distance_dm") if direct_fwd else None

        stretch = None
        if in_tree and direct_time_ds and direct_time_ds > 0:
            stretch = round(time_map[v] / 2 / direct_time_ds, 3)

        telemetry.append({
            "facility_id": v,
            "connected_to_incident": in_tree,
            "hops": hops,
            "parent_id": parent,
            "tree_path": path,
            "cumulative_tree_weight": cum_w,
            "tree_path_time_min": round(time_map[v] / 1200.0, 2) if in_tree else None,
            "tree_path_distance_km": round(dist_map[v] / 20000.0, 3) if in_tree else None,
            "direct_travel_time_ds": direct_time_ds,
            "direct_road_distance_dm": direct_dist_dm,
            "stretch_ratio": stretch,
        })

    return {"incident_id": incident_id, "node_telemetry": telemetry}


def execute_scenario_pipeline(
    scenario_id: str,
    incident_lat: float,
    incident_lon: float,
    incident_label: str,
    agency: str,
    radius_km: float,
    optimization_mode: str = "time",
    k_param: int = 5,
    incident_category: str = "Medical Emergency",
    bypass_cache: bool = False,
    algorithm: str = "auto",
) -> None:
    """Synchronous or asynchronous execution of the 9-stage pipeline with real-time provenance."""
    conn = get_scenario_db()
    cache_key = compute_scenario_cache_key(
        incident_lat, incident_lon, agency, radius_km, optimization_mode, k_param, incident_category, algorithm=algorithm
    )

    def update_stage(idx: int, name: str, status: str = "RUNNING"):
        with conn:
            conn.execute(
                "UPDATE scenarios SET stage_index=?, stage_name=?, status=?, cache_key=?, incident_category=? WHERE scenario_id=?",
                (idx, name, status, cache_key, incident_category, scenario_id)
            )

    try:
        # Check Scenario Cache first (instant reuse for identical parameters, unless bypass_cache=True)
        if not bypass_cache:
            cached_row = conn.execute(
                """SELECT result_json, status FROM scenarios 
                   WHERE cache_key=? AND status IN ('COMPLETED', 'DISCONNECTED_FOREST', 'COMPLETED_WITH_WARNINGS') 
                   AND result_json IS NOT NULL AND scenario_id != ?
                   ORDER BY created_at DESC LIMIT 1""",
                (cache_key, scenario_id)
            ).fetchone()

            if cached_row:
                cached_res = json.loads(cached_row["result_json"])
                cached_res["scenario_id"] = scenario_id
                cached_res["cache_provenance"] = "CACHE_HIT"
                cached_res["summary"]["from_cache"] = True
                with conn:
                    conn.execute(
                        "UPDATE scenarios SET status=?, stage_index=9, stage_name='Completed (Cached)', result_json=?, incident_category=? WHERE scenario_id=?",
                        (cached_row["status"], json.dumps(cached_res), incident_category, scenario_id)
                    )
                return

        # Stage 1: Validate Incident Location
        update_stage(1, "Validating Incident Coordinates & Boundary")
        if math.isnan(incident_lat) or math.isnan(incident_lon) or not (12.0 <= incident_lat <= 14.0) or not (77.0 <= incident_lon <= 78.5):
            raise ValueError(f"Incident coordinates ({incident_lat}, {incident_lon}) outside valid study region.")

        # Stage 2: Select Candidates & Exclusions Reconciliation
        update_stage(2, "Selecting Eligible Candidates in Radius")
        audit_data = audit_facilities_dataset()
        norm_agency = normalize_agency(agency)
        all_facilities = audit_data["facilities"]

        eligible_candidates = []
        exclusions = []

        incident_point = {
            "id": "incident_0",
            "facility_id": "incident_0",
            "facility_name": incident_label or "Incident Origin",
            "latitude": incident_lat,
            "longitude": incident_lon,
            "is_incident": True,
        }

        for fac in all_facilities:
            d_hav = haversine_km(incident_lat, incident_lon, fac["latitude"], fac["longitude"])
            if fac["agency"] != norm_agency:
                exclusions.append({
                    "facility_id": fac["facility_id"],
                    "facility_name": fac["facility_name"],
                    "reason_code": "AGENCY_MISMATCH",
                    "reason": f"Agency '{fac['agency']}' does not match chosen agency '{norm_agency}'.",
                    "haversine_km": round(d_hav, 3),
                })
            elif d_hav > radius_km:
                exclusions.append({
                    "facility_id": fac["facility_id"],
                    "facility_name": fac["facility_name"],
                    "reason_code": "OUTSIDE_RADIUS",
                    "reason": f"Distance {d_hav:.2f} km exceeds candidate radius {radius_km:.1f} km.",
                    "haversine_km": round(d_hav, 3),
                })
            else:
                fac_entry = dict(fac)
                fac_entry["id"] = fac["facility_id"]
                fac_entry["haversine_km"] = round(d_hav, 3)
                eligible_candidates.append(fac_entry)

        if not eligible_candidates:
            raise ValueError(f"No eligible {norm_agency} facilities found within {radius_km:.1f} km radius. Try increasing search radius.")

        graph_points = [incident_point] + eligible_candidates
        vertex_ids = [p["id"] for p in graph_points]
        points_by_id = {p["id"]: p for p in graph_points}

        # Stage 3: Measuring Road Routes via OSRM
        update_stage(3, f"Measuring Road Routes via OSRM ({len(graph_points)} nodes)")
        measurements_result = get_pairwise_measurements(graph_points)

        if measurements_result["status"] != "COMPLETED":
            with conn:
                conn.execute(
                    "UPDATE scenarios SET status='BLOCKED', stage_name='Routing Service Offline', error_message=? WHERE scenario_id=?",
                    (measurements_result.get("reason", "OSRM offline"), scenario_id)
                )
            return

        directed_measurements = measurements_result["directed_measurements"]
        symmetric_edges = measurements_result["symmetric_edges"]

        # Stage 4: Constructing Graph & Components
        update_stage(4, f"Constructing Graph ({len(symmetric_edges)} edges)")
        time_edges = []
        dist_edges = []
        for e in symmetric_edges:
            time_edges.append({
                "u": e["u"], "v": e["v"],
                "weight": e["s_t_ds"],
                "duration_ds": e["s_t_ds"],
                "distance_dm": e["s_d_dm"],
                "t_avg_min": e["t_avg_min"],
                "d_avg_km": e["d_avg_km"],
            })
            dist_edges.append({
                "u": e["u"], "v": e["v"],
                "weight": e["s_d_dm"],
                "duration_ds": e["s_t_ds"],
                "distance_dm": e["s_d_dm"],
                "t_avg_min": e["t_avg_min"],
                "d_avg_km": e["d_avg_km"],
            })

        # Stage 5: Running Graph Optimization
        num_v = len(vertex_ids)
        num_e = len(symmetric_edges)
        max_possible_edges = (num_v * (num_v - 1)) // 2 if num_v > 1 else 1
        graph_density = (num_e / max_possible_edges) if max_possible_edges > 0 else 0.0

        algo_req = str(algorithm or "auto").lower()
        if algo_req == "prim":
            selected_algorithm = "prim"
            algo_rationale = "User-selected Prim's Algorithm (priority-queue cut frontier growing from incident origin)."
        elif algo_req == "kruskal":
            selected_algorithm = "kruskal"
            algo_rationale = "User-selected Kruskal's Algorithm (global edge sorting & Disjoint Set Union)."
        else:
            # Automatic selection logic:
            # For dense candidate networks (density >= 0.50 and V >= 8), Prim's algorithm
            # growing outward from incident_0 is optimal (O((V+E)log V)).
            # For compact or sparse networks (density < 0.50 or V < 8), Kruskal's algorithm
            # with DSU edge sorting is optimal (O(E log V)).
            if num_v >= 8 and graph_density >= 0.50:
                selected_algorithm = "prim"
                algo_rationale = f"Automatic Selection: Prim's algorithm chosen (dense candidate network: |V|={num_v}, |E|={num_e}, density={graph_density:.2f} ≥ 0.50). Cut frontier expansion from incident origin is optimal."
            else:
                selected_algorithm = "kruskal"
                algo_rationale = f"Automatic Selection: Kruskal's algorithm chosen (sparse/compact network: |V|={num_v}, |E|={num_e}, density={graph_density:.2f} < 0.50). Global DSU edge sorting is optimal."

        update_stage(5, f"Optimizing Network ({selected_algorithm.title()} / {optimization_mode.upper()} Mode)")
        mst_kruskal_time = kruskal_mst(vertex_ids, time_edges, track_trace=True)
        mst_kruskal_dist = kruskal_mst(vertex_ids, dist_edges, track_trace=True)
        mst_prim_time = prim_mst(vertex_ids, time_edges, start_vertex="incident_0", track_trace=True)
        mst_prim_dist = prim_mst(vertex_ids, dist_edges, start_vertex="incident_0", track_trace=True)

        if selected_algorithm == "prim":
            if optimization_mode == "distance":
                selected_mst_res = mst_prim_dist
            elif optimization_mode == "compromise":
                tradeoff = compute_compromise_tradeoff_sweep(vertex_ids, time_edges)
                match_point = next((p for p in tradeoff["tradeoff_points"] if p["k"] == k_param), tradeoff["tradeoff_points"][5])
                selected_mst_res = {
                    "algorithm": "prim_compromise",
                    "mst_edges": match_point["edges"],
                    "edge_count": match_point["edge_count"],
                    "total_integer_weight": match_point["tree_time_ds"],
                    "is_connected": mst_prim_time["is_connected"],
                    "num_components": mst_prim_time["num_components"],
                    "components": mst_prim_time["components"],
                    "trace": mst_prim_time.get("trace"),
                    "compromise_point": match_point,
                    "tradeoff_sweep": tradeoff,
                }
            else:
                selected_mst_res = mst_prim_time
        else:
            if optimization_mode == "distance":
                selected_mst_res = mst_kruskal_dist
            elif optimization_mode == "compromise":
                tradeoff = compute_compromise_tradeoff_sweep(vertex_ids, time_edges)
                match_point = next((p for p in tradeoff["tradeoff_points"] if p["k"] == k_param), tradeoff["tradeoff_points"][5])
                selected_mst_res = {
                    "algorithm": "kruskal_compromise",
                    "mst_edges": match_point["edges"],
                    "edge_count": match_point["edge_count"],
                    "total_integer_weight": match_point["tree_time_ds"],
                    "is_connected": mst_kruskal_time["is_connected"],
                    "num_components": mst_kruskal_time["num_components"],
                    "components": mst_kruskal_time["components"],
                    "trace": mst_kruskal_time.get("trace"),
                    "compromise_point": match_point,
                    "tradeoff_sweep": tradeoff,
                }
            else:
                selected_mst_res = mst_kruskal_time

        # Stage 6: Validating Results
        update_stage(6, "Validating Optimality & Cycle Property")
        active_edges = selected_mst_res["mst_edges"]
        struct_val = validate_mst_structural(vertex_ids, active_edges)
        if optimization_mode == "compromise":
            tradeoff_ref = selected_mst_res["tradeoff_sweep"]
            t_star = int(tradeoff_ref["t_star_ds"])
            d_star = int(tradeoff_ref["d_star_dm"])
            eval_edges = []
            for e in time_edges:
                e_copy = dict(e)
                s_t = int(e.get("s_t_ds", e["duration_ds"]))
                s_d = int(e.get("s_d_dm", e["distance_dm"]))
                e_copy["compromise_weight"] = (
                    k_param * s_t * d_star
                    + (10 - k_param) * s_d * t_star
                )
                eval_edges.append(e_copy)
            eval_weight_key = "compromise_weight"
        elif optimization_mode == "time":
            eval_edges = time_edges
            eval_weight_key = "weight"
        else:
            eval_edges = dist_edges
            eval_weight_key = "weight"
        oracle = LCABinaryLiftingOracle(vertex_ids, active_edges, weight_key=eval_weight_key)
        optimality_cert = oracle.verify_cycle_property(eval_edges, active_edges)
        optimality_cert["weight_key"] = eval_weight_key

        # Stage 7: Direct Dispatch Ranking (Independent of MST)
        update_stage(7, f"Ranking Dispatch Candidates ({len(eligible_candidates)} facilities)")
        fuel_rate = ASSUMED_FUEL_RATES.get(norm_agency, 12.50)
        dispatch_rows = []

        for fac in eligible_candidates:
            f_id = fac["id"]
            direct_data = directed_measurements.get((f_id, "incident_0"))

            if direct_data:
                dur_ds = direct_data["duration_ds"]
                dist_dm = direct_data["distance_dm"]
                dur_min = round(dur_ds / 600.0, 2)
                dist_km = round(dist_dm / 10000.0, 3)
                detour = round(dist_km / fac["haversine_km"], 2) if fac["haversine_km"] > 0 else 1.0
                est_fuel = round(dist_km * fuel_rate, 2)

                dispatch_rows.append({
                    "facility_id": f_id,
                    "facility_name": fac["facility_name"],
                    "agency": norm_agency,
                    "travel_time_ds": dur_ds,
                    "travel_time_min": dur_min,
                    "road_distance_dm": dist_dm,
                    "road_distance_km": dist_km,
                    "haversine_km": fac["haversine_km"],
                    "detour_ratio": detour,
                    "fuel_cost_est_inr": est_fuel,
                    "fuel_rate_inr_km": fuel_rate,
                    "fuel_model_label": f"Estimated Fuel Cost — Based on Project Assumptions (₹{fuel_rate:.2f}/km × road distance)",
                    "snapping_status": "VALID",
                })
            else:
                exclusions.append({
                    "facility_id": f_id,
                    "facility_name": fac["facility_name"],
                    "reason_code": "UNROUTABLE_NULL",
                    "reason": "OSRM returned unreachable null route between facility and incident.",
                    "haversine_km": fac["haversine_km"],
                })

        dispatch_rows.sort(key=lambda r: (r["travel_time_ds"], r["road_distance_dm"], r["facility_id"]))
        for rank_idx, row in enumerate(dispatch_rows, start=1):
            row["rank"] = rank_idx

        # Stage 8: Retrieving Road-Route Geometries for Network Map
        update_stage(8, f"Retrieving Road-Route Geometries ({len(active_edges)} links)")
        active_edges_with_geom = fetch_mst_edge_geometries(active_edges, points_by_id)
        road_geom_count = sum(1 for e in active_edges_with_geom if e.get("is_road_route"))

        # Stage 9: Finalizing Network Results & Analysis
        update_stage(9, "Finalizing Network Results & Analysis")
        net_pos = extract_tree_paths_and_stretch(
            "incident_0",
            vertex_ids,
            active_edges_with_geom,
            directed_measurements
        )

        common_facs = [r["facility_id"] for r in dispatch_rows]
        dispatch_ranks = [r["rank"] for r in dispatch_rows]
        telemetry_by_id = {t["facility_id"]: t for t in net_pos["node_telemetry"]}
        tree_hops = [telemetry_by_id.get(f_id, {}).get("hops", 999) or 999 for f_id in common_facs]
        kendall_tau = calculate_kendall_tau_b(dispatch_ranks, tree_hops)
        tradeoff_summary = compute_compromise_tradeoff_sweep(vertex_ids, time_edges)

        num_comps = selected_mst_res["num_components"]
        comps_dict = selected_mst_res["components"]
        is_forest = (num_comps > 1)

        incident_comp_key = None
        for c_key, members in comps_dict.items():
            if "incident_0" in members:
                incident_comp_key = c_key
                break
        incident_connected_members = comps_dict.get(incident_comp_key, ["incident_0"]) if incident_comp_key else []
        unreachable_facs = [vid for vid in vertex_ids if vid != "incident_0" and vid not in incident_connected_members]

        if len(active_edges_with_geom) == 0:
            final_status = "ZERO_USABLE_EDGES"
            net_type = "Disconnected Graph (0 Usable Edges)"
            is_forest = True
        elif is_forest:
            final_status = "DISCONNECTED_FOREST"
            net_type = "Minimum Spanning Forest (MSF)"
        elif struct_val["is_valid_tree"] and optimality_cert["is_optimal"]:
            final_status = "COMPLETED"
            net_type = "Minimum Spanning Tree (MST)"
        else:
            final_status = "COMPLETED_WITH_WARNINGS"
            net_type = "Spanning Tree (Suboptimal / Warnings)"

        scenario_result = {
            "scenario_id": scenario_id,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "status": final_status,
            "cache_provenance": "FRESH_COMPUTATION",
            "incident": {
                "latitude": incident_lat,
                "longitude": incident_lon,
                "label": incident_label,
            },
            "parameters": {
                "agency": norm_agency,
                "incident_category": incident_category,
                "radius_km": radius_km,
                "optimization_mode": optimization_mode,
                "k_param": k_param,
                "fuel_rate_inr_km": fuel_rate,
                "algorithm_requested": algo_req,
                "algorithm_selected": selected_algorithm,
                "algorithm_display": "Prim's Algorithm" if selected_algorithm == "prim" else "Kruskal's Algorithm",
                "algorithm_rationale": algo_rationale,
                "graph_density": round(graph_density, 3),
            },
            "summary": {
                "total_candidates_in_radius": len(eligible_candidates),
                "graph_vertices_count": len(vertex_ids),
                "evaluated_chords_count": optimality_cert["chords_tested"],
                "tree_edge_count": len(active_edges_with_geom),
                "road_geometries_count": road_geom_count,
                "has_road_geometries": (road_geom_count > 0),
                "is_connected": not is_forest,
                "num_components": num_comps,
                "is_forest": is_forest,
                "network_type": net_type,
                "algorithm_selected": selected_algorithm,
                "algorithm_display": "Prim's Algorithm" if selected_algorithm == "prim" else "Kruskal's Algorithm",
                "incident_connected_count": len(incident_connected_members) - 1,
                "unreachable_facilities_count": len(unreachable_facs),
                "kendall_tau_b": kendall_tau,
                "from_cache": False,
            },
            "dispatch_ranking": dispatch_rows,
            "candidate_edges": [
                {
                    "u": e["u"],
                    "v": e["v"],
                    "s_t_ds": e.get("s_t_ds", e.get("duration_ds")),
                    "s_d_dm": e.get("s_d_dm", e.get("distance_dm")),
                    "duration_ds": e.get("duration_ds", e.get("s_t_ds")),
                    "distance_dm": e.get("distance_dm", e.get("s_d_dm")),
                    "t_avg_min": e.get("t_avg_min"),
                    "d_avg_km": e.get("d_avg_km"),
                    "compromise_weight": e.get("compromise_weight"),
                }
                for e in (eval_edges if optimization_mode == "compromise" else symmetric_edges)
            ],
            "network_mst": {
                "algorithm": selected_mst_res["algorithm"],
                "algorithm_selected": selected_algorithm,
                "algorithm_display": "Prim's Algorithm" if selected_algorithm == "prim" else "Kruskal's Algorithm",
                "algorithm_rationale": algo_rationale,
                "network_type": net_type,
                "is_forest": is_forest,
                "edges": active_edges_with_geom,
                "total_integer_weight": selected_mst_res["total_integer_weight"],
                "num_components": num_comps,
                "components": comps_dict,
                "incident_component_key": incident_comp_key,
                "incident_connected_members": incident_connected_members,
                "unreachable_facilities": unreachable_facs,
                "road_geometries_count": road_geom_count,
                "total_tree_edges": len(active_edges_with_geom),
                "has_road_geometries": (road_geom_count > 0),
            },
            "validation": {
                "structural": struct_val,
                "optimality": optimality_cert,
                "prim_kruskal_parity": (mst_kruskal_time["total_integer_weight"] == mst_prim_time["total_integer_weight"]),
            },
            "tradeoff_analysis": tradeoff_summary,
            "network_position": net_pos,
            "exclusions_reconciliation": {
                "total_excluded": len(exclusions),
                "exclusions": exclusions,
            },
            "traces": {
                "kruskal": mst_kruskal_time["trace"][:50] if mst_kruskal_time.get("trace") else [],
                "prim": mst_prim_time["trace"][:50] if mst_prim_time.get("trace") else [],
            },
        }

        with conn:
            conn.execute(
                "UPDATE scenarios SET status=?, stage_index=9, stage_name='Completed', result_json=?, cache_key=? WHERE scenario_id=?",
                (scenario_result["status"], json.dumps(scenario_result), cache_key, scenario_id)
            )

    except Exception:
        logger.exception("Scenario pipeline failed for scenario_id=%s", scenario_id)
        with conn:
            conn.execute(
                "UPDATE scenarios SET status='FAILED', stage_name='Failed', error_message=? WHERE scenario_id=?",
                ("Scenario execution failed. Check server logs for details.", scenario_id)
            )
    finally:
        conn.close()


def create_and_run_scenario(
    incident_lat: float,
    incident_lon: float,
    incident_label: str,
    agency: str,
    radius_km: float = 5.0,
    optimization_mode: str = "time",
    k_param: int = 5,
    async_mode: bool = True,
    incident_category: str = "Medical Emergency",
    bypass_cache: bool = False,
    algorithm: str = "auto",
) -> str:
    """Creates a new scenario in SQLite and triggers execution pipeline."""
    scenario_id = str(uuid.uuid4())
    cache_key = compute_scenario_cache_key(
        incident_lat, incident_lon, agency, radius_km, optimization_mode, k_param, incident_category, algorithm=algorithm
    )
    conn = get_scenario_db()
    with conn:
        conn.execute("""
            INSERT INTO scenarios 
            (scenario_id, created_at, status, stage_index, stage_name, incident_lat, incident_lon, incident_label, agency, radius_km, optimization_mode, k_param, cache_key, incident_category)
            VALUES (?, datetime('now'), 'PENDING', 0, 'Initializing Scenario', ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (scenario_id, incident_lat, incident_lon, incident_label, agency, radius_km, optimization_mode, k_param, cache_key, incident_category))
    conn.close()

    if async_mode:
        _SCENARIO_EXECUTOR.submit(
            execute_scenario_pipeline,
            scenario_id,
            incident_lat,
            incident_lon,
            incident_label,
            agency,
            radius_km,
            optimization_mode,
            k_param,
            incident_category,
            bypass_cache,
            algorithm,
        )
    else:
        execute_scenario_pipeline(
            scenario_id, incident_lat, incident_lon, incident_label, agency, radius_km, optimization_mode, k_param, incident_category, bypass_cache, algorithm
        )

    return scenario_id


def get_scenario_status(scenario_id: str) -> Optional[Dict[str, Any]]:
    conn = get_scenario_db()
    row = conn.execute("SELECT * FROM scenarios WHERE scenario_id=?", (scenario_id,)).fetchone()
    conn.close()
    if not row:
        return None
    return {
        "scenario_id": row["scenario_id"],
        "created_at": row["created_at"],
        "status": row["status"],
        "stage_index": row["stage_index"],
        "stage_name": row["stage_name"],
        "error_message": row["error_message"],
    }


def get_scenario_result(scenario_id: str) -> Optional[Dict[str, Any]]:
    conn = get_scenario_db()
    row = conn.execute("SELECT * FROM scenarios WHERE scenario_id=?", (scenario_id,)).fetchone()
    conn.close()
    if not row or not row["result_json"]:
        return None
    return json.loads(row["result_json"])


def list_recent_scenarios(limit: int = 20) -> List[Dict[str, Any]]:
    conn = get_scenario_db()
    rows = conn.execute("SELECT scenario_id, created_at, status, incident_label, agency, radius_km, optimization_mode FROM scenarios ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]
