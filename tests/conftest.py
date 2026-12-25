import io
import json
import urllib.request
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest

from backend.services import routing_service as rs
from src.mst_network import build_complete_edges, haversine_km, prim_mst


@pytest.fixture
def sample_facilities():
    data = {
        "facility_id": ["h1", "h2", "p1", "f1"],
        "facility_name": ["Hospital 1", "Hospital 2", "Police 1", "Fire 1"],
        "facility_type": ["hospital", "hospital", "police_station", "fire_station"],
        "latitude": [12.9716, 12.9800, 12.9750, 12.9650],
        "longitude": [77.5946, 77.6000, 77.5900, 77.5850],
    }
    return pd.DataFrame(data)


@pytest.fixture
def sample_mst(sample_facilities):
    edges = build_complete_edges(sample_facilities)
    mst, _ = prim_mst(sample_facilities, edges)
    return mst


class _MockHTTPResponse(io.BytesIO):
    """Minimal context-manager HTTP response for mocked OSRM requests."""

    status = 200

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _parse_osrm_coords(path: str):
    marker = "/driving/"
    coords_part = path.split(marker, 1)[1].split("?", 1)[0]
    coords = []
    for token in coords_part.split(";"):
        lon_s, lat_s = token.split(",")
        coords.append((float(lon_s), float(lat_s)))
    return coords


def _mock_osrm_payload(url: str) -> dict:
    parsed = urlparse(url)
    # Note: urlparse splits on ';' into parsed.params, so parse coords from the raw URL.
    raw_path = url.split("?", 1)[0]
    coords = _parse_osrm_coords(raw_path)
    qs = parse_qs(parsed.query)

    if "/table/v1/driving/" in raw_path:
        src_indices = (
            [int(x) for x in qs["sources"][0].split(";")]
            if "sources" in qs
            else list(range(len(coords)))
        )
        dst_indices = (
            [int(x) for x in qs["destinations"][0].split(";")]
            if "destinations" in qs
            else list(range(len(coords)))
        )
        durations = []
        distances = []
        for si in src_indices:
            slon, slat = coords[si]
            dur_row = []
            dist_row = []
            for di in dst_indices:
                dlon, dlat = coords[di]
                if si == di:
                    dist_m = 0.0
                    dur_s = 0.0
                else:
                    # Deterministic road-circuity estimate from Haversine (no network).
                    dist_m = haversine_km(slat, slon, dlat, dlon) * 1000.0 * 1.25
                    dur_s = dist_m / 8.333  # ~30 km/h city speed
                dist_row.append(round(dist_m, 2))
                dur_row.append(round(dur_s, 2))
            distances.append(dist_row)
            durations.append(dur_row)
        return {
            "code": "Ok",
            "durations": durations,
            "distances": distances,
            "sources": [{"location": [lon, lat], "distance": 5.0, "name": ""} for lon, lat in coords],
            "destinations": [{"location": [lon, lat], "distance": 5.0, "name": ""} for lon, lat in coords],
        }

    if "/route/v1/driving/" in parsed.path:
        (ulon, ulat), (vlon, vlat) = coords[0], coords[-1]
        dist_m = haversine_km(ulat, ulon, vlat, vlon) * 1000.0 * 1.25
        dur_s = dist_m / 8.333
        return {
            "code": "Ok",
            "routes": [
                {
                    "distance": round(dist_m, 2),
                    "duration": round(dur_s, 2),
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[ulon, ulat], [vlon, vlat]],
                    },
                }
            ],
        }

    raise AssertionError(f"Unexpected external URL in mocked OSRM test: {url}")


@pytest.fixture
def mock_osrm(monkeypatch, tmp_path):
    """Mock all OSRM HTTP requests so tests run deterministically offline."""
    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        payload = _mock_osrm_payload(url)
        return _MockHTTPResponse(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(rs, "_HEALTH_CACHE", None)
    monkeypatch.setattr(rs, "_HEALTH_CACHE_TIME", 0.0)
    monkeypatch.setattr(rs, "CACHE_DB_PATH", tmp_path / "routes.db")
    monkeypatch.setattr(
        rs,
        "ensure_route_cache_loaded",
        lambda: None,
    )
    # Prevent mocked routes from polluting the real SQLite cache on disk.
    monkeypatch.setattr(rs, "_IN_MEMORY_ROUTE_CACHE", {})
    monkeypatch.setattr(rs, "_IN_MEMORY_GEOMETRY_CACHE", {})
    yield

