"""Tests de la lecture en base (PostgreSQL et Cassandra simulés : aucune vraie base)."""
from datetime import datetime, timezone

import psycopg
import pytest
from cassandra import ConsistencyLevel

from backend.app import repository as rp
from backend.app.filters import VehicleFilters
from data_pipeline.load import CassandraConfig, PostgresConfig, StorageError

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


# --- Filtres ------------------------------------------------------------------

def test_filters_without_values():
    assert VehicleFilters().where() == ("", [])
    assert VehicleFilters().errors() == []


def test_filters_build_parameterized_sql():
    where, params = VehicleFilters(battery_max=20, available=True, vehicle_type="x' OR 1=1").where()
    assert where == "WHERE battery_pct < %s AND is_available = %s AND vehicle_type = %s"
    assert params == [20, True, "x' OR 1=1"]  # la valeur reste un paramètre, jamais du SQL


@pytest.mark.parametrize(
    "filters, expected",
    [
        (VehicleFilters(battery_min=20, battery_max=20), ["battery_min doit être inférieur à battery_max"]),
        (VehicleFilters(range_min=10, range_max=10), []),
        (VehicleFilters(range_min=11, range_max=10), ["range_min doit être inférieur ou égal à range_max"]),
    ],
)
def test_filters_errors(filters, expected):
    assert filters.errors() == expected


# --- Fausse connexion PostgreSQL ----------------------------------------------

class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        if self.conn.fail:
            raise psycopg.OperationalError("panne simulée")
        self.conn.executed.append((sql, list(params)))
        self.rows = self.conn.results.pop(0) if self.conn.results else []

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, results=None, fail=False):
        self.results = list(results or [])  # une liste de lignes par requête, dans l'ordre
        self.fail = fail
        self.executed = []
        self.read_only = False
        self.closed = 0

    def cursor(self, row_factory=None):
        return FakeCursor(self)

    def close(self):
        self.closed += 1


def make_repo(conn=None, session=None):
    return rp.Repository(
        PostgresConfig(),
        CassandraConfig(keyspace="ks", consistency="ONE"),
        connect_pg=lambda config: conn,
        connect_cass=lambda config: session,
    )


def test_check_postgres_read_only_and_closed():
    conn = FakeConnection(results=[[{"ok": 1}]])
    make_repo(conn).check_postgres()
    assert conn.read_only is True
    assert conn.closed == 1


def test_postgres_error_becomes_storage_error():
    conn = FakeConnection(fail=True)
    with pytest.raises(StorageError, match="Lecture PostgreSQL échouée"):
        make_repo(conn).check_postgres()
    assert conn.closed == 1


def test_kpis_with_weather_and_filters():
    kpis = {"total": 10, "available": 9, "avg_battery_pct": 50.0, "critical": 1,
            "disabled": 1, "reserved": 0, "avg_range_km": 30.0}
    last = {"snapshot_at": NOW, "weather_observed_at": NOW, "temperature_c": 8.2,
            "humidity_pct": 83, "precipitation_mm": 0, "wind_kmh": 4.8}
    conn = FakeConnection(results=[[kpis], [last]])

    result = make_repo(conn).kpis(VehicleFilters(battery_max=20))

    assert result["total"] == 10
    assert result["last_ingestion"] == NOW
    assert result["weather"]["temperature_c"] == 8.2
    sql, params = conn.executed[0]
    assert "WHERE battery_pct < %s" in sql and params == [20]


def test_kpis_without_collection_or_weather():
    conn = FakeConnection(results=[[{"total": 0}], []])
    result = make_repo(conn).kpis(VehicleFilters())
    assert result["last_ingestion"] is None and result["weather"] is None

    no_weather = {"snapshot_at": NOW, "weather_observed_at": None}
    conn = FakeConnection(results=[[{"total": 0}], [no_weather]])
    assert make_repo(conn).kpis(VehicleFilters())["weather"] is None


def test_vehicles_pagination_params():
    conn = FakeConnection(results=[[{"total": 42}], [{"vehicle_id": "a"}]])

    total, rows = make_repo(conn).vehicles(VehicleFilters(available=True), limit=10, offset=20)

    assert total == 42 and rows == [{"vehicle_id": "a"}]
    sql, params = conn.executed[1]
    assert "LIMIT %s OFFSET %s" in sql
    assert params == [True, 10, 20]


def test_vehicle_found_or_none():
    conn = FakeConnection(results=[[{"vehicle_id": "a"}], []])
    repo = make_repo(conn)
    assert repo.vehicle("a") == {"vehicle_id": "a"}
    assert repo.vehicle("b") is None
    assert conn.executed[0][1] == ["a"]


