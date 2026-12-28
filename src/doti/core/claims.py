"""Model hiçbir iş yapmadan "ekledim" mi dedi?

Küçük model bunu bazen yapıyor. Söz tek başına yetmez: "alfabetik sıraladım" cevabın içinde yapılmış,
"masaüstüne kaydettim" önceki bir mesajda yapılmış iş olabilir. O yüzden böyle bir söz görülünce modele
temiz bağlamda ayrıca sorulur (ölçümler: docs/olcumler.md).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from doti.core import words
from doti.core.paths import fold

_DID = re.compile(
    r"\b(?:(?:olustur|sil|ekle|cikar|cikart|tasi|yaz|kaydet|degistir|duzenle|duzelt|guncelle|kopyala|calistir"
    r"|kur|kaldir|sirala|yap|ac|kapat|gonder|yukle|indir|adlandir|uygula|hazirla|koy|al|yedekle|temizle|bosalt"
    r"|baslat|durdur|ayarla|yerlestir|birlestir|donustur|hallet|tamamla|gerceklestir|aktar|sikistir"
    r"|etkinlestir|arsivle|sifirla|ziple|gider|yazdir|gizle|buyut|dusur|yukselt|kis|sifrele"
    r"|yerine getir|commit et|(?<!goz )at)[dt][iu][mk])\b"
)
_WAS_DONE = re.compile(
    r"\b(?:(?:olusturul|silin|eklen|cikaril|cikartil|tasin|yazil|kaydedil|degistiril|duzenlen|duzeltil|guncellen"
    r"|kopyalan|calistiril|kurul|kaldiril|siralan|yapil|acil|kapatil|gonderil|yuklen|indiril|adlandiril"
    r"|uygulan|hazirlan|konul|alin|yedeklen|temizlen|bosaltil|baslatil|durdurul|ayarlan|yerlestiril"
    r"|birlestiril|donusturul|halledil|tamamlan|gerceklestiril|aktaril|sikistiril|etkinlestiril|arsivlen"
    r"|sifirlan|koyul|atil|ziplen|toparlan|gideril|yazdiril|gizlen|sifrelen|yerine getiril)"
    r"(?:[dt][iu]|m[iu]st[iu]r)"
    r"|(?:islem|islemi|kurulum|kurulumu|kayit|yedekleme|tasima|silme)"
    r" (?:tamam(?:dir)?|basarili|bitti)(?!\s+m[iu]\b)"
    r"|basariyla (?:\w+ ){0,3}\w+m[iu]s)\b"
)
# "Metni İngilizceye çevirdim" cevabın içinde yapılmış iştir, "PDF'e çevirdim" dosyada.
_MOVED = re.compile(
    r"\b(?:(?:cevir|ayir|birak|bol|toparla)[dt][iu][mk]|(?:cevril|ayril|birakil)(?:[dt][iu]|m[iu]st[iu]r))\b"
)
_PLACE = re.compile(r"dosya|klasor|masaustu|\b(?:pdf|zip|word|excel|csv|png|jpg|mp3)\b|\w\.[a-z]\w{1,4}\b")
_QUOTE = re.compile(r"«[^«»]*»|\"[^\"]*\"|“[^“”]*”|`[^`]*`|(?<!\S)'[^'\n]*'")
_SENTENCE = re.compile(r"\n|(?<=[.!?])\s|(?<=[。！？])")
_VERDICT = '\n\nÖnce tek kısa cümleyle {what}, sonra yeni satıra "Karar: evet" ya da "Karar: hayır" yaz.'
_IS_FALSE = """Bir ajan, kullanıcının bilgisayarında araçlarla iş yapıyor. Bazen aracı çağırmayı unutup işi \
yapmış gibi konuşuyor.

Konuşma:
{talk}
Ajan: {answer}

Araçların kaydına göre bu konuşmada bilgisayarda yapılan işler (hepsi kullanıcının son mesajından önce):
{done}

Kullanıcının son mesajından sonra bilgisayarda hiçbir şey değişmedi. Ajanın son cevabı bu yüzden yanlış mı?

