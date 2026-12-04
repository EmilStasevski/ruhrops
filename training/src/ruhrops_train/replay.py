"""General text-to-SQL replay data against catastrophic forgetting.

Fine-tuning only on RuhrOps templates taught the model the templates and erased
its own ability to compose new query shapes (qlora-v1/v2: test_ood fell from
37 % to 10-17 %). Mixing in general text-to-SQL examples keeps that ability.

Source: b-mc2/sql-create-context (CC BY 4.0; WikiSQL + Spider with CREATE TABLE
context). We keep examples whose SQL composes: GROUP BY, subqueries, JOIN,
HAVING, ORDER BY + LIMIT. Used for training only, never for evaluation.

    uv run python -m ruhrops_train.replay --n 2000
"""

from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

OUT = Path("data/dataset/replay.jsonl")
COMPOSES = re.compile(r"GROUP BY|\(\s*SELECT|ORDER BY .* LIMIT|\bHAVING\b|\bJOIN\b", re.IGNORECASE)
DQ_STRING = re.compile(r'"([^"]*)"')


def to_duckdb_literals(sql: str) -> str:
    """The source quotes values with "..." (SQLite); in DuckDB that is an identifier."""
    return DQ_STRING.sub(lambda m: "'" + m.group(1).replace("'", "''") + "'", sql)


def composes(sql: str) -> bool:
    """Judge the query's structure, not the contents of its string values."""
    return bool(COMPOSES.search(re.sub(r"'[^']*'", "''", to_duckdb_literals(sql))))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    from datasets import load_dataset

    ds = load_dataset("b-mc2/sql-create-context", split="train")
    rows = [r for r in ds if composes(r["answer"]) and len(r["context"]) < 1500]
    random.Random(args.seed).shuffle(rows)
    keep = rows[: args.n]
    OUT.write_text("".join(
        json.dumps({"question": r["question"], "ddl": r["context"], "sql": to_duckdb_literals(r["answer"])}) + "\n" for r in keep
    ))  # fmt: skip
    print(json.dumps({"source_rows": len(ds), "composing": len(rows), "kept": len(keep)}))


if __name__ == "__main__":
    main()
