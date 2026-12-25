"""Sayfa ile Python arasındaki mesajlar. Sayfanın bildiği tek şey budur.

Sayfadan gelen her mesaj (``Command``) şemaya uymak zorundadır; uymayan işlenmez. Python'dan giden her
mesaj (``Event``) tek bir JSON nesnesidir ve ``type`` alanı sınıfın adından gelir (``ToolStart`` →
``tool_start``). Metinler düz yazıdır: sayfa onları HTML olarak yorumlamaz.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from neurox.app.display import Card

MAX_TEXT = 200_000  # tek bir istekte

# --- sayfadan gelenler ----------------------------------------------------------------------


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Ready(_Command):
    """Sayfa açıldı ya da yenilendi: durumun tamamı yeniden gönderilir."""

    type: Literal["ready"]


class Send(_Command):
    type: Literal["send"]
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class Stop(_Command):
    """Çalışan işi (tur, indirme, model yükleme) durdurur."""

    type: Literal["stop"]


class Approve(_Command):
    """``Approval`` sorusunun cevabı."""

    type: Literal["approve"]
    id: int
    answer: Literal["once", "session", "always", "deny"]
    note: str = Field("", max_length=2000)  # reddederken modele iletilecek neden


class Reply(_Command):
    """``Question`` sorusunun cevabı."""

    type: Literal["reply"]
    id: int
    yes: bool


class SetMode(_Command):
    type: Literal["set_mode"]
    mode: Literal["plan", "normal", "düzenleme", "atla"]


class RunPlan(_Command):
    """``TurnEnd.plan`` doğruysa sunulur: planı bu modda uygula."""

    type: Literal["run_plan"]
    mode: Literal["normal", "düzenleme"]


class UseModel(_Command):
    """``model`` boşsa sağlayıcının en son kullanılanı."""

    type: Literal["use_model"]
    provider: str = Field(max_length=40)
    model: str = Field("", max_length=200)


class ListModels(_Command):
    type: Literal["list_models"]
    provider: str = Field(max_length=40)


class SetThinking(_Command):
    type: Literal["set_thinking"]
    on: bool


class Undo(_Command):
    """Bu sohbetteki son dosya değişikliğini geri alır."""

    type: Literal["undo"]


class NewChat(_Command):
    type: Literal["new_chat"]


class OpenChat(_Command):
    type: Literal["open_chat"]
    id: str = Field(max_length=64)


class DeleteChat(_Command):
    """``id`` boşsa bütün klasörlerdeki bütün sohbetler; o zaman ayrıca sorulur."""

    type: Literal["delete_chat"]
    id: str = Field("", max_length=64)


class PickFolder(_Command):
    """Windows'un klasör seçme penceresini açar; seçilen klasörde yeni sohbet başlar."""

    type: Literal["pick_folder"]


class AddNote(_Command):
    type: Literal["add_note"]
    text: str = Field(min_length=1, max_length=2000)


class DeleteNote(_Command):
    type: Literal["delete_note"]
    number: int


class DeleteJob(_Command):
    type: Literal["delete_job"]
    number: int


class AddServer(_Command):
    type: Literal["add_server"]
    name: str = Field(max_length=60)
    target: str = Field(min_length=1, max_length=2000)  # komut ya da adres
    args: list[Annotated[str, Field(max_length=2000)]] = Field(default_factory=list, max_length=60)


class DeleteServer(_Command):
    type: Literal["delete_server"]
    name: str = Field(max_length=60)


class SetKey(_Command):
    type: Literal["set_key"]
    name: str = Field(max_length=60)
    key: str = Field(min_length=1, max_length=2000, repr=False)


class DeleteKey(_Command):
    type: Literal["delete_key"]
    name: str = Field(max_length=60)


class SetAddress(_Command):
    """OpenAI uyumlu başka bir sunucu (LM Studio, Ollama, OpenRouter...)."""

    type: Literal["set_address"]
    url: str = Field(min_length=1, max_length=2000)
    model: str = Field(min_length=1, max_length=200)


class OpenLink(_Command):
    """Bağlantıyı kullanıcının kendi tarayıcısında açar."""

    type: Literal["open_link"]
    url: str = Field(max_length=4000)


Command = Annotated[
    Ready | Send | Stop | Approve | Reply | SetMode | RunPlan | UseModel | ListModels | SetThinking | Undo
    | NewChat | OpenChat | DeleteChat | PickFolder | AddNote | DeleteNote | DeleteJob | AddServer
    | DeleteServer | SetKey | DeleteKey | SetAddress | OpenLink,
    Field(discriminator="type"),
]  # fmt: skip

_COMMAND: TypeAdapter[Command] = TypeAdapter(Command)


def parse(text: str) -> Command:
    """Şemaya uymayan mesajda ``ValidationError`` atar."""
    return _COMMAND.validate_json(text)


# --- sayfaya gidenler -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Event:
    pass


