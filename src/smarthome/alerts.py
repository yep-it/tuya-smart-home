"""Notifications. They only tell; they never change a device."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, time

POWER_FOR = 60.0
OFFLINE_FOR = 30.0
TRIAL_REMINDER = 3 * 86400  # Tuya keeps readings for 7 days, so there is time to renew without a gap
LONG_GAP = 120.0  # between two checks: the PC was asleep


@dataclass(frozen=True)
class Alert:
    key: str
    title: str
    text: str
    urgent: bool = False


def in_quiet_hours(start: str, end: str, now: datetime) -> bool:
    try:
        a, b = time.fromisoformat(start), time.fromisoformat(end)
    except ValueError:
        return False
    return a <= now.time() < b if a <= b else now.time() >= a or now.time() < b


class Alerts:
    """Tells once per event, and again only after the event has ended."""

    def __init__(self, engine, tell: Callable[[str, str], None]):
        self._engine, self._tell = engine, tell
        self._lasted_for: dict[str, float] = {}
        self._checked: float | None = None
        self._passed = 0.0
        self._slept = False
        self._told: set[str] = set()

    def check(self, now: float) -> None:
        self._passed = 0.0 if self._checked is None else now - self._checked
        self._slept = not 0 <= self._passed <= LONG_GAP
        self._checked = now
        active = {a.key: a for a in self._active(now)}
        self._told &= set(active)
        settings = self._engine.settings
        quiet = in_quiet_hours(settings.quiet_from, settings.quiet_to, datetime.fromtimestamp(now))
        for key, alert in active.items():
            if key in self._told or not settings.notifications or (quiet and not alert.urgent):
                continue
            self._told.add(key)
            if key == "trial":
                settings.trial_told = now
                self._engine.save_settings()
            self._tell(alert.title, alert.text)

    def _lasted(self, key: str, active: bool, paused: bool = False, keep_after_sleep: bool = False) -> float:
        """How long something was seen to be true, or -1 if it is not. Time asleep does not count."""
        if not active or (self._slept and not keep_after_sleep):
            self._lasted_for.pop(key, None)
        if not active:
            return -1
        if key not in self._lasted_for:
            self._lasted_for[key] = 0.0
        elif not paused and not self._slept:
            self._lasted_for[key] += self._passed
        return self._lasted_for[key]

    def _active(self, now: float) -> Iterator[Alert]:
        engine, settings = self._engine, self._engine.settings
        if engine.trial_expired and abs(now - settings.trial_told) >= TRIAL_REMINDER:
            yield Alert("trial", "Your free Tuya trial has expired",
                        "Hours when the PC is off are missing from the graphs until you renew it at iot.tuya.com "
                        "(Extend trial period). Renew within 7 days and nothing is lost.")
        for device in engine.device_ids():
            view, name, kind = engine.view(device), engine.name(device), engine.view(device).profile.kind
            if kind == "heater":
                on = self._lasted(f"heater {device}", view.value("1") is True, paused=not view.online,
                                  keep_after_sleep=True)
                hours = settings.heater_remind_hours
                if hours and on >= hours * 3600:
                    yield Alert(f"heater {device}", f"{name} is still on",
                                f"It has been on for {hours} hours or more.")
            if kind == "meter":
                watts = view.reading("power") if view.online else None
                limit = settings.power_alert_w
                high = self._lasted(f"power {device}", bool(limit) and watts is not None and watts > limit)
                if high >= POWER_FOR:
                    yield Alert(f"power {device}", "High power use", f"{name} shows more than {limit:,} W.")
                if title := self.meter_alarm(device):
                    yield Alert(f"alarm {title}", title, "Check the meter and what is connected to it.", urgent=True)
            off = self._lasted(f"offline {device}", view.last_seen is not None and not view.online)
            if off >= OFFLINE_FOR and settings.device(device).notify_offline:
                yield Alert(f"offline {device}", f"{name} is offline", "The app can't reach it right now.")

    def meter_alarm(self, device: str) -> str | None:
        view = self._engine.view(device)
        value = view.value("132")
        if value in (None, "off") or not view.online:
            return None
        return f"{self._engine.name(device)} alarm: {view.text('132')}"
