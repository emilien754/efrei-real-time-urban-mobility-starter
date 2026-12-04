"""Tests du chargement en base (PostgreSQL et Cassandra simulés : aucune vraie base)."""
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import psycopg
import pytest
from cassandra import ConsistencyLevel

from data_pipeline import load as ld
from data_pipeline.run import CollectSummary
from data_pipeline.transform import COLUMNS, transform_vehicles

SNAPSHOT = datetime(2026, 12, 4, 10, 40, tzinfo=timezone.utc)


def vehicles_table():
    raw = [
        {"bike_id": "a", "lat": 48.85, "lon": 2.35, "current_fuel_percent": 0.9,
         "current_range_meters": 60000, "is_disabled": False, "is_reserved": False,
         "last_reported": 1796380800},
        {"bike_id": "b", "lat": 48.86, "lon": 2.36},  # batterie, autonomie et date absentes
    ]
    return transform_vehicles(raw, snapshot_at=SNAPSHOT).vehicles


def summary(weather=None, **overrides):
    values = dict(
        snapshot_at=SNAPSHOT, vehicles_received=3, vehicles_kept=2, available=2, disabled=0,
        reserved=0, critical=0, avg_battery_pct=90.0, avg_range_km=60.0,
        rejected={"id_manquant": 1}, weather=weather, duration_s=1.5,
    )
    values.update(overrides)
    return CollectSummary(**values)


# --- Fausse connexion PostgreSQL ----------------------------------------------

class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise psycopg.OperationalError("panne simulée")
        self.conn.executed.append((sql, params))

    def executemany(self, sql, rows):
        self.conn.executed.append((sql, list(rows)))


class FakeTransaction:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *exc):
        self.conn.committed = exc_type is None  # rollback si une erreur est survenue
        return False


class FakeConnection:
    def __init__(self, fail_on=None):
        self.fail_on = fail_on
        self.executed = []
        self.committed = None
        self.closed = False

    def transaction(self):
        return FakeTransaction(self)

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True


# --- Fausse session Cassandra -------------------------------------------------

class FakePrepared:
    consistency_level = None


class FakeCluster:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.shut = False
        self.connect_error = None

    def connect(self):
        if self.connect_error:
            raise self.connect_error
        return FakeSession(self)

    def shutdown(self):
        self.shut = True


class FakeSession:
    def __init__(self, cluster=None, fail_on=None):
        self.cluster = cluster
        self.fail_on = fail_on
        self.executed = []
        self.prepared_cql = None
        self.prepared = FakePrepared()

    def execute(self, statement):
        if self.fail_on and self.fail_on in statement:
            raise RuntimeError("nœud injoignable")
        self.executed.append(statement)

    def prepare(self, cql):
        self.prepared_cql = cql
        return self.prepared


def fake_concurrent(failures=0):
    calls = {}

    def execute_concurrent_with_args(session, statement, params, concurrency, raise_on_first_error):
        calls.update(statement=statement, params=list(params), concurrency=concurrency)
        return [(i >= failures, "ok" if i >= failures else "Unavailable") for i in range(len(params))]

    return execute_concurrent_with_args, calls


# --- Réglages -----------------------------------------------------------------

