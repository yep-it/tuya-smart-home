import csv

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

from fakes import make_engine
from smarthome.store import Level, Store
from smarthome.ui import common, settings_page
from smarthome.ui.settings_page import ActivityPage, DeviceSettings, KeysDialog, SettingsPage
from smarthome.cloud import CloudError, fetch_devices


@pytest.fixture
def engine(tmp_path, qapp):
    e = make_engine(tmp_path)
    yield e
    e.stop()


class FakeAutostart:
    def __init__(self):
        self.on = False

    def set(self, on):
        self.on = on


@pytest.fixture
def page(engine, qtbot):
    p = SettingsPage(engine, FakeAutostart(), refresh_keys=lambda: None)
    qtbot.addWidget(p)
    p.show()
    return p


def saved(tmp_path):
    return Store(tmp_path).settings


def test_app_settings_are_saved(page, engine, tmp_path):
    page.start_with_windows.click()
    page.tray_power.click()
    page.notifications.click()
    page.quiet_on.click()
    page.history_days.setValue(90)
    s = saved(tmp_path)
    assert (s.start_with_windows, s.tray_shows_power, s.notifications, s.history_days) == (True, False, False, 90)
    assert (s.quiet_from, s.quiet_to) == ("22:00", "07:00")
    assert page.autostart.on is True
    page.quiet_on.click()
    assert saved(tmp_path).quiet_from == ""


def test_export(page, engine, tmp_path, monkeypatch):
    engine.links["meter"].connect(engine.clock, d19=123578)
    path = tmp_path / "history.csv"
    monkeypatch.setattr(settings_page, "ask_file", lambda *a: str(path))
    page.export.click()
    assert ["Energy meter", "power", "1235.78"] in [r[1:] for r in csv.reader(path.open(encoding="utf-8-sig"))]


def device_settings(engine, qtbot, device, hotkeys=None):
    box = DeviceSettings(engine, device, hotkeys or (lambda d, keys: ""))
    qtbot.addWidget(box)
    box.show()
    return box


def test_device_settings_are_saved(engine, qtbot, tmp_path):
    box = device_settings(engine, qtbot, "plug")
    box.name.setText("Desk")
    box.name.editingFinished.emit()
    box.in_tray.click()
    box.notify_offline.click()
    box.contact.click()
    d = saved(tmp_path).device("plug")
    assert (d.name, d.in_tray, d.notify_offline, d.contact) == ("Desk", False, True, False)
    assert engine.links["plug"].contact is False


def test_empty_name_goes_back_to_the_tuya_name(engine, qtbot):
    box = device_settings(engine, qtbot, "plug")
    box.name.setText("  ")
    box.name.editingFinished.emit()
    assert engine.name("plug") == "Smart Plug"


def test_heater_and_meter_have_their_own_settings(engine, qtbot, tmp_path):
    heater, meter = device_settings(engine, qtbot, "heater"), device_settings(engine, qtbot, "meter")
    heater.max_temperature.setValue(23)
    heater.remind.setValue(5)
    meter.price.setValue(0.5)
    meter.currency.setText("EUR")
    meter.currency.editingFinished.emit()
    meter.power_alert.setValue(3000)
    s = saved(tmp_path)
    assert (s.heater_max_c, s.heater_remind_hours, s.price, s.currency, s.power_alert_w) == (23, 5, 0.5, "EUR", 3000)
    assert engine.history._rows("SELECT price FROM prices") == [(0.5,)]


def test_price_starts_from_the_meter(engine, tmp_path):
    engine.links["meter"].connect(engine.clock, d101=3000)
    assert saved(tmp_path).price == 3.0
    engine.set_price(10)
    engine.links["meter"].report(d101=3000)
    assert saved(tmp_path).price == 10


def test_moving_a_device_changes_the_order(engine, qtbot):
    first, second = engine.device_ids()[:2]
    device_settings(engine, qtbot, second).up.click()
    qtbot.waitUntil(lambda: engine.device_ids()[:2] == [second, first])


