"""Text size, costs and prices."""

from datetime import date, datetime

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from fakes import Clock, make_engine
from smarthome.history import day_bounds
from smarthome.store import Store
from smarthome.ui import common
from smarthome.ui.settings_page import DeviceSettings, SettingsPage
from smarthome.ui.tray import TrayPanel, tooltip
from smarthome.ui.window import MainWindow

HOUR, DAY = 3600, 86400


@pytest.fixture
def clock():
    c = Clock()
    c.wall_time = datetime(2027, 1, 15, 12, 0).timestamp()
    return c


@pytest.fixture
def engine(tmp_path, qapp, clock):
    e = make_engine(tmp_path, clock)
    yield e
    e.stop()


@pytest.fixture(autouse=True)
def normal_text_size(qapp):
    yield
    common.set_text_size(100)


# Text size ------------------------------------------------------------------------
class NoAutostart:
    def set(self, on):
        pass


def test_text_is_larger_by_default_and_can_be_changed(engine, tmp_path, qtbot):
    assert engine.settings.text_size == 120
    page = SettingsPage(engine, NoAutostart(), refresh_keys=lambda: None)
    qtbot.addWidget(page)
    assert (page.text_size.minimum(), page.text_size.maximum()) == (100, 200)
    page.text_size.setValue(150)
    assert Store(tmp_path).settings.text_size == 150


def test_new_size_applies_at_once_everywhere(engine, qtbot):
    engine.links["meter"].connect(engine.clock, d1=True, d19=100000, d20=23000)
    window, panel = MainWindow(engine), TrayPanel(engine)
    qtbot.addWidget(window), qtbot.addWidget(panel)
    window.show(), window.show_device("meter")

    def sizes():
        page = window.pages["meter"]
        return [w.font().pointSizeF() for w in (
            window.list, page.headline, page.level_text, page.lock, panel.power, panel.rows["plug"].name)]

    common.set_text_size(100)
    small, narrow = sizes(), panel.width()
    common.set_text_size(200)
    qtbot.waitUntil(lambda: all(b == pytest.approx(a * 2) for a, b in zip(small, sizes())), timeout=3000)
    assert panel.width() == narrow * 2
    assert window.current() == "meter"


def test_changing_the_size_repeatedly_does_not_add_up(qapp):
    common.set_text_size(100)
    base = QApplication.font().pointSizeF()
    for percent in (150, 200, 120, 100):
        common.set_text_size(percent)
    assert QApplication.font().pointSizeF() == pytest.approx(base)


# Heater levels --------------------------------------------------------------------
def test_heater_explains_how_to_get_more_levels(engine, qtbot):
    window = MainWindow(engine)
    qtbot.addWidget(window)
    link = engine.links["heater"]
    link.connect(engine.clock, d1=True, d2=21, d3=20, d4="1000w")
    editor = window.pages["heater"].editors["4"]
    assert "Tuya app" in editor.help.text() and not editor.help.isHidden()
    link.report(d4="500w")
    assert [editor.combo.itemText(i) for i in range(editor.combo.count())] == ["500 W", "1000 W"]
    assert editor.help.isHidden()


# Voltage and cost -----------------------------------------------------------------
def meter_history(engine, first, total=10.0):
    """One kWh every hour from `first` until now, at 2 per kWh."""
    engine.history.set_price(2, first - 1)
    now = engine.clock.wall()
    at = first
    while at <= now:
        engine.history.add("meter", "energy_total", total + (at - first) / HOUR, at)
        at += HOUR / 2


def test_hover_text_shows_voltage_and_costs(engine):
    engine.settings.currency = "EUR"
    meter_history(engine, engine.clock.wall() - 2 * DAY)
    engine.links["meter"].connect(engine.clock, d1=True, d19=123578, d20=23616)
    lines = tooltip(engine).split("\n")
    assert lines[1] == "Power: 1,236 W, 236 V"
    assert lines[2] == "Today: 24.00 EUR"
    assert lines[3] == "This month: 96.00 EUR"
    assert len(tooltip(engine)) <= 127  # Windows cuts longer texts


def test_today_and_this_month(engine):
    meter_history(engine, engine.clock.wall() - 2 * DAY)
    today, month = engine.usage("meter")
    assert today.kwh == pytest.approx(12, abs=0.05) and today.cost == pytest.approx(24, abs=0.1)
    assert today.since is None
    assert month.kwh == pytest.approx(48, abs=0.05) and month.cost == pytest.approx(96, abs=0.1)
    assert month.since == pytest.approx(engine.clock.wall() - 2 * DAY, abs=60)


def test_whole_month_has_no_since(engine):
    start = day_bounds(date(2027, 1, 1))[0]
    meter_history(engine, start - HOUR)
    assert engine.usage("meter")[1].since is None


