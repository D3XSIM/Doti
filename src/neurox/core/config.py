"""Ayarlar ve veri klasörleri."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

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
    model_config = ConfigDict(extra="ignore")
    allow: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class Settings(BaseModel):
    """API anahtarı burada tutulmaz; bkz. ``providers/keys.py``."""

    model_config = ConfigDict(extra="ignore")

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

    @classmethod
    def load(cls) -> Settings:
        path = cls.path()
        if not path.exists():
            return cls()
        try:
            return cls.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValidationError, json.JSONDecodeError, UnicodeDecodeError):
            # Reddetme kuralları sessizce kaybolmasın: bozuk dosya saklanır, kullanıcıya söylenir.
            backup = path.with_suffix(".bozuk.json")
            path.replace(backup)
            raise SettingsError(f"Ayar dosyası bozuk, şuraya taşındı: {backup}") from None

    def save(self) -> None:
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(path)


class SettingsError(Exception):
    pass
