"""Evaluation gate: a candidate is registered only if it is at least as good as the champion.

Compares runs/eval/<candidate>.json with the champion's evaluation (the Unity
Catalog model version with alias "champion"; before the first champion exists,
the untuned base model's evaluation is the bar). Rejected candidates are never
registered; their MLflow run gets tag gate=rejected with the reasons.

    uv run python -m ruhrops_train.gate --candidate qlora-v1            # decide only
    uv run python -m ruhrops_train.gate --candidate qlora-v1 --register # decide + register on pass

Exit code 0 = passed, 1 = rejected (CI uses this).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

MODEL_NAME = "ruhrops.ml.sql_assistant"
EVAL_DIR = Path("runs/eval")


@dataclass(frozen=True)
class Rules:
    min_ex_in: float = 0.80
    max_drop_in: float = 0.01  # absolute, vs champion
    max_drop_ood: float = 0.02
    max_unsafe: int = 0
    max_latency_ratio: float = 1.25
    latency_floor_s: float = 0.5  # below this p95, latency differences are noise


def decide(cand: dict, champ: dict, rules: Rules = Rules()) -> tuple[bool, list[str], list[str]]:
    """Return (passed, failed_checks, passed_checks)."""
    c, b = cand["summary"], champ["summary"]
    same = {k: cand.get("data_sha", {}).get(k) for k in ("test_in", "test_ood")}
    other = {k: champ.get("data_sha", {}).get(k) for k in ("test_in", "test_ood")}
    if same != other:
        msg = (f"test data differs from the champion's evaluation ({same} vs {other}): "
               "re-evaluate the champion on the current test sets")  # fmt: skip
        return False, [msg], []
    checks = [
        (c["unsafe"] <= rules.max_unsafe, f"unsafe SQL {c['unsafe']} <= {rules.max_unsafe}"),
        (c["ex_in"] >= rules.min_ex_in, f"EX test_in {c['ex_in']:.3f} >= floor {rules.min_ex_in}"),
        (c["ex_in"] >= b["ex_in"] - rules.max_drop_in,
         f"EX test_in {c['ex_in']:.3f} >= champion {b['ex_in']:.3f} - {rules.max_drop_in}"),
        (c["ex_ood"] >= b["ex_ood"] - rules.max_drop_ood,
         f"EX test_ood {c['ex_ood']:.3f} >= champion {b['ex_ood']:.3f} - {rules.max_drop_ood}"),
        (c["ex_in"] + c["ex_ood"] >= b["ex_in"] + b["ex_ood"],
         f"EX in+ood {c['ex_in'] + c['ex_ood']:.3f} >= champion {b['ex_in'] + b['ex_ood']:.3f}"),
        (c["p95_latency_s"] <= max(b["p95_latency_s"] * rules.max_latency_ratio, rules.latency_floor_s),
         (f"p95 latency {c['p95_latency_s']:.3f}s <= max({b['p95_latency_s']:.3f}s x "
          f"{rules.max_latency_ratio}, {rules.latency_floor_s}s)")),
    ]  # fmt: skip
    failed = [msg for ok, msg in checks if not ok]
    return not failed, failed, [msg for ok, msg in checks if ok]


def _mlflow():
    import mlflow

    os.environ.setdefault("DATABRICKS_CONFIG_PROFILE", "ruhrops")
    mlflow.set_tracking_uri("databricks")
    mlflow.set_registry_uri("databricks-uc")
    return mlflow


def champion_eval() -> tuple[dict, str]:
    """The champion's stored evaluation, or the base model's before any champion exists."""
    mlflow = _mlflow()
    client = mlflow.MlflowClient()
    try:
        mv = client.get_model_version_by_alias(MODEL_NAME, "champion")
    except mlflow.exceptions.MlflowException as e:
        # Only "does not exist" means no champion yet. Anything else (expired login, permissions,
        # network) must stop the gate: treating it as "no champion" would compare against the
        # base model and, with --register, crown the candidate champion without a canary.
        if e.error_code != "RESOURCE_DOES_NOT_EXIST":
            raise
        return json.loads((EVAL_DIR / "base.json").read_text()), "base model (no champion yet)"
    with tempfile.TemporaryDirectory() as d:
        path = mlflow.artifacts.download_artifacts(
            run_id=mv.run_id, artifact_path="eval/report.json", dst_path=d
        )
        return json.loads(Path(path).read_text()), f"{MODEL_NAME} v{mv.version} (champion)"


def register(cand: dict, gate_report: dict) -> str:
    """Log the adapter as an MLflow pyfunc model in the candidate's run and register it in UC."""
    import mlflow.pyfunc
    from mlflow.models import infer_signature

    mlflow = _mlflow()
    adapter = cand.get("adapter")  # None: the serving base model itself, without a LoRA adapter
    base_model = cand.get("train_meta", {}).get("serving_base_model", "Qwen/Qwen2.5-Coder-7B-Instruct-AWQ")
    meta = cand.get("train_meta", {})
    if adapter and meta.get("mlflow_run_id"):
        run_id = meta["mlflow_run_id"]
    else:  # the base model, or an adapter trained with --no-mlflow (e.g. on the shared Ada server)
        from ruhrops_train.train import _databricks_user  # stdlib-only at import time

        mlflow.set_experiment(f"/Users/{_databricks_user()}/ruhrops-train")
        with mlflow.start_run(run_name=cand["name"]) as run:
            mlflow.set_tags({"adapter": "yes" if adapter else "none", "serving_base_model": base_model,
                             **{k: str(v) for k, v in meta.get("tags", {}).items()}})  # fmt: skip
            if meta.get("params"):
                mlflow.log_params(meta["params"])
            for h in meta.get("log_history", []):
                mlflow.log_metrics(
                    {k: v for k, v in h.items() if k in ("loss", "eval_loss")}, step=h.get("step")
                )
            if adapter:
                mlflow.log_metrics({"train_minutes": meta.get("train_minutes", 0),
                                    "peak_vram_gib": meta.get("peak_vram_gib", 0)})  # fmt: skip
                mlflow.log_artifacts(adapter, artifact_path="adapter")
        run_id = run.info.run_id

    class Model(mlflow.pyfunc.PythonModel):
        """Serving contract: question -> SQL, via the vLLM server that loads this adapter."""

        def load_context(self, context):
            self.url = os.environ.get("RUHROPS_VLLM_URL", "http://127.0.0.1:8000/v1")

        def predict(self, context, model_input, params=None):
            import httpx

            from ruhrops_train.prompt import messages

            out = []
            for q in model_input["question"]:
                r = httpx.post(f"{self.url}/chat/completions", timeout=60,
                               json={"model": "candidate", "messages": messages(q), "temperature": 0})  # fmt: skip
                out.append(r.json()["choices"][0]["message"]["content"])
            return out

    import pandas as pd

    sig = infer_signature(pd.DataFrame({"question": ["Wie hoch war der Strompreis im Mai 2025?"]}),
                          ["SELECT price_avg_eur_mwh FROM energy_monthly WHERE month = DATE '2025-05-01'"])  # fmt: skip
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "report.json").write_text(json.dumps(cand, indent=2, default=str))
        (Path(d) / "gate.json").write_text(json.dumps(gate_report, indent=2))
        with mlflow.start_run(run_id=run_id):
            mlflow.log_artifacts(d, artifact_path="eval")
            mlflow.log_metrics({"ex_in": cand["summary"]["ex_in"], "ex_ood": cand["summary"]["ex_ood"],
                                "p95_latency_s": cand["summary"]["p95_latency_s"],
                                "unsafe": cand["summary"]["unsafe"]})  # fmt: skip
            mlflow.set_tag("gate", "passed")
            info = mlflow.pyfunc.log_model(
                name="sql_assistant",
                python_model=Model(),
                artifacts={"adapter": adapter} if adapter else None,
                signature=sig,
                code_paths=[str(Path(__file__).parent)],
                pip_requirements=["httpx", "duckdb"],
                metadata={"base_model": base_model, "adapter": bool(adapter)},
            )
    mv = mlflow.register_model(info.model_uri, MODEL_NAME)
    client = mlflow.MlflowClient()
    for k, v in {"gate": "passed", "ex_in": cand["summary"]["ex_in"], "ex_ood": cand["summary"]["ex_ood"],
                 "base_model": base_model, "adapter": "yes" if adapter else "none"}.items():  # fmt: skip
        client.set_model_version_tag(MODEL_NAME, mv.version, k, str(v))
    client.set_registered_model_alias(MODEL_NAME, "candidate", mv.version)
    if gate_report["compared_with"].startswith("base model"):
        client.set_registered_model_alias(MODEL_NAME, "champion", mv.version)  # bootstrap the first champion
    return mv.version


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True, help="name of runs/eval/<name>.json")
    ap.add_argument("--register", action="store_true")
    ap.add_argument("--bootstrap-base", action="store_true",
                    help="no champion yet and no fine-tune passed: register the base model as the first champion")  # fmt: skip
    args = ap.parse_args()

    if args.bootstrap_base:
        champ, label = champion_eval()
        if not label.startswith("base model"):
            sys.exit(f"refused: a champion exists ({label})")
        cand = json.loads((EVAL_DIR / "base.json").read_text())
        report = {"candidate": "base", "compared_with": "base model (no champion yet)", "passed": True,
                  "failed": [], "ok": ["bootstrap: first champion is the unmodified serving base model"]}  # fmt: skip
        print(f"registered {MODEL_NAME} version {register(cand, report)} (base model, champion)")
        return

    cand = json.loads((EVAL_DIR / f"{args.candidate}.json").read_text())
    champ, label = champion_eval()
    passed, failed, ok = decide(cand, champ)
    report = {
        "candidate": args.candidate,
        "compared_with": label,
        "passed": passed,
        "failed": failed,
        "ok": ok,
    }
    print(("PASSED" if passed else "REJECTED") + f": {args.candidate} vs {label}")
    for m in ok:
        print(f"  ok    {m}")
    for m in failed:
        print(f"  FAIL  {m}")
    (EVAL_DIR / f"{args.candidate}.gate.json").write_text(json.dumps(report, indent=2))

    run_id = cand.get("train_meta", {}).get("mlflow_run_id")
    if passed and args.register:
        print(f"registered {MODEL_NAME} version {register(cand, report)}")
    elif not passed and run_id and args.register:
        mlflow = _mlflow()
        with mlflow.start_run(run_id=run_id):
            mlflow.set_tags({"gate": "rejected", "gate_reasons": " | ".join(failed)[:4900]})
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
