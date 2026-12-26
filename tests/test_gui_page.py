"""Pencerenin sayfası gerçek Edge'de (ekransız): Python tarafı taklit edilir, mesajlar gerçektir."""

import re
from dataclasses import replace
from pathlib import Path
from typing import get_args, get_type_hints

import pytest

from doti.app.display import Card
from doti.gui import protocol as p
from doti.gui.shell import _DARK, _LIGHT

WEB = Path(p.__file__).with_name("web")
GUARD_MS = 600  # app.js'teki ile aynı
ORIGIN = "https://doti.test/"

# WebView2'nin köprüsü. Gönderilenler JSON olarak saklanır: gerçek köprü de öyle taşır.
BRIDGE = """
    const listeners = [];
    window.sent = [];
    window.alerts = [];
    window.alert = (text) => window.alerts.push(text);
    window.chrome = { webview: {
        postMessage: (message) => window.sent.push(JSON.stringify(message)),
        addEventListener: (_, listener) => listeners.push(listener),
    } };
    window.receive = (json) => listeners.forEach((listen) => listen({ data: JSON.parse(json) }));
"""

STATE = p.State(
    version="3.0", folder=r"C:\Belgeler\Ev", title="Bütçe", chat="c1", mode="normal",
    modes=[p.Choice("plan", "Plan"), p.Choice("normal", "Normal"), p.Choice("atla", "İzinleri atla")],
    provider="yerel", provider_name="Yerel", model="qwen",
    providers=[p.Choice("yerel", "Yerel"), p.Choice("gemini", "Gemini")],
    is_cloud=False, thinking=True, tokens=12345, busy="", can_undo=True, stop_key="Ctrl+Alt+Esc", show_key="",
)  # fmt: skip
LISTS = p.Lists(
    chats=[p.ChatItem("c1", "Bütçe", "bugün"), p.ChatItem("c2", "Tatil", "dün")],
    notes=[p.NoteItem(4, "Kısa yaz")],
    jobs=[p.JobItem(7, "Her sabah haberler")],
    servers=[p.ServerItem("github", "https://mcp.test", True)],
    keys=[p.KeyItem("gemini", "Gemini", True, "https://aistudio.google.com/apikey")],
    allow=["Komut(git status)"], ask=[], deny=["Sil(*)"], session=["Yaz(*.md)"],
    address="", address_model="",
)  # fmt: skip
CARD = Card(["Yaz"], "Not yazılacak", [r"C:\Belgeler\not.txt"], [], "", [], [])
APPROVAL = p.Approval(1, [CARD], [], ["Yaz(*.txt)"])
QUESTION = p.Question(2, "İndirilsin mi?", files=[p.DownloadItem("model.gguf", "4 GB")])


@pytest.fixture(scope="module")
def edge():
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="msedge", headless=True, chromium_sandbox=True)
        except Error as error:
            if "is not found" not in error.message:
                raise
            pytest.skip("Edge kurulu değil")
        yield browser
        browser.close()


class Window:
    def __init__(self, page):
        self.page = page
        self.problems: list[str] = []
        self.requests: list[str] = []
        page.on("console", lambda message: message.type == "error" and self.problems.append(message.text))
        page.on("pageerror", lambda error: self.problems.append(str(error)))
        page.route("**/*", self._serve)
        page.add_init_script(BRIDGE)
        page.goto(ORIGIN + "index.html")

    def _serve(self, route):
        self.requests.append(route.request.url)  # sayfanın kendi kuralının durdurdukları buraya gelmez
        file = WEB / route.request.url.removeprefix(ORIGIN)
        route.fulfill(path=file) if file.is_file() else route.abort()

    def push(self, *events: p.Event) -> None:
        self.page.evaluate("json => receive(json)", p.as_json(events))

    def sent(self) -> list:
        """Son bakıştan bu yana gönderilenler; şemaya uymayan mesaj burada hata verir."""
        return [p.parse(text) for text in self.page.evaluate("sent.splice(0)")]

    def click(self, name: str) -> None:
        self.page.get_by_role("button", name=name, exact=True).click()

    def open_settings(self) -> None:
        self.click("Ayarlar")
        for summary in self.page.locator("#settings details:not([open]) > summary").all()[::-1]:
            summary.click()

    def wait_until_answerable(self) -> None:
        self.page.locator("dialog button:enabled").first.wait_for()

    def dialog(self) -> str:
        return self.page.locator("dialog").inner_text() if self.page.locator("dialog").count() else ""


@pytest.fixture
def window(edge):
    context = edge.new_context(viewport={"width": 1100, "height": 760})
    context.set_default_timeout(3000)
    window = Window(context.new_page())
    window.push(STATE, LISTS, p.History([]))
    yield window
    context.close()
    assert window.problems == []
    assert all(url.startswith(ORIGIN) for url in window.requests)


# --- sözleşme


def every_command() -> set[str]:
    union = get_args(p.Command)[0]
    return {get_args(command.model_fields["type"].annotation)[0] for command in get_args(union)}


def every_event() -> set[type]:
    """Başka bir mesajın içinde taşınanlar (``ChatItem`` gibi) tek başına gelmez."""
    found = {each for each in vars(p).values() if isinstance(each, type) and issubclass(each, p.Event)}
    inside = {arg for each in found for hint in get_type_hints(each).values() for arg in get_args(hint)}
    return found - inside - {p.Event}


