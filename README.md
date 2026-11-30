# Minimum-Cost Emergency Communication Network (MST Optimization)

Models **1,255 Bengaluru emergency facilities** (**1,097** hospitals, **138** police stations, and **20** fire stations) as a complete undirected weighted graph ($K_{1255}$ with **786,885** candidate edges) using spherical Haversine straight-line distances ($R = 6371.0088\text{ km}$), constructs Minimum Spanning Trees from scratch with custom **Prim** and **Kruskal** implementations ([src/mst_network.py](src/mst_network.py)), validates both trees independently ([src/validation.py](src/validation.py)), benchmarks runtime ([benchmark.py](benchmark.py)), and provides both a **four-page Streamlit dashboard** ([app.py](app.py)) and a **Flask web application & API** ([backend/flask_app.py](backend/flask_app.py), [frontend/](frontend/)).

## Streamlit Dashboard Screens (`app.py`)

1. **Dashboard** — network KPIs, facility category breakdown, MST totals, and project overview.
2. **Facilities Map** — interactive geospatial map and searchable facility inspector.
3. **MST Network** — interactive Prim / Kruskal spanning tree selector and map visualization.
4. **Comparison & Validation** — Prim vs. Kruskal metric comparison, runtime charts, and automated validation checks.

![Dashboard](screenshots/final/01_dashboard.png)
![Facilities Map](screenshots/final/02_facilities_map.png)
![MST Network (Prim)](screenshots/final/04_mst_prim.png)
![Comparison & Validation](screenshots/final/06_compare_results.png)

## Flask Web Backend & Services (`backend/` & `frontend/`)

- **Flask entrypoint:** [backend/flask_app.py](backend/flask_app.py) serves the static frontend (`frontend/index.html` and `frontend/assets/`) and registers API blueprints from `backend/routes/` (`health`, `facilities`, `network`, `scenarios_bp`).
- **Services (`backend/services/`):**
  - `routing_service.py` — OSRM Table/Route API integration with local SQLite route caching at `data/cache/routes.db`.
  - `scenario_service.py` & `simulator_service.py` — incident scenario orchestration and SQLite persistence at `data/scenarios.db`.
  - `graph_engine.py`, `audit_service.py`, `data_service.py` — graph optimization, LCA validation, dataset auditing, and facility loading.

> **Note:** `data/scenarios.db` and `data/cache/routes.db` are excluded from this repository and are **created automatically on first run**.

## Key Results

From [results/validation_report.json](results/validation_report.json):
- **Facilities (vertices):** `1,255`
- **Candidate edges:** `786,885`
- **Expected & produced MST edges:** `1,254` (both Prim and Kruskal)
- **Prim total distance:** `480.1784 km` (`480.1783984126185 km`, runtime `5.1676 s`)
- **Kruskal total distance:** `480.1784 km` (`480.17839841261844 km`, runtime `1.5836 s`)
- **Absolute difference:** `5.6843e-14 km` (`totals_agree: true`, `validation_passed: true`)

From [results/benchmark.json](results/benchmark.json) (10 runs, edge generation excluded, Python `3.14.7` on `macOS-26.3-arm64`):
- **Prim:** min `4.9383 s`, median `5.0293 s`, mean `5.0494 s`, stdev `0.077 s`
- **Kruskal:** min `1.5609 s`, median `1.5811 s`, mean `1.5834 s`, stdev `0.0168 s`

## Project Structure

```text
minimum-cost-emergency-network-repo/
├─ .gitignore
├─ .streamlit/config.toml
├─ README.md
├─ app.py
├─ run_analysis.py
├─ benchmark.py
├─ benchmark_phase1.py
├─ requirements.txt
├─ requirements-dev.txt
├─ run_server.sh / run_server.bat
├─ run_tests.sh / run_tests.bat
├─ bengaluru_emergency_incidents_mst_study_area_gis_explorer.html
├─ backend/                  # Flask app, routes/, services/ (routing & scenarios)
├─ frontend/                 # Static web frontend served by Flask
├─ src/                      # Core MST, validation, simulation, data quality, geocoding
├─ tests/                    # Automated pytest suite
├─ scripts/                  # Audit, verification, and benchmark scripts
├─ data/processed/           # Processed emergency facility CSV and cost config
├─ data_sources/             # Source register CSV with SHA-256 hashes
├─ docs/                     # PROJECT_REPORT.md and architecture/methodology docs
├─ reports/                  # Data quality & benchmark summaries
├─ results/                  # MST edge CSVs, validation_report.json, benchmark.json
└─ screenshots/final/        # Final dashboard screenshots
```

> **Generated CSV Note:** `results/complete_graph_edges.csv` (all `786,885` candidate edges) is excluded from Git and is regenerated locally by running `python run_analysis.py`.

## Setup & Run Commands

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

Run the MST pipeline, benchmarks, data quality audit, tests, and Streamlit dashboard:

```bash
python run_analysis.py
python benchmark.py
python -m src.data_quality
python -m pytest -v
python -m streamlit run app.py
```

Start the Flask web server & frontend (`http://127.0.0.1:5000`, requires `flask` installed):

```bash
bash run_server.sh
```

*(Note: `run_server.sh` checks for `python3`/`python`, runs `pip install -r requirements.txt`, opens `http://127.0.0.1:5000`, and runs `backend/flask_app.py`.)*

## Limitations & Documentation

- Edge weights represent **Haversine straight-line geographic distances in kilometres**, not road distance, construction cost, traffic conditions, or emergency response time.
- See the full technical report in [docs/PROJECT_REPORT.md](docs/PROJECT_REPORT.md).

## Data Attribution

Facility data derived from OpenStreetMap, © OpenStreetMap contributors, ODbL.
