# Tests de la supervision (Prometheus, Grafana, alertes)

But : montrer que les panneaux Grafana et les alertes Prometheus réagissent à de vraies pannes,
provoquées volontairement dans k3s. Heures en heure de Paris.

Suivi pendant les tests : requêtes à l'API Prometheus (`/api/v1/query`, `/api/v1/alerts`) toutes les
30 s, et tableau de bord Grafana « Urban Mobility – Supervision » (http://servemilien:30852).

Une alerte passe d'abord **pending** (condition vraie), puis **firing** si la condition dure plus
que le délai `for` de la règle (`k8s/monitoring/prometheus/alerts.yaml`).

## Test 1 — Panne de PostgreSQL (04/12 puis 05/12/2026)

**Action :** `kubectl -n urban-mobility scale sts postgres --replicas=0`, avec un trafic continu
sur l'API (2 requêtes/s sur `/api/kpis`, envoyées depuis le pod du dashboard).

### Premier essai (04/12) : un défaut de conception trouvé

| Heure | Observation |
|---|---|
| 21:23:58 | PostgreSQL arrêté |
| 21:24:40 | `up{job="api"} = 0` : l'API disparaît de Prometheus, `postgres_up` n'existe plus |
| 21:26:06 | `ApiIndisponible` firing — mais **pas** `PostgresIndisponible` |
| 21:26:12 | PostgreSQL relancé, tout revient au vert vers 21:27 |

Trafic reçu par le client : 810 × 200, 5 × 503, 36 refus de connexion, 7 délais dépassés.

**Cause :** la sonde de disponibilité (`readinessProbe`) de l'API interrogeait `/api/health`, qui
renvoie 503 sans PostgreSQL. k3s retirait donc l'API du Service : Prometheus ne pouvait plus lire
`/metrics` et le dashboard recevait des refus de connexion au lieu d'un 503 explicite. La vraie
cause (PostgreSQL) était masquée par « API en panne ».

**Correctif 1 (`k8s/api.yaml`) :** la sonde de disponibilité vérifie seulement que le serveur
accepte les connexions (`tcpSocket`). Avec une seule réplique, retirer l'API du Service n'apporte
rien. L'état des bases reste lisible sur `/api/health`.

**Deuxième essai, même soir :** l'API restait dans le Service (0 refus de connexion), mais
`/metrics` mettait 10,1 s à répondre : la connexion PostgreSQL attendait 10 s
(`connect_timeout=10`), plus que le délai de relevé de Prometheus (10 s). Prometheus voyait
encore l'API en panne.

**Correctif 2 (commit `224bd0b`) :** délai de connexion réglable (`POSTGRES_CONNECT_TIMEOUT`,
10 s par défaut pour la collecte, **3 s pour l'API**) : PostgreSQL en panne donne un 503 rapide.

### Essai final (05/12), avec les deux correctifs

| Heure | Observation |
|---|---|
| 16:39:48 | PostgreSQL arrêté |
| 16:40:25 | `up{job="api"} = 1` (l'API reste relevée), `urban_mobility_postgres_up = 0` ; `PostgresIndisponible` pending |
| 16:40:57 | 100 % des requêtes en 503 ; `TauxErreursEleve` et `LatenceElevee` pending |
| 16:41:28 | `PostgresIndisponible` **firing** : l'alerte désigne la vraie cause |
| 16:46:10 | `TauxErreursEleve` **firing** (plus de 5 % de 5xx pendant 5 min) |
| 16:46:17 | PostgreSQL relancé |
| 16:47:24 | `postgres_up = 1`, le taux d'erreurs redescend (15 %, puis 0 % à 16:48) |

Trafic reçu par le client : 466 × 200 et **118 × 503**, aucun refus de connexion ni délai dépassé.
Le dashboard affiche donc un message d'erreur clair pendant la panne, au lieu de rester bloqué.

`LatenceElevee` est resté pending sans se déclencher : chaque 503 prenait 3 s (délai de connexion),
mais la condition doit durer 10 min.

**Effet de bord découvert :** la collecte de 16:40 a échoué (PostgreSQL arrêté). À 16:50, pendant
les 15 s où la collecte suivante tournait, `CollecteEnEchec` s'est déclenchée alors qu'il n'y avait
eu qu'un seul échec. **Correctif 3 (`alerts.yaml`) :** `for: 5m` sur cette règle ; l'alerte
n'apparaît que si la collecte suivante échoue aussi (deux échecs de suite, comme prévu).

## Test 2 — Collecte arrêtée (04/12 au 05/12/2026)

**Action :** `kubectl -n urban-mobility patch cronjob collector -p '{"spec":{"suspend":true}}'`

| Heure | Observation |
|---|---|
| 04/12 21:20 | dernière collecte réussie |
| 04/12 21:22 | CronJob suspendu ; le panneau « Âge de la dernière collecte » monte |
| 04/12 21:51 | `CollecteEnRetard` **firing** (seuil : 30 min sans collecte) |
| 05/12 16:19 | CronJob réactivé, collecte de rattrapage lancée (`kubectl create job --from=cronjob/collector`) |
| 05/12 16:20 | collecte réussie ; l'alerte retombe |

La règle `CollecteEnEchec` (collectes qui échouent) ne se déclenche pas ici : un CronJob suspendu
ne lance aucune exécution, il n'y a donc pas d'échec, seulement du retard. Les deux règles sont
complémentaires.

## Test 3 — Perte d'un nœud Cassandra (04/12/2026)

**Action :** `kubectl -n urban-mobility delete pod cassandra-2`

| Heure | Observation |
|---|---|
| 21:22:24 | pod `cassandra-2` supprimé |
| 21:23:14 | « Nœuds Cassandra prêts » = 2 (orange) |
| 21:23:36 | `CassandraNoeudManquant` et `PodNonPret` **pending** |
| ~21:23:40 | pod recréé par le StatefulSet et prêt : 3/3, les alertes retombent avant leur délai (2 min / 5 min) |

`urban_mobility_cassandra_up` est resté à 1 pendant tout le test : avec 2 nœuds sur 3, QUORUM
(R + W > RF) fonctionne, l'application n'a rien vu. C'est le comportement attendu
(voir [cassandra-tests.md](cassandra-tests.md)).

## Bilan

| Alerte | Testée | Résultat |
|---|---|---|
| `ApiIndisponible` | test 1, 1er essai | firing |
| `PostgresIndisponible` | test 1, essai final | firing |
| `TauxErreursEleve` | test 1, essai final | firing |
| `LatenceElevee` | test 1 | pending (requêtes ralenties par le délai de connexion) |
| `CollecteEnRetard` | test 2 | firing |
| `CollecteEnEchec` | test 1 (collecte de 16:40 ratée) | firing à tort pendant 15 s, corrigé par `for: 5m` |
| `CassandraNoeudManquant`, `PodNonPret` | test 3 | pending puis résolues (pod recréé en ~70 s) |
| `JenkinsInjoignable` | installation du plugin (04/12) | firing tant que `/prometheus/` répondait 403, résolue ensuite |
