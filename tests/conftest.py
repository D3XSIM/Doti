import pytest


@pytest.fixture(autouse=True)
def neurox_home(tmp_path_factory, monkeypatch):
    """Hiçbir test gerçek ayarlara, modele ya da günlüğe dokunmaz."""
    home = tmp_path_factory.mktemp("neurox-ev")
    monkeypatch.setenv("NEUROX_HOME", str(home))
    return home
