from __future__ import annotations

import subprocess
import sys
import threading
import time
from _ctypes import COMError
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace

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


@pytest.mark.parametrize(
    ("reported", "letter"),
    [("Alt+S", "s"), ("Alt, S", "s"), ("Ş", "s"), ("Alt, H, D, S", ""), ("Ctrl+S", ""), ("F5", ""), ("", "")],
)
def test_only_a_single_key_counts_as_a_shortcut_letter(reported, letter):
    assert uia._letter(reported) == letter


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


def test_a_click_goes_to_the_innermost_thing_that_can_be_pressed():
    nodes = _tree(
        *((_TEXT, 1, "Kaydet"), (_BUTTON, 2, "Kaydet"), (_ITEM, 3, "Satır"), (_WINDOW, -1, "Program"))
    )
    here = Box(0, 0, 100, 100)
    nodes = [replace(node, element=replace(node.element, box=here)) for node in nodes]
    text, button, row, window = nodes
    assert uia.pressed_at(nodes, (5, 5)) == 1
    elsewhere = replace(button, element=replace(button.element, box=Box(200, 0, 300, 20)))
    assert uia.pressed_at([text, elsewhere, row, window], (5, 5)) == 2  # sekmenin içeriği sekmeye basmaz
    assert uia.pressed_at([text, window], (5, 5)) == 0
    assert uia.pressed_at([replace(text, element=replace(text.element, name="")), window], (5, 5)) is None
    assert uia.pressed_at([window], (5, 5)) is None
    assert uia.pressed_at([], (5, 5)) is None


def test_columns_of_a_file_row_are_neither_listed_nor_pressed():
    """Ad sütununa yazmak dosyanın adını değiştirir; çift tıklama da satırın kendisine yapılmalı."""
    nodes = _tree(
        *(
            (_WINDOW, -1, "Aç"),
            (_ITEM, 0, "kur.bat"),
            (_EDIT, 1, "Ad"),
            (_EDIT, 1, "Not"),
            (_EDIT, 1, "Tarih"),
        )
    )
    values = ["", "", "kur.bat", "elle yazılan", "bugün"]
    nodes = [
        replace(
            node,
            element=replace(node.element, value=value, box=Box(0, 0, 50, 10)),
            actionable=index in (1, 2, 3),
        )
        for index, (node, value) in enumerate(zip(nodes, values, strict=True))
    ]
    window, row, name, note, date = nodes
    assert [e.name for e in uia.tidy(nodes, 9).elements] == ["kur.bat", "Not"]
    assert [uia.pressed_at([cell, row, window], (5, 5)) for cell in (name, note, date)] == [1, 0, 1]
    renaming = replace(name, element=replace(name.element, focused=True))
    assert uia.pressed_at([renaming, row, window], (5, 5)) == 0


def test_slow_documents_do_not_hide_the_rest_of_the_window(monkeypatch):
    early = uia.Reading([], False)

    def read(client, window, limit, deadline, stepwise, found):
        found.append(early)
        time.sleep(1)

    automation = uia.Automation()
    automation._connected = object()
    monkeypatch.setattr(automation, "_read", read)
    monkeypatch.setattr(uia, "READ_SECONDS", 0.4)
    monkeypatch.setattr(uia, "_has_open_list", lambda window: False)
    assert automation.read(1) is early


def test_parts_of_a_combo_box_belong_to_it_but_its_choices_do_not():
    combo, window = _tree((_COMBO, 1, "Renk"), (_WINDOW, -1, "Program"))
    for kind, wanted in ((_EDIT, 1), (_BUTTON, 1), (_ITEM, 0)):
        part = _tree((kind, 1, "Mavi"))[0]
        assert uia.pressed_at([part, combo, window], (5, 5)) == wanted, kind


