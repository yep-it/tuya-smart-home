import logging
import sys

import pytest
import tinytuya

from fakes import Clock, FakeTransport
from smarthome.gate import Change, Gate
from smarthome.link import DeviceLink, LinkError, OnlineEvent, ResultEvent, StateEvent, TinyTuyaTransport
from smarthome.profiles import profile_for
from smarthome.store import AppSettings, Level, Protection

HEATER, LIGHT = "bhxql1zu67rovuxk", "whvvki6tzekj8sai"
KEY = "0123456789abcdef"


class Rig:
    def __init__(self, product=HEATER, level=Level.NORMAL, state=None):
        self.clock = Clock()
        self.transport = FakeTransport(self.clock, state or {"1": True, "2": 21, "3": 20, "19": "cancel"})
        self.events = []
        profile = profile_for(product)
        self.gate = Gate({"d": profile}, {"d": Protection(level, powers=set())}, AppSettings(),
                         save=lambda p: None, state=lambda d: self.link.state, names=str,
                         wall=self.clock.wall, mono=self.clock.mono)
        self.link = DeviceLink("d", profile, self.transport, self.gate, locate=lambda open_: open_("ip") and "ip",
                               emit=self.events.append, wall=self.clock.wall, mono=self.clock.mono)

    def run(self, seconds):
        end = self.clock.mono() + seconds
        while self.clock.mono() < end:
            self.link.step()
            if not self.transport.connected:
                self.clock.pass_time(0.5)

    def write(self, dps):
        self.link.write(self.gate.request(Change("d", dps, "window", "x")).permit)

    def outcomes(self):
        return [e.outcome for e in self.events if isinstance(e, ResultEvent)]


def test_connects_and_reports_state():
    rig = Rig()
    rig.link.step()
    assert OnlineEvent("d", True, rig.clock.wall()) in rig.events
    assert rig.link.state["2"] == 21


def test_change_is_confirmed_by_the_device():
    rig = Rig()
    rig.run(1)
    rig.write({"2": 23})
    assert rig.outcomes() == []
    rig.run(1)
    assert rig.transport.sent == [{"2": 23}]
    assert rig.outcomes() == ["confirmed"]


def test_change_to_an_offline_device_is_never_sent():
    rig = Rig()
    rig.transport.online = False
    rig.run(1)
    rig.write({"2": 23})
    assert rig.outcomes() == ["offline"]
    rig.transport.online = True
    rig.run(120)
    assert rig.link.online
    assert rig.transport.sent == []


def test_failed_send_is_not_repeated():
    rig = Rig()
    rig.run(1)
    rig.transport.fail_send = True
    rig.write({"2": 23})
    rig.run(120)
    assert rig.transport.sent == [{"2": 23}]
    assert rig.outcomes() == ["unknown"]


def test_unconfirmed_change_becomes_unknown_then_reads_again():
    rig = Rig()
    rig.run(1)
    rig.transport.applies_writes = False
    rig.write({"2": 23})
    rig.run(4)
    assert rig.outcomes() == []
    rig.run(2)
    assert rig.outcomes() == ["unknown"]
    unknown = next(i for i, e in enumerate(rig.events) if isinstance(e, ResultEvent))
    rig.run(6)
    assert any(isinstance(e, StateEvent) and e.dps.get("2") == 21 for e in rig.events[unknown:])
    assert rig.transport.sent == [{"2": 23}]


def test_old_report_does_not_confirm_a_change():
    rig = Rig()
    rig.run(1)
    rig.transport.applies_writes = False
    rig.write({"2": 23})
    rig.link.step()
    rig.transport.inbox.append({"2": 21})
    rig.run(1)
    assert rig.outcomes() == []


def test_running_countdown_confirms_with_less_time_left():
    rig = Rig(LIGHT, state={"20": True, "26": 0})
    rig.run(1)
    rig.transport.applies_writes = False
    rig.write({"26": 60})
    rig.link.step()
    rig.transport.inbox.append({"26": 59})
    rig.run(1)
    assert rig.outcomes() == ["confirmed"]


def test_locking_while_a_change_waits():
    rig = Rig()
    rig.run(1)
    rig.write({"2": 23})
    rig.gate.lock("d")
    rig.run(5)
    assert rig.transport.sent == []
    assert rig.outcomes() == ["refused"]


def test_quick_clicks_keep_only_the_newest_and_never_arrive_late():
    rig = Rig()
    rig.run(1)
    rig.transport.applies_writes = False
    for value in (22, 23, 24, 25):
        rig.write({"2": value})
        rig.link.step()
    start = rig.clock.mono()
    rig.run(20)
    assert rig.transport.sent == [{"2": 22}]
    assert sorted(rig.outcomes()) == ["dropped", "dropped", "dropped", "unknown"]


def test_next_change_goes_out_when_the_device_answers_quickly():
    rig = Rig()
    rig.run(1)
    rig.write({"2": 22})
    rig.link.step()
    rig.write({"1": False})
    rig.run(1.5)
    assert rig.transport.sent == [{"2": 22}, {"1": False}]


def test_losing_the_connection_drops_a_waiting_change():
    rig = Rig()
    rig.run(1)
    rig.transport.applies_writes = False
    rig.write({"2": 22})
    rig.link.step()
    rig.write({"2": 23})
    real_receive = rig.transport.receive

    def broken():
        rig.transport.receive = real_receive
        raise LinkError("reset")

    rig.transport.receive = broken
    rig.run(60)
    assert rig.link.online
    assert rig.transport.sent == [{"2": 22}]
    assert rig.outcomes() == ["unknown", "dropped"]


