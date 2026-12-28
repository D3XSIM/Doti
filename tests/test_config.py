import json
import msvcrt
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from doti import __version__
from doti.core import language
from doti.core.config import Settings, SettingsError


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


def test_saving_keeps_the_language_being_spoken():
    language.use("tr")
    terminal = Settings.load()
    language.use("tr")
    window = Settings.load()
    window.language = "de"
    window.save()
    terminal.thinking = False
    terminal.save()
    assert language.current() == "tr" and Settings.read().language == "de"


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


def test_file_busy_for_a_moment_is_waited_for(monkeypatch):
    settings = Settings()
    settings.save()
    settings.max_steps = 8
    for name, action in (("read_text", Settings.load), ("replace", settings.save)):
        real, busy = getattr(Path, name), [True] * 3

        def once_free(*args, real=real, busy=busy, **options):
            if busy:
                busy.pop()
                raise PermissionError(13, "erişim yok")
            return real(*args, **options)

        with monkeypatch.context() as patch:
            patch.setattr(Path, name, once_free)
            action()
    assert Settings.load().max_steps == 8


def test_unreadable_file_is_not_called_broken(monkeypatch):
    Settings().save()
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=PermissionError(13, "erişim yok")))
    with pytest.raises(SettingsError, match="erişim yok") as error:
        Settings.load()
    assert "sil" not in str(error.value)


def test_stuck_lock_is_explained(monkeypatch):
    monkeypatch.setattr(msvcrt, "locking", Mock(side_effect=OSError(36, "Resource deadlock avoided")))
    with pytest.raises(SettingsError, match="başka bir Doti penceresi"):
        Settings().save()


def test_two_programs_saving_together_keep_both_changes():
    code = (
        "import sys; from doti.core.config import Settings\n"
        "running = Settings.load(); print(flush=True); input()\n"
        "for number in range(20): running.permissions.deny.append(sys.argv[1] + str(number)); running.save()"
    )
    Settings().save()
    command = [sys.executable, "-c", code]
    programs = [
        subprocess.Popen([*command, name], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        for name in "ab"
    ]
    for program in programs:
        program.stdout.readline()
    for program in programs:
        program.stdin.write("\n")
        program.stdin.flush()
    for program in programs:
        program.communicate(timeout=60)
    assert [program.returncode for program in programs] == [0, 0]
    assert sorted(Settings.load().permissions.deny) == sorted(
        f"{name}{n}" for name in "ab" for n in range(20)
    )


# --- sürümler arası


def test_older_doti_can_read_the_file_until_a_new_setting_is_used():
    """3.0.0 tanımadığı alanı görünce açılmaz."""
    settings = Settings()
    settings.models["yerel"] = "a"
    settings.save()
    assert not {"theme", "auto_update", "version"} & on_disk().keys()
    settings.theme = "koyu"
    settings.save()
    assert on_disk()["theme"] == "koyu" and on_disk()["version"] == __version__
    settings.theme = "sistem"
    settings.save()
    assert not {"theme", "version"} & on_disk().keys() and Settings.load().theme == "sistem"


def test_language_of_a_newer_doti_does_not_stop_this_one():
    write(json.dumps({"version": "99.0.0", "language": "it", "max_steps": 5}))
    assert (Settings.load().language, Settings.load().max_steps) == ("", 5)
    write(json.dumps({"language": "it"}))
    with pytest.raises(SettingsError):
        Settings.load()


def test_settings_of_a_newer_doti_are_kept():
    write(json.dumps({"version": "99.0.0", "yeni": {"a": [1]}, "max_steps": 5}))
    settings = Settings.load()
    settings.max_steps = 6
    settings.save()
    settings.save()
    assert on_disk()["yeni"] == {"a": [1]}
    assert (on_disk()["version"], Settings.load().max_steps) == ("99.0.0", 6)


@pytest.mark.parametrize("version", ["", __version__, "0.1.0", "yeni", 99])
def test_mistyped_field_is_still_refused(version):
    write(json.dumps({"version": version, "permision": {"deny": ["Sil"]}}))
    with pytest.raises(SettingsError):
        Settings.load()


@pytest.mark.parametrize(
    ("wrong", "named"),
    [
        ({"permissions": {"deni": ["Sil"]}}, "deni"),
        ({"permision": {"deny": ["Sil"]}}, "permision"),
        ({"local_only_dir": ["C:/a"]}, "local_only_dir"),
    ],
)
def test_mistyped_protection_is_refused_even_in_a_newer_file(wrong, named):
    write(json.dumps({"version": "99.0.0"} | wrong))
    with pytest.raises(SettingsError, match=named):
        Settings.load()