def test_postgres_config_from_env(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    monkeypatch.setenv("POSTGRES_PASSWORD", "secret")

    config = ld.PostgresConfig.from_env()

    assert (config.host, config.port, config.dbname, config.user) == (
        "postgres", 5433, "urban_mobility", "urban_mobility"
    )
    assert config.password == "secret"
    assert "secret" not in repr(config)  # le mot de passe n'apparaît pas dans les logs


def test_cassandra_config_from_env(monkeypatch):
    monkeypatch.setenv("CASSANDRA_HOSTS", "cassandra-0.cassandra, cassandra-1.cassandra")
    monkeypatch.setenv("CASSANDRA_CONSISTENCY", "all")
    monkeypatch.setenv("CASSANDRA_TTL_DAYS", "2")

    config = ld.CassandraConfig.from_env()

    assert config.hosts == ["cassandra-0.cassandra", "cassandra-1.cassandra"]
    assert config.consistency == "ALL"
    assert config.replication_factor == 3
    assert config.ttl_seconds == 2 * 86400


def test_cassandra_config_rejects_unknown_consistency():
    with pytest.raises(ValueError, match="cohérence inconnu"):
        ld.CassandraConfig(consistency="TWO")


def test_cassandra_config_rejects_dangerous_keyspace():
    with pytest.raises(ValueError, match="keyspace invalide"):
        ld.CassandraConfig(keyspace="ks; DROP KEYSPACE x")


# --- Conversion des lignes ----------------------------------------------------

@pytest.mark.parametrize(
    "value, expected",
    [(None, None), (pd.NaT, None), (float("nan"), None), (np.float64(1.5), 1.5),
     (np.bool_(True), True), (np.int64(3), 3), ("texte", "texte")],
)
def test_to_python(value, expected):
    assert ld.to_python(value) == expected


def test_to_python_timestamp():
    assert ld.to_python(pd.Timestamp(SNAPSHOT)) == SNAPSHOT


def test_vehicle_rows_use_python_types_and_none():
    rows = ld.vehicle_rows(vehicles_table())

    assert len(rows) == 2
    a, b = rows
    assert len(a) == len(COLUMNS)
    assert a[0] == "a" and a[4] == 90.0 and isinstance(a[9], bool)
    assert b[4] is None and b[6] is None and b[10] is None  # batterie, autonomie, date absentes
    assert all(not isinstance(v, (np.generic, pd.Timestamp)) for v in a + b)


def test_snapshot_hour_truncates_in_utc():
    paris = datetime.fromisoformat("2026-12-04T11:40:00+01:00")
    assert ld.snapshot_hour(paris) == datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)


# --- PostgreSQL ---------------------------------------------------------------

def test_load_postgres_writes_everything_in_one_transaction():
    conn = FakeConnection()
    weather = {"observed_at": SNAPSHOT, "temperature_c": 5.7, "humidity_pct": 93.0,
               "precipitation_mm": 0.0, "wind_kmh": 3.3}

    ld.load_postgres(conn, vehicles_table(), summary(weather=weather))

    assert conn.committed is True
    schema, collection, delete, insert = conn.executed
    assert "CREATE TABLE IF NOT EXISTS vehicles_current" in schema[0]
    assert "INSERT INTO collections" in collection[0]
    assert collection[1][0] == SNAPSHOT
    assert json.loads(collection[1][9]) == {"id_manquant": 1}
    assert collection[1][11] == 5.7
    assert delete[0] == ld.DELETE_VEHICLES
    assert "INSERT INTO vehicles_current" in insert[0]
    assert [row[0] for row in insert[1]] == ["a", "b"]


def test_collection_row_without_weather():
    row = ld.collection_row(summary(weather=None))
    assert row[10:15] == (None, None, None, None, None)


def test_load_postgres_error_rolls_back():
    conn = FakeConnection(fail_on="INSERT INTO collections")

    with pytest.raises(ld.StorageError, match="PostgreSQL"):
        ld.load_postgres(conn, vehicles_table(), summary())

    assert conn.committed is False  # rien n'est écrit


def test_connect_postgres_success(monkeypatch):
    received = {}
    monkeypatch.setattr(ld.psycopg, "connect", lambda **kw: received.update(kw) or "conn")

    assert ld.connect_postgres(ld.PostgresConfig(host="pg", password="pw")) == "conn"
    assert received["host"] == "pg" and received["password"] == "pw"


def test_connect_postgres_failure(monkeypatch):
    def fail(**kwargs):
        raise psycopg.OperationalError("connexion refusée")

    monkeypatch.setattr(ld.psycopg, "connect", fail)
    with pytest.raises(ld.StorageError, match="Connexion PostgreSQL impossible"):
        ld.connect_postgres(ld.PostgresConfig())


# --- Cassandra ----------------------------------------------------------------

def test_cassandra_statements_replace_settings():
    statements = ld.cassandra_statements(ld.CassandraConfig(keyspace="ks_test", ttl_days=7))

    assert len(statements) == 2
    keyspace, table = statements
    assert keyspace.startswith("CREATE KEYSPACE IF NOT EXISTS ks_test")
    assert "'replication_factor': 3" in keyspace
    assert "ks_test.vehicle_snapshots" in table
    assert "default_time_to_live = 604800" in table
    assert "PRIMARY KEY ((snapshot_hour), snapshot_at, vehicle_id)" in table
    assert "--" not in keyspace + table  # commentaires retirés


