"""One test for each problem the final review found."""

import sqlite3

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fakes import FakeLink, device_infos, make_engine
from smarthome.app import HotkeyActions
from smarthome.finder import Finder
from smarthome.keys import DeviceInfo, KeyVault, merge_devices
from smarthome.profiles import format_value, profile_for
from smarthome.store import Level, Store
from smarthome.ui import common, device_page
from smarthome.ui.tray import TrayPanel
from smarthome.ui.window import MainWindow
from smarthome.winapi import Hotkeys


@pytest.fixture
def engine(tmp_path, qapp):
    e = make_engine(tmp_path, levels={"lamp": Level.NORMAL, "meter": Level.NORMAL})
    e.links["heater"].connect(e.clock, d1=True, d2=21, d3=20, d4="1000w", d13="c", d19="cancel")
    e.links["plug"].connect(e.clock, d1=True, d9=0, d22=130, d23=2254)
    e.links["sw"].connect(e.clock, d1=True, d9=0)
    e.links["lamp"].connect(e.clock, d20=True, d21="white", d22=500, d23=400, d24="003903e803e8", d26=0)
    yield e
    e.stop()


@pytest.fixture
def window(engine, qtbot):
    w = MainWindow(engine)
    qtbot.addWidget(w)
    w.show()
    w.activateWindow()
    qtbot.waitUntil(w.isActiveWindow)
    return w


def sent(engine):
    return {d: link.sent for d, link in engine.links.items() if link.sent}


def press(window, *keys):
    for key in keys:
        QTest.keyClick(QApplication.focusWidget() or window, key)


# 1. Keyboard after a click --------------------------------------------------------
@pytest.mark.parametrize("ending", ["confirmed", "unknown", "offline"])
def test_keys_after_a_tray_click_never_reach_another_device(engine, qtbot, ending):
    panel = TrayPanel(engine)
    qtbot.addWidget(panel)
    panel.show()
    switch = panel.rows["heater"].switch
    switch.setFocus()
    qtbot.mouseClick(switch, Qt.MouseButton.LeftButton)
    press(panel, Qt.Key.Key_Space)
    assert sent(engine) == {"heater": [{"1": False}]}
    link = engine.links["heater"]
    if ending == "offline":
        link.drop(engine.clock)
    else:
        link.result(ending)
    press(panel, Qt.Key.Key_Space, Qt.Key.Key_Down, Qt.Key.Key_Space)
    assert set(sent(engine)) == {"heater"}


def test_keys_after_switching_the_light_change_nothing_else(window, engine, qtbot):
    window.show_device("lamp")
    switch = window.pages["lamp"].switch
    switch.setFocus()
    qtbot.mouseClick(switch, Qt.MouseButton.LeftButton)
    press(window, Qt.Key.Key_Down, Qt.Key.Key_PageDown, Qt.Key.Key_Space, Qt.Key.Key_C)
    qtbot.wait(900)
    assert sent(engine) == {"lamp": [{"20": False}]}


def test_keys_after_the_heater_target_was_sent_change_nothing_else(window, engine, qtbot):
    window.show_device("heater")
    plus = window.pages["heater"].editors["target"].plus
    plus.setFocus()
    qtbot.mouseClick(plus, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: sent(engine) != {}, timeout=2000)
    press(window, Qt.Key.Key_Space, Qt.Key.Key_Down)
    qtbot.wait(900)
    assert sent(engine) == {"heater": [{"2": 22}]}


def test_closed_drop_down_ignores_keys(window, engine, qtbot):
    window.show_device("lamp")
    combo = window.pages["lamp"].editors["21"].combo
    combo.setFocus()
    press(window, Qt.Key.Key_Down, Qt.Key.Key_PageDown, Qt.Key.Key_End, Qt.Key.Key_C)
    assert sent(engine) == {} and combo.currentText() == "White"


# 2. Slider ------------------------------------------------------------------------
def test_grabbing_the_handle_after_a_groove_click_sends_only_on_release(window, engine, qtbot):
    slider = window.pages["lamp"].editors["brightness"].slider
    slider.triggerAction(slider.SliderAction.SliderPageStepAdd)
    slider.setSliderDown(True)
    slider.setSliderPosition(800)
    qtbot.wait(900)
    assert sent(engine) == {}
    slider.setSliderPosition(900)
    slider.setSliderDown(False)
    assert sent(engine) == {"lamp": [{"22": 900}]}


