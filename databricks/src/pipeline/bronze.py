"""Bronze: every SMARD point from every downloaded file, append-only (Auto Loader)."""

from pyspark import pipelines as dp
from pyspark.sql import functions as F

RAW = spark.conf.get("ruhrops.raw_volume")  # noqa: F821 (spark is injected)
# <raw>/<dataset>/<region>/hour/<week_ts>__<sha8>.json
PATH_RE = r".*/([^/]+)/([^/]+)/hour/(\d+)__([0-9a-f]{8})\.json$"


@dp.table(
    name="bronze_smard_points",
    comment="SMARD hourly points, one row per (file, hour). Untouched values; "
    "Bundesnetzagentur | SMARD.de, CC BY 4.0.",
)
@dp.expect_or_fail("path_parsed", "dataset IS NOT NULL AND region IS NOT NULL")
@dp.expect_or_drop("has_timestamp", "ts_utc IS NOT NULL")
def bronze_smard_points():
    files = (
        spark.readStream.format("cloudFiles")  # noqa: F821
        .option("cloudFiles.format", "json")
        .option("multiLine", "true")
        .option("pathGlobFilter", "*.json")
        .schema("meta_data STRUCT<version: INT, created: BIGINT>, series ARRAY<ARRAY<DOUBLE>>")
        .load(f"{RAW}/*/*/hour/")
        .select(
            "series",
            F.col("_metadata.file_path").alias("file_path"),
            F.col("_metadata.file_modification_time").alias("file_mtime"),
        )
    )
    return (
        files.select(
            F.regexp_extract("file_path", PATH_RE, 1).alias("dataset"),
            F.regexp_extract("file_path", PATH_RE, 2).alias("region"),
            F.regexp_extract("file_path", PATH_RE, 4).alias("file_hash"),
            "file_path",
            "file_mtime",
            F.explode("series").alias("point"),
        )
        .select(
            F.when(F.col("dataset") != "", F.col("dataset")).alias("dataset"),
            F.when(F.col("region") != "", F.col("region")).alias("region"),
            "file_hash",
            "file_path",
            "file_mtime",
            F.timestamp_millis(F.col("point")[0].cast("long")).alias("ts_utc"),
            F.col("point")[1].alias("value"),
            F.current_timestamp().alias("ingested_at"),
        )
    )
