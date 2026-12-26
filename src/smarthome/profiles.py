"""What each value ("dp") of each known device means, and whether it may be changed.

The names of the energy meter's values above 100 come from the tuya-local project
(https://github.com/make-all/tuya-local, MIT licence), file atorch_at2pl_breaker.yaml.
Its scale for the price (101) is different: this meter reports 3000 for a price of 3.00.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


class Access(Enum):
    READ = "read"  # shown, never changed
    EDIT = "edit"  # may be changed
    CONFIRM = "confirm"  # may be changed, always after a confirmation
    NEVER = "never"  # never shown and never sent
    OTHER = "other"  # not known: shown as a raw number, never changed


@dataclass(frozen=True)
class Dp:
    id: str
    name: str
    access: Access
    type: str = "int"  # bool, int, enum, text, colour, faults
    scale: int = 1
    unit: str = ""
    decimals: int = 0
    min: int | None = None
    max: int | None = None
    options: dict[str, str] = field(default_factory=dict)
    learned: bool = False  # the choices are only those the device has reported
    is_power: bool = False
    is_countdown: bool = False
    section: str = "detail"  # main, detail, settings


@dataclass(frozen=True)
class Profile:
    kind: str
    dps: dict[str, Dp]
    metrics: dict[str, str] = field(default_factory=dict)
    fallback: dict[str, str] = field(default_factory=dict)  # used while the first value was never reported
    logged: dict[str, tuple[str, str]] = field(default_factory=dict)  # name in Tuya's logs -> reading, dp

    def dp(self, dp_id: str) -> Dp:
        dp_id = str(dp_id)
        return self.dps.get(dp_id) or Dp(dp_id, f"Value {dp_id}", Access.OTHER, type="text")

    def _marked(self, attribute: str) -> str | None:
        return next((d.id for d in self.dps.values() if getattr(d, attribute)), None)

    @property
    def power_dp(self) -> str | None:
        return self._marked("is_power")

    @property
    def countdown_dp(self) -> str | None:
        return self._marked("is_countdown")


def _profile(kind: str, dps: list[Dp], fallback: dict[str, str] | None = None,
             logged: dict[str, tuple[str, str]] | None = None, **metrics: str) -> Profile:
    return Profile(kind, {d.id: d for d in dps}, metrics, fallback or {}, logged or {})


R, E, C, N = Access.READ, Access.EDIT, Access.CONFIRM, Access.NEVER
_DAY = 86400

_HEATER = _profile("heater", [
    Dp("1", "Heater", E, "bool", is_power=True, section="main"),
    Dp("2", "Target temperature", E, unit="°C", min=5, max=37, section="main"),
    Dp("3", "Room temperature", R, unit="°C", section="main"),
    Dp("4", "Power level", E, "enum", learned=True, section="main"),
    Dp("13", "Temperature unit", E, "enum", options={"c": "°C", "f": "°F"}, section="settings"),
    Dp("14", "Target temperature (°F)", E, unit="°F", min=41, max=99, section="main"),
    Dp("15", "Room temperature (°F)", R, unit="°F", section="main"),
    Dp("19", "Turn off after", E, "enum", is_countdown=True, section="main",
       options={"cancel": "Never", **{f"{h}h": f"{h} h" for h in range(1, 7)}}),
    Dp("20", "Time left", R, unit="min"),
], logged={"temp_current": ("temperature", "3")}, temperature="3")

_PLUG = _profile("plug", [
    Dp("1", "Plug", E, "bool", is_power=True, section="main"),
    Dp("9", "Countdown", E, unit="s", min=0, max=_DAY, is_countdown=True, section="main"),
    Dp("20", "Energy counter (meaning not confirmed)", R, scale=1000, unit="kWh", decimals=3),
    Dp("21", "Current", R, scale=1000, unit="A", decimals=2),
    Dp("22", "Power", R, scale=10, unit="W", section="main"),
    Dp("23", "Voltage", R, scale=10, unit="V"),
    Dp("24", "Test value", N),
    Dp("29", "Faults", R, "faults", options={
        "0": "Over-current", "1": "Over-voltage", "2": "Over-power",
        "3": "Leakage", "4": "Low voltage", "5": "Low power"}),
    Dp("38", "State after a power cut", R, "text"),
    Dp("42", "Random timer", N, "text"),
    Dp("43", "Cycle timer", N, "text"),
], logged={"cur_power": ("power", "22"), "cur_voltage": ("voltage", "23")}, power="22", voltage="23")

_LIGHT = _profile("light", [
    Dp("20", "Light", E, "bool", is_power=True, section="main"),
    Dp("21", "Mode", E, "enum", section="main",
       options={"white": "White", "colour": "Colour", "scene": "Scene"}),
    Dp("22", "Brightness", E, min=10, max=1000, section="main"),
    Dp("23", "Warm to cool", E, min=0, max=1000, section="main"),
    Dp("24", "Colour", E, "colour", section="main"),
    Dp("25", "Scene", E, "text", section="hidden"),
    Dp("26", "Countdown", E, unit="s", min=0, max=_DAY, is_countdown=True, section="main"),
    Dp("27", "Music data", N, "text"),
    Dp("28", "Live control data", N, "text"),
    Dp("34", "Do not disturb", E, "bool", section="settings"),
    Dp("53", "Night light", E, "bool", section="settings"),
])

_SWITCH = _profile("switch", [
    Dp("1", "Switch", E, "bool", is_power=True, section="main"),
    Dp("9", "Countdown", E, unit="s", min=0, max=_DAY, is_countdown=True, section="main"),
    Dp("38", "State after a power cut", R, "text"),
    Dp("42", "Random timer", N, "text"),
    Dp("43", "Cycle timer", N, "text"),
    Dp("44", "Pulse timer", N, "text"),
    Dp("47", "Wall switch type", E, "enum", section="settings",
       options={"flip": "Flip", "sync": "Sync", "button": "Button"}),
    Dp("49", "Add remote", N, "text"),
    Dp("50", "Remotes", N, "text"),
])

_METER = _profile("meter", [
    Dp("1", "Main switch", C, "bool", is_power=True, section="main"),
    Dp("9", "Countdown", C, unit="s", min=0, max=360000, is_countdown=True, section="main"),
    Dp("17", "Energy (rounded)", R, scale=100, unit="kWh", decimals=2),
    Dp("18", "Current", R, scale=1000, unit="A", decimals=2, section="main"),
    Dp("19", "Power", R, scale=100, unit="W", section="main"),
    Dp("20", "Voltage", R, scale=100, unit="V", section="main"),
    Dp("101", "Price per kWh set on the meter", R, scale=1000, decimals=2),
    Dp("102", "Cost according to the meter", R, scale=1000, decimals=2),
    Dp("103", "Cost according to the meter (rounded)", R, scale=100, decimals=2),
    Dp("104", "Over-voltage limit", R, scale=10, unit="V"),
    Dp("105", "Over-current limit", R, scale=10, unit="A"),
    Dp("106", "Over-power limit", R, unit="W"),
    Dp("107", "Screen language", E, "enum", section="settings",
       options={"english": "English", "chinese": "Chinese"}),
    Dp("108", "Screen brightness", E, min=1, max=9, section="settings"),
    Dp("109", "Standby brightness", E, min=0, max=9, section="settings"),
    Dp("110", "Standby after", E, unit="s", min=3, max=99, section="settings"),
    Dp("111", "Key sound", E, "bool", section="settings"),
    Dp("112", "Switch type", R, "text"),
    Dp("113", "Data reset", N, "bool"),
    Dp("114", "Wi-Fi reset", N, "bool"),
    Dp("115", "Factory reset", N, "bool"),
    Dp("116", "Rotate screen", E, "bool", section="settings"),
    Dp("117", "Standby screen", E, "enum", section="settings",
       options={"original": "Standard", "measurement": "Measurement"}),
    Dp("118", "Screen", E, "enum", section="settings",
       options={"front": "Next", "back": "Previous", "display_off": "Off"}),
    Dp("119", "Under-voltage limit", R, scale=10, unit="V"),
    Dp("120", "Limit control on", R, "bool"),
    Dp("121", "Leakage limit", R, unit="mA"),
    Dp("123", "Energy", R, scale=1000, unit="kWh", decimals=2, section="main"),
    Dp("124", "Leakage", R, unit="mA"),
    Dp("126", "Live refresh", E, "bool", section="settings"),
    Dp("132", "Alarm", R, "enum", options={
        "off": "None", "ovp": "Over-voltage", "ocp": "Over-current", "opp": "Over-power",
        "lvp": "Under-voltage", "le": "Leakage energy", "olcp": "Earth leakage"}),
    Dp("133", "Frequency", R, scale=100, unit="Hz", decimals=2),
    Dp("134", "Power factor", R, unit="%"),
    Dp("135", "Meter temperature", R, unit="°C"),
    Dp("136", "Price mode", R, "text"),
    Dp("137", "Recovery delay", R, unit="min"),
    Dp("138", "State after a power cut", R, "text"),
    Dp("139", "Prepaid", R, "bool"),
    Dp("140", "Prepaid balance", R, scale=100, unit="kWh", decimals=2),
    Dp("141", "Clear energy", N, "bool"),
    Dp("142", "Add credit", N),
    Dp("143", "Credit", R, unit="kWh"),
], fallback={"123": "17"}, logged={
    "cur_power": ("power", "19"), "cur_voltage": ("voltage", "20"), "add_ele": ("energy_total", "17"),
}, power="19", voltage="20", energy_total="123")

UNKNOWN = Profile("unknown", {})

_BY_PRODUCT = {
    "bhxql1zu67rovuxk": _HEATER,
    "hlfmbtcfrcqvnqja": _PLUG,
    "whvvki6tzekj8sai": _LIGHT,
    "y1kgvuhjplpctr1o": _METER,
    "ltrjag5xk2sbitkl": _SWITCH,
}


def profile_for(product_id: str) -> Profile:
    return _BY_PRODUCT.get(product_id, UNKNOWN)


def _is_number(raw: object) -> bool:
    return isinstance(raw, (int, float)) and not isinstance(raw, bool)


def to_display(dp: Dp, raw: object) -> object:
    return raw / dp.scale if dp.scale != 1 and _is_number(raw) else raw


def to_raw(dp: Dp, value: float) -> int:
    return round(value * dp.scale)


def format_value(dp: Dp, raw: object) -> str:
    if raw is None:
        return "–"
    if isinstance(raw, bool):
        return "On" if raw else "Off"
    if dp.type == "faults" and isinstance(raw, int):
        names = [name for bit, name in dp.options.items() if raw >> int(bit) & 1]
        return ", ".join(names) or "None"
    if _is_number(raw):
        number = f"{to_display(dp, raw):,.{dp.decimals}f}"
        return f"{number} {dp.unit}".strip()
    return dp.options.get(raw, raw) if isinstance(raw, str) else str(raw)


def is_valid(dp: Dp, value: object, seen: set[str] = frozenset()) -> bool:
    """Whether `value` is something this dp can be set to."""
    if dp.type == "bool":
        return isinstance(value, bool)
    if dp.type == "int":
        return (isinstance(value, int) and not isinstance(value, bool)
                and dp.min is not None and dp.max is not None and dp.min <= value <= dp.max)
    if dp.type == "enum":
        return isinstance(value, str) and value in (seen if dp.learned else dp.options)
    if dp.type == "colour":
        return decode_colour(value) is not None
    return dp.type == "text" and isinstance(value, str)


def decode_colour(text: object) -> tuple[int, int, int] | None:
    """The lamp's colour as hue 0-360, saturation 0-1000, value 0-1000."""
    if not isinstance(text, str) or not re.fullmatch(r"[0-9a-fA-F]{12}", text):
        return None
    h, s, v = (int(text[i:i + 4], 16) for i in (0, 4, 8))
    return (h, s, v) if h <= 360 and s <= 1000 and v <= 1000 else None


def encode_colour(h: int, s: int, v: int) -> str:
    return f"{h:04x}{s:04x}{v:04x}"