@dataclass(frozen=True, slots=True)
class Choice(Event):
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class State(Event):
    """Her değişiklikte bütünüyle yeniden gönderilir."""

    version: str
    folder: str
    title: str  # açık sohbetin adı; boşsa yeni sohbet
    chat: str  # açık sohbetin kimliği
    mode: str
    modes: list[Choice]
    provider: str  # "yok": model açılmadı
    provider_name: str
    model: str
    providers: list[Choice]
    is_cloud: bool  # doğruysa ekranda sürekli BULUT yazar
    thinking: bool
    tokens: int  # bu oturumda
    busy: str  # çalışan işin adı; boşsa yeni istek yazılabilir
    can_undo: bool
    stop_key: str  # her pencerede çalışan durdurma kısayolu; boşsa kullanılamıyor
    show_key: str  # NeuroX'i öne getiren kısayol; boşsa kullanılamıyor


@dataclass(frozen=True, slots=True)
class HistoryItem(Event):
    kind: Literal["user", "assistant", "tool", "summary"]
    text: str
    name: str = ""  # araç adı
    ok: bool = True


@dataclass(frozen=True, slots=True)
class History(Event):
    """Ekrandaki konuşmanın yerine geçer. Yeni sohbette boş gelir."""

    items: list[HistoryItem]


@dataclass(frozen=True, slots=True)
class Said(Event):
    """Kullanıcının mesajı işlenmeye başladı."""

    text: str


@dataclass(frozen=True, slots=True)
class Text(Event):
    """Cevabın devamı; önceki parçaya eklenir."""

    text: str


@dataclass(frozen=True, slots=True)
class Thinking(Event):
    text: str


@dataclass(frozen=True, slots=True)
class ToolDraft(Event):
    """Model bir araç çağrısı yazıyor; henüz hiçbir şey çalışmadı."""

    name: str


@dataclass(frozen=True, slots=True)
class ToolStart(Event):
    id: str
    name: str
    lines: list[str]  # ne yapıldığı
    side: bool = False  # yardımcının (alt_gorev) işi; onun ToolEnd'i gelmez


@dataclass(frozen=True, slots=True)
class ToolEnd(Event):
    """``ToolStart`` olmadan da gelebilir: reddedilen ya da bekletilen çağrı hiç başlamaz."""

    id: str
    name: str
    outcome: Literal["ok", "error", "denied", "held"]  # held: istekte geçmiyor, modele yeniden soruldu
    text: str


@dataclass(frozen=True, slots=True)
class Note(Event):
    text: str
    level: Literal["bilgi", "uyarı", "hata"]


@dataclass(frozen=True, slots=True)
class TurnEnd(Event):
    note: str  # neden durduğu; olağan bitişte boş
    plan: bool  # model plan yazdı: "uygulansın mı?" sorulmalı


@dataclass(frozen=True, slots=True)
class Approval(Event):
    """Ajan izin bekliyor. ``Closed`` gelene ya da ``Approve`` gönderilene dek ekranda kalır."""

    id: int
    cards: list[Card]
    warnings: list[str]
    rules: list[str]  # boşsa yalnızca "bir kez" ve "reddet" sunulur


@dataclass(frozen=True, slots=True)
class DownloadItem(Event):
    name: str
    size: str


@dataclass(frozen=True, slots=True)
class Question(Event):
    """Evet/hayır sorusu."""

    id: int
    text: str
    about: str = ""  # karardan önce okunması gereken açıklama
    body: str = ""  # tamamı gösterilecek metin (NEUROX.md)
    files: list[DownloadItem] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Closed(Event):
    """Soru cevaplandı ya da iş durdurulduğu için geçersiz kaldı."""

    id: int


@dataclass(frozen=True, slots=True)
class Progress(Event):
    name: str
    phase: str
    done: int
    total: int


@dataclass(frozen=True, slots=True)
class ProgressEnd(Event):
    pass


@dataclass(frozen=True, slots=True)
class Models(Event):
    provider: str
    current: str
    items: list[Choice]


@dataclass(frozen=True, slots=True)
class ChatItem(Event):
    id: str
    title: str
    when: str


@dataclass(frozen=True, slots=True)
class NoteItem(Event):
    number: int
    text: str


@dataclass(frozen=True, slots=True)
class JobItem(Event):
    number: int
    text: str


@dataclass(frozen=True, slots=True)
class ServerItem(Event):
    name: str
    where: str
    is_open: bool


@dataclass(frozen=True, slots=True)
class KeyItem(Event):
    name: str
    title: str
    exists: bool
    url: str  # anahtarın alındığı sayfa


@dataclass(frozen=True, slots=True)
class Lists(Event):
    """Yan listeler; biri değişince hepsi yeniden gönderilir."""

    chats: list[ChatItem]
    notes: list[NoteItem]
    jobs: list[JobItem]
    servers: list[ServerItem]
    keys: list[KeyItem]
    allow: list[str]
    ask: list[str]
    deny: list[str]
    session: list[str]  # bu oturumda verilen izinler
    address: str
    address_model: str


def as_json(events: Sequence[Event]) -> str:
    """Sayfaya tek seferde gönderilen JSON dizisi; yalnızca ASCII içerir."""
    return json.dumps([_fields(event) for event in events])


def _fields(event: Event) -> dict[str, Any]:
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", type(event).__name__).lower()
    return {"type": name, **asdict(event)}
