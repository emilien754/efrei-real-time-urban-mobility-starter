"""Transformation des données sources : véhicules Dott et météo Open-Meteo.

Ce module ne fait ni appel réseau ni accès base de données : il reçoit la liste
brute des véhicules renvoyée par l'API et produit un tableau propre et
normalisé, prêt à être chargé dans PostgreSQL et Cassandra.

Règles appliquées :
- batterie : valeur source entre 0 et 1 convertie en pourcentage ;
- autonomie : mètres convertis en kilomètres ;
- date de remontée : timestamp Unix converti en date UTC ;
- véhicule sans identifiant ou avec des coordonnées absentes ou hors zone :
  ligne rejetée ;
- doublons (même identifiant) : seule la remontée la plus récente est gardée ;
- catégorie de batterie : critique (< 20 %), faible (20 % à < 40 %),
  correcte (>= 40 %) ;
- disponibilité estimée : ni désactivé, ni réservé (règle simplifiée, pas une
  garantie de disponibilité commerciale).

Météo (``transform_weather``) : heure de mesure convertie en UTC, valeurs
absentes ou impossibles (humidité > 100 %, pluie négative...) remplacées par
``None``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

CRITICAL_THRESHOLD = 20.0
LOW_THRESHOLD = 40.0

# Zone acceptée : Paris intra-muros avec une marge sur la proche banlieue.
PARIS_BBOX = {
    "lat_min": 48.75,
    "lat_max": 48.95,
    "lon_min": 2.20,
    "lon_max": 2.50,
}

BATTERY_CRITICAL = "critique"
BATTERY_LOW = "faible"
BATTERY_OK = "correct"
BATTERY_UNKNOWN = "inconnu"
VEHICLE_TYPE_UNKNOWN = "inconnu"

COLUMNS = [
    "vehicle_id",
    "vehicle_type",
    "lat",
    "lon",
    "battery_pct",
    "battery_level",
    "range_km",
    "is_disabled",
    "is_reserved",
    "is_available",
    "last_reported",
    "snapshot_at",
]

REJECT_INVALID_FORMAT = "format_invalide"
REJECT_MISSING_ID = "id_manquant"
REJECT_INVALID_COORDS = "coordonnees_invalides"
REJECT_DUPLICATE = "doublon"


@dataclass
class TransformResult:
    """Résultat d'une transformation : véhicules valides et lignes rejetées."""

    vehicles: pd.DataFrame
    rejected: dict[str, int] = field(default_factory=dict)

    @property
    def rejected_total(self) -> int:
        return sum(self.rejected.values())


def to_float(value: Any) -> float | None:
    """Convertit une valeur en nombre ; ``None`` si absente ou invalide."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def to_bool(value: Any) -> bool | None:
    """Convertit une valeur booléenne (bool, 0/1, "true"/"false")."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1"):
            return True
        if text in ("false", "0"):
            return False
    return None


def normalize_battery(value: Any) -> float | None:
    """Batterie en pourcentage.

    Le standard GBFS donne ``current_fuel_percent`` entre 0 et 1. Une valeur
    entre 1 et 100 est considérée comme déjà exprimée en pourcentage. Toute
    autre valeur (négative, > 100, texte) est invalide.
    """
    number = to_float(value)
    if number is None or number < 0 or number > 100:
        return None
    if number <= 1:
        number *= 100
    return round(number, 1)


def meters_to_km(value: Any) -> float | None:
    """Autonomie en kilomètres ; ``None`` si absente ou négative."""
    number = to_float(value)
    if number is None or number < 0:
        return None
    return round(number / 1000, 2)


