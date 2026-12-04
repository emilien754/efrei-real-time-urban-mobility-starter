"""Dashboard Streamlit de la flotte Dott à Paris.

Lancement (depuis la racine du dépôt) :
    PYTHONPATH=. streamlit run frontend/app.py
Réglage : ``API_URL`` (adresse de l'API FastAPI, ``http://localhost:8000`` par défaut).
Toutes les données viennent de l'API : rien n'est codé en dur, aucun accès direct aux bases.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st

from frontend import charts
from frontend.api_client import ApiClient, ApiError, Filters

PERIODS = {"6 heures": 6, "24 heures": 24, "3 jours": 72, "7 jours": 168}
AVAILABILITY = {"Tous": None, "Disponibles": True, "Indisponibles": False}
REFRESH_SECONDS = 60
RANGE_MAX_KM = 100
TABLE_ROWS = 500
TABLE_COLUMNS = {
    "vehicle_id": "Identifiant", "vehicle_type": "Type", "battery_pct": "Batterie (%)",
    "battery_level": "Niveau", "range_km": "Autonomie (km)", "is_available": "Disponible",
    "lat": "Latitude", "lon": "Longitude", "last_reported": "Dernière remontée",
}


def sidebar(client: ApiClient) -> tuple[Filters, int, bool]:
    """Filtres de la barre latérale : renvoie les filtres, la période (h) et l'auto-actualisation."""
    st.sidebar.header("Filtres")
    critical_only = st.sidebar.toggle("Critiques uniquement (< 20 %)", key="critical_only")
    low, high = st.sidebar.slider("Batterie (%)", 0, 100, (0, 100), disabled=critical_only)
    range_low, range_high = st.sidebar.slider("Autonomie (km)", 0, RANGE_MAX_KM, (0, RANGE_MAX_KM))
    availability = st.sidebar.selectbox("Disponibilité", list(AVAILABILITY))
    try:
        types = [row["label"] for row in client.distributions(Filters())["vehicle_types"]]
    except ApiError:
        types = []
    vehicle_type = st.sidebar.selectbox("Type de véhicule", ["Tous", *types])
    period = st.sidebar.selectbox("Période des courbes", list(PERIODS), index=1)

    st.sidebar.header("Actualisation")
    auto = st.sidebar.toggle(f"Automatique (toutes les {REFRESH_SECONDS} s)", value=True)
    st.sidebar.button("Actualiser maintenant")  # un clic relance la page

    filters = Filters(
        battery_min=None if critical_only or low == 0 else low,
        battery_max=20 if critical_only else (None if high == 100 else high),
        range_min=range_low or None,
        range_max=None if range_high == RANGE_MAX_KM else range_high,
        available=AVAILABILITY[availability],
        vehicle_type=None if vehicle_type == "Tous" else vehicle_type,
    )
    return filters, PERIODS[period], auto


def kpi_section(kpis: dict) -> None:
    row1 = st.columns(4)
    row1[0].metric("Véhicules", kpis["total"])
    row1[1].metric("Disponibles (estim.)", kpis["available"],
                   help="Ni désactivés ni réservés : estimation, pas une garantie.")
    row1[2].metric("Batterie moyenne", charts.format_number(kpis["avg_battery_pct"], " %"))
    row1[3].metric("Autonomie moyenne", charts.format_number(kpis["avg_range_km"], " km"))
    row2 = st.columns(4)
    row2[0].metric("🔴 Critiques (< 20 %)", kpis["critical"])
    row2[1].metric("🟠 Faibles (20-40 %)", kpis["low"])
    row2[2].metric("Désactivés", kpis["disabled"])
    row2[3].metric("Réservés", kpis["reserved"])


def vehicle_card(client: ApiClient, vehicle_id: str) -> None:
    """Fiche d'un véhicule et courbe de sa batterie (historique Cassandra)."""
    try:
        vehicle = client.vehicle(vehicle_id)
    except ApiError:
        st.warning(f"Véhicule introuvable : {vehicle_id}")
        return
    st.markdown(f"**{vehicle['vehicle_type']}** — `{vehicle['vehicle_id']}`")
    st.markdown(
        f"Batterie : **{charts.format_number(vehicle['battery_pct'], ' %')}** "
        f"({vehicle['battery_level']})  \n"
        f"Autonomie : **{charts.format_number(vehicle['range_km'], ' km')}**  \n"
        f"Disponible : **{'oui' if vehicle['is_available'] else 'non'}**  \n"
        f"Position : {vehicle['lat']:.5f}, {vehicle['lon']:.5f}  \n"
        f"Dernière remontée : {charts.format_ingestion(vehicle['last_reported'])}"
    )
    try:
        points = client.vehicle_history(vehicle_id)["points"]
    except ApiError:
        st.info("Historique indisponible (Cassandra injoignable).")
        return
    st.plotly_chart(
        charts.trend_chart(points, "battery_pct", "Batterie sur 24 h (%)", charts.BATTERY_COLORS["correct"]),
        width="stretch",
    )


