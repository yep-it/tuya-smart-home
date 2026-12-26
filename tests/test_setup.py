import json

import pytest
from PySide6.QtWidgets import QCheckBox, QLabel

from fakes import NAMES, PRODUCTS, device_infos
from smarthome.keys import KeyVault
from smarthome.store import Level, Store
from smarthome.ui.first_run import FirstRun, load_devices


def write_wizard_files(folder):
    (folder / "devices.json").write_text(json.dumps([
        {"id": d, "name": NAMES[d], "key": "k" * 16, "mac": "aa:bb:cc:00:00:01", "product_id": p, "sub": False}
        for d, p in PRODUCTS.items()]))
    (folder / "tinytuya.json").write_text(json.dumps({"apiKey": "ID", "apiSecret": "TOPSECRET", "apiRegion": "eu"}))
    (folder / "tuya-raw.json").write_text("{}")


@pytest.fixture
def folder(tmp_path):
    write_wizard_files(tmp_path)
    return tmp_path


@pytest.fixture
def first_run(folder, qtbot):
    store, vault = Store(folder), KeyVault(folder)
    devices, region = load_devices(store, vault)
    dialog = FirstRun(store, vault, devices, region)
    qtbot.addWidget(dialog)
    dialog.store, dialog.vault = store, vault
    return dialog


def test_asks_what_each_supplier_powers(first_run):
    assert set(first_run.links) == {"meter", "plug", "sw"}
    assert first_run.links["sw"].boxes["lamp"].isChecked()  # suggested
    assert not first_run.links["sw"].not_sure.isChecked()
    assert first_run.links["meter"].not_sure.isChecked() and first_run.links["plug"].not_sure.isChecked()


def test_finishing_saves_levels_links_and_keys(first_run, folder):
    first_run.links["plug"].boxes["heater"].click()
    first_run.finish()
    store = Store(folder)
    assert store.setup_done
    p = store.load_protection(list(PRODUCTS))
    assert {d: x.level for d, x in p.items()} == {
        "lamp": Level.LOCKED, "meter": Level.ASK, "heater": Level.NORMAL, "plug": Level.NORMAL, "sw": Level.NORMAL}
    assert (p["sw"].powers, p["plug"].powers, p["meter"].powers) == ({"lamp"}, {"heater"}, None)
    vault = KeyVault(folder)
    assert vault.load() == device_infos() and vault.region == "eu"


def test_not_sure_and_boxes_exclude_each_other(first_run):
    links = first_run.links["sw"]
    links.not_sure.click()
    assert not links.boxes["lamp"].isChecked() and links.powers() is None
    links.boxes["lamp"].click()
    assert not links.not_sure.isChecked() and links.powers() == {"lamp"}
    links.boxes["lamp"].click()
    assert links.powers() == set()


def test_nothing_is_saved_when_closed(first_run, folder):
    first_run.reject()
    assert not Store(folder).setup_done and KeyVault(folder).load() == []


def test_start_with_windows_is_off_until_chosen(first_run, folder):
    assert first_run.start_with_windows.isChecked() is False
    first_run.finish()
    assert Store(folder).settings.start_with_windows is False


def test_plain_key_files_stay_unless_ticked(first_run, folder):
    assert first_run.delete_files.isChecked() is False
    first_run.finish()
    assert (folder / "devices.json").exists() and (folder / "tinytuya.json").exists()


def test_ticked_deletes_only_the_three_files(first_run, folder):
    (folder / "notes.txt").write_text("keep")
    first_run.delete_files.setChecked(True)
    first_run.finish()
    names = {p.name for p in folder.iterdir()}
    assert not {"devices.json", "tinytuya.json", "tuya-raw.json"} & names
    assert {"notes.txt", "keys.bin", "protection.json"} <= names


def test_files_stay_if_the_keys_could_not_be_saved(first_run, folder, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(first_run.vault, "save", fail)
    first_run.delete_files.setChecked(True)
    first_run.finish()
    assert (folder / "devices.json").exists() and not Store(folder).setup_done
    assert "disk full" in first_run.problem.text()


def test_without_devices_it_explains_what_to_do(tmp_path, qtbot):
    store, vault = Store(tmp_path), KeyVault(tmp_path)
    dialog = FirstRun(store, vault, *load_devices(store, vault))
    qtbot.addWidget(dialog)
    text = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "Refresh device keys" in text
    assert dialog.findChildren(QCheckBox) == [dialog.start_with_windows]


def test_lost_key_file_is_replaced_from_the_wizard_files(folder):
    store, vault = Store(folder), KeyVault(folder)
    store.finish_setup()
    devices, region = load_devices(store, vault)
    assert len(devices) == 5 and region == "eu"
