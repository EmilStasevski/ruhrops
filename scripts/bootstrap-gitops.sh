#!/usr/bin/env bash
# Hand AKS over to Argo CD. Run after `make up` (locally) or in CI after az login.
# Everything after this comes from deploy/ in Git (app of apps).
set -euo pipefail
cd "$(dirname "$0")/.."
ARGOCD_CHART_VERSION=10.20.4

cd infra/disposable && eval "$(terraform output -raw get_credentials)" >/dev/null && cd ../..
kubectl get nodes -o name >/dev/null

helm repo add argo https://argoproj.github.io/argo-helm >/dev/null 2>&1 || true
helm repo update argo >/dev/null
helm upgrade --install argocd argo/argo-cd --version "$ARGOCD_CHART_VERSION" \
  -n argocd --create-namespace -f deploy/argocd/argocd-values.yaml --wait --timeout 10m

# Grafana admin: generated here once per cluster, kept out of Git.
kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f - >/dev/null
if ! kubectl -n monitoring get secret grafana-admin >/dev/null 2>&1; then
  kubectl -n monitoring create secret generic grafana-admin --from-literal=user=admin \
    --from-literal=password="$(openssl rand -base64 24)" >/dev/null
fi

kubectl apply -f deploy/argocd/root.yaml
echo "Argo CD is syncing deploy/argocd/apps. Watch: kubectl -n argocd get applications"
