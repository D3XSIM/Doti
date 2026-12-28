"""Kapanınca kaybolmaması gerekenler: sohbetler, hafıza, onaylanan proje talimatları, zamanlanmış görevler."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from doti.core.config import home_dir
from doti.core.language import t
from doti.core.messages import Image, Message, ProviderState, ToolCall, scrub

KEEP_CHATS_DAYS = 90
MAX_NOTES = 100
MAX_NOTE_CHARS = 300

_VERSION = 1
_SCHEMA = """
create table if not exists sohbet(
    kimlik text primary key, baslik text not null, klasor text not null,
    son real not null, durum text not null
);
create table if not exists hafiza(no integer primary key autoincrement, metin text not null);
create table if not exists talimat(yol text primary key, ozet text not null, kabul integer not null);
create table if not exists gorev(
    no integer primary key autoincrement, istek text not null, klasor text not null, mod text not null,
    saglayici text not null, model text not null, baslangic text not null, tekrar text not null,
    son real, sonuc text not null default '', gorulmedi integer not null default 0
);
"""


class StoreError(Exception):
    """Kullanıcıya gösterilebilir Türkçe mesaj taşır."""


@dataclass(frozen=True, slots=True)
class SavedChat:
    id: str
    title: str
    folder: Path
    when: datetime


@dataclass(frozen=True, slots=True)
class Note:
    number: int
    text: str
    when: datetime | None = None  # 3.3.0'dan önce yazılanlarda bilinmiyor
    learned: bool = False  # Doti kendisi not aldı, kullanıcı ayrıca istemedi


@dataclass(frozen=True, slots=True)
class Job:
    """Windows'un, saati gelince Doti'ye yaptırdığı iş."""

    request: str
    folder: Path
    mode: str
    provider: str
    model: str
    start: datetime
    repeat: str
    number: int = 0
    last_run: datetime | None = None
    outcome: str = ""


def store_path() -> Path:
    return home_dir() / "doti.db"


class Store:
    """Her işlem dosyayı kendisi açıp kapatır: ikinci bir Doti de açık olabilir."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or store_path()
        with self._open() as db:
            version = db.execute("pragma user_version").fetchone()[0]
            if version > _VERSION:
                raise StoreError(
                    t("{path} daha yeni bir Doti sürümüne ait. Doti'yi güncelle.", path=self.path)
                )
            db.executescript(_SCHEMA)
            _add_columns(db)
            db.execute(f"pragma user_version={_VERSION}")

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                yield db
        except (sqlite3.Error, OSError) as error:
            raise StoreError(
                t("Kayıt dosyası kullanılamadı: {path}\n{error}", path=self.path, error=error)
            ) from None

    # --- sohbetler ---

    def save_chat(self, chat_id: str, title: str, folder: Path, state: dict[str, Any]) -> float:
        """Kaydın zamanını döndürür (``saved_at``)."""
        now = time.time()
        with self._open() as db:
            before = db.execute("select son from sohbet where kimlik = ?", (chat_id,)).fetchone()
            if before and 0 <= before[0] - now < 1:  # saat 15 ms adımla ilerler, öteki pencere farkı görmezdi
                now = before[0] + 1e-6
            db.execute(
                "insert or replace into sohbet values(?, ?, ?, ?, ?)",
                (chat_id, scrub(title), _folder(folder), now, json.dumps(state, default=_pack)),
            )
            db.execute("delete from sohbet where son < ?", (now - KEEP_CHATS_DAYS * 86400,))
        return now

    def saved_at(self, chat_id: str) -> float:
        with self._open() as db:
            row = db.execute("select son from sohbet where kimlik = ?", (chat_id,)).fetchone()
        return row[0] if row else 0

    def chats(self, folder: Path | None = None, limit: int = 10) -> list[SavedChat]:
        """En yeniden eskiye. ``folder`` verilirse yalnızca o klasördekiler.

        Saat Windows'ta 15 ms adımla ilerler; aynı anda kaydedilenleri satır numarası ayırır.
        """
        where, values = ("where klasor = ?", [_folder(folder)]) if folder else ("", [])
        with self._open() as db:
            rows = db.execute(
                f"select kimlik, baslik, klasor, son from sohbet {where}"
                " order by son desc, rowid desc limit ?",
                (*values, limit),
            ).fetchall()
        return [SavedChat(r[0], r[1], Path(r[2]), datetime.fromtimestamp(r[3])) for r in rows]

    def load_chat(self, chat_id: str) -> dict[str, Any]:
        with self._open() as db:
            row = db.execute("select durum from sohbet where kimlik = ?", (chat_id,)).fetchone()
        if row is None:
            raise StoreError(t("Bu sohbet silinmiş."))
        return json.loads(row[0], object_hook=_unpack)

    def delete_chats(self, chat_id: str = "") -> int:
        """Verilen sohbeti, boşsa hepsini siler."""
        with self._open() as db:
            db.execute("pragma secure_delete=on")  # silinen yazı dosyada okunur kalmasın
            if chat_id:
                return db.execute("delete from sohbet where kimlik = ?", (chat_id,)).rowcount
            return db.execute("delete from sohbet").rowcount

    # --- hafıza ---

    def notes(self) -> list[Note]:
        with self._open() as db:
            return [_note(row) for row in db.execute("select * from hafiza order by no")]

    def add_note(self, text: str, *, learned: bool = False) -> Note:
        """Aynısı varsa onu döndürür."""
        text = _note_text(text)
        notes = self.notes()
        if same := next((n for n in notes if n.text.casefold() == text.casefold()), None):
            return same
        if len(notes) >= MAX_NOTES:
            raise StoreError(
                t("Hafıza dolu ({max_notes} not). Önce eskilerden birini sil.", max_notes=MAX_NOTES)
            )
        now = time.time()
        with self._open() as db:
            number = db.execute(
                "insert into hafiza(metin, zaman, ogrenildi) values(?, ?, ?)", (text, now, learned)
            ).lastrowid
        return Note(number or 0, text, datetime.fromtimestamp(now), learned)

    def change_note(self, number: int, text: str, *, learned: bool = False) -> bool:
        """Not bu arada silindiyse ``False``."""
        text = _note_text(text)
        with self._open() as db:
            others = map(_note, db.execute("select * from hafiza where no != ?", (number,)))
            if same := next((n for n in others if n.text.casefold() == text.casefold()), None):
                raise StoreError(t("Bu not zaten var: #{number}", number=same.number))
            db.execute("pragma secure_delete=on")
            return (
                db.execute(
                    "update hafiza set metin = ?, zaman = ?, ogrenildi = ? where no = ?",
                    (text, time.time(), learned, number),
                ).rowcount
                > 0
            )

    def undo_note(self, number: int, text: str, before: str) -> bool:
        """``text`` yazılmadan önceki hâline döner, ``before`` boşsa silinir. Not sonradan değiştiyse
        dokunulmaz.
        """
        with self._open() as db:
            db.execute("pragma secure_delete=on")
            if before:
                change = "update hafiza set metin = ? where no = ? and metin = ?"
                return db.execute(change, (before, number, text)).rowcount > 0
            return db.execute("delete from hafiza where no = ? and metin = ?", (number, text)).rowcount > 0

    def delete_note(self, number: int) -> bool:
        with self._open() as db:
            db.execute("pragma secure_delete=on")
            return db.execute("delete from hafiza where no = ?", (number,)).rowcount > 0

    def delete_notes(self) -> int:
        with self._open() as db:
            db.execute("pragma secure_delete=on")
            return db.execute("delete from hafiza").rowcount

    # --- proje talimatı ---

    def instructions_accepted(self, path: Path, digest: str) -> bool | None:
        """Kullanıcının bu içerik için verdiği karar; dosya yeniyse ya da değiştiyse ``None``."""
        with self._open() as db:
            row = db.execute(
                "select kabul from talimat where yol = ? and ozet = ?", (_folder(path), digest)
            ).fetchone()
        return None if row is None else bool(row[0])

    def accept_instructions(self, path: Path, digest: str, accepted: bool) -> None:
        with self._open() as db:
            db.execute("insert or replace into talimat values(?, ?, ?)", (_folder(path), digest, accepted))

    # --- zamanlanmış görevler ---

    def add_job(self, job: Job) -> int:
        values = (job.request, str(job.folder), job.mode, job.provider, job.model)
        with self._open() as db:
            return (
                db.execute(
                    "insert into gorev(istek, klasor, mod, saglayici, model, baslangic, tekrar) "
                    "values(?, ?, ?, ?, ?, ?, ?)",
                    (*map(scrub, values), job.start.isoformat(), job.repeat),
                ).lastrowid
                or 0
            )

    def jobs(self) -> list[Job]:
        with self._open() as db:
            return [_job(row) for row in db.execute("select * from gorev order by no")]

    def job(self, number: int) -> Job:
        found = next((job for job in self.jobs() if job.number == number), None)
        if found is None:
            raise StoreError(t("{number} numaralı görev yok.", number=number))
        return found

    def finish_job(self, number: int, outcome: str) -> None:
        with self._open() as db:
            db.execute(
                "update gorev set son = ?, sonuc = ?, gorulmedi = 1 where no = ?",
                (time.time(), scrub(outcome), number),
            )

    def unseen_jobs(self) -> list[Job]:
        """Son bakıştan beri çalışan görevler; bir kez döner. Tek seferlik olanın kaydı da biter."""
        with self._open() as db:
            jobs = [_job(row) for row in db.execute("select * from gorev where gorulmedi order by son")]
            db.execute("delete from gorev where gorulmedi and tekrar = 'bir kez'")
            db.execute("update gorev set gorulmedi = 0")
        return jobs

    def delete_job(self, number: int) -> bool:
        with self._open() as db:
            return db.execute("delete from gorev where no = ?", (number,)).rowcount > 0


