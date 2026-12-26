import json

import pytest

from smarthome.keys import DeviceInfo, KeyVault, import_wizard_files, wizard_files

SECRET = "TESTKEY-0123456789"


def info(**kw):
    base = dict(id="dev1", name="Heater", key=SECRET, mac="aa:bb:cc:dd:ee:ff", product_id="p1", sub=False)
    return DeviceInfo(**{**base, **kw})


def test_round_trip(tmp_path):
    vault = KeyVault(tmp_path)
    vault.save([info()], region="eu")
    loaded = KeyVault(tmp_path)
    assert loaded.load() == [info()]
    assert loaded.region == "eu"


def test_key_is_not_readable_in_the_file(tmp_path):
    KeyVault(tmp_path).save([info()], region="eu")
    for path in tmp_path.iterdir():
        assert SECRET.encode() not in path.read_bytes()


def test_key_is_not_in_repr(tmp_path):
    vault = KeyVault(tmp_path)
    vault.save([info()], region="eu")
    assert SECRET not in repr(vault) + repr(info()) + str(info())


@pytest.mark.parametrize("content", [None, b"", b"garbage"])
def test_missing_or_damaged_vault_is_empty(tmp_path, content):
    vault = KeyVault(tmp_path)
    if content is not None:
        vault.path.write_bytes(content)
    assert vault.load() == []


def write_wizard(folder):
    (folder / "devices.json").write_text(json.dumps([
        {"id": "dev1", "name": "Heater", "key": SECRET, "mac": "AA:BB:CC:DD:EE:FF",
         "product_id": "p1", "sub": False, "category": "qn"},
        {"id": "nokey", "name": "Door sensor", "key": "", "mac": "", "product_id": "p2", "sub": True},
    ]), encoding="utf-8")
    (folder / "tinytuya.json").write_text(json.dumps(
        {"apiKey": "ID", "apiSecret": "TOPSECRET", "apiRegion": "eu", "apiDeviceID": "dev1"}))
    (folder / "tuya-raw.json").write_text("{}")


def test_import_reads_devices_and_region_and_deletes_nothing(tmp_path):
    write_wizard(tmp_path)
    before = sorted(p.name for p in tmp_path.iterdir())
    devices, region = import_wizard_files(tmp_path)
    assert devices[0] == info()
    assert [d.supported for d in devices] == [True, False]
    assert region == "eu"
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_import_without_files(tmp_path):
    assert import_wizard_files(tmp_path) == ([], None)


def test_wizard_files_lists_only_the_three(tmp_path):
    write_wizard(tmp_path)
    (tmp_path / "history.db").write_text("keep")
    (tmp_path / "snapshot.json").write_text("keep")
    assert sorted(p.name for p in wizard_files(tmp_path)) == ["devices.json", "tinytuya.json", "tuya-raw.json"]
