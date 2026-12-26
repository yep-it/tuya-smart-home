import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from fakes import make_engine
from smarthome.store import Level
from smarthome.ui import common
from smarthome.ui.tray import TrayPanel, icon_text, tooltip


@pytest.fixture
def engine(tmp_path, qapp):
    e = make_engine(tmp_path, powers={"sw": {"lamp"}})
    e.links["meter"].connect(e.clock, d1=True, d19=123578, d20=23616, d132="off")
    e.links["heater"].connect(e.clock, d1=True, d2=21, d3=20, d4="1000w", d13="c")
    e.links["lamp"].connect(e.clock, d20=True, d21="colour", d24="003903e803e8")
    e.links["plug"].connect(e.clock, d1=True, d22=0)
    yield e
    e.stop()


@pytest.fixture
def panel(engine, qtbot):
    p = TrayPanel(engine)
    qtbot.addWidget(p)
    p.show()
    return p


@pytest.fixture
def answer(monkeypatch):
    """Answers confirmation boxes; collects their texts."""
    asked = []

    def set_answer(yes):
        def fake(parent, title, text, action):
            asked.append(text)
            return yes
        monkeypatch.setattr(common, "ask_person", fake)
        return asked
    return set_answer


def click(qtbot, widget):
    qtbot.mouseClick(widget, Qt.MouseButton.LeftButton)


def test_header(panel):
    assert panel.power.text() == "1,236 W"
    assert "236 V" in panel.power_note.text()
    assert panel.temperature.text() == "20 °C"


def test_rows_describe_each_device(panel):
    assert panel.rows["heater"].note.text() == "Target 21 °C, 1000 W"
    assert panel.rows["plug"].note.text() == "0 W"


def test_locked_device_has_a_padlock_and_no_switch(panel, engine, qtbot):
    row = panel.rows["lamp"]
    assert row.switch.isHidden() and not row.padlock.isHidden()
    assert row.state.text() == "On"
    click(qtbot, row.switch)
    assert engine.links["lamp"].sent == []


def test_locking_updates_the_row(panel, engine):
    engine.gate.lock("plug")
    assert panel.rows["plug"].switch.isHidden()


def test_meter_has_readings_and_no_switch(panel):
    assert panel.rows["meter"].switch.isHidden() and panel.rows["meter"].padlock.isHidden()


def test_switch_shows_working_then_what_the_device_says(panel, engine, qtbot):
    row, link = panel.rows["plug"], engine.links["plug"]
    click(qtbot, row.switch)
    assert link.sent == [{"1": False}]
    assert row.note.text() == "Working…"
    assert row.switch.on is True and row.switch.busy
    link.report(d1=False)
    link.result("confirmed")
    assert row.switch.on is False and row.switch.isEnabled() and not row.switch.busy


def test_unconfirmed_change_is_shown_as_unknown(panel, engine, qtbot):
    row, link = panel.rows["plug"], engine.links["plug"]
    click(qtbot, row.switch)
    link.result("unknown")
    assert row.note.text() == "State unknown, checking…"
    assert row.switch.on is None


def test_offline_device_shows_when_it_was_last_seen(panel, engine):
    engine.links["plug"].drop(engine.clock)
    row = panel.rows["plug"]
    assert row.note.text().startswith("Offline, last seen ")
    assert not row.switch.isEnabled()
    assert panel.rows["sw"].note.text() == "Offline"


@pytest.mark.parametrize("yes, sent", [(True, [{"1": False}]), (False, [])])
def test_ask_first_shows_a_question(panel, engine, qtbot, answer, yes, sent):
    engine.gate.set_ask("plug")
    asked = answer(yes)
    click(qtbot, panel.rows["plug"].switch)
    assert len(asked) == 1 and "Smart Plug" in asked[0]
    assert engine.links["plug"].sent == sent


def test_switching_off_what_powers_a_locked_light_is_refused(panel, engine, qtbot, answer):
    asked = answer(True)
    engine.links["sw"].connect(engine.clock, d1=True)
    click(qtbot, panel.rows["sw"].switch)
    assert engine.links["sw"].sent == [] and asked == []
    assert "Bedroom Light, which is locked" in panel.notice.text()


def test_lock_everything_locks_at_once_and_lists_countdowns(panel, engine, qtbot):
    engine.links["heater"].report(d19="2h", d20=90)
    click(qtbot, panel.lock_all)
    assert all(engine.gate.level(d) is Level.LOCKED for d in engine.device_ids())
    assert "Heater" in panel.notice.text() and "1 h 30 min" in panel.notice.text()


def test_hidden_device_is_not_listed(engine, qtbot):
    engine.settings.device("sw").in_tray = False
    p = TrayPanel(engine)
    qtbot.addWidget(p)
    assert "sw" not in p.rows


def test_alarm_is_shown(panel, engine):
    assert panel.alarm.isHidden()
    engine.links["meter"].report(d132="olcp")
    assert not panel.alarm.isHidden() and "Earth leakage" in panel.alarm.text()


def test_icon_and_tooltip(engine):
    assert icon_text(engine) == "1.2k"
    engine.links["meter"].report(d19=85000)
    assert icon_text(engine) == "850"
    assert tooltip(engine) == "Smart Home\nPower: 850 W, 236 V\nRoom: 20 °C"
    engine.settings.tray_shows_power = False
    assert icon_text(engine) == ""
    engine.settings.tray_shows_power = True
    engine.links["meter"].drop(engine.clock)
    assert icon_text(engine) == ""
    assert "Power" not in tooltip(engine)


def test_question_box_defaults_to_cancel(qtbot):
    box = common.QuestionBox(None, "Title", "Text", "Cut power")
    qtbot.addWidget(box)
    assert box.cancel.isDefault() and not box.yes.isDefault()
    assert box.yes.text() == "Cut power"
    box.show()
    qtbot.keyClick(box, Qt.Key.Key_Return)
    assert box.result() == QDialog.DialogCode.Rejected


def test_offline_device_does_not_look_on(panel, engine):
    for device in ("plug", "lamp"):
        engine.links[device].drop(engine.clock)
    assert panel.rows["plug"].switch.on is None
    assert panel.rows["lamp"].state.isHidden() and not panel.rows["lamp"].padlock.isHidden()