@pytest.mark.parametrize(("front", "moved"), [(1, True), (5, True), (9, False), (None, False)])
def test_focus_of_a_store_app_compares_the_outer_windows(monkeypatch, front, moved):
    roots = {5: 1, 1: 1, 9: 9}  # 1: çerçeve, 5: onun içindeki asıl pencere
    fake = SimpleNamespace(GetAncestor=lambda window, _: roots.get(window), GetForegroundWindow=lambda: front)
    monkeypatch.setattr(uia, "_user32", fake)
    automation, asked = uia.Automation(), []
    live = SimpleNamespace(SetFocus=lambda: asked.append(True), CurrentHasKeyboardFocus=True)
    element = Element(key=(5, 0, "", 0), role=Role.EDIT, name="Ara", box=Box(0, 0, 1, 1))
    monkeypatch.setattr(automation, "_with", lambda key, work: work(None, live, element))
    assert automation.focus(element.key) is moved
    assert asked == [True] * moved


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
same(ui.is_at_start(name.key), True)
handle = ui._with(name.key, lambda client, live, element: live.CurrentNativeWindowHandle)
ctypes.WinDLL("user32").SendMessageW(ctypes.c_void_p(handle), 0x00B1, 0, 3)  # EM_SETSEL: hepsi seçili
same(ui.is_at_start(name.key), False)
ctypes.WinDLL("user32").SendMessageW(ctypes.c_void_p(handle), 0x00B1, 3, 3)
same((ui.is_at_start(name.key), ui.is_at_start(find("Kaydet").key)), (False, False))
color = find("Renk")
same((ui.set_value(color.key, "Mavi"), ui.current(color.key).value), (True, "Mavi"))
same((ui.set_value(color.key, "Mor"), ui.current(color.key).value), (False, "Mavi"))
same(ui.takes_text(color.key), False)  # yalnızca seçim yapılan liste
same([ui.choose(color.key, text) for text in ("yeşil", "KIR", "Mor")], ["Yeşil", "Kırmızı", None])
same(ui.current(color.key).value, "Kırmızı")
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


