"""Ayarlar ve veri klasörleri."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

ProviderId = Literal["yerel", "openai", "grok", "gemini", "claude", "uyumlu"]


def home_dir() -> Path:
    """Bütün NeuroX verisinin kökü. ``NEUROX_HOME`` geliştirme ve testte bunu değiştirir."""
    if override := os.environ.get("NEUROX_HOME"):
        return Path(override).expanduser().resolve()
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "NeuroX" / "v3"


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
    local_model: str = "qwen3.5-9b"
    context_length: int = 32768
    thinking: bool | None = None
    max_steps: int = 40
    cloud_token_limit: int = 500_000  # oturum başına; aşılınca sorulur
    cloud_accepted: list[str] = Field(default_factory=list)  # gizlilik uyarısı onaylananlar
    local_only_dirs: list[str] = Field(default_factory=list)
    permissions: PermissionRules = Field(default_factory=PermissionRules)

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
            return cls.model_validate_json(path.read_text(encoding="utf-8-sig"))
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(map(str, first["loc"]))
            problem = f"{where}: {first['msg']}" if where else first["msg"]
        except UnicodeDecodeError:
            problem = "UTF-8 olarak kaydedilmemiş"
        except OSError as error:
            problem = error.strerror or str(error)
        raise SettingsError(f"Ayar dosyası okunamadı: {path}\n{problem}\nDosyayı düzelt ya da sil.")

    def save(self) -> None:
        """Atomik yazar. Dosya bu arada elle değiştiyse o değişiklikler korunur."""
        path = self.path()
        current = Settings.load() if path.exists() else self
        merged = _merge(current.model_dump(), self._saved, self.model_dump())
        text = Settings.model_validate(merged).model_dump_json(indent=2)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
        except OSError as error:
            raise SettingsError(f"Ayarlar kaydedilemedi: {error.strerror or error}") from None
        self._saved = self.model_dump()


def _merge(disk: Any, before: Any, after: Any) -> Any:
    """``before`` → ``after`` değişikliğini ``disk`` üzerine uygular."""
    if before == after:
        return disk
    if isinstance(disk, dict) and isinstance(before, dict) and isinstance(after, dict):
        changed = {k: _merge(disk.get(k), before.get(k), v) for k, v in after.items() if before.get(k) != v}
        return disk | changed
    if isinstance(disk, list) and isinstance(before, list) and isinstance(after, list):
        return [*disk, *(x for x in after if x not in before and x not in disk)]
    return after


class SettingsError(Exception):
    pass
