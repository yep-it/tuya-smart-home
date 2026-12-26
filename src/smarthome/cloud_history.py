"""Fills gaps in the history, for example nights with the PC off, from the logs Tuya keeps for seven days."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable

from PySide6.QtCore import QObject, QTimer, Signal

from .cloud import EXPIRED, CloudError, LogReader, TooFrequent, connect
from .history import GAP_AFTER
from .keys import CloudAccess, CloudVault
from .profiles import Profile, to_display

log = logging.getLogger(__name__)
KEPT_BY_TUYA = 7 * 86400
SETTLED = 180  # the newest minutes may not have reached Tuya yet
HOLD = {"meter": GAP_AFTER, "heater": 7200, "plug": 7200}  # others report only when a value changes
EVERY = 30 * 60
DENSE_PAGE = 150  # a full page covering less than this many seconds: readings every second or so


def ranges_without(taken: Iterable[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    """What is left of start..end after removing the ranges in `taken`."""
    left, at = [], start
    for a, b in sorted(taken):
        if a > at:
            left.append((at, min(a, end)))
        at = max(at, b)
        if at >= end:
            break
    if at < end:
        left.append((at, end))
    return [(a, b) for a, b in left if b > a]


def _number(value: object) -> float | None:
    try:
        return float(value) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None
    except ValueError:
        return None


def to_minutes(profile: Profile, events: list[tuple[float, str, object]], start: int,
               end: int) -> dict[str, dict[int, float]]:
    """Tuya's log rows as one value per minute, by reading."""
    readings: dict[str, dict[int, list[float]]] = {}
    for at, code, value in sorted(events, key=lambda e: e[0]):
        metric, dp = profile.logged.get(code, (None, None))
        number = _number(value)
        if metric and number is not None:
            readings.setdefault(metric, {}).setdefault(int(at) // 60 * 60, []).append(
                to_display(profile.dp(dp), number))
    result = {}
    for metric, minutes in readings.items():
        if metric == "energy_total":
            result[metric] = {m: v[-1] for m, v in minutes.items() if start <= m < end}
            continue
        filled, times = {}, sorted(minutes)
        for minute, following in zip(times, [*times[1:], end]):
            filled[minute] = sum(minutes[minute]) / len(minutes[minute])
            if following - minute <= HOLD.get(profile.kind, GAP_AFTER):
                filled.update({m: minutes[minute][-1] for m in range(minute + 60, following, 60)})
        result[metric] = {m: v for m, v in filled.items() if start <= m < end}
    return result


class HistoryFiller(QObject):
    finished = Signal(int, str)  # readings added, problem

    def __init__(self, engine, reader: Callable[[CloudAccess], LogReader] = connect, pause: float = 2.0,
                 cooldown: float = 60.0, max_requests: int = 300, vault: CloudVault | None = None):
        super().__init__()
        self._engine, self._reader, self._pause, self._max = engine, reader, pause, max_requests
        self._cooldown = cooldown
        self.vault = vault
        self._busy, self._stop = False, threading.Event()
        self._requests = 0
        self.last: tuple[float, int, str] | None = None  # when, readings added, problem
        self._timer = QTimer(self, interval=EVERY * 1000, timeout=self.run)
        self.finished.connect(self._show)

    def start(self) -> None:
        self._timer.start()
        QTimer.singleShot(15_000, self, self.run)  # after the devices have connected

    def stop(self) -> None:
        self._stop.set()
        self._timer.stop()

    def turn_off(self) -> None:
        self.vault.remove()
        self.last = None
        self._engine.trial_expired = False

    @property
    def busy(self) -> bool:
        return self._busy

    def run(self) -> None:
        access = self.vault.load() if self.vault else None
        if access is None or self._busy or self._stop.is_set():
            return
        self._busy = True

        def work() -> None:
            try:
                result = self.fill(access)
            except Exception as error:
                log.error("filling the history failed: %s", type(error).__name__)
                result = 0, "The history could not be filled. The app will try again later."
            self._busy = False
            try:
                self.finished.emit(*result)
            except RuntimeError:
                pass  # the app is closing

        threading.Thread(target=work, name="tuya-history", daemon=True).start()

    def _show(self, added: int, problem: str) -> None:
        if self.last is None and self.vault and self.vault.load() is None:
            return  # turned off meanwhile
        self.last = self._engine._wall(), added, problem
        if problem in ("", EXPIRED):  # other problems say nothing about the trial
            self._engine.trial_expired = problem == EXPIRED
        if added:
            self._engine.history_filled()

    def fill(self, access: CloudAccess) -> tuple[int, str]:
        """Ask Tuya for what is missing, newest first. Returns the readings added and a problem, if any."""
        self._requests, self._added = 0, 0
        try:
            reader = self._reader(access)
            devices = sorted(self._engine.devices_with_history(), key=lambda d: d[1].kind != "meter")
            for device, profile in devices:
                self._added += self._fill_device(reader, device, profile)
        except CloudError as error:
            return self._added, str(error)
        return self._added, ""

    def _fill_device(self, reader: LogReader, device: str, profile: Profile) -> int:
        history = self._engine.history
        end = int(self._engine._wall() - SETTLED) // 60 * 60
        start = end - KEPT_BY_TUYA
        main = next(iter(profile.metrics))
        added = 0
        for a, b in reversed(ranges_without(history.covered(device, main, start, end), start, end)):
            before = HOLD.get(profile.kind, 0) if profile.kind != "meter" else 0  # the value the gap began with
            events, oldest, problem = self._read(reader, device, ",".join(profile.logged), a - before, b)
            reached = max(a, oldest)
            for metric, minutes in to_minutes(profile, events, reached, b).items():
                added += history.fill(device, metric, minutes)
            if reached < b:
                history.mark_filled(device, reached, b)
            if problem:
                self._added += added
                raise problem
            if self._requests >= self._max or self._stop.is_set():
                break
        return added

    def _read(self, reader: LogReader, device: str, codes: str, start: int,
              end: int) -> tuple[list, int, CloudError | None]:
        """Rows between start and end, how far back they are complete, and what stopped the reading, if anything."""
        events, until, key, refused = [], end, None, 0

        def reached() -> int:
            return int(events[-1][0]) // 60 * 60 + 60 if key else until

        while self._requests < self._max:
            self._requests += 1
            try:
                rows, following = reader.page(device, codes, start, until, key)
            except TooFrequent as problem:
                refused += 1
                if refused > 5 or self._stop.wait(self._cooldown):
                    return events, reached(), problem
                continue
            except CloudError as problem:
                return events, reached(), problem
            refused, key = 0, following
            events += rows
            if key is None:
                return events, start, None
            newest, oldest = rows[0][0], rows[-1][0]
            if newest - oldest < DENSE_PAGE:  # one page every three minutes is enough
                until, key = int(min(oldest, newest - 180)), None
                if until <= start:
                    return events, start, None
            if self._stop.wait(self._pause):
                break
        return events, reached(), None
