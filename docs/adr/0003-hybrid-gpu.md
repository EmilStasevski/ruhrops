# ADR 0003: Hybrid platform: Azure control plane, own GPUs for compute

- Status: accepted
- Date: 2026-12-04

## Context

- Training and serving a 7B model needs a GPU with about 16 GB; the 30B-class
  judge and baseline need about 30 GB.
- The subscription is an Azure Free Trial with 4 vCPUs per region and no GPU
  quota. Even with quota, a single A10 or T4 VM costs more per hour than the
  whole week's planned AKS spend.
- Available hardware: an RTX 5060 Ti 16 GB (own machine, k3s) and a shared
  RTX 6000 Ada 48 GB server (no root, other users' jobs, about 30 GB usable
  when free).

## Decision

- **Azure** runs the parts that benefit from managed services: Terraform
  state, ADLS, Key Vault, Databricks (data pipeline, MLflow tracking, Unity
  Catalog model registry), AKS (GitOps, gateway, rollouts, monitoring).
- **RTX 5060 Ti** does QLoRA training (4-bit NF4, peak about 7 GiB) and
  serves the small model with vLLM (AWQ base + LoRA adapter).
- **RTX 6000 Ada** serves the large model (Qwen2.5-Coder-32B-Instruct-AWQ,
  capped at 30 GB) as a strong baseline, for LLM-generated test questions,
  and as the escalation target for routing.
- The Ada server is shared, and we have no root there (no Tailscale, no
  k3s). A watcher script waits until 31 GB is free three checks in a row,
  then starts vLLM as a user process on 127.0.0.1 with an API key.
- The 5060 Ti machine is the relay: an on-demand systemd user service holds
  one SSH connection to the Ada server with a port forward
  (`serving/ada/ruhrops-ada-tunnel.service`). It runs only for demos and
  measurements. Nothing is installed or opened on the Ada server; for AKS
  (Day 5) the forward binds to this machine's Tailscale address, so only the
  one machine that is already in Tailscale has to be reachable.
- Models move between the two worlds only as registry entries: the adapter
  is logged to MLflow and registered in Unity Catalog after the evaluation
  gate. Deployments then reference a registry version.

## Consequences

- GPU cost is electricity, not cloud hours; it is reported as energy per
  100 questions, not dollars.
- The large model is not always available. Everything that depends on it
  (routing, large-model baseline, LLM-generated tests) degrades gracefully:
  the small model and the template test sets work without it.
- AKS reaches both GPUs through one Tailscale node (the 5060 Ti machine).
  The large model is only reachable while the tunnel runs and the Ada GPU
  has room; the router must treat it as optional.
