# Tests de réplication et de cohérence Cassandra

Ce document présente les 5 scénarios de panne exigés par le cahier des charges (section 5.8). Ils ont été **réellement exécutés** le 04/12/2026 sur le cluster k3s du projet.

- Script : [`database/cassandra/consistency-tests.sh`](../database/cassandra/consistency-tests.sh)
- Sortie brute complète : [`cassandra-tests-output.txt`](cassandra-tests-output.txt)

## Contexte

| Élément | Valeur |
|---|---|
| Cluster | Cassandra 5.0, StatefulSet de 3 nœuds (`cassandra-0`, `-1`, `-2`), namespace `urban-mobility` |
| Keyspace de test | `consistency_test`, `SimpleStrategy`, **RF = 3** (même réplication que le keyspace de l'application) |
| Table de test | `kv (id text PRIMARY KEY, value text)` : les données de l'application ne sont pas touchées |
| Panne simulée | `kubectl scale statefulset cassandra --replicas=2` arrête `cassandra-2` ; `--replicas=1` arrête aussi `cassandra-1`. En remontant à 3, chaque nœud revient avec son disque (PVC) et ses données. |
| Client | `cqlsh` lancé dans un pod ; ce pod sert de **coordinateur** (il reçoit la requête et contacte les réplicas) |

Lancement (environ 8 minutes) :

```bash
bash database/cassandra/consistency-tests.sh | tee docs/cassandra-tests-output.txt
```

### Rappel : combien de réplicas doivent répondre ?

Avec RF = 3, chaque ligne est écrite sur les 3 nœuds. Le niveau de cohérence fixe le nombre de réplicas qui doivent **confirmer** l'opération avant que le client reçoive une réponse :

| Niveau | Réplicas requis (RF = 3) | Pannes tolérées |
|---|---|---|
| `ONE` | 1 | 2 |
| `QUORUM` | 2 (majorité : ⌊3/2⌋ + 1) | 1 |
| `ALL` | 3 | 0 |

Avant d'envoyer la requête, le coordinateur vérifie combien de réplicas sont vivants. S'il en manque, il refuse tout de suite avec `Unavailable` : rien n'est écrit à moitié.

## Résultats

| # | Situation | ONE | QUORUM | ALL |
|---|---|---|---|---|
| 1 | 3 nœuds en ligne | ✅ écriture + lecture | ✅ écriture + lecture | ✅ écriture + lecture |
| 2 | `cassandra-2` arrêté (2/3) | ✅ | ✅ | ❌ `required_replicas: 3, alive_replicas: 2` |
| 3 | `cassandra-2` revenu | ✅ hints livrés, données à jour | ✅ | ✅ |
| 4 | `cassandra-1` et `-2` arrêtés (1/3) | ✅ | ❌ `required_replicas: 2, alive_replicas: 1` | ❌ `required_replicas: 3, alive_replicas: 1` |
| 5 | Écriture en ONE manquée par un nœud | ⚠️ **18/20 lectures périmées** | ✅ 10/10 à jour | ✅ à jour + réparation |

## Scénario 1 : cluster sain

`nodetool getendpoints consistency_test kv s1-one` renvoie **3 adresses** : chaque ligne est bien copiée sur les 3 nœuds (RF = 3).

Les écritures puis les lectures réussissent aux 3 niveaux : quand les 3 nœuds sont en ligne, même `ALL` répond.

## Scénario 2 : un nœud indisponible

`nodetool status` montre `cassandra-2` en **DN** (Down/Normal). Les deux autres sont en UN.

- **ONE** et **QUORUM** réussissent : il reste 2 réplicas sur 3, c'est assez.
- **ALL** échoue tout de suite :
  ```
  Unavailable ... "Cannot achieve consistency level ALL"
  info={'consistency': 'ALL', 'required_replicas': 3, 'alive_replicas': 2}
  ```
- Les écritures que `cassandra-2` a manquées sont gardées par le coordinateur sous forme de **hints**. Un fichier apparaît sur `cassandra-0`, nommé d'après le Host ID de `cassandra-2` :
  ```
  46f093b5-8930-44b7-a980-768dc3662652-1796402627020-2.hints
  ```

**Interprétation :** avec QUORUM, le service continue sans perte quand un nœud tombe. ALL sacrifie la disponibilité : une seule panne suffit à bloquer lectures et écritures.

## Scénario 3 : retour du nœud et convergence

Quand on remonte à 3 réplicas, `cassandra-2` revient (nouvelle adresse IP, **même Host ID**, mêmes données grâce à son PVC). Le coordinateur lui renvoie alors les écritures manquées, comme le montrent les logs de `cassandra-0` :

```
Finished hinted handoff of file 46f093b5-...-2.hints to endpoint /10.42.0.176:7000
```

Le fichier de hints disparaît. Les lectures coordonnées par `cassandra-2` donnent ensuite **10 fois sur 10** les valeurs écrites pendant son absence, et la lecture en `ALL` réussit à nouveau.

**Interprétation :** le *hinted handoff* fait converger un nœud revenu d'une absence courte, sans intervention. La limite est `max_hint_window = 3h` : au-delà, il faut une réparation (`nodetool repair`) ou compter sur la réparation à la lecture (scénario 5).

## Scénario 4 : deux nœuds indisponibles

Il ne reste que `cassandra-0` en ligne.

- **ONE** réussit en écriture comme en lecture, y compris pour les données écrites quand le cluster était sain (`s1-all`). Chaque nœud a une copie complète, puisque RF = 3 sur 3 nœuds.
- **QUORUM** et **ALL** échouent (`alive_replicas: 1`).

**Interprétation :** ONE maximise la disponibilité : le système répond tant qu'un seul réplica est en vie. Mais une écriture confirmée par un seul nœud est perdue si ce nœud meurt avant d'avoir pu la recopier.

**Impact sur l'application :** la collecte écrit en `QUORUM` (`CASSANDRA_CONSISTENCY` dans `k8s/config.yaml`). Pendant les tests, des collectes ont échoué sur des délais d'attente, à cause des redémarrages de nœuds à répétition. Le Job a relancé chacune une fois : celles de 16 h 20 et 16 h 40 ont réussi au second essai, celle de 16 h 30 a échoué deux fois. Dès que les 3 nœuds sont revenus, les collectes suivantes ont repris normalement. PostgreSQL, et donc le dashboard, n'a jamais été touché.

## Scénario 5 : cohérence, écriture en ONE puis lecture en ONE ou QUORUM

But : montrer qu'une lecture en `ONE` peut renvoyer une **valeur périmée**, et que `QUORUM` l'évite.

Déroulé :

1. Le hinted handoff est coupé sur les 3 nœuds (`nodetool disablehandoff`). On simule ainsi une absence plus longue que la fenêtre des hints : rien ne sera renvoyé au nœud quand il reviendra.
2. Écriture de `v1` en `ALL` : les 3 copies ont `v1`.
3. `cassandra-2` est arrêté, puis `v2` est écrite en `ONE` : seuls `cassandra-0` et `cassandra-1` la reçoivent. Aucun fichier de hints n'est créé.
4. `cassandra-2` revient. Lecture directe sur disque (`nodetool flush` + `sstabledump`), sans passer par un coordinateur :
   ```
   cassandra-0 : value=v2 (nouvelle) ts=1796402802105980
   cassandra-2 : value=v1 (ancienne) ts=1796402799085998
   ```
   Les copies divergent : celle de `cassandra-2` est en retard.

Lectures coordonnées par `cassandra-2` :

| Lecture | Résultat | Explication |
|---|---|---|
| 20 × `ONE` | **18 × v1 (périmée)**, 2 × v2 | Un seul réplica répond. Le coordinateur le choisit selon les temps de réponse (*dynamic snitch*), le plus souvent lui-même, et sa copie est en retard. |
| 10 × `QUORUM` | **10 × v2** | 2 réplicas sur 3 répondent. Au moins un des deux a `v2`, et la valeur la plus récente (horodatage d'écriture) gagne. |
| 1 × `ALL` | v2 | Les 3 copies sont comparées. La copie en retard est **réparée** avant la réponse (*read repair*). |

Après la lecture en `ALL`, le disque de `cassandra-2` contient `value=v2 (nouvelle)`, et les 10 lectures en `ONE` suivantes donnent toutes `v2`.

**Interprétation :** la cohérence forte est garantie quand

> **réplicas lus (R) + réplicas écrits (W) > RF**

Les deux ensembles de réplicas ont alors au moins un nœud en commun, qui a forcément la dernière valeur.

| Écriture / lecture | R + W | Vs RF = 3 | Cohérence |
|---|---|---|---|
| ONE / ONE | 1 + 1 = 2 | ≤ 3 | **éventuelle** : lecture périmée possible (observée ici) |
| ONE / QUORUM | 1 + 2 = 3 | ≤ 3 | pas garantie en théorie. Ici, le quorum lu contenait par chance un nœud qui avait reçu l'écriture (2 nœuds sur 3 l'avaient reçue). |
| QUORUM / QUORUM | 2 + 2 = 4 | > 3 | **forte**, et tolère 1 panne |
| ALL / ONE ou ONE / ALL | 3 + 1 = 4 | > 3 | forte, mais une panne bloque les écritures (ou les lectures) en ALL |

L'exécution précédente, sans lecture sur disque, avait donné 4 lectures périmées sur 10 en ONE. Ce nombre varie d'une exécution à l'autre, selon le réplica choisi par le coordinateur.

## Choix pour l'application

L'application écrit et lit en **QUORUM** (`CASSANDRA_CONSISTENCY: QUORUM` dans `k8s/config.yaml`) :

- **cohérence forte** : R + W = 4 > 3, l'historique lu par l'API est toujours la dernière version écrite ;
- **tolérance d'une panne** : un nœud peut tomber (panne, mise à jour, redémarrage) sans interrompre la collecte ni l'API (scénario 2) ;
- avec 2 nœuds perdus, la collecte s'arrête plutôt que d'écrire des données sur un seul nœud (scénario 4). C'est un choix assumé : l'API garde l'état courant dans PostgreSQL, et la collecte suivante, 10 minutes plus tard, rattrape le trou.

`ONE` serait plus disponible mais exposerait aux lectures périmées du scénario 5. `ALL` bloquerait le service à la première panne.
