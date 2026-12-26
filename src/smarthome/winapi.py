"""Windows features: hotkeys, starting with Windows, and running only once."""

from __future__ import annotations

import ctypes
import getpass
import winreg
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket

MODIFIERS = {"Alt": 0x1, "Ctrl": 0x2, "Shift": 0x4, "Meta": 0x8}
NO_REPEAT, WM_HOTKEY = 0x4000, 0x0312
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def parse_keys(text: str) -> tuple[int, int] | None:
    """"Ctrl+Alt+L" as Windows modifiers and key code; None if it can't be a hotkey."""
    *names, key = text.split("+") if text else [""]
    if not all(n in MODIFIERS for n in names) or not {"Ctrl", "Alt", "Meta"} & set(names):
        return None
    modifiers = sum(MODIFIERS[n] for n in set(names))
    if len(key) == 1 and (key.isdigit() or "A" <= key <= "Z"):
        return modifiers, ord(key)
    if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return modifiers, 0x6F + int(key[1:])
    return None


class WindowsRegistrar(QAbstractNativeEventFilter):
    """Receives hotkeys on the interface thread."""

    def __init__(self):
        super().__init__()
        self.pressed: Callable[[int], None] = lambda number: None
        QCoreApplication.instance().installNativeEventFilter(self)

    def register(self, number: int, modifiers: int, key: int) -> bool:
        return bool(ctypes.windll.user32.RegisterHotKey(None, number, modifiers | NO_REPEAT, key))

    def unregister(self, number: int) -> None:
        ctypes.windll.user32.UnregisterHotKey(None, number)

    def nativeEventFilter(self, kind, message):
        if kind == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                self.pressed(msg.wParam)
        return False, 0


class Hotkeys:
    def __init__(self, action: Callable[[str], None], registrar):
        self._action, self._registrar = action, registrar
        self._numbers: dict[int, str] = {}
        self._keys: dict[int, tuple[int, int]] = {}
        self._next = 1
        self._paused = False
        registrar.pressed = self.pressed

    def set(self, device: str, keys: str) -> str:
        """Set or clear a device's hotkey. Returns a problem to show, or nothing."""
        self.pause(False)
        old = [n for n, d in self._numbers.items() if d == device]
        if keys:
            parsed = parse_keys(keys)
            if parsed is None:
                return "Use Ctrl, Alt or Windows together with a letter, a digit or an F key."
            number, self._next = self._next, self._next + 1
            if not self._registrar.register(number, *parsed):
                return f"{keys} is already used by another device or program."
            self._numbers[number], self._keys[number] = device, parsed
        for number in old:
            self._registrar.unregister(number)
            del self._numbers[number], self._keys[number]
        return ""

    def pause(self, paused: bool) -> None:
        """Hotkeys do nothing while a new one is being recorded."""
        if paused != self._paused:
            self._paused = paused
            for number, keys in self._keys.items():
                self._registrar.unregister(number) if paused else self._registrar.register(number, *keys)

    def keep_only(self, devices: list[str]) -> None:
        for device in set(self._numbers.values()) - set(devices):
            self.set(device, "")

    def pressed(self, number: int) -> None:
        if number in self._numbers:
            self._action(self._numbers[number])

    def clear(self) -> None:
        for number in list(self._numbers):
            self._registrar.unregister(number)
        self._numbers.clear()
        self._keys.clear()


def taskbar_is_light() -> bool:
    """The taskbar can be dark while apps are light, and the other way round."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return False


class RunKey:
    """The current user's list of programs that start with Windows."""

    @staticmethod
    def write(name: str, value: str) -> None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    @staticmethod
    def delete(name: str) -> None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            pass


class Autostart:
    NAME = "Smart Home"

    def __init__(self, registry, program: str):
        self._registry, self._program = registry, program

    def set(self, on: bool) -> None:
        if on:
            self._registry.write(self.NAME, f'"{self._program}" --hidden')
        else:
            self._registry.delete(self.NAME)


class SingleInstance:
    """Uses a Windows named pipe for this user only, not a network port."""

    def __init__(self, name: str, open_window: Callable[[], None]):
        name = f"{name}-{getpass.getuser()}"
        self._server = None
        probe = QLocalSocket()
        probe.connectToServer(name)
        self.is_first = not probe.waitForConnected(300)
        if not self.is_first:
            probe.write(b"open")
            probe.waitForBytesWritten(500)
            probe.disconnectFromServer()
            return
        self._server = QLocalServer()
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.listen(name)

        def connected():
            while socket := self._server.nextPendingConnection():
                socket.disconnected.connect(socket.deleteLater)
                open_window()

        self._server.newConnection.connect(connected)

    def close(self) -> None:
        if self._server:
            self._server.close()
