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

CI logs in to Azure and Databricks with GitHub OIDC (no stored secrets). See `docs/adr/`.

```bash
cd databricks
databricks bundle deploy -t dev && databricks bundle run smard_refresh -t dev
```

## Data

[SMARD](https://www.smard.de) (Bundesnetzagentur, CC BY 4.0): 25 hourly series since 2024 for
Germany and the Amprion grid area (NRW): day-ahead price, load, generation by source, TSO
forecasts. Tables in Unity Catalog `ruhrops.smard`:

| Table | Grain | Notes |
| --- | --- | --- |
| `bronze_smard_points` | file × hour | Auto Loader, append-only, every download kept |
| `silver_energy_hourly` | hour | latest revision per hour; quality gates as expectations |
| `gold_energy_daily` / `gold_energy_monthly` | day / month | column comments double as text-to-SQL schema docs |

## Status

- [x] Day 0: subscription checks, region split (ADR 0001)
- [x] Day 1: Terraform stacks, remote state, OIDC, budget alerts, nightly teardown (ADR 0002)
- [x] Day 2: Unity Catalog in Terraform, SMARD Lakeflow pipeline (bronze/silver/gold) as a bundle, deployed and refreshed from CI
- [ ] Day 3: QLoRA training on the 5060 Ti, MLflow, evaluation gate

Portfolio project on public data, not a production system.
