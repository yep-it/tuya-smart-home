"""Settings for the whole app and for one device, the activity log, and refreshing keys."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from PySide6.QtCore import QTime, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QKeySequenceEdit, QLabel, QLineEdit, QPushButton, QScrollArea, QTableWidget, QTableWidgetItem,
    QTimeEdit, QVBoxLayout, QWidget,
)

from ..cloud import REGIONS, CloudError, fetch_devices
from ..keys import CloudAccess, KeyVault, merge_devices, wizard_access
from . import common
from .controls import Spin, _NoWheel
from .device_page import heading


class PriceSpin(_NoWheel, QDoubleSpinBox):
    pass


class KeyField(QKeySequenceEdit):
    """Pauses the app's hotkeys while a new one is being recorded."""

    def __init__(self, keys: QKeySequence, pause: Callable[[bool], None]):
        super().__init__(keys)
        self._pause = pause

    def focusInEvent(self, event) -> None:
        self._pause(True)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._pause(False)

    def hideEvent(self, event) -> None:
        self._pause(False)
        super().hideEvent(event)


class ClockEdit(_NoWheel, QTimeEdit):
    pass


def ask_file(parent, title: str, name: str) -> str:
    return QFileDialog.getSaveFileName(parent, title, name, "Spreadsheet (*.csv)")[0]


def number(low: int, high: int, value: int, suffix: str, off: str = "") -> Spin:
    spin = Spin()
    spin.setKeyboardTracking(False)
    spin.setRange(low, high)
    spin.setValue(value)
    spin.setSuffix(suffix)
    if off:
        spin.setSpecialValueText(off)
    return spin


def row(*widgets: QWidget) -> QHBoxLayout:
    layout = QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch()
    return layout


