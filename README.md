# RuhrOps

> **Kurzfassung (DE):** Hybride LLMOps-Plattform: Azure als Control Plane, eigene GPUs für Training und Serving. Modelländerungen gelangen nur über Code in Produktion – Datenpipeline, Fine-Tuning, Evaluations-Gate, Registry, Git-Commit, Canary-Rollout, automatischer Rollback.

Hybrid LLMOps platform: Azure control plane (Terraform, AKS, Databricks), local GPUs for QLoRA training and vLLM serving. Use case: German/English question assistant over public SMARD electricity data.

## Layout

| Path | Contents |
| --- | --- |
| `infra/bootstrap` | Remote Terraform state (run once, local state) |
| `infra/persistent` | Network, ADLS Gen2, ACR, Key Vault, budget, GitHub OIDC |
| `infra/disposable` | AKS, Databricks workspace – destroyed every evening |
| `databricks/` | Declarative Automation Bundle: Lakeflow pipeline, jobs |
| `training/` | QLoRA training and evaluation gate |
| `serving/` | vLLM configs, router/API service |
| `deploy/` | Helm charts, Argo CD apps, Argo Rollouts |
| `docs/adr/` | Decision records |
| `scripts/` | Day 0 checks, teardown |

## Quick start

```bash
make up     # persistent + AKS, about 6 min; writes kubeconfig (Entra ID)
make down   # destroy AKS, about 6 min; also runs nightly in GitHub Actions
```

CI logs in to Azure with GitHub OIDC (no stored secrets). See `docs/adr/`.

## Status

- [x] Day 0: subscription checks, region split (ADR 0001)
- [x] Day 1: Terraform stacks, remote state, OIDC, budget alerts, nightly teardown (ADR 0002)
- [ ] Day 2: Databricks bundle, Lakeflow pipeline, Unity Catalog

Portfolio project on public data, not a production system.
