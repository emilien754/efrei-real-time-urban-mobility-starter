-- Schéma PostgreSQL : état courant de la flotte et chiffres par collecte.
-- Idempotent (IF NOT EXISTS) : appliqué au début de chaque collecte.
-- Toutes les dates sont en UTC (TIMESTAMPTZ).

-- Une ligne par collecte : indicateurs agrégés et météo.
-- Sert aux courbes (batterie moyenne, véhicules critiques dans le temps).
CREATE TABLE IF NOT EXISTS collections (
    snapshot_at         TIMESTAMPTZ PRIMARY KEY,
    vehicles_received   INTEGER      NOT NULL,
    vehicles_kept       INTEGER      NOT NULL,
    available           INTEGER      NOT NULL,
    disabled            INTEGER      NOT NULL,
    reserved            INTEGER      NOT NULL,
    critical            INTEGER      NOT NULL,
    avg_battery_pct     NUMERIC(4,1),
    avg_range_km        NUMERIC(7,2),
    rejected            JSONB        NOT NULL DEFAULT '{}',
    weather_observed_at TIMESTAMPTZ,
    temperature_c       NUMERIC(4,1),
    humidity_pct        NUMERIC(4,1),
    precipitation_mm    NUMERIC(5,1),
    wind_kmh            NUMERIC(5,1),
    duration_s          NUMERIC(7,2) NOT NULL
);

-- Une ligne par véhicule présent dans la dernière collecte.
-- Remplacée en entier à chaque collecte : c'est ce que lisent la carte et les KPI.
CREATE TABLE IF NOT EXISTS vehicles_current (
    vehicle_id    TEXT             PRIMARY KEY,
    vehicle_type  TEXT             NOT NULL,
    lat           DOUBLE PRECISION NOT NULL,
    lon           DOUBLE PRECISION NOT NULL,
    battery_pct   NUMERIC(4,1),
    battery_level TEXT             NOT NULL
        CHECK (battery_level IN ('critique', 'faible', 'correct', 'inconnu')),
    range_km      NUMERIC(7,2),
    is_disabled   BOOLEAN          NOT NULL,
    is_reserved   BOOLEAN          NOT NULL,
    is_available  BOOLEAN          NOT NULL,
    last_reported TIMESTAMPTZ,
    snapshot_at   TIMESTAMPTZ      NOT NULL
);

-- Filtres fréquents du dashboard : seuil de batterie, catégorie, disponibilité.
CREATE INDEX IF NOT EXISTS vehicles_current_battery_idx ON vehicles_current (battery_pct);
CREATE INDEX IF NOT EXISTS vehicles_current_level_idx ON vehicles_current (battery_level);
CREATE INDEX IF NOT EXISTS vehicles_current_available_idx ON vehicles_current (is_available);
