"""Masaüstü oturumu gerçek bir pencereyle, gizli masaüstünde: fare ve klavye olmadan yapılabilen her şey."""

import json

import pytest
from hidden_desktop import run_hidden

_CODE = """
import json, threading
from types import SimpleNamespace
from neurox.desktop import windows
from neurox.desktop.session import Desktop

class Hands:
    def __init__(self, check, moved): ...
    def __getattr__(self, name): raise RuntimeError("fare ya da klavye istendi: " + name)

class Watch:
    def wait_until_still(self, stop): ...
    def moved_to(self, point): ...
    def check(self): ...

windows.TERMINALS = frozenset()  # deneme penceresini powershell.exe açıyor
desktop = Desktop(guard=SimpleNamespace(game_running=lambda: "", UserWatch=Watch), hands=Hands)
stop = threading.Event()
form_window = desktop.pick("NeuroX form")
results = {}

def step(name, work):
    try:
        done = work()
        results[name] = getattr(done, "text", done)
    except Exception as error:
        results[name] = f"{type(error).__name__}: {error}"

def number(text):
    return max(n for n, shown in desktop._shown.items() if text in shown.element.name)

def press(text):
    return desktop.press(number(text), "sol", stop)

def write(field, text, clear=True):
    return desktop.write(text, form_window, desktop.item(number(field)), clear, False, stop)

step("oku", lambda: desktop.look(form_window))
step("kaydet", lambda: press("Kaydet"))
step("onay", lambda: press("Otomatik"))
step("ad", lambda: write("Ad", "Çağrı Işık"))
step("ekle", lambda: write("Ad", " 7", clear=False))
step("parola", lambda: write("Parola", "x"))
step("kapalı", lambda: press("Kapalı"))
step("renk", lambda: press("Renk"))
step("mavi", lambda: press("Mavi"))
step("kutu", lambda: press("İletişim"))
step("arkadaki", lambda: press("Kaydet"))
step("evet", lambda: press("Evet"))
step("kaydır", lambda: desktop.scroll("asagi", 1, form_window, desktop.item(number("Satır 1")), stop))
print("SONUÇ" + json.dumps(results))
"""


@pytest.fixture(scope="module")
def results():
    output = run_hidden(_CODE, form=True)
    return json.loads(output.partition("SONUÇ")[2])


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("oku", "«Kapalı düğme» [soluk, basılamaz]"),
        ("oku", "«Parola» (parola; kullanıcı doldurur)"),
        ("kaydet", "«Kaydedildi: 1» (önce: yazı «Hazır»)"),
        ("onay", "«Otomatik güncelle» [açık] (önce"),
        ("ad", "«Ad» = «Çağrı Işık»"),
        ("ekle", "«Ad» = «Çağrı Işık 7»"),
        ("parola", "ToolError: Bu bir parola alanı"),
        ("kapalı", "ToolError: düğme «Kapalı düğme» şu anda basılamaz"),
        ("renk", "[genişletilmiş]"),
        ("mavi", "«Renk» = «Mavi»"),
        ("kutu", "arkasındaki pencere kullanılamaz"),
        ("arkadaki", "ToolError: Kaydet: basılamaz"),
        ("evet", "«Cevap: Yes»"),
        ("kaydır", "«Satır 9»"),
    ],
)
def test_step(results, step, expected):
    assert expected in results[step]


def test_open_list_is_written_once(results):
    assert results["renk"].count("liste öğesi «Mavi»") == 1
