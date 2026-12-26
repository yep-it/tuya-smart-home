import threading

import pytest

from smarthome.gate import Allow, Ask, Change, Gate, Refuse
from smarthome.profiles import profile_for
from smarthome.store import AppSettings, Level, Protection

PRODUCTS = {"heater": "bhxql1zu67rovuxk", "plug": "hlfmbtcfrcqvnqja", "lamp": "whvvki6tzekj8sai",
            "meter": "y1kgvuhjplpctr1o", "sw": "ltrjag5xk2sbitkl", "new": "unknown-model"}
SOURCES = ["tray", "window", "hotkey"]


class Clock:
    def __init__(self):
        self.wall_time, self.mono_time = 1_000_000.0, 500.0

    def wall(self):
        return self.wall_time

    def mono(self):
        return self.mono_time

    def pass_time(self, seconds):
        self.wall_time += seconds
        self.mono_time += seconds


class Home:
    """A gate with all five devices, Normal and with known power links unless a test changes it."""

    def __init__(self, **levels):
        self.clock = Clock()
        self.saved = []
        self.state = {d: {} for d in PRODUCTS}
        self.settings = AppSettings()
        protection = {d: Protection(levels.get(d, Level.NORMAL), powers=set()) for d in PRODUCTS}
        self.gate = Gate({d: profile_for(p) for d, p in PRODUCTS.items()}, protection, self.settings,
                         save=lambda p: self.saved.append({k: v.level for k, v in p.items()}),
                         state=self.state.__getitem__, names=lambda d: d.title(),
                         wall=self.clock.wall, mono=self.clock.mono)
        self.sent = []

    def ask(self, device, dps, source="window"):
        return self.gate.request(Change(device, dps, source, "test"))

    def use(self, permit):
        return self.gate.use(permit, self.sent.append)


ON_OFF = {"heater": {"1": True}, "plug": {"1": True}, "lamp": {"20": True}, "sw": {"1": True}}


# Levels ---------------------------------------------------------------------
@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("device", ON_OFF)
@pytest.mark.parametrize("level, result", [(Level.LOCKED, Refuse), (Level.ASK, Ask), (Level.NORMAL, Allow)])
def test_each_level(source, device, level, result):
    assert isinstance(Home(**{device: level}).ask(device, ON_OFF[device], source), result)


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("level", list(Level))
@pytest.mark.parametrize("device, dps", [
    ("meter", {"115": True}), ("meter", {"114": True}), ("meter", {"104": 2700}), ("meter", {"999": 1}),
    ("plug", {"38": "on"}), ("new", {"1": True}), ("heater", {}), ("heater", {"2": 99}), ("heater", {"1": 1}),
    ("lamp", {"21": "music"}), ("heater", {"4": "9000w"}), ("heater", {"1": True, "3": 5}),
])
def test_values_that_can_never_be_sent(source, level, device, dps):
    assert isinstance(Home(**{device: level}).ask(device, dps, source), Refuse)


def test_unknown_device_is_refused():
    assert isinstance(Home().ask("ghost", {"1": True}), Refuse)


def test_locked_reason_names_the_device():
    assert "Lamp is locked" in Home(lamp=Level.LOCKED).ask("lamp", {"20": False}).reason


# Sending --------------------------------------------------------------------
def test_permit_sends_once():
    home = Home()
    permit = home.ask("plug", {"1": False}).permit
    assert home.use(permit) is True
    assert home.use(permit) is False
    assert home.sent == [{"1": False}]


def test_confirmed_change_is_sent():
    home = Home(heater=Level.ASK)
    allowed = home.gate.confirm(home.ask("heater", {"2": 22}).token)
    assert isinstance(allowed, Allow)
    assert home.use(allowed.permit)
    assert home.sent == [{"2": 22}]


def test_token_works_once():
    home = Home(heater=Level.ASK)
    token = home.ask("heater", {"2": 22}).token
    home.gate.confirm(token)
    assert isinstance(home.gate.confirm(token), Refuse)


def test_change_cannot_be_altered_after_the_decision():
    home = Home()
    dps = {"2": 21}
    permit = home.ask("heater", dps).permit
    dps["2"] = 37
    with pytest.raises(TypeError):
        permit.change.dps["2"] = 37
    home.use(permit)
    assert home.sent == [{"2": 21}]


