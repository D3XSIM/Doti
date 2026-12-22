<p align="center"><img src="assets/neurox.png" width="96" alt=""></p>
<h1 align="center">NeuroX</h1>

Bilgisayarında çalışan yapay zekâ ajanı. Açık kaynak bir modeli (varsayılan: Qwen3.5 9B) kendi içinde
çalıştırır ve ona dosya, komut ve uygulama araçları verir. İstersen ChatGPT, Gemini, Claude veya Grok'u
kendi API anahtarınla kullanabilirsin.

> **v3 geliştiriliyor.** Kullanıma hazır sürüm: [v2.1.0](https://github.com/D3XSIM/NEUROX/releases/tag/v2.1.0).

## İzinler

| Mod | Okuma | Dosya yazma, uygulama açma | Komut, silme |
|---|---|---|---|
| Plan | serbest | kapalı | kapalı |
| Normal | serbest | sorar | sorar |
| Düzenlemeleri kabul et | serbest | Masaüstü, Belgeler, İndirilenler ve çalışma klasöründe serbest | sorar |
| İzinleri atla | serbest | serbest | serbest |

Mod Shift+Tab ya da `/mod` ile değişir. "İzinleri atla" yalnızca `/mod atla` ile ve onayınla açılır. Parola
içerebilecek dosyalar öbür modlarda okunurken de sorulur. Disk biçimlendirme ve kullanıcı klasörünü silme gibi
işlemler her modda engellidir. Bu denetim bir emniyet kemeridir, korumalı alan değildir: çalışan bir komut,
senin hesabının yapabildiği her şeyi yapabilir.

Kalıcı kurallar `%LOCALAPPDATA%\NeuroX\v3\ayarlar.json` dosyasındadır:

```json
{
  "local_only_dirs": ["Belgeler/Özel"],
  "permissions": {
    "allow": ["Komut(git status)", "Komut[~/proje](npm test)", "Yaz(Masaüstü/**)"],
    "ask": ["Yaz(**/*.xlsx)"],
    "deny": ["Oku(Belgeler/Maaş)"]
  }
}
```

- Kural türleri: `Oku`, `Yaz`, `Sil`, `Komut`, `Uygulama`, `Ara`. `deny` her modda üstündür.
- `*` klasör sınırını geçmez, `**` alt klasörleri de kapsar.
- `local_only_dirs` içindeki dosyalar bulut modellerine gönderilmez.
- Dosyada yazım hatası varsa NeuroX kuralları yok saymaz, hatayı gösterip açılmaz.

## Geliştirme

Windows 10/11 ve [uv](https://docs.astral.sh/uv/) gerekir.

```powershell
uv sync
uv run neurox
```

Testler: `uv run ruff check .` ve `uv run pytest -q`

## Lisans

[MIT](LICENSE)
