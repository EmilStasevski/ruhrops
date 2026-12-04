#!/usr/bin/env bash
# Day 0: check that the subscription, region, quotas and local GPU are ready.
# Usage: scripts/day0-check.sh [--deploy-test]
#   --deploy-test  also creates a throwaway resource group with one B2s_v2 VM,
#                  then deletes it (costs a few cents, proves quota really works).
set -uo pipefail

# Data, storage and Databricks stay in Germany; AKS runs in Sweden Central
# because Germany West Central offers no small VM sizes to this subscription
# (see docs/adr/0001-region-split.md).
DATA_LOCATION="${DATA_LOCATION:-germanywestcentral}"
LOCATION="${AKS_LOCATION:-swedencentral}"
VM_SIZE="${VM_SIZE:-Standard_B2s_v2}"
NEEDED_VCPUS="${NEEDED_VCPUS:-4}"   # 2 x B2s_v2
TEST_RG="rg-ruhrops-day0-test"

ok()   { printf '  \e[32mOK\e[0m   %s\n' "$*"; }
warn() { printf '  \e[33mWARN\e[0m %s\n' "$*"; }
fail() { printf '  \e[31mFAIL\e[0m %s\n' "$*"; FAILED=1; }
FAILED=0

echo "== Azure account"
if ! az account show -o none 2>/dev/null; then
  fail "not logged in: run 'az login --use-device-code'"; exit 1
fi
az account show --query '{name:name, id:id, tenant:tenantId, offer:user.type}' -o table
OFFER=$(az account show --query name -o tsv)
[[ "$OFFER" == *Student* ]] && warn "Azure for Students: region and vCPU limits apply, checks below matter"

echo "== Regions: data $DATA_LOCATION, AKS $LOCATION"
for loc in "$DATA_LOCATION" "$LOCATION"; do
  if az account list-locations --query "[?name=='$loc'] | length(@)" -o tsv | grep -q '^1$'; then
    ok "$loc is visible to this subscription"
  else
    fail "$loc not available"
  fi
done
echo "   (a region can be visible yet refuse new customers; --deploy-test proves it)"
# Azure for Students often has an 'Allowed locations' policy
POLICY_LOCS=$(az policy assignment list --query "[?contains(displayName,'location') || contains(displayName,'Location')].displayName" -o tsv 2>/dev/null)
[[ -n "$POLICY_LOCS" ]] && warn "location policy present: $POLICY_LOCS (check $LOCATION is allowed)"

echo "== Resource providers"
for p in Microsoft.Compute Microsoft.ContainerService Microsoft.Databricks Microsoft.KeyVault Microsoft.Storage \
         Microsoft.ContainerRegistry Microsoft.Network Microsoft.ManagedIdentity \
         Microsoft.OperationalInsights Microsoft.Consumption Microsoft.CostManagement; do
  state=$(az provider show -n "$p" --query registrationState -o tsv 2>/dev/null)
  if [[ "$state" == "Registered" ]]; then ok "$p"
  else
    warn "$p is '$state', registering"
    az provider register -n "$p" -o none 2>/dev/null || fail "could not register $p"
  fi
done

echo "== VM size $VM_SIZE in $LOCATION"
restr=$(az vm list-skus -l "$LOCATION" --size "$VM_SIZE" --resource-type virtualMachines \
        --query "[?name=='$VM_SIZE'].restrictions[].reasonCode" -o tsv 2>/dev/null)
found=$(az vm list-skus -l "$LOCATION" --size "$VM_SIZE" --resource-type virtualMachines \
        --query "[?name=='$VM_SIZE'] | length(@)" -o tsv 2>/dev/null)
if [[ "$found" == "0" || -z "$found" ]]; then fail "$VM_SIZE not offered in $LOCATION"
elif [[ -n "$restr" ]]; then fail "$VM_SIZE restricted: $restr"
else ok "$VM_SIZE offered"; fi

echo "== vCPU quota (need $NEEDED_VCPUS)"
az vm list-usage -l "$LOCATION" \
  --query "[?name.value=='standardBSFamily' || name.value=='cores'].{quota:name.localizedValue, used:currentValue, limit:limit}" -o table
fam_free=$(az vm list-usage -l "$LOCATION" --query "[?name.value=='standardBSFamily'] | [0].{l:limit,c:currentValue}" -o tsv | awk '{print $1-$2}')
tot_free=$(az vm list-usage -l "$LOCATION" --query "[?name.value=='cores'] | [0].{l:limit,c:currentValue}" -o tsv | awk '{print $1-$2}')
if [[ -n "$fam_free" && "$fam_free" -ge "$NEEDED_VCPUS" && -n "$tot_free" && "$tot_free" -ge "$NEEDED_VCPUS" ]]; then
  ok "free: family $fam_free, regional $tot_free"
else
  fail "not enough vCPU quota (family ${fam_free:-?}, regional ${tot_free:-?})"
fi

echo "== Databricks"
if az provider show -n Microsoft.Databricks --query "resourceTypes[?resourceType=='workspaces'].locations[]" -o tsv \
   | tr '[:upper:]' '[:lower:]' | tr -d ' ' | grep -qx "$DATA_LOCATION"; then
  ok "Databricks workspaces available in $DATA_LOCATION"
else
  fail "Databricks workspaces not listed for $DATA_LOCATION"
fi

echo "== Local GPU (5060 Ti box)"
if nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>/dev/null; then ok "driver works"
else fail "nvidia-smi failed"; fi
command -v nvidia-ctk >/dev/null && ok "NVIDIA Container Toolkit $(nvidia-ctk --version | head -1 | awk '{print $NF}')" \
  || warn "NVIDIA Container Toolkit missing"
systemctl is-active --quiet k3s && ok "k3s running" || warn "k3s not running"

if [[ "${1:-}" == "--deploy-test" ]]; then
  echo "== Deploy test: $VM_SIZE in $TEST_RG"
  az group create -n "$TEST_RG" -l "$LOCATION" --tags project=ruhrops purpose=day0 -o none
  if az vm create -g "$TEST_RG" -n day0vm --image Ubuntu2404 --size "$VM_SIZE" \
       --public-ip-address "" --nsg "" --generate-ssh-keys --only-show-errors -o none; then
    ok "VM deployed"
  else
    fail "VM deploy failed"
  fi
  echo "  deleting $TEST_RG (background)"
  az group delete -n "$TEST_RG" --yes --no-wait
fi

echo
[[ $FAILED -eq 0 ]] && echo "Day 0 checks passed." || { echo "Some checks failed, see above."; exit 1; }
