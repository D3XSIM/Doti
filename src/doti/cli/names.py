"""Terminalde yazılan adların İngilizce karşılıkları: Türkçe klavyesi olmayan da kullanabilsin.

Komutlar iki dilde de her zaman çalışır; Doti'nin dili yalnızca örneklerde hangisinin gösterildiğini belirler.
"""

from __future__ import annotations

from doti.core.language import current
from doti.core.paths import fold

_ENGLISH = {
    # sohbet komutları
    "yardim": "help",
    "mod": "mode",
    "geri-al": "undo",
    "izinler": "rules",
    "dusunme": "thinking",
    "yeni": "new",
    "devam": "resume",
    "sohbetler": "chats",
    "hafiza": "memory",
    "gorevler": "tasks",
    "cik": "exit",
    # doti komutunun altındakiler
    "kur": "install",
    "pencere": "window",
    "anahtar": "key",
    "adres": "address",
    "gorev": "task",
    "calistir": "run",
    # ortak
    "ekle": "add",
    "sil": "delete",
    "duzelt": "edit",
    "ac": "on",
    "kapat": "off",
    "liste": "list",
    "duzenleme": "edits",
    "atla": "bypass",
    "yerel": "local",
    "uyumlu": "compatible",
}
_TURKISH = {english: name for name, english in _ENGLISH.items()}


def canonical(name: str) -> str:
    """Kodda kullanılan ad: ``Help``, ``/YARDIM`` ve ``yardım`` için ``yardim``."""
    name = fold(name)
    return _TURKISH.get(name, name)


def english(name: str) -> str:
    return _ENGLISH[name]


def shown(name: str) -> str:
    """Kullanıcıya önerilecek yazılış."""
    return name if current() == "tr" else _ENGLISH.get(fold(name), name)
