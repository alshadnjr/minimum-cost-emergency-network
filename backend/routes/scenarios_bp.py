"""
Scenario and Master API Routes
Provides endpoints for scenario dispatch execution, progress polling,
dispatch ranking, network backbone inspection, trade-off curves, algorithm traces,
dataset audit, geocoding candidates, benchmarks, and methodology manifest.
"""
import hmac
import io
import json
import logging
import math
import os
from pathlib import Path
from flask import Blueprint, jsonify, request, Response

logger = logging.getLogger(__name__)
VALID_AGENCIES = {"hospital_clinic", "police", "fire"}

from backend.services.audit_service import audit_facilities_dataset
from backend.services import scenario_service
from backend.services.scenario_service import (
    create_and_run_scenario,
    get_scenario_status,
    get_scenario_result,
    list_recent_scenarios,
    clear_scenario_cache,
    ASSUMED_FUEL_RATES,
)
from backend.services.routing_service import check_osrm_health
from src.geocoding import KNOWN_LANDMARKS, LAT_BOUNDS, LON_BOUNDS

MAX_TEXT_LENGTH = 200

scenarios_bp = Blueprint("scenarios", __name__, url_prefix="/api")


@scenarios_bp.route("/dataset/audit", methods=["GET"])
def get_dataset_audit():
    """Return comprehensive mathematical and provenance audit of the facilities dataset."""
    audit_data = audit_facilities_dataset()
    return jsonify({
        "success": True,
        "data": {
            "status": audit_data["status"],
            "sha256": audit_data["sha256"],
            "total_records": audit_data["total_source_records"],
            "valid_records_count": audit_data["valid_records_count"],
            "invalid_records_count": audit_data["invalid_records_count"],
            "agency_breakdown": audit_data["agency_breakdown"],
            "pairs_under_5m_count": audit_data["pairs_under_5m_count"],
            "pairs_under_5m": audit_data["pairs_under_5m"],
            "flagged_same_name_duplicates_count": audit_data["flagged_same_name_duplicates_count"],
            "flagged_same_name_duplicates": audit_data["flagged_same_name_duplicates"],
            "study_area": audit_data["study_area"],
            "stable_ordering_rule": audit_data["stable_ordering_rule"],
            "indexing_convention": audit_data["indexing_convention"],
        }
    }), 200


@scenarios_bp.route("/global-mst", methods=["GET"])
def get_global_mst_canonical():
    """Canonical alias for Global Haversine MST."""
    from backend.services.data_service import data_service
    algo = request.args.get("algo", "kruskal")
    try:
        mst_data = data_service.get_global_mst(algo=algo)
        return jsonify({"success": True, "data": mst_data}), 200
    except ValueError as ve:
        return jsonify({"success": False, "error": {"code": "INVALID_ALGORITHM", "message": str(ve)}}), 400
    except Exception:
        logger.exception("Error retrieving global MST")
        return jsonify({"success": False, "error": {"code": "MST_ERROR", "message": "An unexpected error occurred while loading the global MST."}}), 500


@scenarios_bp.route("/geocode", methods=["GET"])
def geocode_query():
    """Geocode search query returning candidate locations in Bengaluru."""
    q = request.args.get("q", "").strip().lower()
    if not q:
        return jsonify({"success": False, "error": {"code": "MISSING_QUERY", "message": "Query parameter 'q' is required."}}), 400

    candidates = []
    # 1. Match known landmarks
    for name, (lat, lon, label) in KNOWN_LANDMARKS.items():
        if q in name or name in q:
            candidates.append({
                "label": label,
                "latitude": lat,
                "longitude": lon,
                "type": "landmark",
                "match_type": "exact_or_substring",
            })

    # 2. Match facilities dataset
    audit_data = audit_facilities_dataset()
    for fac in audit_data["facilities"]:
        f_name = fac["facility_name"].lower()
        if q in f_name or q in fac["facility_id"].lower():
            candidates.append({
                "label": f"{fac['facility_name']} ({fac['agency']})",
                "latitude": fac["latitude"],
                "longitude": fac["longitude"],
                "facility_id": fac["facility_id"],
                "agency": fac["agency"],
                "type": "facility",
                "match_type": "facility_catalog",
            })
        if len(candidates) >= 15:
            break

    return jsonify({
        "success": True,
        "query": q,
        "candidates_count": len(candidates),
        "candidates": candidates,
    }), 200


