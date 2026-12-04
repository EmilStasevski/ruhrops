# ADR 0001: Data in Germany West Central, AKS in Sweden Central

- Status: accepted
- Date: 2026-12-04

## Context

The plan put every Azure resource in Germany West Central. Day 0 checks on the
Free Trial subscription found:

- Germany West Central accepts new resources (network, storage, Databricks),
  but offers **no small VM sizes** to this subscription. B2s, B2s_v2,
  B2als_v2, D2s_v5 and D2as_v5 all return `NotAvailableForSubscription`.
- West Europe refuses new customers outright (`RequestDisallowedByAzure:
  The selected region is currently not accepting new customers`).
- Of North Europe, France Central, Poland Central, Italy North, Switzerland
  North, UK South and Sweden Central, only **Sweden Central** offers the small
  sizes (B2s_v2, B2as_v2, D2s_v5, D2as_v5 and more). A B2s_v2 test VM deployed
  there and was deleted.
- Quota is 4 vCPUs per region, enough for 2 × B2s_v2.

## Decision

- **Germany West Central:** ADLS Gen2, Key Vault, Databricks workspace,
  Terraform state. All SMARD data and model artefacts stay in Germany.
- **Sweden Central (EU):** the short-lived AKS control cluster and the
  container registry next to it. It holds no data, only stateless services
  and metrics.

## Consequences

- Data residency remains "in Germany". The control plane stays in the EU.
- Databricks in Germany West Central cannot start classic clusters, because
  they need VMs in the workspace region. Use **serverless** jobs and Lakeflow
  pipelines only. Serverless DBU rates include compute, which matches the
  budget line.
- Small cross-region egress between AKS and storage (cents at this volume).
- Two `location` variables in Terraform (`data_location`, `aks_location`).
- If Microsoft opens small sizes in Germany West Central later, AKS can move
  by changing one variable, because the disposable stack is rebuilt daily.
