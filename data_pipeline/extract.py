"""Extraction des données sources : véhicules Dott et météo Open-Meteo.

Réutilise les clients du starter kit (``starter/api``) et ajoute :
- de nouvelles tentatives en cas d'échec passager (réseau, réponse invalide) ;
- une distinction entre source obligatoire (véhicules) et source facultative
  (météo) : sans véhicules la collecte échoue, sans météo elle continue.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from starter.api import dott_api, weather_api

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_ATTEMPTS = 3
DEFAULT_DELAY_SECONDS = 2.0
PARIS_LATITUDE = 48.8566
PARIS_LONGITUDE = 2.3522


class ExtractionError(RuntimeError):
    """Une source obligatoire est restée indisponible après toutes les tentatives."""


@dataclass
class ExtractResult:
    """Données brutes récupérées et erreurs rencontrées sur les sources facultatives."""

    vehicles: list[Any]
    weather: dict[str, Any] | None
    errors: list[str] = field(default_factory=list)


def with_retry(
    func: Callable[[], T],
    *,
    name: str,
    errors: tuple[type[Exception], ...],
    attempts: int = DEFAULT_ATTEMPTS,
    delay: float = DEFAULT_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Appelle ``func`` jusqu'à ``attempts`` fois.

    L'attente entre deux essais double à chaque échec (2 s, puis 4 s…). Seules
    les erreurs listées dans ``errors`` déclenchent un nouvel essai ; la
    dernière est relancée si tous les essais échouent.
    """
    if attempts < 1:
        raise ValueError("attempts doit valoir au moins 1")

    for attempt in range(1, attempts + 1):
        try:
            return func()
        except errors as exc:
            if attempt == attempts:
                logger.error("%s : échec après %d essai(s) : %s", name, attempts, exc)
                raise
            wait = delay * 2 ** (attempt - 1)
            logger.warning(
                "%s : essai %d/%d échoué (%s), nouvel essai dans %.0f s",
                name, attempt, attempts, exc, wait,
            )
            sleep(wait)
    raise AssertionError("inatteignable")  # pragma: no cover


def extract_vehicles(**retry_options: Any) -> list[Any]:
    """Véhicules Dott (flux ``free_bike_status``), avec nouvelles tentatives."""
    return with_retry(
        dott_api.get_vehicles,
        name="Dott",
        errors=(dott_api.GBFSError,),
        **retry_options,
    )


def extract_weather(
    latitude: float = PARIS_LATITUDE,
    longitude: float = PARIS_LONGITUDE,
    **retry_options: Any,
) -> dict[str, Any]:
    """Météo actuelle Open-Meteo, avec nouvelles tentatives."""
    return with_retry(
        lambda: weather_api.get_current_weather(latitude=latitude, longitude=longitude),
        name="Open-Meteo",
        errors=(weather_api.WeatherAPIError,),
        **retry_options,
    )


def extract_all(
    latitude: float = PARIS_LATITUDE,
    longitude: float = PARIS_LONGITUDE,
    **retry_options: Any,
) -> ExtractResult:
    """Récupère véhicules et météo.

    Lève ``ExtractionError`` si les véhicules sont indisponibles. Si seule la
    météo est indisponible, renvoie ``weather=None`` et note l'erreur.
    """
    try:
        vehicles = extract_vehicles(**retry_options)
    except dott_api.GBFSError as exc:
        raise ExtractionError(f"Véhicules Dott indisponibles : {exc}") from exc

    weather: dict[str, Any] | None = None
    errors: list[str] = []
    try:
        weather = extract_weather(latitude, longitude, **retry_options)
    except weather_api.WeatherAPIError as exc:
        errors.append(f"Météo indisponible : {exc}")

    return ExtractResult(vehicles=vehicles, weather=weather, errors=errors)
