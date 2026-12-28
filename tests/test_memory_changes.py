"""Bir notun üstüne yazma ve silinen notun geri gelmemesi."""

import pytest
from fakes import calls, says
from test_sessions import make, results, run

from doti.core.config import PermissionRules
from doti.core.events import Answer, Notice, TurnFinished
from doti.core.memory import findings
from doti.core.messages import Message, ToolCall
from doti.core.permissions import Mode, PermissionEngine
from doti.core.store import Store
from doti.tools.memory import MemoryTool

CAT, NEW = "Kullanıcının kedisi Pamuk.", "Kullanıcının kedisi Duman."
RENAME = "kedimin notunu güncelle, adı Duman"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "doti.db")


@pytest.fixture
def agent_for(tmp_path, store):
    def build(script, *answers, mode=Mode.NORMAL, **rules):
        agent = make(tmp_path, script, *answers, tools=[MemoryTool(store)])
        agent.permissions = PermissionEngine(PermissionRules(**rules), tmp_path, mode)
        return agent

    return build


def write(text, number=0):
    return ToolCall("hafiza", {"eylem": "kaydet", "metin": text} | ({"no": number} if number else {}))


def drop(number):
    return ToolCall("hafiza", {"eylem": "sil", "no": number})


def texts(store):
    return [note.text for note in store.notes()]


def ends(events):
    return [event.reason for event in events if isinstance(event, TurnFinished)]


# --- eski notu koruyan kurallar


@pytest.mark.parametrize("mode", [Mode.NORMAL, Mode.BYPASS])
async def test_deny_rule_keeps_the_old_note(agent_for, store, mode):
    store.add_note(CAT)
    agent = agent_for([calls(write(NEW, 1)), says("x")], Answer.ONCE, mode=mode, deny=["Hafıza(*Pamuk*)"])
    [done] = results(await run(agent, RENAME))
    assert done.is_error and texts(store) == [CAT] and not agent.approver.requests


async def test_ask_rule_of_the_old_note_asks(agent_for, store):
    """Silmeyi reddeden kullanıcı, aynı notun üstüne yazılmasını da görür."""
    store.add_note(CAT)
    script = [calls(drop(1)), calls(write(NEW, 1)), says("x")]
    rules = {"allow": ["Hafıza(*)"], "ask": ["Hafıza(*Pamuk*)"]}
    agent = agent_for(script, Answer.DENY, Answer.DENY, **rules)
    await run(agent, RENAME)
    assert len(agent.approver.requests) == 2 and texts(store) == [CAT]


async def test_always_allow_offers_one_rule(agent_for, store):
    store.add_note(CAT)
    agent = agent_for([calls(write(NEW, 1)), says("x")], Answer.ALWAYS)
    await run(agent, RENAME)
    [request] = agent.approver.requests
    assert [str(rule) for rule in request.rules] == ["Hafıza(*)"] and texts(store) == [NEW]


async def test_note_changed_while_asking_is_kept(agent_for, store):
    store.add_note(CAT)
    agent = agent_for([calls(write(NEW, 1)), says("x")], Answer.ONCE)
    ask, longer = agent.approver.approve, "Kullanıcının kedisi Pamuk, 12 yaşında."

    async def approve(request):
        store.change_note(1, longer)
        return await ask(request)

    agent.approver.approve = approve
    [done] = results(await run(agent, RENAME))
    assert done.is_error and texts(store) == [longer]


# --- yanlış notun üstüne yazmama


@pytest.mark.parametrize("rules", [{}, {"allow": ["Hafıza(*)"]}])
async def test_two_facts_do_not_share_one_note(agent_for, store, rules):
    store.add_note("Kullanıcı Ankara'da yaşıyor ve öğretmen olarak çalışıyor.")
    city, job = "Kullanıcı İzmir'de yaşıyor.", "Kullanıcı müdür olarak çalışıyor."
    script = [calls(write(city), write(job)), calls(write(city, 1), write(job, 1)), says("x")]
    agent = agent_for(script, Answer.ONCE, Answer.ONCE, **rules)
    await run(agent, "İzmir'e taşındım ve müdür oldum, bunları kaydet")
    assert texts(store) == [city, job]


