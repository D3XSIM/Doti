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
from doti.core.messages import Image, Message, ProviderState, ToolCall, scrub

KEEP_CHATS_DAYS = 90
MAX_NOTES = 50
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
                raise StoreError(f"{self.path} daha yeni bir Doti sürümüne ait. Doti'yi güncelle.")
            db.executescript(_SCHEMA)
            db.execute(f"pragma user_version={_VERSION}")

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                yield db
        except (sqlite3.Error, OSError) as error:
            raise StoreError(f"Kayıt dosyası kullanılamadı: {self.path}\n{error}") from None

    # --- sohbetler ---

    def save_chat(self, chat_id: str, title: str, folder: Path, state: dict[str, Any]) -> float:
        """Kaydın zamanını döndürür (``saved_at``)."""
        now = time.time()
        with self._open() as db:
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
        """En yeniden eskiye. ``folder`` verilirse yalnızca o klasördekiler."""
        where, values = ("where klasor = ?", [_folder(folder)]) if folder else ("", [])
        with self._open() as db:
            rows = db.execute(
                f"select kimlik, baslik, klasor, son from sohbet {where} order by son desc limit ?",
                (*values, limit),
            ).fetchall()
        return [SavedChat(r[0], r[1], Path(r[2]), datetime.fromtimestamp(r[3])) for r in rows]

    def load_chat(self, chat_id: str) -> dict[str, Any]:
        with self._open() as db:
            row = db.execute("select durum from sohbet where kimlik = ?", (chat_id,)).fetchone()
        if row is None:
            raise StoreError("Bu sohbet silinmiş.")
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
            return [Note(*row) for row in db.execute("select no, metin from hafiza order by no")]

    def add_note(self, text: str) -> Note:
        text = " ".join(scrub(text).split())
        if not text or len(text) > MAX_NOTE_CHARS:
            raise StoreError(f"Not boş olamaz, en çok {MAX_NOTE_CHARS} karakter olabilir.")
        notes = self.notes()
        if same := next((n for n in notes if n.text.casefold() == text.casefold()), None):
            return same
        if len(notes) >= MAX_NOTES:
            raise StoreError(f"Hafıza dolu ({MAX_NOTES} not). Önce eskilerden birini sil.")
        with self._open() as db:
            return Note(db.execute("insert into hafiza(metin) values(?)", (text,)).lastrowid or 0, text)

    def delete_note(self, number: int) -> bool:
        with self._open() as db:
            db.execute("pragma secure_delete=on")
            return db.execute("delete from hafiza where no = ?", (number,)).rowcount > 0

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
            raise StoreError(f"{number} numaralı görev yok.")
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
    return [asdict(message) for message in messages]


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
