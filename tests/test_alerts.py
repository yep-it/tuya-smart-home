from datetime import datetime

import pytest

from fakes import make_engine
from smarthome.alerts import in_quiet_hours


@pytest.fixture
def engine(tmp_path, qapp):
    e = make_engine(tmp_path)
    e.alerts_seen = []
    e.alert.connect(lambda title, text: e.alerts_seen.append(title))
    yield e
    e.stop()


def pass_time(engine, seconds, step=10):
    for _ in range(int(seconds / step)):
        engine.clock.pass_time(step)
        engine.tick()


def test_heater_reminder_fires_once_and_sends_nothing(engine):
    link = engine.links["heater"]
    link.connect(engine.clock, d1=True)
    pass_time(engine, 3 * 3600 - 60, 60)
    assert engine.alerts_seen == []
    pass_time(engine, 4 * 3600, 60)
    assert engine.alerts_seen == ["Heater is still on"]
    assert link.sent == []


def test_heater_reminder_starts_again_after_it_was_off(engine):
    link = engine.links["heater"]
    link.connect(engine.clock, d1=True)
    pass_time(engine, 2 * 3600, 60)
    link.report(d1=False)
    pass_time(engine, 60, 60)
    link.report(d1=True)
    pass_time(engine, 2 * 3600, 60)
    assert engine.alerts_seen == []


def test_power_alert_needs_a_minute_above_the_limit(engine):
    engine.settings.power_alert_w = 2000
    link = engine.links["meter"]
    link.connect(engine.clock, d19=250000)
    pass_time(engine, 50)
    link.report(d19=100000)
    pass_time(engine, 20)
    link.report(d19=250000)
    pass_time(engine, 50)
    assert engine.alerts_seen == []
    pass_time(engine, 120)
    assert engine.alerts_seen == ["High power use"]


@pytest.fixture
def quiet_now(engine):
    now = datetime.fromtimestamp(engine.clock.wall())
    engine.settings.quiet_from = f"{now.hour:02}:00"
    engine.settings.quiet_to = f"{(now.hour + 2) % 24:02}:00"


def test_meter_alarm_ignores_quiet_hours(engine, quiet_now):
    engine.links["meter"].connect(engine.clock, d132="ocp")
    pass_time(engine, 60)
    assert engine.alerts_seen == ["Energy meter alarm: Over-current"]


def test_meter_alarm_respects_notifications_off_but_is_still_shown(engine):
    engine.settings.notifications = False
    engine.links["meter"].connect(engine.clock, d132="ocp")
    pass_time(engine, 60)
    assert engine.alerts_seen == []
    assert engine.active_alarm() == "Energy meter alarm: Over-current"


def test_other_alerts_wait_for_quiet_hours(engine, quiet_now):
    engine.settings.power_alert_w = 2000
    engine.links["meter"].connect(engine.clock, d19=250000)
    pass_time(engine, 120)
    assert engine.alerts_seen == []


def test_offline_alert_only_when_wanted(engine):
    engine.settings.device("plug").notify_offline = True
    for d in ("plug", "sw"):
        engine.links[d].connect(engine.clock, d1=True)
        engine.links[d].drop(engine.clock)
    pass_time(engine, 20)
    assert engine.alerts_seen == []
    pass_time(engine, 120)
    assert engine.alerts_seen == ["Smart Plug is offline"]


@pytest.mark.parametrize("start, end, hour, quiet", [
    ("22:00", "07:00", 23, True), ("22:00", "07:00", 6, True), ("22:00", "07:00", 7, False),
    ("13:00", "15:00", 14, True), ("13:00", "15:00", 16, False), ("", "", 3, False), ("x", "07:00", 3, False),
])
def test_quiet_hours(start, end, hour, quiet):
    assert in_quiet_hours(start, end, datetime(2027, 1, 1, hour)) is quiet