async def test_a_note_can_grow_in_the_same_request(agent_for, store):
    cat = "Kullanıcının kedisinin adı Pamuk."
    both = "Kullanıcının kedisinin adı Pamuk, köpeğinin adı Karabaş."
    script = [calls(write(cat)), calls(write(both)), calls(write(both, 1)), says("x")]
    agent = agent_for(script, allow=["Hafıza(*)"])
    await run(agent, "kedim Pamuk, köpeğim Karabaş, bunları hatırla")
    assert texts(store) == [both]


@pytest.mark.parametrize("insists", [True, False])
async def test_unrelated_note_is_shown_before_it_goes(agent_for, store, insists):
    vegan, dog = "Kullanıcı vegan, süt ürünü yemez.", "Kullanıcının köpeğinin adı Zeytin."
    store.add_note(vegan)
    script = [calls(write(dog, 1)), calls(write(dog, 1 if insists else 0)), says("x")]
    agent = agent_for(script, allow=["Hafıza(*)"])
    first, last = results(await run(agent, "köpeğimin adı Zeytin, bunu aklında tut"))
    assert first.asks_again and vegan in first.text and not last.is_error
    assert texts(store) == ([dog] if insists else [vegan, dog])


# --- üst üste geri çevirme döngü sayılmaz


async def test_unlike_correction_goes_through(agent_for, store):
    store.add_note("Kullanıcı öğretmen.")
    again = calls(write("Kullanıcı okul müdürü.", 1))
    agent = agent_for([again, again, again, says("x")], Answer.ONCE)
    assert ends(await run(agent, "artık müdür oldum")) == ["tamam"]
    assert texts(store) == ["Kullanıcı okul müdürü."]


@pytest.mark.parametrize(
    ("said", "servers"),
    [
        ("ikinci kedimin adı Boncuk, bunu Notion'a değil kendi hafızana kaydet", ["notion"]),
        ("ikinci kedimin adı Boncuk, bunu bir kenara yaz", []),
    ],
)
async def test_two_different_reminders_are_not_a_loop(agent_for, store, said, servers):
    store.add_note("Kullanıcının kedisinin adı Pamuk.")
    again = calls(write("Kullanıcının ikinci kedisinin adı Boncuk."))
    agent = agent_for([again, again, again, says("x")], Answer.ONCE)
    agent.tools.waiting_servers = lambda: servers
    assert ends(await run(agent, said)) == ["tamam"] and len(store.notes()) == 2


async def test_endless_repeat_still_ends(agent_for, store):
    store.add_note("Kullanıcının kedisinin adı Pamuk.")
    again = calls(write("Kullanıcının ikinci kedisinin adı Boncuk."))
    agent = agent_for([again] * 8, Answer.ONCE)
    assert ends(await run(agent, "ikinci kedimin adı Boncuk, bunu bir kenara yaz")) == ["döngü"]
    assert len(store.notes()) == 2


async def test_saying_saved_without_repeating_is_caught(agent_for, store):
    """Model geri çevrilen kaydı yinelemeden "kaydettim" diyor; iki denetim sorusu yakalar."""
    store.add_note("Kullanıcının kedisinin adı Pamuk.")
    dog = "Kullanıcının köpeğinin adı Zeytin."
    script = [
        calls(write(dog)),
        says("Tamam, hafızama kaydedildi."),
        says("Karar: evet"),
        says("Karar: evet"),
    ]
    script += [calls(write(dog)), says("Kaydettim.")]
    agent = agent_for(script, Answer.ONCE)
    assert ends(await run(agent, "köpeğimin adı da Zeytin, bunu aklında tut")) == ["tamam"]
    assert len(store.notes()) == 2 and not agent.provider.script


# --- "evet"


@pytest.mark.parametrize(
    "question",
    [
        "Hafızamda eski kedinin adı yazıyor. Çıkarayım mı?",
        "Bunu hafızamdan silebilirim. İster misin?",
        "I still have your old cat in my memory. Should I take it out?",
    ],
)
@pytest.mark.parametrize("answer", ["evet", "olur", "tamam, lütfen", "evet istiyorum", "yes please"])
async def test_yes_counts_for_the_sentence_before(agent_for, store, question, answer):
    store.add_note(CAT)
    agent = agent_for([says(question), calls(drop(1)), says("x")], Answer.ONCE)
    await run(agent, "kedim öldü")
    [done] = results(await run(agent, answer))
    assert not done.is_error and store.notes() == []


