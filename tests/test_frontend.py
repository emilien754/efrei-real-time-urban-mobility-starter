"""Tests du dashboard : client de l'API, graphiques et page Streamlit (aucun réseau)."""
from datetime import datetime, timezone

import pytest
import requests
from streamlit.testing.v1 import AppTest

from frontend import charts
from frontend.api_client import ApiClient, ApiError, Filters

NOW = "2026-12-04T13:29:21Z"

VEHICLE = {
    "vehicle_id": "v1", "vehicle_type": "dott_bicycle", "lat": 48.85, "lon": 2.35,
    "battery_pct": 9.0, "battery_level": "critique", "range_km": 3.26,
    "is_disabled": False, "is_reserved": False, "is_available": True,
    "last_reported": NOW, "snapshot_at": NOW,
}
KPIS = {"total": 2, "available": 2, "avg_battery_pct": 50.5, "critical": 1, "low": 0,
        "disabled": 0, "reserved": 0, "avg_range_km": 30.0, "last_ingestion": NOW, "weather": None}
DISTRIBUTIONS = {
    "battery_levels": [{"label": "critique", "count": 1}, {"label": "correct", "count": 1}],
    "range_km": [{"min_km": 0, "max_km": 10, "count": 1}],
    "statuses": [{"label": "disponible", "count": 2}],
    "vehicle_types": [{"label": "dott_bicycle", "count": 2}],
}
POINTS = [{"snapshot_at": NOW, "vehicles_kept": 2, "available": 2, "critical": 1,
           "avg_battery_pct": 50.5, "avg_range_km": 30.0}]


# --- Client de l'API ----------------------------------------------------------

class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self.payload = payload
        self.text = text

    def json(self):
        if self.payload is None:
            raise ValueError("pas du JSON")
        return self.payload


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response or FakeResponse(payload={})
        self.error = error
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        if self.error:
            raise self.error
        return self.response


def test_filters_params_skip_none_and_lowercase_booleans():
    assert Filters().params() == {}
    assert Filters(battery_max=20, available=False, vehicle_type="x").params() == {
        "battery_max": 20, "available": "false", "vehicle_type": "x"}


def test_client_from_env(monkeypatch):
    monkeypatch.setenv("API_URL", "http://api:8000/")
    monkeypatch.setenv("API_TIMEOUT", "3")
    client = ApiClient.from_env()
    assert client.base_url == "http://api:8000" and client.timeout == 3


@pytest.mark.parametrize(
    "call, url, params",
    [
        (lambda c: c.kpis(Filters(battery_max=20)), "/api/kpis", {"battery_max": 20}),
        (lambda c: c.vehicles(Filters(), limit=5), "/api/vehicles", {"limit": 5}),
        (lambda c: c.vehicle("a/b"), "/api/vehicles/a%2Fb", None),
        (lambda c: c.vehicle_history("a"), "/api/vehicles/a/history", None),
        (lambda c: c.distributions(Filters()), "/api/stats/distributions", {}),
        (lambda c: c.history(datetime(2026, 12, 4, tzinfo=timezone.utc),
                             datetime(2026, 12, 5, tzinfo=timezone.utc)),
         "/api/history", {"since": "2026-12-04T00:00:00+00:00", "until": "2026-12-05T00:00:00+00:00"}),
    ],
)
def test_client_calls(call, url, params):
    session = FakeSession(FakeResponse(payload={"ok": True}))
    assert call(ApiClient("http://api", 4, session)) == {"ok": True}
    assert session.calls == [("http://api" + url, params, 4)]


def test_client_network_error():
    session = FakeSession(error=requests.ConnectionError("refusé"))
    with pytest.raises(ApiError, match="API injoignable"):
        ApiClient("http://api", session=session).kpis(Filters())


def test_client_http_error():
    session = FakeSession(FakeResponse(503, text="Base de données indisponible"))
    with pytest.raises(ApiError, match="Erreur 503 sur /kpis"):
        ApiClient("http://api", session=session).kpis(Filters())


