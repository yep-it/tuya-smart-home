"""Starts the app and connects its parts."""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .cloud_history import HistoryFiller
from .engine import Engine
from .files import set_aside
from .finder import Finder, WindowsNetwork
from .keys import CloudVault, KeyVault
from .link import DeviceLink, TinyTuyaTransport
from .store import Store
from .ui import common
from .ui.first_run import FirstRun, load_devices
from .ui.settings_page import ActivityPage, DeviceSettings, KeysDialog, SettingsPage
from .ui.tray import Tray
from .ui.window import MainWindow
from .winapi import Autostart, Hotkeys, RunKey, SingleInstance, WindowsRegistrar


def default_folder() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "smart-home"


def program_path() -> str:
    return sys.executable if getattr(sys, "frozen", False) else str(Path(sys.executable).with_name("smart-home.exe"))


def link_factory(store: Store, finder: Finder):
    """Real links. The address and protocol version that worked are remembered."""

    def make(info, profile, gate, emit) -> DeviceLink:
        settings = store.settings.device(info.id)
        transport = TinyTuyaTransport(info.id, info.key, settings.version)

        def locate(try_open):
            ip = finder.locate(info.mac, settings.last_ip, try_open)
            if ip:
                settings.last_ip, settings.version = ip, transport.version
            return ip

        return DeviceLink(info.id, profile, transport, gate, locate, emit)

    return make


def refresh_autostart(store: Store, autostart: Autostart) -> None:
    """If the app starts with Windows, make that the version that is being used."""
    if store.settings.start_with_windows:
        try:
            autostart.set(True)
        except OSError:
            store.warn("“Start with Windows” could not be updated.")


def instance_name(folder: Path) -> str:
    """One running copy per data folder."""
    return "smart-home-" + hashlib.sha256(str(folder.resolve()).lower().encode()).hexdigest()[:16]


class HotkeyActions:
    def __init__(self, engine):
        self._engine, self._asking = engine, False

    def toggle(self, device: str) -> None:
        engine = self._engine
        if self._asking or device not in engine.device_ids():
            return
        view, name = engine.view(device), engine.name(device)
        power = view.profile.power_dp
        if not view.online or view.is_on is None or view.is_unknown(power):
            engine.message.emit(f"{name} is offline or its state is not known, so nothing was sent.")
        elif not view.is_working(power):
            on = not view.is_on
            self._asking = True
            try:
                common.change(engine, device, {power: on}, "hotkey", common.switch_label(on))
            finally:
                self._asking = False


class App(QObject):
    def __init__(self, store: Store, vault: KeyVault, engine: Engine):
        super().__init__()
        self.engine, self._vault = engine, vault
        self._filler = HistoryFiller(engine, vault=CloudVault(store.folder))
        self._hotkeys = Hotkeys(HotkeyActions(engine).toggle, WindowsRegistrar())
        self.window = MainWindow(engine, extras=lambda d: DeviceSettings(
            engine, d, self._hotkeys.set, self._hotkeys.pause))
        self.window.add_extra("Activity", ActivityPage(engine))
        self.window.add_extra("Settings", SettingsPage(
            engine, Autostart(RunKey(), program_path()), self.refresh_keys, self._filler))
        self.tray = Tray(engine)
        self.tray.open_window.connect(self.window.open)
        self.tray.open_settings.connect(lambda: self.window.open("Settings"))
        self.tray.quit.connect(QApplication.quit)
        engine.message.connect(self._tell)
        engine.devices_changed.connect(lambda: self._hotkeys.keep_only(engine.device_ids()))
        for device in engine.device_ids():
            if keys := engine.settings.device(device).hotkey:
                if problem := self._hotkeys.set(device, keys):
                    self.window.notice.show_text(f"{engine.name(device)}: {problem}")
        self.tray.show()
        self._filler.start()

    def _tell(self, text: str) -> None:
        """When nothing of the app is visible, for example after a hotkey, use a notification."""
        window_seen = self.window.isVisible() and not self.window.isMinimized()
        if not window_seen and not self.tray.panel.isVisible():
            self.tray.showMessage("Smart Home", text, self.tray.icon(), 6000)

    def refresh_keys(self) -> None:
        KeysDialog(self.window, self._vault, self.engine.set_devices).exec()

    def close(self) -> None:
        self._filler.stop()
        self._hotkeys.clear()
        self.tray.hide()
        self.engine.stop()


def main() -> int:
    parser = argparse.ArgumentParser(prog="Smart Home")
    parser.add_argument("--hidden", action="store_true", help="start in the tray without opening the window")
    parser.add_argument("--data", type=Path, default=default_folder(), help="folder for settings and history")
    options = parser.parse_args()
    folder = options.data
    folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=[
        RotatingFileHandler(folder / "app.log", maxBytes=300_000, backupCount=1, encoding="utf-8")])

    qt = QApplication(sys.argv[:1])
    qt.setApplicationName("Smart Home")
    qt.setWindowIcon(QIcon(common.app_pixmap()))
    qt.setQuitOnLastWindowClosed(False)
    running: list[App] = []
    instance = SingleInstance(instance_name(folder), lambda: running and running[0].window.open())
    if not instance.is_first:
        return 0

    store, vault = Store(folder), KeyVault(folder)
    common.set_text_size(max(100, min(200, store.settings.text_size)))
    devices, region = load_devices(store, vault)
    first = not store.setup_done
    if first:
        if FirstRun(store, vault, devices, region).exec() != FirstRun.DialogCode.Accepted:
            return 0
    elif vault.unreadable and not devices:
        store.warn("The saved device keys can't be read. Open Settings and choose “Refresh device keys”.")
    elif devices and (vault.unreadable or not vault.path.exists()):
        if vault.unreadable:
            set_aside(vault.path)
        vault.save(devices, region)
    if folder == default_folder():
        refresh_autostart(store, Autostart(RunKey(), program_path()))
    finder = Finder(WindowsNetwork())
    engine = Engine(store, devices, link_factory(store, finder))
    finder.skip = engine.addresses_to_skip
    app = App(store, vault, engine)
    running.append(app)
    engine.start()
    if first or not options.hidden:
        app.window.open()
    code = qt.exec()
    app.close()
    instance.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