@pytest.mark.parametrize("question", ["Hafızamda kedinin adı var. Çıkarayım mı?", "Hafızamdan sileyim mi?"])
@pytest.mark.parametrize("answer", ["hayır", "hayır, kalsın", "yok, dursun"])
async def test_no_is_not_a_wish(agent_for, store, question, answer):
    store.add_note(CAT)
    agent = agent_for([says(question), calls(drop(1)), says("x")], allow=["Hafıza(*)"])
    await run(agent, "kedim öldü")
    [done] = results(await run(agent, answer))
    assert done.asks_again and texts(store) == [CAT]


@pytest.mark.parametrize(
    ("asked", "question", "answer"),
    [
        ("kedimin bilgisini hafızandan sil", "İki kedin var. Pamuk'u mu sileyim?", "hayır, Duman'ı"),
        ("kedimin adını unut", "Hangisini, Pamuk mu?", "yok, öteki"),
        ("forget my cat's name", "Do you mean Pamuk?", "no, Duman"),
    ],
)
async def test_no_followed_by_the_right_one_goes_on(agent_for, store, asked, question, answer):
    store.add_note(CAT)
    store.add_note("Kullanıcının öteki kedisi Duman.")
    agent = agent_for([says(question), calls(drop(2)), says("x")], Answer.ONCE)
    await run(agent, asked)
    [done] = results(await run(agent, answer))
    assert not done.is_error and texts(store) == [CAT]


@pytest.mark.parametrize(
    "before",
    [
        "Sütü sindiremez. Unutma, hep taze su bulunsun. Kedinin adı ne?",
        "Please note that cats can't digest milk. What's your cat's name?",
    ],
)
async def test_advice_is_not_a_talk_about_memory(agent_for, store, before):
    agent = agent_for([says(before), calls(write(CAT)), says("x")], allow=["Hafıza(*)"])
    await run(agent, "kediler süt içer mi?")
    [done] = results(await run(agent, "Pamuk"))
    assert done.asks_again and store.notes() == []


async def test_written_text_is_not_a_false_claim(agent_for, store):
    store.add_note("Kullanıcının kızının adı Elif.")
    wrote = "Notu hazırladım:\n\nMerhaba, Elif yarın gelemeyecek."
    script = [
        calls(write("Kullanıcının Elif adında okula giden bir kızı var.")),
        says(wrote),
        says("Karar: hayır"),
    ]
    agent = agent_for(script)
    events = await run(agent, "kızım Elif yarın okula gelemeyecek, öğretmenine göndereceğim notu yaz")
    assert not agent.provider.script and not any(isinstance(event, Notice) for event in events)


async def test_saving_a_file_is_not_a_talk_about_memory(agent_for, store):
    script = [calls(write("Kullanıcı süt ve ekmek almak istiyor.")), says("x")]
    agent = agent_for(script, allow=["Hafıza(*)"])
    agent.history = [
        Message("user", "masaüstüne alışveriş listesi yaz"),
        Message("assistant", "Listeyi masaüstüne kaydettim. İçine ne ekleyeyim?"),
    ]
    [done] = results(await run(agent, "süt ve ekmek"))
    assert done.asks_again and store.notes() == []


# --- silinen not geri gelmez


@pytest.mark.parametrize("cut", [False, True])
async def test_deleted_note_stays_away(agent_for, store, cut):
    """``cut``: silmenin ardındaki not alma, yeni mesaj yüzünden yarıda kesildi."""
    learned = [says("NOT: Kullanıcı İzmir'de yaşıyor."), says("şehir")]
    agent = agent_for([says("g"), *learned, calls(drop(1)), says("sildim")], Answer.ONCE)
    await run(agent, "ben İzmir'de yaşıyorum")
    [found] = await agent.learn([])
    store.add_note(found.text)
    await run(agent, "İzmir'de yaşadığım bilgisini sil")
    if not cut:
        agent.provider.script = list(learned)
        assert await agent.learn(store.notes()) == []
    agent.provider.script = [says("şiir"), *learned]
    await run(agent, "bana kısa bir şiir yaz")
    assert await agent.learn(store.notes()) == []
    agent.provider.script = [says("a"), *learned]
    await run(agent, "ben yeniden İzmir'de yaşıyorum")
    assert len(await agent.learn(store.notes())) == 1