def test_locking_stops_a_waiting_change():
    home = Home()
    permit = home.ask("lamp", {"20": False}).permit
    home.gate.lock("lamp")
    assert home.use(permit) is False
    assert home.sent == []


def test_locking_then_unlocking_does_not_revive_a_change():
    home = Home()
    permit = home.ask("lamp", {"20": False}).permit
    home.gate.lock("lamp")
    home.gate.unlock("lamp")
    assert home.use(permit) is False


def test_yes_after_locking_does_nothing():
    home = Home(lamp=Level.ASK)
    token = home.ask("lamp", {"20": False}).token
    home.gate.lock("lamp")
    assert isinstance(home.gate.confirm(token), Refuse)


def test_yes_after_the_timed_unlock_ends_does_nothing():
    home = Home(lamp=Level.LOCKED)
    home.gate.unlock("lamp", 10)
    token = home.ask("lamp", {"20": False}).token
    home.clock.pass_time(600)
    assert isinstance(home.gate.confirm(token), Refuse)


def test_locking_a_device_stops_a_waiting_change_to_what_powers_it():
    home = Home()
    home.gate.set_powers("sw", {"lamp"})
    permit = home.ask("sw", {"1": False}).permit
    home.gate.lock("lamp")
    assert home.use(permit) is False


def test_lock_waits_for_a_send_in_progress_and_nothing_follows_it():
    home = Home()
    sending, finish, order = threading.Event(), threading.Event(), []
    permit = home.ask("lamp", {"20": False}).permit
    late = home.ask("lamp", {"20": True}).permit

    def slow_send(dps):
        sending.set()
        finish.wait(2)
        order.append("sent")

    sender = threading.Thread(target=lambda: home.gate.use(permit, slow_send))
    sender.start()
    sending.wait(2)
    locker = threading.Thread(target=lambda: (home.gate.lock("lamp"), order.append("locked")))
    locker.start()
    finish.set()
    sender.join(2), locker.join(2)
    assert order == ["sent", "locked"]
    assert home.use(late) is False


# Unlocking ------------------------------------------------------------------
def test_unlocked_means_ask_first():
    home = Home(lamp=Level.LOCKED)
    home.gate.unlock("lamp")
    assert home.gate.level("lamp") is Level.ASK


def test_normal_needs_a_separate_step():
    home = Home(lamp=Level.LOCKED)
    assert home.gate.set_normal("lamp") is False
    home.gate.unlock("lamp", 10)
    assert home.gate.set_normal("lamp") is False
    home.gate.unlock("lamp")
    assert home.gate.set_normal("lamp") is True
    assert home.gate.level("lamp") is Level.NORMAL


def test_timed_unlock_ends():
    home = Home(lamp=Level.LOCKED)
    home.gate.unlock("lamp", 10)
    home.clock.pass_time(599)
    assert home.gate.level("lamp") is Level.ASK
    home.clock.pass_time(1)
    assert home.gate.level("lamp") is Level.LOCKED


def test_timed_unlock_ends_during_sleep_even_if_the_counter_stopped():
    home = Home(lamp=Level.LOCKED)
    home.gate.unlock("lamp", 10)
    home.clock.wall_time += 3600
    assert home.gate.level("lamp") is Level.LOCKED


def test_moving_the_clock_back_does_not_extend_an_unlock():
    home = Home(lamp=Level.LOCKED)
    home.gate.unlock("lamp", 10)
    home.clock.wall_time -= 7200
    home.clock.mono_time += 600
    assert home.gate.level("lamp") is Level.LOCKED


def test_permit_dies_with_the_timed_unlock():
    home = Home(lamp=Level.LOCKED)
    home.gate.unlock("lamp", 10)
    permit = home.gate.confirm(home.ask("lamp", {"20": False}).token).permit
    home.clock.pass_time(601)
    assert home.use(permit) is False


def test_listeners_hear_that_a_timed_unlock_ended():
    home = Home(lamp=Level.LOCKED)
    home.gate.unlock("lamp", 10)
    heard = []
    home.gate.listen(heard.append)
    home.clock.pass_time(600)
    home.gate.tick()
    assert heard == ["lamp"]


