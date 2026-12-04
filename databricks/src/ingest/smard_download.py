"""Download SMARD weekly chart_data files into a Unity Catalog volume (raw layer).

Ported from Ruhrwatt's downloader (same series ids, verified against live files).
Hourly resolution: the assistant answers questions at hour/day/month level.

Layout written:
    <raw>/<dataset>/<region>/hour/<week_ts_ms>__<sha8>.json

A file is written only when its content is new. SMARD keeps filling the
current week, so a changed week lands as a new file with a new hash; files are
never overwritten, which keeps Auto Loader append-only. Silver keeps the latest
download per (series, hour).

Data: Bundesnetzagentur | SMARD.de, CC BY 4.0.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import requests

BASE_URL = "https://www.smard.de/app/chart_data"
USER_AGENT = "ruhrops/0.1 (portfolio project; polite client)"
RESOLUTION = "hour"
WEEK_MS = 7 * 24 * 3600 * 1000
REFETCH_RECENT_WEEKS = 3  # SMARD revises recent weeks; older ones are final


@dataclass(frozen=True)
class Series:
    dataset: str
    filter_id: int
    region: str


TWO = ("DE", "Amprion")  # Amprion = transmission grid covering NRW
_DEFS: list[tuple[str, int, tuple[str, ...]]] = [
    ("day_ahead_price", 4169, ("DE-LU",)),
    ("grid_load", 410, TWO),
    ("residual_load", 4359, TWO),
    ("gen_lignite", 1223, TWO),
    ("gen_wind_onshore", 4067, TWO),
    ("gen_pv", 4068, TWO),
    ("gen_hard_coal", 4069, TWO),
    ("gen_gas", 4071, TWO),
    ("gen_wind_offshore", 1225, ("DE",)),  # offshore wind is outside Amprion
    ("gen_biomass", 4066, TWO),
    ("gen_hydro", 1226, TWO),
    ("fc_wind_onshore", 123, TWO),
    ("fc_wind_offshore", 3791, ("DE",)),
    ("fc_pv", 125, TWO),
]
SERIES: list[Series] = [Series(n, f, r) for n, f, regions in _DEFS for r in regions]


def index_url(s: Series) -> str:
    return f"{BASE_URL}/{s.filter_id}/{s.region}/index_{RESOLUTION}.json"


def week_url(s: Series, ts_ms: int) -> str:
    return f"{BASE_URL}/{s.filter_id}/{s.region}/{s.filter_id}_{s.region}_{RESOLUTION}_{ts_ms}.json"


def series_dir(raw: Path, s: Series) -> Path:
    return raw / s.dataset / s.region / RESOLUTION


def file_name(ts_ms: int, content: bytes) -> str:
    return f"{ts_ms}__{hashlib.sha256(content).hexdigest()[:8]}.json"


def weeks_to_fetch(timestamps: list[int], start_ms: int, have: set[int]) -> list[int]:
    """Weeks overlapping [start, now] that are missing, plus the most recent ones."""
    wanted = [t for t in timestamps if t + WEEK_MS > start_ms]
    recent = set(sorted(wanted)[-REFETCH_RECENT_WEEKS:])
    return [t for t in wanted if t not in have or t in recent]


def existing(raw: Path, s: Series) -> tuple[set[int], set[str]]:
    d = series_dir(raw, s)
    if not d.exists():
        return set(), set()
    names = {p.name for p in d.glob("*.json")}
    return {int(n.split("__")[0]) for n in names}, names


def get(session: requests.Session, url: str, retries: int = 4) -> bytes:
    for attempt in range(retries):
        try:
            r = session.get(url, timeout=30)
            if r.status_code == 200:
                return r.content
            if r.status_code not in (429, 500, 502, 503, 504):
                r.raise_for_status()
        except requests.RequestException:
            if attempt == retries - 1:
                raise
        time.sleep(2**attempt)
    raise RuntimeError(f"giving up on {url}")


def valid(content: bytes) -> bool:
    try:
        d = json.loads(content)
    except ValueError:
        return False
    return isinstance(d.get("series"), list)


def sync_series(session: requests.Session, raw: Path, s: Series, start_ms: int) -> tuple[int, int]:
    idx = json.loads(get(session, index_url(s)))["timestamps"]
    have_ts, have_names = existing(raw, s)
    written = unchanged = 0
    out = series_dir(raw, s)
    out.mkdir(parents=True, exist_ok=True)
    for ts in weeks_to_fetch(idx, start_ms, have_ts):
        content = get(session, week_url(s, ts))
        if not valid(content):
            raise ValueError(f"not SMARD chart data: {week_url(s, ts)}")
        name = file_name(ts, content)
        if name in have_names:
            unchanged += 1
            continue
        tmp = out / f".{name}.tmp"
        tmp.write_bytes(content)
        tmp.rename(out / name)  # Auto Loader never sees a half-written file
        written += 1
        time.sleep(0.05)
    return written, unchanged


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-volume", required=True)
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args(argv)

    raw = Path(args.raw_volume)
    start = datetime.combine(date.fromisoformat(args.start), datetime.min.time(), timezone.utc)
    start_ms = int(start.timestamp() * 1000)

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    t0 = time.time()
    failures: list[str] = []
    total_w = total_u = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(sync_series, session, raw, s, start_ms): s for s in SERIES}
        for f in as_completed(futs):
            s = futs[f]
            try:
                w, u = f.result()
                total_w, total_u = total_w + w, total_u + u
                print(f"{s.dataset}/{s.region}: {w} new, {u} unchanged", flush=True)
            except Exception as e:  # report all failures, then fail the task
                failures.append(f"{s.dataset}/{s.region}: {e}")
    print(f"done in {time.time() - t0:.0f}s: {total_w} files written, {total_u} unchanged")
    if failures:
        print("FAILED:\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # No sys.exit(): serverless runs the file under IPython, where SystemExit(0)
    # counts as a failure. Raise only when something actually failed.
    if main() != 0:
        raise RuntimeError("SMARD download failed for some series, see log above")
