# Real-Time Urban Mobility Intelligence

**EFREI – M2 DE2 – Intégration et déploiement continu – projet individuel (Emilien Morice)**

Plateforme de supervision de la flotte de vélos électriques **Dott** à Paris, enrichie par la météo
**Open-Meteo**. Toutes les 10 minutes, les données sont collectées, contrôlées, enregistrées dans
PostgreSQL (état courant) et Cassandra (historique, 3 nœuds), puis exposées par une API FastAPI et
un dashboard Streamlit. Chaque commit sur `dev` passe par une chaîne Jenkins complète : tests,
SonarQube, images Docker, Docker Hub, déploiement Kubernetes (k3s) avec retour arrière automatique.
L'ensemble est supervisé par Prometheus et Grafana.

| Élément | Adresse |
|---|---|
| Dashboard métier (Streamlit) | http://servemilien:30851 |
| Supervision (Grafana) | http://servemilien:30852 |
| Jenkins | http://servemilien:8090 |
| SonarQube Cloud | https://sonarcloud.io/project/overview?id=emilien754_efrei-real-time-urban-mobility-starter |
| Images Docker Hub | [`emilienmo/urban-mobility-backend`](https://hub.docker.com/r/emilienmo/urban-mobility-backend), [`emilienmo/urban-mobility-dashboard`](https://hub.docker.com/r/emilienmo/urban-mobility-dashboard) |

Le serveur `servemilien` n'est pas exposé à Internet (accès par réseau privé Tailscale) : les
**preuves d'exécution** (captures du dashboard, de Grafana, de Jenkins, de SonarQube Cloud et de
Docker Hub, journaux Jenkins, état du cluster) sont dans [`docs/preuves/`](docs/preuves/README.md).

![Dashboard métier](docs/preuves/captures/dashboard-critiques.png)

## Sommaire

