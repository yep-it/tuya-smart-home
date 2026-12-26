"""The tray icon and the panel that opens from it."""

from __future__ import annotations

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QIcon
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget

from ..store import Level
from ..winapi import taskbar_is_light
from . import common


class DeviceRow(QWidget):
    def __init__(self, engine, device: str, panel: "TrayPanel"):
        super().__init__()
        self._engine, self._device, self._panel = engine, device, panel
        self.name, self.note = QLabel(), common.Note()
        self.state, self.padlock, self.switch = common.Note(), common.Padlock(), common.Switch()
        self.state.setWordWrap(False)
        self.switch.asked.connect(self._asked)
        text = QVBoxLayout()
        text.setSpacing(1)
        text.addWidget(self.name)
        text.addWidget(self.note)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.addLayout(text, 1)
        for widget in (self.state, self.padlock, self.switch):
            layout.addWidget(widget)
        self.refresh()

    def refresh(self) -> None:
        engine, view = self._engine, self._engine.view(self._device)
        power = view.profile.power_dp
        locked = engine.gate.level(self._device) is Level.LOCKED
        switchable = power is not None and view.profile.kind != "meter"
        self.name.setText(engine.name(self._device))
        self.switch.setAccessibleName(engine.name(self._device))
        self.note.setText(common.summary(engine, self._device))
        unknown = view.is_unknown(power)
        self.padlock.setVisible(locked)
        self.state.setVisible(locked and switchable and view.online)
        self.state.setText("Unknown" if unknown or view.is_on is None else "On" if view.is_on else "Off")
        common.show(self.switch, switchable and not locked)
        self.switch.show_state(None if unknown or not view.online else view.is_on, True, view.is_working(power))

    def _asked(self, on: bool) -> None:
        view = self._engine.view(self._device)
        self._panel.notice.show_text("")
        common.change(self._engine, self._device, {view.profile.power_dp: on}, "tray", common.switch_label(on))


