"""Filtres des véhicules, traduits en clause SQL paramétrée.

Les valeurs ne sont jamais collées dans le texte SQL : elles passent en
paramètres (``%s``), ce qui empêche toute injection SQL.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

from data_pipeline.transform import (
    BATTERY_CRITICAL,
    BATTERY_LOW,
    BATTERY_OK,
    BATTERY_UNKNOWN,
)

BATTERY_LEVELS = (BATTERY_CRITICAL, BATTERY_LOW, BATTERY_OK, BATTERY_UNKNOWN)

# Champ du filtre -> condition SQL
CONDITIONS = {
    "battery_min": "battery_pct >= %s",
    "battery_max": "battery_pct < %s",  # strict : battery_max=20 -> batterie critique
    "range_min": "range_km >= %s",
    "range_max": "range_km <= %s",
    "available": "is_available = %s",
    "vehicle_type": "vehicle_type = %s",
    "battery_level": "battery_level = %s",
}


@dataclass(frozen=True)
class VehicleFilters:
    battery_min: float | None = None
    battery_max: float | None = None
    range_min: float | None = None
    range_max: float | None = None
    available: bool | None = None
    vehicle_type: str | None = None
    battery_level: str | None = None

    def errors(self) -> list[str]:
        """Incohérences entre filtres (minimum supérieur au maximum)."""
        problems = []
        if None not in (self.battery_min, self.battery_max) and self.battery_min >= self.battery_max:
            problems.append("battery_min doit être inférieur à battery_max")
        if None not in (self.range_min, self.range_max) and self.range_min > self.range_max:
            problems.append("range_min doit être inférieur ou égal à range_max")
        return problems

    def where(self) -> tuple[str, list[Any]]:
        """Clause ``WHERE`` (vide sans filtre) et ses paramètres, dans l'ordre."""
        clauses, params = [], []
        for item in fields(self):
            value = getattr(self, item.name)
            if value is not None:
                clauses.append(CONDITIONS[item.name])
                params.append(value)
        if not clauses:
            return "", []
        return "WHERE " + " AND ".join(clauses), params
