import os

import pytest

from doti.core import language

os.environ["DOTI_DIL"] = "tr"  # Windows'un dili ne olursa olsun; testler Türkçe metinlere bakar


@pytest.fixture(autouse=True)
def doti_home(tmp_path_factory, monkeypatch):
    """Hiçbir test gerçek ayarlara, modele ya da günlüğe dokunmaz."""
    home = tmp_path_factory.mktemp("doti-ev")
    monkeypatch.setenv("DOTI_HOME", str(home))
    monkeypatch.setattr(language, "_chosen", None)  # testin seçtiği dil sonrakine kalmaz
    return home