class TrayPanel(QWidget):
    open_window = Signal()

    def __init__(self, engine):
        super().__init__(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self._engine = engine
        self.setObjectName("panel")
        self.power, self.temperature = common.big_label(), common.big_label()
        self.power_note, self.temperature_note = common.Note(), common.Note()
        self.cost = QLabel()
        self.cost.setWordWrap(True)
        self.cost.setContentsMargins(14, 0, 14, 10)
        self.alarm, self.notice = common.Notice("#d13438"), common.Notice()
        self.rows: dict[str, DeviceRow] = {}

        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(self.power)
        left.addWidget(self.power_note)
        right.addWidget(self.temperature, alignment=Qt.AlignmentFlag.AlignRight)
        right.addWidget(self.temperature_note, alignment=Qt.AlignmentFlag.AlignRight)
        self.temperature_note.setWordWrap(False)
        head = QHBoxLayout()
        head.setContentsMargins(14, 12, 14, 10)
        head.addLayout(left, 1)
        head.addLayout(right)

        self._list = QVBoxLayout()
        self._list.setSpacing(0)
        self.open_button, self.lock_all = QPushButton("Open window"), QPushButton("Lock everything")
        self.open_button.clicked.connect(self._open)
        self.lock_all.clicked.connect(lambda: self.notice.show_text(common.lock_everything(self._engine)))
        foot = QHBoxLayout()
        foot.setContentsMargins(14, 10, 14, 12)
        foot.addWidget(self.open_button)
        foot.addWidget(self.lock_all)

        messages = QVBoxLayout()
        messages.setContentsMargins(14, 0, 14, 0)
        messages.addWidget(self.alarm)
        messages.addWidget(self.notice)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        layout.addLayout(head)
        layout.addWidget(self.cost)
        layout.addLayout(messages)
        layout.addLayout(self._list)
        layout.addWidget(common.line())
        layout.addLayout(foot)
        self.rebuild()
        common.text_size.changed.connect(self.rebuild)
        engine.changed.connect(self.refresh)
        engine.devices_changed.connect(self.rebuild)
        engine.settings_changed.connect(self.rebuild)
        engine.message.connect(self.notice.show_text)

    def rebuild(self) -> None:
        self.setFixedWidth(3 * common.px(110))
        while item := self._list.takeAt(0):
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.rows = {}
        for device in self._engine.device_ids():
            if self._engine.settings.device(device).in_tray:
                self.rows[device] = DeviceRow(self._engine, device, self)
                self._list.addWidget(common.line())
                self._list.addWidget(self.rows[device])
        self.refresh()

    def refresh(self, device: str = "") -> None:
        for name, row in self.rows.items():
            if not device or name == device:
                row.refresh()
        meter, heater = self._engine.of_kind("meter"), self._engine.of_kind("heater")
        power_known = bool(meter and meter.online and meter.reading("power") is not None)
        self.power.setText(meter.text("19") if power_known else "–")
        self.power_note.setText(f"Power now, {meter.text('20')}" if power_known else "Power now")
        self.temperature.setText(room_temperature(heater) or "–")
        self.temperature_note.setText(self._engine.name(heater.info.id) if heater else "")
        self.cost.setText("   ·   ".join(f"{name} {common.usage_text(self._engine, u)}"
                                         for name, u in common.meter_usage(self._engine)))
        self.cost.setVisible(bool(self.cost.text()))
        self.alarm.show_text(self._engine.active_alarm() or "")
        self.adjustSize()

    def _open(self) -> None:
        self.hide()
        self.open_window.emit()

    def open_near(self, icon: QRect) -> None:
        """Show the panel next to the tray icon, wherever the taskbar is."""
        self.notice.show_text("")
        self.refresh()
        point = icon.center() if icon.isValid() and not icon.isEmpty() else QCursor.pos()
        screen = QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()
        area, margin = screen.availableGeometry(), 8
        x = min(max(point.x() - self.width() // 2, area.left() + margin), area.right() - self.width() - margin)
        above = point.y() > area.center().y()
        y = area.bottom() - self.height() - margin if above else area.top() + margin
        self.move(x, y)
        self.show()
        self.activateWindow()


def room_temperature(heater) -> str | None:
    if heater is None or not heater.online or heater.reading("temperature") is None:
        return None
    return heater.text("15" if common.in_fahrenheit(heater) and heater.value("15") is not None else "3")


def _watts(engine) -> float | None:
    meter = engine.of_kind("meter")
    return meter.reading("power") if meter and meter.online else None


def icon_text(engine) -> str:
    watts = _watts(engine)
    if watts is None or not engine.settings.tray_shows_power:
        return ""
    return f"{watts:.0f}" if round(watts) < 1000 else f"{watts / 1000:.1f}k" if watts < 9950 else f"{watts / 1000:.0f}k"


def tooltip(engine) -> str:
    watts, room = _watts(engine), room_temperature(engine.of_kind("heater"))
    meter = engine.of_kind("meter")
    volts = meter.reading("voltage") if meter else None
    power = watts is not None and f"Power: {watts:,.0f} W" + (f", {volts:.0f} V" if volts is not None else "")
    costs = [f"{name}: {common.usage_text(engine, u)}" for name, u in common.meter_usage(engine)]
    lines = ["Smart Home", engine.active_alarm(), power, *costs, room and f"Room: {room}"]
    return "\n".join(t for t in lines if t)


class Tray(QSystemTrayIcon):
    open_window = Signal()
    open_settings = Signal()
    quit = Signal()

    def __init__(self, engine):
        super().__init__()
        self._engine, self._shown = engine, None
        self.panel = TrayPanel(engine)
        self.panel.open_window.connect(self.open_window)
        self._menu = QMenu()
        self._menu.addAction("Open", self.open_window.emit)
        self._menu.addAction("Lock everything", self._lock_everything)
        self._menu.addAction("Settings", self.open_settings.emit)
        self._menu.addSeparator()
        self._menu.addAction("Quit", self.quit.emit)
        self.setContextMenu(self._menu)
        self.activated.connect(self._activated)
        engine.changed.connect(self.refresh)
        engine.alert.connect(lambda title, text: self.showMessage(title, text, self.icon(), 10_000))
        self.refresh()

    def refresh(self, _device: str = "") -> None:
        dark = not taskbar_is_light()
        wanted = (icon_text(self._engine), dark)
        if wanted != self._shown:
            self._shown = wanted
            self.setIcon(QIcon(common.app_pixmap(wanted[0], colour=QColor("white" if dark else "#1b1b1b"))))
        self.setToolTip(tooltip(self._engine))

    def _lock_everything(self) -> None:
        self.showMessage("Smart Home", common.lock_everything(self._engine), self.icon())

    def _activated(self, reason) -> None:
        if reason in (self.ActivationReason.Trigger, self.ActivationReason.DoubleClick):
            self.panel.open_near(self.geometry())