# Taşan satırlar, örtülen öğeler: denetimler bilerek birbirinin üstüne düşer.
_WINFORMS = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$form = New-Object Windows.Forms.Form; $form.Text = 'Örten form'; $form.ClientSize = '640,480'
$form.AutoScaleMode = 'None'
function Put($type, $text, $x, $y, $width, $height, $parent = $form) {
    $control = New-Object "Windows.Forms.$type"
    $control.Text = $text; $control.Location = "$x,$y"; $control.Size = "$width,$height"
    $parent.Controls.Add($control); $control
}
$log = Put Label 'olay yok' 10 450 600 20
$list = New-Object Windows.Forms.ListBox; $list.IntegralHeight = $false
$list.Location = '10,40'; $list.Size = '200,60'; $form.Controls.Add($list)
[void]$list.Items.AddRange((1..30 | ForEach-Object { "Satır $_" }))
$list.Add_SelectedIndexChanged({ $log.Text = "SEÇİLDİ: $($list.SelectedItem)" })
$twins = New-Object Windows.Forms.ListBox; $twins.Location = '10,370'; $twins.Size = '200,60'
[void]$twins.Items.AddRange(@('Adaş', 'Adaş', 'Adaş')); $form.Controls.Add($twins)
foreach ($name in 'Sil A', 'Sil B') {
    $button = Put Button $name 10 (100 + 24 * ($name -eq 'Sil B')) 200 24
    $button.Add_Click({ $log.Text = "BASILDI: $($this.Text)" })
}
$panel = Put Panel '' 300 40 250 100; $panel.AutoScroll = $true
1..10 | ForEach-Object { [void](Put Button "Kayıt $_" 5 (($_ - 1) * 30) 200 26 $panel) }
[void](Put Button 'Hepsini sil' 300 142 250 60)
[void](Put CheckBox 'Otomatik' 10 200 200 24)
$combo = Put ComboBox '' 10 260 200 24; $combo.AccessibleName = 'Şehir'
[void]$combo.Items.AddRange(@('Ankara', 'İzmir')); $combo.SelectedIndex = 0
$tabs = Put TabControl '' 10 300 250 60
foreach ($name in 'Genel', 'Gelişmiş') { $tabs.TabPages.Add($name) }
$slider = Put TrackBar '' 300 300 250 40; $slider.Maximum = 100; $slider.Value = 70
$slider.AccessibleName = 'Ses'
$menu = New-Object Windows.Forms.MenuStrip; $file = $menu.Items.Add('Dosya')
foreach ($name in 'Aç', 'Çıkış') {
    $file.DropDownItems.Add($name).Add_Click({ $log.Text = "MENÜ: $($this.Text)" })
}
$form.Controls.Add($menu)
[void]$form.ShowDialog()
"""
_WPF = r"""
Add-Type -AssemblyName PresentationFramework
$window = [Windows.Markup.XamlReader]::Parse(@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        Title="Örten form" Width="500" Height="460">
  <Canvas>
    <Button Canvas.Left="10" Canvas.Top="10" Width="150" Height="30" Content="Sade"/>
    <Button Canvas.Left="420" Canvas.Top="10" Width="60" Height="30" Content="Kı_sayollu"/>
    <Button Canvas.Left="10" Canvas.Top="50" Width="150" Height="30" Content="Resimli"/>
    <Image Canvas.Left="60" Canvas.Top="50" Width="50" Height="30" Stretch="Fill">
      <Image.Source><DrawingImage><DrawingImage.Drawing>
        <GeometryDrawing Brush="Red"><GeometryDrawing.Geometry>
          <RectangleGeometry Rect="0,0,50,30"/>
        </GeometryDrawing.Geometry></GeometryDrawing>
      </DrawingImage.Drawing></DrawingImage></Image.Source>
    </Image>
    <Button Canvas.Left="10" Canvas.Top="90" Width="150" Height="30" Content="Örtülü"/>
    <Button Canvas.Left="60" Canvas.Top="90" Width="50" Height="30" Content="Üstteki"/>
    <ScrollViewer Canvas.Left="200" Canvas.Top="10" Width="200" Height="80">
      <StackPanel>
        <Button Height="50" Content="Üst satır"/>
        <Button Height="20" Content="Orta satır"/>
        <Button Height="60" Content="Alt satır"/>
      </StackPanel>
    </ScrollViewer>
    <RichTextBox Canvas.Left="10" Canvas.Top="140" Width="400" Height="60" AutomationProperties.Name="Belge">
      <FlowDocument><Paragraph>Çığ düştü</Paragraph><Paragraph>ikinci</Paragraph></FlowDocument>
    </RichTextBox>
    <Slider Canvas.Left="10" Canvas.Top="220" Width="200" Maximum="100" Value="70"
            AutomationProperties.Name="Ses"/>
    <TextBox Name="plate" Canvas.Left="10" Canvas.Top="260" Width="200" AutomationProperties.Name="Plaka"/>
    <TreeView Canvas.Left="230" Canvas.Top="215" Width="200" Height="90">
      <TreeViewItem Header="Müşteriler" IsExpanded="True">
        <TreeViewItem Header="Ali"/><TreeViewItem Header="Veli"/><TreeViewItem Header="Ayşe"/>
      </TreeViewItem>
    </TreeView>
    <Button Canvas.Left="10" Canvas.Top="300" Width="150" Height="30" AutomationProperties.Name="Kapat"/>
    <TextBlock Canvas.Left="40" Canvas.Top="307" Text="Pencereyi kapat" IsHitTestVisible="False"/>
    <DataGrid Name="prices" Canvas.Left="10" Canvas.Top="345" Width="200" Height="70" IsReadOnly="True"
              AutomationProperties.Name="Fiyatlar"/>
    <ComboBox Canvas.Left="230" Canvas.Top="380" Width="150" AutomationProperties.Name="Boyut"
              IsEditable="True"/>
    <ComboBox Canvas.Left="230" Canvas.Top="320" Width="150" AutomationProperties.Name="Renk">
      <ComboBoxItem>Mavi</ComboBoxItem><ComboBoxItem>Yeşil</ComboBoxItem>
    </ComboBox>
  </Canvas>
</Window>
'@)
$table = New-Object Data.DataTable
foreach ($name in 'Ad', 'Fiyat') { [void]$table.Columns.Add($name) }
[void]$table.Rows.Add('Elma', '12')
$window.FindName('prices').ItemsSource = $table.DefaultView
$window.FindName('plate').Add_TextChanged({ $this.Text = $this.Text.ToUpper() })
[void]$window.ShowDialog()
"""


def _overlapping(form: str, code: str) -> str:
    opener = f"""
import ctypes, subprocess, time
from pathlib import Path
script = Path(__file__).with_name("form.ps1")
script.write_text({form!r}, encoding="utf-8-sig")
command = ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(script)]
subprocess.Popen(command, creationflags=0x08000000)
_find = ctypes.WinDLL("user32").FindWindowW
_find.restype = ctypes.c_void_p
until = time.monotonic() + 30
while not (form := _find(None, "Örten form")) and time.monotonic() < until:
    time.sleep(0.05)
