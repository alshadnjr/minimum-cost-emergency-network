# REPORT.md

Repository: `alshadnjr/minimum-cost-emergency-network`
Branch: `chore/pro-readme`
PR: https://github.com/alshadnjr/minimum-cost-emergency-network/pull/1

## What Changed

### Round 1
1. **Dependencies (`requirements.txt`, `requirements-dev.txt`)**
   - Added `flask>=3.0` to `requirements.txt` (verified `flask` is imported by `backend/flask_app.py`).
   - Did not add `flask-cors` because it is not imported anywhere in the repository (`backend/flask_app.py` sets `Access-Control-Allow-*` headers directly).
   - Added `ruff>=0.6` to `requirements-dev.txt`.
2. **MST decision tracking (`src/mst_network.py`)**
   - Added optional `track_decisions=False` parameter to both `prim_mst` and `kruskal_mst`.
   - Default `track_decisions=False` preserves the exact 2-tuple return `(out, total_weight_km)`.
   - `track_decisions=True` returns a 3-tuple `(out, total_weight_km, decisions)` with `accepted` and `rejected` edge records matching `src/local_mst_comparison.py`.
3. **Pytest configuration (`pytest.ini`)**
   - Configured `testpaths = tests` and `pythonpath = .` so `pytest` runs cleanly without collecting Playwright scripts.
4. **Lint cleanup**
   - Removed 33 unused imports (`F401`) across `src/`, `backend/`, `app.py`, and `tests/`.
5. **CI workflow (`.github/workflows/ci.yml`)**
   - Runs `ruff check --select F401 src/ backend/ app.py tests/` and `pytest -q` on Python 3.12.
6. **License and documentation (`LICENSE`, `README.md`)**
   - Added MIT `LICENSE` (solo author `S.Alshadh <alshadnjr@gmail.com>`).
   - Updated `README.md` with the required structure, real CI badge, Mermaid architecture diagram, limitations, roadmap, and contributing section; removed broken links to missing `screenshots/final/`.

### Round 2 (Offline OSRM Mocking, Type Check, Playwright)
1. **Offline OSRM mock (`tests/conftest.py`, `tests/test_scenario_pipeline.py`, `tests/test_simulator.py`)**
   - Added an explicit `mock_osrm` fixture that intercepts `urllib.request.urlopen` for `/table/v1/driving/` and `/route/v1/driving/` URLs, returns deterministic Haversine × 1.25 road-circuity responses, parses coordinates from the raw URL (avoiding `urlparse` splitting on `;`), and redirects `rs.CACHE_DB_PATH` to `tmp_path / "routes.db"`.
   - Enabled via `pytestmark = pytest.mark.usefixtures("mock_osrm")` in `tests/test_scenario_pipeline.py` and `tests/test_simulator.py`.
   - No tests were skipped, deleted, or weakened.
2. **Type check fix (`backend/flask_app.py`)**
   - Fixed PEP 484 implicit optional on `create_app(config: Optional[Config] = None) -> Flask`.
3. **Playwright cross-platform fixes (`scripts/test_error_handling_playwright.py`, `scripts/test_simulator_playwright.py`)**
   - Replaced hardcoded Windows path `c:\Users\DHAIRYA\...` with `Path(__file__).resolve().parent.parent`.
   - Allowed `FLASK_BASE` override via environment variable (default `http://127.0.0.1:5000`).
   - Switched `p.chromium.launch(channel="msedge", headless=True)` to `p.chromium.launch(headless=True)`.

### Round 3 (Hosted Demo Deployment Config — Not Deployed)
1. Added [`Dockerfile`](Dockerfile) (Python 3.12-slim, `gunicorn -w 2 --timeout 120`, creates `data/cache`, binds to `${PORT:-5000}`).
2. Added [`.dockerignore`](.dockerignore) (excludes `.git`, `.github`, `.venv`, caches, SQLite DBs, tests, scripts, `.env*`).
3. Added [`render.yaml`](render.yaml) (Render free web service blueprint with `/api/health` health check and Python `3.12.8`).
4. Added `gunicorn>=22.0` to `requirements.txt` for production WSGI serving.
5. Added a **Hosted Demo Deployment (Config Prepared, Not Deployed)** section to `README.md` with Render and Docker steps.
6. **Did not deploy** and **did not merge PR #1**, per instructions.

## Commands Run and Results

| Command | Result |
| --- | --- |
| `.venv/bin/python -m pytest tests/ -q --tb=short` (initial baseline) | 3 failed, 93 passed (`TypeError: prim_mst() got an unexpected keyword argument 'track_decisions'`) |
| `.venv/bin/ruff check --select F401 --fix src/ backend/ app.py tests/` | 33 errors fixed, 0 remaining |
| `.venv/bin/pytest -q` (after MST fix) | 96 passed in 7.19s |
| `rm -f data/cache/routes.db data/scenarios.db && OSRM_BASE_URL=http://127.0.0.1:1 .venv/bin/pytest -q` | **96 passed in 7.97s** (offline, mocked OSRM) |
| `.venv/bin/ruff check --select F401,F841,F811,F821 src/ backend/ app.py tests/` | 0 `F401`/`F811`/`F821`; 5 remaining `F841` (unsafe autofixes left untouched) |
| `.venv/bin/mypy --ignore-missing-imports src/mst_network.py src/local_mst_comparison.py src/validation.py backend/flask_app.py` | 0 errors in those 4 files; 33 pre-existing errors in transitively checked `backend/services/*.py` |
| `PORT=5055` Flask + `scripts/test_error_handling_playwright.py` | **PASSED** (HTTP 500 banner shown, retry recovered `1,255` facilities) |
| `PORT=5055` Flask + `scripts/test_simulator_playwright.py` | **PASSED** (1,990 trace events, Prim/Kruskal toggle, incident graph 7 events, parity `480.1784 km`, 0 uncaught JS errors) |
| `.venv/bin/pip-audit -r requirements.txt` | 1 finding: `pillow 13.0.0` (`CVE-2026-137940`, no fix version listed, transitive via `streamlit`) |
| `gitleaks detect --source . --verbose` | `1 commits scanned`, `no leaks found` |
| `gh pr checks 1` (Round 1 commit) | `CI/test (pull_request)` passed in 45s (Round 2 push will trigger a fresh CI run) |

## What Was Mocked

- **OSRM HTTP API** (`/table/v1/driving/` and `/route/v1/driving/`) in `tests/test_scenario_pipeline.py` and `tests/test_simulator.py` via the `mock_osrm` fixture in `tests/conftest.py`.
- **`/api/health` HTTP 500** inside `scripts/test_error_handling_playwright.py` via Playwright route interception (existing test behavior).

## What Is Unverified / Blockers

- **`repo_audit_report.pdf` was not attached or found locally on disk**, so I could not verify or implement any "Now" items listed only inside that PDF (item 3).
- **Strict evaluator review section** was not provided in this prompt/session (item 4). Please paste or attach it to run that review in a new session.
- **Other legacy Playwright scripts** (`scripts/e2e_browser_test.py`, `scripts/test_complete_acceptance.py`, `test_phase1*.py`, etc.) still contain hardcoded `channel="msedge"` / Windows paths and were not modified or run.
- **`backend/services/*.py` mypy errors** (33 pre-existing warnings) were left untouched to keep changes minimal and safe.
- **Transitive `pip-audit` finding** `pillow 13.0.0` (`CVE-2026-137940`) has no published fix version yet.
