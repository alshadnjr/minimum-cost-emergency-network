# REPORT.md

Repository: `alshadnjr/minimum-cost-emergency-network`
Branch: `chore/pro-readme`
PR: https://github.com/alshadnjr/minimum-cost-emergency-network/pull/1

## Changes

### Dependencies, MST, Lint & CI
- Split requirements: added `requirements-web.txt` (`flask>=3.0`, `gunicorn>=22.0`) for the Flask image and kept full app dependencies (Streamlit, pandas, numpy, folium, streamlit-folium, plotly) in `requirements.txt` via `-r requirements-web.txt`. (`flask-cors` is not imported anywhere in the repo.)
- Added `ruff>=0.6` to `requirements-dev.txt`.
- Added optional `track_decisions=False` to `prim_mst` and `kruskal_mst` in `src/mst_network.py` while keeping the default 2-tuple return signature `(out, total_weight_km)`.
- Added `pytest.ini` (`testpaths = tests`, `pythonpath = .`).
- Fixed 33 unused imports (`F401`) across `src/`, `backend/`, `app.py`, and `tests/`.
- Added `.github/workflows/ci.yml` running `ruff check --select F401 src/ backend/ app.py tests/`, `pytest -q`, and a Docker build + non-root UID + `/api/health` smoke test job.
- Hardened `Dockerfile`, `.dockerignore`, and `render.yaml` (non-root `appuser` with writable `/app/data`, `exec gunicorn -w 1 --threads 4`, `HEALTHCHECK`, minimal runtime COPY and `.dockerignore` exclusions). Config only; not deployed.

### Offline Tests & Playwright
- Added `mock_osrm` fixture in `tests/conftest.py` (used by `tests/test_scenario_pipeline.py` and `tests/test_simulator.py`) returning deterministic Haversine x 1.25 responses and redirecting `CACHE_DB_PATH` to `tmp_path / "routes.db"`. Parsed OSRM coordinates from the raw URL so `urlparse` does not split on `;`.
- Fixed `create_app(config: Optional[Config] = None)` in `backend/flask_app.py`.
- Updated `scripts/test_error_handling_playwright.py` and `scripts/test_simulator_playwright.py` to use `Path(__file__).resolve().parent.parent`, `FLASK_BASE` env var, and default headless Chromium.

### Security, Validation, Caching & Cleanup
1. **No error detail leaks** (`backend/routes/scenarios_bp.py`, `backend/routes/network.py`, `backend/routes/facilities.py`, `backend/routes/health.py`, `backend/services/scenario_service.py`): exceptions and tracebacks are logged server-side with `logger.exception(...)`; clients receive generic error messages.
2. **Protected cache clear** (`backend/routes/scenarios_bp.py`): `POST /api/scenarios/cache/clear` returns `403` unless `ADMIN_TOKEN` is set in the environment and supplied via `Authorization: Bearer <token>` or `X-Admin-Token` (compared with `hmac.compare_digest`).
3. **Strict scenario input validation** (`backend/routes/scenarios_bp.py`): `POST /api/scenarios` returns `400` for non-dict JSON, non-numeric/`NaN`/`inf`/out-of-range coordinates or `radius_km`, unknown `agency`, invalid or out-of-range `k_param`, invalid `optimization_mode`, and invalid `algorithm`.
4. **SQLite WAL, busy timeout, and bounded threads** (`backend/services/scenario_service.py`, `backend/services/routing_service.py`, `backend/services/simulator_service.py`): enabled `timeout=5.0`, `PRAGMA journal_mode=WAL`, and `PRAGMA busy_timeout=5000`; replaced unbounded `threading.Thread` scenario spawns with `_SCENARIO_EXECUTOR = ThreadPoolExecutor(max_workers=2)`.
5. **Cached dataset audit** (`backend/services/audit_service.py`): cached `audit_facilities_dataset()` by `(st_mtime_ns, st_size)` with thread safety and `clear_audit_cache()`.
6. **Cycle detection test** (`tests/test_mst.py`): replaced the duplicate-edge test with a true 3-edge cycle (`n0-n1-n2-n0` with isolated `n3`) and explicitly asserted `edge_count_is_V_minus_1 is True`, `acyclic is False`, and `connected_and_spans_all_facilities is False`.
7. **Benchmark endpoint** (`backend/routes/scenarios_bp.py`): `GET /api/benchmarks` now reads runtime and environment metadata directly from `results/benchmark.json` (and `results/scalability_results.json` when present) instead of hardcoded strings.
8. **README & REPORT cleanup**: updated roadmap items and removed stale notes.
9. **Relative paths in scripts**: replaced hardcoded `c:\Users\DHAIRYA\...` paths with `Path(__file__).resolve().parent.parent` in `scripts/test_fresh_osrm.py`, `scripts/measure_performance.py`, `scripts/diagnose_map_blank_screen.py`, `scripts/test_complete_acceptance.py`, `scripts/verify_scenario_measurements.py`, and `scripts/investigate_discrepancy.py`.
10. **License removed**: deleted `LICENSE` and removed the MIT badge from `README.md` pending authorship confirmation. All credits and OpenStreetMap attribution are preserved.

