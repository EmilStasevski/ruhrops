"""Gold: daily and monthly energy facts for the question assistant.

Column comments (English, with German terms) are what the text-to-SQL model
sees as schema documentation, so they are part of the contract.
"""

from pyspark import pipelines as dp
from pyspark.sql import functions as F

RENEWABLE = ["gen_wind_onshore", "gen_wind_offshore", "gen_pv", "gen_biomass", "gen_hydro"]
FOSSIL = ["gen_lignite", "gen_hard_coal", "gen_gas"]


def _sum_gwh(col: str) -> F.Column:
    return F.round(F.sum(col) / 1000, 3)


def _facts(df, keys: list[str]):
    """Aggregates shared by the daily and monthly tables."""
    gen = lambda p, names: sum(F.coalesce(F.col(f"{p}_{n}_mwh"), F.lit(0)) for n in names)  # noqa: E731
    df = (
        df.withColumn("de_renewable_mwh", gen("de", RENEWABLE))
        .withColumn("de_fossil_mwh", gen("de", FOSSIL))
        .withColumn("amp_renewable_mwh", gen("amp", [n for n in RENEWABLE if n != "gen_wind_offshore"]))
        .withColumn("amp_fossil_mwh", gen("amp", FOSSIL))
    )
    return df.groupBy(*keys).agg(
        F.round(F.avg("price_eur_mwh"), 2).alias("price_avg_eur_mwh"),
        F.round(F.min("price_eur_mwh"), 2).alias("price_min_eur_mwh"),
        F.round(F.max("price_eur_mwh"), 2).alias("price_max_eur_mwh"),
        F.sum(F.when(F.col("price_eur_mwh") < 0, 1).otherwise(0)).cast("int").alias("negative_price_hours"),
        _sum_gwh("de_load_mwh").alias("de_load_gwh"),
        _sum_gwh("de_renewable_mwh").alias("de_renewable_gwh"),
        _sum_gwh("de_fossil_mwh").alias("de_fossil_gwh"),
        _sum_gwh("de_gen_wind_onshore_mwh").alias("de_wind_onshore_gwh"),
        _sum_gwh("de_gen_wind_offshore_mwh").alias("de_wind_offshore_gwh"),
        _sum_gwh("de_gen_pv_mwh").alias("de_pv_gwh"),
        _sum_gwh("de_gen_lignite_mwh").alias("de_lignite_gwh"),
        _sum_gwh("de_gen_hard_coal_mwh").alias("de_hard_coal_gwh"),
        _sum_gwh("de_gen_gas_mwh").alias("de_gas_gwh"),
        F.round(100 * F.sum("de_renewable_mwh") / (F.sum("de_renewable_mwh") + F.sum("de_fossil_mwh")), 1)
        .alias("de_renewable_share_pct"),
        _sum_gwh("amp_load_mwh").alias("amp_load_gwh"),
        _sum_gwh("amp_renewable_mwh").alias("amp_renewable_gwh"),
        _sum_gwh("amp_fossil_mwh").alias("amp_fossil_gwh"),
        _sum_gwh("amp_gen_lignite_mwh").alias("amp_lignite_gwh"),
        F.round(100 * F.sum("amp_renewable_mwh") / (F.sum("amp_renewable_mwh") + F.sum("amp_fossil_mwh")), 1)
        .alias("amp_renewable_share_pct"),
        F.count(F.col("de_load_mwh")).cast("int").alias("hours_with_data"),
    )


COMMON = """
  price_avg_eur_mwh DOUBLE COMMENT 'Average day-ahead price DE-LU (Strompreis), EUR/MWh',
  price_min_eur_mwh DOUBLE COMMENT 'Lowest hourly day-ahead price, EUR/MWh',
  price_max_eur_mwh DOUBLE COMMENT 'Highest hourly day-ahead price, EUR/MWh',
  negative_price_hours INT COMMENT 'Hours with a negative price (negative Strompreise)',
  de_load_gwh DOUBLE COMMENT 'Germany grid load (Netzlast, Stromverbrauch), GWh',
  de_renewable_gwh DOUBLE COMMENT 'Germany renewable generation (Erneuerbare): wind on+offshore, PV, biomass, hydro, GWh',
  de_fossil_gwh DOUBLE COMMENT 'Germany fossil generation: lignite, hard coal, gas, GWh',
  de_wind_onshore_gwh DOUBLE COMMENT 'Germany wind onshore generation (Wind an Land), GWh',
  de_wind_offshore_gwh DOUBLE COMMENT 'Germany wind offshore generation (Wind auf See), GWh',
  de_pv_gwh DOUBLE COMMENT 'Germany solar PV generation (Photovoltaik), GWh',
  de_lignite_gwh DOUBLE COMMENT 'Germany lignite generation (Braunkohle), GWh',
  de_hard_coal_gwh DOUBLE COMMENT 'Germany hard coal generation (Steinkohle), GWh',
  de_gas_gwh DOUBLE COMMENT 'Germany fossil gas generation (Erdgas), GWh',
  de_renewable_share_pct DOUBLE COMMENT 'Renewable share of renewable+fossil generation in Germany, percent',
  amp_load_gwh DOUBLE COMMENT 'Grid load in the Amprion area (covers NRW / Ruhrgebiet), GWh',
  amp_renewable_gwh DOUBLE COMMENT 'Renewable generation in the Amprion area, GWh',
  amp_fossil_gwh DOUBLE COMMENT 'Fossil generation in the Amprion area, GWh',
  amp_lignite_gwh DOUBLE COMMENT 'Lignite generation in the Amprion area (rheinisches Revier), GWh',
  amp_renewable_share_pct DOUBLE COMMENT 'Renewable share in the Amprion area, percent',
  hours_with_data INT COMMENT 'Hours with load data; 24 for a complete day (23/25 on DST change days)'
"""


@dp.materialized_view(
    name="gold_energy_daily",
    comment="Daily electricity facts for Germany and NRW (Amprion), from SMARD. "
    "Tägliche Strommarktdaten: Preis, Verbrauch, Erzeugung. Days in Europe/Berlin.",
    schema=f"date DATE COMMENT 'Calendar day in Europe/Berlin (Datum)',{COMMON}",
)
@dp.expect_or_fail("one_row_per_day", "date IS NOT NULL")
@dp.expect("complete_day", "hours_with_data BETWEEN 23 AND 25")
def gold_energy_daily():
    hourly = spark.read.table("silver_energy_hourly").withColumn("date", F.to_date("ts_berlin"))  # noqa: F821
    return _facts(hourly, ["date"])


@dp.materialized_view(
    name="gold_energy_monthly",
    comment="Monthly electricity facts for Germany and NRW (Amprion), from SMARD. Monatswerte.",
    schema=f"month DATE COMMENT 'First day of the month, Europe/Berlin (Monat)',{COMMON}",
)
def gold_energy_monthly():
    hourly = spark.read.table("silver_energy_hourly").withColumn(  # noqa: F821
        "month", F.trunc(F.to_date("ts_berlin"), "month")
    )
    return _facts(hourly, ["month"])
