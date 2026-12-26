"""Joins the parts: what each device reports, what the person asks for, history and alerts."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date
from functools import partial

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from .alerts import Alerts
from .gate import Allow, Ask, Change, Gate, Refuse, Token
from .history import ActivityLog, History, Usage, day_bounds
from .keys import DeviceInfo
from .link import OnlineEvent, ResultEvent, StateEvent
from .profiles import Profile, decode_colour, encode_colour, format_value, profile_for, to_display
from .store import Store

LOOK_VALUES = {"white": ("22", "23"), "colour": ("24",), "scene": ("25",)}
RESULT_TEXT = {
    "unknown": "{name} did not confirm the change. Checking what it did…",
    "dropped": "{name} did not answer in time, so the last change was not sent.",
    "offline": "{name} is offline, so nothing was sent.",
    "refused": "The protection changed in the meantime, so nothing was sent to {name}.",
}


class DeviceView:
    """What is known about one device. Values are only ever what the device itself reported."""

    def __init__(self, info: DeviceInfo, profile: Profile):
        self.info, self.profile = info, profile
        self.state: dict = {}
        self.online = False
        self.last_seen: float | None = None
        self._working: dict[str, int] = {}
        self._unknown: set[str] = set()

    def value(self, dp: str) -> object:
        return self.state.get(dp)

    def text(self, dp: str) -> str:
        return format_value(self.profile.dp(dp), self.state.get(dp))

    def reading(self, metric: str) -> float | None:
        dp = self.metric_dp(metric)
        raw = self.state.get(dp) if dp else None
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        return float(to_display(self.profile.dp(dp), raw))

    def metric_dp(self, metric: str) -> str | None:
        dp = self.profile.metrics.get(metric)
        return dp if dp in self.state else self.profile.fallback.get(dp, dp)

    @property
    def waiting(self) -> bool:
        return any(self._working.values())

    @property
    def unconfirmed(self) -> bool:
        return bool(self._unknown)

    def is_working(self, dp: str) -> bool:
        return self._working.get(dp, 0) > 0

    def is_unknown(self, dp: str) -> bool:
        return dp in self._unknown

    @property
    def is_on(self) -> bool | None:
        value = self.state.get(self.profile.power_dp)
        return value if isinstance(value, bool) else None


class Engine(QObject):
    changed = Signal(str)  # device id
    devices_changed = Signal()
    settings_changed = Signal()
    history_changed = Signal()  # readings were added for the past
    message = Signal(str)  # short text for the person
    alert = Signal(str, str)  # title, text
    _event = Signal(object, object)  # which link, what happened

    def __init__(self, store: Store, devices: list[DeviceInfo], make_link: Callable,
                 wall=time.time, mono=time.monotonic):
        super().__init__()
        self.store, self.settings = store, store.settings
        self._make_link, self._wall = make_link, wall
        self._views: dict[str, DeviceView] = {}
        self.links: dict[str, object] = {}
        self._link_ids: dict[str, object] = {}
        self._outstanding: list[Change] = []
        self._usage: dict[str, tuple[float, tuple]] = {}
        self.trial_expired = False  # set by the history from Tuya
        self.unsupported: list[DeviceInfo] = []
        self.history = History(store.folder / "history.db")
        self.activity = ActivityLog(self.history)
        supported = [d for d in devices if d.supported]
        self.gate = Gate({d.id: profile_for(d.product_id) for d in supported},
                         store.load_protection([d.id for d in supported]), self.settings,
                         save=store.save_protection, state=lambda d: self._views[d].state if d in self._views else {},
                         names=self.name, wall=wall, mono=mono)
        # links report from their own threads; queued signals bring that to the interface thread
        self._event.connect(self._on_event, Qt.ConnectionType.AutoConnection)
        self._started = False
        self.set_devices(devices)
        self.gate.listen(self.changed.emit)
        self._alerts = Alerts(self, self.alert.emit)
        self._timer = QTimer(self, interval=1000, timeout=self.tick)
        self._pruned = 0.0

    # Devices ---------------------------------------------------------------
    def set_devices(self, devices: list[DeviceInfo]) -> None:
        """Take over a new device list. Known devices keep their settings and protection."""
        self.unsupported = [d for d in devices if not d.supported]
        supported = {d.id: d for d in devices if d.supported}
        for device in [d for d in self.links if self._views[d].info != supported.get(d)]:
            self.links.pop(device).stop()
            self._views.pop(device)
        for device, info in supported.items():
            if device in self.links:
                continue
            profile = profile_for(info.product_id)
            self._views[device] = DeviceView(info, profile)
            self.gate.add_device(device, profile)
            link_id = self._link_ids[device] = object()
            link = self._make_link(info, profile, self.gate, partial(self._event.emit, link_id))
            link.set_contact(self.settings.device(device).contact)
            self.links[device] = link
            if self._started:
                link.start()
        self.devices_changed.emit()

    def device_ids(self) -> list[str]:
        order = list(self._views)
        return sorted(order, key=lambda d: (self.settings.device(d).position, order.index(d)))

    def view(self, device: str) -> DeviceView:
        return self._views[device]

    def name(self, device: str) -> str:
        view = self._views.get(device)
        return self.settings.device(device).name or (view.info.name if view else device)

    def of_kind(self, kind: str) -> DeviceView | None:
        return next((v for v in map(self.view, self.device_ids()) if v.profile.kind == kind), None)

    def start(self) -> None:
        self._started = True
        for link in self.links.values():
            link.start()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self._started = False
        for link in self.links.values():
            link.signal_stop()
        end = time.monotonic() + 3
        for link in self.links.values():
            link.stop(max(0.0, end - time.monotonic()))
        for change in self._outstanding:  # sent, but the answer came too late to be seen
            self.activity.add(change, "unknown", at=self._wall())
        self._outstanding.clear()
        self.history.close()

    def save_settings(self) -> None:
        try:
            self.store.save_settings()
        except OSError as error:
            self.message.emit(f"The settings could not be saved: {error.strerror or error}")

    def usage(self, device: str) -> tuple[Usage | None, Usage | None]:
        """Energy and cost today and this month, worked out once a minute."""
        now = self._wall()
        at, result = self._usage.get(device, (None, (None, None)))
        if at is None or not 0 <= now - at < 60:
            today = date.fromtimestamp(now)
            starts = (day_bounds(today)[0], day_bounds(today.replace(day=1))[0])
            result = tuple(self.history.usage(device, start, now + 1) for start in starts)
            self._usage[device] = now, result
        return result

    def meter_price(self) -> float | None:
        meter = self.of_kind("meter")
        raw = meter.value("101") if meter else None
        return to_display(meter.profile.dp("101"), raw) if type(raw) is int and raw > 0 else None

    def use_meter_price(self) -> None:
        self.settings.price_source = "meter"
        if price := self.meter_price():
            self.set_price(price, "meter")
        else:
            self.save_settings()

    def set_price(self, price: float, source: str = "manual") -> None:
        self.settings.price, self.settings.price_source = price, source
        self.history.set_price(price, self._wall())
        self._usage.clear()
        self.save_settings()
        self.changed.emit("")

    def move(self, device: str, by: int) -> None:
        order = self.device_ids()
        old = order.index(device)
        new = max(0, min(len(order) - 1, old + by))
        order.insert(new, order.pop(old))
        for position, d in enumerate(order):
            self.settings.device(d).position = position
        self.save_settings()
        self.devices_changed.emit()

    def devices_with_history(self) -> list[tuple[str, Profile]]:
        return [(d, self._views[d].profile) for d in self.device_ids()
                if self._views[d].profile.logged and self.settings.device(d).contact]

    def history_filled(self) -> None:
        self._usage.clear()
        self.history_changed.emit()
        self.changed.emit("")

    def problems(self) -> str:
        """Lasting problems to show in the window."""
        parts = (self.store.warning, self.gate.save_error, self.history.problem)
        return "\n".join(p for p in parts if p)

    def addresses_to_skip(self) -> set[str]:
        """Addresses a search must not touch: devices already connected, or not to be contacted."""
        settings = self.settings
        return {settings.device(d).last_ip for d, view in list(self._views.items())
                if view.online or not settings.device(d).contact} - {""}

    def set_contact(self, device: str, contact: bool) -> None:
        self.settings.device(device).contact = contact
        self.save_settings()
        self.links[device].set_contact(contact)
        self.changed.emit(device)

    # Changing a device -----------------------------------------------------
    def request(self, device: str, dps: dict, source: str, label: str) -> Allow | Ask | Refuse:
        """Ask the gate. An `Ask` must be shown to the person and answered with confirm or cancel."""
        change = Change(device, dps, source, label)
        return self._handle(change, self.gate.request(change))

    def confirm(self, token: Token) -> Allow | Refuse:
        return self._handle(token.change, self.gate.confirm(token))

    def cancel(self, token: Token) -> None:
        self.gate.drop(token)

    def _handle(self, change: Change, decision):
        if isinstance(decision, Refuse):
            self._refused(change, decision.reason)
        elif isinstance(decision, Allow):
            view = self._views[change.device_id]
            for dp in change.dps:
                view._working[dp] = view._working.get(dp, 0) + 1
                view._unknown.discard(dp)
            self._outstanding.append(change)
            self.links[change.device_id].write(decision.permit)
            self.changed.emit(change.device_id)
        return decision

    def _refused(self, change: Change, reason: str) -> Refuse:
        self.activity.add(change, "refused", reason, at=self._wall())
        self.message.emit(reason)
        return Refuse(reason)

    # The light -------------------------------------------------------------
    def brightness(self, device: str) -> int | None:
        view = self._views[device]
        if view.value("21") == "colour":
            colour = decode_colour(view.value("24"))
            return colour and colour[2]
        value = view.value("22")
        return value if isinstance(value, int) else None

    def set_brightness(self, device: str, value: int, source: str):
        view = self._views[device]
        colour = decode_colour(view.value("24"))
        if view.value("21") == "colour" and colour:
            dps = {"24": encode_colour(colour[0], colour[1], value)}
        else:
            dps = {"22": value}
        return self.request(device, dps, source, f"Set brightness to {value // 10}%")

    def save_look(self, device: str, name: str) -> bool:
        view = self._views[device]
        mode = view.value("21")
        values = {dp: view.value(dp) for dp in LOOK_VALUES.get(mode, ())}
        if not values or None in values.values():
            return False
        self.settings.device(device).looks[name] = {"21": mode, **values}
        self.save_settings()
        self.changed.emit(device)
        return True

    def delete_look(self, device: str, name: str) -> None:
        self.settings.device(device).looks.pop(name, None)
        self.save_settings()
        self.changed.emit(device)

    def apply_look(self, device: str, name: str, source: str) -> Allow | Ask | Refuse:
        view, label = self._views[device], f"Apply look “{name}”"
        dps = self.settings.device(device).looks.get(name) or {}
        if view.is_on is not True or not view.online:
            return self._refused(Change(device, dps, source, label), f"Switch {self.name(device)} on first.")
        return self.request(device, dps, source, label)

    # What devices report ---------------------------------------------------
    @Slot(object, object)
    def _on_event(self, link_id: object, event: object) -> None:
        view = self._views.get(event.device)
        if view is None or self._link_ids[event.device] is not link_id:
            return  # from a link that was replaced
        if isinstance(event, StateEvent):
            view.state = {**view.state, **event.dps}
            view._unknown -= set(event.dps)
            view.last_seen = self._wall()
            self._remember(event.device, view, event.dps)
        elif isinstance(event, OnlineEvent):
            view.online, view.last_seen = event.online, event.last_seen or view.last_seen
            if event.online:
                self.save_settings()  # keeps the address that worked
        elif isinstance(event, ResultEvent):
            self._outstanding = [c for c in self._outstanding if c is not event.change]
            for dp in event.change.dps:
                view._working[dp] = max(0, view._working.get(dp, 0) - 1)
                if event.outcome == "unknown":
                    view._unknown.add(dp)
            self.activity.add(event.change, event.outcome, at=self._wall())
            if text := RESULT_TEXT.get(event.outcome):
                self.message.emit(text.format(name=self.name(event.device)))
        self.changed.emit(event.device)

    def _remember(self, device: str, view: DeviceView, dps: dict) -> None:
        for metric in view.profile.metrics:
            if view.metric_dp(metric) in dps and (value := view.reading(metric)) is not None:
                self.history.add(device, metric, value, self._wall())
        if "101" in dps and view.profile.kind == "meter" and (price := self.meter_price()):
            s = self.settings
            if not s.price_corrected:
                self.history.correct_price(price * 10, price)
                if s.price_source != "manual" and s.price is not None and abs(s.price - price * 10) < 0.00001:
                    s.price, s.price_source = price, "meter"
                s.price_corrected = True
                self._usage.clear()
                self.save_settings()
            if not s.price_source:
                s.price_source = "meter" if s.price in (None, price) else "manual"
            if s.price_source == "meter" and s.price != price:
                self.set_price(price, "meter")
        for dp, value in dps.items():
            if view.profile.dp(dp).learned and isinstance(value, str):
                seen = self.settings.device(device).seen.setdefault(dp, [])
                if value not in seen:
                    seen.append(value)
                    self.save_settings()

    # Every second ----------------------------------------------------------
    @Slot()
    def tick(self) -> None:
        self.gate.tick()
        now = self._wall()
        self._alerts.check(now)
        if abs(now - self._pruned) > 86400:
            self._pruned = now
            self.history.prune(now, self.settings.history_days)

    def active_alarm(self) -> str | None:
        """A meter alarm to show in the tray and window, whatever the notification settings."""
        return next((t for d in self.device_ids() if self.view(d).profile.kind == "meter"
                     and (t := self._alerts.meter_alarm(d))), None)
