"""RuhrOps API: question -> SQL -> rows.

The small fine-tuned model (k3s, RTX 5060 Ti) answers first. If its SQL is
missing, refused by the guard, fails to run or returns no rows, the question
escalates to the large model (RTX 6000 Ada), when that one is reachable.
Every SQL statement passes the same guard the evaluation gate uses, and runs
on a read-only DuckDB snapshot with external access disabled.

    ROUTING        cascade (default) | small | large
    SMALL_URL      OpenAI-compatible base URL, e.g. http://vllm-small:8000/v1
    SMALL_MODEL    served model name (default ruhrops-small)
    LARGE_URL      optional; LARGE_MODEL default ruhrops-large
    *_API_KEY or *_API_KEY_FILE
    MODEL_VERSION  registry version of the small model, a label on every metric
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import duckdb
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from prometheus_client import CollectorRegistry, Counter, Histogram, make_asgi_app
from pydantic import BaseModel, Field
from ruhrops_train import sqlsafety
from ruhrops_train.evaluate import extract_sql, run, safe_connection
from ruhrops_train.prompt import messages

MAX_ROWS = 200


@dataclass
class Endpoint:
    name: str  # "small" | "large": the metric label
    url: str
    model: str
    api_key: str | None = None


def endpoint_from_env(prefix: str, default_model: str) -> Endpoint | None:
    url = os.environ.get(f"{prefix}_URL")
    if not url:
        return None
    key = (os.environ.get(f"{prefix}_API_KEY") or "").strip()  # secrets made from files often end in \n
    if not key and (f := os.environ.get(f"{prefix}_API_KEY_FILE")) and Path(f).exists():
        key = Path(f).read_text().strip()
    return Endpoint(prefix.lower(), url.rstrip("/"), os.environ.get(f"{prefix}_MODEL", default_model), key)


@dataclass
class Config:
    small: Endpoint | None
    large: Endpoint | None
    db_path: Path
    schema_ddl: str
    routing: str = "cascade"
    model_version: str = "base"
    timeout_s: float = 60.0
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> Config:
        from ruhrops_train.schema import DB_PATH, ddl

        return cls(small=endpoint_from_env("SMALL", "ruhrops-small"),
                   large=endpoint_from_env("LARGE", "ruhrops-large"),
                   db_path=DB_PATH, schema_ddl=ddl(),
                   routing=os.environ.get("ROUTING", "cascade"),
                   model_version=os.environ.get("MODEL_VERSION", "base"))  # fmt: skip


class Ask(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    route: str | None = Field(None, pattern="^(cascade|small|large)$")


class Answer(BaseModel):
    release: str  # MODEL_VERSION of the API pod that answered (canary or stable)
    question: str
    sql: str
    columns: list[str]
    rows: list[list]
    truncated: bool
    model: str
    model_version: str
    escalated: bool
    attempts: list[dict]
    seconds: float


def execute(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[str, list[str], list[tuple]]:
    """Outcome, columns, rows. Outcomes match the evaluation report where they overlap."""
    if not sql:
        return "empty", [], []
    try:
        sqlsafety.check(sql)
    except sqlsafety.UnsafeSQL as e:
        msg = str(e)
        return ("syntax" if msg.startswith("syntax") else
                "wrong_schema_ref" if msg.startswith("unknown table") else "unsafe"), [], []  # fmt: skip
    cur = con.cursor()
    try:
        rows = run(cur, sql)
        cols = [d[0] for d in cur.description or []]
    except duckdb.InterruptException:
        return "timeout", [], []
    except (duckdb.CatalogException, duckdb.BinderException):
        return "wrong_schema_ref", [], []
    except duckdb.ParserException:
        return "syntax", [], []
    except duckdb.Error:
        return "exec_error", [], []
    finally:
        cur.close()
    return ("ok" if rows else "no_rows"), cols, rows


def create_app(
    cfg: Config | None = None, chat: Callable[[Endpoint, list[dict]], str] | None = None
) -> FastAPI:
    cfg = cfg or Config.from_env()
    con = safe_connection(cfg.db_path)
    client = httpx.Client(timeout=cfg.timeout_s)

    def http_chat(ep: Endpoint, conv: list[dict]) -> str:
        r = client.post(f"{ep.url}/chat/completions",
                        headers={"Authorization": f"Bearer {ep.api_key or 'none'}"},
                        json={"model": ep.model, "messages": conv, "temperature": 0.0, "max_tokens": 256})  # fmt: skip
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    chat = chat or http_chat
    reg = CollectorRegistry()
    m_attempts = Counter("ruhrops_model_requests", "Model attempts by outcome",
                         ["model", "outcome", "version"], registry=reg)  # fmt: skip
    m_answers = Counter(
        "ruhrops_answers", "Final answers", ["final_model", "status", "version"], registry=reg
    )
    m_escal = Counter(
        "ruhrops_escalations", "Escalations to the large model", ["reason", "version"], registry=reg
    )
    m_model_s = Histogram("ruhrops_model_seconds", "Model call latency", ["model", "version"], registry=reg,
                          buckets=(0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 30))  # fmt: skip
    m_total_s = Histogram("ruhrops_request_seconds", "End-to-end latency", ["version"], registry=reg,
                          buckets=(0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10, 30))  # fmt: skip

    app = FastAPI(title="RuhrOps", version="0.1.0")
    app.mount("/metrics", make_asgi_app(registry=reg))
    v = cfg.model_version

    def plan(route: str) -> list[Endpoint]:
        order = {"small": [cfg.small], "large": [cfg.large], "cascade": [cfg.small, cfg.large]}[route]
        return [e for e in order if e is not None]

    @app.post("/v1/ask", response_model=Answer)
    def ask(req: Ask):
        t0 = time.perf_counter()
        route = req.route or cfg.routing
        eps = plan(route)
        if not eps:
            raise HTTPException(503, f"no model configured for route {route!r}")
        conv = messages(req.question, cfg.schema_ddl)
        attempts, fallback = [], None
        for i, ep in enumerate(eps):
            if i > 0:
                m_escal.labels(attempts[-1]["outcome"], v).inc()
            t = time.perf_counter()
            try:
                text = chat(ep, conv)
            except httpx.HTTPError as e:
                attempts.append({"model": ep.name, "outcome": "model_unavailable", "error": type(e).__name__})
                m_attempts.labels(ep.name, "model_unavailable", v).inc()
                continue
            m_model_s.labels(ep.name, v).observe(time.perf_counter() - t)
            sql = extract_sql(text)
            outcome, cols, rows = execute(con, sql)
            m_attempts.labels(ep.name, outcome, v).inc()
            attempts.append({"model": ep.name, "outcome": outcome, "sql": sql})
            result = (ep, sql, cols, rows)
            if outcome == "ok":
                fallback = result
                break
            if outcome == "no_rows" and fallback is None:  # valid, but worth a second opinion
                fallback = result
        seconds = time.perf_counter() - t0
        m_total_s.labels(v).observe(seconds)
        if fallback is None:
            m_answers.labels("none", "failed", v).inc()
            return JSONResponse(status_code=422, content={"detail": "no model produced runnable SQL",
                                                          "release": v, "attempts": attempts})  # fmt: skip
        ep, sql, cols, rows = fallback
        m_answers.labels(ep.name, "ok", v).inc()
        return Answer(release=v, question=req.question, sql=sql, columns=cols,
                      rows=[[_json(x) for x in r] for r in rows[:MAX_ROWS]], truncated=len(rows) > MAX_ROWS,
                      model=ep.name, model_version=v if ep.name == "small" else ep.model,
                      escalated=ep is not eps[0], attempts=attempts, seconds=round(seconds, 3))  # fmt: skip

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/readyz")
    def readyz():
        """Ready when the database answers and the first model of the default route is reachable."""
        con.cursor().execute("SELECT 1").fetchall()
        eps = plan(cfg.routing)
        if not eps:
            raise HTTPException(503, "no model configured")
        try:
            r = client.get(f"{eps[0].url}/models", timeout=3,
                           headers={"Authorization": f"Bearer {eps[0].api_key or 'none'}"})  # fmt: skip
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise HTTPException(503, f"{eps[0].name} model unreachable: {type(e).__name__}") from e
        return {"ok": True, "model_version": v}

    @app.get("/v1/info")
    def info():
        lo, hi = con.cursor().execute("SELECT min(date), max(date) FROM energy_daily").fetchone()
        return {"routing": cfg.routing, "model_version": v, "data_from": str(lo), "data_to": str(hi),
                "models": {e.name: e.model for e in (cfg.small, cfg.large) if e}}  # fmt: skip

    return app


def _json(x):
    if x is None or isinstance(x, (int, float, str, bool)):
        return x
    return float(x) if isinstance(x, Decimal) else str(x)


def main() -> None:
    import uvicorn

    uvicorn.run(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")),
                log_level="info", access_log=False)  # fmt: skip


if __name__ == "__main__":
    main()
