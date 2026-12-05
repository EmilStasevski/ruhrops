# ADR 0004: GitOps with Argo CD and Argo Rollouts

- Status: accepted
- Date: 2026-12-05

## Context

- AKS is rebuilt every day (ADR 0002). Whatever runs on it must come back
  without manual steps, from a state that is reviewable.
- A model release is a configuration change (which adapter, which version
  label), not a code change. It should be a pull request, like everything else.
- Releasing a model needs a canary judged on live traffic, and a rollback that
  needs nobody awake.

## Decision

- **Argo CD** with an app of apps (`deploy/argocd`). `make gitops` installs
  Argo CD and one root Application; everything else (Envoy Gateway, Argo
  Rollouts, kube-prometheus-stack, the gateway, the Tailscale egress and the
  API) is synced from `deploy/` on `main`.
- **Argo Rollouts** with the Gateway API traffic router: the API is a
  Rollout; a change of `modelVersion` in `deploy/envs/aks/ruhrops-api.yaml`
  starts a canary (25 %, then 50 % of traffic through Envoy Gateway), judged
  by an AnalysisTemplate on Prometheus.
- Environment values that must be in Git (client IDs, vault name) belong to
  persistent resources, so they do not change when AKS is rebuilt. Secrets are
  never in Git: Key Vault, read through workload identity.

Alternatives considered:

- **Flux** (also available as an AKS extension): equally capable; Argo CD's UI
  and its Rollouts companion make a canary easier to show and to debug.
- **helm upgrade from CI**: push-based, needs cluster credentials in CI,
  and nothing corrects drift between runs.

## Consequences

- Rebuilding AKS is `make up && make gitops`; the cluster converges in minutes.
- Argo Rollouts changes the HTTPRoute weights during a canary, so Argo CD
  ignores that field (`ignoreDifferences`).
- The GitOps repository is public: anything in `deploy/` is visible, which is
  fine for client IDs and tenant ID, and why keys never go there.
