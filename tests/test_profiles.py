import socket

import pytest

from smarthome.profiles import (
    Access, decode_colour, encode_colour, format_value, is_valid, profile_for, to_display, to_raw,
)

HEATER, PLUG, LIGHT = "bhxql1zu67rovuxk", "hlfmbtcfrcqvnqja", "whvvki6tzekj8sai"
METER, SWITCHER = "y1kgvuhjplpctr1o", "ltrjag5xk2sbitkl"


@pytest.mark.tries_network
def test_network_is_blocked_in_tests():
    with pytest.raises(AssertionError):
        socket.create_connection(("192.0.2.1", 6668), timeout=0.1)


@pytest.mark.parametrize("product, dp, raw, value, text", [
    (METER, "19", 123578, 1235.78, "1,236 W"),
    (METER, "20", 23616, 236.16, "236 V"),
    (METER, "18", 5261, 5.261, "5.26 A"),
    (METER, "123", 919, 0.919, "0.92 kWh"),
    (METER, "104", 2650, 265.0, "265 V"),
    (METER, "101", 3000, 3.0, "3.00"),
    (METER, "102", 2757, 2.757, "2.76"),
    (METER, "103", 276, 2.76, "2.76"),
    (PLUG, "23", 2254, 225.4, "225 V"),
    (HEATER, "3", 20, 20, "20 °C"),
])
def test_readings_from_the_real_devices(product, dp, raw, value, text):
    definition = profile_for(product).dp(dp)
    assert to_display(definition, raw) == pytest.approx(value)
    assert format_value(definition, raw) == text


def test_to_raw_reverses_to_display():
    dp = profile_for(METER).dp("20")
    assert to_raw(dp, 236.16) == 23616


def test_colour_encoding_matches_the_lamp():
    assert decode_colour("003903e803e8") == (57, 1000, 1000)
    assert encode_colour(57, 1000, 1000) == "003903e803e8"


@pytest.mark.parametrize("text", [None, "", "zz3903e803e8", "0039", 12])
def test_broken_colour_is_none(text):
    assert decode_colour(text) is None


@pytest.mark.parametrize("dp", ["113", "114", "115", "141", "142"])
def test_meter_resets_are_never_sent(dp):
    assert profile_for(METER).dp(dp).access is Access.NEVER


@pytest.mark.parametrize("dp", ["101", "102", "103", "104", "105", "106", "112", "119", "120", "121",
                                "136", "137", "138", "139", "140", "143"])
def test_meter_safety_and_billing_values_are_read_only(dp):
    assert profile_for(METER).dp(dp).access is Access.READ


@pytest.mark.parametrize("dp", ["1", "9"])
def test_meter_power_always_confirms(dp):
    assert profile_for(METER).dp(dp).access is Access.CONFIRM


@pytest.mark.parametrize("product", [PLUG, SWITCHER])
def test_state_after_power_cut_is_read_only(product):
    assert profile_for(product).dp("38").access is Access.READ


def test_music_mode_is_not_offered_but_is_understood():
    mode = profile_for(LIGHT).dp("21")
    assert "music" not in mode.options
    assert not is_valid(mode, "music")
    assert format_value(mode, "music") == "music"


def test_unknown_product_is_read_only():
    profile = profile_for("something-new")
    assert profile.kind == "unknown"
    assert profile.dp("1").access is Access.OTHER


def test_unlisted_value_is_other():
    assert profile_for(METER).dp("999").access is Access.OTHER


@pytest.mark.parametrize("product, dp, value, ok", [
    (HEATER, "2", 5, True), (HEATER, "2", 37, True), (HEATER, "2", 38, False), (HEATER, "2", 4, False),
    (HEATER, "2", True, False), (HEATER, "2", "21", False), (HEATER, "2", 21.5, False),
    (HEATER, "1", True, True), (HEATER, "1", 1, False),
    (HEATER, "19", "6h", True), (HEATER, "19", "7h", False),
    (LIGHT, "22", 10, True), (LIGHT, "22", 9, False),
    (LIGHT, "24", "003903e803e8", True), (LIGHT, "24", "016903e803e8", False),
    (SWITCHER, "47", "sync", True), (SWITCHER, "47", "boom", False),
])
def test_validity(product, dp, value, ok):
    assert is_valid(profile_for(product).dp(dp), value) is ok


def test_heater_levels_come_only_from_the_device():
    level = profile_for(HEATER).dp("4")
    assert level.learned
    assert not is_valid(level, "2000w")
    assert is_valid(level, "2000w", seen={"1000w", "2000w"})


def test_power_and_countdown_values_are_marked():
    marks = {}
    for product in (HEATER, PLUG, LIGHT, METER, SWITCHER):
        p = profile_for(product)
        marks[p.kind] = (p.power_dp, p.countdown_dp)
        assert p.dp(p.power_dp).is_power and p.dp(p.countdown_dp).is_countdown
    assert marks == {"heater": ("1", "19"), "plug": ("1", "9"), "light": ("20", "26"),
                     "meter": ("1", "9"), "switch": ("1", "9")}


def test_plug_faults_are_named():
    dp = profile_for(PLUG).dp("29")
    assert format_value(dp, 0) == "None"
    assert format_value(dp, 0b101) == "Over-current, Over-power"
