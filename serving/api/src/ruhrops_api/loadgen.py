"""Load generator with golden questions (synthetic monitoring).

Sends questions with known answers through the public gateway and counts, per
API release, how many came back correct. "The SQL ran" says nothing about
whether it answered the question: a model trained on shuffled labels runs 100 %
of the time and is right 0 % of the time. The canary analysis uses this
accuracy, measured on live traffic through the real gateway and split.

    TARGET=http://envoy-public.envoy-gateway-system/v1/ask API_KEY=... RPS=2 \\
    PROBES=/probes/probes.jsonl python -m ruhrops_api.loadgen
"""

from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path

import httpx
from prometheus_client import Counter, Histogram, start_http_server
from ruhrops_train.evaluate import _norm, results_match

ANSWERS = Counter("ruhrops_probe_answers", "Golden questions answered", ["release", "correct", "split"])
SECONDS = Histogram("ruhrops_probe_seconds", "Golden question latency as a client sees it", ["release"],
                    buckets=(0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 30))  # fmt: skip
ERRORS = Counter("ruhrops_probe_errors", "Requests without an API answer", ["kind"])


def is_correct(probe: dict, body: dict) -> bool:
    rows = body.get("rows")
    if rows is None:
        return False
    expected = [tuple(r) for r in probe["expected"]]
    return results_match(expected, [tuple(_norm(v) for v in r) for r in rows], probe["ordered"])


def main() -> None:
    probes = [
        json.loads(x) for x in Path(os.environ.get("PROBES", "/probes/probes.jsonl")).read_text().splitlines()
    ]
    url, key, rps = os.environ["TARGET"], os.environ["API_KEY"].strip(), float(os.environ.get("RPS", "1"))
    start_http_server(int(os.environ.get("METRICS_PORT", "9100")))
    client = httpx.Client(timeout=60, trust_env=False)
    rng = random.Random()
    while True:
        t0 = time.time()
        p = rng.choice(probes)
        try:
            r = client.post(url, json={"question": p["question"]}, headers={"x-api-key": key})
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            release = body.get("release")
            if release is None:
                ERRORS.labels(f"http_{r.status_code}").inc()
            else:
                ANSWERS.labels(release, str(is_correct(p, body)).lower(), p["split"]).inc()
                SECONDS.labels(release).observe(time.time() - t0)
        except (httpx.HTTPError, ValueError) as e:
            ERRORS.labels(type(e).__name__).inc()
        time.sleep(max(0.0, 1 / rps - (time.time() - t0)))


if __name__ == "__main__":
    main()
