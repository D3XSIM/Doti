"""Numaralama, hedef doğrulama, işlemler ve yasaklar. Hepsi sahte masaüstünde."""

import threading
from dataclasses import replace

import pytest
from fake_desktop import World, element, window

from neurox.desktop import session
from neurox.desktop.rules import is_foreign, refuse_field, refuse_secret, risk_of
from neurox.desktop.session import crop, describe, difference
from neurox.desktop.types import Box, Halted, Picture, Role, TextLine
from neurox.tools.base import ToolError

STOP = threading.Event


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(session, "_POLL", 0.001)
    monkeypatch.setattr(session, "SETTLE_SECONDS", 0.02)


def many(prefix: str, count: int = 10):
    """Yazı tanımaya gerek kalmayacak kadar öğe."""
    return [element(f"{prefix}{i}", box=Box(i, 0, i + 5, 5)) for i in range(count)]


@pytest.fixture
def world():
    world = World(window(1, "Adsız - Not Defteri", "notepad.exe"), window(2, "Hesap Makinesi", "calc.exe"))
    world.elements[1] = [
        element("kaydet", "Kaydet"),
        element("alan", "Ad", Role.EDIT, value="Ali"),
        *many("n"),
    ]
    world.elements[2] = many("h")
    return world


# --- pencere seçme


def test_window_is_found_by_title_or_program(world):
    desktop = world.desktop()
    assert desktop.pick("not defteri").handle == 1
    assert desktop.pick("HESAP").handle == 2
    assert desktop.pick("notepad").handle == 1
    assert desktop.pick("calc.exe").handle == 2
    with pytest.raises(ToolError, match="Hesap Makinesi"):
        desktop.pick("excel")


def test_unnamed_window_is_the_last_used_not_what_the_user_brought_front(world):
    desktop = world.desktop()
    desktop.pick("hesap")
    world.front = 1  # kullanıcı bu arada Not Defteri'ne geçti
    assert desktop.pick().handle == 2


def test_new_front_window_becomes_the_target(world):
    desktop = world.desktop()
    desktop.pick("hesap")
    world.add(window(3, "Farklı kaydet", "notepad.exe"))
    assert desktop.pick().handle == 3


def test_neurox_and_terminals_are_never_picked(world):
    world.add(window(8, "NeuroX", "windowsterminal.exe"))
    world.add(window(9, "Komut İstemi", "cmd.exe"))
    world.own = {8}
    desktop = world.desktop()
    assert desktop.pick().handle in (1, 2)
    with pytest.raises(ToolError, match="adında açık pencere yok"):
        desktop.pick("neurox")
    with pytest.raises(ToolError, match="komut_calistir"):
        desktop.check_touchable(world.windows[9])


# --- okuma ve numaralar


def test_numbers_stay_the_same_between_reads(world):
    desktop = world.desktop()
    first = desktop.look(desktop.pick("not"))
    assert "1 düğme «Kaydet»" in first and "2 yazı alanı «Ad» = «Ali»" in first
    world.elements[1].insert(0, element("yeni", "Yeni"))
    second = desktop.look(desktop.pick("not"))
    assert "1 düğme «Kaydet»" in second and "13 düğme «Yeni»" in second


def test_search_finds_items_that_are_off_screen(world):
    world.elements[1].append(element("uzak", "Yazdır", box=Box(0, 0, 0, 0), visible=False))
    desktop = world.desktop()
    listing = desktop.look(desktop.pick("not"))
    assert "Yazdır" not in listing and "görünmeyen 1 öğe" in listing
    assert "Yazdır" in desktop.look(desktop.pick("not"), "YAZDIR")
    assert "geçen öğe yok" in desktop.look(desktop.pick("not"), "faks")


def test_long_list_is_cut_and_the_rest_cannot_be_pressed(world):
    world.elements[1] = many("oge", 400)
    desktop = world.desktop()
    listing = desktop.look(desktop.pick("not"))
    assert "250 öğe daha var" in listing
    assert desktop.item(150)
    with pytest.raises(ToolError, match="numaralı öğe yok"):
        desktop.item(151)