def test_costs_are_on_the_meter_page_and_in_the_panel(engine, qtbot):
    engine.settings.currency = "EUR"
    meter_history(engine, engine.clock.wall() - 2 * DAY)
    engine.links["meter"].connect(engine.clock, d1=True, d19=123578, d20=23616)
    window, panel = MainWindow(engine), TrayPanel(engine)
    qtbot.addWidget(window), qtbot.addWidget(panel)
    text = "\n".join(label.text() for label in window.pages["meter"].costs.findChildren(QLabel))
    for part in ("Today", "24.00 EUR", "12.0", "This month", "96.00 EUR", "since 13 Jan"):
        assert part in text
    assert "Today 24.00 EUR" in panel.cost.text() and "This month 96.00 EUR" in panel.cost.text()


def test_without_a_price_the_energy_is_shown(engine, qtbot):
    for i in range(3):
        engine.history.add("meter", "energy_total", 10 + i, engine.clock.wall() - (3 - i) * HOUR)
    engine.links["meter"].connect(engine.clock, d1=True, d19=1000)
    assert "Today: 2.00 kWh" in tooltip(engine)


def test_without_history_there_are_no_cost_lines(engine, qtbot):
    engine.links["meter"].connect(engine.clock, d1=True, d19=1000, d20=23000)
    panel = TrayPanel(engine)
    qtbot.addWidget(panel)
    assert "Today" not in tooltip(engine) and panel.cost.isHidden()


def test_costs_are_not_recalculated_on_every_report(engine, monkeypatch):
    calls = []
    real = engine.history.usage
    monkeypatch.setattr(engine.history, "usage", lambda *a: calls.append(1) or real(*a))
    for _ in range(20):
        engine.usage("meter")
    assert len(calls) == 2
    engine.clock.pass_time(61)
    engine.usage("meter")
    assert len(calls) == 4
    engine.set_price(5)
    engine.usage("meter")
    assert len(calls) == 6


# Price from the meter --------------------------------------------------------------
def test_price_follows_the_meter(engine):
    link = engine.links["meter"]
    link.connect(engine.clock, d101=3000)
    assert engine.settings.price == 3.0
    link.report(d101=5000)
    assert engine.settings.price == 5
    link.report(d101=5000)
    assert engine.history._rows("SELECT price FROM prices ORDER BY at") in ([(5.0,)], [(3.0,), (5.0,)])


def test_own_price_is_kept_until_the_meter_price_is_chosen_again(engine, qtbot):
    link = engine.links["meter"]
    link.connect(engine.clock, d101=3000)
    box = DeviceSettings(engine, "meter", lambda d, k: "")
    qtbot.addWidget(box)
    assert box.meter_price.isChecked()
    box.price.setValue(10)
    assert not box.meter_price.isChecked()
    link.report(d101=5000)
    assert engine.settings.price == 10
    box.meter_price.click()
    assert engine.settings.price == 5 and box.price.value() == 5


@pytest.mark.parametrize("old_price, after", [(3.0, 5), (12, 12)])
def test_price_from_before_this_version(engine, old_price, after):
    """An older settings file does not say where its price came from."""
    engine.settings.price, engine.settings.price_source = old_price, ""
    link = engine.links["meter"]
    link.connect(engine.clock, d101=3000)
    link.report(d101=5000)
    assert engine.settings.price == after


def test_rebuilding_the_panel_removes_the_old_rows_at_once(engine, qtbot):
    from smarthome.ui.tray import DeviceRow
    panel = TrayPanel(engine)
    qtbot.addWidget(panel)
    panel.show()
    common.set_text_size(150)
    QApplication.processEvents()
    visible = {r for r in panel.findChildren(DeviceRow) if not r.isHidden()}
    assert visible == set(panel.rows.values()) and len(visible) == 5


def test_use_up_to_midnight_belongs_to_the_day_before(engine):
    midnight = day_bounds(date(2027, 1, 15))[0]
    for hours, total in ((-1, 1.0), (0, 3.0), (1, 4.0)):
        engine.history.add("meter", "energy_total", total, midnight + hours * HOUR)
    days = engine.history.daily("meter", date(2027, 1, 14), 2)
    assert [e.kwh for _, e in days] == [2.0, 1.0]


@pytest.mark.parametrize("source, price, after", [("meter", 30.0, 3.0), ("", 30.0, 3.0), ("manual", 7, 7)])
def test_costs_recorded_with_the_ten_times_too_high_price_are_corrected(engine, source, price, after):
    """Up to version 0.2.0 the meter's 3.0 was read as 30.00."""
    now = engine.clock.wall()
    engine.history.set_price(30.0, now - 3 * HOUR)
    for hours, total in ((-2, 1.0), (-1, 2.0)):
        engine.history.add("meter", "energy_total", total, now + hours * HOUR)
    engine.settings.price, engine.settings.price_source = price, source
    engine.links["meter"].connect(engine.clock, d101=3000)
    assert engine.settings.price == after
    assert engine.history.cost("meter", now - DAY, now) == pytest.approx(3.0)


def test_correction_happens_only_once(engine):
    engine.links["meter"].connect(engine.clock, d101=3000)
    engine.set_price(30.0)  # a person's own price that happens to be ten times the meter's
    engine.links["meter"].report(d101=3000)
    assert engine.settings.price == 30.0
    assert (30.0,) in engine.history._rows("SELECT price FROM prices")
