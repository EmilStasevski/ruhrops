"""SQL safety guard, shared by evaluation and the serving API.

A model answer is executed only if it is exactly one read-only SELECT over the
known tables, with no file, network or extension functions. The DuckDB
connection is additionally opened read-only with external access disabled, so
this guard is defence in depth, not the only line.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

ALLOWED_TABLES = {"energy_daily", "energy_monthly", "energy_hourly"}
BLOCKED_FUNCTION_PREFIXES = ("read_", "glob", "sniff_", "parquet_", "duckdb_", "pragma_", "query",
                             "install", "load", "attach", "copy", "export", "import", "getenv",
                             "current_setting", "system", "httpfs", "iceberg_", "delta_")  # fmt: skip
WRITE_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Merge,
               exp.Command, exp.Pragma, exp.Set, exp.Use, exp.Copy, exp.TruncateTable)  # fmt: skip


class UnsafeSQL(ValueError):
    pass


def check(sql: str) -> exp.Expression:
    """Parse and validate; raise UnsafeSQL with a reason if the SQL must not run."""
    try:
        stmts = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.SqlglotError as e:  # ParseError and TokenError (e.g. unterminated string)
        raise UnsafeSQL(f"syntax: {str(e).splitlines()[0]}") from e
    if len(stmts) != 1:
        raise UnsafeSQL(f"expected one statement, got {len(stmts)}")
    tree = stmts[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise UnsafeSQL(f"not a SELECT: {type(tree).__name__}")
    for node in tree.walk():
        if isinstance(node, WRITE_NODES):
            raise UnsafeSQL(f"write or command: {type(node).__name__}")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    for t in tree.find_all(exp.Table):
        if isinstance(t.this, exp.Func) or t.args.get("db") or t.args.get("catalog"):
            raise UnsafeSQL(f"table function or qualified table: {t.sql('duckdb')}")
        name = t.name.lower()
        if name not in ALLOWED_TABLES and name not in ctes:
            raise UnsafeSQL(f"unknown table: {t.name}")
    for f in tree.find_all(exp.Func):
        name = (f.sql_name() if not isinstance(f, exp.Anonymous) else f.name).lower()
        if name.startswith(BLOCKED_FUNCTION_PREFIXES):
            raise UnsafeSQL(f"blocked function: {name}")
    return tree


def is_safe(sql: str) -> bool:
    try:
        check(sql)
        return True
    except UnsafeSQL:
        return False
