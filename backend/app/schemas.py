"""Formats des réponses de l'API (ils apparaissent aussi dans la doc Swagger /docs)."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class Health(BaseModel):
    status: Literal["ok", "dégradé", "erreur"] = Field(
        description="ok : tout répond ; dégradé : Cassandra (historique) en panne ; "
        "erreur : PostgreSQL en panne"
    )
    postgres: str
    cassandra: str


class Weather(BaseModel):
    observed_at: datetime
    temperature_c: float | None
    humidity_pct: float | None
    precipitation_mm: float | None
    wind_kmh: float | None


class Kpis(BaseModel):
    total: int
    available: int = Field(description="Ni désactivés ni réservés (estimation, pas une garantie)")
    avg_battery_pct: float | None
    critical: int = Field(description="Batterie inférieure à 20 %")
    low: int = Field(description="Batterie de 20 % à moins de 40 %")
    disabled: int
    reserved: int
    avg_range_km: float | None
    last_ingestion: datetime | None = Field(description="Date de la dernière collecte (UTC)")
    weather: Weather | None


class Vehicle(BaseModel):
    vehicle_id: str
    vehicle_type: str
    lat: float
    lon: float
    battery_pct: float | None
    battery_level: str = Field(description="critique (< 20 %), faible (< 40 %), correct, inconnu")
    range_km: float | None
    is_disabled: bool
    is_reserved: bool
    is_available: bool
    last_reported: datetime | None
    snapshot_at: datetime


class VehicleList(BaseModel):
    total: int = Field(description="Nombre de véhicules qui correspondent aux filtres")
    count: int = Field(description="Nombre de véhicules dans cette page")
    limit: int
    offset: int
    items: list[Vehicle]


class LabelCount(BaseModel):
    label: str
    count: int


class RangeBucket(BaseModel):
    min_km: int
    max_km: int
    count: int


class Distributions(BaseModel):
    battery_levels: list[LabelCount]
    range_km: list[RangeBucket]
    statuses: list[LabelCount]
    vehicle_types: list[LabelCount]


class HistoryPoint(BaseModel):
    snapshot_at: datetime
    vehicles_kept: int
    available: int
    critical: int
    avg_battery_pct: float | None
    avg_range_km: float | None


class History(BaseModel):
    since: datetime
    until: datetime
    points: list[HistoryPoint]


class VehicleHistoryPoint(BaseModel):
    snapshot_at: datetime
    lat: float | None
    lon: float | None
    battery_pct: float | None
    battery_level: str | None
    range_km: float | None
    is_available: bool | None


class VehicleHistory(BaseModel):
    vehicle_id: str
    since: datetime
    until: datetime
    points: list[VehicleHistoryPoint]
