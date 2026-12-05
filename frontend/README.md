# Dashboard – Streamlit

Option Python retenue : Streamlit, Pandas, Plotly et PyDeck. Le dashboard ne lit que l'API (`API_URL`).

| Fichier | Rôle |
|---|---|
| `app.py` | la page : filtres, indicateurs, carte, fiche d'un véhicule, graphiques, tableau |
| `api_client.py` | appels à l'API, erreurs converties en messages lisibles |
| `charts.py` | graphiques Plotly, carte PyDeck, couleurs et formats |
| `Dockerfile` | image `emilienmo/urban-mobility-dashboard` |
| `requirements-python.txt`, `requirements.lock` | dépendances, et leur version verrouillée avec empreintes |

Lancement local : `API_URL=http://localhost:8000 PYTHONPATH=. streamlit run frontend/app.py`.

Fonctionnalités : [README principal, section 6](../README.md#6-dashboard-streamlit).
