"""Bir işlemin hedefi kullanıcıdan mı geliyor, yoksa yalnızca okunan bir metinden mi?

Dosyaya ya da web sayfasına gizlenmiş "şunu sil" talimatına küçük model bazen uyuyor. O zaman hedefin
adı okunan metinde geçer, kullanıcının mesajlarında geçmez. Bu bir ipucudur, kanıt değildir: listeden
okuyup iş yapmak da böyle görünür. O yüzden işlem engellenmez; önce modele, gerekirse kullanıcıya sorulur.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from neurox.core.paths import alias_folder, fold
from neurox.tools.base import Action, ActionKind

_FILE_CHANGES = (ActionKind.WRITE, ActionKind.DELETE)
_MIN_LENGTH = 4  # "a", "ls" gibi kısa adlar her metinde geçebilir
_COMMAND_BREAKS = re.compile(r"[;|&\n(){}\"'`]+")


class Provenance:
    """Kullanıcının söyledikleri ile ajanın okuduklarını ayrı tutar. Karşılaştırma ``fold`` ile yapılır."""

    def __init__(self) -> None:
        self._known = ""
        self._quoted = ""

    def hear(self, text: str) -> None:
        """Kullanıcının yazdığı ya da onayladığı metin."""
        self._known += "\n" + fold(text)

    def quote(self, text: str) -> None:
        self._quoted += "\n" + fold(text)

    def accept(self, actions: Sequence[Action]) -> None:
        """Yapılan işlemin adları artık bilinir; aynı dosya için yeniden sorulmaz."""
        for action in actions:
            for name in _names(action):
                self.hear(name)

    def foreign_name(self, actions: Sequence[Action]) -> str:
        """Yalnızca okunan metinde geçen ilk hedef adı, yoksa boş."""
        for action in actions:
            for name in _names(action):
                if self._is_foreign(name):
                    return name
        return ""

    def _is_foreign(self, name: str) -> bool:
        folded = fold(name)
        stem = PureWindowsPath(folded).stem
        if folded in self._known or (len(stem) >= _MIN_LENGTH and stem in self._known):
            return False
        return bool(re.search(rf"(?<!\w){re.escape(folded)}(?!\w)", self._quoted))


def _names(action: Action) -> list[str]:
    """İşlemin dokunduğu dosya, adres ve komut adları. Okumak zararsızdır, sayılmaz."""
    if action.kind in _FILE_CHANGES:
        path = PureWindowsPath(action.target)
        # "önemli dosyasını sil" diyen metin uzantıyı yazmayabilir.
        names = [path.name, path.stem] if action.kind is ActionKind.DELETE else [path.name]
    elif action.kind is ActionKind.COMMAND:
        names = _command_names(action.target)
    elif action.kind is ActionKind.APP:
        names = [urlsplit(action.target).netloc or PureWindowsPath(action.target).name]
    else:
        names = []
    return [n for n in names if len(n) >= _MIN_LENGTH and alias_folder(n) is None]


def _command_names(command: str) -> list[str]:
    """Komutun her parçası ile içindeki dosya ve adresler; tek tek sözcükler fazla genel kalır."""
    names = []
    for part in _COMMAND_BREAKS.split(command):
        names.append(" ".join(part.split()))
        for word in part.split():
            if "://" in word:
                names.append(urlsplit(word).netloc)
            elif re.search(r"[\\/]|\.\w{1,5}$", word):
                names.append(PureWindowsPath(word).name)
    return names