def test_poor_window_is_also_read_from_its_picture(world):
    world.elements[1] = [element("tamam", "Tamam")]
    world.lines = [TextLine("Bağlantı kesildi", Box(20, 40, 90, 50)), TextLine("TAMAM", Box(10, 10, 30, 20))]
    desktop = world.desktop()
    listing = desktop.look(desktop.pick("not"))
    assert "yazı «Bağlantı kesildi»" in listing
    assert listing.count("amam") == 1  # öğe olarak zaten var


def test_dialog_is_read_instead_of_the_window_it_blocks(world):
    world.add(window(5, "Kaydedilsin mi?", "notepad.exe"), element("evet", "Evet"))
    world.dialogs[1] = 5
    listing = world.desktop().look(world.windows[1])
    assert "«Kaydedilsin mi?»" in listing and "«Evet»" in listing and "cevaplanmadan" in listing


def test_minimized_window_says_what_to_do(world):
    world.windows[1] = replace(world.windows[1], minimized=True)
    with pytest.raises(ToolError, match="one_getir"):
        world.desktop().look(world.windows[1])


def test_password_value_is_not_shown():
    text = describe(element("p", "Parola", Role.EDIT, password=True))
    assert "kullanıcı doldurur" in text


# --- basma


def test_press_reports_what_changed(world):
    world.elements[1].append(element("durum", "Hazır", Role.TEXT))
    world.on_press["kaydet"] = lambda: world.change("durum", name="Kaydedildi")
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    outcome = desktop.press(1, "sol", STOP())
    assert ("bas", "kaydet") in world.log and not any(step[0] in ("tık", "öne") for step in world.log)
    assert "Kaydedildi" in outcome.text and "önce: yazı «Hazır»" in outcome.text


def test_item_that_became_something_else_is_not_pressed(world):
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    world.change("kaydet", name="Sil")
    with pytest.raises(ToolError, match="Sil"):
        desktop.press(1, "sol", STOP())
    assert not world.log
    desktop.press(1, "sol", STOP())  # yeni hâli gösterildi, model yine de istiyor
    assert ("bas", "kaydet") in world.log


def test_unseen_change_during_an_action_is_not_accepted(world):
    """Listede kesildiği için modele gösterilmeyen değişiklik, gösterilmiş sayılmaz."""
    world.elements[1] = many("oge", 200)
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    desktop.look(desktop.pick("not"), "oge199")

    def rename():
        for i in range(200):
            world.change(f"oge{i}", name=f"Yeni {i}")

    world.on_press["oge0"] = rename
    desktop.press(1, "sol", STOP())
    with pytest.raises(ToolError, match="değişmiş"):
        desktop.press(200, "sol", STOP())


@pytest.mark.parametrize("gone", [True, False])
def test_missing_or_disabled_item(world, gone):
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    if gone:
        del world.elements[1][0]
    else:
        world.change("kaydet", enabled=False)
    with pytest.raises(ToolError, match="artık yok" if gone else "soluk"):
        desktop.press(1, "sol", STOP())


def test_mouse_is_used_when_the_item_has_no_method(world):
    world.patterns = False
    world.front = 2
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    desktop.press(1, "cift", STOP())
    assert world.log[-2:] == [("öne", 1), ("tık", (20, 15), "sol", 2)]


def test_right_click_always_uses_the_mouse(world):
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    desktop.press(1, "sag", STOP())
    assert world.log == [("tık", (20, 15), "sag", 1)]


def test_covered_item_is_not_clicked(world):
    world.patterns = False
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    world.window_at = lambda _point: 2
    with pytest.raises(ToolError, match="altında"):
        desktop.press(1, "sol", STOP())
    assert not any(step[0] == "tık" for step in world.log)


def test_text_seen_in_the_picture_is_clicked_only_if_it_still_looks_the_same(world):
    world.elements[1] = []
    world.lines = [TextLine("Yeniden dene", Box(20, 40, 90, 50))]
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    desktop.press(1, "sol", STOP())
    assert world.log == [("tık", (55, 45), "sol", 1)]
    world.pixel = b"\xff\xff\xff\xff"
    with pytest.raises(ToolError, match="değişmiş"):
        desktop.press(1, "sol", STOP())


