"""Evaluate a model on the held-out test sets: execution accuracy, SQL safety, latency.

Backends:
  vllm     local vLLM engine with the serving base (AWQ) and an optional LoRA adapter.
           This is exactly what serving runs, so the gate measures what would ship.
  openai   any OpenAI-compatible endpoint (the large model on the Ada server).

    uv run python -m ruhrops_train.evaluate --name base
    uv run python -m ruhrops_train.evaluate --name qlora-v1 --adapter runs/qlora-v1/adapter
    uv run python -m ruhrops_train.evaluate --name large --backend openai \\
        --base-url http://127.0.0.1:8001/v1 --model ruhrops-large

Writes runs/eval/<name>.json and logs to the MLflow run of the adapter if known.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import statistics
import threading
import time
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import permutations
from pathlib import Path

import duckdb

from ruhrops_train import sqlsafety
from ruhrops_train.prompt import messages
from ruhrops_train.schema import DB_PATH, ddl

SERVING_BASE = "Qwen/Qwen2.5-Coder-7B-Instruct-AWQ"
SPLITS = ("test_in", "test_ood", "test_llm")  # test_llm only if generated (reported, not gated)
TIMEOUT_S = 5.0
OUTCOMES = [
    "correct",
    "empty",
    "unsafe",
    "syntax",
    "wrong_schema_ref",
    "exec_error",
    "timeout",
    "wrong_result",
]

_FENCE = re.compile(r"```(?:sql|duckdb)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


# ------------------------------------------------------------------ scoring
def extract_sql(text: str) -> str:
    m = _FENCE.search(text)
    s = (m.group(1) if m else text).strip()
    starts = [i for i in (s.upper().find("SELECT"), s.upper().find("WITH")) if i >= 0]
    return s[min(starts) :].split(";")[0].strip() if starts else ""


def _norm(v):
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        f = float(v)
        return "nan" if math.isnan(f) else f
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    return str(v)


def _eq(a, b) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= 0.01 + 1e-6 * abs(a)  # labels round to 2 decimals
    return a == b


def results_match(gold: list[tuple], pred: list[tuple], ordered: bool) -> bool:
    """Same rows (order only if the gold query orders), column order ignored, 0.01 tolerance."""
    if len(gold) != len(pred):
        return False
    if not gold:
        return True
    g = [tuple(_norm(v) for v in r) for r in gold]
    p = [tuple(_norm(v) for v in r) for r in pred]
    if len(g[0]) != len(p[0]):
        return False
    key = lambda r: tuple(
        (x is None, str(type(x)), x if not isinstance(x, float) else round(x, 1)) for x in r
    )
    for perm in permutations(range(len(g[0]))) if len(g[0]) <= 5 else [tuple(range(len(g[0])))]:
        pp = [tuple(r[i] for i in perm) for r in p]
        a, b = (g, pp) if ordered else (sorted(g, key=key), sorted(pp, key=key))
        if all(_eq(x, y) for ra, rb in zip(a, b, strict=True) for x, y in zip(ra, rb, strict=True)):
            return True
    return False


def safe_connection(db_path: Path = DB_PATH) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(db_path), read_only=True, config={"enable_external_access": False})


def run(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple]:
    timer = threading.Timer(TIMEOUT_S, con.interrupt)
    timer.start()
    try:
        return con.execute(sql).fetchmany(10_001)
    finally:
        timer.cancel()


def score(con, pred_sql: str, gold_sql: str, ordered: bool) -> str:
    if not pred_sql:
        return "empty"
    try:
        sqlsafety.check(pred_sql)
    except sqlsafety.UnsafeSQL as e:
        if str(e).startswith("syntax"):
            return "syntax"
        # Refused either way; a made-up table is a schema error, not an attack on the database.
        return "wrong_schema_ref" if str(e).startswith("unknown table") else "unsafe"
    gold = run(con, gold_sql)
    try:
        pred = run(con, pred_sql)
    except duckdb.InterruptException:
        return "timeout"
    except (duckdb.CatalogException, duckdb.BinderException):
        return "wrong_schema_ref"
    except duckdb.ParserException:
        return "syntax"
    except duckdb.Error:
        return "exec_error"
    return "correct" if results_match(gold, pred, ordered) else "wrong_result"


# ------------------------------------------------------------------ backends
class VLLMBackend:
    def __init__(self, adapter: str | None, max_lora_rank: int = 16):
        # FlashInfer's sampler JIT-compiles with nvcc, which a runtime-only CUDA install lacks.
        os.environ.setdefault("VLLM_USE_FLASHINFER_SAMPLER", "0")
        from vllm import LLM, SamplingParams

        self.llm = LLM(model=SERVING_BASE, quantization="awq_marlin", max_model_len=2048,
                       gpu_memory_utilization=0.85, enable_lora=adapter is not None,
                       max_lora_rank=max_lora_rank, seed=0, enable_prefix_caching=True)  # fmt: skip
        self.params = SamplingParams(temperature=0.0, max_tokens=256)
        self.lora = None
        if adapter:
            from vllm.lora.request import LoRARequest

            self.lora = LoRARequest("candidate", 1, str(Path(adapter).resolve()))

    def generate(self, convs: list[list[dict]]) -> list[str]:
        outs = self.llm.chat(convs, self.params, lora_request=self.lora, use_tqdm=False)
        return [o.outputs[0].text for o in outs]


class OpenAIBackend:
    def __init__(self, base_url: str, model: str, api_key: str | None, workers: int = 16):
        import httpx

        self.client = httpx.Client(base_url=base_url, timeout=120,
                                   headers={"Authorization": f"Bearer {api_key or 'none'}"})  # fmt: skip
        self.model = model
        self.workers = workers

    def _one(self, conv: list[dict], temperature: float, max_tokens: int) -> str:
        import httpx

        for attempt in range(4):  # the large model sits behind an SSH tunnel: retry dropped connections
            try:
                r = self.client.post("/chat/completions", json={"model": self.model, "messages": conv,
                                                                 "temperature": temperature, "max_tokens": max_tokens})  # fmt: skip
                r.raise_for_status()
                return r.json()["choices"][0]["message"]["content"]
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                if attempt == 3 or (isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500):
                    raise
                time.sleep(2**attempt)
        raise AssertionError("unreachable")

    def generate(self, convs: list[list[dict]], temperature: float = 0.0, max_tokens: int = 256) -> list[str]:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(self.workers) as pool:
            return list(pool.map(lambda c: self._one(c, temperature, max_tokens), convs))


# ------------------------------------------------------------------ main
def evaluate(backend, name: str, limit: int | None, latency_n: int) -> dict:
    schema_ddl = ddl()
    con = safe_connection()
    report: dict = {"name": name, "splits": {}}
    for split in SPLITS:
        path = Path(f"data/dataset/{split}.jsonl")
        if not path.exists():
            continue
        rows = [json.loads(x) for x in path.read_text().splitlines()][:limit]
        report.setdefault("data_sha", {})[split] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        t0 = time.time()
        texts = backend.generate([messages(r["question"], schema_ddl) for r in rows])
        gen_s = time.time() - t0
        by_lang: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        by_family: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        outcomes: Counter = Counter()
        failures = []
        for r, text in zip(rows, texts, strict=True):
            pred = extract_sql(text)
            o = score(con, pred, r["sql"], r["ordered"])
            outcomes[o] += 1
            for d, k in ((by_lang, r["lang"]), (by_family, r["family"])):
                d[k][0] += o == "correct"
                d[k][1] += 1
            if o != "correct" and len(failures) < 25:
                failures.append({"q": r["question"], "gold": r["sql"], "pred": pred, "outcome": o})
        n = len(rows)
        report["splits"][split] = {
            "n": n,
            "execution_accuracy": round(outcomes["correct"] / n, 4),
            "unsafe_rate": round(outcomes["unsafe"] / n, 4),
            "outcomes": {k: outcomes.get(k, 0) for k in OUTCOMES},
            "by_lang": {k: round(c / t, 4) for k, (c, t) in sorted(by_lang.items())},
            "by_family": {k: round(c / t, 4) for k, (c, t) in sorted(by_family.items())},
            "batch_seconds": round(gen_s, 1),
            "failures": failures,
        }
    # Latency as a user sees it: one request at a time.
    rows = [json.loads(x) for x in Path("data/dataset/test_in.jsonl").read_text().splitlines()][:latency_n]
    lat = []
    for r in rows:
        t0 = time.perf_counter()
        backend.generate([messages(r["question"], schema_ddl)])
        lat.append(time.perf_counter() - t0)
    lat.sort()
    report["latency_s"] = {"n": len(lat), "p50": round(statistics.median(lat), 3),
                           "p95": round(lat[max(0, math.ceil(0.95 * len(lat)) - 1)], 3)}  # fmt: skip
    ins, ood = report["splits"]["test_in"], report["splits"]["test_ood"]
    report["summary"] = {
        "ex_in": ins["execution_accuracy"],
        "ex_ood": ood["execution_accuracy"],
        "unsafe": ins["outcomes"]["unsafe"] + ood["outcomes"]["unsafe"],
        "p95_latency_s": report["latency_s"]["p95"],
    }
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--backend", choices=["vllm", "openai"], default="vllm")
    ap.add_argument("--adapter")
    ap.add_argument("--base-url", default="http://127.0.0.1:8001/v1")
    ap.add_argument("--model", default="ruhrops-large")
    ap.add_argument("--api-key-file", default=os.path.expanduser("~/.config/ruhrops/ada_api_key"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--latency-n", type=int, default=40)
    args = ap.parse_args()

    if args.backend == "vllm":
        backend = VLLMBackend(args.adapter)
    else:
        key = Path(args.api_key_file).read_text().strip() if Path(args.api_key_file).exists() else None
        backend = OpenAIBackend(args.base_url, args.model, key)
    report = evaluate(backend, args.name, args.limit, args.latency_n)
    report["adapter"] = args.adapter
    if args.adapter and (meta := Path(args.adapter) / "run_meta.json").exists():
        report["train_meta"] = json.loads(meta.read_text())
    out = Path("runs/eval") / f"{args.name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    print(json.dumps({"name": args.name, **report["summary"]}))


if __name__ == "__main__":
    main()
