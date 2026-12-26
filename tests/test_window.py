import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QCloseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QSlider

from fakes import make_engine
from smarthome.store import Level
from smarthome.ui import common, device_page
from smarthome.ui.window import MainWindow


@pytest.fixture
def engine(tmp_path, qapp):
    e = make_engine(tmp_path, levels={"meter": Level.NORMAL}, powers={"sw": {"lamp"}})
    e.links["meter"].connect(e.clock, d1=True, d19=123578, d20=23616, d18=5261, d123=919, d132="off", d9=0,
                             d104=2650, d108=9, d107="english", d999=42)
    e.links["heater"].connect(e.clock, d1=True, d2=21, d3=20, d4="1000w", d13="c", d14=70, d15=68, d19="cancel")
    e.links["lamp"].connect(e.clock, d20=True, d21="white", d22=500, d23=400, d24="003903e803e8", d26=0)
    e.links["plug"].connect(e.clock, d1=True, d9=0, d22=0, d23=2254)
    yield e
    e.stop()


@pytest.fixture
def window(engine, qtbot):
    w = MainWindow(engine)
    qtbot.addWidget(w)
    w.show()
    return w


def page(window, device):
    window.show_device(device)
    return window.pages[device]


@pytest.fixture
def answers(monkeypatch):
    """Answers every question with `answers.yes`, and keeps the texts."""
    class Answers:
        yes, texts = True, []
    Answers.texts = []

    def fake(parent, title, text, action):
        Answers.texts.append(text)
        return Answers.yes
    monkeypatch.setattr(common, "ask_person", fake)
    return Answers


def click(qtbot, widget):
    assert widget.isEnabled() and not widget.isHidden()
    qtbot.mouseClick(widget, Qt.MouseButton.LeftButton)


def texts(widget):
    return "\n".join(label.text() for label in widget.findChildren(QLabel) if not label.isHidden())


# Locked ----------------------------------------------------------------------
def test_locked_controls_are_disabled_with_the_reason(window):
    p = page(window, "lamp")
    assert p.editors and not any(e.control_enabled() for e in p.editors.values())
    assert not p.switch.isEnabled()
    assert "Bedroom Light is locked" in p.lock_notice.text() and not p.lock_notice.isHidden()


def test_lock_text_says_it_covers_only_this_app(window):
    text = texts(page(window, "lamp").protection)
    for part in ("only this app", "Tuya phone app", "wall switch"):
        assert part in text


def test_unlocking_offers_ten_minutes_or_until_locked(window, engine, qtbot, monkeypatch):
    p = page(window, "lamp")
    offered = []

    def choose(self):
        offered.extend(b.text() for b in self.choices)
        return choice
    monkeypatch.setattr(device_page.UnlockBox, "ask", choose)
    choice = None
    click(qtbot, p.unlock)
    assert engine.gate.level("lamp") is Level.LOCKED
    assert offered == ["For 10 minutes", "Until I lock it again", "Cancel"]
    choice = 10
    click(qtbot, p.unlock)
    assert engine.gate.level("lamp") is Level.ASK and engine.gate.unlock_ends("lamp")
    assert p.set_normal.isHidden()  # not during a timed unlock
    assert "locks again at" in p.level_text.text()


def test_normal_is_a_separate_confirmed_step(window, engine, qtbot, answers):
    engine.gate.unlock("lamp")
    p = page(window, "lamp")
    answers.yes = False
    click(qtbot, p.set_normal)
    assert engine.gate.level("lamp") is Level.ASK
    answers.yes = True
    click(qtbot, p.set_normal)
    assert engine.gate.level("lamp") is Level.NORMAL


def test_locking_warns_about_a_running_countdown(window, engine, qtbot, monkeypatch):
    engine.links["plug"].report(d9=1800)
    p = page(window, "plug")
    asked = []
    monkeypatch.setattr(device_page, "ask_about_countdowns", lambda *a: asked.append(a[-1]) or reply)
    reply = None
    click(qtbot, p.lock)
    assert engine.gate.level("plug") is Level.NORMAL and "30 min" in asked[0]
    reply = "cancel countdown"
    click(qtbot, p.lock)
    assert engine.links["plug"].sent == [{"9": 0}]
    assert engine.gate.level("plug") is Level.NORMAL  # not before the device confirms
    engine.links["plug"].report(d9=0)
    assert engine.gate.level("plug") is Level.LOCKED


