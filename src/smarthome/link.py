"""Talking to one device over the home network. Nothing else in the app does this."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import tinytuya

from .gate import Change, Gate, Permit
from .profiles import Profile

log = logging.getLogger(__name__)
# TinyTuya's debug messages can contain device keys.
logging.getLogger("tinytuya").setLevel(logging.CRITICAL + 1)
logging.getLogger("tinytuya").propagate = False

READ_EVERY = 5.0
SILENT_AFTER = 12.0
CONFIRM_WITHIN = 5.0
DROP_WAITING_AFTER = 2.0
FIRST_RETRY, LAST_RETRY = 5.0, 60.0
VERSIONS = (3.5, 3.4, 3.3)  # 3.1 is left out: it does not prove that the key belongs to the device


class LinkError(Exception):
    """The connection failed. The message never contains device details."""


@dataclass(frozen=True)
class StateEvent:
    device: str
    dps: dict


@dataclass(frozen=True)
class OnlineEvent:
    device: str
    online: bool
    last_seen: float | None


@dataclass(frozen=True)
class ResultEvent:
    device: str
    change: Change
    outcome: str  # confirmed, unknown, refused, offline, dropped


class TinyTuyaTransport:
    def __init__(self, device_id: str, key: str, version: float = 0.0):
        self._id, self._key = device_id, key
        self.version = version
        self._device = None

    def __repr__(self) -> str:
        return "TinyTuyaTransport()"

    def _make_device(self, ip: str, version: float):
        device = tinytuya.Device(
            self._id, ip, self._key, version=version, persist=True, connection_timeout=2,
            connection_retry_limit=1, send_retry_limit=0)  # by default it re-sends up to 5 times
        # Without this, a status read can turn into a control-type command.
        device.disabledetect = True
        return device

    def open(self, ip: str) -> dict | None:
        """Connect and read the state. Works only if the address belongs to this device's key."""
        self.close()
        if not ip:
            return None  # TinyTuya would start its own search, which listens on the network
        versions = sorted(VERSIONS, key=lambda v: v != self.version)
        for version in versions:
            device = self._make_device(ip, version)
            try:
                reply = device.status()
            except Exception:
                log.info("connecting failed")
                reply = None
            if isinstance(reply, dict) and reply.get("dps"):
                device.set_socketTimeout(0.5)
                device.set_socketRetryLimit(0)  # otherwise TinyTuya reconnects by itself while reading
                self._device, self.version = device, version
                return dict(reply["dps"])
            device.close()
        return None

    def query(self) -> None:
        self._call(lambda d: d.status(nowait=True))

    def receive(self) -> dict | None:
        reply = self._call(lambda d: d.receive())
        return dict(reply["dps"]) if isinstance(reply, dict) and reply.get("dps") else None

    def send(self, dps: dict) -> None:
        """Send a change once, without waiting for the answer."""
        self._call(lambda d: d.set_multiple_values(dps, nowait=True))

    def _call(self, action: Callable):
        # Never let TinyTuya connect in order to send; only `open` connects.
        if self._device is None or self._device.socket is None:
            raise LinkError("The connection was lost.")
        try:
            reply = action(self._device)
        except Exception:
            raise LinkError("The connection was lost.") from None
        if isinstance(reply, dict) and "Err" in reply:
            raise LinkError("The device did not answer correctly.")
        return reply

    def close(self) -> None:
        if self._device is not None:
            self._device.close()
            self._device = None


