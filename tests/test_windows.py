import pytest
from PySide6.QtGui import QKeySequence

from fakes import make_engine
from smarthome.app import HotkeyActions
from smarthome.store import Level
from smarthome.winapi import Autostart, Hotkeys, SingleInstance, parse_keys


@pytest.mark.parametrize("text, result", [
    ("Ctrl+Alt+L", (0x3, ord("L"))), ("Ctrl+Shift+F5", (0x6, 0x74)), ("Meta+Alt+1", (0x9, ord("1"))),
    ("L", None), ("Shift+L", None), ("", None), ("Ctrl+Alt+Home", None),
])
def test_parse_keys(text, result):
    assert parse_keys(QKeySequence(text).toString()) == result


class FakeRegistrar:
    def __init__(self, taken=()):
        self.taken, self.active = set(taken), {}

    def register(self, number, modifiers, key):
        if (modifiers, key) in self.taken or (modifiers, key) in self.active.values():
            return False
        self.active[number] = (modifiers, key)
        return True

    def unregister(self, number):
        self.active.pop(number, None)


def test_hotkeys(qapp):
    pressed = []
    registrar = FakeRegistrar(taken={(0x3, ord("X"))})
    keys = Hotkeys(pressed.append, registrar)
    assert keys.set("plug", "Ctrl+Alt+P") == ""
    assert "already used" in keys.set("sw", "Ctrl+Alt+X")
    assert "already used" in keys.set("sw", "Ctrl+Alt+P")
    assert "Ctrl, Alt or Windows" in keys.set("sw", "Shift+P")
    keys.pressed(next(iter(registrar.active)))
    assert pressed == ["plug"]
    assert keys.set("plug", "Ctrl+Alt+Q") == "" and list(registrar.active.values()) == [(0x3, ord("Q"))]
    assert keys.set("plug", "") == "" and registrar.active == {}


def test_failed_new_hotkey_keeps_the_old_one(qapp):
    registrar = FakeRegistrar(taken={(0x3, ord("X"))})
    keys = Hotkeys(lambda d: None, registrar)
    keys.set("plug", "Ctrl+Alt+P")
    keys.set("plug", "Ctrl+Alt+X")
    assert list(registrar.active.values()) == [(0x3, ord("P"))]


@pytest.fixture
def engine(tmp_path, qapp):
    e = make_engine(tmp_path)
    yield e
    e.stop()


def test_hotkey_switches_a_device(engine):
    engine.links["plug"].connect(engine.clock, d1=True)
    HotkeyActions(engine).toggle("plug")
    assert engine.links["plug"].sent == [{"1": False}]
    assert not engine.activity.entries()  # logged when the device answers


def test_hotkey_for_a_locked_device_is_refused(engine, qtbot):
    engine.links["lamp"].connect(engine.clock, d20=True)
    with qtbot.waitSignal(engine.message) as told:
        HotkeyActions(engine).toggle("lamp")
    assert "locked" in told.args[0] and engine.links["lamp"].sent == []


def test_hotkey_does_nothing_when_the_state_is_not_known(engine, qtbot):
    link = engine.links["plug"]
    with qtbot.waitSignal(engine.message):
        HotkeyActions(engine).toggle("plug")
    link.connect(engine.clock, d1=True)
    HotkeyActions(engine).toggle("plug")
    HotkeyActions(engine).toggle("plug")  # still working on the first one
    assert link.sent == [{"1": False}]


def test_second_start_opens_the_first_window(qapp, qtbot):
    opened = []
    first = SingleInstance("smart-home-test", lambda: opened.append(1))
    assert first.is_first
    second = SingleInstance("smart-home-test", lambda: None)
    assert not second.is_first
    qtbot.waitUntil(lambda: opened == [1])
    first.close()


class FakeRegistry(dict):
    def write(self, name, value):
        self[name] = value

    def delete(self, name):
        self.pop(name, None)


def test_autostart(qapp):
    registry = FakeRegistry()
    a = Autostart(registry, r"C:\Apps\Smart Home\Smart Home.exe")
    a.set(True)
    assert registry == {"Smart Home": r'"C:\Apps\Smart Home\Smart Home.exe" --hidden'}
    a.set(False)
    assert registry == {}


def test_each_data_folder_has_its_own_stable_name(tmp_path):
    from smarthome.app import instance_name
    assert instance_name(tmp_path) == instance_name(tmp_path / "x" / "..")
    assert instance_name(tmp_path) != instance_name(tmp_path / "other")
    assert instance_name(tmp_path / "a").endswith(__import__("hashlib").sha256(
        str((tmp_path / "a").resolve()).lower().encode()).hexdigest()[:16])


@pytest.mark.parametrize("wanted, registry", [
    (True, {"Smart Home": '"new.exe" --hidden'}), (False, {"Smart Home": '"old.exe" --hidden'})])
def test_start_with_windows_follows_the_version_in_use(tmp_path, wanted, registry):
    from smarthome.app import refresh_autostart
    from smarthome.store import Store
    store = Store(tmp_path)
    store.settings.start_with_windows = wanted
    entries = FakeRegistry({"Smart Home": '"old.exe" --hidden'})
    refresh_autostart(store, Autostart(entries, "new.exe"))
    assert entries == registry
