# Backend – API FastAPI

| Fichier | Rôle |
|---|---|
| `app/main.py` | endpoints, validation des paramètres, gestion des erreurs (422, 404, 503) |
| `app/filters.py` | filtres traduits en SQL paramétré |
| `app/repository.py` | requêtes PostgreSQL (lecture seule) et Cassandra |
| `app/schemas.py` | format des réponses (visible dans Swagger) |
| `app/metrics.py` | métriques Prometheus sur `/metrics` (requêtes, latence, état des bases, dernière collecte) |
| `Dockerfile` | image `emilienmo/urban-mobility-backend` (API par défaut, collecte avec `python -m data_pipeline.run`) |
| `requirements.txt`, `requirements.lock` | dépendances, et leur version verrouillée avec empreintes (utilisée par l'image) |

Lancement local : `uvicorn backend.app.main:app` (variables `POSTGRES_*`, `CASSANDRA_*`, voir `.env.example`), documentation sur `/docs`.
`POSTGRES_CONNECT_TIMEOUT` (10 s par défaut) est réglé à 3 s dans k3s : PostgreSQL en panne donne un 503 rapide.

Endpoints et choix : [README principal, section 5](../README.md#5-api-fastapi).
