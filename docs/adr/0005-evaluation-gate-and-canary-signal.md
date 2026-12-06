# ADR 0005: What the gate and the canary measure

- Status: accepted
- Date: 2026-12-05

## Context

Three things went wrong in a way that only measurement showed:

1. **Fine-tuning overfit the templates.** Four QLoRA runs reached 99–100 %
   execution accuracy on held-out template questions and fell to 10–21 % on
   question shapes the templates do not cover (base model: 37.4 %). More
   templates, gentler schedules, capped template counts and 2,000 general
   text-to-SQL replay examples did not fix it.
2. **The served model was not the evaluated model.** Pointing the gate's own
   evaluation at the vLLM server gave 52.1 % / 47.0 % instead of 61.4 % /
   37.4 %: the server applied the model's `generation_config.json`
   (repetition_penalty 1.1), offline evaluation did not.
3. **"The SQL ran" is not "the answer is right".** A model trained on
   shuffled labels wrote runnable SQL for 100 % of live questions and answered
   0.5 % of them correctly.

## Decision

- **Gate** (`training/src/ruhrops_train/gate.py`): a candidate must not be
  worse than the champion on in-domain *and* held-out question shapes
  (execution accuracy, at most 1 and 2 points lower), must produce no unsafe
  SQL and must keep p95 latency. Reports made on different test data are
  never compared (hashes of the test sets).
- **First champion is the base model** (`ruhrops.ml.sql_assistant` v1, no
  adapter). No fine-tune has beaten it on unseen shapes yet; shipping one
  would trade general ability for template accuracy.
- **Serving parity**: vLLM runs with `--generation-config=vllm`, and the
  gate's evaluation can target the live server (`--backend openai`); it now
  reproduces the offline numbers exactly.
- **Canary signal**: a load generator sends 200 golden questions (known
  result rows) through the gateway and counts correct answers per API
  release. The canary needs ≥ 35 % (champion 46.5 %, broken model 0.5 %),
  plus a failure-rate and p95 check.

## Consequences

- Rollback happens on wrong answers, not only on errors.
- The golden set is small and drawn from the test distribution; it detects
  broken models, not subtle regressions. Those stay the gate's job.
- Better fine-tunes need data that covers more question shapes (for example
  questions written and cross-checked by the large model), not more epochs.
- A ratio of counters needs care when the numerator can be absent. In the
  first rollback drill the broken model never answered correctly, so the
  `correct="true"` series did not exist, the query returned no data, and the
  analysis was "inconclusive" instead of "failed". The numerator now
  defaults to 0 (`or on() vector(0)`); the second drill aborted on its own
  after two failed measurements (0 %).
- The gate must fail closed. When a Databricks login expired, the gate read
  "cannot reach the registry" as "no champion yet", compared the candidate
  with the base model and, with `--register`, would have made it champion
  without a canary. Now only `RESOURCE_DOES_NOT_EXIST` means "no champion";
  every other registry error stops the gate.
- Promotion in the registry follows the canary, not the gate: the gate gives
  a version the `candidate` alias; `champion` moves only after Argo Rollouts
  promoted it (v2 on 2026-12-06), and the previous one stays as
  `previous_champion`.
