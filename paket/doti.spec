# PyInstaller tarifi. Doğrudan değil, `uv run --group paket python paket/yap.py` ile kullanılır.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

from doti import __version__
from doti.core.program import CONSOLE, WINDOW

SOURCE = Path(SPECPATH).parent / "src"
NUMBERS = (*map(int, __version__.split(".")), 0)

analysis = Analysis(
    [str(SOURCE / "doti" / "installed.py")],
    pathex=[str(SOURCE)],
    datas=[
        (str(SOURCE / "doti" / "gui" / "web"), "doti/gui/web"),
        (str(SOURCE / "doti" / "gui" / "doti.ico"), "doti/gui"),
        (str(SOURCE / "doti" / "languages"), "doti/languages"),
        (str(SOURCE / "doti" / "tools" / "run_command.ps1"), "doti/tools"),
        *collect_data_files("trafilatura"),
    ],
    excludes=["tkinter", "pytest", "_pytest", "setuptools", "IPython", "numpy", "PIL"],
)
pyz = PYZ(analysis.pure)


def program(name: str, console: bool) -> EXE:
    texts = {
        "FileDescription": "Doti",  # Görev Yöneticisi'nde görünen ad
        "ProductName": "Doti",
        "FileVersion": __version__,
        "ProductVersion": __version__,
        "OriginalFilename": f"{name}.exe",
    }
    return EXE(
        pyz,
        analysis.scripts,
        exclude_binaries=True,
        name=name,
        contents_directory=f"_internal-{__version__}",  # paket/kurulum.iss: yeni sürüm eskisinin üstüne yazılmaz
        console=console,
        icon=str(SOURCE / "doti" / "gui" / "doti.ico"),
        upx=False,  # sıkıştırılmış program virüs sanılabiliyor
        version=VSVersionInfo(
            FixedFileInfo(filevers=NUMBERS, prodvers=NUMBERS),
            [
                StringFileInfo([StringTable("041f04b0", [StringStruct(*pair) for pair in texts.items()])]),
                VarFileInfo([VarStruct("Translation", [0x041F, 1200])]),
            ],
        ),
    )


COLLECT(
    program(CONSOLE, console=True),
    program(WINDOW, console=False),
    analysis.binaries,
    analysis.datas,
    upx=False,
    name="Doti",
)