class DeviceSettings(QWidget):
    """This app's own settings for one device."""

    def __init__(self, engine, device: str, set_hotkey: Callable[[str, str], str],
                 pause_hotkeys: Callable[[bool], None] = lambda paused: None):
        super().__init__()
        self._engine, self._device, self._set_hotkey = engine, device, set_hotkey
        settings, kind = engine.settings.device(device), engine.view(device).profile.kind
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(heading("Settings in this app"))
        form = QFormLayout()
        layout.addLayout(form)

        self.name = QLineEdit(engine.name(device))
        self.name.setMaxLength(40)
        self.name.editingFinished.connect(self._rename)
        form.addRow("Name", self.name)
        self.up, self.down = QPushButton("Move up"), QPushButton("Move down")
        self.up.clicked.connect(lambda: self._move(-1))
        self.down.clicked.connect(lambda: self._move(1))
        form.addRow("Position in the list", row(self.up, self.down))
        self.in_tray = self._check(form, "Show in the tray panel", settings.in_tray, "in_tray")
        self.notify_offline = self._check(form, "Tell me when it goes offline", settings.notify_offline,
                                          "notify_offline")
        self.contact = QCheckBox("Do not contact this device")
        self.contact.setChecked(not settings.contact)
        self.contact.setToolTip("Frees the device's only connection, in case the phone app needs it.")
        self.contact.clicked.connect(lambda off: engine.set_contact(device, not off))
        form.addRow("", self.contact)

        self.hotkey, clear = KeyField(QKeySequence(settings.hotkey), pause_hotkeys), QPushButton("Clear")
        self.hotkey.setMaximumSequenceLength(1)
        self.hotkey.editingFinished.connect(lambda: self._hotkey(self.hotkey.keySequence().toString()))
        clear.clicked.connect(lambda: (self.hotkey.clear(), self._hotkey("")))
        self.hotkey_problem = common.Notice()
        if kind not in ("meter", "unknown"):
            form.addRow("Hotkey to switch it", row(self.hotkey, clear))
            form.addRow("", self.hotkey_problem)
        else:
            self.hotkey.hide()

        s = engine.settings
        if kind == "heater":
            self.max_temperature = number(5, 37, s.heater_max_c, " °C")
            self.max_temperature.valueChanged.connect(lambda v: self._app("heater_max_c", v))
            form.addRow("Highest target allowed", row(self.max_temperature))
            self.remind = number(0, 24, s.heater_remind_hours, " h", off="Never")
            self.remind.valueChanged.connect(lambda v: self._app("heater_remind_hours", v))
            form.addRow("Remind me if it is on for", row(self.remind))
        if kind == "meter":
            self.price = PriceSpin()
            self.price.setKeyboardTracking(False)
            self.price.setRange(0, 99999)
            self.price.setDecimals(4)
            self.price.setValue(s.price or 0)
            self.price.valueChanged.connect(self._own_price)
            self.meter_price = QCheckBox("Use the price set on the meter (in the Tuya app)")
            self.meter_price.setChecked(s.price_source != "manual")
            self.meter_price.clicked.connect(self._choose_price)
            self.currency = QLineEdit(s.currency)
            self.currency.setMaxLength(8)
            self.currency.setMaximumWidth(common.px(90))
            self.currency.setPlaceholderText("Currency")
            self.currency.editingFinished.connect(lambda: self._app("currency", self.currency.text().strip()))
            form.addRow("Price per kWh", row(self.price, self.currency))
            form.addRow("", self.meter_price)
            form.addRow("", common.Note("A new price counts from now on. Earlier days keep their price."))
            self.power_alert = number(0, 27000, s.power_alert_w or 0, " W", off="Off")
            self.power_alert.setSingleStep(100)
            self.power_alert.valueChanged.connect(lambda v: self._app("power_alert_w", v or None))
            form.addRow("Tell me if power stays above", row(self.power_alert))
        engine.changed.connect(self._refresh)

    def _refresh(self, device: str) -> None:
        if device in (self._device, "") and hasattr(self, "price"):
            from_meter = self._engine.settings.price_source != "manual"
            self.meter_price.setChecked(from_meter)
            if from_meter or not self.price.hasFocus():
                self.price.blockSignals(True)
                self.price.setValue(self._engine.settings.price or 0)
                self.price.blockSignals(False)

    def _own_price(self, price: float) -> None:
        self._engine.set_price(price)

    def _choose_price(self, from_meter: bool) -> None:
        if from_meter:
            self._engine.use_meter_price()
        else:
            self._own_price(self.price.value())

    def _check(self, form: QFormLayout, text: str, value: bool, name: str) -> QCheckBox:
        box = QCheckBox(text)
        box.setChecked(value)

        def clicked(on: bool) -> None:
            setattr(self._engine.settings.device(self._device), name, on)
            self._engine.save_settings()
            self._engine.settings_changed.emit()

        box.clicked.connect(clicked)
        form.addRow("", box)
        return box

    def _app(self, name: str, value: object) -> None:
        setattr(self._engine.settings, name, value)
        self._engine.save_settings()
        self._engine.changed.emit(self._device)

    def _rename(self) -> None:
        self._engine.settings.device(self._device).name = self.name.text().strip()
        self.name.setText(self._engine.name(self._device))
        self._engine.save_settings()
        self._engine.changed.emit(self._device)

    def _move(self, by: int) -> None:
        # the page is rebuilt, so let the click finish first
        QTimer.singleShot(0, self._engine, lambda: self._engine.move(self._device, by))

    def _hotkey(self, keys: str) -> None:
        settings = self._engine.settings.device(self._device)
        if keys == settings.hotkey:
            self.hotkey_problem.show_text("")
            return
        problem = self._set_hotkey(self._device, keys)
        self.hotkey_problem.show_text(problem)
        if problem:
            self.hotkey.setKeySequence(QKeySequence(settings.hotkey))
        else:
            settings.hotkey = keys
            self._engine.save_settings()