def test_load_cassandra_writes_rows_with_consistency(monkeypatch):
    concurrent, calls = fake_concurrent()
    monkeypatch.setattr(ld, "execute_concurrent_with_args", concurrent)
    session = FakeSession()

    written = ld.load_cassandra(session, ld.CassandraConfig(consistency="ONE"), vehicles_table())

    assert written == 2
    assert len(session.executed) == 2  # keyspace + table
    assert session.prepared.consistency_level == ConsistencyLevel.ONE
    assert session.prepared_cql.count("?") == len(COLUMNS) + 1
    first = calls["params"][0]
    assert first[0] == datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)  # snapshot_hour
    assert first[1] == "a"


def test_load_cassandra_reports_failed_rows(monkeypatch):
    concurrent, _ = fake_concurrent(failures=1)
    monkeypatch.setattr(ld, "execute_concurrent_with_args", concurrent)

    with pytest.raises(ld.StorageError, match="1/2 lignes en échec .cohérence ALL."):
        ld.load_cassandra(FakeSession(), ld.CassandraConfig(consistency="ALL"), vehicles_table())


def test_load_cassandra_driver_error(monkeypatch):
    with pytest.raises(ld.StorageError, match="Écriture Cassandra échouée"):
        ld.load_cassandra(FakeSession(fail_on="KEYSPACE"), ld.CassandraConfig(), vehicles_table())


def test_connect_cassandra_with_auth(monkeypatch):
    clusters = []
    monkeypatch.setattr(ld, "Cluster", lambda *a, **kw: clusters.append(FakeCluster(*a, **kw)) or clusters[-1])

    session = ld.connect_cassandra(ld.CassandraConfig(hosts=["c0", "c1"], username="u", password="p"))

    cluster = clusters[0]
    assert session.cluster is cluster
    assert cluster.args == (["c0", "c1"],)
    assert cluster.kwargs["auth_provider"].username == "u"


def test_connect_cassandra_without_auth_failure(monkeypatch):
    cluster = FakeCluster()
    cluster.connect_error = RuntimeError("NoHostAvailable")
    monkeypatch.setattr(ld, "Cluster", lambda *a, **kw: cluster)

    with pytest.raises(ld.StorageError, match="Connexion Cassandra impossible"):
        ld.connect_cassandra(ld.CassandraConfig())
    assert cluster.shut is True  # les connexions ouvertes sont fermées


# --- Storage (les deux bases) -------------------------------------------------

def test_storage_from_env(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "pg")
    monkeypatch.setenv("CASSANDRA_HOSTS", "c0")
    storage = ld.Storage.from_env()
    assert storage.postgres.host == "pg" and storage.cassandra.hosts == ["c0"]


def test_storage_save_postgres_then_cassandra(monkeypatch):
    conn = FakeConnection()
    cluster = FakeCluster()
    concurrent, _ = fake_concurrent()
    monkeypatch.setattr(ld, "connect_postgres", lambda config: conn)
    monkeypatch.setattr(ld, "connect_cassandra", lambda config: FakeSession(cluster))
    monkeypatch.setattr(ld, "execute_concurrent_with_args", concurrent)

    written = ld.Storage(ld.PostgresConfig(), ld.CassandraConfig()).save(vehicles_table(), summary())

    assert written == 2
    assert conn.committed is True and conn.closed is True
    assert cluster.shut is True


def test_storage_save_stops_if_postgres_fails(monkeypatch):
    conn = FakeConnection(fail_on="INSERT INTO collections")
    monkeypatch.setattr(ld, "connect_postgres", lambda config: conn)
    monkeypatch.setattr(ld, "connect_cassandra", lambda config: pytest.fail("Cassandra non appelée"))

    with pytest.raises(ld.StorageError):
        ld.Storage(ld.PostgresConfig(), ld.CassandraConfig()).save(vehicles_table(), summary())
    assert conn.closed is True