def test_hotkey_in_use_gives_a_clear_message(engine, qtbot):
    box = device_settings(engine, qtbot, "plug", lambda d, keys: "Ctrl+Alt+P is already used by another program.")
    box.hotkey.setKeySequence(QKeySequence("Ctrl+Alt+P"))
    box.hotkey.editingFinished.emit()
    assert "already used" in box.hotkey_problem.text()
    assert engine.settings.device("plug").hotkey == ""


def test_hotkey_is_saved(engine, qtbot):
    box = device_settings(engine, qtbot, "plug")
    box.hotkey.setKeySequence(QKeySequence("Ctrl+Alt+P"))
    box.hotkey.editingFinished.emit()
    assert engine.settings.device("plug").hotkey == "Ctrl+Alt+P"


def test_meter_has_no_hotkey(engine, qtbot):
    assert device_settings(engine, qtbot, "meter").hotkey.isHidden()


def test_activity_page(engine, qtbot):
    engine.request("lamp", {"20": False}, "hotkey", "Turn off")
    p = ActivityPage(engine)
    qtbot.addWidget(p)
    p.show()
    row = [p.table.item(0, c).text() for c in range(p.table.columnCount())]
    assert row[1:] == ["Bedroom Light", "Turn off", "Hotkey", "Not sent: Bedroom Light is locked."]


# Keys ------------------------------------------------------------------------
class FakeCloud:
    devices, error, answer = [], None, {}

    def __init__(self, **kw):
        FakeCloud.asked = kw
        self.error = FakeCloud.error

    def getdevices(self, *a, **k):
        if isinstance(FakeCloud.devices, Exception):
            raise FakeCloud.devices
        return FakeCloud.devices

    def cloudrequest(self, url):
        return FakeCloud.answer


@pytest.fixture
def cloud(monkeypatch):
    import smarthome.cloud as module
    FakeCloud.devices, FakeCloud.error, FakeCloud.answer = [], None, {}
    monkeypatch.setattr(module.tinytuya, "Cloud", FakeCloud)
    return FakeCloud


def test_fetching_devices(cloud):
    cloud.devices = [{"id": "a", "name": "A", "key": "k" * 16, "mac": "AA-BB-CC-DD-EE-FF", "product_id": "p"}]
    assert fetch_devices("ID", "SECRET", "eu")[0].mac == "aa:bb:cc:dd:ee:ff"
    assert cloud.asked == {"apiRegion": "eu", "apiKey": "ID", "apiSecret": "SECRET"}


def test_expired_trial_explains_how_to_renew(cloud):
    cloud.devices = KeyError("result")
    cloud.answer = {"code": 28841002, "msg": "No permissions. Your subscription to cloud development plan has expired."}
    with pytest.raises(CloudError) as error:
        fetch_devices("ID", "SECRET", "eu")
    assert "Extend trial period" in str(error.value) and "iot.tuya.com" in str(error.value)


@pytest.mark.parametrize("failure", [{"Error": "x", "Err": "911"}, RuntimeError("SECRET leaked"), []])
def test_other_failures_never_show_the_secret(cloud, failure):
    cloud.devices = failure
    with pytest.raises(CloudError) as error:
        fetch_devices("ID", "SECRET", "eu")
    assert "SECRET" not in str(error.value)


def test_refresh_keeps_the_region_but_not_the_secret(cloud, engine, qtbot, tmp_path):
    from smarthome.keys import KeyVault
    cloud.devices = [{"id": "new", "name": "New lamp", "key": "n" * 16, "mac": "aa:bb:cc:dd:ee:01",
                      "product_id": "whvvki6tzekj8sai"}]
    vault = KeyVault(tmp_path)
    dialog = KeysDialog(None, vault, lambda devices: engine.set_devices(devices))
    qtbot.addWidget(dialog)
    dialog.access_id.setText("MY-ID"), dialog.secret.setText("MY-SECRET")
    dialog.region.setCurrentIndex(dialog.region.findData("eu-w"))
    dialog.start()
    qtbot.waitUntil(lambda: dialog.result() == dialog.DialogCode.Accepted, timeout=3000)
    assert KeyVault(tmp_path).load()[0].name == "New lamp"
    vault.load()
    assert vault.region == "eu-w" and dialog.secret.text() == ""
    assert engine.gate.level("new") is Level.LOCKED
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"MY-SECRET" not in path.read_bytes() and b"MY-ID" not in path.read_bytes()