class DeviceLink:
    """Keeps one connection to one device, reads its state and sends permitted changes."""

    def __init__(self, device: str, profile: Profile, transport, gate: Gate,
                 locate: Callable[[Callable[[str], dict | None]], str | None],
                 emit: Callable[[object], None], wall=time.time, mono=time.monotonic):
        self.device, self._profile = device, profile
        self._transport, self._gate = transport, gate
        self._locate, self._emit = locate, emit
        self._wall, self._mono = wall, mono
        self.state: dict = {}
        self.online = False
        self.last_seen: float | None = None
        self._contact = True
        self._waiting: tuple[Permit, float, float] | None = None
        self._waiting_lock = threading.Lock()
        self._pending: tuple[Change, dict, float] | None = None
        self._next_try = 0.0
        self._retry = FIRST_RETRY
        self._last_read = self._last_data = 0.0
        self._first_state: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # Called from the interface ----------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"link-{self.device[:6]}", daemon=True)
        self._thread.start()

    def signal_stop(self) -> None:
        self._stop.set()

    def stop(self, wait: float = 3.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(wait)

    def set_contact(self, contact: bool) -> None:
        self._contact = contact
        self._next_try = 0.0

    def write(self, permit: Permit) -> None:
        """Send a change as soon as possible. Only the newest one waits, and only briefly."""
        with self._waiting_lock:
            replaced = self._waiting
            if self.online:
                self._waiting = (permit, self._wall(), self._mono())
        if not self.online:
            self._result(permit.change, "offline")
        elif replaced:
            self._result(replaced[0].change, "dropped")

    # The worker -------------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
            except Exception as error:
                log.error("link stopped working: %s", type(error).__name__)
                self._lost()
            if not self.online:
                self._stop.wait(0.5)
        self._lost()

    def step(self) -> None:
        if not self._contact:
            if self.online:
                self._lost()
            return
        if not self.online:
            if self._mono() >= self._next_try:
                self._connect()
            return
        try:
            self._send_waiting()
            if self._mono() - self._last_read >= READ_EVERY:
                self._last_read = self._mono()
                self._transport.query()
            self._take(self._transport.receive())
        except LinkError:
            self._lost()
            return
        if self._pending and self._mono() >= self._pending[2]:
            change, self._pending = self._pending[0], None
            self._result(change, "unknown")
        if self._mono() - self._last_data >= SILENT_AFTER:
            self._lost()

    def _connect(self) -> None:
        self._first_state = None

        def try_open(ip: str) -> dict | None:
            self._first_state = self._transport.open(ip)
            return self._first_state

        self._locate(try_open)
        if self._first_state is None:
            self._next_try = self._mono() + self._retry
            self._retry = min(self._retry * 2, LAST_RETRY)
            if self.last_seen is None:
                self._tell(OnlineEvent(self.device, False, None))
            return
        self._retry = FIRST_RETRY
        self._last_read = self._mono()
        self.online = True
        self._tell(OnlineEvent(self.device, True, self._wall()))
        self._take(self._first_state)

    def _take(self, dps: dict | None) -> None:
        if not dps:
            return
        self._last_data, self.last_seen = self._mono(), self._wall()
        self.state = {**self.state, **dps}
        self._tell(StateEvent(self.device, dict(dps)))
        if self._pending:
            change, missing, _ = self._pending
            for dp, value in dps.items():
                if dp in missing and self._matches(dp, missing[dp], value):
                    del missing[dp]
            if not missing:
                self._pending = None
                self._result(change, "confirmed")

    def _matches(self, dp: str, wanted: object, reported: object) -> bool:
        if dp == self._profile.countdown_dp and isinstance(wanted, int) and isinstance(reported, int) and wanted:
            return max(0, wanted - 10) < reported <= wanted
        return wanted == reported and type(wanted) is type(reported)

    def _send_waiting(self) -> None:
        if self._pending:
            return
        with self._waiting_lock:
            if not self._waiting:
                return
            (permit, wall, mono), self._waiting = self._waiting, None
        if max(self._wall() - wall, self._mono() - mono) > DROP_WAITING_AFTER:
            self._result(permit.change, "dropped")
            return
        try:
            if not self._gate.use(permit, self._transport.send):
                self._result(permit.change, "refused")
                return
        except LinkError:
            self._result(permit.change, "unknown")
            raise
        self._pending = (permit.change, dict(permit.change.dps), self._mono() + CONFIRM_WITHIN)

    def _lost(self) -> None:
        """Close the connection. Waiting changes are dropped, never sent later."""
        self._transport.close()
        with self._waiting_lock:
            was_online, self.online = self.online, False
            dropped, self._waiting = self._waiting, None
        if self._pending:
            change, self._pending = self._pending[0], None
            self._result(change, "unknown")
        if dropped:
            self._result(dropped[0].change, "dropped")
        self._next_try = self._mono() + FIRST_RETRY
        if was_online:
            self._tell(OnlineEvent(self.device, False, self.last_seen))

    def _result(self, change: Change, outcome: str) -> None:
        self._tell(ResultEvent(self.device, change, outcome))

    def _tell(self, event: object) -> None:
        try:
            self._emit(event)
        except Exception as error:
            log.error("a listener failed: %s", type(error).__name__)
