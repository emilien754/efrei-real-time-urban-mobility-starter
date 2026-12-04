"""Lecture des données dans PostgreSQL (état courant, collectes) et Cassandra (historique).

L'API ne fait que lire : la connexion PostgreSQL est ouverte en lecture seule.
- PostgreSQL : une connexion courte par requête (peu de trafic, aucun pool à gérer).
- Cassandra : une session ouverte au premier besoin puis gardée (la créer
  coûte cher : découverte des 3 nœuds). Si Cassandra est en panne, seule la
  fiche historique d'un véhicule échoue ; le reste de l'API fonctionne.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

import psycopg
from cassandra.query import dict_factory
from psycopg.rows import dict_row

from backend.app.filters import BATTERY_LEVELS, VehicleFilters
from data_pipeline.load import (
    CONSISTENCY_LEVELS,
    CassandraConfig,
    PostgresConfig,
    StorageError,
    connect_cassandra,
    connect_postgres,
)
from data_pipeline.transform import COLUMNS

STATUSES = ("disponible", "désactivé", "réservé")
RANGE_BUCKET_KM = 10

KPIS_SQL = """
SELECT count(*) AS total,
       count(*) FILTER (WHERE is_available) AS available,
       round(avg(battery_pct), 1) AS avg_battery_pct,
       count(*) FILTER (WHERE battery_level = 'critique') AS critical,
       count(*) FILTER (WHERE battery_level = 'faible') AS low,
       count(*) FILTER (WHERE is_disabled) AS disabled,
       count(*) FILTER (WHERE is_reserved) AS reserved,
       round(avg(range_km), 2) AS avg_range_km
FROM vehicles_current {where}
"""

LAST_COLLECTION_SQL = """
SELECT snapshot_at, weather_observed_at, temperature_c, humidity_pct,
       precipitation_mm, wind_kmh
FROM collections ORDER BY snapshot_at DESC LIMIT 1
"""

COUNT_VEHICLES_SQL = "SELECT count(*) AS total FROM vehicles_current {where}"

VEHICLES_SQL = f"""
SELECT {", ".join(COLUMNS)} FROM vehicles_current {{where}}
ORDER BY battery_pct ASC NULLS LAST, vehicle_id
LIMIT %s OFFSET %s
"""

VEHICLE_SQL = f"SELECT {', '.join(COLUMNS)} FROM vehicles_current WHERE vehicle_id = %s"

BATTERY_LEVELS_SQL = """
SELECT battery_level AS label, count(*) AS count
FROM vehicles_current {where} GROUP BY battery_level
"""

RANGES_SQL = f"""
SELECT (floor(range_km / {RANGE_BUCKET_KM}) * {RANGE_BUCKET_KM})::int AS min_km,
       count(*) AS count
FROM vehicles_current {{where}}
GROUP BY min_km ORDER BY min_km
"""

STATUSES_SQL = """
SELECT CASE WHEN is_disabled THEN 'désactivé'
            WHEN is_reserved THEN 'réservé'
            ELSE 'disponible' END AS label,
       count(*) AS count
FROM vehicles_current {where} GROUP BY label
"""

TYPES_SQL = """
SELECT vehicle_type AS label, count(*) AS count
FROM vehicles_current {where} GROUP BY vehicle_type ORDER BY count DESC, label
"""

HISTORY_SQL = """
SELECT snapshot_at, vehicles_kept, available, critical, avg_battery_pct, avg_range_km
FROM collections WHERE snapshot_at >= %s AND snapshot_at <= %s
ORDER BY snapshot_at
"""

VEHICLE_HISTORY_CQL = (
    "SELECT snapshot_at, lat, lon, battery_pct, battery_level, range_km, is_available "
    "FROM {keyspace}.vehicle_history "
    "WHERE vehicle_id = ? AND snapshot_at >= ? AND snapshot_at <= ?"
)


def with_utc(moment: datetime | None) -> datetime | None:
    """Cassandra renvoie des dates sans fuseau, toujours en UTC : on le précise."""
    if moment is None or moment.tzinfo is not None:
        return moment
    return moment.replace(tzinfo=timezone.utc)


def round_or_none(value: float | None, decimals: int) -> float | None:
    """Cassandra stocke des ``float`` 32 bits (3.26 devient 3.2599999...) : on arrondit."""
    return None if value is None else round(value, decimals)


def counts_by_label(rows: list[dict[str, Any]], labels: tuple[str, ...]) -> list[dict[str, Any]]:
    """Comptes dans l'ordre des libellés, avec 0 pour ceux absents des données."""
    counts = {row["label"]: row["count"] for row in rows}
    return [{"label": label, "count": counts.get(label, 0)} for label in labels]


