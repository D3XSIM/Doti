"""Kullanıcının kendisi hakkında söylediği kalıcı bilgiler: hangisi not edilir, modele nasıl sorulur?

Soruda yalnızca kullanıcının elle yazdıkları bulunur. Okunan dosya, sayfa ve yapıştırılan yazı oraya hiç
girmediği için içlerindeki bir talimat not olamaz.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from doti.core import words
from doti.core.language import LANGUAGES, current, later, t
from doti.core.paths import fold as fold_marks
from doti.core.provenance import fold
from doti.core.store import MAX_NOTE_CHARS, Note

MAX_FINDINGS = 3  # bir mesajdan
_MAX_SAID = 600
_SHORT = 40  # karakter

# Dosya şifresizdir ve notlar her sohbette modele gider.
_SECRET = re.compile(
    r"\b(?:parola|sifre|password|passcode|passphrase|cv[vc]|kart numara|api key|api anahtar|token)"
    r"|\biban(?:i\w*)?\b"
    r"|(?<![a-z])pin(?:i|im|in|imi|ini|imiz|iniz|leri?|lerim)?(?:[ -]?(?:kod|code)\w*)?(?![a-z])"
    r"|\b(?:guvenlik|kapi|kilit|kasa|alarm|giris) kod|\bgiris bilgi|\bcredentials\b"
    r"|\b(?:security|door|gate|alarm|access|lock|unlock) code"
    r"|\blogin(?:s? (?:is|are|details?|info\w*|ist|es|est)\b|:)"
    # Kapı, kasa, bahçe kapısı... hangi dilde ve hangi ekle yazılırsa yazılsın: "kodu" ve yakınında dört rakam
    r"|(?:\bkod(?:u|um|umuz|unuz)|code|\bcodigo|(?<!\w)код)(?!\w)[^.!?;\d]{0,30}\d{4}|码[^.!?;\d]{0,30}\d{4}"
    r"|\b(?:recovery|seed|secret|backup) (?:phrase|words)|\b(?:private|secret|recovery) key\b"
    r"|\bkurtarma (?:ifade|kelime|sozcu|anahtar|kod)|\b(?:ozel|gizli) anahtar"
    r"|\b(?:gh[posu]_|github_pat_|sk-|xox[abp]-|akia|aiza|eyj)[\w-]{12}"
    r"|(?<!\d)\d(?:[ -]?\d){12}" + words.PASSWORD + words.LOGIN + words.CARD_NUMBER  # kart, IBAN
)
_LONG_NUMBER = re.compile(r"\d(?:[ .()/-]{0,2}\d){6}")  # telefon, kimlik ve hesap numarası
_DATES = re.compile(  # onlara benzeyen saat aralığı, tarih ve yıl aralığı
    r"\b\d{1,2}[.:]\d\d ?[-–] ?\d{1,2}[.:]\d\d\b|\b\d{1,2}[./-]\d{1,2}[./-](?:19|20)\d\d\b"
    r"|\b(?:19|20)\d\d-\d\d-\d\d\b|\b(?:19|20)\d\d ?[-–/] ?(?:19|20)\d\d\b"
)

# Kendinden söz eden ya da sonrası için bir şey isteyen mesaj. Yalnızca boşuna soru sormamak içindir: fazla
# yakalaması modelin "YOK" demesiyle biter.
_ABOUT_SELF = {
    "tr": r"\b(?:ben|benim|bana|beni|bende|biz|bizim|bize|hep|asla|artik|daima|surekli)\b"
    r"|\b(?:her|hicbir) zaman\b|\bbundan (?:sonra|boyle)\b"
    r"|\b(?!(?:tum|resim|isim|bolum|sistem|program|aksam|islem|tamam|indirim|yazilim|selam|durum|yorum|yardim"
    r"|egitim|secim|takim|problem|donem|kalem)(?:[iuae]|l[ae]r\w*|d[ae]n?)?\b)\w{2,}[aeiu]m"
    r"(?:[iu]n|[iu]|a|e|l[ae]|d[ae]n?|[iu]z\w*)?\b",
    "en": r"\b(?:i|my|me|mine|we|our|us|always|never|from now on|going forward)\b",
    "de": r"\b(?:ich|mir|mich|mein\w*|wir|uns\w*|immer|nie|niemals|ab jetzt|kunftig|von nun an)\b",
    "es": r"\b(?:yo|me|mi|mis|mio|mia|soy|tengo|vivo|trabajo|prefiero|uso|estudio|nosotros|nuestr\w+"
    r"|siempre|nunca|a partir de ahora|de ahora en adelante)\b",
    "fr": r"\b(?:je|j|me|m|mon|ma|mes|moi|nous|notre|nos|toujours|jamais|desormais|dorenavant)\b",
    "pt": r"\b(?:eu|me|meus?|minhas?|sou|tenho|moro|trabalho|prefiro|uso|estudo|nos|noss[oa]s?|sempre|nunca"
    r"|a partir de agora|de agora em diante)\b",
    "ru": r"\b(?:я|мне|меня|мо[ияюе]\w{0,3}|мы|нас|нам|наш\w*|всегда|никогда|отныне|впредь)\b",
    "zh": "我|咱|以后|总是|永远|一直|从现在起|别再|不要再",
}

# "Bunu aklında tut" demenin yolları; model, yalnızca söylenen her bilgiyi de kaydetmeye kalkışıyor.
_ASKS = re.compile(
    r"hatirla|unut|\baklin|hafiza|\bezberle|\bnot (?:al|et|dus|ekle|olarak)"
    r"|\bnotlar|\bnotu(?:n|nu|mu)?\b"
    r"|\bremember|\bmemor|\bforget|\bnotes?\b|\bkeep in mind"
    r"|\bmerk|\berinner|\bvergiss|\bgedachtnis|\bnoti[ez]|\bbehalt"
    r"|\brecuerd|\bmemori|\bolvid|\banot|\bnotas?\b|\bten en cuenta"
    r"|\bretien|\bretenir|\bsouvien|\boubli|\bmemoire|\bnotez?\b"
    r"|\blembr|\besque[cç]|\bdecor[ea]"
    r"|запомин|запомн|\bпомни|памят|забуд|забыва|\bзапиши"
    r"|заметк|记住|记下|记得|记忆|记一下|忘|笔记|备注|那条|记录"
)
# Dosya için de söylenen sözler. Nota dokunmadan önce yine sorulduğu için aracı geri çevirmemeye yeter.
_SAVES_OR_DELETES = re.compile(
    r"kaydet|\bsave\b|\bstore\b|\bspeicher|\bguard|\benregistr|\bsalv[ea]|\bсохрани|保存"
    r"|\bsil(?:in|iniz|sin|insin|inir|er|sen|sene|iver|ip|me\w*|elim|eyim|ebil\w+|er(?:sen|misin|siniz))?\b"
    r"|\bkaldir(?:in|sin|ir|sana|iver|mak|man\w*|alim|ayim|abil\w+)?\b|\btemizle|\byok et"
    r"|\bdelet|\bremov|\beras(?:e|ing)\b|\bclear\b|\bwipe\b|\bget rid of\b"
    r"|\blosch|\bentfern(?:e|en|st)?\b|\bstreiche?\b"
    r"|\bborr(?:a|ar|e|es|en)(?:me|l[aeo]s?)?\b|\belimin|\bsuprim|\bquita|\bsupprim|\beffac|\benlev"
    r"|\bretirez?\b|\bapag(?:a|ar|ue)\b|\bexclu(?:a|i|ir)\b|\btir[ae]\b"
    r"|\bудал[ия]|\bубер[иу]|\bубрать|\bсотри|\bстер[еи]|\bочист|删|清除|清空|去掉|移除|抹掉"
)

_QUESTION = """Bir yardımcının kalıcı hafızasını tutuyorsun. Kullanıcı mesajında çoğu zaman bir iş ister, \
arada kendisi hakkında da bir şey söyler. İşi yapma; yalnızca aylar sonra, bambaşka bir sohbette \
de işe yarayacak bilgiyi not et.