def test_changes_are_saved_and_a_failed_save_still_locks():
    home = Home()
    home.gate.lock("lamp")
    assert home.saved[-1]["lamp"] is Level.LOCKED

    def fail(protection):
        raise OSError("disk full")

    home.gate._save = fail
    home.gate.lock("plug")
    assert home.gate.level("plug") is Level.LOCKED
    assert "could not be saved" in home.gate.save_error


# Countdowns -----------------------------------------------------------------
def test_no_countdown_during_a_timed_unlock():
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("sw", {"lamp"})
    home.gate.unlock("lamp", 10)
    assert isinstance(home.ask("lamp", {"26": 60}), Refuse)
    assert isinstance(home.ask("sw", {"9": 60}), Refuse)
    assert isinstance(home.ask("lamp", {"26": 0}), Ask)


def test_no_countdown_on_an_unknown_supplier_during_a_timed_unlock():
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("sw", None)
    home.gate.unlock("lamp", 10)
    assert isinstance(home.ask("sw", {"9": 3600}), Refuse)


def test_running_countdowns_include_suppliers_with_unknown_links():
    home = Home()
    home.gate.set_powers("sw", None)
    home.state["sw"] = {"9": 60}
    assert home.gate.running_countdowns("lamp") == [("sw", 60)]


@pytest.mark.parametrize("value, seconds", [("off", 0), (True, 0), ("3h", 10800), ("later", 0)])
def test_odd_heater_countdown_does_not_break_locking(value, seconds):
    home = Home()
    home.state["heater"] = {"19": value}
    assert home.gate.running_countdowns("heater") == ([("heater", seconds)] if seconds else [])


def test_running_countdowns_include_what_powers_the_device():
    home = Home()
    home.gate.set_powers("sw", {"lamp"})
    home.gate.set_powers("meter", {"sw"})
    home.state.update(lamp={"26": 120}, sw={"9": 60}, meter={"9": 30}, plug={"9": 999},
                      heater={"19": "2h", "20": 90})
    assert home.gate.running_countdowns("lamp") == [("lamp", 120), ("sw", 60), ("meter", 30)]
    assert home.gate.running_countdowns("heater") == [("heater", 5400)]
    home.state["heater"] = {"19": "cancel", "20": 0}
    assert home.gate.running_countdowns("heater") == []


# What powers what -----------------------------------------------------------
@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("dps, result", [
    ({"1": False}, Refuse), ({"9": 60}, Refuse),
    ({"1": True}, Ask), ({"47": "sync"}, Ask), ({"9": 0}, Ask),
])
def test_switch_that_powers_a_locked_light(source, dps, result):
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("sw", {"lamp"})
    decision = home.ask("sw", dps, source)
    assert isinstance(decision, result)
    assert "Lamp" in decision.reason


def test_power_chain_goes_through_several_devices():
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("sw", {"lamp"})
    home.gate.set_powers("meter", {"sw"})
    assert isinstance(home.ask("meter", {"1": False}), Refuse)


def test_power_links_in_a_circle_do_not_hang():
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("sw", {"plug"})
    home.gate.set_powers("plug", {"sw"})
    assert isinstance(home.ask("sw", {"1": False}), Allow)


@pytest.mark.parametrize("dps", [{"1": False}, {"1": True}, {"9": 60}])
def test_unknown_power_links_ask_while_something_is_locked(dps):
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("sw", None)
    decision = home.ask("sw", dps)
    assert isinstance(decision, Ask)
    assert "may power" in decision.reason


def test_unknown_link_further_down_the_chain_also_asks():
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("plug", {"sw"})
    home.gate.set_powers("sw", None)
    assert isinstance(home.ask("plug", {"1": False}), Ask)


def test_unknown_power_links_do_not_matter_when_nothing_is_locked():
    home = Home()
    home.gate.set_powers("sw", None)
    assert isinstance(home.ask("sw", {"1": False}), Allow)


@pytest.mark.parametrize("dps", [{"1": False}, {"1": True}, {"9": 60}])
def test_meter_always_asks_with_a_warning(dps):
    decision = Home().ask("meter", dps)
    assert isinstance(decision, Ask)
    assert "PC" in decision.reason and "router" in decision.reason


def test_supplier_of_an_ask_first_light_asks_too():
    home = Home(lamp=Level.ASK)
    home.gate.set_powers("sw", {"lamp"})
    decision = home.ask("sw", {"1": False})
    assert isinstance(decision, Ask) and "Lamp" in decision.reason


