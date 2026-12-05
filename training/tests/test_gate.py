from ruhrops_train.gate import decide


def rep(ex_in, ex_ood, unsafe=0, p95=0.4):
    return {
        "summary": {"ex_in": ex_in, "ex_ood": ex_ood, "unsafe": unsafe, "p95_latency_s": p95},
        "data_sha": {"test_in": "a", "test_ood": "b"},
    }


CHAMP = rep(0.95, 0.80)


def test_better_model_passes():
    ok, failed, _ = decide(rep(0.97, 0.85), CHAMP)
    assert ok and not failed


def test_worse_in_domain_rejected():
    ok, failed, _ = decide(rep(0.90, 0.85), CHAMP)
    assert not ok and any("test_in" in f for f in failed)


def test_any_unsafe_sql_rejected():
    ok, failed, _ = decide(rep(0.99, 0.99, unsafe=1), CHAMP)
    assert not ok and any("unsafe" in f for f in failed)


def test_latency_regression_rejected_but_small_latency_is_noise():
    assert not decide(rep(0.96, 0.81, p95=2.0), rep(0.95, 0.80, p95=1.0))[0]
    assert decide(rep(0.96, 0.81, p95=0.45), rep(0.95, 0.80, p95=0.2))[0]


def test_trading_ood_for_in_domain_within_tolerance_but_net_loss_rejected():
    ok, failed, _ = decide(rep(0.955, 0.785), CHAMP)  # ood -1.5 pt, net -1 pt
    assert not ok and any("in+ood" in f for f in failed)


def test_floor_applies_even_without_champion_bar():
    ok, failed, _ = decide(rep(0.70, 0.90), rep(0.50, 0.50))
    assert not ok and any("floor" in f for f in failed)


def test_different_test_data_never_compared():
    cand = rep(0.99, 0.99)
    cand["data_sha"] = {"test_in": "x", "test_ood": "b"}
    ok, failed, _ = decide(cand, CHAMP)
    assert not ok and "re-evaluate" in failed[0]


def test_registry_error_is_not_no_champion(monkeypatch):
    """An auth or network error must stop the gate, not silently compare against the base model."""
    import mlflow
    import pytest
    from mlflow.exceptions import MlflowException
    from mlflow.protos import databricks_pb2

    from ruhrops_train import gate

    class Client:
        def get_model_version_by_alias(self, *_):
            raise MlflowException("token expired", error_code=databricks_pb2.PERMISSION_DENIED)

    monkeypatch.setattr(gate, "_mlflow", lambda: mlflow)
    monkeypatch.setattr(mlflow, "MlflowClient", Client)
    with pytest.raises(MlflowException):
        gate.champion_eval()


def test_missing_alias_means_no_champion(monkeypatch, tmp_path):
    import mlflow
    from mlflow.exceptions import MlflowException
    from mlflow.protos import databricks_pb2

    from ruhrops_train import gate

    class Client:
        def get_model_version_by_alias(self, *_):
            raise MlflowException("no alias", error_code=databricks_pb2.RESOURCE_DOES_NOT_EXIST)

    (tmp_path / "base.json").write_text('{"summary": {}}')
    monkeypatch.setattr(gate, "EVAL_DIR", tmp_path)
    monkeypatch.setattr(gate, "_mlflow", lambda: mlflow)
    monkeypatch.setattr(mlflow, "MlflowClient", Client)
    assert gate.champion_eval()[1].startswith("base model")
