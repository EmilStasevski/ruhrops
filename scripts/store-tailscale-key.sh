#!/usr/bin/env bash
# Store the Tailscale auth key for AKS in Key Vault without it touching the
# terminal, shell history, a file, or the process list.
#   scripts/store-tailscale-key.sh
set -euo pipefail
VAULT="${VAULT:-$(az keyvault list -g rg-ruhrops-data --query '[0].name' -o tsv)}"
read -rsp "Paste the Tailscale auth key (input hidden): " key; echo
[[ "$key" == tskey-auth-* ]] || { echo "That does not look like an auth key (tskey-auth-...)." >&2; exit 1; }
az keyvault secret set --vault-name "$VAULT" --name tailscale-authkey --file <(printf %s "$key") \
  --content-type "tailscale auth key (tag:ruhrops)" --query "{name:name, updated:attributes.updated}" -o tsv
unset key
echo "Stored as secret 'tailscale-authkey' in $VAULT."
