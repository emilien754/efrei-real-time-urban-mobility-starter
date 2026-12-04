"""Lance une collecte complète : extraction, transformation, résumé.

Usage : ``python -m data_pipeline.run``

Code de sortie : 0 si la collecte a réussi (même sans météo), 1 si les
véhicules sont indisponibles. C'est ce code que Kubernetes utilisera pour
savoir si le CronJob a réussi.

Variables d'environnement (facultatives) :
- ``WEATHER_LATITUDE`` / ``WEATHER_LONGITUDE`` : position de la météo (Paris par défaut) ;
- ``LOG_LEVEL`` : niveau de détail des logs (``INFO`` par défaut).
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from data_pipeline.extract import (
    PARIS_LATITUDE,
    PARIS_LONGITUDE,
    ExtractionError,
    ExtractResult,
    extract_all,
)
from data_pipeline.transform import (
    BATTERY_CRITICAL,
    transform_vehicles,
    transform_weather,
)

logger = logging.getLogger("data_pipeline")


@dataclass
class CollectSummary:
    """Résumé d'une collecte, affiché à la fin et utile pour la supervision."""

    snapshot_at: datetime
    vehicles_received: int
    vehicles_kept: int
    available: int
    critical: int
    rejected: dict[str, int]
    weather: dict[str, Any] | None
    duration_s: float
    errors: list[str] = field(default_factory=list)


def env_float(name: str, default: float) -> float:
    """Lit une variable d'environnement numérique, avec valeur par défaut."""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return float(value)
    except ValueError:
        logger.warning("%s=%r n'est pas un nombre, valeur par défaut %s", name, value, default)
        return default


def run_once(
    extract: Callable[..., ExtractResult] = extract_all,
    snapshot_at: datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> CollectSummary:
    """Exécute une collecte et renvoie son résumé. Lève ``ExtractionError``."""
    started = clock()
    snapshot_at = snapshot_at or datetime.now(timezone.utc)

    raw = extract(
        latitude=env_float("WEATHER_LATITUDE", PARIS_LATITUDE),
        longitude=env_float("WEATHER_LONGITUDE", PARIS_LONGITUDE),
    )
    vehicles = transform_vehicles(raw.vehicles, snapshot_at=snapshot_at)
    weather = transform_weather(raw.weather)

    table = vehicles.vehicles
    return CollectSummary(
        snapshot_at=snapshot_at,
        vehicles_received=len(raw.vehicles),
        vehicles_kept=len(table),
        available=int(table["is_available"].sum()) if not table.empty else 0,
        critical=int((table["battery_level"] == BATTERY_CRITICAL).sum()),
        rejected=vehicles.rejected,
        weather=weather,
        duration_s=round(clock() - started, 2),
        errors=list(raw.errors),
    )


def format_summary(summary: CollectSummary) -> str:
    """Texte lisible du résumé de collecte."""
    rejected = ", ".join(f"{k}={v}" for k, v in summary.rejected.items() if v) or "aucun"
    lines = [
        f"Collecte du {summary.snapshot_at:%Y-%m-%d %H:%M:%S} UTC ({summary.duration_s} s)",
        f"  Véhicules reçus      : {summary.vehicles_received}",
        f"  Véhicules gardés     : {summary.vehicles_kept}",
        f"  Disponibles (estim.) : {summary.available}",
        f"  Batterie critique    : {summary.critical}",
        f"  Rejets               : {rejected}",
    ]
    weather = summary.weather
    if weather is None:
        lines.append("  Météo                : indisponible")
    else:
        lines.append(
            "  Météo                : "
            f"{weather['temperature_c']} °C, humidité {weather['humidity_pct']} %, "
            f"pluie {weather['precipitation_mm']} mm, vent {weather['wind_kmh']} km/h"
        )
    lines.extend(f"  Avertissement        : {error}" for error in summary.errors)
    return "\n".join(lines)


def make_log_formatter() -> logging.Formatter:
    """Format des logs, avec l'heure en UTC (comme le résumé et les bases)."""
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s : %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S UTC",
    )
    formatter.converter = time.gmtime
    return formatter


def main() -> int:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    if not isinstance(logging.getLevelName(level), int):
        level = "INFO"
    handler = logging.StreamHandler()
    handler.setFormatter(make_log_formatter())
    logging.basicConfig(level=level, handlers=[handler])
    try:
        summary = run_once()
    except ExtractionError as exc:
        logger.error("Collecte échouée : %s", exc)
        return 1
    print(format_summary(summary))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
