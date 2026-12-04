#!/usr/bin/env bash
# Génère jenkins/kubeconfig (600, hors git) pour le compte k3s « jenkins-deployer ».
# Prérequis : kubectl apply -f jenkins/k8s-rbac.yaml
set -euo pipefail

NAMESPACE=urban-mobility
SERVER=${K3S_SERVER:-https://192.168.1.35:6443}
OUT="$(dirname "$0")/kubeconfig"

token=$(kubectl -n "$NAMESPACE" get secret jenkins-deployer-token -o jsonpath='{.data.token}' | base64 -d)
ca=$(kubectl -n "$NAMESPACE" get secret jenkins-deployer-token -o jsonpath='{.data.ca\.crt}')

umask 077
cat > "$OUT" <<EOF
apiVersion: v1
kind: Config
clusters:
  - name: k3s
    cluster:
      server: ${SERVER}
      certificate-authority-data: ${ca}
users:
  - name: jenkins-deployer
    user:
      token: ${token}
contexts:
  - name: jenkins
    context:
      cluster: k3s
      namespace: ${NAMESPACE}
      user: jenkins-deployer
current-context: jenkins
EOF
echo "Écrit : $OUT"