def test_lock_anyway(window, engine, qtbot, monkeypatch):
    engine.links["plug"].report(d9=1800)
    monkeypatch.setattr(device_page, "ask_about_countdowns", lambda *a: "lock anyway")
    click(qtbot, page(window, "plug").lock)
    assert engine.gate.level("plug") is Level.LOCKED and engine.links["plug"].sent == []


def test_undo_lock_everything(window, engine, qtbot, answers):
    assert window.undo_lock_all.isHidden()
    engine.gate.lock_all()
    click(qtbot, window.undo_lock_all)
    assert engine.gate.level("plug") is Level.NORMAL and engine.gate.level("lamp") is Level.LOCKED


# Sliders ---------------------------------------------------------------------
def drag(slider, values):
    slider.setSliderDown(True)
    for v in values:
        slider.setSliderPosition(v)


def test_slider_sends_once_on_release(window, engine):
    engine.gate.unlock("lamp"), engine.gate.set_normal("lamp")
    slider = page(window, "lamp").editors["brightness"].slider
    drag(slider, [550, 600, 700])
    assert engine.links["lamp"].sent == []
    slider.setSliderDown(False)
    assert engine.links["lamp"].sent == [{"22": 700}]


def test_change_from_the_phone_during_a_drag(window, engine):
    engine.gate.unlock("lamp"), engine.gate.set_normal("lamp")
    editor = page(window, "lamp").editors["brightness"]
    drag(editor.slider, [600])
    engine.links["lamp"].report(d22=200)
    assert editor.slider.sliderPosition() == 600
    assert "Now 20%" in editor.value.text()
    assert engine.links["lamp"].sent == []


def test_reports_never_send(window, engine):
    engine.gate.unlock("lamp"), engine.gate.set_normal("lamp")
    page(window, "lamp"), page(window, "heater"), page(window, "meter")
    engine.links["lamp"].report(d21="colour", d22=100, d24="00780064012c", d26=30, d34=True)
    engine.links["heater"].report(d2=18, d4="2000w", d19="2h", d20=120)
    engine.links["meter"].report(d108=3, d107="chinese", d118="back")
    assert all(link.sent == [] for link in engine.links.values())


def test_cancelled_question_puts_the_slider_back(window, engine, answers):
    engine.gate.unlock("lamp")
    answers.yes = False
    slider = page(window, "lamp").editors["brightness"].slider
    drag(slider, [900])
    slider.setSliderDown(False)
    assert engine.links["lamp"].sent == [] and slider.value() == 500


