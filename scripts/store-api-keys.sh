#!/usr/bin/env bash
# Put the API keys the AKS API pods need into Key Vault (run by you, once).
#   small-api-key    vLLM on k3s           (~/.config/ruhrops/small_api_key)
#   large-api-key    vLLM on the Ada server (~/.config/ruhrops/ada_api_key)
#   gateway-api-key  clients of the public gateway, header x-api-key (generated)
# Values go from the local files straight to the vault; nothing is printed.
set -euo pipefail
VAULT="${VAULT:-$(az keyvault list -g rg-ruhrops-data --query '[0].name' -o tsv)}"
C=~/.config/ruhrops
[ -f $C/gateway_api_key ] || (umask 077; openssl rand -hex 24 | tr -d '\n' > $C/gateway_api_key)
for pair in small-api-key:small_api_key large-api-key:ada_api_key gateway-api-key:gateway_api_key; do
  az keyvault secret set --vault-name "$VAULT" --name "${pair%%:*}" --file <(tr -d '\n' < "$C/${pair##*:}") --query name -o tsv
done
echo "Stored in $VAULT. Your gateway key is in $C/gateway_api_key."
