"""API REST FastAPI : données du dashboard de mobilité (lecture seule).

Lancement : ``uvicorn backend.app.main:app`` (documentation sur ``/docs``,
métriques Prometheus sur ``/metrics``).
Réglages : les mêmes variables ``POSTGRES_*`` et ``CASSANDRA_*`` que la collecte.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse

from backend.app import schemas
from backend.app.filters import VehicleFilters
from backend.app.metrics import setup_metrics
from backend.app.repository import Repository
from data_pipeline.load import StorageError

logger = logging.getLogger("backend")

DEFAULT_PERIOD = timedelta(hours=24)
MAX_VEHICLE_HISTORY = timedelta(days=7)  # durée de vie de l'historique Cassandra
MAX_PAGE = 10_000

BatteryLevel = Literal["critique", "faible", "correct", "inconnu"]
VehicleId = Annotated[str, Path(min_length=1, max_length=100, description="Identifiant du véhicule")]


def get_repository(request: Request) -> Repository:
    return request.app.state.repository


Repo = Annotated[Repository, Depends(get_repository)]


def vehicle_filters(
    battery_min: Annotated[float | None, Query(ge=0, le=100, description="Batterie minimale (%)")] = None,
    battery_max: Annotated[
        float | None,
        Query(ge=0, le=100, description="Batterie strictement inférieure à (%) ; 20 = véhicules critiques"),
    ] = None,
    range_min: Annotated[float | None, Query(ge=0, description="Autonomie minimale (km)")] = None,
    range_max: Annotated[float | None, Query(ge=0, description="Autonomie maximale (km)")] = None,
    available: Annotated[bool | None, Query(description="Disponibles (true) ou non (false)")] = None,
    vehicle_type: Annotated[str | None, Query(max_length=50, description="Type de véhicule")] = None,
    battery_level: Annotated[BatteryLevel | None, Query(description="Niveau de batterie")] = None,
) -> VehicleFilters:
    filters = VehicleFilters(
        battery_min, battery_max, range_min, range_max, available, vehicle_type, battery_level
    )
    if problems := filters.errors():
        raise HTTPException(status_code=422, detail=problems)
    return filters


Filters = Annotated[VehicleFilters, Depends(vehicle_filters)]


def as_utc(moment: datetime) -> datetime:
    """Une date sans fuseau est considérée comme UTC."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def period(
    since: Annotated[datetime | None, Query(description="Début (UTC par défaut) ; 24 h avant la fin si absent")] = None,
    until: Annotated[datetime | None, Query(description="Fin (UTC par défaut) ; maintenant si absent")] = None,
) -> tuple[datetime, datetime]:
    end = as_utc(until) if until else datetime.now(timezone.utc)
    start = as_utc(since) if since else end - DEFAULT_PERIOD
    if start >= end:
        raise HTTPException(status_code=422, detail="since doit être avant until")
    return start, end


Period = Annotated[tuple[datetime, datetime], Depends(period)]

router = APIRouter(prefix="/api")


def check(probe: Callable[[], None]) -> str:
    try:
        probe()
    except StorageError as exc:
        logger.warning("Health check : %s", exc)
        return "injoignable"
    return "ok"


@router.get("/health", response_model=schemas.Health, tags=["santé"])
def health(repo: Repo) -> JSONResponse:
    """État de l'API et des bases.

    - 200 « ok » : tout répond ;
    - 200 « dégradé » : Cassandra ne répond pas ; seul l'historique d'un véhicule est touché ;
    - 503 « erreur » : PostgreSQL ne répond pas ; l'API ne peut plus servir le dashboard.
    """
    postgres = check(repo.check_postgres)
    cassandra = check(repo.check_cassandra)
    if postgres != "ok":
        status, code = "erreur", 503
    elif cassandra != "ok":
        status, code = "dégradé", 200
    else:
        status, code = "ok", 200
    body = schemas.Health(status=status, postgres=postgres, cassandra=cassandra)
    return JSONResponse(status_code=code, content=body.model_dump())


@router.get("/kpis", response_model=schemas.Kpis, tags=["dashboard"])
def kpis(repo: Repo, filters: Filters) -> dict:
    """Indicateurs de la flotte (sur les véhicules filtrés), dernière collecte et météo."""
    return repo.kpis(filters)


@router.get("/vehicles", response_model=schemas.VehicleList, tags=["dashboard"])
def vehicles(
    repo: Repo,
    filters: Filters,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1000,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    """Véhicules pour la carte et le tableau, batterie la plus faible d'abord."""
    total, items = repo.vehicles(filters, limit, offset)
    return {"total": total, "count": len(items), "limit": limit, "offset": offset, "items": items}


@router.get("/vehicles/{vehicle_id}", response_model=schemas.Vehicle, tags=["dashboard"])
def vehicle(repo: Repo, vehicle_id: VehicleId) -> dict:
    """Fiche d'un véhicule (clic sur la carte)."""
    found = repo.vehicle(vehicle_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"Véhicule inconnu : {vehicle_id}")
    return found


@router.get(
    "/vehicles/{vehicle_id}/history", response_model=schemas.VehicleHistory, tags=["historique"]
)
def vehicle_history(repo: Repo, vehicle_id: VehicleId, window: Period) -> dict:
    """Historique d'un véhicule, lu dans Cassandra (7 jours au maximum)."""
    since, until = window
    if until - since > MAX_VEHICLE_HISTORY:
        raise HTTPException(status_code=422, detail="Période limitée à 7 jours (durée de l'historique)")
    points = repo.vehicle_history(vehicle_id, since, until)
    return {"vehicle_id": vehicle_id, "since": since, "until": until, "points": points}


@router.get("/stats/distributions", response_model=schemas.Distributions, tags=["dashboard"])
def distributions(repo: Repo, filters: Filters) -> dict:
    """Répartitions : niveaux de batterie, tranches d'autonomie de 10 km, statuts, types."""
    return repo.distributions(filters)


@router.get("/history", response_model=schemas.History, tags=["historique"])
def history(repo: Repo, window: Period) -> dict:
    """Évolution par collecte : batterie moyenne, critiques, disponibles."""
    since, until = window
    return {"since": since, "until": until, "points": repo.history(since, until)}


def storage_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Base indisponible : 503 avec un message simple (le détail va dans les logs)."""
    logger.error("%s %s : %s", request.method, request.url.path, exc)
    return JSONResponse(status_code=503, content={"detail": "Base de données indisponible"})


def create_app(repository: Repository | None = None) -> FastAPI:
    """Crée l'application. Sans ``repository``, il est créé au démarrage depuis l'environnement."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.repository = repository or Repository.from_env()
        try:
            yield
        finally:  # fermeture de Cassandra même si l'arrêt est interrompu par une erreur
            app.state.repository.close()

    app = FastAPI(
        title="Urban Mobility API",
        description="Véhicules Dott à Paris : état courant, indicateurs et historique.",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.include_router(router)
    setup_metrics(app)
    app.add_exception_handler(StorageError, storage_error_handler)
    return app


app = create_app()
