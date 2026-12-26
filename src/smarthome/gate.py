"""The gate: the only way a change can reach a device.

A change is judged when it is requested, again when it is confirmed, and once more at the
moment of sending. `use` sends while holding the gate's lock, so when `lock()` returns,
nothing more can be sent to that device.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType

from .profiles import Access, Profile, is_valid
from .store import AppSettings, Level, Protection

log = logging.getLogger(__name__)

POWER_SUPPLIERS = {"meter", "plug", "switch"}
WALL_SWITCH_TYPE = "47"


@dataclass(frozen=True)
class Change:
    device_id: str
    dps: Mapping[str, object]
    source: str  # tray, window, hotkey
    label: str  # what the person sees, for example "Turn off"

    def __post_init__(self):
        object.__setattr__(self, "dps", MappingProxyType({str(k): v for k, v in self.dps.items()}))


@dataclass(frozen=True, eq=False)
class Permit:
    """Permission to send one change once. Only the gate creates these."""
    change: Change
    _epochs: dict[str, int] = field(repr=False)


@dataclass(frozen=True, eq=False)
class Token:
    """A question waiting for the person's answer."""
    change: Change
    _epochs: dict[str, int] = field(repr=False)


@dataclass(frozen=True)
class Allow:
    permit: Permit


@dataclass(frozen=True)
class Ask:
    token: Token
    reason: str


@dataclass(frozen=True)
class Refuse:
    reason: str


def _starts_countdown(value: object) -> bool:
    return value not in (0, "cancel", None)