### Final Merge Blockers Fixed
All 6 reported blockers were verified as real with failing tests in `tests/test_security_and_regressions.py` before fixing (`14 failed` before fix, `128 passed` after):
1. **Input caps, study region bounds, and pending job cap** (`backend/routes/scenarios_bp.py`, `backend/services/scenario_service.py`): capped `incident_label` and `incident_category` at `200` chars (`400`), validated coordinates against `LAT_BOUNDS` (`12.70..13.30`) and `LON_BOUNDS` (`77.30..77.90`) from `src/geocoding.py` (`400`), and added `MAX_PENDING_SCENARIOS = 8` / `count_pending_scenarios()` returning `429` when full.
2. **Dataset SHA-256 cache invalidation** (`backend/services/data_service.py`, `backend/services/scenario_service.py`): added cached `dataset_sha256` property on `DataService` and removed the `try/except` fallback that swallowed missing attribute errors in `compute_scenario_cache_key`.
3. **Incident trace on candidate edges** (`backend/services/scenario_service.py`, `backend/services/simulator_service.py`): stored `candidate_edges` in `scenario_result` and updated `SimulatorService._get_incident_trace` to run on `candidate_edges` (falling back to MST edges only for legacy rows). Verified Kruskal emits `EDGE_REJECTED` events on complete incident graphs.
4. **Compromise mode optimality validation** (`backend/services/scenario_service.py`): computed exact compromise weights `k * s_t * d_star + (10 - k) * s_d * t_star` for LCA validation and recorded `weight_key` in `validation.optimality`.
5. **Final status code for `BLOCKED` scenarios** (`backend/routes/scenarios_bp.py`): `GET /api/scenarios/<id>` now returns `503` with `success: False` instead of `202` when status is `BLOCKED`.
6. **Removed wildcard CORS & added security headers** (`backend/flask_app.py`): removed `Access-Control-Allow-Origin: *` (frontend is same-origin) and added `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Permissions-Policy: geolocation=(), microphone=(), camera=()`.

## Verification

- **Regression tests before fixes** (`pytest tests/test_security_and_regressions.py -q --tb=line`): Round 2 security tests `17 failed, 1 passed`; Round 4 merge-blocker tests `14 failed`.
- **Full offline test suite** (`rm -f data/cache/routes.db data/scenarios.db && OSRM_BASE_URL=http://127.0.0.1:1 .venv/bin/pytest -q`): `128 passed in 5.56s`.
- **Lint** (`ruff check --select F401 src/ backend/ app.py tests/`): `All checks passed!`.
- **Playwright** (`PORT=5056` after CORS/header changes): `scripts/test_error_handling_playwright.py` passed (error banner shown, retry recovered `1,255` facilities). Previously `scripts/test_simulator_playwright.py` also passed (`1,990` trace events, `0` uncaught JS errors).
- **Docker** (local build verified): non-root `uid=999(appuser)`, writable `/app/data`, `streamlit installed: False`, HTTP `200` on `/`, `/api/health`, `/api/facilities`, `/api/mst/full`, `/api/benchmarks`.
- **Secret scan** (`gitleaks detect --source . --verbose`): no leaks found.
- **Dependency audit** (`pip-audit -r requirements.txt`): `pillow 13.0.0` (`CVE-2026-137940`, no fix version published yet, transitive via `streamlit`; not installed in the Flask Docker image).

## Deferred ("Can Wait") Items

- Consolidating duplicate MST implementations between `src/mst_network.py` and `backend/services/graph_engine.py`.
- Full `ruff` lint cleanup (remaining `F841` unused local variables and style rules) and full `mypy` cleanup across `backend/services/*.py` (33 pre-existing warnings).
- Historical pytest output transcripts in `docs/*.md` and `*_evidence_report.md` still contain original Windows path logs from when those reports were captured.
- Legacy Playwright scripts (`scripts/e2e_browser_test.py`, `scripts/capture_browser_evidence.py`, `test_phase1*.py`, etc.) still specify `channel="msedge"`.
- Adding Content-Security-Policy (CSP) once inline scripts/styles in `frontend/index.html` are reviewed or migrated.
- Real screenshots of the Streamlit dashboard and Flask web UI.
