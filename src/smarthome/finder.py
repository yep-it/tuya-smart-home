"""Finding a device's address without broadcasts, so no firewall rule is needed."""

from __future__ import annotations

import ctypes
import ipaddress
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass

TUYA_PORT = 6668
AT_ONCE = 50
SEARCH_EVERY = 60.0
ETHERNET, WIFI = 6, 71


@dataclass(frozen=True)
class Adapter:
    ip: str
    prefix: int
    gateway: str
    type: int


def home_networks(adapters: Iterable[Adapter]) -> list[ipaddress.IPv4Network]:
    """Private Wi-Fi and Ethernet networks that have a router, at most 254 addresses each."""
    found = []
    for a in adapters:
        if a.type not in (ETHERNET, WIFI) or a.gateway in ("", "0.0.0.0"):
            continue
        network = ipaddress.ip_network(f"{a.ip}/{max(a.prefix, 24)}", strict=False)
        if network.is_private and network not in found:
            found.append(network)
    return found


def _port_open(ip: str) -> bool:
    try:
        with socket.create_connection((ip, TUYA_PORT), timeout=1.5):
            return True
    except OSError:
        return False


def probe(ips: Iterable[str]) -> list[str]:
    ips = list(ips)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        return [ip for ip, up in zip(ips, pool.map(lambda ip: _port_open(ip), ips)) if up]


class _IpString(ctypes.Structure):
    pass


_IpString._fields_ = [("next", ctypes.POINTER(_IpString)), ("ip", ctypes.c_char * 16),
                      ("mask", ctypes.c_char * 16), ("context", wintypes.DWORD)]


class _AdapterInfo(ctypes.Structure):
    pass


_AdapterInfo._fields_ = [
    ("next", ctypes.POINTER(_AdapterInfo)), ("combo", wintypes.DWORD), ("name", ctypes.c_char * 260),
    ("description", ctypes.c_char * 132), ("address_length", wintypes.UINT), ("address", ctypes.c_ubyte * 8),
    ("index", wintypes.DWORD), ("type", wintypes.UINT), ("dhcp", wintypes.UINT),
    ("current", ctypes.POINTER(_IpString)), ("ip_list", _IpString), ("gateway_list", _IpString),
]


class WindowsNetwork:
    """Reads Windows' own tables; `probe` is the only part that sends anything."""

    def networks(self) -> list[ipaddress.IPv4Network]:
        return home_networks(self._adapters())

    @staticmethod
    def _adapters() -> list[Adapter]:
        size = wintypes.ULONG(0)
        api = ctypes.windll.iphlpapi
        api.GetAdaptersInfo(None, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(max(size.value, 1))
        if api.GetAdaptersInfo(buffer, ctypes.byref(size)) != 0:
            return []
        adapters, item = [], ctypes.cast(buffer, ctypes.POINTER(_AdapterInfo))
        while item:
            info = item.contents
            ip, mask = info.ip_list.ip.decode(), info.ip_list.mask.decode()
            if ip and ip != "0.0.0.0":
                prefix = ipaddress.ip_network(f"0.0.0.0/{mask}").prefixlen
                adapters.append(Adapter(ip, prefix, info.gateway_list.ip.decode(), info.type))
            item = info.next
        return adapters

    @staticmethod
    def addresses() -> dict[str, str]:
        """The address table (ARP): IP address to hardware address."""
        size = wintypes.ULONG(0)
        api = ctypes.windll.iphlpapi
        api.GetIpNetTable(None, ctypes.byref(size), False)
        buffer = ctypes.create_string_buffer(max(size.value, 4))
        if api.GetIpNetTable(buffer, ctypes.byref(size), False) != 0:
            return {}
        count = struct.unpack_from("<I", buffer.raw)[0]
        found = {}
        for i in range(count):
            _, length, mac, ip, kind = struct.unpack_from("<II8s4sI", buffer.raw, 4 + i * 24)
            if length == 6 and kind in (3, 4) and mac[:6] != b"\xff" * 6:  # dynamic or static
                found[socket.inet_ntoa(ip)] = mac[:6].hex(":")
        return found

    @staticmethod
    def probe(ips: Iterable[str]) -> list[str]:
        return probe(ips)


class Finder:
    def __init__(self, network, mono=time.monotonic, skip: Callable[[], set[str]] = set):
        self._network, self._mono = network, mono
        self.skip = skip  # addresses a search must leave alone
        self._lock = threading.Lock()
        self._searched: float | None = None

    def locate(self, mac: str, last_ip: str, try_open: Callable[[str], object]) -> str | None:
        """The address where this device's own key works. `try_open` leaves that connection open."""
        mac = mac.lower()
        tried = set()

        def attempt(ip: str) -> bool:
            if ip in tried:
                return False
            tried.add(ip)
            return bool(try_open(ip))

        known = self._network.addresses()
        if last_ip and known.get(last_ip, mac) == mac and attempt(last_ip):
            return last_ip
        for search in (False, True):
            if search:
                self._search()
            for ip, owner in self._network.addresses().items():
                if owner == mac and attempt(ip):
                    return ip
        return None

    def _search(self) -> None:
        """Fill Windows' address table by checking the home network, at most once a minute."""
        with self._lock:
            if self._searched is not None and self._mono() - self._searched < SEARCH_EVERY:
                return
            skip = self.skip()
            for network in self._network.networks():
                self._network.probe([ip for ip in map(str, network.hosts()) if ip not in skip])
            self._searched = self._mono()
