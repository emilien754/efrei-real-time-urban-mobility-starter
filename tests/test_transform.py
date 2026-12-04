"""Tests des règles de transformation des véhicules Dott."""
from datetime import datetime, timezone

import pytest

from data_pipeline import transform as t

SNAPSHOT = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


def vehicle(**overrides):
    """Véhicule brut valide, tel que renvoyé par le flux GBFS de Dott."""
    raw = {
        "bike_id": "bike-001",
        "vehicle_type_id": "dott_bicycle",
        "lat": 48.8566,
        "lon": 2.3522,
        "current_fuel_percent": 0.88,
        "current_range_meters": 67562,
        "is_disabled": False,
        "is_reserved": False,
        "last_reported": 1796378400,
    }
    raw.update(overrides)
    return raw


# --- Conversions élémentaires -------------------------------------------------

@pytest.mark.parametrize(
    "value, expected",
    [(1, 1.0), ("2.5", 2.5), (None, None), (True, None), ("abc", None),
     (float("nan"), None), (float("inf"), None), ([1], None)],
)
def test_to_float(value, expected):
    assert t.to_float(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [(True, True), (False, False), (1, True), (0, False), ("true", True),
     (" FALSE ", False), ("1", True), ("0", False), ("oui", None), (2, None),
     (None, None)],
)
def test_to_bool(value, expected):
    assert t.to_bool(value) is expected


# --- Batterie -----------------------------------------------------------------

@pytest.mark.parametrize(
    "value, expected",
    [(0.88, 88.0), (0, 0.0), (1, 100.0), (0.105, 10.5), ("0.5", 50.0),
     (45, 45.0), (100, 100.0)],
)
def test_normalize_battery_valid(value, expected):
    assert t.normalize_battery(value) == expected


@pytest.mark.parametrize("value", [-0.1, 101, None, "vide", float("nan")])
def test_normalize_battery_invalid(value):
    assert t.normalize_battery(value) is None


@pytest.mark.parametrize(
    "pct, expected",
    [(0.0, "critique"), (19.9, "critique"), (20.0, "faible"), (39.9, "faible"),
     (40.0, "correct"), (100.0, "correct"), (None, "inconnu")],
)
def test_battery_level_thresholds(pct, expected):
    assert t.battery_level(pct) == expected


# --- Autonomie ----------------------------------------------------------------

@pytest.mark.parametrize(
    "value, expected",
    [(67562, 67.56), (0, 0.0), ("1500", 1.5), (-10, None), (None, None)],
)
def test_meters_to_km(value, expected):
    assert t.meters_to_km(value) == expected


# --- Dates --------------------------------------------------------------------

def test_parse_timestamp_unix():
    assert t.parse_timestamp(1796378400) == datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


def test_parse_timestamp_unix_as_text():
    assert t.parse_timestamp("1796378400") == datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


def test_parse_timestamp_iso_with_timezone():
    assert t.parse_timestamp("2026-12-04T11:00:00+01:00") == datetime(
        2026, 12, 4, 10, 0, tzinfo=timezone.utc
    )


def test_parse_timestamp_iso_without_timezone_is_utc():
    assert t.parse_timestamp("2026-12-04T10:00:00") == datetime(
        2026, 12, 4, 10, 0, tzinfo=timezone.utc
    )


@pytest.mark.parametrize("value", [None, 0, -5, "pas une date", 1e20])
def test_parse_timestamp_invalid(value):
    assert t.parse_timestamp(value) is None


# --- Disponibilité et zone ----------------------------------------------------

@pytest.mark.parametrize(
    "disabled, reserved, expected",
    [(False, False, True), (True, False, False), (False, True, False), (True, True, False)],
)
def test_is_available(disabled, reserved, expected):
    assert t.is_available(disabled, reserved) is expected


@pytest.mark.parametrize(
    "lat, lon, expected",
    [(48.8566, 2.3522, True), (48.75, 2.20, True), (45.76, 4.83, False),
     (48.8566, None, False), (None, 2.35, False), (0.0, 0.0, False)],
)
def test_is_in_paris(lat, lon, expected):
    assert t.is_in_paris(lat, lon) is expected


# --- Transformation complète --------------------------------------------------

def test_transform_valid_vehicle():
    result = t.transform_vehicles([vehicle()], snapshot_at=SNAPSHOT)

    assert result.rejected_total == 0
    assert list(result.vehicles.columns) == t.COLUMNS
    row = result.vehicles.iloc[0]
    assert row["vehicle_id"] == "bike-001"
    assert row["vehicle_type"] == "dott_bicycle"
    assert row["battery_pct"] == 88.0
    assert row["battery_level"] == "correct"
    assert row["range_km"] == 67.56
    assert bool(row["is_available"]) is True
    assert row["last_reported"] == datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
    assert row["snapshot_at"] == SNAPSHOT


