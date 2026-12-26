import pytest


@pytest.fixture(autouse=True)
def doti_home(tmp_path_factory, monkeypatch):
    """Hiçbir test gerçek ayarlara, modele ya da günlüğe dokunmaz."""
    home = tmp_path_factory.mktemp("doti-ev")
    monkeypatch.setenv("DOTI_HOME", str(home))
    return home
