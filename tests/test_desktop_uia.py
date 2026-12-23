from __future__ import annotations

import subprocess
import sys
import threading
import time
from _ctypes import COMError
from collections.abc import Callable

import pytest
from hidden_desktop import run_hidden

from neurox.desktop import uia
from neurox.desktop.types import Box, Element, Role

_WINDOW, _BUTTON, _TEXT, _EDIT, _COMBO, _LIST = 50032, 50000, 50020, 50004, 50003, 50008
_ITEM, _TAB, _PANE, _HEADER, _HEADER_ITEM = 50007, 50019, 50033, 50034, 50035
_KINDS = {
    **{_WINDOW: Role.OTHER, _BUTTON: Role.BUTTON, _TEXT: Role.TEXT, _EDIT: Role.EDIT, _COMBO: Role.COMBO},
    **{_LIST: Role.OTHER, _ITEM: Role.ITEM, _TAB: Role.TAB, _PANE: Role.OTHER},
    **{_HEADER: Role.OTHER, _HEADER_ITEM: Role.BUTTON},
}


def _tree(*rows: tuple[int, int, str], **changes: dict[int, object]) -> list[uia.Node]:
    """Satırlar (tür, üstünün sırası, ad); her öğenin kutusu ayrıdır, ilk satır pencerenin kendisidir."""
    nodes = []
    for index, (kind, parent, name) in enumerate(rows):
        fields = {field: values[index] for field, values in changes.items() if index in values}
        actionable = bool(fields.pop("actionable", kind in (_BUTTON, _EDIT, _COMBO, _ITEM, _TAB)))
        box = Box(0, index * 20, 100, index * 20 + 20)
        element = Element(**{"key": index, "role": _KINDS[kind], "name": name, "box": box, **fields})
        nodes.append(uia.Node(element, kind, parent, actionable))
    return nodes


def _kept(nodes: list[uia.Node], limit: int = 100) -> list[object]:
    return [element.key for element in uia.tidy(nodes, limit).elements]


def test_window_and_unnamed_containers_are_dropped_but_unnamed_buttons_stay():
    nodes = _tree(
        (_WINDOW, -1, "Program"), (_PANE, 0, ""), (_BUTTON, 1, ""), (_TEXT, 1, ""), (_TEXT, 1, "Durum")
    )
    assert _kept(nodes) == [2, 4]


def test_text_inside_the_thing_it_names_is_dropped():
    nodes = _tree(
        (_WINDOW, -1, "Program"),
        *((_BUTTON, 0, "&Kaydet"), (_TEXT, 1, "Kaydet")),
        *((_ITEM, 0, "rapor.docx, 12 KB"), (_TEXT, 3, "rapor.docx"), (_TEXT, 3, "yeni")),
    )
    assert _kept(nodes) == [1, 3, 5]


def test_content_of_a_tab_stays_even_if_it_repeats_the_tab_name_partly():
    nodes = _tree((_WINDOW, -1, "Program"), (_TAB, 0, "Genel ayarlar"), (_TEXT, 1, "Genel"))
    assert _kept(nodes) == [1, 2]


def test_same_name_in_the_same_place_is_listed_once_and_the_pressable_one_wins():
    place = Box(0, 0, 50, 20)
    nodes = _tree(
        (_WINDOW, -1, "Program"),
        *((_TEXT, 0, "Aç"), (_BUTTON, 0, "Aç"), (_TEXT, 0, "Aç")),
        box={1: place, 2: place, 3: place},
    )
    assert _kept(nodes) == [2]


def test_label_right_before_its_field_is_dropped():
    nodes = _tree(
        (_WINDOW, -1, "Program"),
        *(
            (_TEXT, 0, "Ad:"),
            (_EDIT, 0, "Ad"),
            (_TEXT, 0, "Şehir"),
            (_BUTTON, 0, "Tamam"),
            (_EDIT, 0, "Şehir"),
        ),
    )
    assert _kept(nodes) == [2, 3, 4, 5]


def test_parts_of_a_combo_box_are_dropped_but_its_choices_stay():
    nodes = _tree(
        (_WINDOW, -1, "Program"),
        *((_COMBO, 0, "Renk"), (_TEXT, 1, "Renk"), (_BUTTON, 1, "Aç"), (_EDIT, 1, "Renk")),
        *((_LIST, 1, ""), (_ITEM, 5, "Mavi")),
        actionable={2: True},
        value={1: "Mavi", 4: "Mavi"},
    )
    assert _kept(nodes) == [1, 6]


def test_header_container_is_dropped_but_columns_stay():
    nodes = _tree(
        (_WINDOW, -1, "Program"), (_HEADER, 0, ""), (_HEADER_ITEM, 1, "Boyut"), actionable={1: True, 2: True}
    )
    assert _kept(nodes) == [2]


def test_visible_elements_come_first_when_over_the_limit():
    nodes = _tree(
        (_WINDOW, -1, "Program"),
        *((_ITEM, 0, "bir"), (_ITEM, 0, "iki"), (_ITEM, 0, "üç"), (_ITEM, 0, "dört")),
        visible={1: False, 2: False},
    )
    reading = uia.tidy(nodes, 3)
    assert [element.name for element in reading.elements] == ["bir", "üç", "dört"]
    assert not reading.complete
    assert uia.tidy(nodes, 4).complete


