"""QLoRA fine-tune of Qwen2.5-Coder-7B-Instruct on the RuhrOps text-to-SQL data.

Settings follow sqlforge (NF4 4-bit base, LoRA r=16 on all linear layers,
completion-only loss), which reached 99.5 % execution accuracy on its in-domain
test with 6.1 GiB peak VRAM on this GPU.

Logs params, metrics and the adapter to MLflow in Databricks
(experiment /Users/<you>/ruhrops-train). Registration happens only after the
evaluation gate (ruhrops_train.gate), never here.

    uv run python -m ruhrops_train.train --out runs/qlora-v1
    uv run python -m ruhrops_train.train --out runs/bad --corrupt-labels --max-steps 60   # gate demo
    python -m ruhrops_train.train --out runs/qlora-v5 --llm-data --replay --no-mlflow     # shared GPU server

--no-mlflow is for machines that must not hold Databricks credentials (the shared Ada
server): run_meta.json carries params and loss history, and the gate creates the MLflow
run when it registers the adapter.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import random
import subprocess
import time
from importlib.metadata import version
from pathlib import Path

DATA = Path("data/dataset")
BASE_MODEL = "Qwen/Qwen2.5-Coder-7B-Instruct"
SEED = 0


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def load_split(name: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / f"{name}.jsonl").read_text().splitlines()]


def records(rows: list[dict], schema_ddl: str, corrupt: bool = False) -> list[dict]:
    from ruhrops_train.prompt import messages

    sqls = [r["sql"] for r in rows]
    if corrupt:  # deliberately wrong labels: every question paired with another question's SQL
        random.Random(SEED).shuffle(sqls)
    return [
        {"prompt": messages(r["question"], schema_ddl), "completion": [{"role": "assistant", "content": s}]}
        for r, s in zip(rows, sqls, strict=True)
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/qlora")
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--max-steps", type=int, default=-1)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--corrupt-labels", action="store_true", help="train a deliberately bad model")
    ap.add_argument("--replay", action="store_true", help="mix in data/dataset/replay.jsonl (general SQL)")
    ap.add_argument(
        "--per-family", type=int, help="cap template examples per family (less template dominance)"
    )
    ap.add_argument(
        "--llm-data", action="store_true", help="mix in data/dataset/train_llm.jsonl (32B-written)"
    )
    ap.add_argument("--no-mlflow", action="store_true", help="no tracking here; the gate logs the run later")
    args = ap.parse_args()

    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from trl import SFTConfig, SFTTrainer

    from ruhrops_train.schema import ddl

    random.seed(SEED)
    torch.manual_seed(SEED)
    mlflow = None
    if not args.no_mlflow:
        import mlflow

        os.environ.setdefault("DATABRICKS_CONFIG_PROFILE", "ruhrops")
        mlflow.set_tracking_uri("databricks")
        user = os.environ.get("RUHROPS_DATABRICKS_USER") or _databricks_user()
        mlflow.set_experiment(f"/Users/{user}/ruhrops-train")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    schema_ddl = ddl()
    train_rows, val_rows = load_split("train"), load_split("val")
    if args.per_family:
        rng, by_fam = random.Random(SEED), {}
        for r in train_rows:
            by_fam.setdefault(r["family"], []).append(r)
        train_rows = [
            r for rows in by_fam.values() for r in rng.sample(rows, min(len(rows), args.per_family))
        ]
    if args.llm_data:
        train_rows += load_split("train_llm")
    train_recs = records(train_rows, schema_ddl, args.corrupt_labels)
    if args.replay:
        from ruhrops_train.prompt import messages

        replay = [json.loads(x) for x in (DATA / "replay.jsonl").read_text().splitlines()]
        train_recs += [{"prompt": messages(r["question"], r["ddl"]),
                        "completion": [{"role": "assistant", "content": r["sql"]}]} for r in replay]  # fmt: skip
    train_ds = Dataset.from_list(train_recs).shuffle(seed=SEED)
    eval_ds = Dataset.from_list(records(val_rows, schema_ddl))

    tok = AutoTokenizer.from_pretrained(BASE_MODEL)
    model = AutoModelForCausalLM.from_pretrained(
        BASE_MODEL,
        quantization_config=BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
        ),
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
        device_map={"": 0},
    )
    model.config.use_cache = False
    torch.cuda.reset_peak_memory_stats()

    cfg = SFTConfig(
        output_dir=str(out / "checkpoints"),
        run_name=out.name,
        num_train_epochs=args.epochs,
        max_steps=args.max_steps,
        per_device_train_batch_size=2,
        gradient_accumulation_steps=8,
        per_device_eval_batch_size=4,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_steps=0.03,
        bf16=True,
        gradient_checkpointing=True,
        optim="paged_adamw_8bit",
        max_length=1536,
        completion_only_loss=True,
        logging_steps=10,
        eval_strategy="steps",
        eval_steps=50,
        save_strategy="no",
        report_to=[] if mlflow is None else ["mlflow"],
        seed=SEED,
    )
    lora = LoraConfig(r=args.rank, lora_alpha=2 * args.rank, lora_dropout=0.05,
                      target_modules="all-linear", bias="none", task_type="CAUSAL_LM")  # fmt: skip
    git_sha = (
        os.environ.get("RUHROPS_GIT_SHA")
        or subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
        ).stdout.strip()
    )
    params = {"lora_r": args.rank, "lr": args.lr, "epochs": args.epochs, "max_steps": args.max_steps,
              "train_samples": len(train_ds), "n_train": len(train_rows), "replay": args.replay,
              "per_family": args.per_family or 0, "llm_data": args.llm_data,
              "data_train_sha": sha256(DATA / "train.jsonl"), "data_val_sha": sha256(DATA / "val.jsonl"),
              "data_replay_sha": sha256(DATA / "replay.jsonl") if args.replay else "",
              "data_llm_sha": sha256(DATA / "train_llm.jsonl") if args.llm_data else ""}  # fmt: skip
    tags = {
        "base_model": BASE_MODEL,
        "git_sha": git_sha,
        "corrupt_labels": args.corrupt_labels,
        "stage": "trained",
    }

    with mlflow.start_run(run_name=out.name) if mlflow else contextlib.nullcontext() as run:
        if mlflow:
            mlflow.set_tags(tags)
            mlflow.log_params(params)
        trainer = SFTTrainer(model=model, args=cfg, train_dataset=train_ds, eval_dataset=eval_ds,
                             processing_class=tok, peft_config=lora)  # fmt: skip
        t0 = time.time()
        result = trainer.train()
        train_s = time.time() - t0
        final_eval = trainer.evaluate()

        adapter = out / "adapter"
        trainer.model.save_pretrained(adapter)
        tok.save_pretrained(adapter)
        meta = {
            "mlflow_run_id": run.info.run_id if mlflow else None,
            "base_model": BASE_MODEL,
            "serving_base_model": "Qwen/Qwen2.5-Coder-7B-Instruct-AWQ",
            "git_sha": git_sha,
            "corrupt_labels": args.corrupt_labels,
            "steps": trainer.state.global_step,
            "train_samples": len(train_ds),
            "train_loss": round(result.training_loss, 5),
            "eval_loss": round(final_eval["eval_loss"], 5),
            "train_minutes": round(train_s / 60, 1),
            "peak_vram_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2),
            "gpu": torch.cuda.get_device_name(0),
            "params": params,
            "tags": tags,
            "log_history": trainer.state.log_history,
            "versions": {p: version(p) for p in ("torch", "transformers", "peft", "trl", "bitsandbytes")},
        }
        (adapter / "run_meta.json").write_text(json.dumps(meta, indent=2))
        if mlflow:
            mlflow.log_metrics({"final_eval_loss": meta["eval_loss"], "train_minutes": meta["train_minutes"],
                                "peak_vram_gib": meta["peak_vram_gib"]})  # fmt: skip
            mlflow.log_artifacts(str(adapter), artifact_path="adapter")
    print(json.dumps({k: v for k, v in meta.items() if k != "log_history"}, indent=2))


def _databricks_user() -> str:
    from databricks.sdk import WorkspaceClient

    return (
        WorkspaceClient(profile=os.environ.get("DATABRICKS_CONFIG_PROFILE", "ruhrops"))
        .current_user.me()
        .user_name
    )


if __name__ == "__main__":
    main()
