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

from doti.app.display import Card
from doti.app.update import Stage
from doti.core.config import Theme
from doti.core.language import Language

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


class RefreshLists(_Command):
    """Model paneli açıldı: Doti'nin dışında inen, silinen ya da eklenen de görünsün."""

    type: Literal["refresh_lists"]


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


class ChangeNote(_Command):
    type: Literal["change_note"]
    number: int
    text: str = Field(min_length=1, max_length=2000)


class UndoNote(_Command):
    """Sohbetteki "Geri al". Notun o satırda yazan hâli ``text``, önceki hâli ``before`` (yeniyse boş)."""

    type: Literal["undo_note"]
    number: int
    text: str = Field(min_length=1, max_length=2000)
    before: str = Field("", max_length=2000)


class DeleteNote(_Command):
    type: Literal["delete_note"]
    number: int


class DeleteNotes(_Command):
    """Hepsi; ayrıca sorulur."""

    type: Literal["delete_notes"]


class SetMemory(_Command):
    """``learns``: kendiliğinden not alsın; ``recalls``: sorulunca eski sohbetlere bakabilsin."""

    type: Literal["set_memory"]
    learns: bool
    recalls: bool


class Talk(_Command):
    """Mikrofon: dinlemeye başla, bitirip yazıya çevir ya da vazgeç."""

    type: Literal["talk"]
    action: Literal["start", "finish", "cancel"]


class SetVoice(_Command):
    type: Literal["set_voice"]
    sends: bool  # konuşma bitince kendiliğinden gönder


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


class SetTheme(_Command):
    type: Literal["set_theme"]
    theme: Theme


class SetLanguage(_Command):
    """Sayfa yeni dili ``State.language``da görünce kendini yeniden açar. Boşsa Windows'un dili."""

    type: Literal["set_language"]
    language: Language | Literal[""]


class SetAutoUpdate(_Command):
    type: Literal["set_auto_update"]
    on: bool


class CheckUpdate(_Command):
    """Yeni sürüm varsa indirilir; kurulumu ``InstallUpdate`` ya da Doti'den çıkmak başlatır."""

    type: Literal["check_update"]


class InstallUpdate(_Command):
    """Doti kapanır, inen sürüm kurulur, Doti yeniden açılır."""

    type: Literal["install_update"]


class OpenLink(_Command):
    """Bağlantıyı kullanıcının kendi tarayıcısında açar."""

    type: Literal["open_link"]
    url: str = Field(max_length=4000)


Command = Annotated[
    Ready | Send | Stop | Approve | Reply | SetMode | RunPlan | UseModel | ListModels | SetThinking | Undo
    | NewChat | OpenChat | DeleteChat | PickFolder | AddNote | ChangeNote | UndoNote | DeleteNote
    | DeleteNotes | SetMemory | DeleteJob | AddServer | DeleteServer | SetKey | DeleteKey | SetAddress
    | SetTheme | SetLanguage | SetAutoUpdate | CheckUpdate | InstallUpdate | OpenLink
    | Talk | SetVoice | RefreshLists,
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
    busy: str  # çalışan işin Türkçe adı, her dilde aynıdır; boşsa yeni istek yazılabilir
    busy_text: str  # aynı ad, ekrana yazılacak dilde
    can_undo: bool
    stop_key: str  # her pencerede çalışan durdurma kısayolu; boşsa kullanılamıyor
    show_key: str  # Doti'yi öne getiren kısayol; boşsa kullanılamıyor
    theme: Theme
    language: Language  # sayfanın konuşması gereken dil
    language_choice: str  # ayarlardaki seçim; boşsa Windows'un dili
    languages: list[Choice]


@dataclass(frozen=True, slots=True)
class HistoryItem(Event):
    kind: Literal["user", "assistant", "tool", "summary"]
    text: str
    name: str = ""  # araç adı
    outcome: Literal["ok", "error", "again"] = "ok"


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
    # held: istekte geçmiyor, modele yeniden soruldu; again: hata değil, modele geri çevrildi
    outcome: Literal["ok", "error", "denied", "held", "again"]
    text: str


@dataclass(frozen=True, slots=True)
class Note(Event):
    text: str
    level: Literal["bilgi", "uyarı", "hata"]


@dataclass(frozen=True, slots=True)
class Remembered(Event):
    """Kullanıcının sözünden not alındı; sayfa geri alma düğmesiyle gösterir."""

    number: int
    text: str
    before: str  # doluysa bu notun yerine geçti


@dataclass(frozen=True, slots=True)
class NoteUndone(Event):
    """``Remembered`` satırındaki "Geri al" işlendi."""

    number: int
    text: str
    done: bool  # değilse not sonradan değişti ya da silindi, dokunulmadı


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
    body: str = ""  # tamamı gösterilecek metin (DOTI.md)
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
class Voice(Event):
    stage: Literal["off", "preparing", "listening", "writing"]
    level: float = 0  # dinlerken sesin yüksekliği, 0-1


@dataclass(frozen=True, slots=True)
class Heard(Event):
    """Mikrofona söylenenler."""

    text: str
    sends: bool


@dataclass(frozen=True, slots=True)
class Models(Event):
    provider: str
    current: str
    items: list[Choice]


@dataclass(frozen=True, slots=True)
class ModelItem(Event):
    provider: str
    id: str
    name: str
    about: str


@dataclass(frozen=True, slots=True)
class ChatItem(Event):
    id: str
    title: str
    when: str


@dataclass(frozen=True, slots=True)
class NoteItem(Event):
    number: int
    text: str
    about: str  # kimin, ne zaman yazdığı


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
    models: list[ModelItem]  # hemen kullanılabilenler: inmiş yerel modeller, anahtarı olan servisler
    downloads: list[ModelItem]  # bu bilgisayarda olmayan yerel modeller
    learns: bool  # kendiliğinden not alıyor
    recalls: bool  # eski sohbetlere bakabiliyor
    voice_sends: bool  # mikrofona söylenen kendiliğinden gönderiliyor


@dataclass(frozen=True, slots=True)
class Update(Event):
    """Doti'nin kendi güncellemesi; değiştikçe bütünüyle yeniden gönderilir."""

    stage: Stage
    automatic: bool  # yeni sürüm kendiliğinden iner
    version: str = ""  # inen ya da kurulmayı bekleyen sürüm
    notes: str = ""  # yeniliklerin yazdığı sayfa
    percent: int = 0
    error: str = ""


def as_json(events: Sequence[Event]) -> str:
    """Sayfaya tek seferde gönderilen JSON dizisi; yalnızca ASCII içerir."""
    return json.dumps([_fields(event) for event in events])


def _fields(event: Event) -> dict[str, Any]:
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", type(event).__name__).lower()
    return {"type": name, **asdict(event)}