def test_health_never_raises():
    ok = FakeSession(FakeResponse(payload={"status": "ok"}))
    assert ApiClient("http://api", session=ok).health() == {"status": "ok"}
    down = FakeSession(error=requests.ConnectionError())
    assert ApiClient("http://api", session=down).health() == {"status": "injoignable"}
    not_json = FakeSession(FakeResponse(502, payload=None))
    assert ApiClient("http://api", session=not_json).health() == {"status": "injoignable"}


# --- Graphiques et carte ------------------------------------------------------

def test_hex_to_rgb():
    assert charts.hex_to_rgb("#d62728") == [214, 39, 40]


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, "aucune collecte"),
        ("2026-12-04T13:25:00Z", "04/12/2026 13:25 UTC (il y a 5 min)"),
        ("2026-12-04T10:00:00+00:00", "04/12/2026 10:00 UTC (il y a 3 h)"),
        ("2026-12-04T13:40:00Z", "04/12/2026 13:40 UTC (il y a 0 min)"),  # horloges décalées
    ],
)
def test_format_ingestion(value, expected):
    now = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
    assert charts.format_ingestion(value, now) == expected


def test_format_number():
    assert charts.format_number(None) == "—"
    assert charts.format_number(54.25, " %") == "54,2 %"
    assert charts.format_number(3.256, " km", 2) == "3,26 km"


def test_label_count_chart_uses_battery_colors():
    figure = charts.label_count_chart(DISTRIBUTIONS["battery_levels"], "Niveaux", charts.BATTERY_COLORS)
    colors = {trace.name: trace.marker.color for trace in figure.data}
    assert colors == {"critique": "#d62728", "correct": "#2ca02c"}
    assert figure.layout.title.text == "Niveaux"


def test_label_count_chart_horizontal():
    figure = charts.label_count_chart(DISTRIBUTIONS["vehicle_types"], "Types", horizontal=True)
    assert figure.data[0].orientation == "h"


def test_range_chart_labels():
    figure = charts.range_chart(DISTRIBUTIONS["range_km"], "Autonomies")
    assert list(figure.data[0].x) == ["0-10 km"]


def test_trend_chart():
    figure = charts.trend_chart(POINTS, "critical", "Critiques", "#d62728")
    assert list(figure.data[0].y) == [1]
    assert figure.data[0].line.color == "#d62728"


@pytest.mark.parametrize(
    "build",
    [
        lambda: charts.label_count_chart([], "Vide"),
        lambda: charts.range_chart([], "Vide"),
        lambda: charts.trend_chart([], "critical", "Vide", "#000"),
        lambda: charts.trend_chart([{"snapshot_at": NOW, "x": None}], "x", "Vide", "#000"),
    ],
)
def test_empty_charts_say_no_data(build):
    figure = build()
    assert figure.layout.annotations[0].text == "Aucune donnée"


def test_vehicles_frame_and_map():
    unknown = {**VEHICLE, "vehicle_id": "v2", "battery_pct": None, "battery_level": "autre"}
    frame = charts.vehicles_frame([VEHICLE, unknown])
    assert frame["color"].tolist() == [[214, 39, 40], [127, 127, 127]]
    assert frame["battery_text"].tolist() == ["9,0 %", "—"]
    deck = charts.map_deck(frame)
    assert deck.layers[0].id == charts.MAP_LAYER_ID
    assert charts.vehicles_frame([]).empty


# --- Page Streamlit -----------------------------------------------------------

