import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "ingest"))
import smard_download as sd  # noqa: E402

W = sd.WEEK_MS


def test_series_ids_and_regions():
    assert len(sd.SERIES) == 25
    assert sd.Series("day_ahead_price", 4169, "DE-LU") in sd.SERIES
    assert not [s for s in sd.SERIES if s.dataset == "gen_wind_offshore" and s.region == "Amprion"]


def test_urls():
    s = sd.Series("grid_load", 410, "DE")
    assert sd.index_url(s).endswith("/410/DE/index_hour.json")
    assert sd.week_url(s, 123).endswith("/410/DE/410_DE_hour_123.json")


def test_file_name_changes_with_content():
    assert sd.file_name(5, b"a") != sd.file_name(5, b"b")
    assert sd.file_name(5, b"a").startswith("5__")


def test_weeks_to_fetch_skips_old_existing_but_refetches_recent():
    idx = [i * W for i in range(10)]
    start = 2 * W + 1  # week 1 overlaps the start, week 0 does not
    have = set(idx)
    got = sd.weeks_to_fetch(idx, start, have)
    assert got == idx[-sd.REFETCH_RECENT_WEEKS:]
    assert sd.weeks_to_fetch(idx, start, set()) == idx[2:]


def test_weeks_to_fetch_includes_week_overlapping_start():
    idx = [0, W, 2 * W]
    assert sd.weeks_to_fetch(idx, W + 5, set()) == [W, 2 * W]


def test_existing_reads_names(tmp_path):
    s = sd.Series("gen_pv", 4068, "DE")
    d = sd.series_dir(tmp_path, s)
    d.mkdir(parents=True)
    (d / "100__abcdef12.json").write_text("{}")
    ts, names = sd.existing(tmp_path, s)
    assert ts == {100} and names == {"100__abcdef12.json"}


def test_valid():
    assert sd.valid(b'{"series": [[1, 2.0]]}')
    assert not sd.valid(b"<html>")
