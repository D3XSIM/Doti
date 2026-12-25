"""Doti'nin kurulum dosyasını yapar: ``uv run --group paket python paket/yap.py``

Sonuç: ``dist/Doti-Kurulum-SÜRÜM.exe``. Inno Setup 6.7 ya da yenisi kurulu olmalı.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

from doti import __version__

ROOT = Path(__file__).resolve().parent.parent
DIST, WORK = ROOT / "dist", ROOT / "build"
APP = DIST / "Doti"
# Yalnızca geliştirirken kullanılanlar; pakete girmezler.
_TOOLS = {"altgraph", "iniconfig", "pefile", "pluggy", "pytest", "pytest-asyncio", "ruff"}
_TOOLS |= {"pyinstaller", "pyinstaller-hooks-contrib", "setuptools", "doti"}
_LICENSE = re.compile(r"(^|/)(licen[cs]e|copying|notice)[^/]*$", re.IGNORECASE)


def main() -> None:
    spec = ROOT / "paket" / "doti.spec"
    options = ["--noconfirm", "--log-level", "WARN", "--distpath", str(DIST), "--workpath", str(WORK)]
    subprocess.run([sys.executable, "-m", "PyInstaller", str(spec), *options], check=True)
    shutil.copy(ROOT / "LICENSE", APP / "LICENSE.txt")
    (APP / "UCUNCU-TARAF-LISANSLARI.txt").write_text(licenses(), encoding="utf-8-sig")
    script = ROOT / "paket" / "kurulum.iss"
    subprocess.run([compiler(), "/Qp", f"/DSurum={__version__}", str(script)], check=True)
    setup = DIST / f"Doti-Kurulum-{__version__}.exe"
    digest = hashlib.sha256(setup.read_bytes()).hexdigest()
    print(f"{setup.relative_to(ROOT)}  {setup.stat().st_size / 1e6:.0f} MB\nSHA-256 {digest}")


def licenses() -> str:
    """Pakete giren her şeyin lisans metni; çoğu, metnin programla birlikte verilmesini ister."""
    extras = {
        file.stem: file.read_text(encoding="utf-8") for file in (ROOT / "paket" / "lisanslar").glob("*")
    }
    python = Path(sys.base_prefix, "LICENSE.txt").read_text(encoding="utf-8")
    parts = [_part(f"Python {sys.version.split()[0]}", [python])]
    for package in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].casefold()):
        name = package.metadata["Name"]
        if name.casefold() in _TOOLS:
            continue
        files = [file for file in package.files or [] if _LICENSE.search(file.as_posix())]
        texts = [file.locate().read_text(encoding="utf-8", errors="replace") for file in files]
        if not files and name not in extras:
            sys.exit(f"{name} paketinin lisans metni yok; paket/lisanslar/{name}.txt olarak ekle.")
        kind = package.metadata.get("License-Expression") or package.metadata.get("License") or ""
        title = f"{name} {package.version}  {kind.splitlines()[0] if kind else ''}".rstrip()
        parts.append(_part(title, texts or [extras.pop(name)]))
    # Paket kaydı olmayanlar: başka bir paketin ya da Python'un içinden gelen parçalar
    parts += [_part(name, [text]) for name, text in sorted(extras.items())]
    return "\n\n\n".join(parts) + "\n"


def _part(title: str, texts: list[str]) -> str:
    line = "=" * 80
    return "\n\n".join([f"{line}\n{title}\n{line}", *(text.strip() for text in texts)])


def compiler() -> str:
    if found := shutil.which("ISCC"):
        return found
    for variable, *between in (("LOCALAPPDATA", "Programs"), ("ProgramFiles(x86)",), ("ProgramFiles",)):
        program = Path(os.environ.get(variable, ""), *between, "Inno Setup 6", "ISCC.exe")
        if program.is_file():
            return str(program)
    sys.exit("Inno Setup 6 bulunamadı: https://jrsoftware.org/isdl.php")


if __name__ == "__main__":
    main()