def test_every_command_has_a_control(window):
    page, push = window.page, window.push
    window.open_settings()

    page.get_by_label("Mesaj").fill("Merhaba")
    page.get_by_label("Mesaj").press("Enter")
    push(replace(STATE, busy="Çalışıyor"))
    page.wait_for_timeout(GUARD_MS)
    window.click("Durdur")
    push(STATE, p.TurnEnd("", plan=True))
    window.click("Uygula, dosya düzenlemelerini sorma")
    page.get_by_role("combobox", name="Mod", exact=True).select_option("plan")
    page.get_by_label("Düşünme").click()
    for name in ("Geri al", "Yeni sohbet", "Tatil", "Bütün sohbetleri sil", "Anahtar al"):
        window.click(name)
    window.click("Klasör: " + STATE.folder)

    page.get_by_role("combobox", name="Sağlayıcı").select_option("gemini")
    push(p.Models("gemini", "", [p.Choice("g-3", "Gemini 3")]))
    page.get_by_role("combobox", name="Model").select_option("g-3")
    window.click("Bu modele geç")

    for what in ("Tatil", "Kısa yaz", "Her sabah haberler", "github", "Gemini anahtarı"):
        window.click(f"Sil: {what}")
        page.wait_for_timeout(GUARD_MS)
        window.click(f"Silinsin mi?: {what}")
    page.get_by_label("Yeni not").fill("Türkçe yaz")
    page.get_by_label("Yeni not").press("Enter")
    page.get_by_label("Ad", exact=True).fill("dosyalar")
    page.get_by_label("Komut ya da adres").fill("npx")
    page.get_by_label("Komutun parametreleri").fill("-y\n\nC:\\Bir Klasör\n")
    window.click("Sunucuyu ekle")
    page.get_by_label("Anahtar", exact=True).fill(" gizli-1 ")
    window.click("Anahtarı kaydet")
    assert page.get_by_label("Anahtar", exact=True).input_value() == ""
    page.get_by_label("Adres", exact=True).fill("http://localhost:1234/v1")
    page.locator("#address-form").get_by_label("Model").evaluate("box => box.value = 'llama \\ud83d'")
    window.click("Adresi kaydet")

    push(APPROVAL, QUESTION)
    window.click("Bir kez izin ver")
    window.click("Evet")

    sent = window.sent()
    assert {command.type for command in sent} == every_command()
    for expected in (
        p.Send(type="send", text="Merhaba"),
        p.RunPlan(type="run_plan", mode="düzenleme"),
        p.SetMode(type="set_mode", mode="plan"),
        p.SetThinking(type="set_thinking", on=False),
        p.OpenChat(type="open_chat", id="c2"),
        p.DeleteChat(type="delete_chat", id=""),
        p.DeleteChat(type="delete_chat", id="c2"),
        p.ListModels(type="list_models", provider="gemini"),
        p.UseModel(type="use_model", provider="gemini", model="g-3"),
        p.DeleteNote(type="delete_note", number=4),
        p.DeleteJob(type="delete_job", number=7),
        p.AddServer(type="add_server", name="dosyalar", target="npx", args=["-y", "C:\\Bir Klasör"]),
        p.SetKey(type="set_key", name="gemini", key="gizli-1"),
        p.SetAddress(type="set_address", url="http://localhost:1234/v1", model="llama \ufffd"),
        p.Approve(type="approve", id=1, answer="once"),
        p.Reply(type="reply", id=2, yes=True),
    ):
        assert expected in sent


def test_every_event_is_handled(window):
    events = [
        STATE, LISTS, p.History([p.HistoryItem("summary", "Eski işler")]), p.Said("Bak"), p.Thinking("Hmm"),
        p.Text("Bakıyorum"), p.ToolDraft("dosya_oku"), p.ToolStart("1", "dosya_oku", ["Okunuyor: a.txt"]),
        p.ToolEnd("1", "dosya_oku", "ok", "içerik"), p.Note("Ağ yok", "hata"), p.TurnEnd("Durdu.", False),
        p.Progress("model.gguf", "indiriliyor", 1, 4), p.ProgressEnd(), p.Models("yerel", "", []),
        APPROVAL, QUESTION, p.Closed(1), p.Closed(2),
    ]  # fmt: skip
    assert {type(event) for event in events} == every_event()
    for event in events:
        window.push(event)
    log = window.page.get_by_role("log").inner_text()
    for text in ("Bak", "Bakıyorum", "Dosyayı okudu", "Okunuyor: a.txt", "Hata: Ağ yok", "Durdu."):
        assert text in log


def test_unknown_event_is_reported(window):
    window.page.evaluate('receive(\'[{"type": "constructor"}]\')')
    assert window.problems == ["Bilinmeyen mesaj: constructor"]
    window.problems.clear()


def test_page_rebuilds_after_reload(window):
    window.push(p.Said("eski"), APPROVAL)
    window.sent()
    window.page.reload()
    assert [command.type for command in window.sent()] == ["ready"]
    window.push(
        replace(STATE, busy="Çalışıyor", is_cloud=True),
        LISTS,
        p.History([p.HistoryItem("user", "Merhaba")]),
        APPROVAL,
    )
    assert "Merhaba" in window.page.get_by_role("log").inner_text()
    assert "eski" not in window.page.content()
    assert "Not yazılacak" in window.dialog()
    assert window.page.locator("#cloud").is_visible() and window.page.locator("#stop").is_visible()


# --- gelen metin


HOSTILE = (
    "<script>alert(1)</script><img src=x onerror=alert(1)><a href='//kotu.test'>x</a>\u202egnp.exe &lt;b&gt;"
)


@pytest.mark.parametrize(("theme", "color"), [("dark", _DARK), ("light", _LIGHT)])
def test_background_follows_the_theme(window, theme, color):
    window.page.emulate_media(color_scheme=theme)  # pencere açıkken değişse de yazı okunur kalsın
    shown = window.page.evaluate("getComputedStyle(document.documentElement).backgroundColor")
    assert shown == "rgb({}, {}, {})".format(*bytes.fromhex(color[1:]))