class CloudForm(QWidget):
    """Where the ID and Secret for history from Tuya come from."""

    def __init__(self, folder, turn_on: Callable[[CloudAccess], None]):
        super().__init__()
        self._folder, self._turn_on = folder, turn_on
        self.use_wizard_file = QCheckBox("Use the Access ID and Secret the TinyTuya wizard saved on this PC")
        self.access_id, self.secret, self.region = QLineEdit(), QLineEdit(), QComboBox()
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        for code, name in REGIONS.items():
            self.region.addItem(name, code)
        self.turn_on = QPushButton("Turn on")
        self.turn_on.clicked.connect(self._go)
        self.problem = common.Notice("#d13438")
        self._fields = QWidget()
        form = QFormLayout(self._fields)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("Access ID", self.access_id)
        form.addRow("Access Secret", self.secret)
        form.addRow("Data center", self.region)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget in (self.use_wizard_file, self._fields, self.problem):
            layout.addWidget(widget)
        layout.addLayout(row(self.turn_on))
        found = wizard_access(folder) is not None
        self.use_wizard_file.setVisible(found)
        self.use_wizard_file.setChecked(found)
        self._fields.setVisible(not found)
        self.use_wizard_file.clicked.connect(lambda on: self._fields.setVisible(not on))

    def _go(self) -> None:
        if self.use_wizard_file.isChecked():
            access = wizard_access(self._folder)
        else:
            access = CloudAccess(self.access_id.text().strip(), self.secret.text().strip(), self.region.currentData())
        if access is None or not access.id or not access.secret:
            self.problem.show_text("Enter the Access ID and the Access Secret from your project's Overview page.")
            return
        self.problem.show_text("")
        self.secret.clear()
        self._turn_on(access)


class CloudHistorySettings(QWidget):
    def __init__(self, filler, folder):
        super().__init__()
        self._filler = filler
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(QLabel("<b>History from Tuya</b>"))
        layout.addWidget(common.Note(
            "Fills the time this app was not running, up to 7 days back, from the readings Tuya keeps. This needs the "
            "internet and your free Tuya cloud trial. Your Access ID and Secret are then stored on this PC, encrypted "
            "for your Windows account. Turning it off deletes them."))
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.form = CloudForm(folder, self._turn_on)
        layout.addWidget(self.form)
        self.now, self.turn_off = QPushButton("Fill now"), QPushButton("Turn off")
        self.now.clicked.connect(self._fill_now)
        self.turn_off.clicked.connect(self._off)
        layout.addLayout(row(self.now, self.turn_off))
        filler.finished.connect(self._finished)
        self.refresh()

    def _finished(self, _added: int, _problem: str) -> None:
        self.refresh()

    def _turn_on(self, access: CloudAccess) -> None:
        try:
            self._filler.vault.save(access)
        except OSError as error:
            self.form.problem.show_text(f"This could not be saved: {error.strerror or error}")
            return
        self._fill_now()

    def _fill_now(self) -> None:
        self._filler.run()
        self.refresh()

    def _off(self) -> None:
        self._filler.turn_off()
        self.refresh()

    def refresh(self) -> None:
        on = self._filler.vault.load() is not None
        for widget, shown in ((self.form, not on), (self.now, on), (self.turn_off, on)):
            widget.setVisible(shown)
        self.now.setEnabled(not self._filler.busy)
        if not on:
            text = "Off."
        elif self._filler.busy:
            text = "Asking Tuya for missing readings…"
        elif self._filler.last is None:
            text = "On. It looks for gaps shortly after the app starts and every 30 minutes."
        else:
            at, added, problem = self._filler.last
            text = problem or f"On. Last checked at {common.clock_text(at)}: {added:,} readings added."
        self.status.setText(text)