def test_mouse_wheel_changes_nothing(window, engine):
    for device in ("heater", "meter", "plug"):
        for widget in page(window, device).findChildren((QSlider, QComboBox)[0]) + \
                page(window, device).findChildren(QComboBox):
            before = widget.value() if isinstance(widget, QSlider) else widget.currentIndex()
            QApplication.sendEvent(widget, QWheelEvent(
                QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -240), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
            assert before == (widget.value() if isinstance(widget, QSlider) else widget.currentIndex())
    assert all(link.sent == [] for link in engine.links.values())


# Heater ----------------------------------------------------------------------
def test_target_steps_are_sent_together(window, engine, qtbot):
    editor = page(window, "heater").editors["target"]
    click(qtbot, editor.plus), click(qtbot, editor.plus), click(qtbot, editor.plus)
    assert editor.value.text() == "24 °C"
    assert engine.links["heater"].sent == []
    qtbot.waitUntil(lambda: engine.links["heater"].sent != [], timeout=2000)
    assert engine.links["heater"].sent == [{"2": 24}]


def test_target_stops_at_the_limit(window, engine, qtbot):
    editor = page(window, "heater").editors["target"]
    for _ in range(4):
        click(qtbot, editor.plus)
    assert editor.value.text() == "25 °C" and not editor.plus.isEnabled()


def test_target_waiting_to_be_sent_is_dropped_when_locked(window, engine, qtbot):
    editor = page(window, "heater").editors["target"]
    click(qtbot, editor.plus)
    engine.gate.lock("heater")
    qtbot.wait(900)
    assert engine.links["heater"].sent == [] and editor.value.text() == "21 °C"


def test_heater_in_fahrenheit(window, engine):
    engine.links["heater"].report(d13="f")
    p = page(window, "heater")
    assert p.editors["target"].value.text() == "70 °F" and p.headline.text() == "68 °F"


def test_choice_is_sent(window, engine):
    combo = page(window, "heater").editors["19"].combo
    combo.setCurrentIndex(combo.findText("2 h"))
    combo.activated.emit(combo.currentIndex())
    assert engine.links["heater"].sent == [{"19": "2h"}]


# Meter -----------------------------------------------------------------------
def test_cutting_power_always_asks(window, engine, qtbot, answers):
    answers.yes = False
    p = page(window, "meter")
    assert p.power_button.text() == "Cut power…"
    click(qtbot, p.power_button)
    assert "PC" in answers.texts[0] and engine.links["meter"].sent == []


def test_other_values_are_shown_but_resets_are_not(window):
    text = texts(page(window, "meter"))
    assert "Value 999" in text and "42" in text
    assert "Factory reset" not in text and "Wi-Fi reset" not in text
    assert "Over-voltage limit" in text and "265 V" in text


def test_read_only_values_have_no_controls(window):
    assert not {"104", "105", "106", "119", "120", "121", "112", "138"} & set(page(window, "meter").editors)


# Power links -----------------------------------------------------------------
def test_power_links(window, engine, qtbot, answers):
    p = page(window, "sw")
    assert p.power_links.boxes["lamp"].isChecked() and not p.power_links.not_sure.isChecked()
    answers.yes = False
    p.power_links.boxes["lamp"].click()
    assert engine.gate.powers("sw") == {"lamp"} and p.power_links.boxes["lamp"].isChecked()
    p.power_links.boxes["plug"].click()
    assert engine.gate.powers("sw") == {"lamp", "plug"}
    p.power_links.not_sure.click()
    assert engine.gate.powers("sw") == {"lamp", "plug"}  # answered no: this would weaken the protection
    answers.yes = True
    p.power_links.not_sure.click()
    assert engine.gate.powers("sw") is None


# The window ------------------------------------------------------------------
def test_closing_keeps_the_app_running(window, engine):
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted() and window.isHidden()


def test_list_shows_devices_and_problems(window, engine):
    assert window.item_text("meter") == ("Energy meter", "1,236 W, 236 V")
    engine.links["plug"].drop(engine.clock)
    assert window.item_text("plug")[1].startswith("Offline")
    assert "sw" in window.pages


def test_messages_are_shown(window, engine):
    page(window, "lamp")
    engine.request("lamp", {"20": False}, "hotkey", "Turn off")
    assert "locked" in window.notice.text()


def test_looks(window, engine, qtbot, monkeypatch):
    engine.gate.unlock("lamp"), engine.gate.set_normal("lamp")
    p = page(window, "lamp")
    monkeypatch.setattr(device_page, "ask_name", lambda *a: "Evening")
    click(qtbot, p.looks.save)
    qtbot.waitUntil(lambda: p.looks.buttons["Evening"].isVisibleTo(p))
    engine.links["lamp"].report(d22=1000)
    click(qtbot, p.looks.buttons["Evening"])
    assert engine.links["lamp"].sent == [{"21": "white", "22": 500, "23": 400}]


def test_no_page_hides_a_qt_function(window, capfd):
    """A Python attribute with the name of a Qt function breaks drawing without failing."""
    for device in window.pages:
        window.show_device(device)
        window.pages[device].grab()
    assert "Error calling Python override" not in capfd.readouterr().err


def test_pages_that_were_replaced_no_longer_react(window, engine, qtbot):
    from PySide6.QtCore import QCoreApplication, QEvent
    window.show_device("meter")
    window.rebuild()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    engine.history_changed.emit()  # an error in a slot makes the test fail
    engine.changed.emit("")


def test_a_closed_window_no_longer_reacts_to_the_text_size(engine, qtbot):
    import shiboken6
    closed = MainWindow(engine)
    shiboken6.delete(closed)
    common.set_text_size(130)
    common.set_text_size(100)
