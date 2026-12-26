"""Filling gaps in the history from Tuya's cloud."""

import json

import pytest

from fakes import Clock, make_engine
from smarthome.cloud import EXPIRED, CloudError, LogReader
from smarthome.cloud_history import HistoryFiller, ranges_without, to_minutes
from smarthome.keys import CloudAccess, CloudVault
from smarthome.profiles import profile_for

HOUR, DAY = 3600, 86400


class FakeTuya:
    """Tuya's log service: newest first, 100 rows a page."""

    def __init__(self, events, device="meter"):
        self.device = device
        self.events = sorted(events, key=lambda e: -e[0])  # (seconds, code, value)
        self.requests, self.fail, self.busy_at = [], None, {}

    def cloudrequest(self, url, query):
        self.requests.append((url, dict(query)))
        if self.fail:
            return self.fail
        if answer := self.busy_at.pop(len(self.requests), None):
            return answer
        rows = [e for e in self.events if query["start_time"] <= e[0] * 1000 <= query["end_time"]
                and e[1] in query["codes"].split(",") and url.split("/")[3] == self.device]
        first = int(query.get("start_row_key", 0))
        page = rows[first:first + query["size"]]
        more = first + len(page) < len(rows)
        return {"success": True, "result": {
            "logs": [{"event_time": int(t * 1000), "code": c, "value": v} for t, c, v in page],
            "has_next": more, **({"next_row_key": str(first + len(page))} if more else {})}}


@pytest.fixture
def engine(tmp_path, qapp):
    clock = Clock()
    clock.wall_time = 1_800_000_000 // 60 * 60
    e = make_engine(tmp_path, clock)
    yield e
    e.stop()


