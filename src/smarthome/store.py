"""Settings and protection levels, as JSON files in the app's data folder."""

from __future__ import annotations

import json
import os  # noqa: F401  (the tests make os.replace fail through this module)
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path

from .files import set_aside, write_atomic


class Level(Enum):
    LOCKED = "locked"
    ASK = "ask"
    NORMAL = "normal"


@dataclass
class Protection:
    level: Level = Level.LOCKED
    unlock_until: float | None = None  # end of a timed unlock; never saved
    powers: set[str] | None = None  # devices this one supplies; None = not known
    before_lock_all: Level | None = None


def starting_protection(kinds: dict[str, str]) -> dict[str, Protection]:
    levels = {"meter": Level.ASK, "heater": Level.NORMAL, "plug": Level.NORMAL, "switch": Level.NORMAL}
    return {device: Protection(levels.get(kind, Level.LOCKED)) for device, kind in kinds.items()}


@dataclass
class DeviceSettings:
    name: str = ""
    position: int = 0
    in_tray: bool = True
    contact: bool = True
    notify_offline: bool = False
    hotkey: str = ""
    last_ip: str = ""
    version: float = 0.0
    seen: dict = field(default_factory=dict)  # dp -> values the device has reported
    looks: dict = field(default_factory=dict)  # name -> dps


@dataclass
class AppSettings:
    heater_max_c: int = 25
    heater_remind_hours: int = 3  # 0 = off
    price: float | None = None
    price_source: str = ""  # meter or manual; empty in files from before this setting
    trial_told: float = 0.0  # when the person was last told that the Tuya trial expired
    price_corrected: bool = False  # versions up to 0.2.0 read the meter's price ten times too high
    text_size: int = 120  # percent
    currency: str = ""
    power_alert_w: int | None = None
    start_with_windows: bool = False
    tray_shows_power: bool = True
    notifications: bool = True
    quiet_from: str = ""
    quiet_to: str = ""
    history_days: int = 365
    devices: dict[str, DeviceSettings] = field(default_factory=dict)

    def device(self, device_id: str) -> DeviceSettings:
        return self.devices.setdefault(device_id, DeviceSettings())


_OPTIONAL = {"price": (int, float), "power_alert_w": (int,)}


def _fill(target: object, data: object) -> object:
    """Copy the values that have the expected type; ignore everything else."""
    if isinstance(data, dict):
        for f in fields(target):
            if f.name == "devices" or f.name not in data:
                continue
            value, default = data[f.name], getattr(target, f.name)
            expected = _OPTIONAL.get(f.name) or ((int, float) if isinstance(default, float) else type(default))
            if value is None and f.name in _OPTIONAL:
                continue
            if isinstance(value, expected) and (not isinstance(value, bool) or expected is bool):
                setattr(target, f.name, value)
    return target


class Store:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.settings_path = self.folder / "settings.json"
        self.protection_path = self.folder / "protection.json"
        self._setup_path = self.folder / "setup-done"
        self._saving_path = self.folder / "protection.saving"
        self.warning: str | None = None
        self._unread = False
        self.settings = self._load_settings()

    # First run -----------------------------------------------------------
    @property
    def setup_done(self) -> bool:
        return self._setup_path.exists()

    def finish_setup(self) -> None:
        write_atomic(self._setup_path, b"1")

    # Settings ------------------------------------------------------------
    def _load_settings(self) -> AppSettings:
        settings = AppSettings()
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not settings")
        except FileNotFoundError:
            return settings
        except (OSError, ValueError):
            try:
                kept = f"The old file was kept as {set_aside(self.settings_path).name}."
            except OSError:
                self._unread, kept = True, "Changes to the settings are not saved until the app is started again."
            self.warn("The app settings could not be read, so names, limits, hotkeys and saved looks are back to "
                      f"their defaults. {kept}")
            return settings
        _fill(settings, data)
        devices = data.get("devices")
        if isinstance(devices, dict):
            settings.devices = {k: _fill(DeviceSettings(), v) for k, v in devices.items()}
        for device in settings.devices.values():
            device.seen = {k: [x for x in v if isinstance(x, str)] for k, v in device.seen.items() if isinstance(v, list)}
            device.looks = {k: v for k, v in device.looks.items() if isinstance(v, dict)}
        return settings

    def warn(self, text: str) -> None:
        self.warning = f"{self.warning}\n{text}" if self.warning else text

    def save_settings(self) -> None:
        if self._unread:
            raise OSError("the old settings file is in use")
        self._write(self.settings_path, asdict(self.settings))

    # Protection ----------------------------------------------------------
    def load_protection(self, device_ids: list[str]) -> dict[str, Protection]:
        """Anything missing or unreadable means locked."""
        try:
            if self._saving_path.exists():
                raise ValueError("the last save did not finish")
            data = json.loads(self.protection_path.read_text(encoding="utf-8"))
            saved = {k: self._read_protection(v) for k, v in data.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            saved = {}
            if self.setup_done:
                self.warn("The protection settings are missing or damaged, so every device is Locked. "
                                "Check each device's protection before unlocking it.")
        return {d: saved.get(d) or Protection() for d in device_ids}

    @staticmethod
    def _read_protection(item: dict) -> Protection:
        powers, before = item["powers"], item["before_lock_all"]
        if powers is not None and not (isinstance(powers, list) and all(isinstance(p, str) for p in powers)):
            raise ValueError("powers")
        return Protection(Level(item["level"]), None, None if powers is None else set(powers),
                          None if before is None else Level(before))

    def save_protection(self, protection: dict[str, Protection]) -> None:
        """If this fails, the next start locks everything instead of using the old levels."""
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            self._saving_path.touch()
        except OSError:
            self.protection_path.unlink(missing_ok=True)
            raise
        self._write(self.protection_path, {
            device: {
                "level": (Level.LOCKED if p.unlock_until is not None else p.level).value,
                "powers": None if p.powers is None else sorted(p.powers),
                "before_lock_all": p.before_lock_all and p.before_lock_all.value,
            } for device, p in protection.items()})
        self._saving_path.unlink(missing_ok=True)

    @staticmethod
    def _write(path: Path, content: object) -> None:
        write_atomic(path, json.dumps(content, indent=2).encode())
