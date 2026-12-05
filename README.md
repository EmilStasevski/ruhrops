# RuhrOps

> **Kurzfassung (DE):** Hybride LLMOps-Plattform für einen deutsch/englischen Text-to-SQL-Assistenten über öffentliche SMARD-Stromdaten. Azure ist die Control Plane (Terraform, AKS, Databricks, Key Vault), gerechnet wird auf eigenen GPUs (RTX 5060 Ti für Training und kleines Modell, geteilte RTX 6000 Ada für das große Modell). Ein Modell kommt nur über Code in Produktion: Datenpipeline → QLoRA-Training → Evaluations-Gate → Unity-Catalog-Registry → Git-Commit → Canary-Rollout mit automatischem Rollback. Das Canary-Signal ist die gemessene Antwortgenauigkeit auf Fragen mit bekannter Lösung, nicht nur Fehlerraten.

Hybrid LLMOps platform. Azure is the control plane; own GPUs do the compute. A model change reaches users only through code: data pipeline, fine-tune, evaluation gate, registry, Git commit, canary, automatic rollback.

**Use case:** ask in German or English about German electricity data ("Wie hoch war der Strompreis im Mai 2025?"). The model writes DuckDB SQL; the API checks it, runs it read-only and returns rows.

## Architecture

```mermaid
flowchart LR
  subgraph Azure["Azure (control plane)"]
    DBX["Databricks<br/>Lakeflow SMARD pipeline<br/>MLflow + Unity Catalog registry"]
    KV["Key Vault"]
    ACR["ACR (API image, by digest)"]
    subgraph AKS["AKS (disposable, nightly teardown)"]
      ARGO["Argo CD<br/>app of apps"]
      GW["Envoy Gateway<br/>API key auth"]
      API["ruhrops-api<br/>Argo Rollout<br/>stable / canary"]
      LG["load generator<br/>200 golden questions"]
      PROM["Prometheus + Grafana<br/>AnalysisTemplates"]
      TS["Tailscale egress<br/>(userspace, HTTP proxy)"]
    end
  end
  subgraph Home["Own machine (RTX 5060 Ti 16 GB)"]
    K3S["k3s: vLLM small<br/>Qwen2.5-Coder-7B AWQ + LoRA"]
    DCGM["DCGM exporter"]
    TUN["SSH tunnel service"]
  end
  subgraph Ada["Shared server (RTX 6000 Ada 48 GB, no root)"]
    LARGE["vLLM large<br/>Qwen2.5-Coder-32B AWQ<br/>(watcher waits for free GPU)"]
  end
  GH["GitHub (main)"] --> ARGO
  ARGO --> GW & API & LG & PROM & TS
  User --> GW --> API
  LG --> GW
  API -- "HTTP_PROXY" --> TS
  PROM -- "proxy_url" --> TS
  TS -- "tailnet" --> K3S & DCGM & TUN
  TUN -- "SSH -L" --> LARGE
  KV -. "CSI + workload identity" .-> API & TS
  ACR --> API
  PROM -- "golden accuracy, failure rate, p95" --> API
  DBX -. "registered model version" .-> GH
```

Decisions and their reasons are in [`docs/adr/`](docs/adr):
[0001 region split](docs/adr/0001-region-split.md) ·
[0002 short-lived AKS and OIDC](docs/adr/0002-short-lived-aks-and-oidc.md) ·
[0003 hybrid GPUs](docs/adr/0003-hybrid-gpu.md) ·
[0004 GitOps with Argo CD](docs/adr/0004-gitops-argo-cd.md) ·
[0005 what the gate and the canary measure](docs/adr/0005-evaluation-gate-and-canary-signal.md)

## How a model reaches users

