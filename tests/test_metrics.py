"""Tests de la page /metrics (Prometheus) de l'API, avec le faux dépôt des tests de l'API."""
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from backend.app.main import create_app
from data_pipeline.load import StorageError
from tests.test_api import NOW, FakeRepository


def scrape(test_client):
    """Lit /metrics et renvoie {(nom, étiquettes triées): valeur}."""
    response = test_client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    samples = {}
    for family in text_string_to_metric_families(response.text):
        for sample in family.samples:
            samples[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
    return samples


def requests_count(samples, route, status, method="GET"):
    key = ("urban_mobility_http_requests_total",
           (("method", method), ("route", route), ("status", status)))
    return samples.get(key, 0)


def test_storage_metrics_when_everything_is_up():
    with TestClient(create_app(FakeRepository())) as test_client:
        samples = scrape(test_client)
    assert samples[("urban_mobility_postgres_up", ())] == 1
    assert samples[("urban_mobility_cassandra_up", ())] == 1
    assert samples[("urban_mobility_vehicles", ())] == 1
    assert samples[("urban_mobility_last_collection_timestamp_seconds", ())] == NOW.timestamp()


def test_requests_are_counted_by_route_template_and_status():
    with TestClient(create_app(FakeRepository())) as test_client:
        test_client.get("/api/health")
        test_client.get("/api/vehicles/a")
        test_client.get("/api/vehicles/inconnu")   # 404 : même route que /a
        test_client.get("/api/kpis?battery_min=200")  # 422
        test_client.get("/nexiste/pas")
        samples = scrape(test_client)
    assert requests_count(samples, "/api/health", "200") == 1
    assert requests_count(samples, "/api/vehicles/{vehicle_id}", "200") == 1
    assert requests_count(samples, "/api/vehicles/{vehicle_id}", "404") == 1
    assert requests_count(samples, "/api/kpis", "422") == 1
    assert requests_count(samples, "non_trouvee", "404") == 1
    # une seule série par modèle de route, jamais l'identifiant du véhicule
    assert not any("inconnu" in str(labels) for _, labels in samples)
    histogram_count = ("urban_mobility_http_request_duration_seconds_count",
                       (("method", "GET"), ("route", "/api/vehicles/{vehicle_id}")))
    assert samples[histogram_count] == 2


def test_metrics_page_is_not_counted():
    with TestClient(create_app(FakeRepository())) as test_client:
        scrape(test_client)
        samples = scrape(test_client)
    assert requests_count(samples, "/metrics", "200") == 0


def test_unhandled_error_is_counted_as_500():
    class BrokenRepository(FakeRepository):
        def vehicles(self, filters, limit, offset):
            raise RuntimeError("bug")

    app = create_app(BrokenRepository())
    with TestClient(app, raise_server_exceptions=False) as test_client:
        assert test_client.get("/api/vehicles").status_code == 500
        samples = scrape(test_client)
    assert requests_count(samples, "/api/vehicles", "500") == 1


def test_postgres_down_gives_no_data_figures():
    with TestClient(create_app(FakeRepository(postgres_down=True))) as test_client:
        samples = scrape(test_client)
    assert samples[("urban_mobility_postgres_up", ())] == 0
    assert samples[("urban_mobility_cassandra_up", ())] == 1
    assert ("urban_mobility_vehicles", ()) not in samples
    assert ("urban_mobility_last_collection_timestamp_seconds", ()) not in samples


def test_cassandra_down():
    with TestClient(create_app(FakeRepository(cassandra_down=True))) as test_client:
        samples = scrape(test_client)
    assert samples[("urban_mobility_cassandra_up", ())] == 0
    assert samples[("urban_mobility_vehicles", ())] == 1


def test_kpis_failure_after_successful_check():
    class FlakyRepository(FakeRepository):
        def kpis(self, filters):
            raise StorageError("coupure entre le test et la requête")

    with TestClient(create_app(FlakyRepository())) as test_client:
        samples = scrape(test_client)
    assert samples[("urban_mobility_postgres_up", ())] == 1
    assert ("urban_mobility_vehicles", ()) not in samples


def test_no_collection_yet():
    class EmptyRepository(FakeRepository):
        def kpis(self, filters):
            return {**super().kpis(filters), "total": 0, "last_ingestion": None}

    with TestClient(create_app(EmptyRepository())) as test_client:
        samples = scrape(test_client)
    assert samples[("urban_mobility_vehicles", ())] == 0
    assert ("urban_mobility_last_collection_timestamp_seconds", ()) not in samples
