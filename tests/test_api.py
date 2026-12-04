"""Tests des endpoints de l'API (bases remplacées par un faux dépôt : aucune vraie base)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.app.filters import VehicleFilters
from backend.app.main import create_app
from data_pipeline.load import StorageError

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)

VEHICLE = {
    "vehicle_id": "a", "vehicle_type": "bicycle", "lat": 48.85, "lon": 2.35,
    "battery_pct": 15.0, "battery_level": "critique", "range_km": 8.5,
    "is_disabled": False, "is_reserved": False, "is_available": True,
    "last_reported": NOW, "snapshot_at": NOW,
}


class FakeRepository:
    def __init__(self, postgres_down=False, cassandra_down=False):
        self.postgres_down = postgres_down
        self.cassandra_down = cassandra_down
        self.calls = []
        self.closed = False

    def _postgres(self, name, *args):
        self.calls.append((name, *args))
        if self.postgres_down:
            raise StorageError("PostgreSQL injoignable")

    def check_postgres(self):
        self._postgres("check_postgres")

    def check_cassandra(self):
        if self.cassandra_down:
            raise StorageError("Cassandra injoignable")

    def kpis(self, filters):
        self._postgres("kpis", filters)
        return {"total": 1, "available": 1, "avg_battery_pct": 15.0, "critical": 1, "low": 0, "disabled": 0,
                "reserved": 0, "avg_range_km": 8.5, "last_ingestion": NOW, "weather": None}

    def vehicles(self, filters, limit, offset):
        self._postgres("vehicles", filters, limit, offset)
        return 1, [VEHICLE]

    def vehicle(self, vehicle_id):
        self._postgres("vehicle", vehicle_id)
        return VEHICLE if vehicle_id == "a" else None

    def distributions(self, filters):
        self._postgres("distributions", filters)
        return {"battery_levels": [{"label": "critique", "count": 1}],
                "range_km": [{"min_km": 0, "max_km": 10, "count": 1}],
                "statuses": [{"label": "disponible", "count": 1}],
                "vehicle_types": [{"label": "bicycle", "count": 1}]}

    def history(self, since, until):
        self._postgres("history", since, until)
        return [{"snapshot_at": NOW, "vehicles_kept": 1, "available": 1, "critical": 1,
                 "avg_battery_pct": 15.0, "avg_range_km": 8.5}]

    def vehicle_history(self, vehicle_id, since, until):
        self.calls.append(("vehicle_history", vehicle_id, since, until))
        if self.cassandra_down:
            raise StorageError("Cassandra injoignable")
        return [{"snapshot_at": NOW, "lat": 48.85, "lon": 2.35, "battery_pct": 15.0,
                 "battery_level": "critique", "range_km": 8.5, "is_available": True}]

    def close(self):
        self.closed = True


def make_client(**kwargs):
    repo = FakeRepository(**kwargs)
    return TestClient(create_app(repo)), repo


@pytest.fixture
def client():
    test_client, repo = make_client()
    with test_client:
        yield test_client, repo
    assert repo.closed  # le dépôt est fermé à l'arrêt de l'API


# --- Santé --------------------------------------------------------------------

@pytest.mark.parametrize(
    "kwargs, code, status, postgres, cassandra",
    [
        ({}, 200, "ok", "ok", "ok"),
        ({"cassandra_down": True}, 200, "dégradé", "ok", "injoignable"),
        ({"postgres_down": True}, 503, "erreur", "injoignable", "ok"),
    ],
)
def test_health(kwargs, code, status, postgres, cassandra):
    test_client, _ = make_client(**kwargs)
    with test_client:
        response = test_client.get("/api/health")
    assert response.status_code == code
    assert response.json() == {"status": status, "postgres": postgres, "cassandra": cassandra}


# --- Indicateurs et filtres ---------------------------------------------------

def test_kpis_without_filters(client):
    test_client, repo = client
    response = test_client.get("/api/kpis")
    assert response.status_code == 200
    assert response.json()["critical"] == 1
    assert repo.calls[-1] == ("kpis", VehicleFilters())


def test_kpis_pass_all_filters(client):
    test_client, repo = client
    response = test_client.get(
        "/api/kpis",
        params={"battery_min": 5, "battery_max": 20, "range_min": 1, "range_max": 30,
                "available": "true", "vehicle_type": "bicycle", "battery_level": "critique"},
    )
    assert response.status_code == 200
    assert repo.calls[-1] == ("kpis", VehicleFilters(5, 20, 1, 30, True, "bicycle", "critique"))


@pytest.mark.parametrize(
    "params",
    [
        {"battery_max": 150},            # batterie hors de 0-100
        {"battery_min": -1},
        {"range_min": -5},
        {"battery_level": "vide"},       # niveau inconnu
        {"available": "peut-etre"},
        {"battery_min": 50, "battery_max": 20},  # minimum > maximum
        {"range_min": 30, "range_max": 10},
    ],
)
def test_invalid_filters_are_rejected(client, params):
    test_client, repo = client
    response = test_client.get("/api/kpis", params=params)
    assert response.status_code == 422
    assert repo.calls == []  # la base n'est pas interrogée


# --- Véhicules ----------------------------------------------------------------

def test_vehicles_list_with_pagination(client):
    test_client, repo = client
    response = test_client.get("/api/vehicles", params={"battery_max": 20, "limit": 50, "offset": 10})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1 and body["count"] == 1
    assert body["limit"] == 50 and body["offset"] == 10
    assert body["items"][0]["vehicle_id"] == "a"
    assert repo.calls[-1] == ("vehicles", VehicleFilters(battery_max=20), 50, 10)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 10_001}, {"offset": -1}])
def test_vehicles_invalid_pagination(client, params):
    test_client, _ = client
    assert test_client.get("/api/vehicles", params=params).status_code == 422


def test_vehicle_found(client):
    test_client, _ = client
    response = test_client.get("/api/vehicles/a")
    assert response.status_code == 200
    assert response.json()["battery_level"] == "critique"


def test_vehicle_unknown_returns_404(client):
    test_client, _ = client
    response = test_client.get("/api/vehicles/zzz")
    assert response.status_code == 404
    assert "zzz" in response.json()["detail"]


def test_distributions(client):
    test_client, repo = client
    response = test_client.get("/api/stats/distributions", params={"available": "false"})
    assert response.status_code == 200
    assert response.json()["range_km"] == [{"min_km": 0, "max_km": 10, "count": 1}]
    assert repo.calls[-1] == ("distributions", VehicleFilters(available=False))


# --- Historique et période ----------------------------------------------------

def test_history_default_period_is_last_24h(client):
    test_client, repo = client
    response = test_client.get("/api/history")
    assert response.status_code == 200
    _, since, until = repo.calls[-1]
    assert until - since == timedelta(hours=24)
    assert until.tzinfo is not None
    assert response.json()["points"][0]["critical"] == 1


def test_history_naive_dates_are_utc(client):
    test_client, repo = client
    response = test_client.get(
        "/api/history", params={"since": "2026-12-01T00:00:00", "until": "2026-12-02T00:00:00"}
    )
    assert response.status_code == 200
    assert repo.calls[-1][1:] == (
        datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc)
    )


def test_history_since_after_until(client):
    test_client, _ = client
    response = test_client.get(
        "/api/history", params={"since": "2026-12-02T00:00:00Z", "until": "2026-12-01T00:00:00Z"}
    )
    assert response.status_code == 422


def test_vehicle_history(client):
    test_client, repo = client
    response = test_client.get("/api/vehicles/a/history", params={"until": "2026-12-04T12:00:00Z"})
    assert response.status_code == 200
    body = response.json()
    assert body["vehicle_id"] == "a" and len(body["points"]) == 1
    assert repo.calls[-1] == ("vehicle_history", "a", NOW - timedelta(hours=24), NOW)


def test_vehicle_history_limited_to_7_days(client):
    test_client, _ = client
    response = test_client.get(
        "/api/vehicles/a/history",
        params={"since": "2026-11-20T00:00:00Z", "until": "2026-12-04T00:00:00Z"},
    )
    assert response.status_code == 422


# --- Bases en panne -----------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/kpis", "/api/vehicles", "/api/vehicles/a",
                                  "/api/stats/distributions", "/api/history"])
def test_postgres_down_returns_503(path):
    test_client, _ = make_client(postgres_down=True)
    with test_client:
        response = test_client.get(path)
    assert response.status_code == 503
    assert response.json() == {"detail": "Base de données indisponible"}


def test_cassandra_down_only_breaks_vehicle_history():
    test_client, _ = make_client(cassandra_down=True)
    with test_client:
        assert test_client.get("/api/kpis").status_code == 200
        assert test_client.get("/api/vehicles/a/history").status_code == 503


def test_openapi_documents_all_endpoints(client):
    test_client, _ = client
    paths = test_client.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/api/health", "/api/kpis", "/api/vehicles", "/api/vehicles/{vehicle_id}",
        "/api/vehicles/{vehicle_id}/history", "/api/stats/distributions", "/api/history",
    }