# 3. History failure ---------------------------------------------------------------
def test_failing_history_does_not_freeze_the_shown_state(engine, qtbot):
    class Broken:
        def __getattr__(self, name):
            raise sqlite3.OperationalError("database or disk is full")

        def __enter__(self):
            raise sqlite3.OperationalError("database or disk is full")

        def __exit__(self, *a):
            return False

    real, engine.history._db = engine.history._db, Broken()
    panel = TrayPanel(engine)
    qtbot.addWidget(panel)
    for minute in range(3):
        engine.clock.pass_time(60)
        engine.links["plug"].report(d1=False, d22=10000 + minute)
    assert panel.rows["plug"].switch.on is False and panel.rows["plug"].note.text() == "1,000 W"
    engine.request("plug", {"1": True}, "tray", "Turn on")
    engine.links["plug"].result("confirmed")
    engine.tick()
    assert "history" in engine.problems().lower()
    assert len(engine.history._recent) < 10
    engine.history._db = real
    engine.clock.pass_time(120)
    engine.links["plug"].report(d22=10)
    engine.history.series("plug", "power", 0, engine.clock.wall())
    assert engine.problems() == ""


# 4. Refreshing keys ---------------------------------------------------------------
def info(**kw):
    return DeviceInfo(**{**dict(id="a", name="A", key="k" * 16, mac="aa:bb:cc:dd:ee:ff", product_id="p"), **kw})


def test_refresh_keeps_known_addresses_and_keys():
    merged, missing = merge_devices([info()], [info(name="B", mac="", key="")])
    assert merged == [info(name="B")] and missing == []


def test_refresh_reports_devices_that_are_gone():
    gone = info(id="b", name="Lamp")
    assert merge_devices([info(), gone], [info(key="n" * 16)]) == ([info(key="n" * 16)], [gone])


# 5. Alerts ------------------------------------------------------------------------
@pytest.fixture
def alerts(engine):
    seen = []
    engine.alert.connect(lambda title, text: seen.append(title))
    return seen


def pass_time(engine, seconds, step=30):
    for _ in range(int(seconds / step)):
        engine.clock.pass_time(step)
        engine.tick()


def test_sleep_does_not_count_for_alerts(engine, alerts):
    engine.settings.power_alert_w = 2000
    engine.links["meter"].connect(engine.clock, d19=250000)
    pass_time(engine, 30)
    engine.clock.pass_time(8 * 3600)
    engine.tick()
    assert alerts == []


def test_offline_heater_gives_no_reminder(engine, alerts):
    pass_time(engine, 60)
    engine.links["heater"].drop(engine.clock)
    pass_time(engine, 4 * 3600)
    assert alerts == []


def test_short_dropout_does_not_restart_or_repeat_the_reminder(engine, alerts):
    pass_time(engine, 2 * 3600)
    engine.links["heater"].drop(engine.clock)
    pass_time(engine, 60)
    engine.links["heater"].connect(engine.clock, d1=True)
    pass_time(engine, 1.1 * 3600)
    assert alerts == ["Heater is still on"]
    engine.links["heater"].drop(engine.clock)
    pass_time(engine, 60)
    engine.links["heater"].connect(engine.clock, d1=True)
    pass_time(engine, 600)
    assert alerts == ["Heater is still on"]


# 6 and 7. Damaged files -----------------------------------------------------------
def test_damaged_settings_are_kept_aside_with_a_warning(tmp_path):
    (tmp_path / "settings.json").write_text('{"heater_max_c": 18, ')
    store = Store(tmp_path)
    store.save_settings()
    kept = list(tmp_path.glob("settings-damaged-*.json"))
    assert len(kept) == 1 and "18" in kept[0].read_text()
    assert "settings" in store.warning.lower()


def test_unreadable_keys_are_explained(tmp_path):
    vault = KeyVault(tmp_path)
    assert vault.load() == [] and not vault.unreadable
    vault.path.write_bytes(b"garbage")
    assert vault.load() == [] and vault.unreadable


# Smaller ones ---------------------------------------------------------------------
@pytest.mark.parametrize("raw", [["a"], {"a": 1}])
def test_odd_value_types_are_shown_as_text(raw):
    assert format_value(profile_for("bhxql1zu67rovuxk").dp("13"), raw) == str(raw)


def test_late_event_from_a_replaced_link_is_ignored(engine):
    old = engine.links["plug"]
    engine.set_devices([d if d.id != "plug" else info(id="plug", name="Smart Plug", product_id=d.product_id)
                        for d in device_infos()])
    engine.links["plug"].connect(engine.clock, d1=True)
    old.drop(engine.clock)
    assert engine.view("plug").online


def test_search_skips_connected_and_not_contacted_devices(engine):
    engine.settings.device("plug").last_ip = "192.168.0.13"
    engine.settings.device("meter").last_ip = "192.168.0.12"
    engine.settings.device("meter").contact = False
    engine.settings.device("lamp").last_ip = "192.168.0.14"
    engine.links["lamp"].drop(engine.clock)
    assert engine.addresses_to_skip() == {"192.168.0.13", "192.168.0.12"}

    class Net:
        def addresses(self):
            return {}

        def networks(self):
            import ipaddress
            return [ipaddress.ip_network("192.168.0.0/24")]

        def probe(self, ips):
            self.ips = ips
    net = Net()
    Finder(net, skip=engine.addresses_to_skip).locate("aa", "", lambda ip: None)
    assert len(net.ips) == 252 and "192.168.0.12" not in net.ips


