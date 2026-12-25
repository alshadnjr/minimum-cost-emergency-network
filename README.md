# Minimum-Cost Emergency Communication Network

Prim vs Kruskal Minimum Spanning Tree (MST) network modeling 1,255 Bengaluru emergency facilities with a Streamlit dashboard and Flask API.

[![CI](https://github.com/alshadnjr/minimum-cost-emergency-network/actions/workflows/ci.yml/badge.svg)](https://github.com/alshadnjr/minimum-cost-emergency-network/actions/workflows/ci.yml)

## Screenshots

TODO: Capture and commit real screenshots of the Streamlit dashboard and Flask web UI (the previously referenced `screenshots/final/` directory is not present in this repository).

## Hosted Demo Deployment (Config Prepared, Not Deployed)

Deployment configuration is prepared for the Flask web app and API (`backend.flask_app:create_app()`), which serves both `frontend/` and `/api/*`. No live deployment has been created yet.

### Option A: Render (`render.yaml`)

1. Sign in to Render and connect `alshadnjr/minimum-cost-emergency-network`.
2. Choose **New -> Blueprint** and point it to `render.yaml` on the target branch.
3. Confirm the web service uses:
   - Build command: `pip install --upgrade pip && pip install -r requirements-web.txt`
   - Start command: `gunicorn -w 1 --threads 4 --timeout 120 -b 0.0.0.0:$PORT "backend.flask_app:create_app()"`
   - Health check path: `/api/health`
4. Optional: set `OSRM_BASE_URL` if you run a private OSRM server; otherwise the app falls back to public OSRM when reachable and creates local SQLite files (`data/cache/routes.db`, `data/scenarios.db`) on first run.
5. After deploy, verify `GET /api/health` returns `200` and `/` loads the dashboard.

### Option B: Docker (`Dockerfile`)

The image installs only `requirements-web.txt` (Flask + gunicorn, no Streamlit), runs as non-root `appuser` with writable `/app/data`, uses `exec gunicorn -w 1 --threads 4`, and defines a `HEALTHCHECK` against `/api/health`.

```bash
docker build -t emergency-network .
docker run --rm -p 5000:5000 emergency-network
```

Open `http://127.0.0.1:5000` and verify `http://127.0.0.1:5000/api/health`. Note that free/ephemeral container filesystems reset `data/cache/routes.db` and `data/scenarios.db` on restart unless a persistent volume is mounted at `/app/data`.

## Problem

Planning a minimum-length communication backbone across 1,255 emergency facilities (1,097 hospitals, 138 police stations, and 20 fire stations) yields a complete graph of 786,885 candidate edges. This project implements Prim and Kruskal algorithms from scratch, independently validates both trees, benchmarks their runtimes, and exposes interactive tools to explore local incident subgraphs.

## Features

- Custom Prim and Kruskal MST implementations (`src/mst_network.py`) using spherical Haversine distance (`R = 6371.0088 km`).
- Optional `track_decisions=True` mode on `prim_mst` and `kruskal_mst` to record accepted and rejected edges while preserving the default 2-tuple return signature `(tree_df, total_weight_km)`.
- Local incident comparison graph builder (`src/local_mst_comparison.py`) guaranteeing nearest hospital, police station, and fire station inclusion.
- Independent MST validation (`src/validation.py`) checking edge count, connectivity, cycles, valid facility IDs, and weight accuracy.
- Four-page Streamlit dashboard (`app.py`): Dashboard, Facilities Map, MST Network, and Comparison & Validation.
- Flask web server and REST API (`backend/flask_app.py`) serving `frontend/` plus `/api/health`, `/api/facilities`, `/api/mst/full`, and scenario endpoints.
- OSRM routing integration (`backend/services/routing_service.py`) with local SQLite route caching at `data/cache/routes.db` and scenario persistence at `data/scenarios.db` (created automatically on first run).

## Quick Start

```bash
git clone https://github.com/alshadnjr/minimum-cost-emergency-network.git
cd minimum-cost-emergency-network
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

Run the test suite:

```bash
pytest -q
```

Run the Streamlit dashboard:

```bash
python -m streamlit run app.py
```

Run the Flask backend and web frontend (`http://127.0.0.1:5000`):

```bash
python backend/flask_app.py
```

Run the offline MST analysis pipeline, benchmark, and data quality audit:

```bash
python run_analysis.py
python benchmark.py
python -m src.data_quality
```

## Architecture

```mermaid
flowchart TD
    Data["data/processed/emergency_facilities.csv"] --> Core["src/mst_network.py (Prim & Kruskal)"]
    Core --> Local["src/local_mst_comparison.py"]
    Core --> Validate["src/validation.py"]
    Core --> Results["results/ (CSVs & JSON reports)"]
    Core --> Streamlit["app.py (Streamlit Dashboard)"]
    Data --> Flask["backend/flask_app.py (Flask API)"]
    Flask --> Routing["backend/services/routing_service.py (OSRM + SQLite cache)"]
    Flask --> Scenarios["backend/services/scenario_service.py (SQLite)"]
    Flask --> Frontend["frontend/index.html & assets/"]
```

## Verified Results

From `results/validation_report.json`:

- Facilities (vertices): `1,255`
- Candidate edges: `786,885`
- Expected and produced MST edges: `1,254` (both Prim and Kruskal)
- Prim total distance: `480.1783984126185 km` (runtime `5.1676 s`)
- Kruskal total distance: `480.17839841261844 km` (runtime `1.5836 s`)
- Absolute difference: `5.6843e-14 km` (`totals_agree: true`, `validation_passed: true`)

## Tech Stack

- **Core & Data:** Python, NumPy, pandas
- **Dashboards & Web:** Streamlit, Folium, streamlit-folium, Plotly, Flask
- **Routing & Persistence:** OSRM public API (optional), SQLite (`data/cache/routes.db`, `data/scenarios.db`)
- **Testing & Lint:** pytest, ruff, GitHub Actions

## Test Commands

```bash
pytest -q
ruff check --select F401 src/ backend/ app.py tests/
```

`pytest.ini` configures `testpaths = tests` and `pythonpath = .` so running `pytest` directly does not attempt to collect Playwright scripts in the repository root or `scripts/`.

## Limitations

- Edge weights in the global MST represent Haversine straight-line geographic distances in kilometres, not road distance, construction cost, traffic conditions, or emergency response time.
- Road routing features in `backend/services/routing_service.py` depend on an external OSRM server when no local SQLite cache entry exists.
- `pip-audit -r requirements.txt` reported one transitive vulnerability: `pillow 13.0.0` (`CVE-2026-137940`, no fix version published at scan time, pulled in via `streamlit`).
- `results/complete_graph_edges.csv` (all 786,885 candidate edges) is excluded from Git and regenerated by `python run_analysis.py`.
- Facility data is derived from OpenStreetMap, (c) OpenStreetMap contributors, ODbL.

## Roadmap

- Add real captured screenshots of the Streamlit dashboard and Flask UI.
- Consolidate duplicate MST implementations across `src/mst_network.py` and `backend/services/graph_engine.py`.
- Complete full lint and `mypy` type-annotation cleanup across `backend/services/`.
- Add a Playwright E2E CI job once browser dependencies are pinned.

## Contributing

1. Create a feature branch from `main`.
2. Make focused changes and add or update tests in `tests/`.
3. Run `ruff check --select F401 src/ backend/ app.py tests/` and `pytest -q`.
4. Open a pull request describing the change and test output.

## License

No license is granted for this repository pending agreement from all project contributors. All OpenStreetMap data attribution remains intact.

## Team Project

This project was developed as a team academic project. Other contributors are not listed individually here.

## My contributions

- Built the Streamlit dashboard (`app.py`) with Prim and Kruskal map views.
- Added independent MST validation checks (`src/validation.py`) and tests (`tests/test_mst.py`).
- Added runtime benchmarking (`benchmark.py`) and facility data quality checks (`src/data_quality.py`).