def test_importing_the_module_does_not_load_comtypes():
    code = "import sys, neurox.desktop.uia; sys.exit('comtypes' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def _act(work: Callable[[], bool]) -> bool:
    automation = uia.Automation()
    automation._connected = object()  # type: ignore[assignment]
    element = Element(key=1, role=Role.BUTTON, name="Aç", box=Box(0, 0, 1, 1))
    return automation._act(lambda client, live, element: work(), None, element)


def test_press_that_never_returns_counts_as_done(monkeypatch):
    monkeypatch.setattr(uia, "PRESS_SECONDS", 0.1)
    release = threading.Event()
    start = time.monotonic()
    assert _act(release.wait)
    assert time.monotonic() - start < 1
    release.set()


@pytest.mark.parametrize(
    ("code", "done"),
    [(0x80131505, True), (0x80010108, True), (0x80040200, False), (0x80004005, False)],
    ids=["süre doldu", "program kapandı", "öğe kapalı", "genel hata"],
)
def test_com_errors_do_not_leak_out_of_a_press(code, done):
    def fail() -> bool:
        raise COMError(code - (1 << 32), "hata", (None,) * 5)

    assert _act(fail) is done


def test_remembered_elements_do_not_grow_without_bound(monkeypatch):
    monkeypatch.setattr(uia, "MAX_KNOWN", 3)
    automation = uia.Automation()
    automation._remember({key: (None, False) for key in "abc"})
    automation._remember({key: (None, False) for key in "ad"})
    assert list(automation._known) == ["c", "a", "d"]
    automation._remember({key: (None, False) for key in range(5)})  # son okunanların hepsi durur
    assert list(automation._known) == list(range(5))


# --- gizli masaüstünde gerçek pencereyle ----------------------------------------------------

_HEAD = """
import ctypes, sys, threading, time
import psutil
from neurox.desktop.types import Role
from neurox.desktop.uia import Automation

ui = Automation()

def names(window):
    return [element.name for element in ui.read(window).elements]

def find(name, window=form):
    return next(element for element in ui.read(window).elements if element.name == name)

def same(actual, wanted):
    assert actual == wanted, f"{actual!r} != {wanted!r}"

def eventually(check, wanted):
    until = time.monotonic() + 5
    while (actual := check()) != wanted and time.monotonic() < until:
        time.sleep(0.05)
    same(actual, wanted)

def refused(action):
    try:
        action()
    except ValueError as error:
        return str(error)
    raise AssertionError("ValueError beklendi")
"""


def _hidden(code: str) -> str:
    return run_hidden(_HEAD + code, form=True)


def test_form_is_read_with_values_and_without_the_password():
    output = _hidden("""
reading = ui.read(form)
assert reading.complete
found = {element.name: element for element in reading.elements}
same(names(form)[:4], ["Hazır", "Kaydet", "İletişim kutusu aç", "Kapalı düğme"])
assert "NeuroX form denemesi" not in found and "Kapat" not in found  # başlık çubuğu
roles = {"Hazır": Role.TEXT, "Kaydet": Role.BUTTON, "Otomatik güncelle": Role.CHECK, "Ad": Role.EDIT,
         "Renk": Role.COMBO, "Satır 1": Role.ITEM}
same({name: found[name].role for name in roles}, roles)
same((found["Ad"].value, found["Renk"].value), ("çığ öşü", "Kırmızı"))
same((found["Kaydet"].enabled, found["Kapalı düğme"].enabled), (True, False))
same((found["Kaydet"].checked, found["Kaydet"].selected, found["Kaydet"].expanded), (None, None, None))
same((found["Satır 5"].visible, found["Satır 6"].visible), (True, False))

secret = found["Parola"]
assert secret.password and "gizli123" not in repr(reading)
same((ui.value(secret.key), ui.set_value(secret.key, "yeni")), (None, False))
assert "soluk" in refused(lambda: ui.press(found["Kapalı düğme"].key))

limited = ui.read(form, limit=3)
same((len(limited.elements), limited.complete), (3, False))
took = []
for _ in range(10):
    start = time.perf_counter()
    ui.read(form)
    took.append((time.perf_counter() - start) * 1000)
print(f"okuma: en kısa {min(took):.0f} ms, en uzun {max(took):.0f} ms")
""")
    print(output)


def test_pressing_changes_the_form_and_keys_stay_the_same():
    _hidden("""
status, save, ask = (find(name) for name in ("Hazır", "Kaydet", "İletişim kutusu aç"))
for count in (1, 2):
    same(ui.press(save.key), True)
    eventually(lambda: ui.current(status.key).name, f"Kaydedildi: {count}")
same(find("Kaydet").key, save.key)
same(find("Kaydedildi: 2").key, status.key)

start = time.monotonic()
same(ui.press(ask.key), True)
assert time.monotonic() - start < 2
eventually(lambda: bool(_find("#32770", "Onay")), True)
dialog = _find("#32770", "Onay")
eventually(lambda: "Değişiklikler kaydedilsin mi?" in names(dialog), True)
assert "iletişim kutusu" in refused(lambda: ui.press(save.key))
same(ui.press(find("Evet", dialog).key), True)
eventually(lambda: ui.current(status.key).name, "Cevap: Yes")
same((ui.read(dialog).elements, ui.read(dialog).complete), ([], False))
""")