1. **Data.** Databricks Lakeflow pipeline (bundle in `databricks/`) loads SMARD into bronze/silver/gold tables in Unity Catalog `ruhrops.smard`. A DuckDB snapshot of the gold tables goes into the API image.
2. **Training data.** `training/src/ruhrops_train/generate.py` builds German/English question–SQL pairs from templates. Two test sets: `test_in` (seen question families) and `test_ood` (question families never trained on). Optional replay of general SQL from b-mc2/sql-create-context (CC BY 4.0).
3. **Fine-tune.** QLoRA (NF4, r=16, all linear layers, completion-only loss) on the RTX 5060 Ti, about 6.6 GiB peak. Logged to MLflow in Databricks.
4. **Gate.** `ruhrops_train.gate` compares the candidate with the champion on the *same* test data (hash checked): no unsafe SQL, EX `test_in` ≥ 80 % and no more than 1 point below the champion, EX `test_ood` no more than 2 points below, combined not lower, p95 latency ≤ 1.25 × champion. Only a passing model is registered in Unity Catalog `ruhrops.ml.sql_assistant`.
5. **Deploy.** A Git commit changes `deploy/envs/aks/ruhrops-api.yaml` (image digest, `modelVersion`, served adapter). Argo CD syncs; Argo Rollouts shifts 25 % → 50 % → 100 % through the Envoy Gateway.
6. **Canary analysis.** A load generator sends questions with known answers and reports correctness per release. The rollout aborts and returns all traffic to stable if golden accuracy < 35 % (with ≥ 30 probes), the small model's failure rate > 50 %, or p95 > 4 s.

## Results

Execution accuracy (EX) on 215 `test_in` and 230 `test_ood` questions, served base Qwen2.5-Coder-7B-Instruct-AWQ on vLLM 0.30:

| Model | Training data | EX test_in | EX test_ood | Gate |
| --- | --- | --- | --- | --- |
| base (no fine-tune) | – | 61.4 % | **37.4 %** | champion v1 |
| qlora-v1 | 4021 template pairs (older families) | 86.5 % | 10.4 % | rejected |
| qlora-v2 | 3370 template pairs | 100 % | 17.0 % | rejected |
| qlora-v3 | v2 + 2000 general SQL replay | 100 % | 20.9 % | rejected (1 unsafe) |
| qlora-v4 | 812 template pairs (capped per family) + replay | 100 % | 17.0 % | rejected |

**What this shows.** Every fine-tune learned the templates perfectly and lost general SQL ability: question shapes it had not seen dropped from 37 % to 10–21 %. Replay data and capping template dominance helped only a little. The gate did its job: no fine-tune was registered, and the untuned base model became the first champion (`ruhrops.ml.sql_assistant` v1). The next step would be broader training data, not more epochs. Caveat: `test_ood` was looked at after each run, so it is no longer fully unseen; questions written by the large model (`test_llm`) are the clean check when the Ada GPU is free.

**Serving parity.** Evaluated through the live vLLM server, the same model first scored 52.1 % / 47.0 % instead of 61.4 % / 37.4 %. vLLM had applied `repetition_penalty: 1.1` from the model's `generation_config.json`. With `--generation-config=vllm` the served model scores exactly the gate's numbers (run `served-base-k3s`).

**Canary signal.** A drill model trained on shuffled labels writes runnable SQL for 100 % of questions but answers 0.5 % correctly. Error rate alone would promote it, so the canary is judged on live golden-question accuracy:

| On 200 golden questions | champion (base) | drill model |
| --- | --- | --- |
| correct answer | 46.5 % | 0.5 % |
| SQL failed (small model) | 13 % | 0 % |

**Rollback drill (Day 6).** One Git commit set `modelVersion: drill` and the shuffled-label adapter. Argo CD synced, Argo Rollouts sent 25 % of traffic to the canary, and the background analysis measured golden accuracy 0 % twice (floor 35 %). The rollout aborted by itself 6 minutes after the commit, and traffic went back to 100 % stable. Latency (p95 0.98 s) and the SQL failure rate stayed green the whole time: only the accuracy check caught this model. The first attempt found a bug instead: a release that is *never* correct has no `correct="true"` series, so the ratio was "no data" and the analysis stayed inconclusive. Fixed with `or on() vector(0)` (ADR 0005).

**Load test (Day 6)**, golden questions through the Envoy gateway on AKS → Tailscale → vLLM on the RTX 5060 Ti, run from inside the cluster:

| Parallel users | Answers/s | p50 | p95 | No runnable SQL (422) |
| --- | --- | --- | --- | --- |
| 1 | 1.1 | 0.94 s | 1.27 s | 18 % |
| 4 | 4.0 | 0.92 s | 1.37 s | 13 % |
| 8 | 7.4 | 1.00 s | 1.53 s | 13 % |
| 16 | 12.4 | 1.18 s | 1.85 s | 12 % |

