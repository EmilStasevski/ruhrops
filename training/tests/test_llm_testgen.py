import json
from pathlib import Path

from ruhrops_train.llm_testgen import teaches_ood_shape

DATA = Path("data/dataset")


def test_ood_filter_catches_every_ood_question():
    ood = [json.loads(x) for x in (DATA / "test_ood.jsonl").read_text().splitlines()]
    assert all(teaches_ood_shape(r["question"], r["sql"]) for r in ood)


def test_ood_filter_keeps_in_domain_training_shapes():
    train = [json.loads(x) for x in (DATA / "train.jsonl").read_text().splitlines()]
    assert not any(teaches_ood_shape(r["question"], r["sql"]) for r in train)