def test_hostile_text_stays_text(window):
    card = Card([HOSTILE], HOSTILE, [HOSTILE], [HOSTILE], HOSTILE, [HOSTILE], [HOSTILE])
    item = p.HistoryItem("tool", HOSTILE, HOSTILE)
    window.push(
        replace(STATE, title=HOSTILE, folder=HOSTILE, model=HOSTILE, busy=HOSTILE),
        replace(LISTS, chats=[p.ChatItem(HOSTILE, HOSTILE, HOSTILE)], allow=[HOSTILE]),
        p.History([item, replace(item, kind="user"), replace(item, kind="assistant")]),
        p.Thinking(HOSTILE), p.Text(f"{HOSTILE}\n```\n{HOSTILE}\n```"), p.ToolStart("1", HOSTILE, [HOSTILE]),
        p.ToolEnd("1", HOSTILE, "error", HOSTILE), p.Note(HOSTILE, "uyarı"),
        p.Progress(HOSTILE, HOSTILE, 1, 2), p.Approval(1, [card], [HOSTILE], [HOSTILE]),
    )  # fmt: skip
    page = window.page
    for selector, count in ((".user .text", 1), (".assistant pre", 1), (".warning", 2), (".rules", 1)):
        texts = page.locator(selector).all_text_contents()
        assert len(texts) == count and all(HOSTILE in text for text in texts)
    window.push(p.Closed(1), p.Question(2, HOSTILE, HOSTILE, HOSTILE, [p.DownloadItem(HOSTILE, HOSTILE)]))
    assert window.dialog().count("<script>alert(1)</script>") == 5
    page.wait_for_timeout(100)
    assert page.locator("img, a, body script, iframe").count() == 0
    assert page.evaluate("alerts") == []


def test_policy_stops_what_gets_through(window):
    """HTML yine de bir yolunu bulup sayfaya girerse: betik çalışmaz, dışarı istek gitmez."""
    window.page.evaluate("""async () => {
        document.body.insertAdjacentHTML("beforeend", "<img src='https://kotu.test/x' onerror='alert(1)'>");
        const script = document.createElement("script");
        script.textContent = "alert(2)";
        document.body.append(script);
        await fetch("https://kotu.test/y").catch(() => {});
    }""")
    window.page.wait_for_timeout(100)
    assert window.page.evaluate("alerts") == []
    assert all("Content Security Policy" in problem for problem in window.problems)
    window.problems.clear()


def test_source_has_no_html_sink():
    sink = r"innerHTML|outerHTML|insertAdjacentHTML|setHTML|document\.write|createContextualFragment|\beval\b"
    scripts = list(WEB.glob("*.js"))
    assert len(scripts) == 4
    for script in scripts:
        assert not re.search(sink, script.read_text("utf-8")), script.name


def test_answer_shows_code_lines_and_links(window):
    window.push(
        p.Text("Bak: https://tr.wikipedia.org/wiki/Ev_(film), (http://a.test/x). javascript:alert(1)\n\n"),
        p.Text("**https://аpple.com** file:///c:/x\n```python\nprint('https://b.test')\n"),
        p.Text("```\nSon"),
    )
    page = window.page
    assert page.locator(".assistant .link").count() == 2  # yarım adres açılmasın
    window.push(p.TurnEnd("", False))
    links = page.locator(".assistant .link")
    assert [(each.inner_text(), each.get_attribute("title")) for each in links.all()] == [
        ("https://tr.wikipedia.org/wiki/Ev_(film)", "https://tr.wikipedia.org/wiki/Ev_(film)"),
        ("http://a.test/x", "http://a.test/x"),
        ("https://аpple.com", "https://xn--pple-43d.com/"),
    ]
    assert page.locator(".assistant pre").inner_text() == "print('https://b.test')"
    assert page.locator(".assistant").inner_text().endswith("Son")
    window.sent()
    links.last.click()
    assert window.sent() == [p.OpenLink(type="open_link", url="https://xn--pple-43d.com/")]