def test_check_box_combo_box_and_list_rows():
    _hidden("""
check = find("Otomatik güncelle")
same((check.checked, ui.press(check.key)), (False, True))
eventually(lambda: ui.current(check.key).checked, True)

color = find("Renk")
same((color.expanded, ui.press(color.key)), (False, True))
eventually(lambda: ui.current(color.key).expanded, True)
opened = ui.read(form)
assert opened.complete and [element.name for element in opened.elements].count("Kaydet") == 1
same(ui.press(find("Yeşil").key), True)
eventually(lambda: ui.current(color.key).value, "Yeşil")
same((ui.current(color.key).expanded, find("Renk").key), (False, color.key))

near, far = find("Satır 3"), find("Satır 25")
same((near.selected, ui.press(near.key)), (False, True))
eventually(lambda: ui.current(near.key).selected, True)
same((far.visible, ui.press(far.key)), (False, True))
eventually(lambda: ui.current(far.key).selected, True)
now = ui.current(far.key)
same((now.visible, ui.current(near.key).selected), (True, False))
same((ui.show(near.key), ui.current(near.key).visible), (True, True))

same((ui.scroll(near.key, -9), ui.scroll(near.key, -1), ui.scroll(near.key, 2)), (True, False, True))
same(ui.current(near.key).visible, False)
same(ui.scroll(find("Kaydet").key, 1), False)
same(ui.open(near.key), False)  # çift tıklama farenin işi
""")


def test_values_are_replaced_and_read_back():
    _hidden("""
name = find("Ad")
for text in ("Işıl Çağrı ĞÜŞİÖ ığüşöç", "", "son"):
    same(ui.set_value(name.key, text), True)
    same((ui.value(name.key), ui.current(name.key).value), (text, text))
color = find("Renk")
same((ui.set_value(color.key, "Mavi"), ui.current(color.key).value), (True, "Mavi"))
same((ui.set_value(color.key, "Mor"), ui.current(color.key).value), (False, "Mavi"))
same(ui.set_value(find("Kaydet").key, "olmaz"), False)

# Gizli masaüstünde hiçbir pencere önde değildir: odak istenmez, çağıran fareye döner.
start = time.monotonic()
same((ui.focus(name.key), ui.press(name.key), ui.focused()), (False, False, None))
assert time.monotonic() - start < 1
""")


def test_closed_window_and_unknown_keys_give_nothing():
    _hidden("""
save, name = find("Kaydet"), find("Ad")
user32 = ctypes.WinDLL("user32")
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
user32.IsWindow.argtypes = [ctypes.c_void_p]
user32.PostMessageW(form, 0x10, 0, 0)  # WM_CLOSE
eventually(lambda: bool(user32.IsWindow(form)), False)
reading = ui.read(form)
same((reading.elements, reading.complete), ([], False))
for key in (save.key, name.key, (form, 50000, (1, 2), 0)):
    same((ui.current(key), ui.value(key)), (None, None))
    same((ui.press(key), ui.open(key), ui.set_value(key, "x")), (False, False, False))
    same((ui.focus(key), ui.scroll(key, 1), ui.show(key)), (False, False, False))
""")


def test_frozen_program_does_not_block_the_caller():
    _hidden("""
save = find("Kaydet")
program = psutil.Process(_form.pid)
program.suspend()
try:
    start = time.monotonic()
    reading = ui.read(form)
    assert not reading.complete and time.monotonic() - start < 4, time.monotonic() - start
    start = time.monotonic()
    same((ui.current(save.key), time.monotonic() - start < 4), (None, True))
finally:
    program.resume()
eventually(lambda: ui.read(form).complete, True)
same(find("Kaydet").key, save.key)
""")


def test_works_from_a_single_threaded_apartment_and_without_a_writable_cache():
    _hidden("""
ole32 = ctypes.WinDLL("ole32")
same(ole32.CoInitializeEx(None, 2), 0)  # bu iş parçacığı artık tek parçacıklı bölmede

def spoil_cache():
    ole32.CoIncrementMTAUsage(ctypes.byref(ctypes.c_void_p()))
    sys.coinit_flags = 0
    import comtypes.client
    import comtypes.gen
    comtypes.gen.__path__ = []
    comtypes.client.gen_dir = "C:/Windows/boyle-bir-klasor-yok"

worker = threading.Thread(target=spoil_cache)
worker.start()
worker.join()
same(ui.press(find("Kaydet").key), True)
eventually(lambda: "Kaydedildi: 1" in names(form), True)
kind, detail = ctypes.c_int(), ctypes.c_int()
same(ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(detail)), 0)
assert kind.value in (0, 3), kind.value  # çağıranın COM kipi değişmedi
""")