def range_buckets(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ajoute la borne haute de chaque tranche d'autonomie (et retire les nulles)."""
    return [
        {"min_km": row["min_km"], "max_km": row["min_km"] + RANGE_BUCKET_KM, "count": row["count"]}
        for row in rows
        if row["min_km"] is not None
    ]


class Repository:
    """Accès en lecture aux deux bases."""

    def __init__(
        self,
        postgres: PostgresConfig,
        cassandra: CassandraConfig,
        connect_pg: Callable[[PostgresConfig], Any] = connect_postgres,
        connect_cass: Callable[[CassandraConfig], Any] = connect_cassandra,
    ) -> None:
        self.postgres = postgres
        self.cassandra = cassandra
        self._connect_pg = connect_pg
        self._connect_cass = connect_cass
        self._session: Any = None
        self._history_query: Any = None
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> Repository:
        return cls(PostgresConfig.from_env(), CassandraConfig.from_env())

    # --- PostgreSQL ---------------------------------------------------------

    @contextmanager
    def _cursor(self) -> Iterator[Any]:
        conn = self._connect_pg(self.postgres)
        try:
            conn.read_only = True
            with conn.cursor(row_factory=dict_row) as cur:
                yield cur
        except psycopg.Error as exc:
            raise StorageError(f"Lecture PostgreSQL échouée : {exc}") from exc
        finally:
            conn.close()

    def _all(self, sql: str, params: list[Any] | tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())

    def _one(self, sql: str, params: list[Any] | tuple[Any, ...] = ()) -> dict[str, Any] | None:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def check_postgres(self) -> None:
        self._one("SELECT 1 AS ok")

    def kpis(self, filters: VehicleFilters) -> dict[str, Any]:
        where, params = filters.where()
        result = dict(self._one(KPIS_SQL.format(where=where), params) or {})
        last = self._one(LAST_COLLECTION_SQL)
        result["last_ingestion"] = last["snapshot_at"] if last else None
        result["weather"] = None
        if last and last["weather_observed_at"] is not None:
            result["weather"] = {
                "observed_at": last["weather_observed_at"],
                "temperature_c": last["temperature_c"],
                "humidity_pct": last["humidity_pct"],
                "precipitation_mm": last["precipitation_mm"],
                "wind_kmh": last["wind_kmh"],
            }
        return result

    def vehicles(
        self, filters: VehicleFilters, limit: int, offset: int
    ) -> tuple[int, list[dict[str, Any]]]:
        where, params = filters.where()
        total = self._one(COUNT_VEHICLES_SQL.format(where=where), params)
        rows = self._all(VEHICLES_SQL.format(where=where), [*params, limit, offset])
        return (total["total"] if total else 0), rows

    def vehicle(self, vehicle_id: str) -> dict[str, Any] | None:
        return self._one(VEHICLE_SQL, (vehicle_id,))

    def distributions(self, filters: VehicleFilters) -> dict[str, Any]:
        where, params = filters.where()
        return {
            "battery_levels": counts_by_label(
                self._all(BATTERY_LEVELS_SQL.format(where=where), params), BATTERY_LEVELS
            ),
            "range_km": range_buckets(self._all(RANGES_SQL.format(where=where), params)),
            "statuses": counts_by_label(
                self._all(STATUSES_SQL.format(where=where), params), STATUSES
            ),
            "vehicle_types": self._all(TYPES_SQL.format(where=where), params),
        }

    def history(self, since: datetime, until: datetime) -> list[dict[str, Any]]:
        return self._all(HISTORY_SQL, (since, until))

    # --- Cassandra ----------------------------------------------------------

    def _cassandra(self) -> tuple[Any, Any]:
        """Session et requête préparée, créées au premier appel (et après une panne)."""
        with self._lock:
            if self._session is None:
                session = self._connect_cass(self.cassandra)
                try:
                    session.row_factory = dict_factory
                    query = session.prepare(
                        VEHICLE_HISTORY_CQL.format(keyspace=self.cassandra.keyspace)
                    )
                    query.consistency_level = CONSISTENCY_LEVELS[self.cassandra.consistency]
                except Exception as exc:  # table absente, nœuds injoignables...
                    session.cluster.shutdown()
                    raise StorageError(f"Préparation Cassandra échouée : {exc}") from exc
                self._session, self._history_query = session, query
            return self._session, self._history_query

    def check_cassandra(self) -> None:
        session, _ = self._cassandra()
        try:
            session.execute("SELECT release_version FROM system.local")
        except Exception as exc:  # le pilote lève plusieurs types d'erreurs
            raise StorageError(f"Lecture Cassandra échouée : {exc}") from exc

    def vehicle_history(
        self, vehicle_id: str, since: datetime, until: datetime
    ) -> list[dict[str, Any]]:
        session, query = self._cassandra()
        try:
            rows = list(session.execute(query, (vehicle_id, since, until)))
        except Exception as exc:  # le pilote lève plusieurs types d'erreurs
            raise StorageError(f"Lecture Cassandra échouée : {exc}") from exc
        for row in rows:
            row["snapshot_at"] = with_utc(row["snapshot_at"])
            row["battery_pct"] = round_or_none(row["battery_pct"], 1)
            row["range_km"] = round_or_none(row["range_km"], 2)
        rows.reverse()  # du plus ancien au plus récent, comme /api/history
        return rows

    def close(self) -> None:
        with self._lock:
            if self._session is not None:
                self._session.cluster.shutdown()
                self._session = self._history_query = None
