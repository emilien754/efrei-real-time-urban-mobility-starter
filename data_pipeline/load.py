"""Chargement des données transformées dans PostgreSQL et Cassandra.

- PostgreSQL : état courant (``vehicles_current``, remplacé à chaque collecte)
  et chiffres par collecte (``collections``), en une seule transaction.
- Cassandra : historique (``vehicle_snapshots``), avec un niveau de cohérence
  réglable (ONE, QUORUM, ALL) et une durée de vie (TTL) des lignes.

Les deux schémas sont appliqués au début de chaque chargement (instructions
idempotentes), ce qui évite une étape d'initialisation séparée.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import psycopg
from cassandra import ConsistencyLevel
from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import Cluster
from cassandra.concurrent import execute_concurrent_with_args

from data_pipeline.config import env_int, env_list, env_str
from data_pipeline.transform import COLUMNS

if TYPE_CHECKING:  # pragma: no cover
    from data_pipeline.run import CollectSummary

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "database"
POSTGRES_SCHEMA = SCHEMA_DIR / "postgres" / "schema.sql"
CASSANDRA_SCHEMA = SCHEMA_DIR / "cassandra" / "schema.cql"

CONSISTENCY_LEVELS = {
    "ONE": ConsistencyLevel.ONE,
    "QUORUM": ConsistencyLevel.QUORUM,
    "ALL": ConsistencyLevel.ALL,
}


class StorageError(RuntimeError):
    """Échec d'écriture dans une base de données."""


# --- Réglages -----------------------------------------------------------------

@dataclass
class PostgresConfig:
    host: str = "localhost"
    port: int = 5432
    dbname: str = "urban_mobility"
    user: str = "urban_mobility"
    password: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> PostgresConfig:
        return cls(
            host=env_str("POSTGRES_HOST", cls.host),
            port=env_int("POSTGRES_PORT", cls.port),
            dbname=env_str("POSTGRES_DB", cls.dbname),
            user=env_str("POSTGRES_USER", cls.user),
            password=env_str("POSTGRES_PASSWORD"),
        )


@dataclass
class CassandraConfig:
    hosts: list[str] = field(default_factory=lambda: ["localhost"])
    port: int = 9042
    keyspace: str = "urban_mobility"
    username: str = ""
    password: str = field(default="", repr=False)
    consistency: str = "QUORUM"
    replication_factor: int = 3
    ttl_days: int = 7

    def __post_init__(self) -> None:
        self.consistency = self.consistency.upper()
        if self.consistency not in CONSISTENCY_LEVELS:
            raise ValueError(
                f"Niveau de cohérence inconnu : {self.consistency} "
                f"(attendu : {', '.join(CONSISTENCY_LEVELS)})"
            )
        if not self.keyspace.replace("_", "").isalnum():
            raise ValueError(f"Nom de keyspace invalide : {self.keyspace!r}")

    @property
    def ttl_seconds(self) -> int:
        return self.ttl_days * 24 * 3600

    @classmethod
    def from_env(cls) -> CassandraConfig:
        return cls(
            hosts=env_list("CASSANDRA_HOSTS", ["localhost"]),
            port=env_int("CASSANDRA_PORT", 9042),
            keyspace=env_str("CASSANDRA_KEYSPACE", "urban_mobility"),
            username=env_str("CASSANDRA_USERNAME"),
            password=env_str("CASSANDRA_PASSWORD"),
            consistency=env_str("CASSANDRA_CONSISTENCY", "QUORUM"),
            replication_factor=env_int("CASSANDRA_REPLICATION_FACTOR", 3),
            ttl_days=env_int("CASSANDRA_TTL_DAYS", 7),
        )


# --- Conversion des lignes ----------------------------------------------------

def to_python(value: Any) -> Any:
    """Convertit une valeur Pandas/NumPy en type Python accepté par les pilotes."""
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    if hasattr(value, "item"):  # nombres et booléens NumPy
        value = value.item()
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def vehicle_rows(vehicles: pd.DataFrame) -> list[tuple[Any, ...]]:
    """Lignes du tableau des véhicules, dans l'ordre de ``COLUMNS``."""
    return [
        tuple(to_python(value) for value in row)
        for row in vehicles[COLUMNS].itertuples(index=False, name=None)
    ]


def snapshot_hour(moment: datetime) -> datetime:
    """Heure de collecte tronquée (clé de partition Cassandra), en UTC."""
    return moment.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


# --- PostgreSQL ---------------------------------------------------------------

INSERT_COLLECTION = """
INSERT INTO collections (
    snapshot_at, vehicles_received, vehicles_kept, available, disabled, reserved,
    critical, avg_battery_pct, avg_range_km, rejected, weather_observed_at,
    temperature_c, humidity_pct, precipitation_mm, wind_kmh, duration_s
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (snapshot_at) DO NOTHING
"""

DELETE_VEHICLES = "DELETE FROM vehicles_current"

INSERT_VEHICLE = f"""
INSERT INTO vehicles_current ({", ".join(COLUMNS)})
VALUES ({", ".join(["%s"] * len(COLUMNS))})
"""