Under load the GPU drew about 130 W at 100 % utilisation: **0.63 Wh per 100 answers**. Envoy's access log for 2136 requests: p95 1.34 s, max 2.1 s. The same test from my machine over a mobile connection showed p95 up to 29 s; Envoy's log proved that time was spent on the client's link, not in the platform.

**Cost.** GPU cost is electricity, reported as energy per 100 answers on the Grafana dashboard (DCGM power × time). Azure: AKS exists only during demos (2 small nodes, destroyed by `make down` and nightly at 21:00 UTC); budget alerts on the subscription.

## Run it

```bash
# Azure
make up          # persistent + Databricks UC + AKS, about 10 min (needs az login)
make image       # build the API image with the data snapshot, push to ACR
make gitops      # install Argo CD, hand the cluster to deploy/argocd
make down        # destroy AKS (also nightly in GitHub Actions)

# Own GPU
serving/k3s/install.sh                     # vLLM small + DCGM exporter + local API on k3s
serving/ada/ada.sh start|status|test|stop  # large model on the shared server
systemctl --user start ruhrops-ada-tunnel  # forward it to this machine (on demand)

# Training
cd training
uv run python -m ruhrops_train.generate
uv run python -m ruhrops_train.train --out runs/qlora-v5 --replay
uv run python -m ruhrops_train.evaluate --name qlora-v5 --adapter runs/qlora-v5/adapter
uv run python -m ruhrops_train.gate --candidate qlora-v5 --register
```

Ask the API:

```bash
curl -s -H "x-api-key: $KEY" -H 'content-type: application/json' \
  -d '{"question":"Wie hoch war der durchschnittliche Strompreis im Mai 2025?"}' \
  http://<gateway>/v1/ask
```

The API refuses anything that is not one read-only `SELECT` over the three known tables (sqlglot check), then runs it on a read-only DuckDB connection with external access disabled and a 5 s timeout. If the small model's SQL fails, it escalates to the large model when that is available.

## Layout

| Path | Contents |
| --- | --- |
| `infra/bootstrap` | Remote Terraform state (run once) |
| `infra/persistent` | Network, ADLS Gen2, ACR, Key Vault, budget, GitHub OIDC, workload identities |
| `infra/databricks` | Unity Catalog objects |
| `infra/disposable` | AKS, federated credentials; destroyed every evening |
| `databricks/` | Asset bundle: Lakeflow SMARD pipeline, jobs |
| `training/` | Data generation, QLoRA, evaluation, gate, registry |
| `serving/api` | FastAPI service (SQL guard, cascade routing, metrics) and golden-question load generator |
| `serving/k3s`, `serving/ada` | GPU sites: k3s install, Ada watcher and tunnel |
| `deploy/charts` | Helm: `vllm`, `ruhrops-api` (Rollout, analysis, gateway route, policies), `tailscale-egress` |
| `deploy/argocd`, `deploy/platform`, `deploy/envs` | Argo CD apps, gateway, dashboards, values per site |
| `docs/adr` | Decision records |

## Security

- No stored cloud credentials: CI uses GitHub OIDC for Azure and Databricks.
- Secrets live in Key Vault and reach pods through the CSI driver with workload identity; the repository is public and contains no keys.
- Containers run as non-root with read-only root filesystems; images pinned by digest; Trivy config scan in CI.
- Network policies limit who may reach the API and the egress proxy; the gateway requires an API key.
- Nothing is installed with root on the shared Ada server; access is an on-demand SSH forward.

## Status

- [x] Day 0: subscription checks, region split
- [x] Day 1: Terraform stacks, remote state, OIDC, budget alerts, nightly teardown
- [x] Day 2: Unity Catalog in Terraform, SMARD Lakeflow pipeline deployed from CI
- [x] Day 3: QLoRA training, MLflow, evaluation gate, first champion in Unity Catalog
- [x] Day 4: k3s with GPU, vLLM small with LoRA adapters, API end to end, serving parity; large model on Ada waits for a free GPU
- [x] Day 5: AKS + Argo CD (7 apps synced and healthy on first try) + Envoy Gateway with API key; API on AKS reaches the home GPU through a Tailscale egress pod
- [x] Day 6: automatic rollback drill, golden-question canary, Grafana dashboard with GPU power/energy, load test
- [x] Day 7: README, architecture diagram, ADRs
- [ ] Demo video and cost screenshot (by hand); large model on Ada still waits for a free GPU

Portfolio project on public data, not a production system.
