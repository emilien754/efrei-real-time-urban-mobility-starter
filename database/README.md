# Stockage des données

| Fichier | Contenu |
|---|---|
| `postgres/schema.sql` | `vehicles_current` (état courant de la flotte) et `collections` (un résumé par collecte) |
| `cassandra/schema.cql` | keyspace `urban_mobility` (RF = 3), tables `vehicle_snapshots` (partition par heure) et `vehicle_history` (partition par véhicule), TTL 7 jours |
| `cassandra/consistency-tests.sh` | les 5 scénarios de tests de cohérence (ONE / QUORUM / ALL) sur le cluster k3s |

Les schémas sont appliqués par la collecte (`IF NOT EXISTS`). Il n'y a pas de réplication entre les deux bases : le pipeline écrit dans PostgreSQL puis dans Cassandra.

Choix de modélisation : [README principal, section 4](../README.md#4-stockage--postgresql-et-cassandra) ; résultats des tests : [`docs/cassandra-tests.md`](../docs/cassandra-tests.md).