class FakeClient:
    """Faux client de l'API pour la page (mêmes méthodes que ApiClient)."""

    fail = False
    unknown_vehicle = False
    history_down = False
    items = [VEHICLE]
    total = 1
    instances = []

    def __init__(self):
        self.calls = []
        FakeClient.instances.append(self)

    @classmethod
    def from_env(cls):
        return cls()

    def _check(self, name, *args):
        self.calls.append((name, *args))
        if self.fail:
            raise ApiError("API injoignable")

    def health(self):
        return {"status": "dégradé" if self.history_down else "ok"}

    def kpis(self, filters):
        self._check("kpis", filters)
        return KPIS

    def vehicles(self, filters, limit=10_000):
        self._check("vehicles", filters)
        return {"total": self.total, "count": len(self.items), "limit": limit, "offset": 0,
                "items": self.items}

    def distributions(self, filters):
        self._check("distributions", filters)
        return DISTRIBUTIONS

    def history(self, since, until):
        self._check("history", since, until)
        return {"since": since, "until": until, "points": POINTS}

    def vehicle(self, vehicle_id):
        if self.unknown_vehicle:
            raise ApiError("404")
        return VEHICLE

    def vehicle_history(self, vehicle_id):
        if self.history_down:
            raise ApiError("503")
        return {"points": POINTS and [{**POINTS[0], "battery_pct": 9.0}]}


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr("frontend.api_client.ApiClient", FakeClient)
    FakeClient.fail = FakeClient.unknown_vehicle = FakeClient.history_down = False
    FakeClient.items, FakeClient.total = [VEHICLE], 1
    FakeClient.instances = []
    return AppTest.from_file("../frontend/app.py", default_timeout=30)


def last_filters():
    return [call[1] for call in FakeClient.instances[-1].calls if call[0] == "kpis"][-1]


def test_page_shows_kpis_charts_and_table(page):
    page.run()
    assert not page.exception
    metrics = {m.label: m.value for m in page.metric}
    assert metrics["Véhicules"] == "2"
    assert metrics["🔴 Critiques (< 20 %)"] == "1"
    assert metrics["Batterie moyenne"] == "50,5 %"
    assert "Dernière collecte" in page.caption[0].value and "🟢 ok" in page.caption[0].value
    assert len(page.get("plotly_chart")) == 7
    assert len(page.dataframe) == 1
    assert last_filters() == Filters()


def test_critical_only_filter(page):
    page.run()
    page.toggle(key="critical_only").set_value(True).run()
    assert last_filters() == Filters(battery_max=20)


def test_other_filters(page):
    page.run()
    page.slider[0].set_value((10, 80))
    page.slider[1].set_value((5, 50))
    page.selectbox[0].set_value("Indisponibles")
    page.selectbox[1].set_value("dott_bicycle")
    page.run()
    assert last_filters() == Filters(10, 80, 5, 50, False, "dott_bicycle")


def test_vehicle_card(page):
    page.run()
    page.text_input(key="vehicle_id").input("v1").run()
    assert not page.exception
    assert any("dott_bicycle" in m.value for m in page.markdown)
    assert len(page.get("plotly_chart")) == 8  # 7 graphiques + batterie du véhicule


def test_vehicle_card_unknown_and_history_down(page):
    FakeClient.unknown_vehicle = True
    page.run()
    page.text_input(key="vehicle_id").input("zzz").run()
    assert "Véhicule introuvable" in page.warning[0].value

    FakeClient.unknown_vehicle, FakeClient.history_down = False, True
    page.text_input(key="vehicle_id").input("v1").run()
    assert "Historique indisponible" in page.info[0].value
    assert "🟠 dégradé" in page.caption[0].value


def test_api_down_shows_error(page):
    FakeClient.fail = True
    page.run()
    assert not page.exception
    assert "Données indisponibles" in page.error[0].value


def test_no_vehicle_matches_filters(page):
    FakeClient.items, FakeClient.total = [], 0
    page.run()
    assert not page.exception
    assert "Aucun véhicule" in page.info[0].value
    assert len(page.dataframe) == 0


def test_long_list_is_truncated(page):
    FakeClient.total = 600
    page.run()
    assert any("500 premiers" in caption.value for caption in page.caption)
