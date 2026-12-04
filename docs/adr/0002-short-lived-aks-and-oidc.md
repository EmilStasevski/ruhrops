# ADR 0002: Short-lived AKS, persistent data, secretless CI

- Status: accepted
- Date: 2026-12-04

## Context

The budget is about $21 for the week with a $30 cap, on a Free Trial
subscription with 4 vCPUs per region. A running AKS cluster with 2 × B2s_v2
nodes costs roughly $0.20–0.25 per hour. Budget alerts only warn; they do not
stop spending.

## Decision

Three Terraform stacks with separate state:

| Stack | Lifetime | Contents |
| --- | --- | --- |
| `bootstrap` | once, local state | state storage, GitHub OIDC identity |
| `persistent` | whole project | ADLS Gen2, Key Vault, Databricks, ACR, budget |
| `disposable` | hours | VNet, AKS |

- `make up` / `make down` create and destroy the disposable stack in one
  command each. A scheduled GitHub Actions workflow destroys it every evening.
- Everything that must survive (data, MLflow runs, images) lives in the
  persistent stack. The cluster holds no state, and Argo CD rebuilds its
  contents from Git after each `make up`.
- CI logs in to Azure with a **user-assigned managed identity** and GitHub
  OIDC federated credentials, so no client secret exists. A managed identity
  instead of an Entra app registration means creating it needs no Graph
  permissions. The identity is Contributor plus a constrained RBAC
  Administrator that cannot grant Owner, User Access Administrator or RBAC
  Administrator.
- AKS uses Entra ID with Azure RBAC and has local accounts disabled, so
  no static admin kubeconfig exists.

## Consequences

- The cluster's daily rebuild (about 10 minutes) doubles as a test that the
  platform is reproducible from code.
- Nothing may be configured by hand in the cluster. If it is not in Git, it
  is gone tomorrow.
- No node upgrades or surge nodes are needed, which matters because quota
  leaves no room for a third node.
