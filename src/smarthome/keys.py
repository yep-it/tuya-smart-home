"""Device keys, encrypted for the current Windows user (DPAPI)."""

from __future__ import annotations

import ctypes
import json
import os
from ctypes import wintypes
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .files import write_atomic

WIZARD_FILES = ("devices.json", "tinytuya.json", "tuya-raw.json")


@dataclass(frozen=True)
class DeviceInfo:
    id: str
    name: str
    key: str = field(repr=False)
    mac: str
    product_id: str
    sub: bool = False

    @property
    def supported(self) -> bool:
        """Whether the device can be reached over the home network."""
        return bool(self.key and self.mac and not self.sub)


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(function: str, data: bytes) -> bytes:
    source = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)),
                                          ctypes.POINTER(ctypes.c_char)))
    result = _Blob()
    no_prompt = 1
    call = getattr(ctypes.windll.crypt32, function)
    if not call(ctypes.byref(source), None, None, None, None, no_prompt, ctypes.byref(result)):
        raise OSError(f"{function} failed ({ctypes.GetLastError()})")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(result.data, ctypes.c_void_p))


class KeyVault:
    def __init__(self, folder: Path):
        self.path = Path(folder) / "keys.bin"
        self.region: str | None = None
        self.unreadable = False

    def __repr__(self) -> str:
        return f"KeyVault({str(self.path)!r})"

    def save(self, devices: list[DeviceInfo], region: str | None) -> None:
        text = json.dumps({"region": region, "devices": [asdict(d) for d in devices]})
        write_atomic(self.path, _dpapi("CryptProtectData", text.encode()))
        self.region, self.unreadable = region, False

    def load(self) -> list[DeviceInfo]:
        try:
            content = json.loads(_dpapi("CryptUnprotectData", self.path.read_bytes()))
            self.region = content["region"]
            devices = [DeviceInfo(**d) for d in content["devices"]]
        except (OSError, ValueError, KeyError, TypeError):
            self.unreadable = self.path.exists()
            return []
        self.unreadable = False
        return devices


def devices_from_tuya(items: list[dict]) -> list[DeviceInfo]:
    return [DeviceInfo(id=d["id"], name=d.get("name") or d["id"], key=d.get("key") or "",
                       mac=(d.get("mac") or "").lower().replace("-", ":"),
                       product_id=d.get("product_id") or "", sub=bool(d.get("sub")))
            for d in items if isinstance(d, dict) and d.get("id")]


def merge_devices(old: list[DeviceInfo], new: list[DeviceInfo]) -> tuple[list[DeviceInfo], list[DeviceInfo]]:
    """The new list, with addresses and keys Tuya left out this time, and the known devices missing from it."""
    known = {d.id: d for d in old}
    merged = [replace(d, mac=d.mac or known[d.id].mac, key=d.key or known[d.id].key) if d.id in known else d
              for d in new]
    ids = {d.id for d in new}
    return merged, [d for d in old if d.id not in ids]


def import_wizard_files(folder: Path) -> tuple[list[DeviceInfo], str | None]:
    """Read what the TinyTuya wizard saved. Changes nothing on disk."""

    def read(name: str) -> object:
        try:
            return json.loads((Path(folder) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    items, cloud = read("devices.json"), read("tinytuya.json")
    devices = devices_from_tuya(items) if isinstance(items, list) else []
    return devices, cloud.get("apiRegion") if isinstance(cloud, dict) else None


def wizard_files(folder: Path) -> list[Path]:
    return [p for name in WIZARD_FILES if os.path.isfile(p := Path(folder) / name)]


@dataclass(frozen=True)
class CloudAccess:
    id: str = field(repr=False)
    secret: str = field(repr=False)
    region: str


class CloudVault:
    """The Tuya project's ID and Secret, stored only if the person turns on history from Tuya."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / "cloud.bin"

    def __repr__(self) -> str:
        return f"CloudVault({str(self.path)!r})"

    def save(self, access: CloudAccess) -> None:
        write_atomic(self.path, _dpapi("CryptProtectData", json.dumps(asdict(access)).encode()))

    def load(self) -> CloudAccess | None:
        try:
            return CloudAccess(**json.loads(_dpapi("CryptUnprotectData", self.path.read_bytes())))
        except (OSError, ValueError, TypeError):
            return None

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)


def wizard_access(folder: Path) -> CloudAccess | None:
    """The ID and Secret the TinyTuya wizard saved, if its file is still there."""
    try:
        c = json.loads((Path(folder) / "tinytuya.json").read_text(encoding="utf-8"))
        return CloudAccess(c["apiKey"], c["apiSecret"], c["apiRegion"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
