# Monitoring

La supervision (Prometheus + Grafana) est déployée dans k3s ; ses fichiers sont dans
[`k8s/monitoring/`](../k8s/monitoring/) :

| Fichier | Rôle |
|---|---|
| `kube-state-metrics.yaml` | état des objets Kubernetes du namespace (pods, réplicas, CronJob) |
| `prometheus.yaml` | Prometheus (StatefulSet, 7 jours de données) |
| `prometheus/prometheus.yml` | cibles relevées : API (`/metrics`), kube-state-metrics, Jenkins |
| `prometheus/alerts.yaml` | règles d'alerte |
| `grafana.yaml` | Grafana en NodePort 30852 |
| `grafana/` | source de données et tableau de bord « Urban Mobility – Supervision » (en code) |

Les métriques de l'API sont définies dans [`backend/app/metrics.py`](../backend/app/metrics.py).

Indicateurs couverts :
- disponibilité et santé du backend : `up{job="api"}`, `urban_mobility_postgres_up`, `urban_mobility_cassandra_up` ;
- nombre de requêtes HTTP : `urban_mobility_http_requests_total` (par route, méthode, code) ;
- latence des requêtes : `urban_mobility_http_request_duration_seconds` (histogramme, p50/p95) ;
- taux d'erreurs : part des codes 5xx (et 4xx) ;
- état du pipeline et date de dernière ingestion : `urban_mobility_last_collection_timestamp_seconds`,
  `kube_cronjob_status_last_successful_time`, builds Jenkins (`default_jenkins_builds_*`) ;
- état des services déployés : `kube_deployment_status_replicas_ready`, `kube_statefulset_status_replicas_ready`,
  `kube_pod_status_phase`, redémarrages.

Le monitoring de l'application (Grafana, port 30852) et le dashboard métier (Streamlit, port 30851)
sont deux éléments distincts.
