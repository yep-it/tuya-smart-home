"""What really goes over the wire, checked against a pretend device on this PC."""

import time

import pytest

from smarthome.gate import Change, Gate
from smarthome.link import DeviceLink, LinkError, ResultEvent
from smarthome.profiles import profile_for
from smarthome.store import AppSettings, Level, Protection
from tuya_device import LocalTransport, PretendDevice

pytestmark = pytest.mark.loopback
VERSIONS = [3.3, 3.4, 3.5]
READS = {"connect", "key start", "key finish", "status"}


@pytest.fixture(params=VERSIONS)
def device(request):
    d = PretendDevice(request.param, {"20": True, "22": 500})
    yield d
    d.close()


def wait_for(condition, seconds=3):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.02)
    assert condition()


def test_connecting_and_reading_send_no_change(device):
    t = LocalTransport(device)
    assert t.open("127.0.0.1") == {"20": True, "22": 500}
    assert t.version == device.version
    t.query()
    assert t.receive() == {"20": True, "22": 500}
    t.close()
    assert set(device.frames) <= READS and device.changes == []


def test_one_change_is_one_frame(device):
    t = LocalTransport(device, version=device.version)
    t.open("127.0.0.1")
    t.send({"20": False, "22": 300})
    wait_for(lambda: device.changes)
    assert t.receive() == {"20": False, "22": 300}
    assert device.changes == [{"20": False, "22": 300}] and device.frames.count("CONTROL") == 1
    t.close()


def test_wrong_key_is_rejected(device):
    assert LocalTransport(device, key="wrongwrongwrong!", version=device.version).open("127.0.0.1") is None
    assert device.changes == []


def test_lost_connection_is_noticed_and_not_reopened(device):
    t = LocalTransport(device, version=device.version)
    t.open("127.0.0.1")
    connects = device.frames.count("connect")
    device.reset_connection()
    with pytest.raises(LinkError):
        for _ in range(5):
            t.receive()
    with pytest.raises(LinkError):
        t.send({"20": False})
    time.sleep(0.1)
    assert device.frames.count("connect") == connects and device.changes == []


@pytest.mark.parametrize("level, changes", [(Level.LOCKED, []), (Level.NORMAL, [{"20": False}])])
def test_whole_link_with_lock(device, level, changes):
    events = []
    gate = Gate({"d": profile_for("whvvki6tzekj8sai")}, {"d": Protection(level, powers=set())}, AppSettings(),
                save=lambda p: None, state=lambda d: link.state, names=str)
    link = DeviceLink("d", profile_for("whvvki6tzekj8sai"), LocalTransport(device, version=device.version), gate,
                      locate=lambda open_: open_("127.0.0.1") and "127.0.0.1", emit=events.append)
    link.start()
    wait_for(lambda: link.online)
    decision = gate.request(Change("d", {"20": False}, "window", "Turn off"))
    if level is Level.NORMAL:
        link.write(decision.permit)
        wait_for(lambda: any(isinstance(e, ResultEvent) and e.outcome == "confirmed" for e in events))
        assert link.state["20"] is False
    link.stop()
    assert device.changes == changes