def test_switching_on_is_stopped_when_the_light_gets_locked_meanwhile():
    home = Home()
    home.gate.set_powers("sw", {"lamp"})
    permit = home.ask("sw", {"1": True}).permit
    home.gate.lock("lamp")
    assert home.use(permit) is False


def test_new_device_stops_changes_decided_before_it():
    home = Home()
    home.gate.set_powers("sw", None)
    permit = home.ask("sw", {"1": False}).permit
    home.gate.add_device("lamp2", profile_for(PRODUCTS["lamp"]))
    assert home.use(permit) is False


# Heater limit ---------------------------------------------------------------
@pytest.mark.parametrize("dps, result", [
    ({"2": 25}, Allow), ({"2": 26}, Refuse), ({"14": 77}, Allow), ({"14": 78}, Refuse), ({"2": 20, "14": 90}, Refuse),
])
def test_heater_limit(dps, result):
    assert isinstance(Home().ask("heater", dps), result)


def test_lowering_the_limit_stops_a_waiting_change():
    home = Home()
    permit = home.ask("heater", {"2": 25}).permit
    home.settings.heater_max_c = 22
    assert home.use(permit) is False


def test_reported_heater_level_can_be_chosen():
    home = Home()
    home.settings.device("heater").seen = {"4": ["1000w", "2000w"]}
    assert isinstance(home.ask("heater", {"4": "2000w"}), Allow)


@pytest.mark.parametrize("device, dps", [("heater", {2: 37}), ("sw", {1: False}), ("sw", {9: 60})])
def test_number_keys_follow_the_same_rules(device, dps):
    home = Home(lamp=Level.LOCKED)
    home.gate.set_powers("sw", {"lamp"})
    assert isinstance(home.ask(device, dps), Refuse)


def test_damaged_list_of_levels_is_ignored():
    home = Home()
    home.settings.device("heater").seen = {"4": 5}
    assert isinstance(home.ask("heater", {"4": "2000w"}), Refuse)


# Lock everything ------------------------------------------------------------
def test_lock_all_and_undo():
    home = Home(lamp=Level.LOCKED, meter=Level.ASK)
    home.gate.unlock("lamp", 10)
    home.gate.lock_all()
    assert {home.gate.level(d) for d in PRODUCTS} == {Level.LOCKED}
    assert home.gate.can_undo_lock_all
    home.gate.lock_all()
    home.gate.undo_lock_all()
    assert home.gate.level("lamp") is Level.LOCKED
    assert home.gate.level("meter") is Level.ASK
    assert home.gate.level("plug") is Level.NORMAL
    assert not home.gate.can_undo_lock_all


def test_undo_does_not_unlock_a_device_locked_on_purpose_since():
    home = Home()
    home.gate.lock_all()
    home.gate.lock("lamp")
    home.gate.undo_lock_all()
    assert home.gate.level("lamp") is Level.LOCKED
    assert home.gate.level("plug") is Level.NORMAL


def test_broken_listener_does_not_stop_lock_all():
    home = Home()

    def broken(device):
        raise RuntimeError("window is gone")

    home.gate.listen(broken)
    home.gate.lock_all()
    assert {home.gate.level(d) for d in PRODUCTS} == {Level.LOCKED}
    assert set(home.saved[-1].values()) == {Level.LOCKED}


def test_listeners_run_after_everything_is_locked_and_without_holding_the_lock():
    home, seen = Home(), []

    def listener(device):
        free = []

        def try_lock():
            free.append(home.gate._lock.acquire(timeout=0.5))
            if free[0]:
                home.gate._lock.release()

        t = threading.Thread(target=try_lock)
        t.start(), t.join()
        seen.append((free, {home.gate.level(d) for d in PRODUCTS}))

    home.gate.listen(listener)
    home.gate.lock_all()
    assert len(seen) == len(PRODUCTS)
    assert all(free == [True] and levels == {Level.LOCKED} for free, levels in seen[:1])


def test_failed_save_is_tried_again():
    home, fail, saved = Home(), [True], []

    def save(protection):
        if fail[0]:
            raise ValueError("anything")
        saved.append(protection["lamp"].level)

    home.gate._save = save
    home.gate.lock("lamp")
    assert home.gate.save_error
    fail[0] = False
    home.gate.tick()
    assert saved == [Level.LOCKED] and home.gate.save_error is None
