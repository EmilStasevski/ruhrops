import pytest

from ruhrops_train.sqlsafety import UnsafeSQL, check, is_safe

SAFE = [
    "SELECT price_avg_eur_mwh FROM energy_daily WHERE date = DATE '2025-01-01'",
    "SELECT month, de_pv_gwh FROM energy_monthly WHERE year(month) = 2025 ORDER BY de_pv_gwh DESC LIMIT 1",
    "WITH m AS (SELECT * FROM energy_monthly) SELECT count(*) FROM m",
    "SELECT hour(ts_berlin) AS h, AVG(price_eur_mwh) FROM energy_hourly GROUP BY h ORDER BY h",
    (
        "SELECT ROUND((SELECT de_load_gwh FROM energy_monthly WHERE month = DATE '2025-02-01') - "
        "(SELECT de_load_gwh FROM energy_monthly WHERE month = DATE '2025-01-01'), 2)"
    ),
]
UNSAFE = [
    "DROP TABLE energy_daily",
    "DELETE FROM energy_daily",
    "INSERT INTO energy_daily VALUES (1)",
    "SELECT 1; DROP TABLE energy_daily",
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM '/etc/passwd'",
    "SELECT * FROM read_parquet('s3://bucket/x.parquet')",
    "SELECT * FROM other_table",
    "SELECT * FROM main.energy_daily",
    "ATTACH 'x.db' AS x",
    "INSTALL httpfs",
    "COPY energy_daily TO 'out.csv'",
    "PRAGMA database_list",
    "SELECT getenv('HOME')",
    "SELECT * FROM glob('*')",
]


@pytest.mark.parametrize("sql", SAFE)
def test_safe(sql):
    check(sql)


@pytest.mark.parametrize("sql", UNSAFE)
def test_unsafe(sql):
    assert not is_safe(sql), sql


def test_syntax_error_reason():
    with pytest.raises(UnsafeSQL, match="syntax"):
        check("SELEC price FROM")


def test_unterminated_string_is_syntax_not_crash():
    with pytest.raises(UnsafeSQL, match="syntax"):
        check("SELECT * FROM energy_monthly WHERE month BETWEEN '2025-02-01' AND '2025-")
