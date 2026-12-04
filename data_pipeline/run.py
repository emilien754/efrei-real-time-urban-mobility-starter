"""Lance une collecte complète : extraction, transformation, stockage, résumé.

Usage :
- ``python -m data_pipeline.run``             : collecte + enregistrement dans les bases ;
- ``python -m data_pipeline.run --sans-bases`` : collecte seule, sans rien enregistrer.

Code de sortie : 0 si la collecte a réussi (même sans météo), 1 si les
véhicules sont indisponibles ou si une base refuse l'écriture. C'est ce code
que Kubernetes utilisera pour savoir si le CronJob a réussi.

Variables d'environnement :
- ``WEATHER_LATITUDE`` / ``WEATHER_LONGITUDE`` : position de la météo (Paris par défaut) ;
- ``LOG_LEVEL`` : niveau de détail des logs (``INFO`` par défaut) ;
- ``POSTGRES_*`` et ``CASSANDRA_*`` : accès aux bases (voir ``load.py`` et ``.env.example``).
"""
from __future__ import annotations

import argparse
import logging
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

import pandas as pd

from data_pipeline.config import env_float
from data_pipeline.extract import (
    PARIS_LATITUDE,
    PARIS_LONGITUDE,
    ExtractionError,
    ExtractResult,
    extract_all,
)
from data_pipeline.load import Storage, StorageError
from data_pipeline.transform import (
    BATTERY_CRITICAL,
    transform_vehicles,
    transform_weather,
)

logger = logging.getLogger("data_pipeline")


class Saver(Protocol):
    def save(self, vehicles: pd.DataFrame, summary: CollectSummary) -> int: ...


@dataclass
class CollectSummary:
    """Résumé d'une collecte : affiché, et enregistré dans la table ``collections``."""

    snapshot_at: datetime
    vehicles_received: int
    vehicles_kept: int
    available: int
    disabled: int
    reserved: int
    critical: int
    avg_battery_pct: float | None
    avg_range_km: float | None
    rejected: dict[str, int]
    weather: dict[str, Any] | None
    duration_s: float
    errors: list[str] = field(default_factory=list)
    stored_rows: int | None = None


def mean_or_none(values: pd.Series, decimals: int) -> float | None:
    """Moyenne arrondie des valeurs présentes ; ``None`` s'il n'y en a aucune."""
    values = pd.to_numeric(values, errors="coerce").dropna()
    if values.empty:
        return None
    return round(float(values.mean()), decimals)


def run_once(
    extract: Callable[..., ExtractResult] = extract_all,
    storage: Saver | None = None,
    snapshot_at: datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> CollectSummary:
    """Exécute une collecte et renvoie son résumé.

    Lève ``ExtractionError`` (véhicules indisponibles) ou ``StorageError``
    (écriture refusée par une base). Sans ``storage``, rien n'est enregistré.
    """
    started = clock()
    snapshot_at = snapshot_at or datetime.now(timezone.utc)

    raw = extract(
        latitude=env_float("WEATHER_LATITUDE", PARIS_LATITUDE),
        longitude=env_float("WEATHER_LONGITUDE", PARIS_LONGITUDE),
    )
    result = transform_vehicles(raw.vehicles, snapshot_at=snapshot_at)
    table = result.vehicles

    summary = CollectSummary(
        snapshot_at=snapshot_at,
        vehicles_received=len(raw.vehicles),
        vehicles_kept=len(table),
        available=int(table["is_available"].sum()),
        disabled=int(table["is_disabled"].sum()),
        reserved=int(table["is_reserved"].sum()),
        critical=int((table["battery_level"] == BATTERY_CRITICAL).sum()),
        avg_battery_pct=mean_or_none(table["battery_pct"], 1),
        avg_range_km=mean_or_none(table["range_km"], 2),
        rejected=result.rejected,
        weather=transform_weather(raw.weather),
        duration_s=0.0,
        errors=list(raw.errors),
    )
    summary.duration_s = round(clock() - started, 2)

    if storage is not None:
        summary.stored_rows = storage.save(table, summary)
        summary.duration_s = round(clock() - started, 2)
    return summary


def format_summary(summary: CollectSummary) -> str:
    """Texte lisible du résumé de collecte."""
    rejected = ", ".join(f"{k}={v}" for k, v in summary.rejected.items() if v) or "aucun"
    lines = [
        f"Collecte du {summary.snapshot_at:%Y-%m-%d %H:%M:%S} UTC ({summary.duration_s} s)",
        f"  Véhicules reçus      : {summary.vehicles_received}",
        f"  Véhicules gardés     : {summary.vehicles_kept}",
        f"  Disponibles (estim.) : {summary.available}",
        f"  Désactivés / réservés: {summary.disabled} / {summary.reserved}",
        f"  Batterie critique    : {summary.critical}",
        f"  Batterie moyenne     : {summary.avg_battery_pct} %",
        f"  Autonomie moyenne    : {summary.avg_range_km} km",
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
    if summary.stored_rows is None:
        lines.append("  Bases                : non utilisées (--sans-bases)")
    else:
        lines.append(
            f"  Bases                : PostgreSQL à jour, {summary.stored_rows} lignes historisées dans Cassandra"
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


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m data_pipeline.run",
        description="Lance une collecte des véhicules Dott et de la météo.",
    )
    parser.add_argument(
        "--sans-bases",
        action="store_true",
        help="collecter et afficher le résumé sans rien enregistrer dans les bases",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    storage_factory: Callable[[], Saver] = Storage.from_env,
) -> int:
    args = parse_args(argv)
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    if not isinstance(logging.getLevelName(level), int):
        level = "INFO"
    handler = logging.StreamHandler()
    handler.setFormatter(make_log_formatter())
    logging.basicConfig(level=level, handlers=[handler])

    try:
        storage = None if args.sans_bases else storage_factory()
        summary = run_once(storage=storage)
    except (ExtractionError, StorageError, ValueError) as exc:
        logger.error("Collecte échouée : %s", exc)
        return 1
    print(format_summary(summary))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