@scenarios_bp.route("/scenarios", methods=["POST"])
def create_scenario():
    """Create and trigger a new incident emergency simulation scenario."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": {"code": "INVALID_JSON", "message": "Request body must be a JSON object."}}), 400

    try:
        lat = float(data.get("incident_lat"))
        lon = float(data.get("incident_lon"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": {"code": "INVALID_COORDINATES", "message": "Numeric 'incident_lat' and 'incident_lon' are required."}}), 400
    if not (math.isfinite(lat) and math.isfinite(lon)) or not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        return jsonify({"success": False, "error": {"code": "INVALID_COORDINATES", "message": "'incident_lat' must be within [-90, 90] and 'incident_lon' within [-180, 180]."}}), 400
    if not (LAT_BOUNDS[0] <= lat <= LAT_BOUNDS[1]) or not (LON_BOUNDS[0] <= lon <= LON_BOUNDS[1]):
        return jsonify({"success": False, "error": {"code": "OUT_OF_STUDY_REGION", "message": f"Coordinates must be inside the Bengaluru study region (lat {LAT_BOUNDS[0]}..{LAT_BOUNDS[1]}, lon {LON_BOUNDS[0]}..{LON_BOUNDS[1]})."}}), 400

    label = str(data.get("incident_label") or "Custom Incident Origin")
    if len(label) > MAX_TEXT_LENGTH:
        return jsonify({"success": False, "error": {"code": "INVALID_LABEL", "message": f"incident_label must be at most {MAX_TEXT_LENGTH} characters."}}), 400
    agency = str(data.get("agency") or "hospital_clinic").strip().lower()
    if agency not in VALID_AGENCIES:
        return jsonify({"success": False, "error": {"code": "INVALID_AGENCY", "message": f"Unknown agency. Allowed values: {sorted(VALID_AGENCIES)}."}}), 400

    incident_category = str(data.get("incident_category") or data.get("category") or "Medical Emergency")
    if len(incident_category) > MAX_TEXT_LENGTH:
        return jsonify({"success": False, "error": {"code": "INVALID_CATEGORY", "message": f"incident_category must be at most {MAX_TEXT_LENGTH} characters."}}), 400
    bypass_cache = bool(data.get("bypass_cache") or data.get("force_refresh") or False)

    try:
        radius_km = float(data.get("radius_km", 5.0))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": {"code": "INVALID_RADIUS", "message": "radius_km must be a valid number."}}), 400
    if not math.isfinite(radius_km) or radius_km < 0.5 or radius_km > 30.0:
        return jsonify({"success": False, "error": {"code": "INVALID_RADIUS", "message": "radius_km must be between 0.5 and 30.0 km."}}), 400

    opt_mode = str(data.get("optimization_mode") or "time").strip().lower()
    if opt_mode not in ("time", "distance", "compromise"):
        return jsonify({"success": False, "error": {"code": "INVALID_OPTIMIZATION_MODE", "message": "optimization_mode must be 'time', 'distance', or 'compromise'."}}), 400

    raw_k = data.get("k_param", 5)
    if isinstance(raw_k, bool):
        return jsonify({"success": False, "error": {"code": "INVALID_K_PARAM", "message": "k_param must be an integer between 0 and 10."}}), 400
    try:
        k_param = int(raw_k)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": {"code": "INVALID_K_PARAM", "message": "k_param must be an integer between 0 and 10."}}), 400
    if k_param < 0 or k_param > 10:
        return jsonify({"success": False, "error": {"code": "INVALID_K_PARAM", "message": "k_param must be between 0 and 10."}}), 400

    algorithm = str(data.get("algorithm") or "auto").strip().lower()
    if algorithm not in ("auto", "prim", "kruskal"):
        return jsonify({"success": False, "error": {"code": "INVALID_ALGORITHM", "message": "algorithm must be 'auto', 'prim', or 'kruskal'."}}), 400

    if scenario_service.count_pending_scenarios() >= scenario_service.MAX_PENDING_SCENARIOS:
        return jsonify({
            "success": False,
            "error": {
                "code": "TOO_MANY_PENDING_SCENARIOS",
                "message": "Server scenario queue is full. Please retry once active jobs finish.",
            },
        }), 429

    # Trigger scenario
    sc_id = create_and_run_scenario(
        incident_lat=lat,
        incident_lon=lon,
        incident_label=label,
        agency=agency,
        radius_km=radius_km,
        optimization_mode=opt_mode,
        k_param=k_param,
        async_mode=True,
        incident_category=incident_category,
        bypass_cache=bypass_cache,
        algorithm=algorithm,
    )

    return jsonify({
        "success": True,
        "data": {
            "scenario_id": sc_id,
            "status": "PENDING",
            "message": "Scenario initialized and running in execution pipeline.",
        }
    }), 202


@scenarios_bp.route("/scenarios/cache/clear", methods=["POST"])
def clear_cache_endpoint():
    """Explicitly invalidate and purge the scenario provenance cache (requires ADMIN_TOKEN)."""
    admin_token = os.getenv("ADMIN_TOKEN", "").strip()
    if not admin_token:
        return jsonify({
            "success": False,
            "error": {
                "code": "CACHE_CLEAR_DISABLED",
                "message": "Cache clearing is disabled unless ADMIN_TOKEN is configured on the server.",
            },
        }), 403

    auth_header = request.headers.get("Authorization", "")
    provided = auth_header[7:].strip() if auth_header.startswith("Bearer ") else request.headers.get("X-Admin-Token", "").strip()
    if not provided or not hmac.compare_digest(provided, admin_token):
        return jsonify({
            "success": False,
            "error": {
                "code": "UNAUTHORIZED",
                "message": "Valid admin token is required to clear the scenario cache.",
            },
        }), 403

    deleted_count = clear_scenario_cache()
    return jsonify({
        "success": True,
        "message": f"Successfully cleared {deleted_count} cached scenario records."
    }), 200


@scenarios_bp.route("/scenarios", methods=["GET"])
def list_scenarios():
    """List recent scenarios executed."""
    scenarios = list_recent_scenarios(limit=30)
    return jsonify({"success": True, "data": scenarios}), 200


@scenarios_bp.route("/scenarios/<scenario_id>/status", methods=["GET"])
def check_scenario_status(scenario_id):
    """Poll scenario pipeline execution stage and status."""
    status_info = get_scenario_status(scenario_id)
    if not status_info:
        return jsonify({"success": False, "error": {"code": "SCENARIO_NOT_FOUND", "message": f"Scenario '{scenario_id}' not found."}}), 404
    data = dict(status_info)
    data["stage"] = status_info.get("stage_index", 1)
    return jsonify({"success": True, "data": data}), 200


@scenarios_bp.route("/scenarios/<scenario_id>", methods=["GET"])
@scenarios_bp.route("/scenarios/<scenario_id>/result", methods=["GET"])
def get_scenario_full_result(scenario_id):
    """Retrieve complete scenario payload once completed."""
    res = get_scenario_result(scenario_id)
    if not res:
        status_info = get_scenario_status(scenario_id)
        if not status_info:
            return jsonify({"success": False, "error": {"code": "SCENARIO_NOT_FOUND", "message": f"Scenario '{scenario_id}' not found."}}), 404
        if status_info["status"] == "FAILED":
            logger.error("Scenario %s failed: %s", scenario_id, status_info.get("error_message"))
            return jsonify({
                "success": False,
                "error": {
                    "code": "PIPELINE_FAILED",
                    "message": "Scenario execution pipeline failed. Check server logs for details."
                }
            }), 500
        if status_info["status"] == "BLOCKED":
            return jsonify({
                "success": False,
                "status": "BLOCKED",
                "error": {
                    "code": "SCENARIO_BLOCKED",
                    "message": "Scenario is blocked because the routing service is unavailable."
                }
            }), 503
        return jsonify({
            "success": True,
            "data": None,
            "status": status_info["status"],
            "stage_index": status_info["stage_index"],
            "stage_name": status_info["stage_name"],
            "message": f"Scenario is {status_info['status']} ({status_info['stage_name']})."
        }), 202
    return jsonify({"success": True, "data": res}), 200


@scenarios_bp.route("/scenarios/<scenario_id>/dispatch", methods=["GET"])
def get_scenario_dispatch_ranking(scenario_id):
    """Retrieve independent facility dispatch ranking table."""
    res = get_scenario_result(scenario_id)
    if not res:
        return jsonify({"success": False, "error": {"code": "RESULT_NOT_READY", "message": "Scenario results not ready."}}), 404
    return jsonify({
        "success": True,
        "scenario_id": scenario_id,
        "agency": res["parameters"]["agency"],
        "dispatch_ranking": res["dispatch_ranking"],
        "top_three": res["dispatch_ranking"][:3],
    }), 200


@scenarios_bp.route("/scenarios/<scenario_id>/network", methods=["GET"])
def get_scenario_network(scenario_id):
    """Retrieve incident-specific road MST / MSF backbone."""
    res = get_scenario_result(scenario_id)
    if not res:
        return jsonify({"success": False, "error": {"code": "RESULT_NOT_READY", "message": "Scenario results not ready."}}), 404
    return jsonify({
        "success": True,
        "scenario_id": scenario_id,
        "network_mst": res["network_mst"],
        "validation": res["validation"],
    }), 200


@scenarios_bp.route("/scenarios/<scenario_id>/tradeoff", methods=["GET"])
def get_scenario_tradeoff(scenario_id):
    """Retrieve compromise multi-objective trade-off curve and regrets."""
    res = get_scenario_result(scenario_id)
    if not res:
        return jsonify({"success": False, "error": {"code": "RESULT_NOT_READY", "message": "Scenario results not ready."}}), 404
    return jsonify({
        "success": True,
        "scenario_id": scenario_id,
        "tradeoff_analysis": res["tradeoff_analysis"],
    }), 200


@scenarios_bp.route("/scenarios/<scenario_id>/trace", methods=["GET"])
def get_scenario_trace(scenario_id):
    """Retrieve algorithm execution trace."""
    res = get_scenario_result(scenario_id)
    if not res:
        return jsonify({"success": False, "error": {"code": "RESULT_NOT_READY", "message": "Scenario results not ready."}}), 404
    return jsonify({
        "success": True,
        "scenario_id": scenario_id,
        "traces": res["traces"],
    }), 200


@scenarios_bp.route("/scenarios/<scenario_id>/export", methods=["GET"])
def export_scenario(scenario_id):
    """Export scenario dispatch ranking and tree edges as CSV or JSON."""
    fmt = request.args.get("format", "json").lower()
    res = get_scenario_result(scenario_id)
    if not res:
        return jsonify({"success": False, "error": {"code": "NOT_READY", "message": "Scenario results not available."}}), 404

    if fmt == "csv":
        import csv
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["rank", "facility_id", "facility_name", "agency", "travel_time_min", "road_distance_km", "haversine_km", "fuel_cost_est_inr"])
        for r in res["dispatch_ranking"]:
            writer.writerow([r["rank"], r["facility_id"], r["facility_name"], r["agency"], r["travel_time_min"], r["road_distance_km"], r["haversine_km"], r["fuel_cost_est_inr"]])
        return Response(output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=scenario_{scenario_id[:8]}_dispatch.csv"})

    return jsonify(res), 200


@scenarios_bp.route("/benchmarks", methods=["GET"])
def get_algorithm_benchmarks():
    """Return empirical runtime benchmarks loaded directly from results/benchmark.json."""
    results_dir = Path(__file__).resolve().parent.parent.parent / "results"
    bench_path = results_dir / "benchmark.json"
    if not bench_path.exists():
        return jsonify({
            "success": False,
            "error": {
                "code": "BENCHMARK_NOT_FOUND",
                "message": "Benchmark results file not found. Run benchmark.py first.",
            },
        }), 404

    try:
        bench_data = json.loads(bench_path.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("Failed to read benchmark results from %s", bench_path)
        return jsonify({
            "success": False,
            "error": {
                "code": "BENCHMARK_READ_ERROR",
                "message": "Unable to read benchmark results.",
            },
        }), 500

    kruskal_median = bench_data.get("kruskal_seconds", {}).get("median")
    prim_median = bench_data.get("prim_seconds", {}).get("median")
    speedup = (
        round(prim_median / kruskal_median, 2)
        if kruskal_median and prim_median
        else None
    )

    scalability_curve = []
    scalability_path = results_dir / "scalability_results.json"
    if scalability_path.exists():
        try:
            scalability_curve = json.loads(scalability_path.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("Failed to read scalability results from %s", scalability_path)

    return jsonify({
        "success": True,
        "data": {
            "environment": {
                "python_version": bench_data.get("python"),
                "os": bench_data.get("platform"),
                "graph_model": f"Complete Undirected Graph K_{bench_data.get('node_count')}",
                "total_vertices": bench_data.get("node_count"),
                "total_edges": bench_data.get("candidate_edge_count"),
                "runs": bench_data.get("runs"),
                "note": bench_data.get("note"),
            },
            "benchmarks": {
                "kruskal_median_runtime_sec": kruskal_median,
                "prim_median_runtime_sec": prim_median,
                "empirical_speedup": speedup,
                "kruskal_seconds": bench_data.get("kruskal_seconds"),
                "prim_seconds": bench_data.get("prim_seconds"),
            },
            "scalability_curve": scalability_curve,
        }
    }), 200


@scenarios_bp.route("/mst/analysis-data", methods=["GET"])
def get_mst_analysis_data():
    """Return parsed results from benchmark.json, validation_report.json, and the Prim and Kruskal MST CSVs."""
    from pathlib import Path
    import csv

    base_dir = Path(__file__).resolve().parent.parent.parent / "results"

    # 1. Benchmark data
    bench_path = base_dir / "benchmark.json"
    bench_data = None
    if bench_path.exists():
        try:
            with open(bench_path, "r", encoding="utf-8") as f:
                bench_data = json.load(f)
        except Exception:
            bench_data = None

    # 2. Validation report data
    val_path = base_dir / "validation_report.json"
    val_data = None
    if val_path.exists():
        try:
            with open(val_path, "r", encoding="utf-8") as f:
                val_data = json.load(f)
        except Exception:
            val_data = None

    # 3. Prim MST edges CSV
    prim_path = base_dir / "prim_mst_edges.csv"
    prim_edges = []
    if prim_path.exists():
        try:
            with open(prim_path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for r in reader:
                    prim_edges.append({
                        "u": r.get("u", ""),
                        "v": r.get("v", ""),
                        "u_name": r.get("u_name", ""),
                        "v_name": r.get("v_name", ""),
                        "u_type": r.get("u_type", ""),
                        "v_type": r.get("v_type", ""),
                        "weight_km": float(r.get("weight_km", 0.0)),
                    })
        except Exception:
            prim_edges = []

    # 4. Kruskal MST edges CSV
    kruskal_path = base_dir / "kruskal_mst_edges.csv"
    kruskal_edges = []
    if kruskal_path.exists():
        try:
            with open(kruskal_path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for r in reader:
                    kruskal_edges.append({
                        "u": r.get("u", ""),
                        "v": r.get("v", ""),
                        "u_name": r.get("u_name", ""),
                        "v_name": r.get("v_name", ""),
                        "u_type": r.get("u_type", ""),
                        "v_type": r.get("v_type", ""),
                        "weight_km": float(r.get("weight_km", 0.0)),
                    })
        except Exception:
            kruskal_edges = []

    return jsonify({
        "success": True,
        "data": {
            "benchmark": bench_data,
            "validation": val_data,
            "prim_edges": prim_edges,
            "kruskal_edges": kruskal_edges,
        }
    }), 200


@scenarios_bp.route("/methodology/manifest", methods=["GET"])
def get_methodology_manifest():
    """Return immutable system parameters, dataset hash, and mathematical references."""
    audit_data = audit_facilities_dataset()
    osrm_status = check_osrm_health()
    return jsonify({
        "success": True,
        "data": {
            "dataset_sha256": audit_data["sha256"],
            "study_area": "Bruhat Bengaluru Mahanagara Palike (BBMP)",
            "earth_radius_km": 6371.0088,
            "weight_units": {
                "global_mst": "millimetres (integer round_half_up(d_km * 10^6))",
                "road_duration": "deciseconds (1s = 10 ds)",
                "road_distance": "decimetres (1m = 10 dm)",
            },
            "fuel_cost_model": "Fixed Project Assumptions",
            "fuel_rates_per_km": ASSUMED_FUEL_RATES,
            "fuel_cost_formula": "Fuel Estimate = Agency Fuel Rate (INR/km) * Direct Road Distance (km)",
            "routing_engine": osrm_status,
            "optimization_modes": [
                {"mode": "time", "formula": "min sum(S_T)", "description": "Minimizes total estimated road travel duration."},
                {"mode": "distance", "formula": "min sum(S_D)", "description": "Minimizes total road distance along fastest routes."},
                {"mode": "compromise", "formula": "k * S_T * D* + (10 - k) * S_D * T*", "description": "Exact integer multi-objective compromise with regret analysis."},
            ]
        }
    }), 200