def connect_postgres(config: PostgresConfig) -> psycopg.Connection:
    try:
        return psycopg.connect(
            host=config.host,
            port=config.port,
            dbname=config.dbname,
            user=config.user,
            password=config.password,
            connect_timeout=10,
        )
    except psycopg.Error as exc:
        raise StorageError(f"Connexion PostgreSQL impossible : {exc}") from exc


def collection_row(summary: CollectSummary) -> tuple[Any, ...]:
    weather = summary.weather or {}
    return (
        summary.snapshot_at,
        summary.vehicles_received,
        summary.vehicles_kept,
        summary.available,
        summary.disabled,
        summary.reserved,
        summary.critical,
        summary.avg_battery_pct,
        summary.avg_range_km,
        json.dumps(summary.rejected),
        weather.get("observed_at"),
        weather.get("temperature_c"),
        weather.get("humidity_pct"),
        weather.get("precipitation_mm"),
        weather.get("wind_kmh"),
        summary.duration_s,
    )


def load_postgres(conn: Any, vehicles: pd.DataFrame, summary: CollectSummary) -> None:
    """Écrit la collecte et remplace l'état courant, en une seule transaction.

    Si une instruction échoue, rien n'est écrit (retour en arrière automatique) :
    le dashboard continue de voir la collecte précédente, complète.
    """
    try:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(POSTGRES_SCHEMA.read_text(encoding="utf-8"))
            cur.execute(INSERT_COLLECTION, collection_row(summary))
            cur.execute(DELETE_VEHICLES)
            cur.executemany(INSERT_VEHICLE, vehicle_rows(vehicles))
    except psycopg.Error as exc:
        raise StorageError(f"Écriture PostgreSQL échouée : {exc}") from exc


# --- Cassandra ----------------------------------------------------------------

def cassandra_statements(config: CassandraConfig) -> list[str]:
    """Instructions du schéma CQL, avec les réglages remplacés."""
    lines = [
        line for line in CASSANDRA_SCHEMA.read_text(encoding="utf-8").splitlines()
        if not line.strip().startswith("--")
    ]
    text = "\n".join(lines).format(
        keyspace=config.keyspace,
        replication_factor=config.replication_factor,
        ttl_seconds=config.ttl_seconds,
    )
    return [statement.strip() for statement in text.split(";") if statement.strip()]


def connect_cassandra(config: CassandraConfig) -> Any:
    """Ouvre une session Cassandra (le cluster se ferme avec ``session.cluster.shutdown()``)."""
    auth = (
        PlainTextAuthProvider(username=config.username, password=config.password)
        if config.username
        else None
    )
    cluster = Cluster(config.hosts, port=config.port, auth_provider=auth, connect_timeout=10)
    try:
        return cluster.connect()
    except Exception as exc:  # le pilote lève plusieurs types d'erreurs de connexion
        cluster.shutdown()
        raise StorageError(f"Connexion Cassandra impossible : {exc}") from exc


def insert_snapshot_cql(keyspace: str) -> str:
    return (
        f"INSERT INTO {keyspace}.vehicle_snapshots "
        f"(snapshot_hour, {', '.join(COLUMNS)}) "
        f"VALUES ({', '.join(['?'] * (len(COLUMNS) + 1))})"
    )


def load_cassandra(
    session: Any,
    config: CassandraConfig,
    vehicles: pd.DataFrame,
    concurrency: int = 50,
) -> int:
    """Historise les véhicules dans Cassandra ; renvoie le nombre de lignes écrites."""
    try:
        for statement in cassandra_statements(config):
            session.execute(statement)
        insert = session.prepare(insert_snapshot_cql(config.keyspace))
        insert.consistency_level = CONSISTENCY_LEVELS[config.consistency]

        rows = vehicle_rows(vehicles)
        params = [
            (snapshot_hour(row[COLUMNS.index("snapshot_at")]), *row) for row in rows
        ]
        results = execute_concurrent_with_args(
            session, insert, params, concurrency=concurrency, raise_on_first_error=False
        )
    except Exception as exc:  # le pilote lève plusieurs types d'erreurs
        raise StorageError(f"Écriture Cassandra échouée : {exc}") from exc

    failures = [result for success, result in results if not success]
    if failures:
        raise StorageError(
            f"Écriture Cassandra : {len(failures)}/{len(params)} lignes en échec "
            f"(cohérence {config.consistency}) : {failures[0]}"
        )
    return len(params)


# --- Les deux bases -----------------------------------------------------------

@dataclass
class Storage:
    """Enregistre une collecte dans PostgreSQL puis dans Cassandra."""

    postgres: PostgresConfig
    cassandra: CassandraConfig

    @classmethod
    def from_env(cls) -> Storage:
        return cls(postgres=PostgresConfig.from_env(), cassandra=CassandraConfig.from_env())

    def save(self, vehicles: pd.DataFrame, summary: CollectSummary) -> int:
        """PostgreSQL d'abord (état courant pour le dashboard), puis l'historique."""
        conn = connect_postgres(self.postgres)
        try:
            load_postgres(conn, vehicles, summary)
        finally:
            conn.close()

        session = connect_cassandra(self.cassandra)
        try:
            return load_cassandra(session, self.cassandra, vehicles)
        finally:
            session.cluster.shutdown()