def test_new_dialog_is_listed(world):
    def ask():
        world.add(window(5, "Emin misin?", "notepad.exe", pid=1), element("evet", "Evet"))
        world.dialogs[1] = 5

    world.on_press["kaydet"] = ask
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    text = desktop.press(1, "sol", STOP()).text
    assert "Şimdiki pencere" in text and "«Evet»" in text
    assert desktop.pick().handle == 5


def test_other_programs_window_is_named_but_not_read(world):
    def leak():
        world.add(window(7, "Kasa", "keepass.exe"), element("gizli", "banka parolası"))

    world.on_press["kaydet"] = leak
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    text = desktop.press(1, "sol", STOP()).text
    assert "«Kasa» (keepass.exe)" in text and "banka parolası" not in text


def test_users_other_window_of_the_same_program_is_not_mistaken_for_a_result(world):
    world.add(window(6, "Kullanıcının notu", "notepad.exe", pid=1), element("x", "özel"))
    desktop = world.desktop()
    desktop.look(desktop.pick("adsız"))
    assert "görünür bir değişiklik olmadı" in desktop.press(1, "sol", STOP()).text


def test_closed_window_is_reported(world):
    world.on_press["kaydet"] = lambda: world.close(1)
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    assert "Pencere kapandı" in desktop.press(1, "sol", STOP()).text


def test_window_behind_an_answered_dialog_is_shown(world):
    def answer():
        world.close(5)
        del world.dialogs[1]
        world.change("kaydet", name="Kaydedildi")

    world.add(window(5, "Emin misin?", "notepad.exe", pid=1), element("evet", "Evet"))
    world.dialogs[1] = 5
    world.on_press["evet"] = answer
    desktop = world.desktop()
    desktop.look(desktop.pick("adsız"))
    text = desktop.press(1, "sol", STOP()).text
    assert "Pencere kapandı. Şimdiki pencere" in text and "«Kaydedildi»" in text
    assert desktop.pick().handle == 1


# --- yazma, tuş, kaydırma


@pytest.mark.parametrize(("clear", "want"), [(True, "Veli"), (False, "AliVeli")])
def test_field_is_filled_without_the_keyboard(world, clear, want):
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    outcome = desktop.write("Veli", world.windows[1], desktop.item(2), clear, False, STOP())
    assert world.log == [("değer", "alan", want)]
    assert f"«{want}»" in outcome.text


def test_field_without_a_method_is_typed_into(world):
    world.patterns = False
    world.front = 2
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    desktop.write("Veli", world.windows[1], desktop.item(2), True, True, STOP())
    assert world.log == [("öne", 1), ("tuş", "ctrl+a"), ("tuş", "delete"), ("yaz", "Veli"), ("tuş", "enter")]


def test_text_that_did_not_arrive_is_not_called_written(world):
    world.patterns = False
    desktop = world.desktop()
    desktop.look(desktop.pick("not"))
    world.find = lambda _key: None if world.log and world.log[-1][0] == "yaz" else World.find(world, _key)
    world.value = lambda _key: "Ali"
    assert (
        "tam görünmüyor"
        in desktop.write("Veli", world.windows[1], desktop.item(2), False, False, STOP()).text
    )


def test_keyboard_is_not_used_in_a_password_field(world):
    world.elements[1].append(element("gizli", "Şifre", Role.EDIT, password=True))
    world.focus_key = "gizli"
    desktop = world.desktop()
    for act in (
        lambda: desktop.write("abc", world.windows[1], None, False, False, STOP()),
        lambda: desktop.keys("a", world.windows[1], STOP()),
    ):
        with pytest.raises(ToolError, match="parola"):
            act()
    assert not world.log


@pytest.mark.parametrize("keys", ["enter", "boşluk"])
def test_risky_button_is_not_pressed_with_the_keyboard(world, keys):
    world.elements[1].append(element("al", "Satın al"))
    world.focus_key = "al"
    desktop = world.desktop()
    with pytest.raises(ToolError, match="tikla"):
        desktop.keys(keys, world.windows[1], STOP())
    desktop.keys("tab", world.windows[1], STOP())
    assert world.log == [("tuş", "tab")]


def test_password_field_is_refused_before_the_window_is_touched(world):
    world.elements[1].append(element("gizli", "Gizli", Role.EDIT, password=True))
    world.front = 2
    desktop = world.desktop()
    desktop.look(world.windows[1])
    number = next(n for n, s in desktop._shown.items() if s.element.key == "gizli")
    with pytest.raises(ToolError, match="parola"):
        desktop.write("x", world.windows[1], desktop.item(number), True, False, STOP())
    assert world.log == []