@pytest.mark.parametrize("line", ["```x\n", "https://a.test/)))) ", "https://a.test/" + ")" * 3900 + "\n"])
def test_awkward_text_does_not_hang(window, line):
    text = line * (100_000 // len(line))
    window.page.evaluate("window.started = performance.now()")
    window.push(p.History([p.HistoryItem("assistant", text)]))
    assert window.page.evaluate("performance.now() - started") < 3000


def test_long_stream_stays_fast(window):
    """Son parçalar ilkler kadar ucuz olmalı: her parçada bütün cevap yeniden işlenseydi süre hep artardı."""
    line = "Uzun bir cevabın sıradan satırı, https://a.test/ ile.\n"
    first, last = window.page.evaluate(
        """text => {
            const spent = [];
            for (let i = 0; i < text.length; i += 25) {
                const start = performance.now();
                receive(JSON.stringify([{ type: "text", text: text.slice(i, i + 25) }]));
                spent.push(performance.now() - start);
            }
            const sum = (part) => part.reduce((a, b) => a + b, 0);
            return [sum(spent.slice(0, 1000)), sum(spent.slice(-1000))];
        }""",
        line * (100_000 // len(line)),
    )
    assert last < 5000 and last < first * 5 + 200  # 30 ms'de bir gelen parçaya en çok 5 ms
    window.push(p.TurnEnd("", False))
    assert window.page.locator(".assistant .text").text_content() == line * (100_000 // len(line))


def test_marks_become_shapes(window):
    window.push(p.History([p.HistoryItem("assistant", """# Başlık
Düz satır, *.txt ve 2 * 3 * 4
- bir **kalın**
  devamı
- iki `kod`

3. üç
| Ad | Boy |
|---|---:|
| a | `1|2` |
[masum ad](https://xn--pple-43d.com/yol) [olmaz](javascript:alert(1))""")]))  # fmt: skip
    answer = window.page.locator(".assistant")
    shown = {tag: answer.locator(tag).all_text_contents() for tag in ("h3", ".text", "ul li", "ol li", "th")}
    assert shown == {
        "h3": ["Başlık"],
        ".text": [
            "Düz satır, *.txt ve 2 * 3 * 4", "masum ad xn--pple-43d.com [olmaz](javascript:alert(1))",
        ],
        "ul li": ["bir kalın\ndevamı", "iki kod"],
        "ol li": ["üç"],
        "th": ["Ad", "Boy"],
    }  # fmt: skip
    assert answer.locator("ol li").get_attribute("value") == "3"
    assert answer.locator("strong").inner_text() == "kalın"


def test_finished_parts_take_shape_while_the_rest_is_written(window):
    text = "# Başlık\n\n```\nbir\n\niki\n```\n\nson **yarım"
    for i in range(0, len(text), 3):
        window.push(p.Text(text[i : i + 3]))
    page = window.page
    assert page.locator(".assistant h3").count() == 1
    assert page.locator(".assistant pre").all_text_contents() == ["bir\n\niki"]  # boş satır kodu bölmez
    assert page.locator(".assistant .text").text_content() == "son **yarım"
    window.push(p.Text("** ve " + "x " * 60), p.TurnEnd("", False))
    assert page.locator(".assistant strong").text_content() == "yarım"
    assert page.locator(".assistant .fresh").count() == 0


def test_scroll_follows_only_at_the_bottom(window):
    top = "document.querySelector('#scroller').scrollTop"
    window.push(p.Said("Yaz"), p.Text("satır\n" * 200))
    bottom = window.page.evaluate(top)
    window.push(p.Text("satır\n" * 50))
    assert window.page.evaluate(top) > bottom > 0
    window.page.evaluate(f"{top} = 100")
    window.push(p.Text("satır\n" * 50), p.ToolStart("1", "komut", ["dir"]))
    assert window.page.evaluate(top) == 100


# --- araçlar ve plan


def test_tool_entries(window):
    start = p.ToolStart("1", "komut", ["dir"])
    window.push(
        replace(STATE, busy="Çalışıyor"),
        start, p.ToolEnd("1", "komut", "ok", "a.txt"),
        start, p.ToolStart("2", "alt_arac", ["Aranıyor"], side=True), p.ToolStart("3", "yaz", []),
        p.ToolEnd("3", "yaz", "error", "olmadı"), p.ToolEnd("4", "sil", "denied", ""),
        p.ToolEnd("5", "sil", "held", ""),
    )  # fmt: skip
    tools = window.page.locator(".tool .head")
    held = "sil istekte geçmiyor, modele yeniden soruldu"
    after = ["alt_arac yardımcı", "Klavyeyle yazma hata", "sil reddedildi", held]
    assert tools.all_text_contents() == ["komut bitti", "komut çalışıyor", *after]
    window.push(STATE)  # durdurulan aracın ToolEnd'i gelmez
    assert tools.all_text_contents() == ["komut bitti", "komut yarıda kaldı", *after]


def test_steps_say_what_was_done(window):
    lines = ["Komut çalıştır (klasör: C:\\Ev)", "git status"]
    window.push(
        replace(STATE, busy="Çalışıyor"),
        p.Thinking("Önce bakayım"),
        p.ToolStart("1", "komut_calistir", lines), p.ToolEnd("1", "komut_calistir", "ok", ""),
        p.ToolStart("2", "dosya_yaz", ["Dosyanın bütün içeriğini değiştir: C:\\a.txt"]),
    )  # fmt: skip
    page = window.page
    assert page.locator(".chips li").all_text_contents() == [
        "klasör: C:\\Ev", "git status", "Dosyanın bütün içeriğini değiştir: C:\\a.txt",
    ]  # fmt: skip
    assert page.locator("#activity").inner_text() == "Dosyaya yazıyor"
    window.push(p.ToolEnd("2", "dosya_yaz", "ok", "yazıldı"), p.Text("Bitti."), p.TurnEnd("", False), STATE)
    assert page.locator(".work summary").first.inner_text().startswith("2 adım")
    assert not page.locator("#activity").is_visible()


def test_a_note_does_not_end_the_running_step(window):
    window.push(p.ToolStart("1", "alt_gorev", ["Alt görev: fiyatlar"]), p.Note("Sayfa yavaş", "uyarı"))
    assert window.page.locator(".work").get_attribute("data-state") == "run"
    window.push(p.ToolEnd("1", "alt_gorev", "ok", ""), p.TurnEnd("", False))
    assert window.page.locator(".work").get_attribute("data-state") == "ok"


def test_a_step_shows_all_of_a_long_command(window):
    command = "echo zararsız; " * 40 + "Remove-Item C:\\Ev -Recurse"
    window.push(p.ToolStart("1", "yaz", ["Yaz (eskisi silinir): Belge1 (Kaydedilmedi)", command]))
    window.page.locator(".chips summary").click()
    assert window.page.locator(".chips pre").inner_text() == command
    assert "Yaz (eskisi silinir): Belge1 (Kaydedilmedi)" in window.page.locator(".chips").inner_text()


def test_finished_answer_keeps_focus_and_selection(window):
    page = window.page
    window.push(p.Text("Seçilen yazı\n\n```py\na = 1\n```\n\nson"))
    page.get_by_role("button", name="Kopyala").focus()
    page.evaluate("getSelection().selectAllChildren(document.querySelector('.assistant .text'))")
    selected = page.evaluate("String(getSelection())")
    window.push(p.TurnEnd("", False))
    assert "Seçilen yazı" in selected == page.evaluate("String(getSelection())")
    assert page.evaluate("document.activeElement.textContent") == "Kopyala"


def test_another_kind_of_mark_starts_a_new_list(window):
    window.push(p.Text("1. bir\n2. iki\n- madde"), p.TurnEnd("", False))
    assert window.page.locator(".assistant ol li").all_inner_texts() == ["bir", "iki"]
    assert window.page.locator(".assistant ul li").all_inner_texts() == ["madde"]


def test_nothing_is_drawn_while_idle(window):
    """Bekleyen pencere ekran kartını ve pili kullanmasın."""
    window.push(replace(STATE, busy="Çalışıyor"), p.Said("Bak"), p.ToolStart("1", "dosya_oku", []))
    count = """async () => {
        const real = window.requestAnimationFrame;
        let frames = 0;
        window.requestAnimationFrame = (work) => (frames++, real(work));
        await new Promise((resolve) => setTimeout(resolve, 300));
        window.requestAnimationFrame = real;
        return frames;
    }"""
    assert window.page.evaluate(count) > 3
    window.push(p.ToolEnd("1", "dosya_oku", "ok", ""), p.TurnEnd("", False), STATE)
    window.page.wait_for_timeout(1500)  # dalga yatışsın
    assert window.page.evaluate(count) == 0


def test_plan_offer(window):
    plan = window.page.get_by_role("group", name="Plan uygulansın mı?")
    window.sent()
    # Bitiş, tur daha sürüyor görünürken gelir.
    window.push(
        replace(STATE, busy="Çalışıyor"),
        p.TurnEnd("", True),
        replace(STATE, busy="Çalışıyor", tokens=9),
        STATE,
    )
    window.click("Uygulama")
    assert window.sent() == [] and not plan.is_visible()
    window.push(p.TurnEnd("", True))
    window.click("Uygula, her adımda sor")
    assert window.sent() == [p.RunPlan(type="run_plan", mode="normal")] and not plan.is_visible()
    window.push(p.TurnEnd("", True), replace(STATE, busy="Çalışıyor"))
    assert not plan.is_visible()


def test_plan_is_not_approved_by_a_click_meant_for_something_else(window):
    apply = window.page.get_by_role("button", name="Uygula, dosya düzenlemelerini sorma")
    window.sent()
    window.push(p.TurnEnd("", True))
    box = apply.bounding_box()  # tur biterken orada başka bir şeye basılıyordu
    window.page.mouse.click(box["x"] + 20, box["y"] + 10)
    assert apply.is_disabled() and window.sent() == []
    window.page.locator("#plan button:enabled").first.wait_for()
    window.page.evaluate("window.dispatchEvent(new Event('focus'))")
    assert apply.is_disabled()


# --- yazma alanı ve yan bölüm


def test_composer_keys(window):
    box = window.page.get_by_label("Mesaj")
    window.sent()
    box.press_sequentially("bir")
    box.press("Shift+Enter")
    box.press_sequentially("iki")
    box.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    for blocked in (replace(STATE, busy="Çalışıyor"), replace(STATE, provider="yok", model="")):
        window.push(blocked)
        box.press("Enter")
        assert (window.sent(), box.input_value()) == ([], "bir\niki")
    window.push(STATE)
    box.press("Enter")
    assert (window.sent(), box.input_value()) == ([p.Send(type="send", text="bir\niki")], "")
    box.evaluate("box => box.value = 'yarım \\ud83d'")  # ortasından kesilmiş emoji
    box.press("Enter")
    assert window.sent() == [p.Send(type="send", text="yarım \ufffd")]


def test_ideas_are_only_written_into_the_box(window):
    page = window.page
    window.sent()
    idea = page.locator("#ideas button").first
    text = idea.inner_text()
    idea.click()
    assert (window.sent(), page.get_by_label("Mesaj").input_value()) == ([], text)
    window.push(p.Said(text))
    assert not page.locator("#welcome").is_visible()
    window.push(p.History([]))
    assert page.locator("#welcome").is_visible()
    window.push(replace(STATE, provider="yok", model=""))
    window.click("Model seç")
    assert page.evaluate("document.activeElement.id") == "provider"


def test_side_panels(window):
    page = window.page
    side, settings = page.locator("#side"), page.locator("#settings")
    window.click("Ayarlar")
    assert side.is_visible() and settings.is_visible()
    page.get_by_role("combobox", name="Sağlayıcı").press("Escape")
    assert not settings.is_visible() and page.evaluate("document.activeElement.id") == "settings-toggle"

    page.set_viewport_size({"width": 500, "height": 600})  # dar pencerede konuşmanın üstüne açılırlar
    side.wait_for(state="hidden")
    window.click("Sohbetler")
    window.click("Tatil")
    window.push(p.History([p.HistoryItem("user", "Merhaba")]))
    assert not side.is_visible()
    window.click("Sohbetler")
    page.mouse.click(480, 300)
    assert not side.is_visible()


def test_too_long_message_is_not_cut(window):
    box = window.page.get_by_label("Mesaj")
    window.sent()
    box.fill("a" * (p.MAX_TEXT + 1))
    window.click("Gönder")
    assert window.sent() == []
    box.press("Backspace")
    window.click("Gönder")
    assert window.sent() == [p.Send(type="send", text="a" * p.MAX_TEXT)]


def test_refused_mode_is_not_shown_as_chosen(window):
    mode = window.page.get_by_role("combobox", name="Mod", exact=True)
    mode.select_option("atla")
    assert mode.input_value() == "normal"


def test_new_lists_keep_what_is_being_typed(window):
    page = window.page
    window.open_settings()
    page.get_by_label("Adres", exact=True).fill("http://loc")
    page.get_by_label("Anahtar", exact=True).fill("yarım")
    window.push(replace(LISTS, address="https://eski.test", address_model="m"))
    assert page.get_by_label("Adres", exact=True).input_value() == "http://loc"
    assert page.locator("#address-form").get_by_label("Model").input_value() == "m"
    assert page.get_by_label("Anahtar", exact=True).input_value() == "yarım"

    window.sent()
    delete = page.get_by_role("button", name="Sil: Tatil")
    delete.press("Enter")
    window.push(LISTS)
    assert page.evaluate("document.activeElement.ariaLabel") == "Sil: Tatil"
    assert window.sent() == []
    window.push(replace(LISTS, chats=LISTS.chats[:1]))
    assert page.evaluate("document.activeElement.textContent") == "Yeni sohbet"


def test_nothing_is_deleted_by_a_double_click_or_a_held_key(window):
    page = window.page
    window.open_settings()
    window.sent()
    page.get_by_role("button", name="Sil: Kısa yaz").dblclick()
    assert window.sent() == []
    page.get_by_role("button", name="Sil: Tatil").focus()
    for _ in range(4):  # basılı tutulan tuş
        page.keyboard.down("Enter")
        page.wait_for_timeout(GUARD_MS / 3)
    page.keyboard.up("Enter")
    assert window.sent() == []
    page.keyboard.press("Enter")
    assert window.sent() == [p.DeleteChat(type="delete_chat", id="c2")]


def test_send_and_stop_do_not_take_each_others_clicks(window):
    page = window.page
    page.get_by_label("Mesaj").fill("Başla")
    window.sent()
    box = page.locator("#send").bounding_box()
    spot = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.click(*spot)
    window.push(replace(STATE, busy="Çalışıyor"))
    page.mouse.click(*spot)  # çift tıklamanın ikincisi
    assert window.sent() == [p.Send(type="send", text="Başla")]
    page.get_by_label("Mesaj").fill("yarım mes")
    page.wait_for_timeout(GUARD_MS)
    window.push(STATE)
    page.mouse.click(*spot)  # durdurmak isterken iş bitti
    assert window.sent() == []
    page.wait_for_timeout(GUARD_MS)
    page.mouse.click(*spot)
    assert window.sent() == [p.Send(type="send", text="yarım mes")]


@pytest.mark.parametrize("size", [(1100, 760), (404, 441)])
def test_stop_stays_on_screen_during_downloads(window, size):
    page = window.page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    window.push(replace(STATE, busy="Model indiriliyor"))
    for phase in ("indiriliyor", "doğrulanıyor", "açılıyor"):
        window.push(*(p.Progress(f"dosya-{number}.zip", phase, 1, 2) for number in range(9)))
    assert page.locator("progress").count() == 9  # aynı dosya hep aynı satırda
    box = page.locator("#stop").bounding_box()
    assert box["y"] + box["height"] <= size[1]


@pytest.mark.parametrize("width", [1100, 404, 323, 269])
def test_stop_fits_next_to_the_longest_mode(window, width):
    page = window.page
    page.set_viewport_size({"width": width, "height": 441})
    modes = [*STATE.modes, p.Choice("düzenleme", "Düzenlemeleri kabul et")]
    window.push(
        replace(STATE, modes=modes, mode="düzenleme", folder="C:\\" + "uzun ad " * 9, busy="Çalışıyor")
    )
    page.wait_for_timeout(GUARD_MS)  # düğme yerine otursun
    stop, box = page.locator("#stop").bounding_box(), page.locator("#composer").bounding_box()
    assert box["x"] <= stop["x"] and stop["x"] + stop["width"] <= box["x"] + box["width"] <= width
    assert page.locator("#mode").evaluate("mode => mode.scrollWidth <= mode.clientWidth")


@pytest.mark.parametrize("size", [(1084, 721), (404, 441)])
def test_welcome_stays_until_the_talk_starts(window, size):
    """Model her açılışta yüklenir; o not karşılamayı ve örnek istekleri kapatsaydı hiç görülmezlerdi."""
    page = window.page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    welcome, notes = page.locator("#welcome"), page.locator(".note")
    in_view = """note => {
        const inner = note.getBoundingClientRect();
        const outer = document.getElementById("scroller").getBoundingClientRect();
        return inner.top >= outer.top && inner.bottom <= outer.bottom + 1;
    }"""
    opening = replace(STATE, busy="Model açılıyor", provider="yok", provider_name="", model="")
    window.push(opening, p.Note("Model yükleniyor…", "bilgi"))
    assert welcome.is_visible() and notes.evaluate(in_view)
    assert page.locator("#choose-model").is_hidden()  # model zaten açılıyor, seç demesin
    assert "hazırlanıyor" in page.locator("#where").inner_text()
    for busy in ("", "Klasör seçiliyor"):
        window.push(replace(opening, busy=busy))
        assert page.locator("#choose-model").is_visible()
        assert "hazırlanıyor" not in page.locator("#where").inner_text()
    window.push(opening, p.Note("Model yükleniyor…", "bilgi"))
    window.push(p.Note("Bellek az", "uyarı"), STATE)
    assert notes.all_inner_texts() == ["Uyarı: Bellek az"]  # yükleme bitti, notu da gitti
    assert welcome.is_visible() and notes.evaluate(in_view)
    for number in range(8):
        window.push(p.Note(f"{number}. görev: Çay vakti…", "bilgi"))
        assert notes.last.evaluate(in_view)  # biriken notların sonuncusu görünür
    window.push(replace(STATE, busy="Hazırlanıyor"), STATE)
    assert notes.count() == 9  # sonu üç nokta olan her not geçici değildir
    window.push(p.Said("selam"))
    assert not welcome.is_visible() and notes.first.is_visible()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_welcome_notes_cover_the_light_behind_them(window, theme):
    window.page.emulate_media(color_scheme=theme)
    window.push(STATE, *(p.Note(level, level) for level in ("bilgi", "uyarı", "hata")))
    grounds = window.page.locator(".note").evaluate_all(
        "notes => notes.map(note => getComputedStyle(note).backgroundColor)"
    )
    assert len(grounds) == 3 and all(ground.startswith("rgb(") for ground in grounds)  # rgba: saydam


@pytest.mark.parametrize("size", [(1084, 721), (404, 441)])
def test_downloads_do_not_scroll_the_welcome(window, size):
    page = window.page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.evaluate("document.getElementById('scroller').scrollTop = 0")
    window.push(replace(STATE, busy="Model indiriliyor"))
    window.push(*(p.Progress(f"dosya-{number}.zip", "indiriliyor", 1, 2) for number in range(4)))
    assert page.evaluate("document.getElementById('scroller').scrollTop") == 0
    rows = page.locator("#progress").bounding_box()
    newest = page.locator("progress").last.bounding_box()
    assert newest["y"] + newest["height"] <= rows["y"] + rows["height"]


def test_escape_closes_the_open_list_first(window):
    window.open_settings()
    window.page.get_by_role("combobox", name="Sağlayıcı").click()
    window.page.keyboard.press("Escape")
    assert window.page.locator("#settings").is_visible()
    window.page.keyboard.press("Escape")
    assert window.page.locator("#settings").is_hidden()


@pytest.mark.parametrize("width", [1100, 800, 404, 323])
def test_cloud_mark_is_never_covered(window, width):
    page = window.page
    page.set_viewport_size({"width": width, "height": 600})
    window.push(replace(STATE, is_cloud=True, model="gpt-uzun-bir-model-adı", title="Uzun bir başlık " * 5))
    on_top = """() => {
        const box = document.getElementById("cloud").getBoundingClientRect();
        const top = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
        return box.height < 32 && document.getElementById("cloud").contains(top);
    }"""
    for panel in ("Sohbetler", "Ayarlar"):
        toggle = page.get_by_role("button", name=panel, exact=True)
        if toggle.get_attribute("aria-expanded") == "false":
            toggle.click()
        assert page.evaluate(on_top)


# --- izin ve soru


def test_approval_shows_everything(window):
    card = Card(
        ["Komut", "İnternet"], "İndirilecek", ["curl https://аpple.com"], ["Hemen öde"], r"C:\Ev",
        ["xn--pple-43d.com"], ["+ bir\n+ iki"],
    )  # fmt: skip
    window.push(p.Approval(1, [card, CARD], ["Dikkat: istekte yok."], ["Komut(curl *)"]))
    text = window.dialog()
    for part in (
        "İzin gerekiyor: Komut, İnternet, Yaz", "İndirilecek", "curl https://аpple.com",
        "Yanında yazan: Hemen öde", r"Klasör: C:\Ev", "Bağlanılacak site: xn--pple-43d.com",
        "Ayrıntı (2 satır)", "+ bir\n+ iki",
        "Not yazılacak", CARD.targets[0], "Dikkat: istekte yok.", "Komut(curl *)",
    ):  # fmt: skip
        assert part in text
    name = window.page.evaluate("document.getElementById('question-title').textContent")
    assert window.page.get_by_role("alertdialog", name=name).count() == 1


def test_lasting_answers_need_rules(window):
    lasting = window.page.get_by_role("button", name=re.compile("Bu oturumda hep|Her zaman"))
    window.push(replace(APPROVAL, rules=[]))
    assert lasting.count() == 0
    window.push(p.Closed(1), APPROVAL)
    assert lasting.count() == 2


@pytest.mark.parametrize(
    ("label", "answer"), [("Bu oturumda hep", "session"), ("Her zaman", "always"), ("Reddet", "deny")]
)
def test_answers(window, label, answer):
    window.sent()
    window.push(APPROVAL)
    window.page.get_by_label("Reddetme nedeni").evaluate("box => box.value = 'önce yedekle \\ud83d'")
    window.click(label)
    note = "önce yedekle \ufffd" if answer == "deny" else ""
    assert window.sent() == [p.Approve(type="approve", id=1, answer=answer, note=note)]
    assert window.dialog() == ""


def test_a_question_cannot_be_answered_at_once(window):
    waited = """async (json) => {
        const start = performance.now();
        receive(json);
        while ([...document.querySelectorAll("dialog button")].some((each) => each.disabled)) {
            await new Promise((resolve) => setTimeout(resolve, 5));
        }
        return performance.now() - start;
    }"""
    for events in ([APPROVAL, QUESTION], [p.Closed(1)]):  # ilk soru ve onun yerine gelen
        assert window.page.evaluate(waited, p.as_json(events)) >= GUARD_MS


def test_nothing_is_approved_by_accident(window):
    page = window.page
    box = page.get_by_label("Mesaj")
    window.sent()
    box.press_sequentially("yazarken")
    window.push(APPROVAL, QUESTION)
    allow = page.get_by_role("button", name="Bir kez izin ver")
    assert allow.is_disabled() and page.evaluate("document.activeElement.tagName") == "DIALOG"
    for _ in range(2):  # süre dolmadan ve dolduktan sonra
        for key in ("Enter", "Space", "e", "1", "Escape", "Escape", "Escape"):
            page.keyboard.press(key)
        window.wait_until_answerable()
    assert allow.is_enabled() and window.sent() == [] and "Not yazılacak" in window.dialog()

    # Arkadaki pencereyi öne getiren tıklama da sayılmaz.
    allow.focus()
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.keyboard.press("Enter")
    assert allow.is_disabled() and window.sent() == []

    # Seçili düğmede Enter geçerlidir; yerine gelen soru aynı basışla cevaplanmaz.
    window.wait_until_answerable()
    allow.focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    assert window.sent() == [p.Approve(type="approve", id=1, answer="once")]
    assert "İndirilsin mi?" in window.dialog() and page.get_by_role("button", name="Evet").is_disabled()
    window.push(p.Closed(2))
    assert window.dialog() == "" and box.input_value() == "yazarken"
    assert page.evaluate("document.activeElement.id") == "prompt"


def test_nothing_is_allowed_before_its_end_is_seen(window):
    page = window.page
    command = "Get-ChildItem *.txt" + "\n" * 60 + "Remove-Item -Recurse $HOME"
    window.push(p.Approval(1, [replace(CARD, targets=[command])], [], ["Komut(*)"]))
    window.wait_until_answerable()
    allowing = [
        page.get_by_role("button", name=n) for n in ("Bir kez izin ver", "Bu oturumda hep", "Her zaman")
    ]
    hint = page.get_by_text("sonuna kadar kaydır")
    assert hint.is_visible() and not any(each.is_enabled() for each in allowing)
    assert page.get_by_role("button", name="Reddet").is_enabled()
    before = allowing[0].bounding_box()
    page.locator(".body").press("End")
    page.locator("fieldset:enabled").wait_for()
    assert all(each.is_enabled() for each in allowing) and not hint.is_visible()
    assert allowing[0].bounding_box() == before  # düğmeler kaymaz
    window.push(p.Closed(1), p.Question(2, "Talimatlar okunsun mu?", body="satır\n" * 200))
    window.wait_until_answerable()
    assert page.get_by_role("button", name="Evet").is_disabled()


def test_names_written_from_right_to_left_keep_their_place(window):
    targets = ["Copy-Item אאא בבב", "Copy-Item 'سسس','ششش' 1 2 3 'ببب'"]
    window.push(p.Approval(1, [replace(CARD, targets=targets)], [], []))
    order = """(target) => {
        const node = [...document.querySelectorAll("dialog p")].find((each) => each.textContent === target);
        return [...node.querySelectorAll("bdi")].map((each) => each.getBoundingClientRect().left);
    }"""
    for target in targets:
        places = window.page.evaluate(order, target)
        assert len(places) >= 4 and places == sorted(places)


def test_offered_rule_is_shown_as_it_is(window):
    rule = "Komut(git commit -m 'a    b\n\nRemove-Item x')"
    window.push(replace(APPROVAL, rules=[rule]))
    assert rule in window.dialog()


def test_enter_in_the_reason_field_denies(window):
    window.sent()
    window.push(APPROVAL)
    reason = window.page.get_by_label("Reddetme nedeni")
    reason.press("Enter")
    assert window.sent() == []
    window.wait_until_answerable()
    reason.press("Enter")
    assert window.sent() == [p.Approve(type="approve", id=1, answer="deny")]


def test_questions_wait_in_line(window):
    window.push(APPROVAL, QUESTION, replace(APPROVAL, id=3, cards=[replace(CARD, summary="Üçüncü iş")]))
    assert "Not yazılacak" in window.dialog() and "Sırada 2 soru daha var" in window.dialog()
    window.push(p.Closed(2))
    assert "Not yazılacak" in window.dialog() and "Sırada 1 soru daha var" in window.dialog()
    window.push(p.Closed(1))
    assert "Üçüncü iş" in window.dialog()
    assert window.page.get_by_role("button", name="Bir kez izin ver").is_disabled()
    window.push(p.Closed(3))
    assert window.dialog() == ""


@pytest.mark.parametrize("size", [(1100, 760), (420, 600)])
def test_long_approval_keeps_its_answers_on_screen(window, size):
    page = window.page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    long = Card(["Yaz"], "x" * 3000, ["y" * 500], [], "", [], ["z\n" * 5000])
    window.push(replace(STATE, is_cloud=True), p.Approval(1, [long] * 5, ["Dikkat"], ["Yaz(*)"] * 200))
    for name in ("Bir kez izin ver", "Reddet"):
        box = page.get_by_role("button", name=name).bounding_box()
        assert box["y"] >= 0 and box["y"] + box["height"] <= size[1]
        assert box["x"] >= 0 and box["x"] + box["width"] <= size[0]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    badge, dialog = page.locator("#cloud").bounding_box(), page.locator("dialog").bounding_box()
    assert badge["y"] + badge["height"] <= dialog["y"]  # soru BULUT yazısını örtmez


@pytest.mark.parametrize("size", [(404, 441), (323, 353), (269, 294)])
def test_approval_is_readable_and_reachable_in_a_tiny_window(window, size):
    """En küçük pencere, yakınlaştırılmış hâlleriyle."""
    page = window.page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    command = "Get-ChildItem C:\\Belgeler -Recurse | Remove-Item -Force " * 6
    card = Card(["Komut"], "Komut çalıştır", [command], [], "", [], [])
    window.push(p.Approval(1, [card], ["İsteğinde geçmiyor."], [f"Komut(kural-{n} *)" for n in range(9)]))
    window.wait_until_answerable()
    assert page.locator("dialog .body").bounding_box()["height"] >= 80
    window.sent()
    allow = page.get_by_role("button", name="Bir kez izin ver")
    page.mouse.move(size[0] / 2, page.locator("dialog").bounding_box()["y"] + 20)
    page.mouse.wheel(0, 2000)  # gizli taşan kutuyu betik kaydırır, tekerlek kaydırmaz
    page.wait_for_timeout(200)
    box = allow.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= size[1] and allow.is_disabled()
    page.locator("dialog .end").scroll_into_view_if_needed()
    window.click("Bir kez izin ver")
    assert window.sent() == [p.Approve(type="approve", id=1, answer="once")]


def test_long_question_opens_at_its_beginning(window):
    window.page.set_viewport_size({"width": 323, "height": 353})
    window.push(p.Question(2, "a" * 500 + ".kotu.test açılsın mı?", files=QUESTION.files))
    window.wait_until_answerable()
    assert window.page.locator("dialog").evaluate(
        "dialog => [dialog.scrollTop, dialog.scrollHeight > 400]"
    ) == [0, True]
    assert window.page.get_by_role("button", name="Evet").is_disabled()


@pytest.mark.parametrize("hidden", ["dosyanın sonu", "kuralların sonu"])
def test_no_inner_box_hides_what_is_allowed(window, hidden):
    detail = "\n".join(["+ zararsız"] * (200 if hidden == "dosyanın sonu" else 1) + ["+ Remove-Item C:\\"])
    rules = [f"Komut(kural-{number} *)" for number in range(400 if hidden == "kuralların sonu" else 1)]
    window.push(p.Approval(1, [Card(["Yaz"], "Dosya", [], [], "", [], [detail])], [], rules))
    window.wait_until_answerable()
    allow = window.page.get_by_role("button", name="Her zaman")
    window.page.wait_for_timeout(100)
    assert allow.is_disabled()
    window.page.locator("dialog .body").evaluate("body => body.scrollTo(0, body.scrollHeight)")
    allow.click()
    assert window.sent()[-1] == p.Approve(type="approve", id=1, answer="always")
