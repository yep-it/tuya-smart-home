import pytest

from fakes import Clock, make_engine
from smarthome.gate import Allow, Ask, Refuse
from smarthome.store import Level


@pytest.fixture
def engine(tmp_path, qapp):
    e = make_engine(tmp_path, levels={"lamp": Level.NORMAL})
    yield e
    e.stop()


def light_on(engine, **dps):
    link = engine.links["lamp"]
    link.connect(engine.clock, **{"d20": True, "d21": "white", "d22": 500, "d23": 400, "d24": "003903e803e8", **dps})
    return link


def test_change_goes_through_the_gate_and_shows_working(engine):
    link = engine.links["plug"]
    link.connect(engine.clock, d1=True)
    assert isinstance(engine.request("plug", {"1": False}, "tray", "Turn off"), Allow)
    view = engine.view("plug")
    assert link.sent == [{"1": False}]
    assert view.is_working("1")
    assert view.value("1") is True  # still what the device last said
    link.report(d1=False)
    link.result("confirmed")
    assert not view.is_working("1")
    assert view.value("1") is False


def test_unknown_result_is_shown_until_the_device_reports(engine):
    link = engine.links["plug"]
    link.connect(engine.clock, d1=True)
    engine.request("plug", {"1": False}, "tray", "Turn off")
    link.result("unknown")
    assert engine.view("plug").is_unknown("1")
    link.report(d23=2254)
    assert engine.view("plug").is_unknown("1")
    link.report(d1=True)
    assert not engine.view("plug").is_unknown("1")


def test_refused_change_is_logged_and_told(engine, qtbot):
    engine.gate.lock("lamp")
    with qtbot.waitSignal(engine.message) as told:
        assert isinstance(engine.request("lamp", {"20": False}, "hotkey", "Turn off"), Refuse)
    assert "locked" in told.args[0]
    entry = engine.activity.entries()[0]
    assert (entry.device, entry.source, entry.outcome) == ("lamp", "hotkey", "refused")
    assert engine.links["lamp"].sent == []


def test_confirmed_question_is_sent(engine):
    link = engine.links["meter"]
    link.connect(engine.clock, d1=True)
    question = engine.request("meter", {"108": 5}, "window", "Screen brightness")
    assert isinstance(question, Ask) and link.sent == []
    engine.confirm(question.token)
    assert link.sent == [{"108": 5}]
    link.result("confirmed")
    assert engine.activity.entries()[0].outcome == "confirmed"


def test_cancelled_question_sends_nothing(engine):
    question = engine.request("meter", {"1": False}, "window", "Cut power")
    engine.cancel(question.token)
    assert isinstance(engine.confirm(question.token), Refuse)
    assert engine.links["meter"].sent == []


def test_starting_and_reconnecting_send_nothing(engine):
    engine.start()
    for link in engine.links.values():
        link.connect(engine.clock, d1=True)
        link.drop(engine.clock)
        link.connect(engine.clock, d1=True)
    assert all(link.started and link.sent == [] for link in engine.links.values())


@pytest.mark.parametrize("mode, sent", [
    ("white", {"22": 300}), ("colour", {"24": "003903e8012c"}),
])
def test_brightness_depends_on_the_mode(engine, mode, sent):
    link = light_on(engine, d21=mode)
    engine.set_brightness("lamp", 300, "window")
    assert link.sent == [sent]
    assert engine.brightness("lamp") == {"white": 500, "colour": 1000}[mode]


def test_looks(engine):
    link = light_on(engine, d21="colour")
    engine.save_look("lamp", "Evening")
    link.report(d21="white", d22=1000)
    assert isinstance(engine.apply_look("lamp", "Evening", "window"), Allow)
    assert link.sent == [{"21": "colour", "24": "003903e803e8"}]


@pytest.mark.parametrize("mode, dps", [
    ("white", {"21": "white", "22": 500, "23": 400}), ("scene", {"21": "scene", "25": "AABB"}),
])
def test_look_stores_the_values_of_its_mode(engine, mode, dps):
    light_on(engine, d21=mode, d25="AABB")
    engine.save_look("lamp", "x")
    assert engine.settings.device("lamp").looks["x"] == dps


def test_look_needs_the_light_on_and_the_gate(engine):
    link = light_on(engine)
    engine.save_look("lamp", "Evening")
    link.report(d20=False)
    refused = engine.apply_look("lamp", "Evening", "window")
    assert isinstance(refused, Refuse) and "on first" in refused.reason
    link.report(d20=True)
    engine.gate.lock("lamp")
    assert isinstance(engine.apply_look("lamp", "Evening", "window"), Refuse)
    assert link.sent == []


def test_new_heater_level_is_remembered(tmp_path, engine):
    engine.links["heater"].connect(engine.clock, d4="1000w")
    engine.links["heater"].report(d4="2000w")
    assert engine.settings.device("heater").seen["4"] == ["1000w", "2000w"]
    assert isinstance(engine.request("heater", {"4": "1000w"}, "window", "x"), Allow)


def test_readings_go_to_history(engine):
    engine.links["meter"].connect(engine.clock, d19=123578, d20=23616, d123=919)
    at = engine.clock.wall()
    assert engine.history.series("meter", "power", at - 60, at + 60)[0][1] == pytest.approx(1235.78)
    assert engine.history.series("meter", "voltage", at - 60, at + 60)[0][1] == pytest.approx(236.16)


def test_odd_reading_does_not_reach_history(engine):
    engine.links["meter"].connect(engine.clock, d19="oops", d20=None)
    at = engine.clock.wall()
    assert engine.history.series("meter", "power", at - 60, at + 60) == []


def test_timed_unlock_ends_through_the_timer(engine, qtbot):
    engine.gate.lock("lamp")
    engine.gate.unlock("lamp", 10)
    engine.clock.pass_time(600)
    with qtbot.waitSignal(engine.changed):
        engine.tick()
    assert engine.gate.level("lamp") is Level.LOCKED


def test_protection_survives_a_restart(tmp_path, qapp):
    clock = Clock()
    first = make_engine(tmp_path, clock)
    first.gate.unlock("lamp", 10)
    first.gate.set_powers("sw", {"lamp"})
    first.stop()
    second = make_engine(tmp_path, clock)
    assert second.gate.level("lamp") is Level.LOCKED
    assert second.gate.powers("sw") == {"lamp"}
    second.stop()


def test_do_not_contact(engine):
    engine.set_contact("plug", False)
    assert engine.links["plug"].contact is False
    assert engine.settings.device("plug").contact is False


def test_devices_are_listed_by_position_with_their_names(engine):
    engine.settings.device("sw").position = -1
    engine.settings.device("sw").name = "Lamp"
    assert engine.device_ids()[0] == "sw"
    assert engine.name("sw") == "Lamp"
    assert engine.name("plug") == "Smart Plug"
