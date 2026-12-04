"""Graphiques Plotly et carte PyDeck du dashboard, construits à partir des réponses de l'API."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import pydeck as pdk

# Couleurs des niveaux de batterie (cahier des charges : rouge, orange, vert)
BATTERY_COLORS = {
    "critique": "#d62728",
    "faible": "#ff7f0e",
    "correct": "#2ca02c",
    "inconnu": "#7f7f7f",
}
STATUS_COLORS = {"disponible": "#2ca02c", "désactivé": "#7f7f7f", "réservé": "#1f77b4"}
PARIS_VIEW = pdk.ViewState(latitude=48.8566, longitude=2.3522, zoom=11.3)
MAP_LAYER_ID = "vehicles"


def hex_to_rgb(color: str) -> list[int]:
    """« #d62728 » -> [214, 39, 40] (format des couleurs PyDeck)."""
    color = color.lstrip("#")
    return [int(color[i:i + 2], 16) for i in (0, 2, 4)]


def parse_time(value: str | None) -> datetime | None:
    """Date ISO de l'API -> datetime UTC (``None`` si absente)."""
    if not value:
        return None
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def format_ingestion(value: str | None, now: datetime | None = None) -> str:
    """« 04/12/2026 13:29 UTC (il y a 5 min) »."""
    moment = parse_time(value)
    if moment is None:
        return "aucune collecte"
    now = now or datetime.now(timezone.utc)
    minutes = max(0, int((now - moment).total_seconds() // 60))
    age = f"il y a {minutes} min" if minutes < 120 else f"il y a {minutes // 60} h"
    return f"{moment:%d/%m/%Y %H:%M} UTC ({age})"


def format_number(value: float | None, unit: str = "", decimals: int = 1) -> str:
    if value is None or pd.isna(value):  # pandas remplace les valeurs absentes par NaN
        return "—"
    return f"{value:.{decimals}f}{unit}".replace(".", ",")


def empty_figure(title: str) -> go.Figure:
    figure = go.Figure()
    figure.add_annotation(text="Aucune donnée", showarrow=False, x=0.5, y=0.5,
                          xref="paper", yref="paper")
    figure.update_layout(title=title, xaxis_visible=False, yaxis_visible=False)
    return figure


def finish(figure: go.Figure, title: str) -> go.Figure:
    figure.update_layout(title=title, margin={"l": 10, "r": 10, "t": 40, "b": 10},
                         height=300, showlegend=False)
    return figure


def label_count_chart(
    rows: list[dict[str, Any]], title: str, colors: dict[str, str] | None = None,
    horizontal: bool = False,
) -> go.Figure:
    """Barres « libellé -> nombre » (niveaux de batterie, statuts, types)."""
    if not rows:
        return empty_figure(title)
    frame = pd.DataFrame(rows)
    axes = {"x": "count", "y": "label"} if horizontal else {"x": "label", "y": "count"}
    figure = px.bar(
        frame, **axes, color="label", color_discrete_map=colors or {},
        labels={"label": "", "count": "véhicules"}, text="count",
    )
    return finish(figure, title)


def range_chart(buckets: list[dict[str, Any]], title: str) -> go.Figure:
    """Distribution des autonomies par tranches de 10 km."""
    if not buckets:
        return empty_figure(title)
    frame = pd.DataFrame(buckets)
    frame["tranche"] = frame["min_km"].astype(str) + "-" + frame["max_km"].astype(str) + " km"
    figure = px.bar(frame, x="tranche", y="count", labels={"tranche": "", "count": "véhicules"},
                    text="count")
    return finish(figure, title)


def trend_chart(points: list[dict[str, Any]], column: str, title: str, color: str) -> go.Figure:
    """Courbe d'une valeur par collecte (batterie moyenne, critiques, disponibles)."""
    frame = pd.DataFrame(points)
    if frame.empty or frame[column].isna().all():
        return empty_figure(title)
    frame["snapshot_at"] = pd.to_datetime(frame["snapshot_at"], utc=True)
    figure = px.line(frame, x="snapshot_at", y=column, markers=True,
                     labels={"snapshot_at": "heure (UTC)", column: ""})
    figure.update_traces(line_color=color)
    return finish(figure, title)


def vehicles_frame(items: list[dict[str, Any]]) -> pd.DataFrame:
    """Véhicules de l'API, avec la couleur et les textes affichés sur la carte."""
    frame = pd.DataFrame(items)
    if frame.empty:
        return frame
    frame["color"] = frame["battery_level"].map(
        lambda level: hex_to_rgb(BATTERY_COLORS.get(level, BATTERY_COLORS["inconnu"]))
    )
    frame["battery_text"] = frame["battery_pct"].map(lambda v: format_number(v, " %"))
    frame["range_text"] = frame["range_km"].map(lambda v: format_number(v, " km"))
    return frame


def map_deck(frame: pd.DataFrame) -> pdk.Deck:
    """Carte de Paris : un point par véhicule, coloré selon la batterie."""
    layer = pdk.Layer(
        "ScatterplotLayer",
        id=MAP_LAYER_ID,
        data=frame,
        get_position=["lon", "lat"],
        get_fill_color="color",
        get_radius=25,
        radius_min_pixels=2,
        radius_max_pixels=8,
        pickable=True,
        auto_highlight=True,
    )
    tooltip = {"html": "<b>{vehicle_type}</b><br/>Batterie : {battery_text}<br/>"
                       "Autonomie : {range_text}<br/><small>{vehicle_id}</small>"}
    return pdk.Deck(layers=[layer], initial_view_state=PARIS_VIEW, map_style="light",
                    tooltip=tooltip)
