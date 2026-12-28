"""Ayarlar ve veri klasörleri."""

from __future__ import annotations

import contextlib
import difflib
import msvcrt
import os
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator
from pydantic_core import from_json, to_json

from doti import __version__
from doti.core.language import LANGUAGES, Language, t, use
from doti.core.program import version_numbers

ProviderId = Literal["yerel", "openai", "grok", "gemini", "claude", "uyumlu"]
Theme = Literal["sistem", "açık", "koyu"]

# 3.0.0'dan sonra eklenen alanlar. Eski sürüm tanımadığı alanı görünce açılmaz; geri dönülebilsin diye
# varsayılan değerleri yazılmaz.
_LATER = ("theme", "auto_update", "language", "auto_memory", "recall_chats", "voice_sends")

# Yanlış yazılırsa sessizce geçilmeyecek alanlar: kullanıcı koruma var sanırdı.
_PROTECTIVE = ("permissions", "local_only_dirs")


def speak() -> None:
    """Ayarlar henüz okunmadan yazılacak metinler için. Dosya bozuksa Windows'un dili kalır."""
    with contextlib.suppress(SettingsError):
        Settings.load()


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


def updates_dir() -> Path:
    return home_dir() / "guncelleme"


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
            raise ValueError(t("command ya da url yaz (ikisi birden değil)"))
        if self.url and not re.match(r"https://|http://(localhost|127\.0\.0\.1|\[::1\])[:/]", self.url):
            raise ValueError(t("url https:// ile başlamalı; http yalnızca bu bilgisayar için kullanılabilir"))
        return self


class PermissionRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class Settings(BaseModel):
    """API anahtarı burada tutulmaz; bkz. ``providers/keys.py``.

    Dosyayı kullanıcı da elle düzenler. Bu yüzden tanınmayan alan yok sayılmaz (yanlış yazılmış bir
    reddetme kuralı sessizce boşa çıkardı) ve kaydederken yalnızca bu oturumda değişenler yazılır. Dosyayı
    daha yeni bir Doti yazdıysa tanınmayan alan onundur; olduğu gibi geri yazılır.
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
    theme: Theme = "sistem"  # pencerenin görünümü
    language: Language | Literal[""] = ""  # boşsa Windows'un dili
    auto_update: bool = True  # yeni sürüm kendiliğinden iner, Doti'den çıkılınca kurulur
    auto_memory: bool = True  # kullanıcının kendisi hakkında söyledikleri kendiliğinden not edilir
    recall_chats: bool = True  # sorulunca eski sohbetlere bakılabilir
    voice_sends: bool = True  # mikrofona söylenen, konuşma bitince kendiliğinden gönderilir
    version: str = ""  # dosyaya ``_LATER``dan bir alan yazmış en yeni Doti
    window_folder: str = ""  # pencerede en son seçilen çalışma klasörü; boşsa Masaüstü
    permissions: PermissionRules = Field(default_factory=PermissionRules)
    mcp_servers: dict[Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,24}$")], McpServer] = Field(
        default_factory=dict
    )

    @staticmethod
    def path() -> Path:
        return home_dir() / "ayarlar.json"

    _saved: dict[str, Any] = PrivateAttr(default_factory=dict)  # diskten okunan ya da en son yazılan hâl
    _foreign: dict[str, Any] = PrivateAttr(default_factory=dict)  # daha yeni bir Doti'nin alanları

    def model_post_init(self, _context: Any) -> None:
        self._saved = self.model_dump()

    @classmethod
    def load(cls) -> Settings:
        """Doti bundan sonra ayarlardaki dille konuşur."""
        settings = cls.read()
        use(settings.language)
        return settings

    @classmethod
    def read(cls) -> Settings:
        """Yalnızca okur, konuşulan dili değiştirmez."""
        path = cls.path()
        if not path.exists():
            return cls()
        try:
            return cls._parse(_patiently(lambda: path.read_text(encoding="utf-8-sig")))
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(map(str, first["loc"]))
            problem = f"{where}: {first['msg']}" if where else first["msg"]
        except UnicodeDecodeError:
            problem = t("UTF-8 olarak kaydedilmemiş")
        except OSError as error:
            raise SettingsError(
                t("Ayar dosyası açılamadı: {path}\n{reason}", path=path, reason=error.strerror or error)
            ) from None
        raise SettingsError(
            t(
                "Ayar dosyası okunamadı: {path}\n{problem}\nDosyayı düzelt ya da sil.",
                path=path,
                problem=problem,
            )
        )

    @classmethod
    def _parse(cls, text: str) -> Settings:
        try:
            data = from_json(text)
        except ValueError:
            return cls.model_validate_json(text)  # bozuk dosyanın hatasını pydantic söylesin
        foreign = {}
        if isinstance(data, dict) and _is_newer(data.get("version")):
            unknown = [name for name in data if name not in cls.model_fields]
            is_typo = {name: difflib.get_close_matches(name, _PROTECTIVE, cutoff=0.8) for name in unknown}
            foreign = {name: data.pop(name) for name in unknown if not is_typo[name]}
            if data.get("language") not in LANGUAGES:
                data.pop("language", None)  # sonradan eklenen bir dil: bu sürüm Windows'unkiyle konuşur
        settings = cls.model_validate_json(to_json(data))
        settings._foreign = foreign
        return settings

    def _text(self, foreign: dict[str, Any]) -> str:
        data = self.model_dump(mode="json")
        defaults = Settings().model_dump(mode="json")
        del data["version"]
        for name in _LATER:
            if data[name] == defaults[name]:
                del data[name]
        if foreign or any(name in data for name in _LATER):
            data["version"] = self.version if _is_newer(self.version) else __version__
        return to_json(data | foreign, indent=2).decode()

    def save(self) -> None:
        """Atomik yazar. Dosya bu arada elle değiştiyse o değişiklikler korunur."""
        path = self.path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with _one_at_a_time(path.with_suffix(".kilit")):
                current = Settings.read() if path.exists() else self
                merged = _merge(current.model_dump(), self._saved, self.model_dump())
                text = Settings.model_validate(merged)._text(current._foreign)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(text, encoding="utf-8")
                _patiently(lambda: tmp.replace(path))
        except OSError as error:
            raise SettingsError(
                t("Ayarlar kaydedilemedi: {reason}", reason=error.strerror or error)
            ) from None
        self._saved = self.model_dump()


def _is_newer(version: object) -> bool:
    return isinstance(version, str) and version_numbers(version) > version_numbers(__version__)


def _patiently[T](action: Callable[[], T]) -> T:
    """Öteki pencere ya da terminal dosyayı o an okuyor ya da yazıyor olabilir; milisaniyeler sürer."""
    for _ in range(20):
        try:
            return action()
        except PermissionError:
            time.sleep(0.01)
    return action()


@contextlib.contextmanager
def _one_at_a_time(path: Path) -> Iterator[None]:
    """Pencere ve terminal birlikte kaydederse biri ötekinin değişikliğini ezmesin."""
    with path.open("ab") as file:
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)  # en çok 10 saniye bekler
        except OSError:
            raise SettingsError(
                t(
                    "Ayarlar kaydedilemedi: başka bir Doti penceresi ya da terminali şu an "
                    "kaydediyor. Biraz sonra yeniden dene."
                )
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