def test_distributions_fill_missing_labels():
    conn = FakeConnection(results=[
        [{"label": "critique", "count": 3}, {"label": "correct", "count": 7}],
        [{"min_km": 0, "count": 2}, {"min_km": 10, "count": 5}, {"min_km": None, "count": 1}],
        [{"label": "disponible", "count": 10}],
        [{"label": "dott_bicycle", "count": 6}, {"label": "dott_scooter", "count": 4}],
    ])

    result = make_repo(conn).distributions(VehicleFilters())

    assert result["battery_levels"] == [
        {"label": "critique", "count": 3}, {"label": "faible", "count": 0},
        {"label": "correct", "count": 7}, {"label": "inconnu", "count": 0},
    ]
    assert result["range_km"] == [
        {"min_km": 0, "max_km": 10, "count": 2}, {"min_km": 10, "max_km": 20, "count": 5},
    ]  # autonomie inconnue ignorée
    assert result["statuses"] == [
        {"label": "disponible", "count": 10}, {"label": "désactivé", "count": 0},
        {"label": "réservé", "count": 0},
    ]
    assert result["vehicle_types"][0] == {"label": "dott_bicycle", "count": 6}


def test_history_period_params():
    conn = FakeConnection(results=[[{"snapshot_at": NOW}]])
    since = datetime(2026, 12, 3, tzinfo=timezone.utc)
    assert make_repo(conn).history(since, NOW) == [{"snapshot_at": NOW}]
    assert conn.executed[0][1] == [since, NOW]


def test_from_env(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "pg")
    monkeypatch.setenv("CASSANDRA_HOSTS", "c0,c1")
    repo = rp.Repository.from_env()
    assert repo.postgres.host == "pg" and repo.cassandra.hosts == ["c0", "c1"]


# --- Fausse session Cassandra -------------------------------------------------

class FakePrepared:
    def __init__(self, cql):
        self.cql = cql
        self.consistency_level = None


class FakeCluster:
    def __init__(self):
        self.shut = 0

    def shutdown(self):
        self.shut += 1


class FakeSession:
    def __init__(self, rows=None, fail_prepare=False, fail_execute=False):
        self.cluster = FakeCluster()
        self.rows = rows or []
        self.fail_prepare = fail_prepare
        self.fail_execute = fail_execute
        self.row_factory = None
        self.prepared = []
        self.executed = []

    def prepare(self, cql):
        if self.fail_prepare:
            raise RuntimeError("table absente")
        self.prepared.append(FakePrepared(cql))
        return self.prepared[-1]

    def execute(self, query, params=None):
        if self.fail_execute:
            raise RuntimeError("Unavailable")
        self.executed.append((query, params))
        return [dict(row) for row in self.rows]


def test_vehicle_history_reads_cassandra_in_utc_oldest_first():
    older, newer = datetime(2026, 12, 4, 11, 0), datetime(2026, 12, 4, 11, 10)  # sans fuseau
    session = FakeSession(rows=[
        {"snapshot_at": newer, "battery_pct": 9.000000381, "range_km": 3.259999990463257},
        {"snapshot_at": older, "battery_pct": None, "range_km": None},
    ])
    repo = make_repo(session=session)
    since = datetime(2026, 12, 4, tzinfo=timezone.utc)

    rows = repo.vehicle_history("a", since, NOW)

    assert [row["snapshot_at"] for row in rows] == [
        older.replace(tzinfo=timezone.utc), newer.replace(tzinfo=timezone.utc)
    ]
    assert (rows[1]["battery_pct"], rows[1]["range_km"]) == (9.0, 3.26)  # float 32 bits arrondi
    assert rows[0]["range_km"] is None
    query = session.prepared[0]
    assert "FROM ks.vehicle_history" in query.cql
    assert query.consistency_level == ConsistencyLevel.ONE
    assert session.executed[0] == (query, ("a", since, NOW))
    assert session.row_factory is rp.dict_factory


def test_cassandra_session_is_reused_then_closed():
    session = FakeSession()
    repo = make_repo(session=session)
    repo.check_cassandra()
    repo.vehicle_history("a", NOW, NOW)
    assert len(session.prepared) == 1  # une seule préparation
    repo.close()
    repo.close()  # deuxième fermeture sans effet
    assert session.cluster.shut == 1


def test_cassandra_prepare_failure_closes_session():
    session = FakeSession(fail_prepare=True)
    with pytest.raises(StorageError, match="Préparation Cassandra échouée"):
        make_repo(session=session).check_cassandra()
    assert session.cluster.shut == 1


@pytest.mark.parametrize("call", ["check_cassandra", "vehicle_history"])
def test_cassandra_read_failure(call):
    repo = make_repo(session=FakeSession(fail_execute=True))
    args = ("a", NOW, NOW) if call == "vehicle_history" else ()
    with pytest.raises(StorageError, match="Lecture Cassandra échouée"):
        getattr(repo, call)(*args)


def test_with_utc_keeps_aware_and_none():
    assert rp.with_utc(None) is None
    assert rp.with_utc(NOW) is NOW