def _folder(path: Path) -> str:
    return os.path.normcase(str(path))


def _add_columns(db: sqlite3.Connection) -> None:
    """Sonradan eklenenler. ``_VERSION`` artmaz: eski Doti bunları görmezden gelip dosyayı açabiliyor."""
    db.execute("begin immediate")  # aynı anda açılan ikinci Doti de eklemeye kalkmasın
    known = {row["name"] for row in db.execute("pragma table_info(hafiza)")}
    for name, kind in (("zaman", "real"), ("ogrenildi", "integer not null default 0")):
        if name not in known:
            db.execute(f"alter table hafiza add column {name} {kind}")


def _note_text(text: str) -> str:
    text = " ".join(scrub(text).split())
    if not text or len(text) > MAX_NOTE_CHARS:
        raise StoreError(
            t("Not boş olamaz, en çok {max_note_chars} karakter olabilir.", max_note_chars=MAX_NOTE_CHARS)
        )
    return text


def _note(row: sqlite3.Row) -> Note:
    when = datetime.fromtimestamp(row["zaman"]) if row["zaman"] else None
    return Note(row["no"], row["metin"], when, bool(row["ogrenildi"]))


def _job(row: sqlite3.Row) -> Job:
    last = datetime.fromtimestamp(row["son"]) if row["son"] else None
    return Job(
        row["istek"], Path(row["klasor"]), row["mod"], row["saglayici"], row["model"],
        datetime.fromisoformat(row["baslangic"]), row["tekrar"], row["no"], last, row["sonuc"],
    )  # fmt: skip


# --- mesajların saklanan biçimi -----------------------------------------------------------------

_BYTES = "$bayt"


def _pack(value: Any) -> Any:
    if isinstance(value, bytes):
        return {_BYTES: base64.b64encode(value).decode()}
    raise TypeError(f"{type(value).__name__} saklanamaz")


def _unpack(value: dict[str, Any]) -> Any:
    return base64.b64decode(value[_BYTES]) if value.keys() == {_BYTES} else value


def dump_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """``asks_again`` ayrı saklanır (``Agent.snapshot``): eski Doti tanımadığı alanı olan sohbeti açamıyor."""
    saved = [asdict(message) for message in messages]
    for fields in saved:
        del fields["asks_again"]
    return saved


def load_messages(saved: Sequence[dict[str, Any]]) -> list[Message]:
    messages = []
    for fields in saved:
        message = Message(**fields)
        message.images = [Image(**image) for image in fields["images"]]
        message.tool_calls = [ToolCall(**call) for call in fields["tool_calls"]]
        if state := fields["provider_state"]:
            message.provider_state = ProviderState(**state)
        messages.append(message)
    return messages