1. [Architecture](#1-architecture)
2. [Choix techniques](#2-choix-techniques)
3. [Pipeline de données (ETL)](#3-pipeline-de-données-etl)
4. [Stockage : PostgreSQL et Cassandra](#4-stockage--postgresql-et-cassandra)
5. [API FastAPI](#5-api-fastapi)
6. [Dashboard Streamlit](#6-dashboard-streamlit)
7. [Tests et qualité](#7-tests-et-qualité)
8. [CI/CD : Jenkins, SonarQube, Docker Hub](#8-cicd--jenkins-sonarqube-docker-hub)
9. [Déploiement Kubernetes (k3s)](#9-déploiement-kubernetes-k3s)
10. [Supervision : Prometheus et Grafana](#10-supervision--prometheus-et-grafana)
11. [Installation](#11-installation)
12. [Structure du dépôt](#12-structure-du-dépôt)
13. [Sécurité](#13-sécurité)
14. [Limites connues](#14-limites-connues)

## 1. Architecture

```mermaid
flowchart LR
  subgraph Sources
    DOTT[Dott GBFS<br/>free_bike_status]
    METEO[Open-Meteo]
  end
  subgraph k3s["k3s – namespace urban-mobility"]
    COL[CronJob collector<br/>ETL toutes les 10 min]
    PG[(PostgreSQL 18<br/>état courant)]
    CAS[(Cassandra 5 × 3<br/>historique, RF=3)]
    API[API FastAPI<br/>/api/* + /metrics]
    DASH[Dashboard Streamlit<br/>NodePort 30851]
    PROM[Prometheus]
    GRAF[Grafana<br/>NodePort 30852]
    KSM[kube-state-metrics]
  end
  DOTT --> COL
  METEO --> COL
  COL -->|transaction| PG
  COL -->|QUORUM| CAS
  PG --> API
  CAS --> API
  API --> DASH
  API -. /metrics .-> PROM
  KSM -.-> PROM
  PROM --> GRAF

  GH[GitHub<br/>branche dev] -->|Poll SCM 5 min| JEN[Jenkins<br/>Podman, port 8090]
  JEN -->|analyse + Quality Gate| SONAR[SonarQube Cloud]
  JEN -->|push images| HUB[Docker Hub]
  JEN -->|kubectl set image| API
  JEN -. /prometheus .-> PROM
  HUB -->|pull| k3s
```

Flux d'une collecte : `extract` (Dott + météo, 3 essais) → `transform` (nettoyage, conversions,
rejets) → PostgreSQL (une transaction : résumé de la collecte + remplacement de l'état courant) →
Cassandra (chaque véhicule dans 2 tables d'historique). Il n'y a pas de réplication entre les deux
bases : c'est le pipeline qui alimente l'une puis l'autre.

## 2. Choix techniques

| Sujet | Choix | Raison |
|---|---|---|
| Kubernetes | **k3s** sur un serveur personnel (Debian 13, 8 Go) au lieu de Minikube | cluster réel, toujours allumé : la collecte tourne en continu et Jenkins déploie dessus directement |
| Dashboard | **Streamlit** + Plotly + PyDeck | même langage que le reste ; PyDeck (WebGL) reste fluide avec 5 000 points, contrairement à Folium |
| SonarQube | **SonarQube Cloud** (gratuit, dépôt public) | 0 Mo de RAM sur le serveur ; même Quality Gate ; rapport consultable en ligne |
| Jenkins | conteneur **Podman** sur le serveur, configuré en code (JCasC) | le serveur n'a pas Docker ; Jenkins démarre déjà configuré, sans clic |
| Déclenchement | **Poll SCM** toutes les 5 min | le serveur n'est pas joignable par GitHub (pas de webhook possible) |
| Cohérence Cassandra | **QUORUM** en lecture et écriture | R + W > RF (2 + 2 > 3) : cohérence forte, et une panne de nœud tolérée (voir `docs/cassandra-tests.md`) |
| Mémoire | Cassandra à 256 Mo de tas, limites sur tous les pods, collecte en CronJob | le projet complet tient en ~2,5 Go au lieu de 6 à 9 Go aux réglages par défaut |
| Images | une image backend partagée par l'API et la collecte | mêmes dépendances, une seule image à construire |

## 3. Pipeline de données (ETL)

Code dans `data_pipeline/`, lancé par `python -m data_pipeline.run` (code de sortie 1 si la
collecte échoue, ce qui marque le Job k3s en échec).

- **Extraction** (`extract.py`) : réutilise les clients du starter ; 3 essais avec attente
  croissante. Véhicules indisponibles → collecte en échec ; météo indisponible → la collecte
  continue sans météo.
- **Transformation** (`transform.py`, sans réseau ni base, donc entièrement testable) :
  - `current_fuel_percent` (0-1) × 100 → `battery_pct` ; `current_range_meters` / 1000 → `range_km` ;
  - niveaux de batterie : `critique` < 20 %, `faible` 20-40 %, `correct` ≥ 40 %, `inconnu` ;
  - **disponible = ni désactivé, ni réservé** (estimation, pas une garantie commerciale) ;
  - rejets comptés par motif : identifiant manquant, coordonnées hors de Paris, doublon (on garde
    la remontée la plus récente), format invalide ;
  - météo : bornes de validité par mesure, heure locale convertie en UTC.
- **Chargement** (`load.py`) : PostgreSQL dans une seule transaction (si elle échoue, le dashboard
  garde la collecte précédente, complète), puis Cassandra en écritures parallèles au niveau de
  cohérence configuré.

Constat sur la source : Dott ne publie pas ses véhicules désactivés ou réservés dans son flux GBFS ;
ces deux compteurs valent donc 0 et « disponibles » = total. C'est une limite de la source, pas du
pipeline.

## 4. Stockage : PostgreSQL et Cassandra

| | PostgreSQL (`database/postgres/schema.sql`) | Cassandra (`database/cassandra/schema.cql`) |
|---|---|---|
| Contenu | `vehicles_current` (état actuel, ~5 000 lignes) et `collections` (un résumé par collecte) | `vehicle_snapshots` et `vehicle_history` : chaque véhicule à chaque collecte |
| Volume | 144 résumés par jour | ~720 000 lignes par jour et par table, gardées 7 jours (TTL) |
| Sert à | KPI, carte, filtres, courbes d'évolution | état de la flotte à une heure donnée, historique d'un véhicule |

Modélisation Cassandra (une table par requête) :
- `vehicle_snapshots` : `PRIMARY KEY ((snapshot_hour), snapshot_at, vehicle_id)`. Une partition
  par heure (~30 000 lignes) ; par jour, elle serait trop grosse.
- `vehicle_history` : `PRIMARY KEY ((vehicle_id), snapshot_at)`. L'historique d'un véhicule sur
  7 jours se lit dans une seule partition.
- Keyspace en `SimpleStrategy`, **RF = 3** ; TTL de 7 jours ; compaction `TimeWindowCompactionStrategy`.

**Tests de réplication et de cohérence** (5 scénarios ONE / QUORUM / ALL, nœuds arrêtés, hinted
handoff, read repair) : script `database/cassandra/consistency-tests.sh`, résultats commentés dans
[`docs/cassandra-tests.md`](docs/cassandra-tests.md).

## 5. API FastAPI

Code dans `backend/app/`. Lecture seule ; documentation Swagger générée sur `/docs`.

| Endpoint | Source | Rôle |
|---|---|---|
| `GET /api/health` | les deux bases | 200 « ok », 200 « dégradé » (Cassandra en panne), 503 « erreur » (PostgreSQL en panne) |
| `GET /api/kpis` | PostgreSQL | indicateurs, dernière collecte, météo |
| `GET /api/vehicles`, `GET /api/vehicles/{id}` | PostgreSQL | carte, tableau (pagination), fiche d'un véhicule |
| `GET /api/vehicles/{id}/history` | Cassandra | historique d'un véhicule (24 h par défaut, 7 jours maximum) |
| `GET /api/stats/distributions` | PostgreSQL | répartitions : batterie, autonomie, statuts, types |
| `GET /api/history` | PostgreSQL | évolution par collecte (batterie moyenne, critiques, disponibles) |
| `GET /metrics` | — | métriques Prometheus (hors schéma OpenAPI) |

Filtres : `battery_min`, `battery_max` (`battery_max=20` = véhicules critiques), `range_min`,
`range_max`, `available`, `vehicle_type`, `battery_level`, traduits en SQL paramétré. Erreurs :
422 (paramètre invalide), 404 (véhicule inconnu), 503 (base injoignable, détail dans les logs).

## 6. Dashboard Streamlit

Code dans `frontend/`. Le dashboard ne lit **que l'API** (`API_URL`) : aucune donnée en dur.

- Bandeau : date de la dernière collecte et état de l'API.
- 8 indicateurs : véhicules, disponibles, batterie et autonomie moyennes, critiques, faibles,
  désactivés, réservés.
- Carte PyDeck colorée par niveau de batterie ; au clic, fiche du véhicule avec sa courbe de
  batterie sur 24 h (lue dans Cassandra).
- 7 graphiques Plotly (répartitions et évolutions) et un tableau trié par batterie.
- Filtres (dont « critiques uniquement »), actualisation automatique toutes les 60 s sans perdre
  les filtres.

## 7. Tests et qualité

- **255 tests** (`pytest`), **couverture 100 %** de `data_pipeline/`, `backend/` et `frontend/`.
  **Exclu de la mesure** (`.coveragerc`, `sonar.exclusions`) : `tests/` (les tests eux-mêmes),
  `starter/` (clients d'API fournis par le formateur, réutilisés sans modification par
  `extract.py`, dont le comportement est testé à travers lui), et les dossiers sans code
  applicatif (`docs/`, `data/`, `monitoring/`, environnement Python). Tout le code écrit pour le
  projet est donc mesuré ;
  aucun test n'appelle les vraies API ni les vraies bases (réponses et connexions simulées), ils
  tournent en ~20 s dans Jenkins. La page Streamlit entière est testée avec `AppTest`.
- **SonarQube Cloud**, Quality Gate « Sonar way » bloquant (`sonar.qualitygate.wait=true`) :
  couverture ≥ 80 %, duplication ≤ 3 %, notes A. Résultat : **Passed**, couverture 100 %,
  duplication 0 %, A partout.
- Problèmes relevés par Sonar et corrigés : dépendances non verrouillées (fichiers
  `requirements.lock` avec empreintes, installés en `--require-hashes`), `pip` autorisé à exécuter
  des scripts (`--only-binary`), `curl` sans HTTPS strict, nettoyage sauté après `yield`.

```bash
pip install -r requirements.txt
pytest --cov            # rapport de couverture : coverage.xml
```

## 8. CI/CD : Jenkins, SonarQube, Docker Hub

Le `Jenkinsfile` enchaîne, à chaque nouveau commit sur `dev` :

| Étape | Action | En cas d'échec |
|---|---|---|
| Checkout | récupère le commit, nomme le build `#N <commit>` | arrêt |
| Préparation | environnement Python 3.12 (`uv`), dépendances | arrêt |
| Tests | `pytest --cov`, rapport JUnit et `coverage.xml` | arrêt |
| Analyse SonarQube | envoi à SonarQube Cloud, **attente du Quality Gate** | arrêt : rien n'est construit ni publié |
| Build Docker | 2 images taguées `<commit>` et `dev` | arrêt |
| Publication Docker Hub | push des 4 tags | arrêt |
| Déploiement k3s | `kubectl set image` (API, dashboard, CronJob), `rollout status` | **retour automatique** à la version précédente (`rollout undo`) |
| Vérification | pods, `/api/health`, santé du dashboard, image en service = ce commit | build en échec |

- Images versionnées par **l'identifiant du commit** (et `dev` pour la dernière version) ; le
  déploiement utilise toujours le tag du commit, ce qui permet de revenir à une version précise.
- Jenkins (`jenkins/`) : image Jenkins LTS avec `podman-remote`, `kubectl` et `uv` ; plugins et
  configuration en code (`plugins.txt`, `casc.yaml`), job créé automatiquement (Poll SCM sur `dev`).
- **Identifiants Jenkins** (créés par `casc.yaml` à partir de `jenkins/.env`, fichier local en 600,
  jamais commité ; valeurs masquées `****` dans les journaux) :

  | ID | Contenu | Utilisé par |
  |---|---|---|
  | `sonar-token` | jeton SonarQube Cloud | Analyse SonarQube |
  | `dockerhub` | utilisateur `emilienmo` + jeton d'accès Docker Hub (lecture/écriture) | Publication Docker Hub |
  | `kubeconfig` | accès k3s du compte `jenkins-deployer` (namespace `urban-mobility` seulement) | Déploiement, Vérification |

  Plus le mot de passe du compte `admin` de Jenkins (`JENKINS_ADMIN_PASSWORD`).
- Preuves ([`docs/preuves/`](docs/preuves/README.md)) : build #3 bloqué par le Quality Gate
  (étapes suivantes sautées), builds verts de bout en bout, images sur Docker Hub, pods à l'image
  du commit.

## 9. Déploiement Kubernetes (k3s)

Manifests dans `k8s/` (namespace `urban-mobility`) :

| Fichier | Contenu |
|---|---|
| `postgres.yaml` | StatefulSet PostgreSQL 18, disque de 1 Go, Service `postgres` |
| `cassandra.yaml` | StatefulSet de 3 nœuds Cassandra 5.0 (démarrage un par un), disque de 2 Go chacun, Service headless |
| `config.yaml` | ConfigMap : adresses des bases, niveau de cohérence, TTL, `API_URL` (aucun secret) |
| `collector.yaml` | CronJob toutes les 10 min, jamais deux collectes en même temps |
| `api.yaml` | Deployment + Service interne `api:8000` |
| `dashboard.yaml` | Deployment + Service NodePort 30851 |
| `monitoring/` | Prometheus, Grafana, kube-state-metrics, alertes |

- **Sondes** : API et dashboard ont des sondes de disponibilité et de vie. La sonde de l'API ne
  teste pas les bases : une base en panne ne doit ni faire redémarrer l'API, ni la retirer du
  Service (elle répond alors un 503 explicite, voir `docs/supervision-tests.md`).
- **Ressources** : demandes et limites de mémoire sur chaque pod (Cassandra 512-768 Mo, API
  96-256 Mo, dashboard 192-512 Mo…).
- **Mises à jour sans coupure** (`maxUnavailable: 0`) et 5 versions gardées pour le retour arrière :
  `kubectl -n urban-mobility rollout undo deploy/api`.

## 10. Supervision : Prometheus et Grafana

Fichiers dans `k8s/monitoring/`, métriques de l'API dans `backend/app/metrics.py`.

**Dashboard métier ou supervision technique ?** Le dashboard Streamlit (port 30851) est destiné à
l'exploitant de la flotte : il répond à « où sont les vélos, lesquels sont à recharger ? » à partir
des données collectées. La supervision Grafana (port 30852) est destinée à l'équipe technique : elle
répond à « la plateforme fonctionne-t-elle ? » (services joignables, erreurs, latence, fraîcheur des
données, pods, ressources, pipeline CI/CD). Si l'API tombe, le dashboard métier devient vide alors
que Grafana montre la panne et sa cause.

- **Prometheus** relève toutes les 30 s :
  - l'API (`/metrics`) : requêtes, latence, codes HTTP, PostgreSQL et Cassandra joignables,
    véhicules, date de la dernière collecte ;
  - kube-state-metrics : pods prêts, redémarrages, réplicas (dont les 3 nœuds Cassandra), CronJob ;
  - le kubelet (cAdvisor) : **CPU et mémoire réellement utilisés** par chaque conteneur, comparés à
    leur limite ;
  - Jenkins (plugin `prometheus`) : résultat et durée des builds.

  Données gardées 7 jours.
- **Grafana** (http://servemilien:30852, compte `admin`, mot de passe dans le Secret `grafana`) :
  tableau de bord « Urban Mobility – Supervision », fourni en code, ouvert par défaut. Lecture, de
  haut en bas : tuiles d'état (vert = OK), trafic/latence/erreurs de l'API, fraîcheur des données
  et builds, services k3s (réplicas, pods, redémarrages), ressources (mémoire/limite, CPU), alertes
  actives. Capture : [`docs/preuves/captures/grafana.png`](docs/preuves/captures/grafana.png).
- **15 alertes** : API, PostgreSQL ou Cassandra injoignables, taux d'erreurs > 5 %, latence p95
  > 1 s, collecte en retard ou en échec, nœud Cassandra manquant, pod non prêt ou qui redémarre en
  boucle, mémoire > 90 % de la limite, conteneur tué par manque de mémoire, build Jenkins en échec,
  Jenkins injoignable, cible de supervision absente. Elles sont visibles dans Grafana et sur la
  page `/alerts` de Prometheus (`kubectl -n urban-mobility port-forward sts/prometheus 9090`).
- **Tests de panne** (PostgreSQL arrêté, collecte suspendue, nœud Cassandra supprimé) : les
  alertes se déclenchent ; trois défauts trouvés ainsi ont été corrigés. Détail :
  [`docs/supervision-tests.md`](docs/supervision-tests.md).

## 11. Installation

Prérequis : un cluster Kubernetes avec la classe de stockage `local-path` (k3s), `kubectl`,
Python 3.12 pour les tests.

```bash
# 1. Tests en local
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pytest --cov

# 2. Secrets (créés à la main, jamais dans le dépôt)
kubectl apply -f k8s/00-namespace.yaml
kubectl -n urban-mobility create secret generic postgres \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)"
kubectl -n urban-mobility create secret generic grafana \
  --from-literal=admin-password="$(openssl rand -base64 24)"

# 3. Application, bases et supervision
kubectl apply -k k8s/
kubectl -n urban-mobility get pods          # Cassandra démarre en ~5 min (nœud par nœud)

# 4. Première collecte sans attendre le CronJob
kubectl -n urban-mobility create job collecte-1 --from=cronjob/collector
```

Jenkins : copier `jenkins/.env.example` en `jenkins/.env` (droits 600) et le remplir, générer
l'accès k3s (`jenkins/make-kubeconfig.sh`), puis lancer le conteneur décrit dans
`jenkins/podman-compose.yml`.

### Lancer les images publiées sur une autre machine

Les images ne contiennent aucun secret ni adresse en dur : tout passe par les variables
d'environnement ci-dessous. Sur n'importe quelle machine avec Docker (ou Podman) :

```bash
docker pull emilienmo/urban-mobility-backend:dev
docker pull emilienmo/urban-mobility-dashboard:dev

# API (sans base joignable, /api/health répond 503 « erreur » : l'image démarre bien)
docker run -d --name um-api -p 8000:8000 \
  -e POSTGRES_HOST=<hôte> -e POSTGRES_PASSWORD=<mot de passe> -e CASSANDRA_HOSTS=<hôte> \
  emilienmo/urban-mobility-backend:dev
curl http://localhost:8000/api/health

# Dashboard, branché sur cette API
docker run -d --name um-dashboard -p 8501:8501 -e API_URL=http://<hôte de l'API>:8000 \
  emilienmo/urban-mobility-dashboard:dev
```

Les tags `<commit>` (par exemple `fda858f`) désignent une version précise ; `dev` est la dernière
version validée par le pipeline. Les deux images tournent sous un utilisateur non root (UID 10001).

### Variables d'environnement

Modèle : `.env.example`. Dans k3s, les valeurs viennent de la ConfigMap `k8s/config.yaml`, et les
mots de passe du Secret `postgres`.

| Variable | Défaut | Utilisée par | Rôle |
|---|---|---|---|
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER` | `localhost`, `5432`, `urban_mobility`, `urban_mobility` | collecte, API | connexion PostgreSQL |
| `POSTGRES_PASSWORD` | aucun (obligatoire) | collecte, API | mot de passe (Secret) |
| `POSTGRES_CONNECT_TIMEOUT` | `10` (3 pour l'API dans k3s) | collecte, API | délai de connexion en secondes |
| `CASSANDRA_HOSTS`, `CASSANDRA_PORT` | `localhost`, `9042` | collecte, API | nœuds Cassandra (séparés par des virgules) |
| `CASSANDRA_KEYSPACE`, `CASSANDRA_LOCAL_DC` | `urban_mobility`, `datacenter1` | collecte, API | keyspace, datacenter local |
| `CASSANDRA_USERNAME`, `CASSANDRA_PASSWORD` | vides | collecte, API | si l'authentification Cassandra est activée |
| `CASSANDRA_CONSISTENCY` | `QUORUM` | collecte, API | niveau de cohérence (ONE, QUORUM, ALL) |
| `CASSANDRA_REPLICATION_FACTOR`, `CASSANDRA_TTL_DAYS` | `3`, `7` | collecte | RF du keyspace, durée de l'historique |
| `WEATHER_LATITUDE`, `WEATHER_LONGITUDE` | Paris | collecte | position de la météo |
| `LOG_LEVEL` | `INFO` | collecte | niveau des journaux |
| `API_URL`, `API_TIMEOUT` | `http://localhost:8000`, `10` | dashboard | adresse de l'API, délai en secondes |

## 12. Structure du dépôt

```text
data_pipeline/   ETL : extract, transform, load, run (point d'entrée de la collecte)
backend/         API FastAPI (app/) et son Dockerfile
frontend/        dashboard Streamlit et son Dockerfile
database/        schémas PostgreSQL et Cassandra, script des tests de cohérence
k8s/             manifests Kubernetes (kustomize) ; monitoring/ = Prometheus, Grafana, alertes
jenkins/         image et configuration en code de Jenkins
tests/           255 tests pytest
docs/            tests Cassandra, tests de supervision, preuves d'exécution (preuves/)
starter/         clients d'API fournis par le starter kit
Jenkinsfile, sonar-project.properties, .coveragerc, requirements.txt
```

## 13. Sécurité

- Aucun secret dans le dépôt ni dans les images : mots de passe en Secrets Kubernetes créés à la
  main, secrets Jenkins dans un `.env` local (600) ; `.env.example` ne contient que des exemples.
- Conteneurs non root, dépendances verrouillées avec empreintes.
- Jenkins tourne sans droits root et utilise un Podman sans root ; son compte k3s ne peut que
  changer l'image des déploiements et lire les pods (ni Secrets, ni bases, ni autres namespaces).
- Grafana : inscriptions et accès anonyme désactivés ; Prometheus sans jeton k3s ;
  kube-state-metrics en lecture seule sur le namespace.

## 14. Limites connues

- Un seul serveur : les 3 nœuds Cassandra protègent contre la perte d'un nœud (pod), pas contre la
  panne de la machine.
- PostgreSQL et l'API ont une seule réplique (pas de haute disponibilité) ; Cassandra est sans
  authentification (joignable seulement depuis le cluster).
- Jenkins n'est pas joignable depuis Internet : déclenchement par Poll SCM (jusqu'à 5 min de délai)
  au lieu d'un webhook.
- Quality Gate du plan gratuit de SonarQube Cloud : il porte sur le nouveau code (la couverture
  globale est de toute façon à 100 %).
- Les alertes sont visibles dans Grafana et Prometheus, sans envoi de notifications (pas
  d'Alertmanager).
- Pas de métriques internes à Cassandra (JMX) : un nœud injoignable se voit par les réplicas prêts
  du StatefulSet, la métrique `urban_mobility_cassandra_up` de l'API et la mémoire de chaque pod.