def parse_timestamp(value: Any) -> datetime | None:
    """Date UTC à partir d'un timestamp Unix (secondes) ou d'une date ISO 8601."""
    if isinstance(value, str) and not value.strip().isdigit():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    number = to_float(value)
    if number is None or number <= 0:
        return None
    try:
        return datetime.fromtimestamp(number, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def battery_level(battery_pct: float | None) -> str:
    """Catégorie d'affichage de la batterie."""
    if battery_pct is None:
        return BATTERY_UNKNOWN
    if battery_pct < CRITICAL_THRESHOLD:
        return BATTERY_CRITICAL
    if battery_pct < LOW_THRESHOLD:
        return BATTERY_LOW
    return BATTERY_OK


def is_available(is_disabled: bool, is_reserved: bool) -> bool:
    """Disponibilité estimée : ni désactivé, ni réservé."""
    return not is_disabled and not is_reserved


def is_in_paris(lat: float | None, lon: float | None) -> bool:
    """Vrai si les coordonnées sont présentes et dans la zone de Paris."""
    if lat is None or lon is None:
        return False
    return (
        PARIS_BBOX["lat_min"] <= lat <= PARIS_BBOX["lat_max"]
        and PARIS_BBOX["lon_min"] <= lon <= PARIS_BBOX["lon_max"]
    )


def _clean_vehicle(raw: dict[str, Any], snapshot_at: datetime) -> dict[str, Any]:
    """Construit une ligne propre à partir d'un véhicule brut déjà validé."""
    battery_pct = normalize_battery(raw.get("current_fuel_percent"))
    # Indicateur absent ou illisible : considéré comme faux (champs
    # obligatoires du standard GBFS, l'absence est donc exceptionnelle).
    disabled = to_bool(raw.get("is_disabled")) or False
    reserved = to_bool(raw.get("is_reserved")) or False
    vehicle_type = raw.get("vehicle_type_id")
    return {
        "vehicle_id": str(raw["bike_id"]).strip(),
        "vehicle_type": str(vehicle_type) if vehicle_type else VEHICLE_TYPE_UNKNOWN,
        "lat": to_float(raw.get("lat")),
        "lon": to_float(raw.get("lon")),
        "battery_pct": battery_pct,
        "battery_level": battery_level(battery_pct),
        "range_km": meters_to_km(raw.get("current_range_meters")),
        "is_disabled": disabled,
        "is_reserved": reserved,
        "is_available": is_available(disabled, reserved),
        "last_reported": parse_timestamp(raw.get("last_reported")),
        "snapshot_at": snapshot_at,
    }


WEATHER_FIELDS = {
    # colonne produite : (champ Open-Meteo, minimum, maximum)
    "temperature_c": ("temperature_2m", -60.0, 60.0),
    "humidity_pct": ("relative_humidity_2m", 0.0, 100.0),
    "precipitation_mm": ("precipitation", 0.0, 500.0),
    "wind_kmh": ("wind_speed_10m", 0.0, 300.0),
}


def _in_range(value: Any, minimum: float, maximum: float) -> float | None:
    """Nombre s'il est compris entre ``minimum`` et ``maximum``, sinon ``None``."""
    number = to_float(value)
    if number is None or not minimum <= number <= maximum:
        return None
    return number


def _weather_time(value: Any, utc_offset_seconds: Any) -> datetime | None:
    """Heure de mesure Open-Meteo (heure locale sans fuseau) convertie en UTC."""
    if not isinstance(value, str):
        return None
    try:
        local = datetime.fromisoformat(value)
    except ValueError:
        return None
    if local.tzinfo is not None:
        return local.astimezone(timezone.utc)
    offset = to_float(utc_offset_seconds) or 0.0
    return (local - timedelta(seconds=offset)).replace(tzinfo=timezone.utc)


def transform_weather(payload: Any) -> dict[str, Any] | None:
    """Nettoie la réponse Open-Meteo (partie ``current``).

    Renvoie ``None`` si la réponse est absente ou sans partie ``current``.
    Une valeur absente ou impossible (humidité > 100 %, pluie négative...) est
    remplacée par ``None`` sans faire échouer le reste.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("current"), dict):
        return None
    current = payload["current"]
    weather: dict[str, Any] = {
        "observed_at": _weather_time(current.get("time"), payload.get("utc_offset_seconds")),
    }
    for column, (source, minimum, maximum) in WEATHER_FIELDS.items():
        weather[column] = _in_range(current.get(source), minimum, maximum)
    return weather


def transform_vehicles(
    raw_vehicles: list[Any],
    snapshot_at: datetime | None = None,
) -> TransformResult:
    """Nettoie et normalise la liste brute des véhicules Dott."""
    snapshot_at = snapshot_at or datetime.now(timezone.utc)
    rejected = {
        REJECT_INVALID_FORMAT: 0,
        REJECT_MISSING_ID: 0,
        REJECT_INVALID_COORDS: 0,
        REJECT_DUPLICATE: 0,
    }
    rows = []

    for raw in raw_vehicles:
        if not isinstance(raw, dict):
            rejected[REJECT_INVALID_FORMAT] += 1
            continue
        if raw.get("bike_id") is None or not str(raw["bike_id"]).strip():
            rejected[REJECT_MISSING_ID] += 1
            continue
        if not is_in_paris(to_float(raw.get("lat")), to_float(raw.get("lon"))):
            rejected[REJECT_INVALID_COORDS] += 1
            continue
        rows.append(_clean_vehicle(raw, snapshot_at))

    vehicles = pd.DataFrame(rows, columns=COLUMNS)
    if not vehicles.empty:
        before = len(vehicles)
        vehicles["last_reported"] = pd.to_datetime(vehicles["last_reported"], utc=True)
        vehicles = (
            vehicles.sort_values("last_reported", ascending=False, na_position="last")
            .drop_duplicates(subset="vehicle_id", keep="first")
            .sort_values("vehicle_id")
            .reset_index(drop=True)
        )
        rejected[REJECT_DUPLICATE] = before - len(vehicles)

    return TransformResult(vehicles=vehicles, rejected=rejected)