def map_section(client: ApiClient, frame: pd.DataFrame) -> None:
    left, right = st.columns([2, 1])
    with left:
        st.subheader("Carte des véhicules")
        selected = None
        if frame.empty:
            st.info("Aucun véhicule ne correspond aux filtres.")
        else:
            event = st.pydeck_chart(charts.map_deck(frame), on_select="rerun",
                                    selection_mode="single-object", key="map")
            objects = event.selection.objects.get(charts.MAP_LAYER_ID, [])
            selected = objects[0]["vehicle_id"] if objects else None
    with right:
        st.subheader("Fiche du véhicule")
        typed = st.text_input("Identifiant (ou clic sur la carte)", key="vehicle_id").strip()
        vehicle_id = selected or typed
        if vehicle_id:
            vehicle_card(client, vehicle_id)
        else:
            st.caption("Cliquez sur un point de la carte.")


def charts_section(distributions: dict, points: list[dict], period_label: str) -> None:
    columns = st.columns(3)
    columns[0].plotly_chart(charts.label_count_chart(
        distributions["battery_levels"], "Niveaux de batterie", charts.BATTERY_COLORS), width="stretch")
    columns[1].plotly_chart(charts.range_chart(
        distributions["range_km"], "Distribution des autonomies"), width="stretch")
    columns[2].plotly_chart(charts.label_count_chart(
        distributions["statuses"], "Statuts", charts.STATUS_COLORS), width="stretch")
    columns = st.columns(2)
    columns[0].plotly_chart(charts.trend_chart(
        points, "avg_battery_pct", f"Batterie moyenne (%) — {period_label}", "#2ca02c"), width="stretch")
    columns[1].plotly_chart(charts.trend_chart(
        points, "critical", f"Véhicules critiques — {period_label}", charts.BATTERY_COLORS["critique"]),
        width="stretch")
    columns = st.columns(2)
    columns[0].plotly_chart(charts.trend_chart(
        points, "available", f"Véhicules disponibles — {period_label}", "#1f77b4"), width="stretch")
    columns[1].plotly_chart(charts.label_count_chart(
        distributions["vehicle_types"], "Types de véhicules", horizontal=True), width="stretch")


def table_section(frame: pd.DataFrame, total: int) -> None:
    st.subheader(f"Véhicules ({total}, batterie la plus faible d'abord)")
    if frame.empty:
        return
    table = frame[list(TABLE_COLUMNS)].head(TABLE_ROWS).rename(columns=TABLE_COLUMNS)
    st.dataframe(table, hide_index=True, width="stretch")
    if total > TABLE_ROWS:
        st.caption(f"{TABLE_ROWS} premiers affichés ; affinez les filtres pour voir les autres.")


def content(client: ApiClient, filters: Filters, period_hours: int) -> None:
    """Toute la partie données de la page (relancée seule lors de l'actualisation automatique)."""
    health = client.health()
    try:
        kpis = client.kpis(filters)
        vehicles = client.vehicles(filters)
        distributions = client.distributions(filters)
        until = datetime.now(timezone.utc)
        points = client.history(until - timedelta(hours=period_hours), until)["points"]
    except ApiError as exc:
        st.error(f"Données indisponibles : {exc}")
        return

    status = health.get("status", "injoignable")
    icon = {"ok": "🟢", "dégradé": "🟠"}.get(status, "🔴")
    st.caption(f"Dernière collecte : **{charts.format_ingestion(kpis['last_ingestion'])}** · "
               f"API {icon} {status}")
    kpi_section(kpis)
    frame = charts.vehicles_frame(vehicles["items"])
    map_section(client, frame)
    period_label = next(label for label, hours in PERIODS.items() if hours == period_hours)
    charts_section(distributions, points, period_label)
    table_section(frame, vehicles["total"])


def main() -> None:
    st.set_page_config(page_title="Urban Mobility — Paris", page_icon="🛴", layout="wide")
    st.title("Mobilité urbaine — flotte Dott à Paris")
    client = ApiClient.from_env()
    filters, period_hours, auto = sidebar(client)
    refresh = st.fragment(run_every=REFRESH_SECONDS if auto else None)(content)
    refresh(client, filters, period_hours)


main()
