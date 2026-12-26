import ipaddress
import threading

from smarthome import finder as finder_module
from smarthome.finder import Adapter, Finder, home_networks, probe

MAC, OTHER = "aa:aa:aa:aa:aa:01", "aa:aa:aa:aa:aa:02"


class FakeNetwork:
    def __init__(self, hosts, known=None):
        self.hosts = hosts  # ip -> mac of Tuya devices that are up
        self.known = dict(known or {})  # what Windows has in its address table
        self.probed = []

    def addresses(self):
        return dict(self.known)

    def networks(self):
        return [ipaddress.ip_network("192.168.0.0/24")]

    def probe(self, ips):
        self.probed.append(list(ips))
        up = [ip for ip in ips if ip in self.hosts]
        self.known.update({ip: self.hosts[ip] for ip in up})
        return up


def opener(network, mac=MAC):
    tried = []

    def try_open(ip):
        tried.append(ip)
        return {"1": True} if network.hosts.get(ip) == mac else None

    return try_open, tried


def test_last_address_is_tried_first():
    net = FakeNetwork({"192.168.0.11": MAC})
    try_open, tried = opener(net)
    assert Finder(net).locate(MAC, "192.168.0.11", try_open) == "192.168.0.11"
    assert tried == ["192.168.0.11"] and net.probed == []


def test_address_now_used_by_another_device_is_not_opened():
    net = FakeNetwork({"192.168.0.11": OTHER, "192.168.0.50": MAC}, {"192.168.0.11": OTHER})
    try_open, tried = opener(net)
    assert Finder(net).locate(MAC, "192.168.0.11", try_open) == "192.168.0.50"
    assert tried == ["192.168.0.50"]


def test_address_whose_key_does_not_work_is_rejected():
    net = FakeNetwork({"192.168.0.11": OTHER, "192.168.0.50": MAC})
    try_open, tried = opener(net)
    assert Finder(net).locate(MAC, "192.168.0.11", try_open) == "192.168.0.50"


def test_address_table_is_used_before_a_search():
    net = FakeNetwork({"192.168.0.50": MAC}, {"192.168.0.50": MAC})
    try_open, _ = opener(net)
    assert Finder(net).locate(MAC, "", try_open) == "192.168.0.50"
    assert net.probed == []


def test_not_found():
    net = FakeNetwork({})
    try_open, tried = opener(net)
    assert Finder(net).locate(MAC, "", try_open) is None
    assert tried == []


def test_searches_are_shared_between_devices():
    now = [100.0]
    net = FakeNetwork({})
    f = Finder(net, mono=lambda: now[0])
    for mac in (MAC, OTHER):
        f.locate(mac, "", opener(net)[0])
    assert len(net.probed) == 1
    now[0] += 61
    f.locate(MAC, "", opener(net)[0])
    assert len(net.probed) == 2


def test_only_the_home_network_is_searched():
    adapters = [
        Adapter("192.168.0.100", 24, "192.168.0.1", 71),
        Adapter("172.31.128.1", 20, "0.0.0.0", 6),  # Hyper-V: no gateway
        Adapter("169.254.38.77", 16, "0.0.0.0", 6),
        Adapter("10.8.0.2", 24, "10.8.0.1", 131),  # VPN tunnel
        Adapter("8.8.4.4", 24, "8.8.4.1", 6),  # not a private network
    ]
    assert home_networks(adapters) == [ipaddress.ip_network("192.168.0.0/24")]


def test_large_networks_are_cut_down():
    assert home_networks([Adapter("10.1.2.3", 8, "10.0.0.1", 6)]) == [ipaddress.ip_network("10.1.2.0/24")]


def test_probe_checks_at_most_50_at_once(monkeypatch):
    running, peak, lock = [0], [0], threading.Lock()
    gate = threading.Event()

    def fake_check(ip):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        gate.wait(0.01)
        with lock:
            running[0] -= 1
        return ip.endswith(".7")

    monkeypatch.setattr(finder_module, "_port_open", fake_check)
    assert probe([f"192.168.0.{i}" for i in range(1, 255)]) == ["192.168.0.7"]
    assert 1 < peak[0] <= 50


def test_reading_windows_tables_works_here():
    net = finder_module.WindowsNetwork()
    assert isinstance(net.addresses(), dict)
    assert all(n.is_private for n in net.networks())
