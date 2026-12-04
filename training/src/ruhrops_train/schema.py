"""The schema the assistant answers questions about, and its local DuckDB snapshot.

Source of truth is Unity Catalog (ruhrops.smard gold/silver tables). We export a
read-only DuckDB snapshot: training labels are verified against it, evaluation
executes against it, and the API serves from it. Column comments come from Unity
Catalog, so the prompt documents exactly what the pipeline publishes.

    uv run python -m ruhrops_train.schema export   # Databricks -> data/ruhrops.duckdb
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import duckdb

DATA_DIR = Path(os.environ.get("RUHROPS_DATA_DIR", "data"))  # the serving image sets this
DB_PATH = DATA_DIR / "ruhrops.duckdb"
SCHEMA_JSON = DATA_DIR / "schema.json"
WAREHOUSE_HTTP_PATH = "/sql/1.0/warehouses/d4e7c5526d1727bc"
UC = "ruhrops.smard"

# Local table -> (Unity Catalog table, columns to keep or None for all).
HOURLY_COLS = [
    "ts_berlin",
    "price_eur_mwh",
    "de_load_mwh",
    "de_residual_load_mwh",
    "de_gen_wind_onshore_mwh",
    "de_gen_wind_offshore_mwh",
    "de_gen_pv_mwh",
    "de_gen_lignite_mwh",
    "de_gen_hard_coal_mwh",
    "de_gen_gas_mwh",
    "amp_load_mwh",
    "amp_gen_pv_mwh",
    "amp_gen_wind_onshore_mwh",
    "amp_gen_lignite_mwh",
]
TABLES: dict[str, tuple[str, list[str] | None]] = {
    "energy_daily": ("gold_energy_daily", None),
    "energy_monthly": ("gold_energy_monthly", None),
    "energy_hourly": ("silver_energy_hourly", HOURLY_COLS),
}
TABLE_COMMENTS = {
    "energy_daily": "one row per day (Europe/Berlin), Germany (de_) and Amprion/NRW (amp_)",
    "energy_monthly": "one row per month; month = first day of the month",
    "energy_hourly": "one row per hour; ts_berlin = local time Europe/Berlin; values in MWh",
}
HOURLY_COMMENTS = {
    "ts_berlin": "Hour start, local time Europe/Berlin",
    "price_eur_mwh": "Day-ahead price DE-LU, EUR/MWh",
    "de_load_mwh": "Germany grid load (Stromverbrauch)",
    "de_residual_load_mwh": "Germany residual load (Residuallast)",
    "de_gen_wind_onshore_mwh": "Germany wind onshore generation",
    "de_gen_wind_offshore_mwh": "Germany wind offshore generation",
    "de_gen_pv_mwh": "Germany solar PV generation",
    "de_gen_lignite_mwh": "Germany lignite generation (Braunkohle)",
    "de_gen_hard_coal_mwh": "Germany hard coal generation (Steinkohle)",
    "de_gen_gas_mwh": "Germany gas generation (Erdgas)",
    "amp_load_mwh": "Amprion area (NRW) grid load",
    "amp_gen_pv_mwh": "Amprion area solar PV generation",
    "amp_gen_wind_onshore_mwh": "Amprion area wind onshore generation",
    "amp_gen_lignite_mwh": "Amprion area lignite generation",
}


def _connect_databricks():
    from databricks import sql
    from databricks.sdk.core import Config

    cfg = Config(profile="ruhrops")
    return sql.connect(
        server_hostname=cfg.host.removeprefix("https://"),
        http_path=WAREHOUSE_HTTP_PATH,
        credentials_provider=lambda: cfg.authenticate,
    )


def export(db_path: Path = DB_PATH) -> dict:
    """Copy the tables to DuckDB and write the schema description (types + comments)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    schema: dict[str, dict] = {}
    with _connect_databricks() as conn, conn.cursor() as cur, duckdb.connect(str(tmp)) as duck:
        for local, (uc_table, cols) in TABLES.items():
            cur.execute(
                "SELECT column_name, full_data_type, comment FROM ruhrops.information_schema.columns "
                f"WHERE table_schema = 'smard' AND table_name = '{uc_table}' ORDER BY ordinal_position"
            )
            meta = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            keep = cols or list(meta)
            cur.execute(f"SELECT {', '.join(keep)} FROM {UC}.{uc_table}")
            arrow = cur.fetchall_arrow()  # noqa: F841  (read by DuckDB below)
            duck.execute(f"CREATE TABLE {local} AS SELECT * FROM arrow")
            first = keep[0]
            if local == "energy_hourly":
                # Silver's ts_berlin already holds Berlin wall-clock time (Spark
                # from_utc_timestamp), shipped as a UTC instant: strip the zone, do not convert.
                duck.execute(
                    f"CREATE OR REPLACE TABLE {local} AS SELECT * REPLACE "
                    f"(timezone('UTC', {first}::TIMESTAMPTZ) AS {first}) FROM {local}"
                )
            duck.execute(f"CREATE OR REPLACE TABLE {local} AS SELECT * FROM {local} ORDER BY {first}")
            types = {r[0]: r[1] for r in duck.execute(f"DESCRIBE {local}").fetchall()}
            schema[local] = {
                "comment": TABLE_COMMENTS[local],
                "columns": [
                    {
                        "name": c,
                        "type": types[c],
                        "comment": HOURLY_COMMENTS.get(c) if local == "energy_hourly" else meta[c][1],
                    }
                    for c in keep
                ],
                "rows": duck.execute(f"SELECT count(*) FROM {local}").fetchone()[0],
            }
    tmp.replace(db_path)
    SCHEMA_JSON.write_text(json.dumps(schema, indent=2, ensure_ascii=False))
    return schema


def load_schema() -> dict:
    return json.loads(SCHEMA_JSON.read_text())


def ddl(schema: dict | None = None) -> str:
    """Compact DDL with comments: what the model sees in every prompt."""
    schema = schema or load_schema()
    out = []
    for t, spec in schema.items():
        # energy_monthly has the same columns as energy_daily: skip repeated comments.
        terse = t == "energy_monthly"
        cols = spec["columns"]
        lines = []
        for i, c in enumerate(cols):
            comma = "," if i < len(cols) - 1 else ""
            note = c.get("comment") if not terse or i == 0 else None
            lines.append(f"  {c['name']} {c['type']}{comma}" + (f" -- {note}" if note else ""))
        head = f"-- {spec['comment']}" + ("; columns as in energy_daily" if terse else "")
        out.append(f"{head}\nCREATE TABLE {t} (\n" + "\n".join(lines) + "\n);")
    return "\n".join(out)


def connect_readonly(db_path: Path = DB_PATH) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(db_path), read_only=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["export", "ddl"])
    args = ap.parse_args()
    if args.cmd == "export":
        s = export()
        print({t: v["rows"] for t, v in s.items()})
    else:
        print(ddl())


if __name__ == "__main__":
    main()
