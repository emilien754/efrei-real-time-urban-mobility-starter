# Pipeline de données (ETL)

| Fichier | Rôle |
|---|---|
| `extract.py` | appels Dott GBFS et Open-Meteo (clients de `starter/api`), 3 essais avec attente croissante |
| `transform.py` | nettoyage, conversions (batterie en %, autonomie en km), niveaux de batterie, disponibilité, rejets, météo |
| `load.py` | écriture PostgreSQL (une transaction) puis Cassandra (niveau de cohérence configurable) |
| `config.py` | réglages lus dans l'environnement (aucun mot de passe par défaut) |
| `run.py` | point d'entrée d'une collecte : `python -m data_pipeline.run` (`--sans-bases` pour ne rien enregistrer) |

Dans k3s, la collecte tourne dans le CronJob `collector` toutes les 10 minutes.
Règles de transformation : [README principal, section 3](../README.md#3-pipeline-de-données-etl).
