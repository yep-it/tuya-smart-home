"""The main window: devices on the left, one page per device on the right."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QListWidgetItem, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from ..store import Level
from . import common
from .device_page import DevicePage


class MainWindow(QMainWindow):
    def __init__(self, engine, extras=None):
        super().__init__()
        self._engine, self._extras = engine, extras
        self.setWindowTitle("Smart Home")
        self.setWindowIcon(QIcon(common.app_pixmap()))
        self.resize(common.px(940), common.px(720))
        self.setMinimumSize(720, 480)
        self.pages: dict[str, DevicePage] = {}
        self.extra: dict[str, QWidget] = {}
        self._items: dict[str, QListWidgetItem] = {}

        self.list = QListWidget()
        self.list.setIconSize(QSize(18, 18))
        self.list.setSpacing(2)
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.currentItemChanged.connect(self._selected)
        self.lock_all, self.undo_lock_all = QPushButton("Lock everything"), QPushButton("Undo lock everything…")
        self.lock_all.clicked.connect(lambda: self.notice.show_text(common.lock_everything(self._engine)))
        self.undo_lock_all.clicked.connect(self._undo_lock_all)
        self._side = side = QWidget()
        nav = QVBoxLayout(side)
        nav.setContentsMargins(10, 12, 6, 12)
        nav.addWidget(self.list, 1)
        nav.addWidget(self.lock_all)
        nav.addWidget(self.undo_lock_all)

        self.alarm, self.warning = common.Notice("#d13438"), common.Notice("#d13438")
        self.notice = common.Notice()
        self.stack = QStackedWidget()
        messages = QVBoxLayout()
        messages.setContentsMargins(26, 10, 26, 0)
        messages.addWidget(self.alarm)
        messages.addWidget(self.warning)
        messages.addWidget(self.notice)
        main = QVBoxLayout()
        main.setSpacing(0)
        main.addLayout(messages)
        main.addWidget(self.stack, 1)
        centre = QWidget()
        layout = QHBoxLayout(centre)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(side)
        layout.addLayout(main, 1)
        self.setCentralWidget(centre)
        self.rebuild()
        common.text_size.changed.connect(self._text_size_changed)
        engine.changed.connect(self.refresh)
        engine.devices_changed.connect(self.rebuild)
        engine.message.connect(self.notice.show_text)

    # Pages -----------------------------------------------------------------
    def make_page(self, device: str) -> DevicePage:
        page = DevicePage(self._engine, device)
        if self._extras:
            page.app_settings.addWidget(self._extras(device))
        return page

    def add_extra(self, name: str, page: QWidget) -> None:
        """A page that is not a device, listed below the devices."""
        self.extra[name] = page
        self.stack.addWidget(page)
        self._add_item(name, name)

    def _add_item(self, key: str, text: str) -> None:
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, key)
        self.list.addItem(item)
        self._items[key] = item

    def rebuild(self) -> None:
        self._side.setFixedWidth(common.px(236))
        current = self.current()
        self.list.blockSignals(True)
        self.list.clear()
        self._items = {}
        for page in self.pages.values():
            self.stack.removeWidget(page)
            page.deleteLater()
        self.pages = {}
        for device in self._engine.device_ids():
            self.pages[device] = self.make_page(device)
            self.stack.addWidget(self.pages[device])
            self._add_item(device, "")
        for name in self.extra:
            self._add_item(name, name)
        self.list.blockSignals(False)
        self.refresh()
        self.show_device(current if current in self._items else next(iter(self._items), ""))

    def _text_size_changed(self) -> None:
        # rebuilding deletes pages, so let the control that changed the size finish first
        QTimer.singleShot(0, self, self.rebuild)

    def current(self) -> str:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def show_device(self, key: str) -> None:
        if key in self._items:
            self.list.setCurrentItem(self._items[key])
            self.stack.setCurrentWidget(self.pages.get(key) or self.extra[key])

    def _selected(self, item, _previous) -> None:
        if item:
            self.notice.show_text("")
            self.show_device(item.data(Qt.ItemDataRole.UserRole))

    # Showing ---------------------------------------------------------------
    def item_text(self, device: str) -> tuple[str, str]:
        name, _, note = self._items[device].text().partition("\n")
        return name, note

    def refresh(self, device: str = "") -> None:
        for name, page in self.pages.items():
            if device and name != device:
                continue
            self._items[name].setText(f"{self._engine.name(name)}\n{common.summary(self._engine, name)}")
            locked = self._engine.gate.level(name) is Level.LOCKED
            self._items[name].setIcon(QIcon(self._padlock(locked)))
            page.refresh()
        self.undo_lock_all.setVisible(self._engine.gate.can_undo_lock_all)
        self.alarm.show_text(self._engine.active_alarm() or "")
        self.warning.show_text(self._engine.problems())

    def _padlock(self, locked: bool) -> QPixmap:
        pixmap = QPixmap(36, 36)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        if locked:
            padlock = common.Padlock()
            padlock.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            padlock.render(pixmap)
        return pixmap

    def _undo_lock_all(self) -> None:
        if common.ask_person(self, "Undo lock everything",
                             "Give the devices back the protection they had before?\n\n"
                             "Devices that were locked before stay locked.", "Undo"):
            self._engine.gate.undo_lock_all()

    def open(self, key: str = "") -> None:
        if key:
            self.show_device(key)
        self.showNormal() if self.isMinimized() else self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        """Closing keeps the app in the tray."""
        event.ignore()
        self.hide()
