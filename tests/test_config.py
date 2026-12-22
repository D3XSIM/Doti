import json

import pytest

from neurox.core.config import Settings, SettingsError


def on_disk():
    return json.loads(Settings.path().read_text(encoding="utf-8"))


def write(text, encoding="utf-8"):
    Settings.path().write_text(text, encoding=encoding)


def test_round_trip():
    settings = Settings.load()
    settings.models["claude"] = "m"
    settings.permissions.allow.append("Komut(dir)")
    settings.save()
    again = Settings.load()
    assert again.models == {"claude": "m"}
    assert again.permissions.allow == ["Komut(dir)"]


def test_file_saved_by_notepad_or_powershell_is_read():
    write('{"permissions": {"deny": ["Oku(Belgeler/Özel)"]}}', "utf-8-sig")
    assert Settings.load().permissions.deny == ["Oku(Belgeler/Özel)"]


@pytest.mark.parametrize(
    ("text", "hint"),
    [
        ("{bozuk", "JSON"),
        ('{"permissions": {"Deny": ["Oku(x)"]}}', "permissions.Deny"),
        ('{"local_only_dir": ["x"]}', "local_only_dir"),
    ],
)
def test_broken_file_never_turns_into_empty_rules(text, hint):
    write(text)
    for _ in range(2):  # ikinci açılış da boş kurallarla başlamamalı
        with pytest.raises(SettingsError, match=hint):
            Settings.load()
    assert Settings.path().read_text(encoding="utf-8") == text


def test_wrong_encoding_is_reported():
    write('{"compat_base_url": "ş"}', "cp1254")
    with pytest.raises(SettingsError, match="UTF-8"):
        Settings.load()


def test_rules_added_by_hand_survive_a_save():
    Settings(local_model="qwen3.5-9b").save()
    running = Settings.load()
    edited = on_disk()
    edited["permissions"]["deny"] = ["Oku(Belgeler/Özel)"]
    edited["permissions"]["allow"] = ["Komut(dir)"]
    edited["local_only_dirs"] = ["Belgeler/Özel"]
    edited["models"] = {"openai": "a"}
    write(json.dumps(edited))
    running.thinking = True
    running.permissions.allow.append("Komut(git status)")
    running.models["claude"] = "b"
    running.save()
    after = on_disk()
    assert after["permissions"] == {
        "allow": ["Komut(dir)", "Komut(git status)"],
        "ask": [],
        "deny": ["Oku(Belgeler/Özel)"],
    }
    assert after["local_only_dirs"] == ["Belgeler/Özel"]
    assert after["models"] == {"openai": "a", "claude": "b"}
    assert after["thinking"] is True


def test_save_does_not_overwrite_a_file_it_cannot_read():
    running = Settings.load()
    write("{bozuk")
    running.thinking = True
    with pytest.raises(SettingsError):
        running.save()
    assert Settings.path().read_text(encoding="utf-8") == "{bozuk"


def test_locked_file_is_a_settings_error(monkeypatch):
    def fail(*_args):
        raise PermissionError(13, "erişim yok")

    monkeypatch.setattr("pathlib.Path.replace", fail)
    with pytest.raises(SettingsError, match="erişim yok"):
        Settings().save()