def test_older_countdown_does_not_confirm_a_new_one():
    rig = Rig(LIGHT, state={"20": True, "26": 40})
    rig.run(1)
    rig.transport.applies_writes = False
    rig.write({"26": 600})
    rig.link.step()
    rig.transport.inbox.append({"26": 39})
    rig.run(1)
    assert rig.outcomes() == []


def test_failing_listener_does_not_stop_the_link():
    rig = Rig()

    def broken(event):
        raise RuntimeError("window is gone")

    rig.link._emit = broken
    rig.run(8)
    rig.transport.online = False
    rig.run(30)
    assert rig.link.online is False


def test_change_waiting_during_sleep_is_dropped():
    rig = Rig()
    rig.run(1)
    rig.write({"2": 23})
    rig.clock.wall_time += 3600
    rig.run(10)
    assert rig.transport.sent == []
    assert rig.outcomes() == ["dropped"]


def test_locked_device_for_an_hour_only_gets_reads():
    rig = Rig(LIGHT, Level.LOCKED, {"20": True})
    for minute in range(60):
        rig.transport.online = minute % 7 != 3
        if minute % 11 == 5:
            rig.clock.pass_time(300)
        rig.run(60)
    assert set(rig.transport.calls) == {"open", "query", "close"}


def test_reads_are_five_seconds_apart_and_reconnects_slow_down():
    rig = Rig()
    rig.run(60)
    gaps = [b - a for a, b in zip(rig.transport.reads, rig.transport.reads[1:])]
    assert min(gaps) >= 5
    rig.transport.online = False
    rig.run(30)
    rig.transport.calls.clear()
    rig.run(600)
    assert 9 <= rig.transport.calls.count("open") <= 14


def test_silent_device_goes_offline_with_last_seen():
    rig = Rig()
    rig.run(6)
    rig.transport.online = False
    rig.run(30)
    event = [e for e in rig.events if isinstance(e, OnlineEvent)][-1]
    assert event.online is False
    assert rig.clock.wall() - 45 < event.last_seen < rig.clock.wall()


def test_partial_report_keeps_other_values():
    rig = Rig()
    rig.run(1)
    rig.transport.push({"3": 21})
    rig.run(1)
    assert rig.link.state == {"1": True, "2": 21, "3": 21, "19": "cancel"}


def test_do_not_contact_closes_and_stays_quiet():
    rig = Rig()
    rig.run(1)
    rig.link.set_contact(False)
    rig.run(1)
    rig.transport.calls.clear()
    rig.run(300)
    assert rig.transport.calls == []
    assert rig.link.online is False


# The real transport, with a fake socket -------------------------------------
class FakeSocket:
    def __init__(self, fail=False):
        self.fail, self.sent, self.closed = fail, [], False

    def sendall(self, data):
        self.sent.append(data)
        if self.fail:
            raise ConnectionResetError

    def settimeout(self, t):
        pass

    def close(self):
        self.closed = True


def transport_with(sock):
    t = TinyTuyaTransport("id-1", KEY, version=3.3)
    t._device = t._make_device("192.0.2.1", 3.3)
    t._device.socket = sock
    return t


def test_tinytuya_is_set_up_to_send_once_and_not_guess():
    d = TinyTuyaTransport("id-1", KEY)._make_device("192.0.2.1", 3.5)
    assert d.sendRetryLimit == 0
    assert d.disabledetect is True
    assert d.max_simultaneous_dps == 0


@pytest.mark.parametrize("fail", [False, True])
def test_real_transport_sends_exactly_once(fail):
    sock = FakeSocket(fail)
    t = transport_with(sock)
    if fail:
        with pytest.raises(LinkError):
            t.send({"2": 23})
    else:
        t.send({"2": 23})
    assert len(sock.sent) == 1


def test_real_transport_does_not_connect_in_order_to_send(connections):
    t = transport_with(None)
    with pytest.raises(LinkError):
        t.send({"2": 23})
    assert connections == []


def test_no_address_means_no_search_by_tinytuya(monkeypatch):
    def search(*a, **k):
        raise AssertionError("TinyTuya started its own search")

    monkeypatch.setattr(sys.modules["tinytuya.core.XenonDevice"], "find_device", search)
    t = TinyTuyaTransport("id-1", KEY)
    monkeypatch.setattr(t, "_make_device", search)
    assert t.open("") is None


def test_tinytuya_cannot_log():
    for name in ("tinytuya", "tinytuya.core.XenonDevice", "tinytuya.core.Device"):
        assert not logging.getLogger(name).isEnabledFor(logging.CRITICAL)


def test_errors_and_logs_never_contain_the_key(caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    t = TinyTuyaTransport("id-1", KEY)

    def broken(self, *a, **k):
        raise RuntimeError(f"bad key {KEY} in {self!r}")

    monkeypatch.setattr(tinytuya.Device, "status", broken)
    assert t.open("192.0.2.1") is None
    sock = FakeSocket(fail=True)
    with pytest.raises(LinkError) as error:
        transport_with(sock).send({"2": 23})
    assert KEY not in caplog.text + str(error.value) + repr(t)