def test_meter_alarm_is_visible_on_every_page(window, engine):
    engine.links["meter"].connect(engine.clock, d1=True, d132="olcp")
    window.show_device("heater")
    assert not window.alarm.isHidden() and "Earth leakage" in window.alarm.text()


def test_unconfirmed_values_are_marked(window, engine):
    page = window.pages["lamp"]
    engine.set_brightness("lamp", 800, "window")
    assert page.status.text() == "Working…"
    engine.links["lamp"].result("unknown")
    assert "not confirmed" in page.status.text().lower()
    assert "not confirmed" in page.editors["brightness"].title.text()
    engine.links["lamp"].report(d22=500)
    assert "not confirmed" not in page.editors["brightness"].title.text()


def test_change_sent_just_before_quitting_is_logged(tmp_path, qapp):
    first = make_engine(tmp_path)
    first.links["plug"].connect(first.clock, d1=True)
    first.request("plug", {"1": False}, "tray", "Turn off")
    first.stop()
    second = make_engine(tmp_path)
    assert [(e.label, e.outcome) for e in second.activity.entries()] == [("Turn off", "unknown")]
    second.stop()


def test_links_are_all_told_to_stop_before_waiting(tmp_path, qapp):
    order = []

    class Slow(FakeLink):
        def signal_stop(self):
            order.append("signal")

        def stop(self, wait=0):
            order.append("wait")

    import fakes
    original, fakes.FakeLink = fakes.FakeLink, Slow
    try:
        make_engine(tmp_path).stop()
    finally:
        fakes.FakeLink = original
    assert order == ["signal"] * 5 + ["wait"] * 5


def test_declining_to_stop_the_countdown_leaves_lock_usable(window, engine, qtbot, monkeypatch):
    engine.gate.set_ask("plug")
    engine.links["plug"].report(d9=1800)
    monkeypatch.setattr(device_page, "ask_about_countdowns", lambda *a: "cancel countdown")
    monkeypatch.setattr(common, "ask_person", lambda *a: False)
    window.show_device("plug")
    page = window.pages["plug"]
    page.lock.click()
    assert page.lock.isEnabled() and engine.gate.level("plug") is Level.ASK and sent(engine) == {}


def test_files_that_cannot_be_deleted_do_not_block_setup(tmp_path, qtbot, monkeypatch):
    from pathlib import Path

    from smarthome.ui.first_run import FirstRun, load_devices
    from test_setup import write_wizard_files
    write_wizard_files(tmp_path)
    store, vault = Store(tmp_path), KeyVault(tmp_path)
    dialog = FirstRun(store, vault, *load_devices(store, vault))
    qtbot.addWidget(dialog)
    real = Path.unlink

    def busy(self, *a, **k):
        if self.name == "devices.json":
            raise PermissionError("in use")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", busy)
    dialog.delete_files.setChecked(True)
    dialog.finish()
    assert dialog.result() == dialog.DialogCode.Accepted
    assert "devices.json" in store.warning and not (tmp_path / "tinytuya.json").exists()


def test_hotkey_for_a_removed_device_does_nothing(engine):
    engine.set_devices([d for d in device_infos() if d.id != "plug"])
    HotkeyActions(engine).toggle("plug")


def test_hotkey_pressed_twice_asks_once(engine, monkeypatch):
    engine.gate.set_ask("plug")
    actions, asked = HotkeyActions(engine), []

    def ask(*a):
        asked.append(1)
        actions.toggle("plug")
        return False

    monkeypatch.setattr(common, "ask_person", ask)
    actions.toggle("plug")
    assert asked == [1]


def test_hotkeys_pause_while_one_is_recorded(qapp):
    from test_windows import FakeRegistrar
    registrar = FakeRegistrar()
    keys = Hotkeys(lambda d: None, registrar)
    keys.set("plug", "Ctrl+Alt+P")
    keys.pause(True)
    assert registrar.active == {}
    assert "already used" in keys.set("sw", "Ctrl+Alt+P")
    keys.pause(False)
    assert list(registrar.active.values()) == [(0x3, ord("P"))]


def test_meter_energy_falls_back_to_the_rounded_total(engine):
    link = engine.links["meter"]
    link.connect(engine.clock, d17=91)
    assert engine.view("meter").reading("energy_total") == 0.91
    link.report(d123=919)
    assert engine.view("meter").reading("energy_total") == 0.919
