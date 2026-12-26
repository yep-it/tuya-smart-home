import json

import pytest

import smarthome.store as store_module
from smarthome.store import AppSettings, Level, Protection, Store, starting_protection

KINDS = {"light": "light", "meter": "meter", "heater": "heater", "plug": "plug", "sw": "switch"}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def test_first_run_is_not_done(store):
    assert store.setup_done is False
    assert store.warning is None


def test_starting_levels():
    levels = {k: p.level for k, p in starting_protection(KINDS).items()}
    assert levels == {"light": Level.LOCKED, "meter": Level.ASK, "heater": Level.NORMAL,
                      "plug": Level.NORMAL, "sw": Level.NORMAL}


def test_round_trip(store, tmp_path):
    saved = {"light": Protection(Level.LOCKED), "sw": Protection(Level.NORMAL, powers={"light"}),
             "plug": Protection(Level.ASK, powers=set())}
    store.save_protection(saved)
    store.finish_setup()
    again = Store(tmp_path)
    assert again.setup_done
    assert again.load_protection(["light", "sw", "plug"]) == saved
    assert again.warning is None


def test_timed_unlock_is_saved_as_locked(store, tmp_path):
    store.save_protection({"light": Protection(Level.ASK, unlock_until=999.0)})
    assert json.loads(store.protection_path.read_text())["light"]["level"] == "locked"


def test_device_added_later_starts_locked(store):
    store.save_protection({"plug": Protection(Level.NORMAL)})
    store.finish_setup()
    assert store.load_protection(["plug", "new"])["new"] == Protection(Level.LOCKED)


@pytest.mark.parametrize("content", [None, "", "{", "[]", '{"plug": {"level": "sometimes"}}', '{"plug": 3}'])
def test_lost_or_damaged_protection_locks_everything(store, content):
    store.save_protection({"plug": Protection(Level.NORMAL, powers=set())})
    store.finish_setup()
    if content is None:
        store.protection_path.unlink()
    else:
        store.protection_path.write_text(content)
    loaded = store.load_protection(["plug", "light"])
    assert all(p.level is Level.LOCKED and p.powers is None for p in loaded.values())
    assert "locked" in store.warning.lower()


def test_failed_save_keeps_the_old_file(store, monkeypatch):
    store.save_protection({"plug": Protection(Level.LOCKED)})

    def fail(*a):
        raise OSError("disk full")

    monkeypatch.setattr(store_module.os, "replace", fail)
    with pytest.raises(OSError):
        store.save_protection({"plug": Protection(Level.NORMAL)})
    assert store.load_protection(["plug"])["plug"].level is Level.LOCKED


def test_settings_defaults_and_round_trip(store, tmp_path):
    s = store.settings
    assert (s.heater_max_c, s.heater_remind_hours, s.history_days, s.start_with_windows) == (25, 3, 365, False)
    assert (s.price, s.currency, s.power_alert_w, s.notifications) == (None, "", None, True)
    s.price = 30.0
    s.device("plug").name = "Desk"
    s.device("plug").seen = {"4": ["1000w"]}
    store.save_settings()
    again = Store(tmp_path).settings
    assert again.price == 30.0
    assert again.device("plug").name == "Desk"
    assert again.device("plug").seen == {"4": ["1000w"]}


@pytest.mark.parametrize("content", ["{", "[]", '{"heater_max_c": "hot", "nonsense": 1, "price": 5}'])
def test_damaged_settings_fall_back_to_defaults(store, tmp_path, content):
    store.settings_path.write_text(content)
    assert Store(tmp_path).settings.heater_max_c == AppSettings().heater_max_c


@pytest.mark.parametrize("broken", ["replace", "everything"])
def test_lock_that_could_not_be_saved_is_not_forgotten(store, tmp_path, monkeypatch, broken):
    store.save_protection({"light": Protection(Level.NORMAL)})
    store.finish_setup()

    def fail(*a, **k):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(store_module.os, "replace", fail)
        if broken == "everything":
            m.setattr(store_module.Path, "touch", fail)
        with pytest.raises(OSError):
            store.save_protection({"light": Protection(Level.LOCKED)})
    again = Store(tmp_path)
    assert again.load_protection(["light"])["light"].level is Level.LOCKED
    assert "locked" in again.warning.lower()
    again.save_protection({"light": Protection(Level.ASK)})
    assert Store(tmp_path).load_protection(["light"])["light"].level is Level.ASK


def test_damaged_looks_are_ignored(store, tmp_path):
    store.settings_path.write_text('{"devices": {"l": {"looks": {"bad": 5, "ok": {"21": "white"}}, "seen": {"4": 1}}}}')
    device = Store(tmp_path).settings.device("l")
    assert device.looks == {"ok": {"21": "white"}} and device.seen == {}
