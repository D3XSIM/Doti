"""Dosya Gezgini'nde görünen adın arkasındaki dosya.

Windows uzantıları gizlediği için listede "kur" yazan öğe kur.exe olabilir.
"""

from __future__ import annotations

import contextlib
import os
import threading
from concurrent.futures import Future
from pathlib import Path

from neurox.core.paths import known_folder

_SECONDS = 3.0
_DESKTOP_CLASSES = ("Progman", "WorkerW")


def files_named(handle: int, class_name: str, name: str) -> dict[Path, bool]:
    """Penceredeki klasörlerde bu adla görünenler ve klasör olup olmadıkları.

    Klasör okunamadıysa, orada öyle bir ad yoksa ya da yanıt gecikirse boş.
    """
    done: Future[dict[Path, bool]] = Future()

    def find() -> None:  # kapalı bir ağ sürücüsünü okumak da dakikalar sürebilir
        try:
            folders = _desktop_folders() if class_name in _DESKTOP_CLASSES else _open_folders(handle)
            done.set_result({path: kind for folder in folders for path, kind in _named(folder, name).items()})
        except Exception as error:  # comtypes hataları ve kapanan pencerenin boş nesneleri
            done.set_exception(error)

    threading.Thread(target=find, name="neurox-gezgin", daemon=True).start()
    try:
        return done.result(_SECONDS)
    except Exception:
        return {}


def _named(folder: Path, name: str) -> dict[Path, bool]:
    with contextlib.suppress(OSError), os.scandir(folder) as entries:
        return {
            folder / entry.name: entry.is_dir()
            for entry in entries
            if name in (entry.name, os.path.splitext(entry.name)[0])
        }
    return {}


def _desktop_folders() -> list[Path]:
    return [known_folder("Masaüstü"), Path(os.environ.get("PUBLIC", "")) / "Desktop"]


def _open_folders(handle: int) -> list[Path]:
    """Penceredeki bütün sekmelerin klasörleri; "Bu Bilgisayar" gibi yeri olmayanlar atlanır."""
    import comtypes
    import comtypes.client

    comtypes.CoInitialize()
    try:
        windows = comtypes.client.CreateObject("Shell.Application", dynamic=True).Windows()
        views = [windows.Item(index) for index in range(windows.Count)]
        paths = [view.Document.Folder.Self.Path for view in views if view and handle == view.HWND]
        return [Path(path) for path in paths if path[1:3] == ":\\"]
    finally:
        comtypes.CoUninitialize()
