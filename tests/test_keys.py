import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError, PasswordSetError

from doti.providers import keys

SECRET = "sk-test-0123456789abcdef"


class MemoryKeyring(KeyringBackend):
    priority = 5

    def __init__(self):
        super().__init__()
        self.saved = {}

    def get_password(self, service, username):
        return self.saved.get((service, username))

    def set_password(self, service, username, password):
        self.saved[service, username] = password

    def delete_password(self, service, username):
        if (service, username) not in self.saved:
            raise PasswordDeleteError(username)
        del self.saved[service, username]


class PlaintextKeyring(MemoryKeyring):
    priority = 0.5


@pytest.fixture(autouse=True)
def store(monkeypatch):
    backend = MemoryKeyring()
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    for name in ("OPENAI_API_KEY", "XAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return backend


def test_save_read_delete(store):
    keys.set_key("claude", f"  {SECRET}\n")
    assert store.saved == {("Doti", "claude"): SECRET}
    assert keys.get_key("claude") == SECRET
    assert keys.has_key("claude")
    assert keys.delete_key("claude") is True
    assert keys.delete_key("claude") is False
    assert keys.get_key("claude") is None


@pytest.mark.parametrize(
    ("provider", "variable"),
    [
        ("openai", "OPENAI_API_KEY"),
        ("grok", "XAI_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
        ("claude", "ANTHROPIC_API_KEY"),
    ],
)
def test_environment_is_read_only_fallback(monkeypatch, store, provider, variable):
    monkeypatch.setenv(variable, "ortamdan-gelen")
    assert keys.get_key(provider) == "ortamdan-gelen"
    assert keys.configured_providers() == [provider]
    assert store.saved == {}
    keys.set_key(provider, SECRET)
    assert keys.get_key(provider) == SECRET


def test_configured_providers(store):
    assert keys.configured_providers() == []
    keys.set_key("gemini", SECRET)
    keys.set_key("openai", SECRET)
    assert keys.configured_providers() == ["openai", "gemini"]


def test_unknown_provider_is_rejected():
    for action in (keys.get_key, keys.delete_key, lambda p: keys.set_key(p, SECRET)):
        with pytest.raises(keys.KeyStoreError, match="Bilinmeyen sağlayıcı"):
            action("yerel")


@pytest.mark.parametrize("bad", ["", "   ", "iki parça", "sk-çğü-1234567890", "sk-a\nb"])
def test_malformed_key_is_rejected(store, bad):
    with pytest.raises(keys.KeyStoreError) as error:
        keys.set_key("openai", bad)
    assert store.saved == {}
    assert not bad.strip() or bad not in str(error.value)


def _insecure_backends():
    from keyring.backends import chainer, fail, null

    chain = chainer.ChainerBackend()
    chain.__class__ = type(
        "Chain", (chainer.ChainerBackend,), {"backends": [MemoryKeyring(), PlaintextKeyring()]}
    )
    return [PlaintextKeyring(), fail.Keyring(), null.Keyring(), chain]


@pytest.mark.parametrize("backend", _insecure_backends(), ids=["duz-metin", "yok", "bos", "zincir"])
def test_insecure_backend_is_refused(monkeypatch, backend):
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    with pytest.raises(keys.KeyStoreError, match="Güvenli anahtar deposu") as error:
        keys.set_key("openai", SECRET)
    assert SECRET not in str(error.value)
    with pytest.raises(keys.KeyStoreError):
        keys.get_key("openai")
    assert keys.configured_providers() == []
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    assert keys.get_key("openai") == SECRET


def test_store_failure_does_not_leak_key(monkeypatch, store):
    def broken(*_):
        raise PasswordSetError(f"yazılamadı: {SECRET}")

    monkeypatch.setattr(store, "set_password", broken)
    with pytest.raises(keys.KeyStoreError) as error:
        keys.set_key("openai", SECRET)
    assert SECRET not in str(error.value)


def test_mask():
    assert keys.mask(SECRET) == "sk-…cdef"
    assert keys.mask("kisa") == "…"


def test_all_records_of_doti_are_found(monkeypatch):
    from win32ctypes.pywin32 import win32cred

    entries = [
        ("Doti", "openai"),
        ("mcp:eski@Doti", "mcp:eski"),
        ("git:https://x", "a"),
        ("a@BaskaDoti", "a"),
    ]
    listed = [{"TargetName": target, "UserName": user} for target, user in entries]
    monkeypatch.setattr(win32cred, "CredEnumerate", lambda *_: listed)
    assert keys.saved_names() == ["mcp:eski", "openai"]