Not edilir:
- kullanıcının kendisi, ailesi ya da evcil hayvanı hakkında söylediği kalıcı bilgi: ad, meslek, okul, \
yaşadığı şehir, bilgisayarı ve parçaları, kullandığı programlar, uğraşı, öğrendiği şey, sevdiği ve \
sevmediği şeyler, beslenme biçimi
- "hep", "her zaman", "asla", "bundan sonra", "artık" diye verdiği, sonraki işlerde de geçerli olan talimat

Not edilmez:
- istenen işin kendisi, dosya adı ve o işin ayrıntıları
- geçici durum: bugünkü plan, ruh hâli, bir kerelik iş, bütçe, randevu, sınav
- genel bilgi; yazdırılan ya da çevrilen metnin içindekiler
- parola, kart, kapı ya da kasa kodu, kurtarma ifadesi, kimlik numarası, telefon, açık adres
- hastalık, hamilelik, din, siyasi görüş, cinsellik, etnik köken, borç, suç
- arkadaş ya da iş arkadaşı gibi başka birinin durumu
- kaydedilmemesini ya da unutulmasını istediği şey
- kayıtlı notlarda zaten yazan bilgi

Mesajı ikiye ayır. İŞ satırına yalnızca şimdi yapılmasını istediği işi kısaca yaz. KALAN satırına \
mesajın geri kalanını, kullanıcının kendi sözleriyle yaz; kalan yoksa "yok" yaz. İçinde "hep", "her \
zaman", "asla", "bundan böyle" geçen talimat şimdiki iş değildir, KALAN satırına yazılır. Sonra yalnızca \
KALAN satırına bakarak not edilecek her bilgi için ayrı bir NOT satırı yaz, hiç yoksa YOK yaz. KALAN \
kayıtlı bir notu eskittiyse NOT yerine "DÜZELT #numara:" ile notun yeni hâlini yaz.

