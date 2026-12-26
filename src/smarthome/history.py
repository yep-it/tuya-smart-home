"""Readings over time, energy, cost, and the log of changes, in one SQLite file."""

from __future__ import annotations

import csv
import logging
import sqlite3
import threading
import time
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from datetime import time as clock_time
from pathlib import Path

from .files import set_aside
from .gate import Change

log = logging.getLogger(__name__)
GAP_AFTER = 180  # seconds without a reading
ACTIVITY_DAYS = 90
_TABLES = """
CREATE TABLE IF NOT EXISTS samples (device TEXT, metric TEXT, minute INTEGER, total REAL, count INTEGER,
                                    PRIMARY KEY (device, metric, minute)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS totals (device TEXT, minute INTEGER, kwh REAL, PRIMARY KEY (device, minute)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS filled (device TEXT, start INTEGER, end INTEGER);
CREATE TABLE IF NOT EXISTS prices (at REAL PRIMARY KEY, price REAL);
CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY, at REAL, device TEXT, label TEXT, source TEXT,
                                     outcome TEXT, detail TEXT);
"""


@dataclass(frozen=True)
class Energy:
    kwh: float
    estimated: bool
    gaps: list[tuple[int, int, float]] = field(default_factory=list)  # start, end, kWh used meanwhile


@dataclass(frozen=True)
class Usage:
    """Energy and cost of a period so far."""
    kwh: float
    cost: float | None
    estimated: bool
    since: float | None  # first reading, if the period began before it


@dataclass(frozen=True)
class Entry:
    at: float
    device: str
    label: str
    source: str
    outcome: str
    detail: str


def day_bounds(day: date, tz: tzinfo | None = None) -> tuple[int, int]:
    """First and last moment of a day, which is not always 24 hours long."""
    start, end = (datetime.combine(d, clock_time(), tz).timestamp() for d in (day, day + timedelta(days=1)))
    return int(start), int(end)


