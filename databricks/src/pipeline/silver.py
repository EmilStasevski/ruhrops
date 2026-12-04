"""Silver: latest value per (series, hour), then one wide row per hour.

Quality gates ported from Ruhrwatt's silver/gates.py. Hard errors stop the
update (expect_or_fail); plausibility checks that SMARD itself sometimes
violates are recorded as warnings (expect).
"""

from pyspark import pipelines as dp
from pyspark.sql import Window
from pyspark.sql import functions as F

# (dataset, region) -> column. Prefix de_ = Germany, amp_ = Amprion (NRW grid).
COLUMNS = {
    ("day_ahead_price", "DE-LU"): "price_eur_mwh",
    **{
        (ds, region): f"{prefix}_{name}_mwh"
        for region, prefix in (("DE", "de"), ("Amprion", "amp"))
        for ds, name in (
            ("grid_load", "load"),
            ("residual_load", "residual_load"),
            ("gen_lignite", "gen_lignite"),
            ("gen_wind_onshore", "gen_wind_onshore"),
            ("gen_pv", "gen_pv"),
            ("gen_hard_coal", "gen_hard_coal"),
            ("gen_gas", "gen_gas"),
            ("gen_wind_offshore", "gen_wind_offshore"),
            ("gen_biomass", "gen_biomass"),
            ("gen_hydro", "gen_hydro"),
            ("fc_wind_onshore", "fc_wind_onshore"),
            ("fc_wind_offshore", "fc_wind_offshore"),
            ("fc_pv", "fc_pv"),
        )
    },
}
NIGHT_HOURS_UTC = "(21, 22, 23, 0, 1)"


@dp.materialized_view(
    name="silver_smard_points",
    comment="Latest published value per series and hour (SMARD revises recent weeks).",
)
@dp.expect_or_fail("value_present", "value IS NOT NULL")
def silver_smard_points():
    latest = Window.partitionBy("dataset", "region", "ts_utc").orderBy(
        F.col("file_mtime").desc(), F.col("file_hash").desc()
    )
    return (
        spark.read.table("bronze_smard_points")  # noqa: F821
        .withColumn("rn", F.row_number().over(latest))
        .where("rn = 1 AND value IS NOT NULL")
        .select("dataset", "region", "ts_utc", "value", "file_mtime")
    )


@dp.materialized_view(
    name="silver_energy_hourly",
    comment="One row per hour: day-ahead price (DE-LU) plus load, generation and TSO "
    "forecasts for Germany (de_) and the Amprion grid area covering NRW (amp_). MWh per hour.",
)
@dp.expect_or_fail("price_range", "price_eur_mwh IS NULL OR price_eur_mwh BETWEEN -500 AND 5000")
@dp.expect_or_fail("load_non_negative", "de_load_mwh IS NULL OR de_load_mwh >= 0")
@dp.expect_all(
    {
        "generation_non_negative": " AND ".join(
            f"coalesce({c}, 0) >= 0" for c in COLUMNS.values() if "_gen_" in c
        ),
        "pv_dark_at_night": f"NOT (hour(ts_utc) IN {NIGHT_HOURS_UTC} AND coalesce(de_gen_pv_mwh, 0) > 200)",
        "amprion_within_de": "amp_load_mwh IS NULL OR de_load_mwh IS NULL "
        "OR amp_load_mwh <= de_load_mwh * 1.001 + 1",
    }
)
def silver_energy_hourly():
    pts = spark.read.table("silver_smard_points")  # noqa: F821
    key = F.concat_ws("|", "dataset", "region")
    wide = pts.groupBy("ts_utc").agg(
        *[
            F.max(F.when(key == f"{ds}|{region}", F.col("value"))).alias(col)
            for (ds, region), col in COLUMNS.items()
        ]
    )
    return wide.select(
        "ts_utc",
        F.from_utc_timestamp("ts_utc", "Europe/Berlin").alias("ts_berlin"),
        *COLUMNS.values(),
    )