class Gate:
    def __init__(self, profiles: dict[str, Profile], protection: dict[str, Protection], settings: AppSettings,
                 save: Callable[[dict[str, Protection]], None], state: Callable[[str], dict],
                 names: Callable[[str], str], wall=time.time, mono=time.monotonic):
        self._profiles = profiles
        self._protection = protection
        self._settings = settings
        self._save = save
        self._state = state
        self._names = names
        self._wall, self._mono = wall, mono
        self._lock = threading.RLock()
        self._epoch = {device: 0 for device in protection}
        self._mono_end: dict[str, float] = {}
        self._open: set[Permit | Token] = set()
        self._listeners: list[Callable[[str], None]] = []
        self._depth = 0
        self._unsaved = False
        self._news: dict[str, None] = {}
        self.save_error: str | None = None

    @contextmanager
    def _guard(self):
        """Hold the lock. Changes are saved before it is released; listeners hear of them after."""
        news = {}
        self._lock.acquire()
        self._depth += 1
        try:
            yield
        finally:
            self._depth -= 1
            if self._depth == 0:
                if self._unsaved:
                    self._store()
                news, self._news = self._news, {}
            self._lock.release()
            for device in news:
                for callback in list(self._listeners):
                    try:
                        callback(device)
                    except Exception as error:
                        log.error("a listener failed: %s", type(error).__name__)

    # Reading ---------------------------------------------------------------
    def level(self, device: str) -> Level:
        with self._guard():
            self._expire()
            return self._protection[device].level

    def unlock_ends(self, device: str) -> float | None:
        with self._guard():
            self._expire()
            return self._protection[device].unlock_until

    def powers(self, device: str) -> set[str] | None:
        with self._guard():
            powers = self._protection[device].powers
            return None if powers is None else set(powers)

    def listen(self, callback: Callable[[str], None]) -> None:
        self._listeners.append(callback)

    def tick(self) -> None:
        """End timed unlocks that have run out, and repeat a save that failed."""
        with self._guard():
            self._expire()

    # Changing protection ---------------------------------------------------
    def add_device(self, device: str, profile: Profile) -> None:
        with self._guard():
            self._profiles[device] = profile
            for known in self._epoch:  # what it is connected to is not known yet
                self._epoch[known] += 1
            if device not in self._protection:
                self._protection[device] = Protection()
                self._epoch[device] = 0
                self._changed(device)

    def lock(self, device: str) -> None:
        with self._guard():
            self._set(device, Level.LOCKED)

    def unlock(self, device: str, minutes: int | None = None) -> None:
        with self._guard():
            self._set(device, Level.ASK, minutes)

    def set_ask(self, device: str) -> bool:
        with self._guard():
            if self.level(device) is not Level.NORMAL:
                return False
            self._set(device, Level.ASK)
            return True

    def set_normal(self, device: str) -> bool:
        with self._guard():
            if self.level(device) is not Level.ASK or self._protection[device].unlock_until is not None:
                return False
            self._set(device, Level.NORMAL)
            return True

    def set_powers(self, device: str, powers: set[str] | None) -> None:
        with self._guard():
            self._protection[device].powers = None if powers is None else set(powers) - {device}
            self._changed(device)

    @property
    def can_undo_lock_all(self) -> bool:
        with self._guard():
            return any(p.before_lock_all not in (None, Level.LOCKED) for p in self._protection.values())

    def lock_all(self) -> None:
        with self._guard():
            self._expire()
            for device, p in self._protection.items():
                before = p.before_lock_all
                if before is None:
                    before = Level.LOCKED if p.unlock_until is not None else p.level
                self._set(device, Level.LOCKED, before_lock_all=before)

    def undo_lock_all(self) -> None:
        with self._guard():
            for device, p in self._protection.items():
                if p.before_lock_all is not None:
                    self._set(device, p.before_lock_all)

    def _set(self, device: str, level: Level, minutes: int | None = None,
             before_lock_all: Level | None = None) -> None:
        p = self._protection[device]
        p.level, p.before_lock_all = level, before_lock_all
        p.unlock_until = None
        self._mono_end.pop(device, None)
        if minutes is not None:
            p.unlock_until = self._wall() + minutes * 60
            self._mono_end[device] = self._mono() + minutes * 60
        self._changed(device)

    def _changed(self, device: str) -> None:
        self._epoch[device] += 1
        self._unsaved = True
        self._news[device] = None

    def _store(self) -> None:
        try:
            self._save(self._protection)
            self.save_error, self._unsaved = None, False
        except Exception as error:
            reason = getattr(error, "strerror", None) or type(error).__name__
            self.save_error = (f"The protection settings could not be saved ({reason}). They apply now, and the app "
                               "keeps trying to save them.")

    def _expire(self) -> None:
        for device, end in list(self._mono_end.items()):
            if self._wall() >= self._protection[device].unlock_until or self._mono() >= end:
                self._set(device, Level.LOCKED)

    # Asking to change something --------------------------------------------
    def request(self, change: Change) -> Allow | Ask | Refuse:
        with self._guard():
            refusal, reasons = self._judge(change)
            if refusal:
                return Refuse(refusal)
            epochs = self._snapshot(change.device_id)
            if reasons:
                token = Token(change, epochs)
                self._open.add(token)
                return Ask(token, " ".join(reasons))
            return self._allow(change, epochs)

    def confirm(self, token: Token) -> Allow | Refuse:
        with self._guard():
            stopped = self._stopped(token)
            return Refuse(stopped) if stopped else self._allow(token.change, token._epochs)

    def drop(self, token: Token) -> None:
        with self._guard():
            self._open.discard(token)

    def use(self, permit: Permit, send: Callable[[dict], object]) -> bool:
        """Send the change now, if it is still allowed. `send` must return quickly."""
        with self._guard():
            if self._stopped(permit):
                return False
            send(dict(permit.change.dps))
            return True

    def _allow(self, change: Change, epochs: dict[str, int]) -> Allow:
        permit = Permit(change, epochs)
        self._open.add(permit)
        return Allow(permit)

    def _stopped(self, item: Permit | Token) -> str | None:
        """Use up the permit or token, and say why it no longer counts, if so."""
        if item not in self._open:
            return "This change was already used."
        self._open.discard(item)
        refusal, _ = self._judge(item.change)
        if refusal:
            return refusal
        if any(self._epoch[d] != e for d, e in item._epochs.items()):
            return "The protection changed in the meantime, so nothing was sent."
        return None

    def _snapshot(self, device: str) -> dict[str, int]:
        powered, unknown = self._powered_by(device)
        return {d: self._epoch[d] for d in (self._epoch if unknown else powered | {device})}

    # The rules -------------------------------------------------------------
    def _judge(self, change: Change) -> tuple[str | None, list[str]]:
        """Why the change is refused, or the reasons to ask first."""
        self._expire()
        device = change.device_id
        if device not in self._protection or device not in self._profiles:
            return "This device is not known.", []
        profile, name = self._profiles[device], self._names(device)
        protection = self._protection[device]
        if not change.dps:
            return "There is nothing to change.", []
        seen = self._settings.device(device).seen
        for dp_id, value in change.dps.items():
            dp = profile.dp(dp_id)
            if dp.access not in (Access.EDIT, Access.CONFIRM):
                return f"{dp.name} cannot be changed from this app.", []
            levels = seen.get(dp_id)
            if not is_valid(dp, value, set(levels) if isinstance(levels, list) else set()):
                return f"{dp.name} cannot be set to that value.", []
        if protection.level is Level.LOCKED:
            return f"{name} is locked.", []
        if profile.kind == "heater":
            limit = self._settings.heater_max_c
            if change.dps.get("2", 0) > limit or change.dps.get("14", 0) > limit * 9 / 5 + 32:
                return f"The highest temperature allowed in settings is {limit} °C.", []

        powered, unknown = self._powered_by(device)
        starts = profile.countdown_dp in change.dps and _starts_countdown(change.dps[profile.countdown_dp])
        # with unknown power links, any other device could be the one that loses power
        affected = set(self._protection) if unknown else powered | {device}
        if starts and any(self._protection[d].unlock_until is not None for d in affected):
            return "A countdown can't be started during a 10-minute unlock, because it could run out later.", []

        reasons = []
        affects_power = bool({profile.power_dp, profile.countdown_dp} & set(change.dps)) or (
            profile.kind == "switch" and WALL_SWITCH_TYPE in change.dps)
        if profile.kind in POWER_SUPPLIERS and affects_power:
            locked = sorted(self._names(d) for d in powered if self._protection[d].level is Level.LOCKED)
            if locked:
                if change.dps.get(profile.power_dp) is False or starts:
                    return f"{name} powers {', '.join(locked)}, which is locked.", []
                reasons.append(f"{name} powers {', '.join(locked)}, which is locked and could change too.")
            elif unknown and any(p.level is Level.LOCKED for d, p in self._protection.items() if d != device):
                reasons.append(f"{name} may power a device that is locked. "
                               "You can set what it powers on its page.")
            asking = sorted(self._names(d) for d in powered if self._protection[d].level is Level.ASK)
            if asking:
                reasons.append(f"{name} powers {', '.join(asking)}, which could change too.")
        if profile.kind == "meter" and affects_power:
            reasons.append("This can cut the power. Your PC, router and other devices may turn off.")
        confirm = any(profile.dp(d).access is Access.CONFIRM for d in change.dps)
        if not reasons and (confirm or protection.level is Level.ASK):
            reasons.append(f"{name} is set to ask before every change.")
        return None, reasons

    def _powered_by(self, device: str) -> tuple[set[str], bool]:
        """Every device this one supplies, directly or through others, and whether part of that is unknown."""
        found, unknown, todo = set(), False, [device]
        visited = set()
        while todo:
            current = todo.pop()
            if current in visited or current not in self._protection:
                continue
            visited.add(current)
            if current not in self._profiles or self._profiles[current].kind not in POWER_SUPPLIERS:
                continue
            powers = self._protection[current].powers
            if powers is None:
                unknown = True
                continue
            known = powers & set(self._protection)
            found |= known
            todo.extend(known)
        return found - {device}, unknown

    def running_countdowns(self, device: str) -> list[tuple[str, int]]:
        """Countdowns that could still switch this device: its own, then those of what powers it."""
        with self._guard():
            suppliers = []
            for d in self._protection:
                powered, unknown = self._powered_by(d)
                if d != device and (device in powered or unknown):
                    suppliers.append(d)
            # nearest supplier first: one that is itself powered by another comes before it
            suppliers.sort(key=lambda d: len(self._powered_by(d)[0]))
            running = [(d, self._seconds_left(d)) for d in [device, *suppliers]]
            return [(d, seconds) for d, seconds in running if seconds > 0]

    def _seconds_left(self, device: str) -> int:
        profile, state = self._profiles.get(device), self._state(device)
        if profile is None or profile.countdown_dp is None:
            return 0
        value = state.get(profile.countdown_dp)
        if profile.kind == "heater":
            if not _starts_countdown(value):
                return 0
            minutes = state.get("20")
            hours = re.fullmatch(r"(\d+)h", str(value))
            if hours is None:
                return 0
            return minutes * 60 if isinstance(minutes, int) else int(hours[1]) * 3600
        return value if isinstance(value, int) else 0