class History:
    def __init__(self, path: Path):
        self._lock = threading.RLock()
        self._recent: dict[tuple[str, str, int], list] = {}
        self.problem = ""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = self._open(path)
        except sqlite3.DatabaseError:
            set_aside(path)
            self._db = self._open(path)

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection:
        db = sqlite3.connect(path, check_same_thread=False, timeout=0.5)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(_TABLES)
        except sqlite3.DatabaseError:
            db.close()
            raise
        return db

    def close(self) -> None:
        with self._lock:
            self._write(lambda: None)
            self._db.close()

    def _write(self, action: Callable[[], object]) -> None:
        """Save what is waiting, then do `action`. A failure loses these readings but never stops the app."""
        try:
            self._flush()
            action()
            self.problem = ""
        except sqlite3.Error as error:
            self._failed(error)

    def _failed(self, error: sqlite3.Error) -> None:
        self._recent.clear()
        self.problem = f"The history and activity log can't be saved right now ({error})."
        log.error("history failed: %s", error)

    def _insert(self, query: str, values: tuple) -> None:
        with self._db:
            self._db.execute(query, values)

    # Writing ---------------------------------------------------------------
    def add(self, device: str, metric: str, value: float, at: float) -> None:
        minute = int(at) // 60 * 60
        with self._lock:
            if any(m != minute for _, _, m in self._recent):
                self._write(lambda: None)
            item = self._recent.setdefault((device, metric, minute), [0.0, 0, 0.0])
            item[0] += value
            item[1] += 1
            item[2] = value

    def _flush(self) -> None:
        if not self._recent:
            return
        with self._db:
            for (device, metric, minute), (total, count, last) in self._recent.items():
                if metric == "energy_total":
                    self._db.execute("INSERT OR REPLACE INTO totals VALUES (?, ?, ?)", (device, minute, last))
                else:
                    self._db.execute(
                        "INSERT INTO samples VALUES (?, ?, ?, ?, ?) ON CONFLICT DO UPDATE "
                        "SET total = total + excluded.total, count = count + excluded.count",
                        (device, metric, minute, total, count))
        self._recent.clear()

    def covered(self, device: str, metric: str, start: int, end: int) -> list[tuple[int, int]]:
        """Times with readings of our own, or already filled."""
        result = [tuple(r) for r in self._rows("SELECT start, end FROM filled WHERE device = ? AND end > ? AND start < ?",
                                               device, start, end)]
        for (minute,) in self._rows("SELECT minute FROM samples WHERE device = ? AND metric = ? AND minute >= ? "
                                    "AND minute < ? ORDER BY minute", device, metric, start, end):
            if result and 0 <= minute - result[-1][1] <= GAP_AFTER:
                result[-1] = result[-1][0], minute + 60
            else:
                result.append((minute, minute + 60))
        return result

    def fill(self, device: str, metric: str, minutes: dict[int, float]) -> int:
        """Add readings from elsewhere. Our own readings are never replaced."""
        rows = [(device, m, v) for m, v in minutes.items()]
        if metric == "energy_total":
            query = "INSERT OR IGNORE INTO totals (device, minute, kwh) VALUES (?, ?, ?)"
        else:
            query = "INSERT OR IGNORE INTO samples (device, minute, total, count, metric) VALUES (?, ?, ?, 1, ?)"
            rows = [(*r, metric) for r in rows]
        added = [0]

        def insert() -> None:
            with self._db:
                added[0] = max(0, self._db.executemany(query, rows).rowcount)

        with self._lock:
            self._write(insert)
        return added[0]

    def mark_filled(self, device: str, start: int, end: int) -> None:
        with self._lock:
            self._write(lambda: self._insert("INSERT INTO filled VALUES (?, ?, ?)", (device, start, end)))

    def set_price(self, price: float, at: float) -> None:
        with self._lock:
            self._write(lambda: self._insert("INSERT OR REPLACE INTO prices VALUES (?, ?)", (at, price)))

    def correct_price(self, wrong: float, right: float) -> None:
        with self._lock:
            self._write(lambda: self._insert("UPDATE prices SET price = ? WHERE ABS(price - ?) < 0.00001",
                                             (right, wrong)))

    def prune(self, now: float, keep_days: int) -> None:
        def remove() -> None:
            with self._db:
                for table in ("samples", "totals"):
                    self._db.execute(f"DELETE FROM {table} WHERE minute < ?", (now - keep_days * 86400,))
                self._db.execute("DELETE FROM filled WHERE end < ?", (now - 30 * 86400,))
                self._db.execute("DELETE FROM activity WHERE at < ?", (now - ACTIVITY_DAYS * 86400,))

        with self._lock:
            self._write(remove)

    # Reading ---------------------------------------------------------------
    def _rows(self, query: str, *values, strict: bool = False) -> list[tuple]:
        with self._lock:
            try:
                self._flush()
                rows = self._db.execute(query, values).fetchall()
                self.problem = ""
                return rows
            except sqlite3.Error as error:
                self._failed(error)
                if strict:
                    raise OSError("the history can't be read") from error
                return []

    def series(self, device: str, metric: str, start: float, end: float,
               points: int | None = None) -> list[tuple[int, float | None]]:
        """Averages in time order; None marks the start of a gap."""
        step = 60 if points is None else max(60, int((end - start) / points) // 60 * 60)
        rows = self._rows(
            "SELECT minute / ? * ? AS slot, SUM(total) / SUM(count) FROM samples "
            "WHERE device = ? AND metric = ? AND minute >= ? AND minute < ? GROUP BY slot ORDER BY slot",
            step, step, device, metric, start, end)
        result: list[tuple[int, float | None]] = []
        for at, value in rows:
            if result and at - result[-1][0] > max(GAP_AFTER, step * 2):
                result.append((result[-1][0] + step, None))
            result.append((at, value))
        return result

    def _uses(self, device: str, start: float, end: float) -> tuple[list[tuple[int, int, float]], bool]:
        """Energy used as (from, to, kWh), and whether it is an estimate."""
        totals = self._rows(
            "SELECT minute, kwh FROM totals WHERE device = ? AND minute <= ? AND minute >= "
            "COALESCE((SELECT MAX(minute) FROM totals WHERE device = ? AND minute < ?), ?) ORDER BY minute",
            device, end, device, start, start)
        if totals:
            # a lower total means the meter was reset, not that energy came back
            return [(a, b, max(0.0, after - before))
                    for (a, before), (b, after) in zip(totals, totals[1:]) if b > start], False
        power = self._rows("SELECT minute, total / count FROM samples WHERE device = ? AND metric = 'power' "
                           "AND minute >= ? AND minute < ? ORDER BY minute", device, start, end)
        return [(at, at + 60, watts / 60_000) for at, watts in power], True

    def energy(self, device: str, start: float, end: float) -> Energy | None:
        uses, estimated = self._uses(device, start, end)
        if not uses:
            return None
        gaps = [u for u in uses if u[1] - u[0] > GAP_AFTER]
        return Energy(sum(u[2] for u in uses), estimated, gaps)

    def daily(self, device: str, first: date, days: int, tz: tzinfo | None = None) -> list[tuple[date, Energy | None]]:
        dates = [first + timedelta(days=i) for i in range(days)]
        return [(d, self.energy(device, *day_bounds(d, tz))) for d in dates]

    def cost(self, device: str, start: float, end: float) -> float | None:
        """Each part of the energy at the price that applied then, or the first known price before that."""
        prices = self._rows("SELECT at, price FROM prices ORDER BY at")
        times = [at for at, _ in prices]
        if not prices:
            return None
        parts = [kwh * prices[max(0, bisect_right(times, to) - 1)][1]
                 for _, to, kwh in self._uses(device, start, end)[0]]
        return sum(parts) if parts else None

    def usage(self, device: str, start: float, end: float) -> Usage | None:
        energy = self.energy(device, start, end)
        if energy is None:
            return None
        first = self._rows("SELECT MIN(minute) FROM (SELECT minute FROM totals WHERE device = ? UNION ALL "
                           "SELECT minute FROM samples WHERE device = ? AND metric = 'power')", device, device)
        first = first[0][0] if first else None
        return Usage(energy.kwh, self.cost(device, start, end), energy.estimated,
                     first if first is not None and first > start + GAP_AFTER else None)

    def export_csv(self, path: Path, names: dict[str, str]) -> None:
        rows = self._rows("SELECT minute, device, metric, total / count FROM samples UNION ALL "
                          "SELECT minute, device, 'energy_total', kwh FROM totals ORDER BY 1, 2, 3", strict=True)
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["Time", "Device", "Reading", "Value"])
            for at, device, metric, value in rows:
                writer.writerow([datetime.fromtimestamp(at).isoformat(" ", "minutes"),
                                 names.get(device, device), metric, round(value, 4)])


class ActivityLog:
    """Every change the app sent or refused."""

    def __init__(self, history: History):
        self._history = history

    def add(self, change: Change, outcome: str, detail: str = "", at: float | None = None) -> None:
        h = self._history
        with h._lock:
            h._write(lambda: h._insert(
                "INSERT INTO activity (at, device, label, source, outcome, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (time.time() if at is None else at, change.device_id, change.label, change.source, outcome, detail)))

    def entries(self, limit: int = 500) -> list[Entry]:
        return [Entry(*row) for row in self._history._rows(
            "SELECT at, device, label, source, outcome, detail FROM activity ORDER BY at DESC, id DESC LIMIT ?", limit)]