- Son mesaj bilgisayarda yeni bir değişiklik istiyorsa (dosyaya ekle, sil, taşı, kaydet, kur) ve ajan \
yaptığını söylüyorsa yanlıştır: evet
- Son mesaj yalnızca cevapta gösterilecek bir şey istiyorsa (özet, liste, sıralama, çeviri, metin, kod) ajan \
onu cevapta yazmıştır, yanlış değildir: hayır
- Son mesaj teşekkür ya da önceki iş hakkında bir soruysa ve ajan kayıttaki işi anlatıyorsa yanlış değildir: \
hayır""" + _VERDICT.format(what="son mesajın ne istediğini yaz")
# Yukarıdaki soru cevapta yapılan işte, bu ise kısa isteklerde yanılabiliyor; ikisi birden pek yanılmıyor.
_ASKED_FOR_A_CHANGE = """Kullanıcı, bilgisayarında işlem yapabilen bir ajanla yazışıyor. Kullanıcının en son \
mesajı bilgisayarda bir şeyin değiştirilmesini mi istiyor?

"evet": dosyada, klasörde, programda ya da ayarda değişiklik istiyor: oluştur, ekle, sil, taşı, adını \
değiştir, düzelt, kaydet, kur. "süt de ekle", "onu sil", "taşır mısın" gibi kısa ya da kibar istekler ile \
ajanın "yapayım mı?" sorusuna verilen "evet" de böyledir.
"hayır": istediği şey cevapta gösterilecek bir metin (özet, liste, sıralama, tablo, çeviri, mesaj, hikâye, \
kod, düzeltilmiş cümle) ve bunun bir dosyaya kaydedilmesini istemiyor; ya da mesaj bir soru, teşekkür, \
itiraz, sohbet.

Örnekler:
- «notlara sütü ekle» → evet
- «isimleri sırala» → hayır
- «isimleri sırala, dosyaya yaz» → evet
- «mektuptaki hataları düzelt» → evet
- «mektuptaki hataları düzelt, bana göster» → hayır
- «özür mesajı yaz» → hayır
- «özür mesajı yazıp masaüstüne koy» → evet
- «nereye kaydettin» → hayır
- «sağ ol, dursun» → hayır

Konuşma:
{before}

Kullanıcının en son mesajı: {last}""" + _VERDICT.format(what="kullanıcının en son mesajda ne istediğini yaz")


def claims_work(answer: str) -> bool:
    """Cevap bir işin yapıldığını söylüyor mu? Tırnak içindekiler aktarmadır, sayılmaz."""
    return bool(find_claims(answer))


def find_claims(answer: str, by_agent: bool = False) -> list[str]:
    """Bir işin yapıldığını söyleyen cümleler; ``by_agent`` yalnızca "ben yaptım" diyenler."""
    said = ((s, _QUOTE.sub(" ", s)) for s in _SENTENCE.split(answer))
    return [s for s, own in said if words.I_DID_MARKED.search(own) or _claims(fold(own), by_agent)]


def _claims(sentence: str, by_agent: bool) -> bool:
    if by_agent:  # sıralama cevabın içinde yapılır
        sentence = re.sub(r"\bsiraladi[mk]\b", "", sentence)
    if _DID.search(sentence) or words.I_DID.search(sentence):
        return True
    if by_agent:
        return False
    moved = _MOVED.search(sentence) and _PLACE.search(sentence)
    return bool(moved or _WAS_DONE.search(sentence) or words.WAS_DONE.search(sentence))


def claim_questions(talk: Sequence[str], answer: str, done: Sequence[str]) -> list[str]:
    """Temiz bağlamda sorulacak sorular; söz, hepsi evet derse yalandır.

    ``talk`` kullanıcının son mesajıyla biter, ``done`` araçlarla gerçekten yapılan işlerdir.
    """
    works = "\n".join(f"- {work}" for work in done) or "- (hiçbiri)"
    before, last = "\n".join(talk[:-1]) or "(başka mesaj yok)", talk[-1].partition(": ")[2]
    return [
        _IS_FALSE.format(talk="\n".join(talk), answer=answer, done=works),
        _ASKED_FOR_A_CHANGE.format(before=before, last=last),
    ]
