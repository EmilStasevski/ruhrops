import datetime as dt

from ruhrops_train.evaluate import extract_sql, results_match


def test_extract_sql_from_fence_and_prose():
    assert extract_sql("```sql\nSELECT 1;\n```") == "SELECT 1"
    assert extract_sql("Here you go: SELECT a FROM t; -- done") == "SELECT a FROM t"
    assert extract_sql("no sql here") == ""


def test_rounding_tolerance():
    assert results_match([(12.35,)], [(12.3456,)], ordered=False)
    assert not results_match([(12.35,)], [(12.5,)], ordered=False)


def test_column_order_ignored_row_order_respected():
    g = [(dt.date(2025, 1, 1), 1.0), (dt.date(2025, 1, 2), 2.0)]
    assert results_match(g, [(1.0, dt.date(2025, 1, 1)), (2.0, dt.date(2025, 1, 2))], ordered=True)
    assert not results_match(g, list(reversed(g)), ordered=True)
    assert results_match(g, list(reversed(g)), ordered=False)


def test_shape_mismatch():
    assert not results_match([(1,)], [(1, 2)], ordered=False)
    assert not results_match([(1,)], [(1,), (1,)], ordered=False)