assert form, "deneme penceresi açılmadı"
time.sleep(0.5)
"""
    timing = """
took = {"at": [], "is_at": []}

def timed(name, *arguments):
    start = time.perf_counter()
    result = getattr(ui, name)(*arguments)
    took[name].append((time.perf_counter() - start) * 1000)
    return result

def at(point):
    return timed("at", point)

def is_at(element, point=None):
    return timed("is_at", element.key, point or element.box.center)
"""
    ending = """
for name, times in took.items():
    middle = sorted(times)[len(times) // 2]
    print(f"{name}: ortanca {middle:.1f} ms, en uzun {max(times):.1f} ms, {len(times)} çağrı")
"""
    output = run_hidden(opener + _HEAD + timing + code + ending)
    print(output)
    return output


def test_partly_visible_row_is_pressed_only_inside_its_list():
    _overlapping(
        _WINFORMS,
        """
status, row = find("olay yok"), find("Satır 5")
same((row.visible, at(row.box.center).name), (True, "Sil A"))  # satırın ortası listenin dışında
same(is_at(row), False)
same(ui.press(row.key), True)
eventually(lambda: ui.current(status.key).name, "SEÇİLDİ: Satır 5")

from neurox.desktop import uia
handle = uia._user32.FindWindowExW(form, None, None, "Sil B")
row = find("Satır 2")
same(uia._click_message(handle, row.box), False)  # görünen bölümü yok, orada başka bir denetim var
time.sleep(0.2)
same(ui.current(status.key).name, "SEÇİLDİ: Satır 5")

same(ui.press(find("Dosya").key), True)
eventually(lambda: "Aç" in names(form), True)
item = find("Aç")
same((at(item.box.center).key, is_at(item)), (item.key, True))
same(is_at(find("Satır 1"), item.box.center), False)
same(ui.press(item.key), True)
eventually(lambda: ui.current(status.key).name, "MENÜ: Aç")
""",
    )


def test_what_a_click_at_a_point_would_press():
    _overlapping(
        _WINFORMS,
        """
fresh = Automation()
place = find("Kayıt 1").box.center
first = fresh.at(place)
same((first.name, first.role), ("Kayıt 1", Role.BUTTON))
same((fresh.current(first.key).name, find("Kayıt 1").key), ("Kayıt 1", first.key))  # okumadan da aynı anahtar

for name in ("Satır 1", "Satır 2", "Kayıt 1", "Hepsini sil", "Otomatik", "Şehir", "Genel", "Gelişmiş", "Ses",
             "Dosya", "olay yok"):
    element = find(name)
    same((name, at(element.box.center).key, is_at(element)), (name, element.key, True))
twins = [element for element in ui.read(form).elements if element.name == "Adaş"]
same([at(twin.box.center).key for twin in twins], [twin.key for twin in twins])
same([is_at(twins[0], twin.box.center) for twin in twins], [True, False, False])

hidden, risky = find("Kayıt 5"), find("Hepsini sil")
same((at(hidden.box.center).key, is_at(hidden)), (risky.key, False))
same((is_at(find("Kayıt 8")), is_at(find("Genel"), find("Gelişmiş").box.center)), (False, False))
corner = find("Hepsini sil").box
same(at((corner.right + 20, corner.top)), None)  # formun boş yeri
same((ui.is_at((form, 50000, (1, 2), 0), place), ui.at((-9999, -9999))), (None, None))
same((ui.press(find("Ses").key), ui.set_value(find("Ses").key, "30")), (False, True))
same(ui.current(find("Ses").key).value, "30")
""",
    )


def test_things_drawn_over_an_element_without_windows_of_their_own():
    _overlapping(
        _WPF,
        """
found = {element.name: element for element in ui.read(form).elements}
for name in ("Sade", "Orta satır", "Ses", "Belge"):
    element = found[name]
    same((name, at(element.box.center).key, is_at(element)), (name, element.key, True))
same(is_at(found["Resimli"]), True)  # üstünde yalnızca adsız bir resim var
same((at(found["Örtülü"].box.center).name, is_at(found["Örtülü"])), ("Üstteki", False))
low = found["Alt satır"]
same((low.visible, is_at(low)), (True, False))  # ortası görünen bölümün altında
same(is_at(found["Üst satır"], low.box.center), False)

document = found["Belge"]
same((document.role, document.value.rstrip()), (Role.DOCUMENT, "Çığ düştü\\nikinci"))
same(ui.current(document.key).value, document.value)

same((ui.press(found["Ses"].key), ui.set_value(found["Ses"].key, "%30")), (False, False))
same((ui.set_value(found["Ses"].key, "30%"), ui.current(found["Ses"].key).value), (True, "30"))
same((ui.set_value(found["Plaka"].key, "ab"), ui.value(found["Plaka"].key)), (False, "AB"))  # biçimi değişti

assert {"Elma", "12"} <= set(found), sorted(found)  # salt okunur tablonun hücreleri
same((ui.takes_text(found["Renk"].key), ui.takes_text(found["Boyut"].key)), (False, True))
same([ui.choose(found["Renk"].key, text) for text in ("yeşil", "Mor", "Mavi")], ["Yeşil", None, "Mavi"])
same((ui.current(found["Renk"].key).value, ui.current(found["Renk"].key).expanded), ("Mavi", False))
same((found["Sade"].shortcut, found["Kısayollu"].shortcut), ("", "s"))

branch, close = found["Müşteriler"], found["Kapat"]
same(at(branch.box.center).name, "Veli")  # açık dalın ortasında alt dalı var
same(at((branch.box.center[0], branch.box.top + 9)).key, branch.key)
same((is_at(close), at(close.box.center).name), (None, "Pencereyi kapat"))  # tıklamayı geçiren yazı

same(ui.press(found["Renk"].key), True)
eventually(lambda: any(e.name == "Yeşil" and e.visible for e in ui.read(form).elements), True)
row = next(e for e in ui.read(form).elements if e.name == "Yeşil")
time.sleep(0.4)
same(is_at(row), True)  # ayrı pencerede açılan satır, noktadan başka bir kimlikle bulunur
""",
    )


def test_only_the_first_documents_of_a_reading_are_asked_for_their_text(monkeypatch):
    asked = []
    monkeypatch.setattr(uia, "_with_text", lambda client, live, element: asked.append(live) or element)
    monkeypatch.setattr(uia, "_window_box", lambda window: Box(0, 0, 9, 9))
    monkeypatch.setattr(uia, "_children", lambda client, live, stepwise: live.inside)
    document = Element(key=(1, 50030, "", 0), role=Role.DOCUMENT, name="Belge", box=Box(0, 0, 9, 9))

    def live(kind: int, *inside: object) -> SimpleNamespace:
        return SimpleNamespace(CachedControlType=kind, CachedNativeWindowHandle=0, inside=list(inside))

    root = live(_WINDOW, *(live(50030) for _ in range(uia.MAX_DOCUMENTS + 2)))
    client = SimpleNamespace(
        root=SimpleNamespace(ElementFromHandleBuildCache=lambda window, request: root), whole=None
    )
    automation = uia.Automation()

    def node(client, live, window, area, seen, parent):
        role = Role.DOCUMENT if live.CachedControlType == 50030 else Role.OTHER
        return uia.Node(replace(document, role=role), live.CachedControlType, parent)

    monkeypatch.setattr(automation, "_node", node)
    automation._read(client, 1, 100, time.monotonic() + 5, False, early := [])
    assert not early[0].complete  # metinler yetişmezse bu verilir
    assert len(asked) == uia.MAX_DOCUMENTS