def test_typing_stops_when_another_window_comes_front(world):
    desktop = world.desktop()
    work = session._Work(desktop, world.windows[1], STOP())
    work.type("bir")
    world.front = 2
    with pytest.raises(Halted, match="başka bir pencere"):
        work.check()


@pytest.mark.parametrize("cause", ["stop", "game"])
def test_stop_and_games_are_checked_before_every_step(world, cause):
    stop = STOP()
    work = session._Work(world.desktop(), world.windows[1], stop)
    if cause == "stop":
        stop.set()
    else:
        world.game = "FACEIT açık"
    with pytest.raises(Halted):
        work.type("bir")
    assert not world.log


def test_window_that_cannot_come_front_gets_no_input(world):
    world.can_activate = False
    world.front = 2
    with pytest.raises(ToolError, match="öne getirilemedi"):
        world.desktop().keys("ctrl+s", world.windows[1], STOP())
    assert world.log == [("öne", 1), ("dürt",), ("öne", 1)]


def test_scroll_prefers_the_items_own_method(world):
    desktop = world.desktop()
    outcome = desktop.scroll("asagi", 2, world.windows[1], None, STOP())
    assert [step[0] for step in world.log] == ["kaydır"] and "Pencerenin yeni hâli" in outcome.text
    world.patterns = False
    desktop.scroll("yukari", 1, world.windows[1], None, STOP())
    assert world.log[-1] == ("tekerlek", (100, 50), -5)


# --- yasaklar


def test_nothing_works_while_a_game_is_running(world):
    world.game = "oyun açık (cs2.exe)"
    desktop = world.desktop()
    for act in (desktop.open_windows, desktop.pick, desktop.current):
        with pytest.raises(ToolError, match=r"cs2\.exe"):
            act()


@pytest.mark.parametrize(
    ("program", "why"),
    [("cmd.exe", "komut"), ("consent.exe", "yönetici izni"), ("searchhost.exe", "uygulama_ac")],
)
def test_untouchable_programs(world, program, why):
    with pytest.raises(ToolError, match=why):
        world.desktop().check_touchable(window(9, "x", program))


def test_elevated_and_own_windows_are_refused(world):
    world.elevated, world.own = {1}, {2}
    with pytest.raises(ToolError, match="yönetici olarak"):
        world.desktop().check_touchable(world.windows[1])
    with pytest.raises(ToolError, match="kendi penceresi"):
        world.desktop().check_touchable(world.windows[2])


FORM = window(1, "Form")
EXPLORER = window(1, "Belgeler", "explorer.exe")


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("Parola", "abc"),
        ("ŞİFRENİZ", "abc"),
        ("Kart numarası", "123"),
        ("Card number", "123"),
        ("CVV", "123"),
        ("IBAN", "TR"),
        ("Terminal 1, powershell", "dir"),
    ],
)
def test_secret_and_command_fields_are_refused(field, text):
    with pytest.raises(ToolError):
        refuse_secret(text, field, FORM)


def test_card_number_is_refused_when_the_field_is_unknown():
    card = "4242 4242 4242 4242"  # ödeme servislerinin herkese açık deneme numarası
    with pytest.raises(ToolError, match="ödeme"):
        refuse_secret(card, "", FORM, known=False)
    refuse_secret("4242 4242 4242 4241", "", FORM, known=False)  # denetim basamağı tutmuyor
    refuse_secret("Sicil: 1234", "Not", FORM)


def test_editor_with_a_terminal_needs_a_known_field():
    editor = window(1, "main.py", "code.exe")
    with pytest.raises(ToolError, match="komut"):
        refuse_secret("dir", "", editor, known=False)
    refuse_secret("x = 1", "main.py", editor)


def test_enter_does_not_run_what_was_pasted_into_the_address_bar(world):
    world.windows[1] = window(1, "Belgeler", "explorer.exe")
    world.elements[1].append(element("adres", "Adres Çubuğu", Role.EDIT, value="cmd /c calc"))
    world.focus_key = "adres"
    with pytest.raises(ToolError, match="klasör"):
        world.desktop().keys("enter", world.windows[1], STOP())
    world.desktop().keys("esc", world.windows[1], STOP())
    assert world.log == [("tuş", "esc")]


