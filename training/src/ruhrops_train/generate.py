"""Execution-verified German/English text-to-SQL data for the RuhrOps tables.

Method from sqlforge: SQL comes from templates filled with values drawn from the
real data, every label is executed against the DuckDB snapshot, and nothing is
labelled by hand. A pair is kept only if its SQL returns 1..200 rows, not all
NULL, and an ORDER BY ... LIMIT has no tie at the cut.

Splits:
  train     template families in TRAIN_FAMILIES, random parameters
  test_in   same families, parameters never used in train
  test_ood  held-out families (OOD_FAMILIES): question shapes never trained on

    uv run python -m ruhrops_train.generate --train 6000 --test 400
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import duckdb

from ruhrops_train.schema import connect_readonly

OUT = Path("data/dataset")

MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December"]  # fmt: skip
MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"]  # fmt: skip


@dataclass(frozen=True)
class Metric:
    col: str  # daily/monthly column
    en: str
    de: str
    kind: str  # "sum" (energy, additive) | "avg" (price/share, not additive)
    hourly: str | None = None  # matching energy_hourly column


METRICS = [
    Metric("price_avg_eur_mwh", "average electricity price", "Strompreis (Durchschnitt)", "avg",
           "price_eur_mwh"),
    Metric("de_load_gwh", "electricity consumption in Germany", "Stromverbrauch in Deutschland", "sum",
           "de_load_mwh"),
    Metric("de_renewable_gwh", "renewable generation in Germany",
           "Erzeugung aus erneuerbaren Energien in Deutschland", "sum"),
    Metric("de_fossil_gwh", "fossil generation in Germany", "fossile Erzeugung in Deutschland", "sum"),
    Metric("de_wind_onshore_gwh", "onshore wind generation in Germany", "Windstrom an Land in Deutschland",
           "sum", "de_gen_wind_onshore_mwh"),
    Metric("de_wind_offshore_gwh", "offshore wind generation", "Windstrom auf See", "sum",
           "de_gen_wind_offshore_mwh"),
    Metric("de_pv_gwh", "solar generation in Germany", "Solarstrom in Deutschland", "sum", "de_gen_pv_mwh"),
    Metric("de_lignite_gwh", "lignite generation in Germany", "Braunkohleverstromung in Deutschland", "sum",
           "de_gen_lignite_mwh"),
    Metric("de_hard_coal_gwh", "hard coal generation in Germany", "Steinkohleverstromung in Deutschland",
           "sum", "de_gen_hard_coal_mwh"),
    Metric("de_gas_gwh", "gas-fired generation in Germany", "Stromerzeugung aus Erdgas in Deutschland", "sum",
           "de_gen_gas_mwh"),
    Metric("de_renewable_share_pct", "renewable share in Germany", "Anteil erneuerbarer Energien in Deutschland",
           "avg"),
    Metric("amp_load_gwh", "electricity consumption in the Amprion area (NRW)",
           "Stromverbrauch im Amprion-Gebiet (NRW)", "sum", "amp_load_mwh"),
    Metric("amp_renewable_gwh", "renewable generation in the Amprion area", "erneuerbare Erzeugung im Amprion-Gebiet",
           "sum"),
    Metric("amp_lignite_gwh", "lignite generation in the Amprion area (Rhineland)",
           "Braunkohleverstromung im Amprion-Gebiet (Rheinisches Revier)", "sum", "amp_gen_lignite_mwh"),
    Metric("amp_renewable_share_pct", "renewable share in the Amprion area (NRW)",
           "Anteil erneuerbarer Energien im Amprion-Gebiet (NRW)", "avg"),
    Metric("negative_price_hours", "number of hours with negative prices", "Anzahl Stunden mit negativen Preisen",
           "sum"),
]  # fmt: skip
SUMS = [m for m in METRICS if m.kind == "sum"]
HOURLY = [m for m in METRICS if m.hourly]


@dataclass
class Example:
    family: str
    lang: str
    question: str
    sql: str
    ordered: bool


# ------------------------------------------------------------------ data-driven parameters
class Params:
    def __init__(self, con: duckdb.DuckDBPyConnection, rng: random.Random):
        self.rng, self.con = rng, con
        # Only complete days/months, so every label has data behind it.
        self.days: list[dt.date] = [
            r[0] for r in con.execute(
                "SELECT date FROM energy_daily WHERE hours_with_data BETWEEN 23 AND 25 ORDER BY date"
            ).fetchall()
        ]  # fmt: skip
        last = self.days[-1]
        self.months: list[dt.date] = [
            r[0] for r in con.execute("SELECT month FROM energy_monthly ORDER BY month").fetchall()
            if r[0] + dt.timedelta(days=31) <= last + dt.timedelta(days=1)
        ]  # fmt: skip
        self.years = sorted({d.year for d in self.months})
        self.full_years = [y for y in self.years if sum(m.year == y for m in self.months) == 12]
        self.price_q = [
            round(x) for x in con.execute(
                "SELECT quantile_cont(price_eur_mwh, [0.1,0.25,0.5,0.75,0.9]) FROM energy_hourly"
            ).fetchone()[0]
        ]  # fmt: skip

    def day(self) -> dt.date:
        return self.rng.choice(self.days)

    def month(self) -> dt.date:
        return self.rng.choice(self.months)

    def year(self) -> int:
        return self.rng.choice(self.years)

    def full_year(self) -> int:
        return self.rng.choice(self.full_years or self.years)

    def two_months(self) -> tuple[dt.date, dt.date]:
        a, b = sorted(self.rng.sample(self.months, 2))
        return a, b


def fmt_day(d: dt.date, lang: str, rng: random.Random) -> str:
    if lang == "en":
        return rng.choice([f"{MONTHS_EN[d.month - 1]} {d.day}, {d.year}", d.isoformat()])
    return rng.choice([f"{d.day}. {MONTHS_DE[d.month - 1]} {d.year}", f"{d:%d.%m.%Y}"])


def fmt_month(m: dt.date, lang: str) -> str:
    return f"{(MONTHS_EN if lang == 'en' else MONTHS_DE)[m.month - 1]} {m.year}"


def next_month(m: dt.date) -> dt.date:
    return (m.replace(day=1) + dt.timedelta(days=32)).replace(day=1)


def lit(d: dt.date) -> str:
    return f"DATE '{d.isoformat()}'"


def pick(rng: random.Random, lang: str, en: list[str], de: list[str]) -> str:
    return rng.choice(en if lang == "en" else de)


# ------------------------------------------------------------------ template families
# Each returns Example or None. q(en, de) picks a phrasing in the requested language.


def f_day_value(p: Params, lang: str) -> Example:
    m, d = p.rng.choice(METRICS), p.day()
    ds = fmt_day(d, lang, p.rng)
    q = pick(p.rng, lang, [f"What was the {m.en} on {ds}?", f"Show the {m.en} for {ds}."],
             [f"Wie hoch war der Wert für {m.de} am {ds}?", f"Zeig mir den Wert für {m.de} am {ds}."])  # fmt: skip
    return Example("day_value", lang, q, f"SELECT {m.col} FROM energy_daily WHERE date = {lit(d)}", False)


def f_month_value(p: Params, lang: str) -> Example:
    m, mo = p.rng.choice(METRICS), p.month()
    ms = fmt_month(mo, lang)
    q = pick(p.rng, lang, [f"What was the {m.en} in {ms}?", f"{m.en.capitalize()} in {ms}?"],
             [f"Wie hoch war der Wert für {m.de} im {ms}?", f"{m.de} im {ms}?"])  # fmt: skip
    return Example("month_value", lang, q,
                   f"SELECT {m.col} FROM energy_monthly WHERE month = {lit(mo)}", False)  # fmt: skip


def f_extreme_day(p: Params, lang: str) -> Example:
    m, y = p.rng.choice(METRICS), p.year()
    hi = p.rng.random() < 0.6
    w_en, w_de = ("highest", "höchsten") if hi else ("lowest", "niedrigsten")
    q = pick(p.rng, lang, [f"On which day in {y} was the {m.en} {w_en}?", f"Which day of {y} had the {w_en} {m.en}?"],
             [f"An welchem Tag im Jahr {y} war der Wert für {m.de} am {w_de}?",
              f"Welcher Tag {y} hatte den {w_de} Wert für {m.de}?"])  # fmt: skip
    sql = (f"SELECT date, {m.col} FROM energy_daily WHERE year(date) = {y} "
           f"ORDER BY {m.col} {'DESC' if hi else 'ASC'} LIMIT 1")  # fmt: skip
    return Example("extreme_day", lang, q, sql, True)


def f_topk_days(p: Params, lang: str) -> Example:
    m, mo, k = p.rng.choice(METRICS), p.month(), p.rng.choice([3, 5])
    ms = fmt_month(mo, lang)
    q = pick(p.rng, lang, [f"List the {k} days with the highest {m.en} in {ms}.", f"Top {k} days by {m.en} in {ms}"],
             [f"Nenne die {k} Tage mit dem höchsten Wert für {m.de} im {ms}.",
              f"Top {k} Tage nach {m.de} im {ms}"])  # fmt: skip
    sql = (f"SELECT date, {m.col} FROM energy_daily WHERE date >= {lit(mo)} AND date < {lit(next_month(mo))} "
           f"ORDER BY {m.col} DESC LIMIT {k}")  # fmt: skip
    return Example("topk_days", lang, q, sql, True)


def f_count_negative_days(p: Params, lang: str) -> Example:
    y = p.year()
    q = pick(p.rng, lang, [f"How many days in {y} had at least one hour with a negative price?",
                           f"Number of days with negative electricity prices in {y}?"],
             [f"An wie vielen Tagen im Jahr {y} gab es mindestens eine Stunde mit negativem Strompreis?",
              f"Anzahl der Tage mit negativen Strompreisen {y}?"])  # fmt: skip
    sql = f"SELECT COUNT(*) FROM energy_daily WHERE year(date) = {y} AND negative_price_hours > 0"
    return Example("count_negative_days", lang, q, sql, False)


def f_count_hours_price(p: Params, lang: str) -> Example:
    mo, thr = p.month(), p.rng.choice(p.price_q)
    below = p.rng.random() < 0.5
    ms = fmt_month(mo, lang)
    w_en, w_de, op = ("below", "unter", "<") if below else ("above", "über", ">")
    q = pick(p.rng, lang, [f"How many hours in {ms} had a price {w_en} {thr} EUR/MWh?"],
             [f"Wie viele Stunden im {ms} lag der Strompreis {w_de} {thr} EUR/MWh?"])  # fmt: skip
    sql = (f"SELECT COUNT(*) FROM energy_hourly WHERE ts_berlin >= {lit(mo)} "
           f"AND ts_berlin < {lit(next_month(mo))} AND price_eur_mwh {op} {thr}")  # fmt: skip
    return Example("count_hours_price", lang, q, sql, False)


def f_compare_regions(p: Params, lang: str) -> Example:
    mo = p.month()
    ms = fmt_month(mo, lang)
    q = pick(p.rng, lang, [f"Compare the renewable share in Germany and in the Amprion area in {ms}."],
             [f"Vergleiche den Anteil erneuerbarer Energien in Deutschland und im Amprion-Gebiet im {ms}."])  # fmt: skip
    sql = (f"SELECT de_renewable_share_pct, amp_renewable_share_pct FROM energy_monthly "
           f"WHERE month = {lit(mo)}")  # fmt: skip
    return Example("compare_regions", lang, q, sql, False)


def f_monthly_series(p: Params, lang: str) -> Example:
    m, y = p.rng.choice(METRICS), p.year()
    q = pick(p.rng, lang, [f"Show the {m.en} for each month of {y}.", f"Monthly {m.en} in {y}"],
             [f"Zeige den Wert für {m.de} für jeden Monat {y}.", f"Monatlicher Verlauf: {m.de} {y}"])  # fmt: skip
    sql = f"SELECT month, {m.col} FROM energy_monthly WHERE year(month) = {y} ORDER BY month"
    return Example("monthly_series", lang, q, sql, True)


def f_peak_hour(p: Params, lang: str) -> Example:
    d = p.day()
    hi = p.rng.random() < 0.6
    ds = fmt_day(d, lang, p.rng)
    w_en, w_de = ("most expensive", "teuerste") if hi else ("cheapest", "günstigste")
    q = pick(p.rng, lang, [f"What was the {w_en} hour on {ds} and its price?"],
             [f"Welche war die {w_de} Stunde am {ds} und wie hoch war der Preis?"])  # fmt: skip
    sql = (f"SELECT ts_berlin, price_eur_mwh FROM energy_hourly WHERE ts_berlin >= {lit(d)} "
           f"AND ts_berlin < {lit(d + dt.timedelta(days=1))} ORDER BY price_eur_mwh "
           f"{'DESC' if hi else 'ASC'} LIMIT 1")  # fmt: skip
    return Example("peak_hour", lang, q, sql, True)


def f_yearly_avg(p: Params, lang: str) -> Example:
    m = p.rng.choice([x for x in METRICS if x.kind == "avg"] + SUMS[:6])
    agg = "AVG" if m.kind == "avg" else "SUM"
    w_en = "average daily" if agg == "AVG" else "total"
    w_de = "durchschnittliche tägliche" if agg == "AVG" else "gesamte"
    q = pick(p.rng, lang, [f"What was the {w_en} {m.en} per year?"],
             [f"Wie hoch war der {w_de} Wert für {m.de} pro Jahr?"])  # fmt: skip
    sql = (f"SELECT year(date) AS year, ROUND({agg}({m.col}), 2) FROM energy_daily "
           f"GROUP BY year(date) ORDER BY year")  # fmt: skip
    return Example("yearly_avg", lang, q, sql, True)


def f_days_above(p: Params, lang: str) -> Example | None:
    mo = p.month()
    m = p.rng.choice([x for x in METRICS if x.col in ("price_avg_eur_mwh", "de_renewable_share_pct",
                                                      "amp_renewable_share_pct", "de_pv_gwh")])  # fmt: skip
    rng_m = f"date >= {lit(mo)} AND date < {lit(next_month(mo))}"
    thr = p.con.execute(
        f"SELECT quantile_disc({m.col}, {p.rng.choice([0.3, 0.5, 0.7])}) FROM energy_daily WHERE {rng_m}"
    ).fetchone()[0]
    if thr is None:
        return None
    thr = round(float(thr), 1)
    ms = fmt_month(mo, lang)
    q = pick(p.rng, lang, [f"On which days in {ms} was the {m.en} above {thr:g}?",
                           f"List the days in {ms} with {m.en} over {thr:g}."],
             [f"An welchen Tagen im {ms} lag der Wert für {m.de} über {thr:g}?",
              f"Liste die Tage im {ms} auf, an denen {m.de} über {thr:g} lag."])  # fmt: skip
    sql = f"SELECT date, {m.col} FROM energy_daily WHERE {rng_m} AND {m.col} > {thr:g} ORDER BY date"
    return Example("days_above", lang, q, sql, True)


def f_period_sum(p: Params, lang: str) -> Example:
    m = p.rng.choice(SUMS)
    a, b = sorted(p.rng.sample(p.days, 2))
    q = pick(p.rng, lang, [f"What was the total {m.en} from {fmt_day(a, lang, p.rng)} to {fmt_day(b, lang, p.rng)}?"],
             [f"Wie hoch war der gesamte Wert für {m.de} vom {fmt_day(a, lang, p.rng)} bis {fmt_day(b, lang, p.rng)}?"])  # fmt: skip
    sql = f"SELECT ROUND(SUM({m.col}), 2) FROM energy_daily WHERE date BETWEEN {lit(a)} AND {lit(b)}"
    return Example("period_sum", lang, q, sql, False)


def f_region_ratio(p: Params, lang: str) -> Example:
    """Arithmetic between two columns of one row."""
    mo = p.month()
    ms = fmt_month(mo, lang)
    q = pick(p.rng, lang, [f"What percentage of Germany's electricity consumption was in the Amprion area in {ms}?",
                           f"Share of the Amprion area (NRW) in German consumption in {ms}, in percent?"],
             [f"Wie viel Prozent des deutschen Stromverbrauchs entfielen im {ms} auf das Amprion-Gebiet?",
              f"Anteil des Amprion-Gebiets (NRW) am Stromverbrauch in Deutschland im {ms} in Prozent?"])  # fmt: skip
    sql = f"SELECT ROUND(100 * amp_load_gwh / de_load_gwh, 1) FROM energy_monthly WHERE month = {lit(mo)}"
    return Example("region_ratio", lang, q, sql, False)


def f_share_gap(p: Params, lang: str) -> Example:
    """Difference of two columns on one day."""
    d = p.day()
    ds = fmt_day(d, lang, p.rng)
    q = pick(p.rng, lang, [f"How many percentage points lower was the renewable share in the Amprion area than in Germany on {ds}?"],
             [f"Um wie viele Prozentpunkte lag der Anteil erneuerbarer Energien im Amprion-Gebiet am {ds} unter dem deutschen Wert?"])  # fmt: skip
    sql = (f"SELECT ROUND(de_renewable_share_pct - amp_renewable_share_pct, 1) FROM energy_daily "
           f"WHERE date = {lit(d)}")  # fmt: skip
    return Example("share_gap", lang, q, sql, False)


def f_yearly_total_monthly(p: Params, lang: str) -> Example:
    """GROUP BY year over the monthly table."""
    m = p.rng.choice(SUMS)
    q = pick(p.rng, lang, [f"Total {m.en} per year, from the monthly figures.", f"Yearly totals of the {m.en}?"],
             [f"Jahressummen für {m.de} aus den Monatswerten?", f"Summe pro Jahr: {m.de}"])  # fmt: skip
    sql = (f"SELECT year(month) AS year, ROUND(SUM({m.col}), 1) FROM energy_monthly "
           f"GROUP BY year(month) ORDER BY year")  # fmt: skip
    return Example("yearly_total_monthly", lang, q, sql, True)


def f_avg_where(p: Params, lang: str) -> Example:
    """AVG with a filter on another column."""
    y = p.year()
    thr = p.rng.choice([40, 50, 60, 70])
    q = pick(p.rng, lang, [f"What was the average daily price in {y} on days with a renewable share above {thr} percent?"],
             [f"Wie hoch war {y} der durchschnittliche Tagespreis an Tagen mit mehr als {thr} Prozent erneuerbaren Energien?"])  # fmt: skip
    sql = (f"SELECT ROUND(AVG(price_avg_eur_mwh), 2) FROM energy_daily WHERE year(date) = {y} "
           f"AND de_renewable_share_pct > {thr}")  # fmt: skip
    return Example("avg_where", lang, q, sql, False)


def f_year_extreme_hour(p: Params, lang: str) -> Example:
    """Extreme over the hourly table for a whole year."""
    y = p.year()
    hi = p.rng.random() < 0.6
    w_en, w_de = ("highest", "höchste") if hi else ("lowest", "niedrigste")
    q = pick(p.rng, lang, [f"When was the {w_en} hourly electricity price in {y}, and how high was it?"],
             [f"Wann war {y} der {w_de} stündliche Strompreis und wie hoch war er?"])  # fmt: skip
    sql = (f"SELECT ts_berlin, price_eur_mwh FROM energy_hourly WHERE year(ts_berlin) = {y} "
           f"ORDER BY price_eur_mwh {'DESC' if hi else 'ASC'} LIMIT 1")  # fmt: skip
    return Example("year_extreme_hour", lang, q, sql, True)


def f_count_months(p: Params, lang: str) -> Example:
    """COUNT over the monthly table with a threshold."""
    y = p.full_year()
    thr = p.rng.choice([10, 20, 40, 60])
    q = pick(p.rng, lang, [f"In how many months of {y} were there more than {thr} hours with negative prices?"],
             [f"In wie vielen Monaten {y} gab es mehr als {thr} Stunden mit negativen Strompreisen?"])  # fmt: skip
    sql = f"SELECT COUNT(*) FROM energy_monthly WHERE year(month) = {y} AND negative_price_hours > {thr}"
    return Example("count_months", lang, q, sql, False)


# ---- held-out families (test_ood only) ----
def f_hour_profile(p: Params, lang: str) -> Example:
    mo = p.month()
    m = p.rng.choice(HOURLY)
    ms = fmt_month(mo, lang)
    q = pick(p.rng, lang, [f"What was the average {m.hourly.removesuffix('_mwh').replace('_', ' ')} for each hour of the day in {ms}?",
                           f"Average hourly profile of the {m.en} in {ms}"],
             [f"Wie sah das durchschnittliche Tagesprofil ({m.de}) im {ms} nach Stunde aus?"])  # fmt: skip
    sql = (f"SELECT hour(ts_berlin) AS hour, ROUND(AVG({m.hourly}), 2) FROM energy_hourly "
           f"WHERE ts_berlin >= {lit(mo)} AND ts_berlin < {lit(next_month(mo))} GROUP BY hour ORDER BY hour")  # fmt: skip
    return Example("hour_profile", lang, q, sql, True)


def f_weekend_price(p: Params, lang: str) -> Example:
    y = p.year()
    q = pick(p.rng, lang, [f"Was the average daily price in {y} higher on weekends or on weekdays? Show both."],
             [f"War der durchschnittliche Tagespreis {y} am Wochenende oder an Werktagen höher? Zeige beide Werte."])  # fmt: skip
    sql = (f"SELECT isodow(date) >= 6 AS weekend, ROUND(AVG(price_avg_eur_mwh), 2) FROM energy_daily "
           f"WHERE year(date) = {y} GROUP BY weekend ORDER BY weekend")  # fmt: skip
    return Example("weekend_price", lang, q, sql, True)


def f_best_month(p: Params, lang: str) -> Example:
    m = p.rng.choice([x for x in METRICS if x.col.endswith("share_pct")] + SUMS[:4])
    y = p.full_year()
    q = pick(p.rng, lang, [f"Which month of {y} had the highest {m.en}?"],
             [f"Welcher Monat {y} hatte den höchsten Wert für {m.de}?"])  # fmt: skip
    sql = f"SELECT month, {m.col} FROM energy_monthly WHERE year(month) = {y} ORDER BY {m.col} DESC LIMIT 1"
    return Example("best_month", lang, q, sql, True)


def f_month_diff(p: Params, lang: str) -> Example:
    m = p.rng.choice(METRICS)
    a, b = p.two_months()
    q = pick(p.rng, lang, [f"By how much did the {m.en} change from {fmt_month(a, lang)} to {fmt_month(b, lang)}?"],
             [f"Um wie viel hat sich der Wert für {m.de} von {fmt_month(a, lang)} bis {fmt_month(b, lang)} verändert?"])  # fmt: skip
    sql = (f"SELECT ROUND((SELECT {m.col} FROM energy_monthly WHERE month = {lit(b)}) - "
           f"(SELECT {m.col} FROM energy_monthly WHERE month = {lit(a)}), 2)")  # fmt: skip
    return Example("month_diff", lang, q, sql, False)


TRAIN_FAMILIES = {
    "day_value": f_day_value, "month_value": f_month_value, "extreme_day": f_extreme_day,
    "topk_days": f_topk_days, "count_negative_days": f_count_negative_days,
    "count_hours_price": f_count_hours_price, "compare_regions": f_compare_regions,
    "monthly_series": f_monthly_series, "peak_hour": f_peak_hour, "yearly_avg": f_yearly_avg,
    "days_above": f_days_above, "period_sum": f_period_sum,
    "region_ratio": f_region_ratio, "share_gap": f_share_gap, "yearly_total_monthly": f_yearly_total_monthly,
    "avg_where": f_avg_where, "year_extreme_hour": f_year_extreme_hour, "count_months": f_count_months,
}  # fmt: skip
OOD_FAMILIES = {
    "hour_profile": f_hour_profile, "weekend_price": f_weekend_price,
    "best_month": f_best_month, "month_diff": f_month_diff,
}  # fmt: skip


# ------------------------------------------------------------------ verification
def verify(con: duckdb.DuckDBPyConnection, ex: Example) -> bool:
    try:
        rows = con.execute(ex.sql).fetchmany(201)
    except duckdb.Error:
        return False
    if not 1 <= len(rows) <= 200 or all(v is None for r in rows for v in r):
        return False
    if " LIMIT " in ex.sql:  # no tie at the cut: the answer must be unique
        k = int(ex.sql.rsplit("LIMIT", 1)[1])
        unlimited = con.execute(ex.sql.rsplit(" LIMIT ", 1)[0] + f" LIMIT {k + 1}").fetchall()
        if len(unlimited) > k and unlimited[k][-1] == unlimited[k - 1][-1]:
            return False
    return True


def pool(family, params: Params, con, tries: int) -> dict[str, list[Example]]:
    """Distinct verified SQL of one family -> its phrasings (both languages)."""
    out: dict[str, list[Example]] = {}
    texts: set[str] = set()
    for _ in range(tries):
        lang = "de" if params.rng.random() < 0.5 else "en"
        ex = family(params, lang)
        if ex is None or ex.question in texts:
            continue
        if ex.sql not in out and not verify(con, ex):
            continue
        texts.add(ex.question)
        out.setdefault(ex.sql, []).append(ex)
    return out


def take(groups: dict[str, list[Example]], sqls: list[str], n: int, rng: random.Random) -> list[Example]:
    """n examples from the given SQL groups: distinct SQL first, then extra phrasings."""
    if not sqls:
        return []
    out: list[Example] = []
    rounds = 0
    while len(out) < n and rounds < 50:
        for sql in rng.sample(sqls, len(sqls)):
            phr = groups[sql]
            if rounds < len(phr):
                out.append(phr[rounds])
                if len(out) == n:
                    break
        rounds += 1
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", type=int, default=6000)
    ap.add_argument("--test", type=int, default=400)
    ap.add_argument("--val", type=int, default=200)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--test-share", type=float, default=0.15, help="share of each family's SQL held out")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    OUT.mkdir(parents=True, exist_ok=True)
    splits: dict[str, list[Example]] = {"train": [], "val": [], "test_in": [], "test_ood": []}
    per_train = args.train // len(TRAIN_FAMILIES)
    with connect_readonly() as con:
        params = Params(con, rng)
        for name, fam in TRAIN_FAMILIES.items():
            groups = pool(fam, params, con, tries=per_train * 4)
            sqls = rng.sample(list(groups), len(groups))
            # Held-out parameters: test SQL never appears in train or val, in any phrasing.
            n_test = max(1, min(round(len(sqls) * args.test_share), args.test // len(TRAIN_FAMILIES)))
            n_val = max(1, min(round(len(sqls) * 0.05), args.val // len(TRAIN_FAMILIES)))
            test_sqls, val_sqls, train_sqls = (
                sqls[:n_test],
                sqls[n_test : n_test + n_val],
                sqls[n_test + n_val :],
            )
            splits["test_in"] += [groups[q][0] for q in test_sqls]
            splits["val"] += [groups[q][0] for q in val_sqls]
            splits["train"] += take(groups, train_sqls, per_train, rng)
        per_ood = args.test // len(OOD_FAMILIES)
        for name, fam in OOD_FAMILIES.items():
            groups = pool(fam, params, con, tries=per_ood * 6)
            # Small families: let both languages of one SQL count, capped per family.
            splits["test_ood"] += take(groups, list(groups), per_ood, rng)
    for rows in splits.values():
        rng.shuffle(rows)
    stats = {}
    for name, rows in splits.items():
        with (OUT / f"{name}.jsonl").open("w") as f:
            for e in rows:
                f.write(json.dumps(e.__dict__, ensure_ascii=False) + "\n")
        stats[name] = {
            "n": len(rows),
            "distinct_sql": len({e.sql for e in rows}),
            "families": dict(sorted(Counter(e.family for e in rows).items())),
            "de_share": round(sum(e.lang == "de" for e in rows) / max(1, len(rows)), 2),
        }
    leak = {e.sql for e in splits["train"]} & {e.sql for e in splits["test_in"] + splits["val"]}
    assert not leak, f"{len(leak)} test SQL leaked into train"
    (OUT / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False))
    print(json.dumps({k: (v["n"], v["distinct_sql"], v["de_share"]) for k, v in stats.items()}))


if __name__ == "__main__":
    main()