def meter_minutes(start, end, watts=100000):
    for i, t in enumerate(range(int(start), int(end), 60)):
        yield from ((t + 18, "cur_power", str(watts)), (t + 18, "cur_voltage", "23000"), (t + 18, "add_ele", str(100 + i // 6)))


def filler(engine, tuya, **kw):
    return HistoryFiller(engine, lambda access: LogReader(tuya), pause=0, cooldown=0, **kw)


ACCESS = CloudAccess("ID", "SECRET", "eu")


def test_night_with_the_pc_off_is_filled(engine):
    now = engine.clock.wall()
    for t in range(int(now - 10 * HOUR), int(now), 60):
        if not now - 8 * HOUR <= t < now - 2 * HOUR:
            engine.history.add("meter", "power", 500, t)
    tuya = FakeTuya(meter_minutes(now - 9 * HOUR, now - HOUR))
    added, problem = filler(engine, tuya).fill(ACCESS)
    assert problem == "" and added > 0
    points = engine.history.series("meter", "power", now - 10 * HOUR, now)
    assert None not in [v for _, v in points] and len(points) == 600
    values = dict(points)
    assert values[now - 5 * HOUR] == 1000 and values[now - 9 * HOUR] == 500  # own readings are kept


def test_energy_and_cost_use_the_filled_readings(engine):
    now = engine.clock.wall()
    engine.history.set_price(5, now - HOUR)
    engine.settings.price = 5
    filler(engine, FakeTuya(meter_minutes(now - 6 * HOUR, now - 300))).fill(ACCESS)
    # 355 minutes, one hundredth of a kWh every six minutes; the price also counts for the time before it was known
    assert engine.history.energy("meter", now - DAY, now).kwh == pytest.approx(0.59, abs=0.011)
    assert engine.history.cost("meter", now - DAY, now) == pytest.approx(0.59 * 5, abs=0.06)


def test_nothing_is_asked_twice(engine):
    now = engine.clock.wall()
    tuya = FakeTuya(meter_minutes(now - 6 * HOUR, now))
    f = filler(engine, tuya)
    f.fill(ACCESS)
    asked = len(tuya.requests)
    assert f.fill(ACCESS) == (0, "") and len(tuya.requests) == asked


def test_only_devices_with_readings_are_asked_and_only_for_those_values(engine):
    tuya = FakeTuya([])
    filler(engine, tuya).fill(ACCESS)
    asked = {(url.split("/")[3], q["codes"]) for url, q in tuya.requests}
    assert asked == {("meter", "cur_power,cur_voltage,add_ele"), ("heater", "temp_current"), ("plug", "cur_power,cur_voltage")}
    assert all(url.endswith("/logs") for url, _ in tuya.requests)
    assert "meter" in tuya.requests[0][0]  # the most important one first


def test_device_that_is_not_contacted_is_not_asked(engine):
    engine.settings.device("heater").contact = False
    tuya = FakeTuya([])
    filler(engine, tuya).fill(ACCESS)
    assert not any("heater" in url for url, _ in tuya.requests)


def test_asks_for_at_most_seven_days(engine):
    tuya = FakeTuya([])
    filler(engine, tuya).fill(ACCESS)
    now = engine.clock.wall()
    assert min(q["start_time"] for _, q in tuya.requests) >= (now - 7 * DAY - 3 * HOUR) * 1000


def test_limited_number_of_requests_newest_first_then_continues(engine):
    now = engine.clock.wall()
    tuya = FakeTuya(meter_minutes(now - 48 * HOUR, now))
    f = filler(engine, tuya, max_requests=20)
    f.fill(ACCESS)
    assert len(tuya.requests) <= 20
    values = dict(engine.history.series("meter", "power", now - 48 * HOUR, now))
    assert now - HOUR in values and now - 40 * HOUR not in values
    for _ in range(12):
        f.fill(ACCESS)
    assert now - 40 * HOUR in dict(engine.history.series("meter", "power", now - 48 * HOUR, now))


def test_readings_every_second_do_not_need_a_page_for_each_minute(engine):
    """With the meter's live refresh on, Tuya stores a reading every second."""
    now = engine.clock.wall()
    tuya = FakeTuya([(t, "cur_power", "100000") for t in range(int(now - 2 * HOUR), int(now))])
    engine.history.add("meter", "power", 1, now - 2 * HOUR - 60)
    filler(engine, tuya).fill(ACCESS)
    assert len([u for u, _ in tuya.requests if "meter" in u]) < 60
    assert None not in [v for t, v in engine.history.series("meter", "power", now - 2 * HOUR, now - 600)]


def test_values_reported_only_on_change_are_held():
    profile = profile_for("bhxql1zu67rovuxk")
    events = [(0, "temp_current", "20"), (30 * 60, "temp_current", "21"), (10 * HOUR, "temp_current", "18")]
    minutes = to_minutes(profile, events, 0, 11 * HOUR)["temperature"]
    assert (minutes[0], minutes[29 * 60], minutes[30 * 60]) == (20, 20, 21)
    assert 5 * HOUR not in minutes  # too long ago to be sure
    assert minutes[10 * HOUR] == 18


@pytest.mark.parametrize("value", ["oops", None, "", "true", [1]])
def test_odd_values_are_skipped(value):
    assert to_minutes(profile_for("y1kgvuhjplpctr1o"), [(0, "cur_power", value)], 0, 600).get("power", {}) == {}


def test_ranges():
    assert ranges_without([], 0, 600) == [(0, 600)]
    assert ranges_without([(0, 120), (300, 600)], 0, 600) == [(120, 300)]
    assert ranges_without([(300, 360), (0, 120), (100, 200)], 0, 600) == [(200, 300), (360, 600)]


@pytest.mark.parametrize("answer, text", [
    ({"success": False, "code": 28841002, "msg": "subscription has expired"}, EXPIRED),
    ({"success": False, "code": 28841101, "msg": "not subscribed SECRET"}, "Tuya refused"),
    (None, "reached"),
])
def test_problems_are_explained_and_retried_later(engine, answer, text):
    now = engine.clock.wall()
    tuya = FakeTuya(meter_minutes(now - 6 * HOUR, now))
    tuya.fail = answer or {"Error": "x"}
    f = filler(engine, tuya)
    added, problem = f.fill(ACCESS)
    assert added == 0 and text in problem and "SECRET" not in problem
    tuya.fail = None
    assert f.fill(ACCESS)[0] > 0


def test_access_is_stored_encrypted_and_can_be_removed(tmp_path):
    vault = CloudVault(tmp_path)
    assert vault.load() is None
    vault.save(ACCESS)
    assert b"SECRET" not in vault.path.read_bytes()
    assert CloudVault(tmp_path).load() == ACCESS
    assert "SECRET" not in repr(ACCESS) + repr(vault)
    vault.remove()
    assert vault.load() is None and not vault.path.exists()


def test_off_until_turned_on(engine, qtbot, tmp_path, monkeypatch):
    from smarthome.ui.settings_page import CloudHistorySettings
    (tmp_path / "tinytuya.json").write_text(json.dumps({"apiKey": "ID", "apiSecret": "SECRET", "apiRegion": "eu"}))
    now = engine.clock.wall()
    tuya = FakeTuya(meter_minutes(now - 6 * HOUR, now))
    vault = CloudVault(tmp_path)
    f = HistoryFiller(engine, lambda access: LogReader(tuya), pause=0, vault=vault)
    box = CloudHistorySettings(f, tmp_path)
    qtbot.addWidget(box)
    box.show()
    f.run()
    assert tuya.requests == [] and "Off" in box.status.text()
    box.form.region  # the form exists but nothing is stored before the person confirms
    assert box.form.use_wizard_file.isChecked() and vault.load() is None
    with qtbot.waitSignal(f.finished, timeout=5000):
        box.form.turn_on.click()
    assert vault.load() == ACCESS and tuya.requests
    qtbot.waitUntil(lambda: "added" in box.status.text())
    box.turn_off.click()
    assert vault.load() is None and "Off" in box.status.text()


def test_filling_does_not_block_and_stops_with_the_app(engine, qtbot, tmp_path):
    tuya = FakeTuya([])
    vault = CloudVault(tmp_path)
    vault.save(ACCESS)
    f = HistoryFiller(engine, lambda access: LogReader(tuya), pause=0, vault=vault)
    with qtbot.waitSignal(f.finished, timeout=5000):
        f.run()
    f.stop()
    f.run()
    assert len({u for u, _ in tuya.requests}) == 3


def test_log_reader_never_shows_the_secret():
    class Broken:
        def cloudrequest(self, url, query):
            raise RuntimeError("SECRET")

    with pytest.raises(CloudError) as error:
        LogReader(Broken()).page("d", "a", 0, 1)
    assert "SECRET" not in str(error.value)


TOO_FAST = {"success": False, "code": 40000309, "msg": "The log query is too frequent, please try again later!"}


def test_waits_and_goes_on_when_tuya_says_it_is_too_fast(engine):
    now = engine.clock.wall()
    tuya = FakeTuya(meter_minutes(now - 10 * HOUR, now))
    tuya.busy_at = {5: TOO_FAST, 6: TOO_FAST, 9: TOO_FAST}
    added, problem = filler(engine, tuya).fill(ACCESS)
    assert problem == ""
    power = dict(engine.history.series("meter", "power", now - 10 * HOUR, now - 300))
    assert None not in power.values() and len(power) >= 595


@pytest.mark.parametrize("answer", [TOO_FAST, {"success": False, "code": 1, "msg": "x"}])
def test_what_was_read_before_a_problem_is_kept_and_the_rest_follows(engine, answer):
    now = engine.clock.wall()
    tuya = FakeTuya(meter_minutes(now - 20 * HOUR, now))
    tuya.busy_at = {n: answer for n in range(6, 40)}
    f = filler(engine, tuya)
    added, problem = f.fill(ACCESS)
    assert added > 0 and problem
    assert now - HOUR in dict(engine.history.series("meter", "power", now - DAY, now))
    tuya.busy_at = {}
    assert f.fill(ACCESS)[1] == ""
    power = dict(engine.history.series("meter", "power", now - 20 * HOUR, now - 300))
    assert None not in power.values() and len(power) >= 1195


def test_quitting_ends_a_pause_at_once(engine):
    import threading
    import time
    tuya = FakeTuya([])
    tuya.fail = TOO_FAST
    f = HistoryFiller(engine, lambda access: LogReader(tuya), pause=0, cooldown=60)
    thread = threading.Thread(target=f.fill, args=(ACCESS,))
    thread.start()
    time.sleep(0.2)
    f.stop()
    thread.join(2)
    assert not thread.is_alive()


# Telling about an expired trial -----------------------------------------------------
EXPIRED_ANSWER = {"success": False, "code": 28841002, "msg": "Your subscription to cloud development plan has expired."}


@pytest.fixture
def told(engine):
    titles = []
    engine.alert.connect(lambda title, text: titles.append((title, text)))
    return titles


def run_once(engine, qtbot, tuya, tmp_path):
    vault = CloudVault(tmp_path)
    vault.save(ACCESS)
    f = HistoryFiller(engine, lambda access: LogReader(tuya), pause=0, cooldown=0, vault=vault)
    with qtbot.waitSignal(f.finished, timeout=5000):
        f.run()
    engine.tick()
    return f


def test_expired_trial_gives_one_notification(engine, qtbot, tmp_path, told):
    tuya = FakeTuya([])
    tuya.fail = EXPIRED_ANSWER
    f = run_once(engine, qtbot, tuya, tmp_path)
    assert len(told) == 1 and "trial" in told[0][0].lower()
    assert "iot.tuya.com" in told[0][1] and "7 days" in told[0][1]
    for _ in range(5):
        engine.clock.pass_time(1800)
        with qtbot.waitSignal(f.finished, timeout=5000):
            f.run()
        engine.tick()
    assert len(told) == 1


def test_reminder_comes_back_after_three_days_also_after_a_restart(engine, qtbot, tmp_path, told):
    tuya = FakeTuya([])
    tuya.fail = EXPIRED_ANSWER
    run_once(engine, qtbot, tuya, tmp_path)
    from smarthome.store import Store
    assert Store(tmp_path).settings.trial_told == engine.clock.wall()
    engine.clock.pass_time(2 * DAY)
    engine.tick()
    assert len(told) == 1
    engine.clock.pass_time(DAY)
    engine.tick()
    assert len(told) == 2


def test_no_reminder_after_renewing_or_turning_off(engine, qtbot, tmp_path, told):
    tuya = FakeTuya([])
    tuya.fail = EXPIRED_ANSWER
    f = run_once(engine, qtbot, tuya, tmp_path)
    tuya.fail = None
    with qtbot.waitSignal(f.finished, timeout=5000):
        f.run()
    engine.clock.pass_time(4 * DAY)
    engine.tick()
    assert len(told) == 1
    tuya.fail = EXPIRED_ANSWER
    engine.clock.pass_time(4 * DAY)
    with qtbot.waitSignal(f.finished, timeout=5000):
        f.run()
    f.turn_off()
    engine.tick()
    assert len(told) == 1 and f.vault.load() is None


def test_trial_notification_respects_notifications_off(engine, qtbot, tmp_path, told):
    engine.settings.notifications = False
    tuya = FakeTuya([])
    tuya.fail = EXPIRED_ANSWER
    run_once(engine, qtbot, tuya, tmp_path)
    assert told == [] and engine.settings.trial_told == 0


def test_no_internet_is_not_an_expired_trial(engine, qtbot, tmp_path, told):
    tuya = FakeTuya([])
    tuya.fail = {"Error": "no connection"}
    run_once(engine, qtbot, tuya, tmp_path)
    assert told == []


def test_expired_trial_while_signing_in_is_recognised(monkeypatch):
    import smarthome.cloud as module

    class Cloud:
        def __init__(self, **kw):
            self.error = {"Error": "Cloud _gettoken() failed", "Payload": "code 28841002: subscription has expired"}

    monkeypatch.setattr(module.tinytuya, "Cloud", Cloud)
    with pytest.raises(CloudError) as error:
        module.connect(ACCESS)
    assert str(error.value) == EXPIRED
