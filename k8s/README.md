# Kubernetes (k3s)

Déploiement complet : `kubectl apply -k k8s/` (après création des Secrets `postgres` et `grafana`, voir le [README principal, section 11](../README.md#11-installation)).

| Fichier | Contenu |
|---|---|
| `00-namespace.yaml` | namespace `urban-mobility` |
| `postgres.yaml` | PostgreSQL 18 : StatefulSet, disque de 1 Go, Service `postgres` |
| `cassandra.yaml` | Cassandra 5.0 : StatefulSet de 3 nœuds, disque de 2 Go chacun, Service headless |
| `config.yaml` | ConfigMap commune (aucun secret) |
| `collector.yaml` | CronJob de collecte, toutes les 10 min |
| `api.yaml` | API : Deployment (sondes, ressources, mises à jour sans coupure) et Service interne |
| `dashboard.yaml` | dashboard : Deployment et Service NodePort 30851 |
| `kustomization.yaml` | liste des fichiers et tag des images (= commit) |
| `monitoring/` | Prometheus (compte `prometheus` : lecture des métriques cAdvisor du kubelet), Grafana (NodePort 30852), kube-state-metrics, 15 règles d'alerte |

Jenkins met à jour l'image des déploiements à chaque build (`kubectl set image`) ; le tag inscrit dans `kustomization.yaml` sert à une installation complète. Retour arrière : `kubectl -n urban-mobility rollout undo deploy/api`.
