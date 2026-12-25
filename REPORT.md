# REPORT.md

Repository: `alshadnjr/minimum-cost-emergency-network`
Branch: `chore/pro-readme`

## What Changed

1. **Dependencies (`requirements.txt`, `requirements-dev.txt`)**
   - Added `flask>=3.0` to `requirements.txt` (verified `flask` is imported by `backend/flask_app.py`).
   - Did not add `flask-cors` because it is not imported anywhere in the repository (`backend/flask_app.py` sets `Access-Control-Allow-*` headers directly).
   - Added `ruff>=0.6` to `requirements-dev.txt`.
2. **MST decision tracking (`src/mst_network.py`)**
   - Added optional `track_decisions=False` parameter to both `prim_mst` and `kruskal_mst`.
   - When `track_decisions=False` (default), both functions preserve their exact existing 2-tuple return `(out, total_weight_km)`.
   - When `track_decisions=True`, both functions return a 3-tuple `(out, total_weight_km, decisions)` with `accepted` and `rejected` edge records matching what `src/local_mst_comparison.py` expects.
   - Fixed the empty-node guard in `prim_mst` to respect `track_decisions=True`.
3. **Pytest configuration (`pytest.ini`)**
   - Configured `testpaths = tests` and `pythonpath = .` so `pytest` runs cleanly without failing on root/scripts Playwright files when `playwright` is not installed.
4. **Lint cleanup**
   - Removed 33 unused imports (`F401`) across `src/`, `backend/`, `app.py`, and `tests/` using `ruff check --select F401 --fix`.
5. **CI workflow (`.github/workflows/ci.yml`)**
   - Added GitHub Actions workflow running `ruff check --select F401 src/ backend/ app.py tests/` and `pytest -q` on Python 3.12.
6. **License and documentation (`LICENSE`, `README.md`)**
   - Added MIT `LICENSE` (verified solo author `S.Alshadh <alshadnjr@gmail.com>` in git history).
   - Updated `README.md` to follow the required structure, remove broken links to the missing `screenshots/final/` directory, add a real CI badge, Mermaid architecture diagram, limitations, roadmap, and contributing section.

## Commands Run and Results

| Command | Result |
| --- | --- |
| `.venv/bin/python -m pytest tests/ -q --tb=short` (baseline) | 3 failed, 93 passed (`TypeError: prim_mst() got an unexpected keyword argument 'track_decisions'`) |
| `.venv/bin/ruff check --select F401 --fix src/ backend/ app.py tests/` | 33 errors fixed, 0 remaining |
| `.venv/bin/pytest -q` (after fix) | **96 passed in 7.19s** |
| `.venv/bin/ruff check --select F401,F841,F811,F821 src/ backend/ app.py tests/` | 0 `F401`/`F811`/`F821` errors; 5 remaining `F841` (unused local variables, left untouched as unsafe autofixes) |
| `.venv/bin/pip-audit -r requirements.txt` | 1 finding: `pillow 13.0.0` (`CVE-2026-137940`, no fix version listed, transitive via `streamlit`) |
| `gitleaks detect --source . --verbose` | `1 commits scanned`, `no leaks found` |

## What Is Unverified

- `repo_audit_report.pdf` was not found locally on disk; findings were re-verified directly against the repository.
- Playwright browser scripts in the root directory and `scripts/` were not installed or executed in this environment.
- Live Streamlit UI rendering and screenshot capture were not performed; `README.md` leaves a TODO rather than referencing missing files.
- `pip-audit` vulnerability `CVE-2026-137940` in transitive dependency `pillow 13.0.0` has no fix version reported yet.