class SettingsPage(QScrollArea):
    def __init__(self, engine, autostart, refresh_keys: Callable[[], None], filler=None):
        super().__init__()
        self._engine, self.autostart = engine, autostart
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        body, s = QWidget(), engine.settings
        layout = QVBoxLayout(body)
        layout.setContentsMargins(26, 20, 26, 26)
        self.setWidget(body)
        title = common.big_label(16)
        title.setText("Settings")
        layout.addWidget(title)

        self.start_with_windows = self._check("Start with Windows", s.start_with_windows, self._set_autostart)
        self.tray_power = self._check("Show the current power as the tray icon", s.tray_shows_power,
                                      lambda on: self._save("tray_shows_power", on))
        self.text_size = number(100, 200, s.text_size, " %")
        self.text_size.setSingleStep(10)
        self.text_size.valueChanged.connect(self._set_text_size)
        layout.addLayout(row(QLabel("Text size"), self.text_size))
        layout.addWidget(self.start_with_windows)
        layout.addWidget(self.tray_power)

        layout.addWidget(heading("Notifications"))
        self.notifications = self._check("Show notifications", s.notifications,
                                         lambda on: self._save("notifications", on))
        self.quiet_on = self._check("Quiet hours", bool(s.quiet_from), lambda on: self._quiet())
        self.quiet_from, self.quiet_to = ClockEdit(), ClockEdit()
        for edit, value in ((self.quiet_from, s.quiet_from or "22:00"), (self.quiet_to, s.quiet_to or "07:00")):
            edit.setDisplayFormat("HH:mm")
            edit.setTime(QTime.fromString(value, "HH:mm"))
            edit.setEnabled(bool(s.quiet_from))
            edit.timeChanged.connect(lambda _: self._quiet())
        layout.addWidget(self.notifications)
        layout.addLayout(row(self.quiet_on, self.quiet_from, QLabel("to"), self.quiet_to))
        layout.addWidget(common.Note("A safety alarm from the energy meter ignores quiet hours."))

        layout.addWidget(heading("History"))
        self.history_days = number(7, 3650, s.history_days, " days")
        self.history_days.valueChanged.connect(lambda v: self._save("history_days", v))
        self.export = QPushButton("Export to a spreadsheet file…")
        self.export.clicked.connect(self._export)
        layout.addLayout(row(QLabel("Keep history for"), self.history_days))
        layout.addLayout(row(self.export))
        if filler:
            layout.addWidget(CloudHistorySettings(filler, engine.store.folder))

        layout.addWidget(heading("Devices"))
        layout.addWidget(common.Note("Use this after adding a device in the Tuya phone app, or if one was paired "
                                     "again. New devices start Locked."))
        refresh = QPushButton("Refresh device keys…")
        refresh.clicked.connect(lambda: refresh_keys())
        layout.addLayout(row(refresh))
        self.unsupported = common.Note()
        layout.addWidget(self.unsupported)
        layout.addStretch()
        engine.devices_changed.connect(self._show_unsupported)
        self._show_unsupported()

    @staticmethod
    def _check(text: str, value: bool, action: Callable[[bool], None]) -> QCheckBox:
        box = QCheckBox(text)
        box.setChecked(value)
        box.clicked.connect(action)
        return box

    def _show_unsupported(self) -> None:
        names = ", ".join(d.name for d in self._engine.unsupported)
        self.unsupported.setText(f"Not supported, because the home network can't reach them: {names}." if names else "")

    def _save(self, name: str, value: object) -> None:
        setattr(self._engine.settings, name, value)
        self._engine.save_settings()
        self._engine.changed.emit("")

    def _set_text_size(self, percent: int) -> None:
        self._save("text_size", percent)
        common.set_text_size(percent)

    def _set_autostart(self, on: bool) -> None:
        try:
            self.autostart.set(on)
        except OSError as error:
            self.start_with_windows.setChecked(not on)
            self._engine.message.emit(f"Windows did not accept this: {error.strerror or error}")
            return
        self._save("start_with_windows", on)

    def _quiet(self) -> None:
        on = self.quiet_on.isChecked()
        self.quiet_from.setEnabled(on)
        self.quiet_to.setEnabled(on)
        self._save("quiet_from", self.quiet_from.time().toString("HH:mm") if on else "")
        self._save("quiet_to", self.quiet_to.time().toString("HH:mm") if on else "")

    def _export(self) -> None:
        path = ask_file(self.window(), "Export history", "smart-home-history.csv")
        if not path:
            return
        try:
            self._engine.history.export_csv(path, {d: self._engine.name(d) for d in self._engine.device_ids()})
            self._engine.message.emit(f"The history was exported to {path}")
        except OSError as error:
            self._engine.message.emit(f"The file could not be written: {error.strerror or error}")


