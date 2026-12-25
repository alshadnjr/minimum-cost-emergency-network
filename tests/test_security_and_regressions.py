"""Regression tests for security, validation, caching, concurrency, and benchmark bugs."""
import json
from pathlib import Path

import pytest

from backend.flask_app import create_app
from backend.services import audit_service, routing_service, scenario_service


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# 1. Never return tracebacks, file paths, or str(e) to clients
def test_routes_do_not_leak_exception_details(client, monkeypatch):
    from backend.services.data_service import data_service
    from backend.services.simulator_service import simulator_service

    secret_err = "Traceback /Users/secret/path/db.sqlite internal BOOM"

    def boom(*args, **kwargs):
        raise RuntimeError(secret_err)

    def missing(*args, **kwargs):
        raise FileNotFoundError("/Users/secret/missing.csv")

    monkeypatch.setattr(data_service, "get_global_mst", boom)
    res = client.get("/api/global-mst")
    assert res.status_code == 500
    assert "/Users/secret" not in res.get_data(as_text=True)
    assert "internal BOOM" not in res.get_data(as_text=True)

    monkeypatch.setattr(simulator_service, "get_algorithm_trace", boom)
    res = client.get("/api/mst/trace?graph=global&algo=kruskal")
    assert res.status_code == 500
    assert "/Users/secret" not in res.get_data(as_text=True)
    assert "internal BOOM" not in res.get_data(as_text=True)

    monkeypatch.setattr(simulator_service, "get_comparison_trace", boom)
    res = client.get("/api/mst/compare?graph=global")
    assert res.status_code == 500
    assert "/Users/secret" not in res.get_data(as_text=True)
    assert "internal BOOM" not in res.get_data(as_text=True)

    monkeypatch.setattr(data_service, "get_facilities", missing)
    res = client.get("/api/facilities")
    assert res.status_code == 500
    assert "/Users/secret" not in res.get_data(as_text=True)

    monkeypatch.setattr(data_service, "get_global_mst", missing)
    res = client.get("/api/mst/full")
    assert res.status_code == 500
    assert "/Users/secret" not in res.get_data(as_text=True)

    import sys
    scenarios_mod = sys.modules["backend.routes.scenarios_bp"]
    monkeypatch.setattr(scenarios_mod, "get_scenario_result", lambda sid: None)
    monkeypatch.setattr(
        scenarios_mod,
        "get_scenario_status",
        lambda sid: {"status": "FAILED", "error_message": secret_err, "stage_index": 2, "stage_name": "Failed"},
    )
    res = client.get("/api/scenarios/test-id")
    assert res.status_code == 500
    assert "/Users/secret" not in res.get_data(as_text=True)
    assert "Traceback" not in res.get_data(as_text=True)


# 2. Disable /api/scenarios/cache/clear unless admin token from env var is supplied
def test_cache_clear_requires_admin_token(client, monkeypatch):
    # Disabled when env var is not configured
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    res = client.post("/api/scenarios/cache/clear")
    assert res.status_code == 403

    # Rejected when token is missing or wrong
    monkeypatch.setenv("ADMIN_TOKEN", "s3cr3t-token")
    assert client.post("/api/scenarios/cache/clear").status_code == 403
    assert (
        client.post(
            "/api/scenarios/cache/clear",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 403
    )

    # Allowed when valid token is supplied
    import sys
    scenarios_mod = sys.modules["backend.routes.scenarios_bp"]
    monkeypatch.setattr(scenarios_mod, "clear_scenario_cache", lambda: 0)
    res = client.post(
        "/api/scenarios/cache/clear",
        headers={"Authorization": "Bearer s3cr3t-token"},
    )
    assert res.status_code == 200


# 3. Return 400 for invalid, NaN, inf, out-of-range input, and unknown agency
@pytest.mark.parametrize(
    "payload",
    [
        {"incident_lat": float("nan"), "incident_lon": 77.59},
        {"incident_lat": 12.97, "incident_lon": float("inf")},
        {"incident_lat": 95.0, "incident_lon": 77.59},
        {"incident_lat": 12.97, "incident_lon": -190.0},
        {"incident_lat": 12.97, "incident_lon": 77.59, "radius_km": float("nan")},
        {"incident_lat": 12.97, "incident_lon": 77.59, "radius_km": 100.0},
        {"incident_lat": 12.97, "incident_lon": 77.59, "agency": "spaceship"},
        {"incident_lat": 12.97, "incident_lon": 77.59, "k_param": "abc"},
        {"incident_lat": 12.97, "incident_lon": 77.59, "k_param": 99},
        {"incident_lat": 12.97, "incident_lon": 77.59, "optimization_mode": "bogus"},
        {"incident_lat": 12.97, "incident_lon": 77.59, "algorithm": "bogus"},
    ],
)
def test_create_scenario_rejects_bad_input(client, payload):
    raw = json.dumps(payload, allow_nan=True)
    res = client.post("/api/scenarios", data=raw, content_type="application/json")
    assert res.status_code == 400


# 4. SQLite WAL + busy_timeout configured and bounded background executor exists
def test_sqlite_uses_wal_and_busy_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(scenario_service, "DB_PATH", tmp_path / "scenarios.db")
    conn = scenario_service.get_scenario_db()
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert journal_mode.lower() == "wal"
        assert busy_timeout >= 5000
    finally:
        conn.close()

    monkeypatch.setattr(routing_service, "CACHE_DB_PATH", tmp_path / "routes.db")
    rconn = routing_service.get_db_connection()
    try:
        journal_mode = rconn.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = rconn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert journal_mode.lower() == "wal"
        assert busy_timeout >= 5000
    finally:
        rconn.close()


def test_scenario_executor_is_bounded():
    from concurrent.futures import ThreadPoolExecutor

    executor = getattr(scenario_service, "_SCENARIO_EXECUTOR", None)
    assert isinstance(executor, ThreadPoolExecutor)
    assert 1 <= executor._max_workers <= 4


# 5. Geocode dataset audit is cached across requests
def test_audit_facilities_dataset_is_cached():
    audit_service.clear_audit_cache() if hasattr(audit_service, "clear_audit_cache") else None
    first = audit_service.audit_facilities_dataset()
    second = audit_service.audit_facilities_dataset()
    assert first is second


# 7. Benchmarks endpoint reads metadata from results/benchmark.json
def test_benchmarks_endpoint_reads_results_file(client):
    bench_path = Path(__file__).resolve().parent.parent / "results" / "benchmark.json"
    expected = json.loads(bench_path.read_text(encoding="utf-8"))
    res = client.get("/api/benchmarks")
    assert res.status_code == 200
    data = res.get_json()["data"]
    assert data["environment"]["python_version"] == expected["python"]
    assert data["environment"]["os"] == expected["platform"]
    assert data["benchmarks"]["kruskal_median_runtime_sec"] == expected["kruskal_seconds"]["median"]
    assert data["benchmarks"]["prim_median_runtime_sec"] == expected["prim_seconds"]["median"]


# 9. No hardcoded C:\Users paths in Python scripts
def test_no_hardcoded_windows_user_paths_in_scripts():
    scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
    offenders = []
    for path in sorted(scripts_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "c:\\users\\" in text.lower():
            offenders.append(path.name)
    assert offenders == []