def test_transform_rejects_invalid_rows():
    raw = [
        "pas un dictionnaire",
        vehicle(bike_id=None),
        vehicle(bike_id="   "),
        vehicle(bike_id="hors-zone", lat=45.76, lon=4.83),
        vehicle(bike_id="sans-coord", lat=None),
        vehicle(bike_id="coord-texte", lat="abc"),
        vehicle(bike_id="ok"),
    ]

    result = t.transform_vehicles(raw, snapshot_at=SNAPSHOT)

    assert list(result.vehicles["vehicle_id"]) == ["ok"]
    assert result.rejected == {
        "format_invalide": 1,
        "id_manquant": 2,
        "coordonnees_invalides": 3,
        "doublon": 0,
    }
    assert result.rejected_total == 6


def test_transform_keeps_most_recent_duplicate():
    raw = [
        vehicle(current_fuel_percent=0.50, last_reported=1796378000),
        vehicle(current_fuel_percent=0.30, last_reported=1796378400),
        vehicle(current_fuel_percent=0.90, last_reported=None),
    ]

    result = t.transform_vehicles(raw, snapshot_at=SNAPSHOT)

    assert len(result.vehicles) == 1
    assert result.vehicles.iloc[0]["battery_pct"] == 30.0
    assert result.rejected["doublon"] == 2


def test_transform_handles_missing_optional_fields():
    raw = [{"bike_id": 42, "lat": "48.85", "lon": "2.35"}]

    row = t.transform_vehicles(raw, snapshot_at=SNAPSHOT).vehicles.iloc[0]

    assert row["vehicle_id"] == "42"
    assert row["vehicle_type"] == "inconnu"
    assert row["battery_pct"] is None
    assert row["battery_level"] == "inconnu"
    assert row["range_km"] is None
    assert bool(row["is_disabled"]) is False
    assert bool(row["is_reserved"]) is False
    assert bool(row["is_available"]) is True


def test_transform_disabled_and_reserved_are_not_available():
    raw = [
        vehicle(bike_id="a", is_disabled=True),
        vehicle(bike_id="b", is_reserved="true"),
        vehicle(bike_id="c", current_fuel_percent=0.12),
    ]

    vehicles = t.transform_vehicles(raw, snapshot_at=SNAPSHOT).vehicles.set_index("vehicle_id")

    assert not vehicles.loc["a", "is_available"]
    assert not vehicles.loc["b", "is_available"]
    assert vehicles.loc["c", "is_available"]
    assert vehicles.loc["c", "battery_level"] == "critique"


def test_transform_empty_list():
    result = t.transform_vehicles([])

    assert result.vehicles.empty
    assert list(result.vehicles.columns) == t.COLUMNS
    assert result.rejected_total == 0


def test_transform_default_snapshot_is_now():
    before = datetime.now(timezone.utc)
    row = t.transform_vehicles([vehicle()]).vehicles.iloc[0]
    assert row["snapshot_at"] >= before


# --- Météo --------------------------------------------------------------------

def weather_payload(**current_overrides):
    current = {
        "time": "2026-12-04T11:30",
        "temperature_2m": 5.7,
        "relative_humidity_2m": 93,
        "precipitation": 0.0,
        "wind_speed_10m": 3.3,
    }
    current.update(current_overrides)
    return {"utc_offset_seconds": 3600, "current": current}


def test_transform_weather_valid():
    assert t.transform_weather(weather_payload()) == {
        "observed_at": datetime(2026, 12, 4, 10, 30, tzinfo=timezone.utc),
        "temperature_c": 5.7,
        "humidity_pct": 93.0,
        "precipitation_mm": 0.0,
        "wind_kmh": 3.3,
    }


@pytest.mark.parametrize(
    "field, value, column",
    [("relative_humidity_2m", 150, "humidity_pct"),
     ("precipitation", -1, "precipitation_mm"),
     ("temperature_2m", 99, "temperature_c"),
     ("wind_speed_10m", "fort", "wind_kmh"),
     ("temperature_2m", None, "temperature_c")],
)
def test_transform_weather_impossible_value_is_emptied(field, value, column):
    weather = t.transform_weather(weather_payload(**{field: value}))
    assert weather[column] is None
    assert weather["observed_at"] is not None  # le reste est conservé


def test_transform_weather_time_with_timezone():
    weather = t.transform_weather(weather_payload(time="2026-12-04T11:30:00+01:00"))
    assert weather["observed_at"] == datetime(2026, 12, 4, 10, 30, tzinfo=timezone.utc)


def test_transform_weather_time_without_offset_is_utc():
    payload = weather_payload()
    del payload["utc_offset_seconds"]
    assert t.transform_weather(payload)["observed_at"] == datetime(
        2026, 12, 4, 11, 30, tzinfo=timezone.utc
    )


@pytest.mark.parametrize("value", [None, 1796378400, "hier"])
def test_transform_weather_invalid_time(value):
    assert t.transform_weather(weather_payload(time=value))["observed_at"] is None


@pytest.mark.parametrize("payload", [None, "texte", {}, {"current": "x"}])
def test_transform_weather_missing_payload(payload):
    assert t.transform_weather(payload) is None
