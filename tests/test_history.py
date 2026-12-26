import csv
from datetime import date, datetime, timedelta, timezone, tzinfo

import pytest

from smarthome.gate import Change
from smarthome.history import ActivityLog, History, day_bounds
from smarthome.profiles import profile_for

T0 = 1_800_000_000 - 1_800_000_000 % 60
MINUTE, HOUR, DAY = 60, 3600, 86400


@pytest.fixture
def history(tmp_path):
    h = History(tmp_path / "history.db")
    yield h
    h.close()


def test_one_average_per_minute(history):
    for second, watts in ((0, 100), (20, 200), (40, 300), (60, 50)):
        history.add("m", "power", watts, T0 + second)
    assert history.series("m", "power", T0, T0 + HOUR) == [(T0, 200), (T0 + 60, 50)]


def test_same_minute_after_a_restart_is_still_averaged(tmp_path):
    for watts in (100, 300):
        h = History(tmp_path / "h.db")
        h.add("m", "power", watts, T0)
        h.close()
    assert History(tmp_path / "h.db").series("m", "power", T0, T0 + 60) == [(T0, 200)]


def test_time_with_the_pc_off_is_a_gap(history):
    history.add("m", "power", 100, T0)
    history.add("m", "power", 120, T0 + HOUR)
    assert history.series("m", "power", T0, T0 + DAY) == [(T0, 100), (T0 + 60, None), (T0 + HOUR, 120)]


def test_long_series_is_shortened(history):
    for minute in range(600):
        history.add("m", "power", minute % 2 * 100, T0 + minute * 60)
    points = history.series("m", "power", T0, T0 + 600 * 60, points=60)
    assert 50 <= len(points) <= 70
    assert all(value == 50 for _, value in points[1:-1])


def test_meter_total_covers_a_gap(history):
    history.add("m", "energy_total", 10.0, T0)
    history.add("m", "energy_total", 12.5, T0 + 8 * HOUR)
    energy = history.energy("m", T0, T0 + DAY)
    assert energy.kwh == pytest.approx(2.5)
    assert energy.estimated is False
    assert energy.gaps == [(T0, T0 + 8 * HOUR, pytest.approx(2.5))]


def test_use_across_midnight_counts_from_the_last_reading(history):
    history.add("m", "energy_total", 10.0, T0 - 60)
    history.add("m", "energy_total", 10.2, T0 + 60)
    assert history.energy("m", T0, T0 + DAY).kwh == pytest.approx(0.2)


def test_meter_reset_is_not_negative_use(history):
    for i, total in enumerate((10.0, 11.0, 0.0, 0.5)):
        history.add("m", "energy_total", total, T0 + i * 60)
    assert history.energy("m", T0, T0 + HOUR).kwh == pytest.approx(1.5)


def test_plug_energy_is_an_estimate_from_power(history):
    for minute in range(60):
        history.add("p", "power", 1000, T0 + minute * 60)
    energy = history.energy("p", T0, T0 + HOUR)
    assert energy.kwh == pytest.approx(1.0)
    assert energy.estimated is True
    assert "energy_total" not in profile_for("hlfmbtcfrcqvnqja").metrics


def test_no_data_is_not_zero(history):
    assert history.energy("m", T0, T0 + DAY) is None
    assert history.cost("m", T0, T0 + DAY) is None


def test_new_price_applies_from_that_moment(history):
    history.set_price(10, T0 - 1)
    history.add("m", "energy_total", 0.0, T0)
    history.add("m", "energy_total", 1.0, T0 + HOUR)
    history.set_price(20, T0 + HOUR + 1)
    history.add("m", "energy_total", 3.0, T0 + 2 * HOUR)
    assert history.cost("m", T0, T0 + DAY) == pytest.approx(1 * 10 + 2 * 20)


def test_cost_needs_a_price(history):
    history.add("m", "energy_total", 0.0, T0)
    history.add("m", "energy_total", 1.0, T0 + 60)
    assert history.cost("m", T0, T0 + HOUR) is None


def test_plug_cost_uses_the_estimate(history):
    history.set_price(10, T0 - 1)
    for minute in range(60):
        history.add("p", "power", 500, T0 + minute * 60)
    assert history.cost("p", T0, T0 + HOUR) == pytest.approx(5)


class ClocksChange(tzinfo):
    """UTC+2 until 28 March 2027 at 03:00, then UTC+3."""

    def utcoffset(self, dt):
        return timedelta(hours=3 if dt.replace(tzinfo=None) >= datetime(2027, 3, 28, 3) else 2)

    def dst(self, dt):
        return timedelta(0)

    def tzname(self, dt):
        return "test"


def test_day_is_23_hours_when_clocks_go_forward():
    start, end = day_bounds(date(2027, 3, 28), ClocksChange())
    assert end - start == 23 * HOUR
    assert day_bounds(date(2027, 3, 29), ClocksChange())[0] == end


def test_daily_energy(history):
    start, _ = day_bounds(date(2027, 1, 10), timezone.utc)
    for hours, total in ((0, 0.0), (12, 2.0), (30, 5.0)):
        history.add("m", "energy_total", total, start + hours * HOUR)
    days = history.daily("m", date(2027, 1, 9), 3, timezone.utc)
    assert [(d.day, e and round(e.kwh, 6)) for d, e in days] == [(9, None), (10, 2.0), (11, 3.0)]


def test_old_history_is_removed(history):
    history.add("m", "power", 1, T0 - 366 * DAY)
    history.add("m", "energy_total", 1, T0 - 366 * DAY)
    history.add("m", "power", 2, T0 - 364 * DAY)
    history.prune(T0, keep_days=365)
    assert [v for _, v in history.series("m", "power", 0, T0) if v is not None] == [2]
    assert history.energy("m", 0, T0).estimated is True


def test_export(history, tmp_path):
    history.add("m", "power", 1235.78, T0)
    history.add("m", "energy_total", 0.919, T0)
    path = tmp_path / "out.csv"
    history.export_csv(path, {"m": "Energy meter"})
    rows = list(csv.reader(path.open(encoding="utf-8-sig")))
    assert rows[0] == ["Time", "Device", "Reading", "Value"]
    assert sorted(r[1:] for r in rows[1:]) == [["Energy meter", "energy_total", "0.919"],
                                               ["Energy meter", "power", "1235.78"]]


def test_damaged_file_is_kept_aside(tmp_path):
    path = tmp_path / "history.db"
    path.write_bytes(b"not a database, but maybe someone wants it" * 50)
    h = History(path)
    h.add("m", "power", 5, T0)
    assert h.series("m", "power", T0, T0 + 60) == [(T0, 5)]
    assert len(list(tmp_path.glob("history-damaged-*.db"))) == 1
    h.close()


def test_activity_log(tmp_path):
    h = History(tmp_path / "history.db")
    log = ActivityLog(h)
    old, new = T0 - 91 * DAY, T0
    log.add(Change("v", {"20": False}, "tray", "Turn off"), "refused", "Lamp is locked.", at=new)
    log.add(Change("p", {"1": True}, "window", "Turn on"), "confirmed", at=old)
    h.prune(T0, keep_days=365)
    assert [(e.at, e.device, e.label, e.source, e.outcome, e.detail) for e in log.entries()] == [
        (new, "v", "Turn off", "tray", "refused", "Lamp is locked.")]
    h.close()
