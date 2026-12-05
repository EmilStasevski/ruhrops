"""Golden questions for the load generator: question + expected result rows.

The canary's live accuracy is measured on these (synthetic monitoring), since
"the SQL ran" says nothing about whether it answered the question.

    cd training && uv run python ../scripts/make_probes.py
"""

import json
import random
from pathlib import Path

from ruhrops_train.evaluate import _norm, run, safe_connection

OUT = Path(__file__).resolve().parents[1] / "deploy/charts/ruhrops-api/files/probes.jsonl"
rows = []
for split in ("test_in", "test_ood"):
    rows += [json.loads(x) for x in Path(f"data/dataset/{split}.jsonl").read_text().splitlines()]
random.Random(1).shuffle(rows)
con = safe_connection()
with OUT.open("w") as f:
    for r in rows[:200]:
        expected = [[_norm(v) for v in row] for row in run(con, r["sql"])]
        f.write(json.dumps({"question": r["question"], "expected": expected, "ordered": r["ordered"],
                            "split": "in" if r["family"] not in ("hour_profile", "weekend_price", "best_month",
                                                                 "month_diff") else "ood"},
                           ensure_ascii=False) + "\n")  # fmt: skip
print(OUT, sum(1 for _ in OUT.open()))