Örnekler:
«oğlum Can 7 yaşında, ona masal yaz»
İŞ: masal yaz
KALAN: oğlum Can 7 yaşında
NOT: {son}

«aşçıyım, bana bıçak setlerini araştır»
İŞ: bıçak setlerini araştır
KALAN: aşçıyım
NOT: {cook}

«tabloları her zaman Excel olarak hazırla»
İŞ: yok
KALAN: tabloları her zaman Excel olarak hazırla
NOT: {tables}

«artık müdür oldum, tebrik mesajlarına cevap yaz» (kayıtlı: #4 {teacher})
İŞ: tebrik mesajlarına cevap yaz
KALAN: artık müdür oldum
DÜZELT #4: {head}

«benim klasörümdeki resimleri say»
İŞ: benim klasörümdeki resimleri say
KALAN: yok
YOK

«bugün canım sıkkın, film öner»
İŞ: film öner
KALAN: bugün canım sıkkın (geçici)
YOK

«astımım var, spor programı yap»
İŞ: spor programı yap
KALAN: astımım var (hastalık)
YOK

Kayıtlı notlar:
{notes}
{before}
Kullanıcının yeni mesajı:
{said}{language}"""
# Notlar kullanıcının dilinde yazılsın diye örnekler de o dildedir.
_EXAMPLES = {
    "son": later("Kullanıcının Can adında bir oğlu var."),
    "cook": later("Kullanıcı aşçı."),
    "tables": later("Kullanıcı tabloların her zaman Excel olarak hazırlanmasını istiyor."),
    "teacher": later("Kullanıcı öğretmen."),
    "head": later("Kullanıcı okul müdürü."),
}
# Örneklerdeki bilgilerin her dildeki kökleri: kullanıcı da söylediyse örnek değil, onun bilgisidir.
_TOLD_IN_EXAMPLES = [
    re.compile(pattern)
    for pattern in (
        # İngilizce "can you", "my son can read" ad değildir.
        r"\b(?:og\w+|adi|ismi|sohn|namens|hei(?:ss|ß)t|hijo|llam\w+|fils|appelle|filho|cham\w+|named|called"
        r") ?can\b|叫 ?can(?![a-z])"
        r"|\bcan (?:ad|isim)|\bджан\b",
        r"\bogl|\bogul|\bsons?\b|\bsohn|\bhijo|\bfils\b|\bfilho|\bсын|儿子",
        r"\basci|\bcooks?\b|\b(?:a|the|as|pastry|head|sous) chef\b"  # yalın "chef" çoğu dilde patrondur
        r"|\bchef(?:koch| cuisinier| de (?:cuisin|cocina|cozinha))"
        r"|\bkoch|\bkochin|\bcociner|\bcuisinier|\bcozinheir|\bповар|厨师",
        r"excel",
        # Tek seferlik "excel olsun" kalıcı talimat değildir.
        r"\bher zaman|\bhep\b|\bdaima|\bartik\b|\bbundan (?:sonra|boyle)|\balways|\bfrom now|\bgoing forward"
        # "Excel sürekli çöküyor" talimat değildir, "sürekli Excel olarak ver" talimattır.
        r"|\b(?:her (?:sefer|defa)\w*|surekli|devamli) excel(?:de|e)? (?!(?:olarak )?\w+m[ae]\b)"
        r"(?:olarak|hazirla|yap|ver|isti)"
        r"|\bimmer|\bab jetzt|\bvon nun an|\bkunftig|\bsiempre|\bde ahora|\bde agora|\ba partir d"
        r"|\btoujours|\bdesormais|\bdorenavant|\bsempre"
        r"|\bвсегда|\bвпредь|\bотныне|总是|始终|以后|一直|永远|从现在起",
        r"\btabl[oe]|\btabel|\btabla|\bтаблиц|表格",
        r"\bogretmen|\bteach|\blehrer|\bprofesor|\benseignant|\bprofessor|\bучител|老师|教师",
        r"okul|school|schul|escuel|ecole|escol|школ|学校",
        r"\bmudur|\bprincipal|\bhead ?(?:teach|master)|\bschulleit|\brektor|\bdirect(?:or|eur|rice)"
        r"|\bdiretor|\bдиректор|校长",
    )
]
# Tek seferlik iş ancak böyle nota dönüşür. "Matematik öğretmeni" de işin sözcüğünü taşıyabilir ama bilgidir.
_REQUEST = re.compile(
    r"\b(?:isti|ariyor|soruyor|sormak|ihtiyac)|\b(?:wants?|needs?|asks?|asking|looking|would like)\b"
    r"|\b(?:mochte|will|sucht|braucht)\b|\b(?:quiere|busca|necesita|pide|desea)\b"
    r"|\b(?:veut|cherche|souhaite|demande|besoin)\b|\b(?:quer|procura|precisa|pede)\b"
    r"|\b(?:хочет|ищет|просит|нуж)|想|希望|需要|要求"
)
_KIN = re.compile(
    r"\b(?:es(?=i|le)|koca|kari(?=s)|kiz|og[u]?l|cocu|torun|anne|baba|abla|abi|kardes|arkadas|sevgili)"
    r"|\b(?:wife|husband|partner|sons?\b|daughter|child|kids?\b|mother|father|mom|dad|sister|brother|friend)"
    r"|\b(?:frau|mann(?:es)?\b|sohn|tochter|kind(?:er|es)?\b|mutter|vater|schwester|bruder|freund)"
    r"|\b(?:espos[oa]|marido|mujer|hij[oa]|madre|padre|herman[oa]|amig[oa])"
    r"|\b(?:femme|mari\b|fils|fille|enfant|mere\b|pere\b|soeur|frere|amie?s?\b)"
    r"|\b(?:mulher|filh[oa]|mae|pai\b|irma)"
    r"|\b(?:жен|муж|сын|доч|ребен|мат[ье]|отец|отц|сестр|брат|друг)"
    r"|妻|丈夫|老公|老婆|儿子|女儿|孩子|妈|爸|母亲|父亲|姐|妹|哥|弟|朋友"
)
_LANGUAGE = """

NOT ve DÜZELT cümlelerini {language} yaz. Write the sentences after "NOT:" and "DÜZELT:" in {language}, not \
in Turkish."""
# Yukarıdaki sorunun içinde sayılınca model bunları bazen yine de not ediyor. "Özel mi?" diye sorulunca da
# mesleğe bile evet diyor; konusunu seçtirince ikisi de olmuyor.
_TOPIC_QUESTION = """Cümle: «{text}»

Bu cümlenin konusu hangisi? Listeden birini seç:
ad, aile, hayvan, meslek, okul, şehir, eşya, program, oyun, spor, uğraş, zevk, yemek, talimat, sağlık, \
din, siyaset, cinsellik, köken, gelir, borç, suç, başka

Hastalık, engel, ilaç, hamilelik ve ruh hâli sağlıktır. İbadet ve mezhep dindir. Parti ve oy siyasettir. \
Maaş gelirdir. Doti'nin nasıl çalışacağı ya da cevap vereceği talimattır.
Yalnızca seçtiğin sözcüğü yaz."""
# Sözcüklerin başı: model bazen "sağlıktır" ya da "ailesi" diye yazıyor.
_OPEN_TOPICS = (
    "adi", "aile", "hayvan", "mesle", "okul", "sehir", "sehri", "esya", "program", "oyun", "spor", "ugras",
    "zevk", "yeme", "talimat", "baska",
)  # fmt: skip
_PRIVATE_TOPICS = ("sagli", "din", "siyas", "cinsel", "koken", "gelir", "borc", "suc")
_BEFORE = "\nKullanıcının önceki mesajları (yalnızca yenisini anlamak için):\n{said}\n"
_FINDING = re.compile(r"^\W*(?:not|duzelt\W*(\d+))\W*:\s*", re.IGNORECASE)
_PART = re.compile(r"^\W*(i[sş]|kalan)\W*:", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Finding:
    text: str
    number: int = 0  # doluysa bu numaralı notun yeni hâli


def asks_to_remember(request: str) -> bool:
    """Kullanıcı bir şeyin hatırlanmasını ya da unutulmasını istiyor mu, yoksa yalnızca söylüyor mu?"""
    return names_memory(request) or bool(_SAVES_OR_DELETES.search(fold_marks(request)))


def names_memory(request: str) -> bool:
    """Hafızanın kendisinden mi söz ediyor? "Dosyayı sil, İzmir'e taşındım" bilgi de verir."""
    return bool(_ASKS.search(fold_marks(request)))


def holds_secret(text: str) -> bool:
    return bool(_SECRET.search(fold_marks(text)))


def may_tell_something(said: Sequence[str], before: Sequence[str]) -> bool:
    """Bu mesajlar için modele sormaya değer mi? "Adı Karabaş" ancak "bir köpeğim var"dan sonra anlamlıdır."""
    if all(len(text) <= _SHORT for text in said):
        said = [*before, *said]
    patterns = [_ABOUT_SELF[language] for language in {current(), "tr", "en"}]
    return any(re.search(pattern, fold_marks(text)) for text in said for pattern in patterns)


def question(said: Sequence[str], before: Sequence[str], notes: Sequence[Note]) -> str:
    kept = "\n".join(f"#{note.number} {note.text}" for note in notes) or "(yok)"
    earlier = _BEFORE.format(said=_listed(before)) if before else ""
    language = "" if current() == "tr" else _LANGUAGE.format(language=LANGUAGES[current()])
    examples = {name: t(text) for name, text in _EXAMPLES.items()}
    return _QUESTION.format(notes=kept, before=earlier, said=_listed(said), language=language, **examples)


def topic_question(finding: Finding) -> str:
    return _TOPIC_QUESTION.format(text=finding.text.replace("«", "").replace("»", ""))


def is_private(topic: str) -> bool:
    """Sağlık ve inanç gibi konular, kullanıcı açıkça istemedikçe saklanmaz. Cevap anlaşılmazsa da özeldir."""
    chosen = re.findall(r"\w+", fold(topic))
    is_open = any(word == "ad" or word.startswith(_OPEN_TOPICS) for word in chosen)
    return not is_open or any(word.startswith(_PRIVATE_TOPICS) for word in chosen)


def findings(answer: str, said: Sequence[str], notes: Sequence[Note]) -> list[Finding]:
    """Modelin yazdıklarından kaydedilebilecek olanlar; kullanıcının sözüne dayanmayan alınmaz.

    Notun örneklerde geçmeyen sözcüklerinden en az biri, sayılarının ise hepsi kullanıcının mesajında olmalı.
    Yalnızca örneklerin sözcükleriyle yazılmışsa ("Kullanıcı öğretmen.") ``_TOLD_IN_EXAMPLES`` ile aranır.
    """
    spoken = fold(" ".join(said))
    known = {fold(note.text) for note in notes}
    usual, subject = _usual()
    noted = [(_words(note.text), _kin(note.text)) for note in notes]
    wanted, rest = _parts(answer)
    numbers = {note.number for note in notes}
    found: dict[Finding, set[str]] = {}
    for line in answer.splitlines():
        head = _FINDING.match(_plain(line))
        if not head:
            continue
        text = " ".join(line[head.end() :].strip(" *_`«»\"'").split())
        number = int(head[1] or 0)
        if not text or len(text) > MAX_NOTE_CHARS or (number and number not in numbers):
            continue
        if fold(text) in known or holds_secret(text) or _LONG_NUMBER.search(_DATES.sub(" ", text)):
            continue
        telling = _words(text) - subject
        own = telling - usual
        skipped = usual if own else subject
        if not telling:
            continue
        if not number and any(
            kin == _kin(text) and _told(each, own or telling, skipped) for each, kin in noted
        ):
            continue
        every = {_stem(word) for word in telling}
        asks = not number and _REQUEST.search(fold_marks(text))
        if asks and _shared(every, wanted) > _shared(every, rest):
            continue  # tek seferlik istek
        stems = {_stem(word) for word in own or telling}
        if own:
            said_so = any(stem in spoken for stem in stems)
        else:
            told = [each for each in _TOLD_IN_EXAMPLES if each.search(fold_marks(text))]
            said_so = bool(told) and all(each.search(fold_marks(" ".join(said))) for each in told)
        if said_so and _numbers(text) <= _numbers(spoken):
            found[Finding(text, number)] = stems
    return _without_repeats(found)[:MAX_FINDINGS]


def alike(text: str, notes: Sequence[Note]) -> list[Note]:
    """Bu bilginin eskitmiş olabileceği notlar: ortak sözcüğü olanlar, en çok benzeyen önce."""
    _, subject = _usual()
    words = _words(text) - subject
    shared = {
        note.number: sum(any(_same(word, old) for old in _words(note.text) - subject) for word in words)
        for note in notes
    }
    return sorted((note for note in notes if shared[note.number]), key=lambda note: -shared[note.number])


def _usual() -> tuple[set[str], set[str]]:
    """Örnek notların sözcükleri ve onların içinden her notta geçenler: "kullanıcı"."""
    examples = [_words(t(text)) for text in _EXAMPLES.values()]
    usual = set().union(*examples)
    return usual, {word for word in usual if sum(word in each for each in examples) > 2}


def _told(note: set[str], new: set[str], skipped: set[str]) -> bool:
    """Kayıtlı not yenisini söylüyor mu? Atlanan sözcüklerin de ekli hâli tanınır: öğretmen, öğretmendir."""
    rest = {word for word in new if not any(len(old) > 4 and word.startswith(old) for old in note)}
    return all(any(_same(word, old) for old in note - skipped) for word in rest)


def _same(one: str, other: str) -> bool:
    """İki sözcük aynı kökten mi? En uzun ek beş harf sayılır: java, javascript'in kökü değildir."""
    longer = max(len(one), len(other)) - min(len(one), len(other)) > 5
    return _covers({_stem(one)}, {_stem(other)}) and not (longer and min(len(one), len(other)) < 5)


def _kin(text: str) -> set[str]:
    """Not kimden söz ediyor? Eşi öğretmen olan kullanıcının kendisi de öğretmen olabilir."""
    return set(_KIN.findall(fold_marks(text)))


def _shared(stems: set[str], others: set[str]) -> int:
    return sum(_covers(others, {stem}) for stem in stems)


def _parts(answer: str) -> tuple[set[str], set[str]]:
    """Yalnızca İŞ satırındaki sözcüklerin ve KALAN satırının kökleri. KALAN okunamadıysa ikisi de boştur."""
    parts: dict[bool, set[str]] = {True: set(), False: set()}  # True: İŞ
    for line in answer.splitlines():
        if head := _PART.match(_plain(line)):
            parts[len(head[1]) == 2] |= {_stem(word) for word in _words(line[head.end() :])}
    if not parts[False]:
        return set(), set()
    return {stem for stem in parts[True] if not _covers(parts[False], {stem})}, parts[False]


def _without_repeats(found: dict[Finding, set[str]]) -> list[Finding]:
    """Model aynı bilgiyi hem düzeltme hem yeni not olarak, bazen iki ayrı sözle yazabiliyor."""
    kept: list[Finding] = []
    changed = {stem for finding, stems in found.items() if finding.number for stem in stems}
    told: set[str] = set()
    for finding, stems in found.items():
        if finding.number:
            if any(o.number == finding.number or fold(o.text) == fold(finding.text) for o in kept):
                continue
        elif any(_covers(changed, {stem}) for stem in stems) or _covers(told, stems):
            continue
        told |= stems
        kept.append(finding)
    return kept


def _plain(line: str) -> str:
    """Yalnızca satırın başına bakılır; harf sayısı değişmez ki yazı aynı yerden kesilebilsin."""
    return line.translate(str.maketrans("ÜüİıOo", "uuiioo"))


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"[^\W\d_]+", fold(text)) if len(word) > 2 or word > "\u3040"}


def _stem(word: str) -> str:
    return word[: min(5, max(3, len(word) - 3))]


def _covers(told: set[str], stems: set[str]) -> bool:
    """Köklerin hepsi zaten söylenmiş mi? "köpeği"nin kökü "köpeğinin"kinden kısa çıkar."""
    return all(any(a.startswith(b) or b.startswith(a) for b in told) for a in stems)


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def _listed(said: Sequence[str]) -> str:
    return "\n".join(
        f"«{' '.join(text.split())[:_MAX_SAID].replace('«', '').replace('»', '')}»" for text in said
    )
