"""Tests du point d'entrée de la collecte (extraction simulée)."""
import logging
from datetime import datetime, timezone

import pytest

from data_pipeline import run as r
from data_pipeline.extract import ExtractionError, ExtractResult

SNAPSHOT = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)

WEATHER = {
    "utc_offset_seconds": 3600,
    "current": {
        "time": "2026-12-04T11:00",
        "temperature_2m": 5.7,
        "relative_humidity_2m": 93,
        "precipitation": 0.0,
        "wind_speed_10m": 3.3,
    },
}


def bike(bike_id, battery, disabled=False):
    return {
        "bike_id": bike_id,
        "lat": 48.85,
        "lon": 2.35,
        "current_fuel_percent": battery,
        "is_disabled": disabled,
        "is_reserved": False,
    }


def fake_extract(vehicles, weather=WEATHER, errors=()):
    def extract(**kwargs):
        fake_extract.kwargs = kwargs
        return ExtractResult(vehicles=vehicles, weather=weather, errors=list(errors))
    return extract


class FakeClock:
    def __init__(self, *values):
        self.values = list(values)

    def __call__(self):
        return self.values.pop(0)


# --- run_once -----------------------------------------------------------------

def test_run_once_summary():
    vehicles = [bike("a", 0.9), bike("b", 0.1), bike("c", 0.5, disabled=True), {"bike_id": None}]

    summary = r.run_once(
        extract=fake_extract(vehicles), snapshot_at=SNAPSHOT, clock=FakeClock(10.0, 11.5)
    )

    assert summary.snapshot_at == SNAPSHOT
    assert summary.vehicles_received == 4
    assert summary.vehicles_kept == 3
    assert summary.available == 2
    assert summary.critical == 1
    assert summary.rejected["id_manquant"] == 1
    assert summary.weather["temperature_c"] == 5.7
    assert summary.duration_s == 1.5
    assert summary.errors == []


def test_run_once_without_vehicles_or_weather():
    summary = r.run_once(
        extract=fake_extract([], weather=None, errors=["Météo indisponible : panne"]),
        snapshot_at=SNAPSHOT,
    )

    assert summary.vehicles_kept == 0
    assert summary.available == 0
    assert summary.critical == 0
    assert summary.weather is None
    assert summary.errors == ["Météo indisponible : panne"]


def test_run_once_default_snapshot_is_now():
    before = datetime.now(timezone.utc)
    summary = r.run_once(extract=fake_extract([]))
    assert summary.snapshot_at >= before


def test_run_once_reads_coordinates_from_env(monkeypatch):
    monkeypatch.setenv("WEATHER_LATITUDE", "45.76")
    monkeypatch.setenv("WEATHER_LONGITUDE", "4.83")

    r.run_once(extract=fake_extract([]), snapshot_at=SNAPSHOT)

    assert fake_extract.kwargs == {"latitude": 45.76, "longitude": 4.83}


# --- env_float ----------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [(None, 1.5), ("", 1.5), ("2.25", 2.25), ("abc", 1.5)])
def test_env_float(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("TEST_VALUE", raising=False)
    else:
        monkeypatch.setenv("TEST_VALUE", value)
    assert r.env_float("TEST_VALUE", 1.5) == expected


# --- format_summary -----------------------------------------------------------

def make_summary(**overrides):
    values = dict(
        snapshot_at=SNAPSHOT, vehicles_received=10, vehicles_kept=8, available=7,
        critical=2, rejected={"id_manquant": 2, "doublon": 0},
        weather={"temperature_c": 5.7, "humidity_pct": 93.0,
                 "precipitation_mm": 0.0, "wind_kmh": 3.3},
        duration_s=1.2, errors=[],
    )
    values.update(overrides)
    return r.CollectSummary(**values)


def test_format_summary_full():
    text = r.format_summary(make_summary())

    assert "Collecte du 2026-12-04 10:00:00 UTC (1.2 s)" in text
    assert "Véhicules gardés     : 8" in text
    assert "Rejets               : id_manquant=2" in text
    assert "doublon" not in text  # les motifs à 0 ne sont pas affichés
    assert "5.7 °C" in text


def test_format_summary_without_weather_and_with_warning():
    text = r.format_summary(
        make_summary(weather=None, rejected={"doublon": 0}, errors=["Météo indisponible : x"])
    )

    assert "Météo                : indisponible" in text
    assert "Rejets               : aucun" in text
    assert "Avertissement        : Météo indisponible : x" in text


# --- main ---------------------------------------------------------------------

def test_main_success(monkeypatch, capsys):
    monkeypatch.setattr(r, "run_once", lambda: make_summary())
    assert r.main() == 0
    assert "Véhicules reçus" in capsys.readouterr().out


def test_main_failure_returns_1(monkeypatch):
    def fail():
        raise ExtractionError("Dott en panne")

    monkeypatch.setattr(r, "run_once", fail)
    monkeypatch.setenv("LOG_LEVEL", "niveau-inconnu")  # doit retomber sur INFO
    assert r.main() == 1


def test_log_formatter_uses_utc():
    record = logging.LogRecord("data_pipeline", logging.INFO, __file__, 1, "message", None, None)
    record.created = 1796378400.0  # 2026-12-04 10:00:00 UTC (11:00 à Paris)

    assert r.make_log_formatter().format(record) == (
        "2026-12-04 10:00:00 UTC INFO data_pipeline : message"
    )
