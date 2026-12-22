<p align="center"><img src="assets/neurox.png" width="96" alt=""></p>
<h1 align="center">NeuroX</h1>

Bilgisayarında çalışan yapay zekâ ajanı. Açık kaynak bir modeli (varsayılan: Qwen3.5 9B) kendi içinde
çalıştırır ve ona dosya, komut ve uygulama araçları verir. İstersen ChatGPT, Gemini, Claude veya Grok'u
kendi API anahtarınla kullanabilirsin.

> **v3 geliştiriliyor.** Kullanıma hazır sürüm: [v2.1.0](https://github.com/D3XSIM/NEUROX/releases/tag/v2.1.0).

## Geliştirme

Windows 10/11 ve [uv](https://docs.astral.sh/uv/) gerekir.

```powershell
uv sync
uv run neurox
```

Testler: `uv run ruff check .` ve `uv run pytest -q`

## Lisans

[MIT](LICENSE)