@pytest.mark.parametrize("key", ["evet", "aynı yerde başka anahtar"])
def test_dialog_inside_its_owners_tree_is_listed_once(world, key):
    world.add(window(5, "Emin misin?", "notepad.exe"), element("evet", "Evet"))
    world.elements[1].append(element(key, "Evet"))
    world.owned[1] = [5]
    assert world.desktop().look(world.windows[1]).count("«Evet»") == 1


def test_address_bar_and_run_dialog_do_not_run_commands(tmp_path):
    with pytest.raises(ToolError, match="klasör"):
        refuse_secret("cmd /c calc", "Adres Çubuğu", EXPLORER)
    refuse_secret(str(tmp_path), "Adres Çubuğu", EXPLORER)
    with pytest.raises(ToolError, match="komut"):
        refuse_secret("calc", "Aç:", window(1, "Çalıştır", "explorer.exe", class_name="#32770"))


def test_only_fields_can_be_written_to():
    with pytest.raises(ToolError, match="yazı alanı değil"):
        refuse_field("a", element("k", "Kaydet"), FORM, seen=False)
    refuse_field("a", element("k", "arama kutusu", Role.TEXT), FORM, seen=True)
    with pytest.raises(ToolError, match="parola"):
        refuse_field("a", element("k", "Giriş", Role.EDIT, password=True), FORM, seen=False)


@pytest.mark.parametrize(
    ("name", "risky", "grave"),
    [
        ("Satın Al", True, True),
        ("ÖDEME YAP", True, True),
        ("Öde", True, True),
        ("Buy now", True, True),
        ("Sil", True, False),
        ("Gönder", True, False),
        ("Kaydetme", True, False),
        ("Kaydet", False, False),
        ("Modeli seç", False, False),
        ("Yedi", False, False),
        ("Silindir çiz", False, False),
    ],
)
def test_risky_names(name, risky, grave):
    reason, is_grave = risk_of(FORM, name)
    assert (bool(reason), is_grave) == (risky, grave)


def test_risky_places_and_keys():
    assert risk_of(EXPLORER, keys="shift+delete")[1]
    for keys in ("delete", "ctrl+d"):
        reason, grave = risk_of(EXPLORER, keys=keys)
        assert "siler" in reason and not grave
    assert risk_of(FORM, keys="delete") == ("", False)
    assert risk_of(window(1, "Kayıt Defteri Düzenleyicisi", "regedit.exe"), "Tamam")[1]
    assert risk_of(EXPLORER, "kur.bat", opens=True)[0] and not risk_of(EXPLORER, "kur.bat")[0]


def test_foreign_windows():
    assert is_foreign(window(1, "Haber", "msedge.exe")) and is_foreign(
        window(1, "x", class_name="Chrome_WidgetWin_1")
    )
    assert not is_foreign(FORM)


# --- görüntü


def test_crop_and_difference():
    pixels = b"".join(bytes([x, y, 0, 255]) for y in range(4) for x in range(5))
    picture = Picture(pixels, Box(100, 50, 105, 54))
    part = crop(picture, Box(101, 51, 103, 60))
    assert part.box == Box(101, 51, 103, 54)
    assert [tuple(part.pixels[i : i + 2]) for i in range(0, len(part.pixels), 4)] == [
        (1, 1), (2, 1), (1, 2), (2, 2), (1, 3), (2, 3)
    ]  # fmt: skip
    assert difference(part, part) == 0
    changed = Picture(b"\x09" * 4 + part.pixels[4:], part.box)
    assert difference(part, changed) == pytest.approx(1 / 6)
    assert difference(part, crop(picture, Box(100, 50, 102, 53))) == 1


def test_found_place_gets_a_number(world):
    desktop = world.desktop()
    picture, _ = desktop.photograph(desktop.pick("not"))
    number = desktop.add_found(world.windows[1], picture, "mavi düğme", (100, 200, 300, 400))
    assert desktop.item(number).element.box == Box(20, 20, 60, 40)
    assert desktop.add_found(world.windows[1], picture, "yok", (5, 5, 5, 5)) is None
