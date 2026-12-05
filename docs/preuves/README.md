# Preuves d'exécution

Le serveur n'est pas exposé à Internet : ces captures et journaux montrent le fonctionnement réel
(captures prises le 05/12/2026 avec un navigateur sans interface, depuis le serveur ; aucun mot de
passe ni jeton n'y apparaît, Jenkins masque les identifiants par `****`).

## Captures

| Capture | Ce qu'elle montre |
|---|---|
| [`dashboard.png`](captures/dashboard.png) | dashboard métier (http://servemilien:30851) : 8 indicateurs, carte colorée par batterie, 7 graphiques, tableau, filtres, date de la dernière collecte |
| [`dashboard-critiques.png`](captures/dashboard-critiques.png) | cas d'usage : filtre « Critiques uniquement (< 20 %) » → 441 véhicules, tous rouges |
| [`grafana.png`](captures/grafana.png) | supervision technique (http://servemilien:30852) : santé, trafic, latence, erreurs, collecte, builds, pods, ressources, alertes |
| [`jenkins.png`](captures/jenkins.png) | job Jenkins : Stage View des builds, historique (#3 rouge = Quality Gate en échec), tendance des tests |
| [`jenkins-9.png`](captures/jenkins-9.png) | build #9 réussi, « lancé par un changement dans la base de code » (Poll SCM), commit `fda858f` |
| [`jenkins-console-3.png`](captures/jenkins-console-3.png) | build #3 : `QUALITY GATE STATUS: FAILED`, puis Build, Publication, Déploiement et Vérification **sautés** |
| [`sonarcloud.png`](captures/sonarcloud.png) | SonarQube Cloud, branche `dev`, commit `fda858f` : Quality Gate **Passed**, couverture 100 %, duplication 0 %, notes A |
| [`dockerhub-backend.png`](captures/dockerhub-backend.png), [`dockerhub-dashboard.png`](captures/dockerhub-dashboard.png) | images Docker Hub taguées par commit (+ `dev`) |

## Journaux

| Fichier | Contenu |
|---|---|
| [`jenkins-build-9.txt`](jenkins-build-9.txt) | console complète d'un build vert : tests (255), Quality Gate PASSED, build et push des images, `kubectl set image`, `rollout status`, vérification |
| [`jenkins-build-3.txt`](jenkins-build-3.txt) | console du build bloqué par le Quality Gate |
| [`k3s-etat.txt`](k3s-etat.txt) | nœud, pods, Deployments, StatefulSets, CronJob, Services, endpoints, volumes (PVC), historique des déploiements, mémoire des pods, réponses de l'API |
| [`cassandra-topologie.txt`](cassandra-topologie.txt) | `nodetool status` (3 nœuds UN, 100 % chacun), `describecluster`, keyspace RF = 3, `getendpoints` (3 réplicas), lecture en QUORUM |

Tests de cohérence Cassandra : [`../cassandra-tests.md`](../cassandra-tests.md) ; tests de panne de la
supervision : [`../supervision-tests.md`](../supervision-tests.md).