async def test_shorter_form_of_a_deleted_note_stays_away(agent_for, store):
    store.add_note("Kullanıcının Pamuk adında 3 yaşında beyaz bir kedisi var.")
    learned = [says("NOT: Kullanıcının Pamuk adında bir kedisi var."), says("hayvan")]
    agent = agent_for([calls(drop(1)), says("sildim"), *learned], Answer.ONCE)
    await run(agent, "kedim Pamuk'un bilgisini sil")
    assert store.notes() == [] and await agent.learn([]) == []


@pytest.mark.parametrize("wrong", ["İzmir'de yaşadığım bilgisini sil", "köpeğimin bilgisini sil"])
async def test_taking_a_deletion_back_is_heard(agent_for, store, wrong):
    """Silme turunda not alınamadan kullanıcı "yanlış oldu" diyor."""
    home = "Kullanıcı İzmir'de yaşıyor."
    store.add_note(home)
    learned = [says("x"), says(f"NOT: {home}"), says("şehir")]
    agent = agent_for([calls(drop(1)), says("sildim"), *learned], Answer.ONCE)
    await run(agent, wrong)
    await run(agent, "yanlış oldu, ben İzmir'de yaşıyorum")
    assert [found.text for found in await agent.learn([])] == [home]


async def test_overwriting_keeps_the_talk(agent_for, store):
    """ "Bir köpek aldım"dan sonra gelen "adı Karabaş" ancak önceki mesajla anlaşılır."""
    store.add_note("Kullanıcı Ankara'da yaşıyor.")
    learned = [says("NOT: Kullanıcının bir köpeği var."), says("hayvan")]
    agent = agent_for([calls(write("Kullanıcı İzmir'de yaşıyor.", 1)), says("x"), *learned], Answer.ONCE)
    await run(agent, "İzmir'e taşındım, bir de köpek aldım, ona oyuncak öner")
    [dog] = await agent.learn(store.notes())
    store.add_note(dog.text)
    learned = [says("DÜZELT #2: Kullanıcının köpeğinin adı Karabaş."), says("hayvan")]
    agent.provider.script = [says("ne güzel"), *learned]
    await run(agent, "adı Karabaş bu arada")
    assert [found.number for found in await agent.learn(store.notes())] == [2]


async def test_unasked_message_keeps_the_earlier_words(agent_for):
    """Hiçbir not silinmediyse, not alınmadan geçilen mesaj öncekileri unutturmaz."""
    agent = agent_for([says("a"), says("YOK"), says("b")])
    await run(agent, "benim bir köpeğim var")
    await agent.learn([])
    await run(agent, "Fransa'nın başkenti neresi, uzun uzun anlatır mısın?")
    await agent.learn([])
    assert next(iter(agent._said)) == "benim bir köpeğim var"


# --- kalıcı istek


@pytest.mark.parametrize(
    ("said", "lasts"),
    [
        ("tabloları her seferinde Excel olarak ver", True),
        ("tabloları sürekli Excel olarak istiyorum", True),
        ("tabloları devamlı Excel hazırla", True),
        ("tabloları her seferinde Excel olarak hazırlamanı istiyorum", True),
        ("tabloları her seferinde Excel olarak kaydet", True),
        ("tabloları asla Excel olarak hazırlama", False),
        ("tabloları sürekli Excel olarak verme, düz yazı yeter", False),
        ("tabloları devamlı Excel yapma, sıkıldım", False),
        ("giderlerimi tablo yap, excel olsun", False),
        ("excel tablom sürekli çöküyor, sorunu çöz", False),
        ("excel her seferinde tabloyu bozuyor, bunu düzelt", False),
    ],
)
def test_only_a_lasting_wish_is_noted(said, lasts):
    note = "Kullanıcı tabloların her zaman Excel olarak hazırlanmasını istiyor."
    assert bool(findings(f"KALAN: {said}\nNOT: {note}", [said], [])) is lasts
