"""Ayarlar ve veri klasörleri."""

from __future__ import annotations

import msvcrt
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator

ProviderId = Literal["yerel", "openai", "grok", "gemini", "claude", "uyumlu"]


def home_dir() -> Path:
    """Bütün Doti verisinin kökü. ``DOTI_HOME`` geliştirme ve testte bunu değiştirir."""
    if override := os.environ.get("DOTI_HOME"):
        return Path(override).expanduser().resolve()
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Doti" / "v3"


def engine_dir() -> Path:
    return home_dir() / "motor"


def models_dir() -> Path:
    return home_dir() / "modeller"


def downloads_dir() -> Path:
    return home_dir() / "indirilen"


def undo_dir() -> Path:
    return home_dir() / "geri-al"


def logs_dir() -> Path:
    return home_dir() / "gunluk"


class McpServer(BaseModel):
    """Bilgisayarda başlatılacak ``command`` ya da bağlanılacak ``url``.

    ``env`` ve ``headers`` değerlerine gizli bilgi yazılmaz: ``anahtar:github`` yazılınca değer, ``doti
    anahtar ekle mcp:github`` ile saklanandan okunur.
    """

    model_config = ConfigDict(extra="forbid")
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)  # yalnızca bunlar açılır; boşsa hepsi
    purpose: str = ""  # modelin bu sunucuyu ne zaman kullanacağı, tek cümle

    @model_validator(mode="after")
    def _check(self) -> McpServer:
        if bool(self.command) == bool(self.url):
            raise ValueError("command ya da url yaz (ikisi birden değil)")
        if self.url and not re.match(r"https://|http://(localhost|127\.0\.0\.1|\[::1\])[:/]", self.url):
            raise ValueError("url https:// ile başlamalı; http yalnızca bu bilgisayar için kullanılabilir")
        return self


class PermissionRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class Settings(BaseModel):
    """API anahtarı burada tutulmaz; bkz. ``providers/keys.py``.

    Dosyayı kullanıcı da elle düzenler. Bu yüzden tanınmayan alan yok sayılmaz (yanlış yazılmış bir
    reddetme kuralı sessizce boşa çıkardı) ve kaydederken yalnızca bu oturumda değişenler yazılır.
    """

    model_config = ConfigDict(extra="forbid")

    provider: ProviderId = "yerel"
    models: dict[str, str] = Field(default_factory=dict)  # sağlayıcı -> seçili model
    compat_base_url: str = ""  # "uyumlu" sağlayıcının adresi
    local_model: str = ""  # boşsa henüz seçilmedi: ilk kurulumda bilgisayara uygun olan seçilir
    context_length: int = 32768
    thinking: bool | None = None
    max_steps: int = 40
    cloud_token_limit: int = 500_000  # oturum başına; aşılınca sorulur
    cloud_accepted: list[str] = Field(default_factory=list)  # gizlilik uyarısı onaylananlar
    local_only_dirs: list[str] = Field(default_factory=list)
    window_folder: str = ""  # pencerede en son seçilen çalışma klasörü; boşsa Masaüstü
    permissions: PermissionRules = Field(default_factory=PermissionRules)
    mcp_servers: dict[Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,24}$")], McpServer] = Field(
        default_factory=dict
    )

    @staticmethod
    def path() -> Path:
        return home_dir() / "ayarlar.json"

    _saved: dict[str, Any] = PrivateAttr(default_factory=dict)  # diskten okunan ya da en son yazılan hâl

    def model_post_init(self, _context: Any) -> None:
        self._saved = self.model_dump()

    @classmethod
    def load(cls) -> Settings:
        path = cls.path()
        if not path.exists():
            return cls()
        try:
            return cls.model_validate_json(_patiently(lambda: path.read_text(encoding="utf-8-sig")))
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(map(str, first["loc"]))
            problem = f"{where}: {first['msg']}" if where else first["msg"]
        except UnicodeDecodeError:
            problem = "UTF-8 olarak kaydedilmemiş"
        except OSError as error:
            raise SettingsError(f"Ayar dosyası açılamadı: {path}\n{error.strerror or error}") from None
        raise SettingsError(f"Ayar dosyası okunamadı: {path}\n{problem}\nDosyayı düzelt ya da sil.")

    def save(self) -> None:
        """Atomik yazar. Dosya bu arada elle değiştiyse o değişiklikler korunur."""
        path = self.path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with _one_at_a_time(path.with_suffix(".kilit")):
                current = Settings.load() if path.exists() else self
                merged = _merge(current.model_dump(), self._saved, self.model_dump())
                text = Settings.model_validate(merged).model_dump_json(indent=2)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(text, encoding="utf-8")
                _patiently(lambda: tmp.replace(path))
        except OSError as error:
            raise SettingsError(f"Ayarlar kaydedilemedi: {error.strerror or error}") from None
        self._saved = self.model_dump()


def _patiently[T](action: Callable[[], T]) -> T:
    """Öteki pencere ya da terminal dosyayı o an okuyor ya da yazıyor olabilir; milisaniyeler sürer."""
    for _ in range(20):
        try:
            return action()
        except PermissionError:
            time.sleep(0.01)
    return action()


@contextmanager
def _one_at_a_time(path: Path) -> Iterator[None]:
    """Pencere ve terminal birlikte kaydederse biri ötekinin değişikliğini ezmesin."""
    with path.open("ab") as file:
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)  # en çok 10 saniye bekler
        except OSError:
            raise SettingsError(
                "Ayarlar kaydedilemedi: başka bir Doti penceresi ya da terminali şu an kaydediyor. "
                "Biraz sonra yeniden dene."
            ) from None
        try:
            yield
        finally:
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def _merge(disk: Any, before: Any, after: Any, *, whole: bool = False) -> Any:
    """``before`` → ``after`` değişikliğini ``disk`` üzerine uygular."""
    if before == after:
        return disk
    if isinstance(disk, dict) and isinstance(before, dict) and isinstance(after, dict):
        # Sunucu kaydı bütün olarak değişir; komutuna eski argümanlar eklenmez.
        changed = {
            k: v if whole else _merge(disk.get(k), before.get(k), v, whole=k == "mcp_servers")
            for k, v in after.items()
            if before.get(k) != v
        }
        return {k: v for k, v in (disk | changed).items() if k in after or k not in before}
    if isinstance(disk, list) and isinstance(before, list) and isinstance(after, list):
        return [*disk, *(x for x in after if x not in before and x not in disk)]
    return after


class SettingsError(Exception):
    pass
