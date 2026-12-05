#!/usr/bin/env bash
# The GPU site: small model, GPU metrics and a local API on k3s (RTX 5060 Ti).
#   serving/k3s/install.sh                                  base model only
#   LORAS="ruhrops-drill=drill-bad" serving/k3s/install.sh  + adapters from ~/ruhrops-adapters
# Needs ~/.kube/k3s.yaml and the keys in ~/.config/ruhrops (see README).
set -euo pipefail
cd "$(dirname "$0")/../.."
export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/k3s.yaml}"
NS=ruhrops
kubectl create namespace $NS --dry-run=client -o yaml | kubectl apply -f - >/dev/null
for s in vllm-small-key:small_api_key ada-large-key:ada_api_key; do
  kubectl -n $NS create secret generic "${s%%:*}" --from-file=key=<(tr -d '\n' < "$HOME/.config/ruhrops/${s##*:}") \
    --dry-run=client -o yaml | kubectl apply -f - >/dev/null
done

# Adapters: one directory per model version under ADAPTER_DIR, e.g. ~/ruhrops-adapters/drill-bad.
# LORAS="ruhrops-drill=drill-bad ruhrops-v2=v2" serves them next to the base model.
lora=()
if [ -n "${LORAS:-}" ]; then
  lora=(--set adapterHostPath="${ADAPTER_DIR:-$HOME/ruhrops-adapters}")
  i=0
  for l in $LORAS; do
    lora+=(--set "loras[$i].name=${l%%=*}" --set "loras[$i].dir=${l##*=}")
    i=$((i + 1))
  done
fi
helm upgrade --install vllm-small deploy/charts/vllm -n $NS -f deploy/envs/k3s/vllm-small.yaml "${lora[@]}" ${VLLM_EXTRA:-}

helm repo add gpu-helm-charts https://nvidia.github.io/dcgm-exporter/helm-charts >/dev/null 2>&1 || true
helm upgrade --install dcgm-exporter gpu-helm-charts/dcgm-exporter --version 4.10.0 -n $NS \
  -f deploy/envs/k3s/dcgm-exporter.yaml
kubectl apply -f deploy/envs/k3s/dcgm-nodeport.yaml

# Local API (same chart as AKS, without gateway/rollout): image from the local registry.
helm upgrade --install api deploy/charts/ruhrops-api -n $NS \
  --set image=localhost:5005/ruhrops-api:dev --set imagePullPolicy=Always \
  --set small.url=http://vllm-small:8000/v1
kubectl -n $NS rollout status deploy/vllm-small --timeout=15m