class ActivityPage(QWidget):
    COLUMNS = ("Time", "Device", "Change", "From", "Result")
    SOURCES = {"tray": "Tray", "window": "Window", "hotkey": "Hotkey"}
    RESULTS = {"confirmed": "Done", "unknown": "Sent, not confirmed by the device", "offline": "Not sent: offline",
               "dropped": "Not sent: the device was busy", "refused": "Not sent"}

    def __init__(self, engine):
        super().__init__()
        self._engine = engine
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 20, 26, 26)
        title = common.big_label(16)
        title.setText("Activity")
        layout.addWidget(title)
        layout.addWidget(common.Note("Every change this app sent or blocked in the last 90 days."))
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        for column, width in enumerate((118, 110, 130, 62)):
            self.table.setColumnWidth(column, common.px(width))
        self.table.verticalHeader().setDefaultSectionSize(common.px(32))
        header.setSectionResizeMode(len(self.COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)
        engine.changed.connect(self._changed)

    def _changed(self, _device: str) -> None:
        if self.isVisible():
            self.reload()

    def showEvent(self, event) -> None:
        self.reload()
        super().showEvent(event)

    def reload(self) -> None:
        known = set(self._engine.device_ids())
        entries = self._engine.activity.entries()
        self.table.setRowCount(len(entries))
        for r, e in enumerate(entries):
            result = self.RESULTS.get(e.outcome, e.outcome)
            values = (time.strftime("%d %b %H:%M:%S", time.localtime(e.at)),
                      self._engine.name(e.device) if e.device in known else e.device, e.label,
                      self.SOURCES.get(e.source, e.source), f"{result}: {e.detail}" if e.detail else result)
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(r, c, item)


class KeysDialog(QDialog):
    """Gets the device list from Tuya. The ID and Secret are used once and forgotten."""

    _done = Signal(object)

    def __init__(self, parent, vault: KeyVault, use_devices: Callable[[list], None]):
        super().__init__(parent)
        self._vault, self._use = vault, use_devices
        self.setWindowTitle("Refresh device keys")
        self.setMinimumWidth(480)
        self.access_id, self.secret, self.region = QLineEdit(), QLineEdit(), QComboBox()
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        for code, name in REGIONS.items():
            self.region.addItem(name, code)
        self.region.setCurrentIndex(max(0, self.region.findData(vault.region)))
        form = QFormLayout()
        form.addRow("Access ID", self.access_id)
        form.addRow("Access Secret", self.secret)
        form.addRow("Data center", self.region)
        self.problem = common.Notice("#d13438")
        self.go, cancel, site = QPushButton("Get devices"), QPushButton("Cancel"), QPushButton("Open iot.tuya.com")
        self.go.setDefault(True)
        self.go.clicked.connect(self.start)
        cancel.clicked.connect(self.reject)
        site.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://iot.tuya.com/")))
        buttons = QHBoxLayout()
        buttons.addWidget(site)
        buttons.addStretch()
        buttons.addWidget(self.go)
        buttons.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(common.Note("You find the ID and Secret on your project's Overview page. They are sent only "
                                     "to Tuya and are not saved."))
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addLayout(buttons)
        self._done.connect(self._finished)

    def start(self) -> None:
        access_id, secret, region = self.access_id.text().strip(), self.secret.text().strip(), self.region.currentData()
        if not access_id or not secret:
            self.problem.show_text("Enter the Access ID and the Access Secret.")
            return
        self.go.setEnabled(False)
        self.go.setText("Asking Tuya…")
        self.problem.show_text("")

        def work() -> None:
            try:
                result = fetch_devices(access_id, secret, region)
            except CloudError as error:
                result = error
            try:
                self._done.emit(result)
            except RuntimeError:
                pass  # the dialog was closed meanwhile

        threading.Thread(target=work, daemon=True).start()

    def _finished(self, result: object) -> None:
        self.go.setEnabled(True)
        self.go.setText("Get devices")
        if self._closed:
            return
        if isinstance(result, CloudError):
            self.problem.show_text(str(result))
            return
        old = self._vault.load()
        devices, missing = merge_devices(old, result)
        if missing and not common.ask_person(
                self, "Devices missing", f"Tuya's list no longer has: {', '.join(d.name for d in missing)}.\n\n"
                "Remove from this app too? Their protection settings would be lost.", "Remove"):
            devices += missing
        try:
            self._vault.save(devices, self.region.currentData())
        except OSError as error:
            self.problem.show_text(f"The keys could not be saved: {error.strerror or error}")
            return
        self.secret.clear()
        self.access_id.clear()
        self._use(devices)
        self.accept()

    _closed = False

    def reject(self) -> None:
        self._closed = True
        self.secret.clear()
        super().reject()
