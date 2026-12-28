"""Doti'nin konuştuğu dil: ekranda, terminalde ve bildirimlerde görünen metinler.

Kaynak dil Türkçedir ve Türkçe metin çevirinin anahtarıdır: ``t("Sil: {yol}", yol=path)``. Çeviriler
``doti/languages/en.json`` gibi dosyalarda, pencereninkiler ``gui/web/languages/en.js`` içindedir. Eksik ya
da artık kullanılmayan çeviriyi ``tests/test_language.py`` bulur; yeni dil eklemek de orada anlatılır.

Yalnızca modele giden metinler (sistem talimatı, araç açıklamaları) çevrilmez: ölçümler onlarla yapıldı.
"""

from __future__ import annotations

import codecs
import ctypes
import json
import os
from contextlib import suppress
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Literal

Language = Literal["tr", "en", "de", "es", "fr", "pt", "ru", "zh"]

LANGUAGES: dict[Language, str] = {
    "tr": "Türkçe",
    "en": "English",
    "de": "Deutsch",
    "es": "Español",
    "fr": "Français",
    "pt": "Português (Brasil)",
    "ru": "Русский",
    "zh": "简体中文",
}
# Modelin görüntüye bakarken okuduğu İngilizce soruda geçer.
ENGLISH_NAMES: dict[Language, str] = {
    "tr": "Turkish", "en": "English", "de": "German", "es": "Spanish",
    "fr": "French", "pt": "Portuguese", "ru": "Russian", "zh": "Chinese",
}  # fmt: skip
_FOLDER = Path(__file__).resolve().parent.parent / "languages"
_OTHERS: Language = "en"  # Windows'un dili bunlardan biri değilse
_WINDOWS: dict[int, Language] = {
    0x1F: "tr", 0x09: "en", 0x07: "de", 0x0A: "es", 0x0C: "fr", 0x16: "pt", 0x19: "ru", 0x04: "zh"
}  # fmt: skip

# Web sitelerine ve Windows'un yazı tanımasına söylenen adları
_TAGS: dict[Language, str] = {
    "tr": "tr-TR", "en": "en-US", "de": "de-DE", "es": "es-ES",
    "fr": "fr-FR", "pt": "pt-BR", "ru": "ru-RU", "zh": "zh-CN",
}  # fmt: skip

_OLD_ENCODINGS = {"tr": "cp1254", "ru": "cp1251", "zh": "gb18030"}

_chosen: Language | None = None


def use(choice: Language | Literal[""]) -> None:
    """Boş seçim Windows'un dilidir."""
    global _chosen
    _chosen = choice or None


def current() -> Language:
    return _chosen or of_windows()


def t(text: str, /, **values: object) -> str:
    """Türkçe metnin geçerli dildeki karşılığı. ``values`` yoksa süslü ayraçlar olduğu gibi kalır."""
    found = texts(current()).get(text, text)
    return found.format(**values) if values else found


def later(text: str) -> str:
    """Modül yüklenirken yazılan sabit: burada çevrilmez, gösterilirken ``t(SABİT)`` ile çevrilir."""
    return text


def everywhere(text: str) -> list[str]:
    """Metnin bütün dillerdeki karşılıkları: elle yazılan ad o anki dilde olmayabilir."""
    return list(dict.fromkeys([text, *(texts(each).get(text, text) for each in LANGUAGES)]))


def date_text(moment: datetime) -> str:
    """``31.12.2026``. Gün ile ayın karışabileceği dillerde yıl başta yazılır."""
    if current() in ("en", "zh"):
        return f"{moment:%Y-%m-%d}"
    return f"{moment:%d/%m/%Y}" if current() in ("es", "fr", "pt") else f"{moment:%d.%m.%Y}"


def tag(language: Language | None = None) -> str:
    return _TAGS[language or current()]


def accepted() -> str:
    """Sayfaların istendiği dil (``Accept-Language``)."""
    own = current()
    return "en-US,en;q=0.9" if own == "en" else f"{tag()},{own};q=0.9,en;q=0.7"


def old_encoding(spoken: str = "") -> str:
    """UTF-8 olmayan ve kodlamasını söylemeyen sayfanınki. ``spoken``: sayfada yazan dil, ör. ``ru``."""
    for name in [spoken] if spoken in LANGUAGES else [current(), of_windows()]:
        if name in ("ru", "zh"):
            return _OLD_ENCODINGS[name]
    return "cp1254"  # Batı Avrupa'nınki (cp1252) gibidir, üstüne Türkçe harfleri de okur


def old_file_encoding() -> str:
    """Dosyalarınki. Doti'nin değil Windows'un dilindedir; kullanıcı başka bir dil seçmiş olabilir."""
    if found := _OLD_ENCODINGS.get(of_windows()):
        return found
    with suppress(LookupError):  # Lehçe, Yunanca, Japonca...
        found = codecs.lookup(f"cp{ctypes.windll.kernel32.GetACP()}").name
    return found if found and found != "utf-8" else "cp1252"


def labelled(name: object, value: object) -> str:
    """ "Komut: git push". Fransızcada iki noktanın önünde de boşluk olur."""
    return t("{name}: {value}", name=name, value=value)


def key_name(shortcut: str) -> str:
    """Kısayolun klavyede yazan adı: Alman klavyesinde Ctrl değil Strg yazar."""
    return shortcut.replace("Ctrl", "Strg") if current() == "de" else shortcut


def decimal(number: str) -> str:
    """``3.5`` ya da ``12,345.6`` yazılışını geçerli dilinkine çevirir."""
    if current() in ("en", "zh"):
        return number
    group = {"ru": "\xa0", "fr": "\u202f"}.get(current(), ".")
    return number.translate({ord(","): group, ord("."): ","})


@cache
def texts(language: Language) -> dict[str, str]:
    if language == "tr":
        return {}
    return json.loads((_FOLDER / f"{language}.json").read_text(encoding="utf-8"))


def with_folder_names(text: str) -> str:
    """Modele verilen Türkçe metindeki klasör adlarını kullanıcının diline çevirir.

    ``Masaüstü`` diye başlayan yolda küçük model Rusça dosya adına Latin harf karıştırıyordu.
    """
    for name in ("Masaüstü", "Belgeler", "İndirilenler"):
        text = text.replace(name, t(name))
    return text


@cache
def of_windows() -> Language:
    """``DOTI_DIL`` geliştirme ve testte bunu değiştirir."""
    if (override := os.environ.get("DOTI_DIL")) in LANGUAGES:
        return override
    primary = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
    return _WINDOWS.get(primary, _OTHERS)
