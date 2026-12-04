-- Schéma Cassandra : historique des snapshots de véhicules.
-- Idempotent (IF NOT EXISTS) : appliqué au début de chaque collecte.
-- Les valeurs entre accolades sont remplacées par data_pipeline/load.py à partir
-- des variables d'environnement : {keyspace}, {replication_factor}, {ttl_seconds}.
-- Les instructions sont séparées par des points-virgules.

-- Keyspace répliqué : chaque ligne est copiée sur {replication_factor} nœuds (RF=3).
-- SimpleStrategy suffit pour un cluster de test à un seul datacenter.
CREATE KEYSPACE IF NOT EXISTS {keyspace}
    WITH replication = {{'class': 'SimpleStrategy', 'replication_factor': {replication_factor}}};

-- Une ligne = un véhicule à une collecte.
-- Clé de partition : l'heure de la collecte (snapshot_hour). Avec une collecte
-- toutes les 10 min et ~5 000 véhicules, une partition contient ~30 000 lignes
-- (quelques Mo) : assez petite pour Cassandra, et une requête « période » lit
-- une partition par heure.
-- Clés de tri : snapshot_at (récent d'abord) puis vehicle_id.
-- TTL par défaut : les lignes s'effacent seules après {ttl_seconds} secondes.
-- TimeWindowCompactionStrategy : adaptée aux données horodatées avec TTL
-- (des fichiers entiers expirent d'un coup).
CREATE TABLE IF NOT EXISTS {keyspace}.vehicle_snapshots (
    snapshot_hour timestamp,
    snapshot_at   timestamp,
    vehicle_id    text,
    vehicle_type  text,
    lat           double,
    lon           double,
    battery_pct   float,
    battery_level text,
    range_km      float,
    is_disabled   boolean,
    is_reserved   boolean,
    is_available  boolean,
    last_reported timestamp,
    PRIMARY KEY ((snapshot_hour), snapshot_at, vehicle_id)
) WITH CLUSTERING ORDER BY (snapshot_at DESC, vehicle_id ASC)
    AND default_time_to_live = {ttl_seconds}
    AND compaction = {{'class': 'TimeWindowCompactionStrategy',
                       'compaction_window_unit': 'DAYS',
                       'compaction_window_size': 1}};

-- Historique par véhicule (fiche d'un véhicule dans le dashboard).
-- En Cassandra, on crée une table par type de requête : chercher un véhicule
-- dans vehicle_snapshots obligerait à lire une partition entière (~30 000
-- lignes) par heure demandée. Ici, la clé de partition est le véhicule :
-- ~1 000 lignes par véhicule sur 7 jours (une par collecte), lues d'un coup.
-- Même TTL et même compaction que vehicle_snapshots.
CREATE TABLE IF NOT EXISTS {keyspace}.vehicle_history (
    vehicle_id    text,
    snapshot_at   timestamp,
    lat           double,
    lon           double,
    battery_pct   float,
    battery_level text,
    range_km      float,
    is_available  boolean,
    PRIMARY KEY ((vehicle_id), snapshot_at)
) WITH CLUSTERING ORDER BY (snapshot_at DESC)
    AND default_time_to_live = {ttl_seconds}
    AND compaction = {{'class': 'TimeWindowCompactionStrategy',
                       'compaction_window_unit': 'DAYS',
                       'compaction_window_size': 1}};
