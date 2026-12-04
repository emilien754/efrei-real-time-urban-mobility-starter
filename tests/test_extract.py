"""Tests de l'extraction (réseau simulé : aucun appel aux vraies API)."""
import pytest

from data_pipeline import extract as e
from starter.api import dott_api, weather_api

NO_WAIT = {"sleep": lambda seconds: None}


class Flaky:
    """Fonction simulée qui échoue ``failures`` fois avant de réussir."""

    def __init__(self, failures, error, result="ok"):
        self.failures = failures
        self.error = error
        self.result = result
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error("panne simulée")
        return self.result


# --- with_retry ---------------------------------------------------------------

def test_retry_success_first_try():
    func = Flaky(0, RuntimeError)
    assert e.with_retry(func, name="test", errors=(RuntimeError,), **NO_WAIT) == "ok"
    assert func.calls == 1


def test_retry_recovers_after_failures():
    waits = []
    func = Flaky(2, RuntimeError)

    result = e.with_retry(
        func, name="test", errors=(RuntimeError,), attempts=3, delay=2.0, sleep=waits.append
    )

    assert result == "ok"
    assert func.calls == 3
    assert waits == [2.0, 4.0]  # l'attente double à chaque échec


def test_retry_gives_up_and_reraises():
    func = Flaky(5, RuntimeError)
    with pytest.raises(RuntimeError):
        e.with_retry(func, name="test", errors=(RuntimeError,), attempts=3, **NO_WAIT)
    assert func.calls == 3


def test_retry_does_not_catch_other_errors():
    func = Flaky(1, KeyError)
    with pytest.raises(KeyError):
        e.with_retry(func, name="test", errors=(RuntimeError,), **NO_WAIT)
    assert func.calls == 1


def test_retry_rejects_zero_attempts():
    with pytest.raises(ValueError):
        e.with_retry(lambda: "ok", name="test", errors=(RuntimeError,), attempts=0)


# --- extract_vehicles / extract_weather ---------------------------------------

def test_extract_vehicles_uses_dott_client(monkeypatch):
    monkeypatch.setattr(dott_api, "get_vehicles", Flaky(1, dott_api.GBFSError, [{"bike_id": "a"}]))
    assert e.extract_vehicles(**NO_WAIT) == [{"bike_id": "a"}]


def test_extract_weather_passes_coordinates(monkeypatch):
    received = {}

    def fake_weather(latitude, longitude):
        received.update(latitude=latitude, longitude=longitude)
        return {"current": {}}

    monkeypatch.setattr(weather_api, "get_current_weather", fake_weather)

    assert e.extract_weather(45.0, 5.0, **NO_WAIT) == {"current": {}}
    assert received == {"latitude": 45.0, "longitude": 5.0}


# --- extract_all --------------------------------------------------------------

def test_extract_all_success(monkeypatch):
    monkeypatch.setattr(dott_api, "get_vehicles", lambda: [{"bike_id": "a"}])
    monkeypatch.setattr(weather_api, "get_current_weather", lambda **kw: {"current": {"x": 1}})

    result = e.extract_all(**NO_WAIT)

    assert result.vehicles == [{"bike_id": "a"}]
    assert result.weather == {"current": {"x": 1}}
    assert result.errors == []


def test_extract_all_weather_down_keeps_vehicles(monkeypatch):
    monkeypatch.setattr(dott_api, "get_vehicles", lambda: [{"bike_id": "a"}])
    monkeypatch.setattr(
        weather_api, "get_current_weather", Flaky(10, weather_api.WeatherAPIError)
    )

    result = e.extract_all(**NO_WAIT)

    assert result.vehicles == [{"bike_id": "a"}]
    assert result.weather is None
    assert len(result.errors) == 1
    assert "Météo indisponible" in result.errors[0]


def test_extract_all_vehicles_down_raises(monkeypatch):
    monkeypatch.setattr(dott_api, "get_vehicles", Flaky(10, dott_api.GBFSError))
    with pytest.raises(e.ExtractionError, match="Véhicules Dott indisponibles"):
        e.extract_all(**NO_WAIT)
