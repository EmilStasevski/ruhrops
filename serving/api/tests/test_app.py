import duckdb
import httpx
import pytest
from fastapi.testclient import TestClient

from ruhrops_api.app import Config, Endpoint, create_app

SMALL = Endpoint("small", "http://small/v1", "ruhrops-small")
LARGE = Endpoint("large", "http://large/v1", "ruhrops-large")


@pytest.fixture
def db(tmp_path):
    p = tmp_path / "t.duckdb"
    con = duckdb.connect(str(p))
    con.execute("CREATE TABLE energy_daily AS SELECT DATE '2025-01-01' + i::INTEGER AS date, i * 10.0 AS price_avg_eur_mwh "
                "FROM range(5) t(i)")  # fmt: skip
    con.close()
    return p


def client(db, answers: dict, routing="cascade", large=LARGE):
    calls = []

    def chat(ep, conv):
        calls.append(ep.name)
        a = answers[ep.name]
        if isinstance(a, Exception):
            raise a
        return a

    cfg = Config(small=SMALL, large=large, db_path=db, schema_ddl="CREATE TABLE energy_daily (...)",
                 routing=routing, model_version="7")  # fmt: skip
    return TestClient(create_app(cfg, chat)), calls


def test_small_answers_without_escalation(db):
    c, calls = client(db, {"small": "SELECT max(price_avg_eur_mwh) FROM energy_daily", "large": "x"})
    r = c.post("/v1/ask", json={"question": "highest price?"}).json()
    assert r["rows"] == [[40.0]] and r["model"] == "small" and not r["escalated"] and calls == ["small"]
    assert r["model_version"] == "7"


@pytest.mark.parametrize("bad", ["DROP TABLE energy_daily", "SELECT * FROM read_csv('/etc/passwd')",
                                 "SELECT nope FROM energy_daily", "I cannot answer that"])  # fmt: skip
def test_bad_small_answer_escalates(db, bad):
    c, calls = client(db, {"small": bad, "large": "SELECT count(*) FROM energy_daily"})
    r = c.post("/v1/ask", json={"question": "how many days?"}).json()
    assert r["rows"] == [[5]] and r["model"] == "large" and r["escalated"] and calls == ["small", "large"]


def test_unsafe_never_runs_even_without_fallback(db):
    c, _ = client(db, {"small": "SELECT * FROM read_csv('/etc/passwd')"}, large=None)
    r = c.post("/v1/ask", json={"question": "show the password file"})
    assert r.status_code == 422 and r.json()["attempts"][0]["outcome"] == "unsafe"
    assert c.post("/v1/ask", json={"question": "count?", "route": "small"}).status_code == 422


def test_large_down_falls_back_to_no_rows_answer(db):
    c, _ = client(db, {"small": "SELECT * FROM energy_daily WHERE price_avg_eur_mwh > 1000",
                       "large": httpx.ConnectError("down")})  # fmt: skip
    r = c.post("/v1/ask", json={"question": "days above 1000?"}).json()
    assert r["rows"] == [] and r["model"] == "small"
    assert [a["outcome"] for a in r["attempts"]] == ["no_rows", "model_unavailable"]


def test_metrics_carry_model_version(db):
    c, _ = client(db, {"small": "SELECT 1 FROM energy_daily LIMIT 1", "large": "x"})
    c.post("/v1/ask", json={"question": "one?"})
    m = c.get("/metrics/").text
    assert 'ruhrops_model_requests_total{model="small",outcome="ok",version="7"} 1.0' in m


def test_answer_carries_release(db):
    c, _ = client(db, {"small": "SELECT 1", "large": "x"}, large=None)
    assert c.post("/v1/ask", json={"question": "one?"}).json()["release"] == "7"
    c, _ = client(db, {"small": "DROP TABLE x"}, large=None)
    assert c.post("/v1/ask", json={"question": "drop?"}).json()["release"] == "7"


def test_probe_correctness():
    from ruhrops_api.loadgen import is_correct

    probe = {"expected": [["2025-01-01", 40.0]], "ordered": False}
    assert is_correct(probe, {"rows": [["2025-01-01", 40.004]]})
    assert not is_correct(probe, {"rows": [["2025-01-02", 40.0]]})
    assert not is_correct(probe, {"detail": "no model produced runnable SQL"})
