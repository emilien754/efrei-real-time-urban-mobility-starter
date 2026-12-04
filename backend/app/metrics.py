"""Métriques Prometheus de l'API, exposées sur ``/metrics``.

- Trafic HTTP (mesuré à chaque requête) : nombre de requêtes par route, méthode et
  code de réponse, et durée des requêtes (histogramme : latence p50/p95 dans Grafana).
  La route est le modèle (``/api/vehicles/{vehicle_id}``), pas l'adresse réelle :
  le nombre de séries reste fixe quel que soit le nombre de véhicules.
- État des bases et fraîcheur des données (calculés à chaque lecture de ``/metrics``,
  donc toutes les 30 s par Prometheus) : bases joignables, date de la dernière
  collecte et nombre de véhicules dans PostgreSQL.

Chaque application a son propre registre : plusieurs applications (les tests en
créent une par test) ne se mélangent pas.
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Iterator

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from backend.app.filters import VehicleFilters
from data_pipeline.load import StorageError

PREFIX = "urban_mobility"
METRICS_PATH = "/metrics"
UNMATCHED_ROUTE = "non_trouvee"  # adresses inconnues (404) regroupées en une seule série
# Seuils de l'histogramme (secondes) : de 5 ms à 5 s
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


class StorageCollector(Collector):
    """État des bases et fraîcheur des données, lus au moment de la collecte Prometheus."""

    def __init__(self, get_repository: Callable[[], object]) -> None:
        self.get_repository = get_repository

    def collect(self) -> Iterator[GaugeMetricFamily]:
        repo = self.get_repository()
        postgres_up = probe(repo.check_postgres)
        yield gauge("postgres_up", "PostgreSQL joignable (1) ou non (0)", postgres_up)
        yield gauge("cassandra_up", "Cassandra joignable (1) ou non (0)", probe(repo.check_cassandra))
        if not postgres_up:  # pas de chiffres plutôt que des chiffres faux
            return
        try:
            kpis = repo.kpis(VehicleFilters())
        except StorageError:
            return
        yield gauge("vehicles", "Véhicules dans l'état courant (dernière collecte)", kpis["total"] or 0)
        if kpis["last_ingestion"] is not None:
            yield gauge(
                "last_collection_timestamp_seconds",
                "Date de la dernière collecte réussie (secondes depuis 1970, UTC)",
                kpis["last_ingestion"].timestamp(),
            )


def probe(check: Callable[[], None]) -> int:
    try:
        check()
    except StorageError:
        return 0
    return 1


def gauge(name: str, documentation: str, value: float) -> GaugeMetricFamily:
    return GaugeMetricFamily(f"{PREFIX}_{name}", documentation, value=value)


def route_of(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", UNMATCHED_ROUTE)


def setup_metrics(app: FastAPI) -> None:
    """Ajoute le comptage des requêtes et la page ``/metrics`` à l'application."""
    registry = CollectorRegistry()
    requests_total = Counter(
        f"{PREFIX}_http_requests",  # le suffixe _total est ajouté par la bibliothèque
        "Requêtes HTTP reçues par l'API",
        ["method", "route", "status"],
        registry=registry,
    )
    duration = Histogram(
        f"{PREFIX}_http_request_duration_seconds",
        "Durée de traitement des requêtes HTTP",
        ["method", "route"],
        buckets=LATENCY_BUCKETS,
        registry=registry,
    )
    registry.register(StorageCollector(lambda: app.state.repository))

    @app.middleware("http")
    async def count_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == METRICS_PATH:  # les lectures de Prometheus ne comptent pas
            return await call_next(request)
        start = time.perf_counter()
        status = 500  # une erreur non gérée remonte sans réponse : comptée en 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = route_of(request)
            requests_total.labels(request.method, route, str(status)).inc()
            duration.labels(request.method, route).observe(time.perf_counter() - start)

    @app.get(METRICS_PATH, include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
