"""Stand-ins for the clock and for a device on the network."""

from smarthome.link import LinkError


class Clock:
    def __init__(self):
        self.wall_time, self.mono_time = 1_800_000_000.0, 500.0

    def wall(self):
        return self.wall_time

    def mono(self):
        return self.mono_time

    def pass_time(self, seconds):
        self.wall_time += seconds
        self.mono_time += seconds


class FakeTransport:
    """A simulated device. `calls` lists everything the app did to it."""

    def __init__(self, clock, state):
        self.clock, self.state = clock, dict(state)
        self.online = True
        self.applies_writes = True
        self.fail_send = False
        self.connected = False
        self.version = 3.5
        self.calls, self.reads, self.inbox = [], [], []

    def open(self, ip):
        self.calls.append("open")
        if not self.online:
            return None
        self.connected = True
        self.reads.append(self.clock.mono())
        return dict(self.state)

    def query(self):
        self.calls.append("query")
        self.reads.append(self.clock.mono())
        if self.online:
            self.inbox.append(dict(self.state))

    def receive(self):
        if self.inbox:
            return self.inbox.pop(0)
        self.clock.pass_time(0.5)
        return None

    def send(self, dps):
        self.calls.append(("send", dict(dps)))
        if self.fail_send:
            raise LinkError("The connection was lost.")
        if self.applies_writes:
            self.state.update(dps)
            self.inbox.append(dict(dps))

    def close(self):
        if self.connected:
            self.calls.append("close")
        self.connected = False

    @property
    def sent(self):
        return [c[1] for c in self.calls if isinstance(c, tuple)]

    def push(self, dps):
        """The device reports something by itself, as after a press of its own button."""
        self.state.update(dps)
        self.inbox.append(dict(dps))


class FakeLink:
    """Records changes that pass the gate, and lets a test play the device."""

    def __init__(self, info, profile, gate, emit):
        self.info, self.gate, self.emit = info, gate, emit
        self.sent, self.contact, self.started, self.online = [], True, False, False

    def start(self):
        self.started = True

    def signal_stop(self):
        self.started = False

    def stop(self, wait=0):
        self.started = False

    def set_contact(self, contact):
        self.contact = contact

    def write(self, permit):
        self.permit = permit
        self.passed = self.gate.use(permit, self.sent.append)

    # what the device does
    def connect(self, clock, **dps):
        from smarthome.link import OnlineEvent
        self.online = True
        self.emit(OnlineEvent(self.info.id, True, clock.wall()))
        self.report(**dps)

    def drop(self, clock):
        from smarthome.link import OnlineEvent
        self.online = False
        self.emit(OnlineEvent(self.info.id, False, clock.wall()))

    def report(self, **dps):
        from smarthome.link import StateEvent
        self.emit(StateEvent(self.info.id, {k.lstrip("d"): v for k, v in dps.items()}))

    def result(self, outcome):
        from smarthome.link import ResultEvent
        self.emit(ResultEvent(self.info.id, self.permit.change, outcome))


PRODUCTS = {"heater": "bhxql1zu67rovuxk", "plug": "hlfmbtcfrcqvnqja", "lamp": "whvvki6tzekj8sai",
            "meter": "y1kgvuhjplpctr1o", "sw": "ltrjag5xk2sbitkl"}
NAMES = {"heater": "Heater", "plug": "Smart Plug", "lamp": "Bedroom Light", "meter": "Energy meter",
         "sw": "Light switcher"}


def device_infos(ids=PRODUCTS):
    from smarthome.keys import DeviceInfo
    return [DeviceInfo(d, NAMES.get(d, d), "k" * 16, "aa:bb:cc:00:00:01", PRODUCTS.get(d, "unknown-model"))
            for d in ids]


def make_engine(folder, clock=None, levels=None, ids=PRODUCTS, powers=()):
    """An engine with fake devices, set up as if first run had been finished."""
    from smarthome.engine import Engine
    from smarthome.store import Level, Protection, Store
    clock = clock or Clock()
    store = Store(folder)
    if not store.setup_done:
        base = {"lamp": Level.LOCKED, "meter": Level.ASK}
        store.save_protection({d: Protection((levels or {}).get(d, base.get(d, Level.NORMAL)),
                                             powers=set(dict(powers).get(d, ()))) for d in ids})
        store.finish_setup()
    engine = Engine(store, device_infos(ids), FakeLink, wall=clock.wall, mono=clock.mono)
    engine.clock = clock
    return engine
